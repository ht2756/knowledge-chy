"""Start a loopback-only preview on a disposable clone; never migrate the baseline.

Run with .venv/bin/python scripts/preview.py start|refresh|status|stop.
Credentials and process metadata are stored only in ignored data/local-preview/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "data" / "local-preview"
STATE = RUNTIME / "state.json"
LABEL = "house-safety.preview"


def run(*args: str) -> str:
    return subprocess.check_output(list(args), text=True, stderr=subprocess.PIPE).strip()


def write_state(state: dict) -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    STATE.chmod(0o600)


def free_port(preferred: int) -> int:
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", preferred))
        except OSError:
            sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_http(url: str) -> None:
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(.25)
    raise RuntimeError("preview service did not become ready")


def launch(command: list[str], env: dict[str, str], cwd: Path, log: str) -> dict:
    with (RUNTIME / log).open("ab") as output:
        proc = subprocess.Popen(command, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=output, start_new_session=True)
    return {"pid": proc.pid, "command": command,
            "started": run("ps", "-p", str(proc.pid), "-o", "lstart=")}


def terminate(process: dict) -> None:
    pid = str(process["pid"])
    try:
        if run("ps", "-p", pid, "-o", "lstart=") != process["started"]:
            return
        if run("ps", "-p", pid, "-o", "stat=").startswith("Z"):
            return
        os.killpg(int(pid), signal.SIGTERM)
        # Long-lived SSE subscriptions must not prevent a requested reload.
        for _ in range(30):
            status = subprocess.run(["ps", "-p", pid, "-o", "stat="], capture_output=True, text=True)
            if status.returncode or status.stdout.strip().startswith("Z"):
                return
            time.sleep(.1)
        if run("ps", "-p", pid, "-o", "lstart=") == process["started"]:
            os.killpg(int(pid), signal.SIGKILL)
    except (ProcessLookupError, subprocess.CalledProcessError):
        pass


def stop(state: dict) -> None:
    for process in reversed(state.get("processes", [])):
        terminate(process)
    for name in (state.get("worker"), state.get("database")):
        if name:
            try:
                if run("docker", "inspect", "-f", '{{index .Config.Labels "' + LABEL + '"}}', name) == state["tag"]:
                    run("docker", "rm", "-f", name)
            except subprocess.CalledProcessError:
                pass
    if state.get("network"):
        subprocess.run(["docker", "network", "rm", state["network"]], capture_output=True)
    state["status"] = "stopped"
    write_state(state)


def start() -> dict:
    if STATE.exists():
        old = json.loads(STATE.read_text())
        if old.get("status") == "running":
            try:
                wait_http(old["url"] + "/login")
                wait_http(old["api_url"] + "/health")
                return old
            except RuntimeError:
                stop(old)
    baseline = "house-safety-db"
    if run("docker", "inspect", "-f", '{{index .Config.Labels "com.docker.compose.project"}}', baseline) != "house-safety-kb":
        raise RuntimeError("unexpected baseline; preview requires the local project database")
    tag = "hskb-preview-" + secrets.token_hex(4)
    state = {"tag": tag, "database": tag + "-db", "worker": tag + "-worker",
             "network": tag + "-net", "processes": [], "status": "starting"}
    write_state(state)
    try:
        password = secrets.token_urlsafe(24)
        run("docker", "network", "create", "--label", LABEL + "=" + tag, state["network"])
        run("docker", "run", "--rm", "-d", "--name", state["database"],
            "--label", LABEL + "=" + tag, "--network", state["network"],
            "-p", "127.0.0.1::5432", "-e", "POSTGRES_DB=wave04_preview",
            "-e", "POSTGRES_PASSWORD=" + password, "house-safety-kb-db")
        for _ in range(100):
            try:
                run("docker", "exec", state["database"], "pg_isready", "-U", "postgres")
                break
            except subprocess.CalledProcessError:
                time.sleep(.2)
        port = run("docker", "port", state["database"], "5432/tcp").removeprefix("127.0.0.1:")
        if not port.isdecimal():
            raise RuntimeError("preview database must bind loopback only")
        database_url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/wave04_preview"
        # Stream a read-only snapshot; no baseline dump file or baseline mutation.
        source = subprocess.Popen(["docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on",
            baseline, "sh", "-ec", 'exec pg_dump -Fc --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"'], stdout=subprocess.PIPE)
        try:
            restore = subprocess.run(["docker", "exec", "-i", state["database"], "pg_restore", "--exit-on-error",
                "--no-owner", "--no-acl", "-U", "postgres", "-d", "wave04_preview"], stdin=source.stdout, capture_output=True)
            source.stdout.close()
            if restore.returncode or source.wait(timeout=60):
                raise RuntimeError("preview snapshot copy failed")
        finally:
            if source.poll() is None:
                source.terminate()
                source.wait(timeout=5)
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
        env.update(DATABASE_URL=database_url, APP_ENV="dev", PYTHON_DOTENV_DISABLED="1",
                   SESSION_SECRET=secrets.token_urlsafe(40), REPORT_OUTPUT_DIR=str(RUNTIME / "reports"),
                   WAVE04_PROTOTYPE_ENABLED="true", FIELD_REVIEW_WRITE_ENABLED="false", LLM_OUTBOUND_ENABLED="false",
                   INTERNAL_UNMASKED_MODE="true")
        (RUNTIME / "reports").mkdir(exist_ok=True)
        # Preserve existing immutable downloads in the clone as well as DB rows.
        original_reports = ROOT / "data" / "reports"
        if original_reports.is_dir():
            for source_file in original_reports.rglob("*"):
                if source_file.is_file() and not source_file.is_symlink():
                    destination = RUNTIME / "reports" / source_file.relative_to(original_reports)
                    if not destination.exists():
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source_file, destination)
        from sqlalchemy import create_engine, text
        engine = create_engine(database_url)
        try:
            with engine.connect() as conn:
                if conn.scalar(text("SELECT current_database()")) != "wave04_preview":
                    raise RuntimeError("refusing migration outside disposable preview database")
            subprocess.run([str(ROOT / ".venv/bin/python"), "-m", "alembic", "upgrade", "head"],
                           cwd=ROOT, env=env, check=True, capture_output=True)
            login_password = secrets.token_urlsafe(12)
            salt = secrets.token_hex(16)
            digest = hashlib.pbkdf2_hmac("sha256", login_password.encode(), bytes.fromhex(salt), 260000).hex()
            with engine.begin() as conn:
                conn.execute(text("""INSERT INTO users(username,password_hash,org_code,role,active)
                    VALUES('preview_analyst',:hash,'*','analyst',true)
                    ON CONFLICT(username) DO UPDATE SET password_hash=EXCLUDED.password_hash, active=true,
                        role='analyst',org_code='*'"""), {"hash": f"pbkdf2_sha256$260000${salt}${digest}"})
            state.update(username="preview_analyst", password=login_password)
        finally:
            engine.dispose()
        worker_url = f"postgresql+psycopg://postgres:{password}@{state['database']}:5432/wave04_preview"
        run("docker", "run", "--rm", "-d", "--name", state["worker"], "--label", LABEL + "=" + tag,
            "--network", state["network"], "-v", f"{ROOT}:/app", "-v", f"{RUNTIME / 'reports'}:/reports",
            "-e", "DATABASE_URL=" + worker_url, "-e", "REPORT_OUTPUT_DIR=/reports", "-e", "PYTHONPATH=/app",
            "-e", "PYTHON_DOTENV_DISABLED=1", "house-safety-kb-report-worker", "python3", "-m", "app.workers.report_worker")
        api_port, web_port = free_port(8000), free_port(5173)
        state.update(api_url=f"http://127.0.0.1:{api_port}", url=f"http://127.0.0.1:{web_port}")
        state["processes"].append(launch([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(api_port), "--timeout-graceful-shutdown", "2"], env, ROOT, "api.log"))
        write_state(state)
        wait_http(state["api_url"] + "/health")
        web_env = {**env, "VITE_API_PROXY_TARGET": state["api_url"]}
        state["processes"].append(launch(["node", str(ROOT / "web/node_modules/vite/bin/vite.js"),
            "--host", "127.0.0.1", "--port", str(web_port), "--strictPort"], web_env, ROOT / "web", "web.log"))
        write_state(state)
        wait_http(state["url"] + "/login")
        state["status"] = "running"
        write_state(state)
        return state
    except BaseException:
        stop(state)
        raise


def refresh(state: dict) -> dict:
    """Load changed API/Worker code without deleting preview data or reports."""
    if state.get("status") != "running":
        raise RuntimeError("start the preview before refreshing services")
    config = json.loads(run("docker", "inspect", state["database"]))[0]["Config"]
    if config.get("Labels", {}).get(LABEL) != state["tag"]:
        raise RuntimeError("refusing to refresh an unowned database")
    variables = dict(v.split("=", 1) for v in config["Env"] if "=" in v)
    port = run("docker", "port", state["database"], "5432/tcp").removeprefix("127.0.0.1:")
    if not port.isdecimal():
        raise RuntimeError("preview database must bind loopback only")
    process = state["processes"][0]
    pid = str(process["pid"])
    if run("ps", "-p", pid, "-o", "lstart=") != process["started"]:
        raise RuntimeError("preview process identity changed")
    terminate(process)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    state.setdefault("session_secret", secrets.token_urlsafe(40))
    env.update(DATABASE_URL=f"postgresql+psycopg://postgres:{variables['POSTGRES_PASSWORD']}@127.0.0.1:{port}/wave04_preview",
               APP_ENV="dev", PYTHON_DOTENV_DISABLED="1", SESSION_SECRET=state["session_secret"],
               REPORT_OUTPUT_DIR=str(RUNTIME / "reports"), WAVE04_PROTOTYPE_ENABLED="true",
               FIELD_REVIEW_WRITE_ENABLED="false", LLM_OUTBOUND_ENABLED="false", INTERNAL_UNMASKED_MODE="true")
    from sqlalchemy import create_engine, text
    engine = create_engine(env["DATABASE_URL"])
    try:
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE users SET org_code='*', role='analyst', active=true WHERE username='preview_analyst'")
            )
    finally:
        engine.dispose()
    api_port = urlparse(state["api_url"]).port
    state["processes"][0] = launch([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "app.main:app",
        "--host", "127.0.0.1", "--port", str(api_port), "--timeout-graceful-shutdown", "2", "--reload", "--reload-dir", str(ROOT / "app"),
        "--reload-dir", str(ROOT / "core")], env, ROOT, "api.log")
    write_state(state)
    wait_http(state["api_url"] + "/health")
    if run("docker", "inspect", "-f", '{{index .Config.Labels "' + LABEL + '"}}', state["worker"]) != state["tag"]:
        raise RuntimeError("refusing to refresh an unowned Worker")
    run("docker", "restart", state["worker"])
    return state


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "refresh", "stop", "status"])
    action = parser.parse_args().action
    if action == "start":
        state = start()
    elif STATE.exists():
        state = json.loads(STATE.read_text())
        if action == "stop":
            stop(state)
        elif action == "refresh":
            state = refresh(state)
    else:
        state = {"status": "not_started"}
    print(json.dumps({k: state[k] for k in ("status", "url", "username", "password") if k in state}, ensure_ascii=False))


if __name__ == "__main__":
    main()
