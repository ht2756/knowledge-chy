"""Wave 04 SSE connection-pool saturation/revocation and Worker concurrency/template tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pypdf import PdfWriter
from sqlalchemy import text

from app import db as app_db
from app.main import create_app
from app.services.report_renderer import ReportRenderError, render_report_pdf, resolve_template_path
from app.workers import report_worker
from tests.wave04.conftest import (
    login_test_client,
    make_password_hash,
    seed_isolated_baseline,
    seed_s7_environment,
)


def _write_dummy_pdf(path: Path, text_marker: str = "wave04") -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Subject": text_marker})
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        writer.write(fh)
    return path.read_bytes()


def _seed_case_and_revision(
    conn,
    *,
    publish_id: int,
    building_id: int,
    fact_version: int = 1,
    template_version: str = "s7_multitrack_v1",
    case_status: str = "report_ready",
) -> tuple[int, int, int, int]:
    case_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO assessment_case (
                    building_id, publish_id, tracks, status, fact_version,
                    org_code, created_by, workflow_version
                )
                VALUES (
                    :bid, :pid, ARRAY['repair_fund', 'safety'], :status, :fv,
                    '01029', 'w04_worker', 's7'
                )
                RETURNING case_id
                """
            ),
            {"bid": building_id, "pid": publish_id, "status": case_status, "fv": fact_version},
        )
    )
    conv_id = int(
        conn.scalar(
            text("INSERT INTO conversation (case_id, created_by) VALUES (:cid, 'w04_worker') RETURNING conversation_id"),
            {"cid": case_id},
        )
    )
    msg_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                VALUES (:conv, :cmsg, 'user', 'worker test', :sha)
                RETURNING message_id
                """
            ),
            {"conv": conv_id, "cmsg": f"m_{uuid4().hex}", "sha": "3" * 64},
        )
    )
    turn_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO turn_snapshot (
                    conversation_id, message_id, case_id, publish_id, fact_version, response_json
                )
                VALUES (:conv, :mid, :cid, :pid, :fv, '{}'::jsonb)
                RETURNING turn_id
                """
            ),
            {"conv": conv_id, "mid": msg_id, "cid": case_id, "pid": publish_id, "fv": fact_version},
        )
    )
    rev_no = int(
        conn.scalar(
            text("SELECT COALESCE(MAX(revision_no), 0) + 1 FROM report_revision WHERE case_id = :cid"),
            {"cid": case_id},
        )
    )
    report_json = {
        "schema_version": "s7-multitrack-v1",
        "template_version": template_version,
        "case_id": case_id,
        "revision_no": rev_no,
        "fact_version": fact_version,
        "tracks": ["repair_fund", "safety"],
        "building_alias": "隔离测试A楼",
        "review_status": "unreviewed",
        "disclaimer": "辅助分析，未经专业鉴定，需现场复核",
        "claims": [],
    }
    rev_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO report_revision (
                    case_id, revision_no, turn_id, publish_id, fact_version,
                    template_version, idempotency_key, request_sha256,
                    review_status, report_json, docx_path, pdf_path, status, created_by
                )
                VALUES (
                    :cid, :rno, :tid, :pid, :fv,
                    :tpl, :ikey, :rsha,
                    'unreviewed', CAST(:rjson AS JSONB), :dpath, :ppath, 'frozen', 'w04_worker'
                )
                RETURNING revision_id
                """
            ),
            {
                "cid": case_id,
                "rno": rev_no,
                "tid": turn_id,
                "pid": publish_id,
                "fv": fact_version,
                "tpl": template_version,
                "ikey": f"ik_{uuid4().hex}",
                "rsha": "4" * 64,
                "rjson": json.dumps(report_json, ensure_ascii=False),
                "dpath": f"case_{case_id}/rev_{rev_no}.docx",
                "ppath": f"case_{case_id}/rev_{rev_no}.pdf",
            },
        )
    )
    job_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO report_render_job (revision_id, status, attempt_count)
                VALUES (:rid, 'pending', 0)
                RETURNING job_id
                """
            ),
            {"rid": rev_id},
        )
    )
    return case_id, turn_id, rev_id, job_id


def test_unknown_template_rejected_without_fallback(tmp_path: Path, isolated_pg, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unknown template_version MUST fail closed in both renderer and worker without falling back to S3."""
    with pytest.raises(ReportRenderError, match="Unsupported template_version"):
        resolve_template_path("unknown_template_v99")

    with pytest.raises(ReportRenderError, match="Unsupported template_version"):
        render_report_pdf(
            report_json={"template_version": "unknown_template_v99"},
            output_dir=tmp_path,
            rel_docx_path="a.docx",
            rel_pdf_path="a.pdf",
            template_path=None,
            job_id="bad-tpl",
        )

    eng, _ = isolated_pg
    with eng.begin() as conn:
        base = seed_isolated_baseline(conn)
        case_id, _, rev_id, job_id = _seed_case_and_revision(
            conn,
            publish_id=base["publish_id"],
            building_id=base["building_a_id"],
            template_version="unknown_template_v99",
        )

    called = False

    def _forbid_render(**_kwargs):
        nonlocal called
        called = True
        raise AssertionError("render_report_pdf must not be called for unknown template")

    monkeypatch.setattr(report_worker, "render_report_pdf", _forbid_render)
    out_dir = tmp_path / "reports"
    assert report_worker.process_next_job(eng, out_dir) is True
    assert called is False

    with eng.connect() as conn:
        job = conn.execute(
            text("SELECT status, error_message FROM report_render_job WHERE job_id = :jid"),
            {"jid": job_id},
        ).mappings().one()
        assert job["status"] == "failed"
        assert "Unsupported template_version" in (job["error_message"] or "")
        case_status = conn.scalar(
            text("SELECT status FROM assessment_case WHERE case_id = :cid"),
            {"cid": case_id},
        )
        assert case_status == "report_ready"
        exp_events = conn.scalar(
            text("SELECT COUNT(*) FROM case_event WHERE case_id = :cid AND to_status = 'exported'"),
            {"cid": case_id},
        )
        assert exp_events == 0


def test_worker_stale_retry_superseded_and_concurrent_download_no_dup_exported(
    tmp_path: Path,
    isolated_pg,
    reset_runtime_caches,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Worker retry/stale/superseded jobs & concurrent GET downloads emit exactly one exported event."""
    eng, url = isolated_pg
    out_dir = tmp_path / "reports"
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(out_dir),
        WAVE04_PROTOTYPE_ENABLED="true",
    )

    with eng.begin() as conn:
        base = seed_isolated_baseline(conn)
        # Seed a clean login user in isolated DB
        username = f"w04_dl_{uuid4().hex[:6]}"
        password = "DlUser123!"
        conn.execute(
            text(
                """
                INSERT INTO users (username, password_hash, org_code, role, active)
                VALUES (:u, :ph, '01029', 'analyst', true)
                """
            ),
            {"u": username, "ph": make_password_hash(password)},
        )
        # Create Case 1 with Rev 1 (older fact_version=1), then bump case to fact_version=2 and add Rev 2
        case_id, turn_v1, rev1_id, job1_id = _seed_case_and_revision(
            conn,
            publish_id=base["publish_id"],
            building_id=base["building_a_id"],
            fact_version=1,
            template_version="s7_multitrack_v1",
            case_status="report_ready",
        )
        # Bump case fact_version to 2 and add Rev 2 (latest)
        conn.execute(
            text("UPDATE assessment_case SET fact_version = 2 WHERE case_id = :cid"),
            {"cid": case_id},
        )
        conv_id = int(
            conn.scalar(
                text("SELECT conversation_id FROM conversation WHERE case_id = :cid LIMIT 1"),
                {"cid": case_id},
            )
        )
        msg_v2 = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                    VALUES (:conv, :cmsg, 'user', 'v2 correction', :sha)
                    RETURNING message_id
                    """
                ),
                {"conv": conv_id, "cmsg": f"m2_{uuid4().hex}", "sha": "5" * 64},
            )
        )
        turn_v2 = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO turn_snapshot (
                        conversation_id, message_id, case_id, publish_id, fact_version, response_json
                    )
                    VALUES (:conv, :mid, :cid, :pid, 2, '{}'::jsonb)
                    RETURNING turn_id
                    """
                ),
                {"conv": conv_id, "mid": msg_v2, "cid": case_id, "pid": base["publish_id"]},
            )
        )
        rev2_json = {
            "schema_version": "s7-multitrack-v1",
            "template_version": "s7_multitrack_v1",
            "case_id": case_id,
            "revision_no": 2,
            "fact_version": 2,
        }
        rev2_id = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO report_revision (
                        case_id, revision_no, turn_id, publish_id, fact_version,
                        template_version, idempotency_key, request_sha256,
                        review_status, report_json, docx_path, pdf_path, status, created_by
                    )
                    VALUES (
                        :cid, 2, :tid, :pid, 2,
                        's7_multitrack_v1', :ikey, :rsha,
                        'unreviewed', CAST(:rjson AS JSONB), :dpath, :ppath, 'frozen', 'w04_worker'
                    )
                    RETURNING revision_id
                    """
                ),
                {
                    "cid": case_id,
                    "tid": turn_v2,
                    "pid": base["publish_id"],
                    "ikey": f"ik2_{uuid4().hex}",
                    "rsha": "6" * 64,
                    "rjson": json.dumps(rev2_json, ensure_ascii=False),
                    "dpath": f"case_{case_id}/rev_2.docx",
                    "ppath": f"case_{case_id}/rev_2.pdf",
                },
            )
        )
        job2_id = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO report_render_job (revision_id, status, attempt_count)
                    VALUES (:rid, 'pending', 0)
                    RETURNING job_id
                    """
                ),
                {"rid": rev2_id},
            )
        )

    def _stub_render(*, output_dir: Path, rel_docx_path: str, rel_pdf_path: str, job_id: str, **_kw):
        docx_bytes = f"DOCX-{job_id}".encode("utf-8")
        docx_file = output_dir / rel_docx_path
        docx_file.parent.mkdir(parents=True, exist_ok=True)
        docx_file.write_bytes(docx_bytes)
        pdf_bytes = _write_dummy_pdf(output_dir / rel_pdf_path, text_marker=job_id)
        return (
            hashlib.sha256(docx_bytes).hexdigest(),
            hashlib.sha256(pdf_bytes).hexdigest(),
            1,
        )

    monkeypatch.setattr(report_worker, "render_report_pdf", _stub_render)

    # 1. Process stale/old revision 1 (fact_version=1 < case.fact_version=2):
    #    Job1 finishes rendering Rev1 PDF, MUST NOT advance case status to 'exported' or write exported event!
    assert report_worker.process_next_job(eng, out_dir) is True
    with eng.connect() as conn:
        j1_status = conn.scalar(text("SELECT status FROM report_render_job WHERE job_id = :jid"), {"jid": job1_id})
        assert j1_status == "ready"
        c_status = conn.scalar(text("SELECT status FROM assessment_case WHERE case_id = :cid"), {"cid": case_id})
        assert c_status == "report_ready"
        exp_cnt = conn.scalar(
            text("SELECT COUNT(*) FROM case_event WHERE case_id = :cid AND to_status = 'exported'"),
            {"cid": case_id},
        )
        assert exp_cnt == 0

    # 2. Simulate stale worker attempt losing ownership of job2 before completion:
    #    Attempt 1 starts rendering; while stalled, worker 2 reclaims (attempt 2) and completes;
    #    then Attempt 1 returns late and MUST NOT overwrite or emit duplicate exported events.
    def _stale_collision_render(*, output_dir: Path, rel_docx_path: str, rel_pdf_path: str, job_id: str, **_kw):
        if job_id.endswith("_1"):
            with eng.begin() as conn:
                conn.execute(
                    text("UPDATE report_render_job SET updated_at = now() - interval '180 seconds' WHERE job_id = :jid"),
                    {"jid": job2_id},
                )
            assert report_worker.process_next_job(eng, out_dir, stale_after_seconds=90) is True
        docx_bytes = f"DOCX-{job_id}".encode("utf-8")
        docx_file = output_dir / rel_docx_path
        docx_file.parent.mkdir(parents=True, exist_ok=True)
        docx_file.write_bytes(docx_bytes)
        pdf_bytes = _write_dummy_pdf(output_dir / rel_pdf_path, text_marker=job_id)
        return (
            hashlib.sha256(docx_bytes).hexdigest(),
            hashlib.sha256(pdf_bytes).hexdigest(),
            1,
        )

    monkeypatch.setattr(report_worker, "render_report_pdf", _stale_collision_render)
    assert report_worker.process_next_job(eng, out_dir, stale_after_seconds=90) is True

    with eng.connect() as conn:
        j2_row = conn.execute(
            text("SELECT status, attempt_count, pdf_sha256 FROM report_render_job WHERE job_id = :jid"),
            {"jid": job2_id},
        ).mappings().one()
        assert j2_row["status"] == "ready"
        assert int(j2_row["attempt_count"]) == 2
        assert conn.scalar(text("SELECT status FROM assessment_case WHERE case_id = :cid"), {"cid": case_id}) == "exported"
        assert (
            conn.scalar(
                text("SELECT COUNT(*) FROM case_event WHERE case_id = :cid AND to_status = 'exported'"),
                {"cid": case_id},
            )
            == 1
        )
        rev2_sha = conn.scalar(
            text("SELECT pdf_sha256 FROM report_revision WHERE revision_id = :rid"),
            {"rid": rev2_id},
        )
        assert rev2_sha == j2_row["pdf_sha256"]

    # 3. Retry API on already-ready revision is idempotent (202, stays ready, queues no new job, 0 new exported events)
    client = login_test_client(username, password)
    retry_resp = client.post(f"/api/v1/report-revisions/{rev2_id}/retry")
    assert retry_resp.status_code == 202
    assert retry_resp.json()["status"] == "ready"
    assert report_worker.process_next_job(eng, out_dir) is False

    # 4. Concurrent GET /report-revisions/{id}/download requests stay read-only and emit 0 new events
    def _download_once(_idx: int) -> tuple[int, str]:
        r = client.get(f"/api/v1/report-revisions/{rev2_id}/download", params={"format": "pdf"})
        return r.status_code, hashlib.sha256(r.content).hexdigest()

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_download_once, range(6)))

    for code, digest in results:
        assert code == 200
        assert digest == rev2_sha

    with eng.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT COUNT(*) FROM case_event WHERE case_id = :cid AND to_status = 'exported'"),
                {"cid": case_id},
            )
            == 1
        )


def _parse_sse_blocks(chunks: list[str]) -> list[dict[str, str]]:
    raw = "".join(chunks)
    events: list[dict[str, str]] = []
    for block in raw.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        item: dict[str, str] = {}
        for line in block.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                item[k.strip()] = v.strip()
        if item:
            events.append(item)
    return events


def test_sse_pool_saturation_heartbeats_isolation_resync_and_revocation(
    tmp_path: Path,
    isolated_pg,
    reset_runtime_caches,
) -> None:
    """Verify SSE clients > pool capacity maintain heartbeats while short queries succeed, plus isolation & revocation."""
    eng, url = isolated_pg
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(tmp_path / "reports"),
        WAVE04_PROTOTYPE_ENABLED="true",
        DB_POOL_SIZE="2",
        DB_MAX_OVERFLOW="1",
        DB_POOL_TIMEOUT="1.5",
        SSE_HEARTBEAT_SECONDS="0.2",
        SSE_POLL_INTERVAL_SECONDS="0.08",
    )

    with eng.begin() as conn:
        env_data = seed_s7_environment(conn)

    sync_client = login_test_client(env_data["user_a"], env_data["pass_a"])
    ca = sync_client.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_a_id"],
            "tracks": ["repair_fund", "safety"],
            "case_mode": "recurrence_check",
            "initial_description": "SSE 压测与隔离 A 楼",
        },
    ).json()
    cb = sync_client.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_b_id"],
            "tracks": ["safety"],
            "case_mode": "new_case",
            "initial_description": "SSE 隔离 B 楼",
        },
    ).json()
    case_a_id = int(ca["case_id"])
    case_b_id = int(cb["case_id"])

    # Emit an event on Case B and an event on Case A
    sync_client.post(f"/api/v1/cases/{case_b_id}/conversations")
    conv_a_resp = sync_client.post(f"/api/v1/cases/{case_a_id}/conversations")
    assert conv_a_resp.status_code == 201
    sync_client.post(
        f"/api/v1/cases/{case_a_id}/facts/confirm",
        json={
            "conversation_id": int(conv_a_resp.json()["conversation_id"]),
            "question_id": "q_within_warranty",
            "value": "否",
            "expected_fact_version": 1,
        },
    )

    asgi_app = create_app()

    async def _run_sse_checks() -> None:
        transport = httpx.ASGITransport(app=asgi_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            login_r = await ac.post(
                "/api/v1/auth/login",
                json={"username": env_data["user_a"], "password": env_data["pass_a"]},
            )
            assert login_r.status_code == 200

            # 1. Open 6 concurrent SSE streams (2x total pool capacity = 3)
            #    Wait until all 6 receive at least 1 heartbeat, then issue short DB queries concurrently!
            first_hb_events = [asyncio.Event() for _ in range(6)]
            allow_finish = asyncio.Event()
            stream_results: list[list[str]] = [[] for _ in range(6)]

            async def _sse_worker(idx: int) -> None:
                async with ac.stream(
                    "GET",
                    f"/api/v1/cases/{case_a_id}/events",
                    params={"max_events": 8},
                ) as resp:
                    assert resp.status_code == 200
                    async for line in resp.aiter_lines():
                        stream_results[idx].append(line + "\n")
                        if "event: heartbeat" in line:
                            first_hb_events[idx].set()
                        if allow_finish.is_set() and len(stream_results[idx]) >= 12:
                            break

            tasks = [asyncio.create_task(_sse_worker(i)) for i in range(6)]
            await asyncio.wait_for(
                asyncio.gather(*(ev.wait() for ev in first_hb_events)),
                timeout=8.0,
            )

            # All 6 idle SSE clients are active & holding heartbeats > total pool capacity (3)!
            # Short queries MUST still complete cleanly without PoolTimeout.
            short_resps = await asyncio.gather(
                ac.get(f"/api/v1/cases/{case_a_id}"),
                ac.get("/api/v1/buildings"),
                ac.get(f"/api/v1/cases/{case_a_id}/inference"),
                ac.get(f"/api/v1/cases/{case_a_id}"),
                ac.get("/api/v1/search/standards", params={"q": "4.5.1"}),
            )
            for sr in short_resps:
                assert sr.status_code == 200, sr.text

            pool_metrics = app_db.get_pool_status()
            assert pool_metrics["checked_out"] < 3, f"Pool exhausted across SSE heartbeats: {pool_metrics}"

            allow_finish.set()
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=8.0)

            # Verify Case A SSE received ONLY Case A events + heartbeats, zero Case B events
            for chunks in stream_results:
                parsed = _parse_sse_blocks(chunks)
                assert any(ev.get("event") == "heartbeat" for ev in parsed)
                for ev in parsed:
                    if "data" in ev:
                        data = json.loads(ev["data"])
                        assert data.get("case_id") == case_a_id

            # 2. Invalid / unavailable Last-Event-ID triggers snapshot_resync
            async with ac.stream(
                "GET",
                f"/api/v1/cases/{case_a_id}/events",
                headers={"Last-Event-ID": "99999999"},
                params={"max_events": 1},
            ) as resync_resp:
                assert resync_resp.status_code == 200
                body = (await resync_resp.aread()).decode("utf-8")
                assert "event: snapshot_resync" in body

            # 3. Access revocation while subscribed emits access_revoked and terminates stream
            revoked_chunks: list[str] = []

            async def _revoke_after_start() -> None:
                await asyncio.sleep(0.25)
                with eng.begin() as conn:
                    conn.execute(
                        text("UPDATE users SET active = false WHERE username = :u"),
                        {"u": env_data["user_a"]},
                    )

            revoker = asyncio.create_task(_revoke_after_start())
            async with ac.stream(
                "GET",
                f"/api/v1/cases/{case_a_id}/events",
                params={"max_events": 20},
            ) as rev_resp:
                assert rev_resp.status_code == 200
                async for line in rev_resp.aiter_lines():
                    revoked_chunks.append(line + "\n")
            await revoker
            rev_text = "".join(revoked_chunks)
            assert "event: access_revoked" in rev_text

    asyncio.run(_run_sse_checks())

