#!/usr/bin/env python3
"""Local native MPS BGE-M3 embedding service (M2.2).

Loopback-only embedding server backed by BAAI/bge-m3 in float16 on Apple Metal
(MPS). It serves both protocols used in this project:

  POST /embed          TEI-native: {"inputs": str | [str], "truncate": bool}
                       -> [[...]] for list input, [...] for string input.
                       Every response carries X-Model-SHA256, which
                       pipeline/model_cache.py verifies before caching.
  POST /v1/embeddings  OpenAI-compatible: {"input": str | [str], "model": str}
                       -> {"object": "list", "data": [...], ...}

Model weights are loaded from LOCAL_MODEL_PATH when set, otherwise from the
Hugging Face cache (outside the repo). The weight-directory fingerprint is
computed at startup and cached in .run/model_fingerprint.json, so a restart
reuses it only while every file's size and mtime are unchanged.

Run via scripts/embed_service.sh; it writes the PID and log under .run/.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import struct
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import numpy as np
import torch
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = ROOT / ".run"

MODEL_ID = os.environ.get("EMBED_MODEL_ID") or os.environ.get("TEI_MODEL_ID") or "BAAI/bge-m3"
LOCAL_MODEL_PATH = os.environ.get("LOCAL_MODEL_PATH", "").strip()
DEVICE = os.environ.get("EMBED_DEVICE", "mps")
DTYPE_NAME = "float16"
DIM = 1024
BATCH_SIZE = max(1, int(os.environ.get("EMBED_BATCH_SIZE", "32")))
# Upper bound on characters (≈ tokens for Chinese) per batch. A batch of 32
# long clauses padded to 1024 tokens reserves gigabytes of MPS scratch on a
# 16 GB machine; the budget keeps peak memory bounded without changing the
# 32-item ceiling.
TOKEN_BUDGET = max(1024, int(os.environ.get("EMBED_TOKEN_BUDGET", "16384")))
MAX_LEN = max(32, int(os.environ.get("EMBED_MAX_LEN", "1024")))
EMPTY_CACHE_EVERY = max(1, int(os.environ.get("EMBED_EMPTY_CACHE_EVERY", "20")))
# A bulk request shorter than EMPTY_CACHE_EVERY batches would otherwise leave
# the MPS allocator holding several GB of scratch after it finishes. Release
# once at the end of such requests (>= this many batches); per-batch clears are
# still avoided so steady-state throughput is unaffected.
BULK_CACHE_MIN_BATCHES = max(2, int(os.environ.get("EMBED_BULK_CACHE_MIN_BATCHES", "8")))

LOG = logging.getLogger("local_bge")
STATE: dict[str, Any] = {
    "model": None,
    "sha256": "",
    "model_path": "",
    "loaded_at": None,
    "load_seconds": None,
    "requests": 0,
    "embeddings": 0,
    "batches": 0,
    "last_error": None,
}
LOCK = threading.Lock()

EMBEDDING_MODELS = {MODEL_ID, MODEL_ID.rstrip("/").split("/")[-1]}

# Only the dense-embedding artifacts are needed. Without this filter
# snapshot_download would also fetch the ONNX copy and README images
# (several GB) on first startup.
MODEL_ALLOW_PATTERNS = [
    "config.json", "config_sentence_transformers.json", "modules.json",
    "sentence_bert_config.json", "1_Pooling/*",
    "pytorch_model.bin", "tokenizer.json", "tokenizer_config.json",
    "special_tokens_map.json", "sentencepiece.bpe.model",
]


# --------------------------------------------------------------------------- #
# Model fingerprint
# --------------------------------------------------------------------------- #

def _file_manifest(path: Path) -> list[list[Any]]:
    """Deterministic listing of every regular file (HF blobs are symlinked)."""
    files: list[list[Any]] = []
    for item in sorted(path.rglob("*")):
        if not item.is_file() or item.name in {".DS_Store"} or item.name.endswith(".lock"):
            continue
        stat = item.stat()
        files.append([item.relative_to(path).as_posix(), stat.st_size, stat.st_mtime_ns])
    return files


def model_fingerprint(path: Path) -> str:
    """SHA-256 over relpath, size and bytes of every file in the weight dir."""
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = RUN_DIR / "model_fingerprint.json"
    manifest = {"path": str(path.resolve()), "files": _file_manifest(path)}
    cached = None
    try:
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cached = None
    if (isinstance(cached, dict) and cached.get("manifest") == manifest
            and isinstance(cached.get("sha256"), str) and len(cached["sha256"]) == 64):
        LOG.info("model fingerprint reused from cache: %s", cached["sha256"][:16])
        return cached["sha256"]

    digest = hashlib.sha256()
    total = 0
    for rel, size, _mtime in manifest["files"]:
        digest.update(rel.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\x00")
        with (path / rel).open("rb") as handle:
            for block in iter(lambda: handle.read(8 << 20), b""):
                digest.update(block)
                total += len(block)
    value = digest.hexdigest()
    LOG.info("model fingerprint computed over %.2f GB of files: %s", total / 1e9, value[:16])
    tmp = cache_file.with_suffix(".tmp")
    tmp.write_text(json.dumps({"manifest": manifest, "sha256": value}, sort_keys=True), encoding="utf-8")
    tmp.replace(cache_file)
    return value


def _resolve_model_dir() -> Path:
    if LOCAL_MODEL_PATH:
        path = Path(LOCAL_MODEL_PATH).expanduser().resolve()
        if not path.is_dir():
            raise SystemExit(f"LOCAL_MODEL_PATH is not a directory: {path}")
        return path
    from huggingface_hub import snapshot_download
    revision = os.environ.get("EMBED_MODEL_REVISION") or None
    try:  # a complete local snapshot needs no network on restart
        return Path(snapshot_download(MODEL_ID, revision=revision,
                                      allow_patterns=MODEL_ALLOW_PATTERNS,
                                      local_files_only=True)).resolve()
    except Exception:
        LOG.info("local snapshot incomplete; resolving %s from the Hub", MODEL_ID)
        return Path(snapshot_download(MODEL_ID, revision=revision,
                                      allow_patterns=MODEL_ALLOW_PATTERNS)).resolve()


def _load_model() -> None:
    from sentence_transformers import SentenceTransformer

    if DEVICE == "mps" and not torch.backends.mps.is_available():
        raise SystemExit("MPS is not available on this machine")

    path = _resolve_model_dir()
    LOG.info("loading %s from %s", MODEL_ID, path)
    sha = model_fingerprint(path)

    started = time.perf_counter()
    try:
        model = SentenceTransformer(str(path), device="cpu", model_kwargs={"torch_dtype": torch.float16})
    except Exception as exc:  # older transformers without torch_dtype support
        LOG.warning("fp16 load kwargs unsupported (%s); loading fp32 then casting", exc)
        model = SentenceTransformer(str(path), device="cpu")
        model = model.half()
    model.max_seq_length = MAX_LEN
    model = model.to(DEVICE).eval()
    load_seconds = time.perf_counter() - started

    # Warm up the MPS graph before reporting healthy, so the first user request
    # is not billed with kernel compilation time.
    warm_started = time.perf_counter()
    with torch.inference_mode():
        model.encode(["砖混结构承重墙出现八字形斜裂缝怎么定级"], batch_size=1,
                     normalize_embeddings=True, show_progress_bar=False)
    warm_seconds = time.perf_counter() - warm_started
    if DEVICE == "mps":
        torch.mps.empty_cache()

    STATE.update(model=model, sha256=sha, model_path=str(path),
                 loaded_at=time.time(), load_seconds=round(load_seconds, 2))
    LOG.info("ready: dtype=%s max_len=%d batch_size=%d load=%.1fs warmup=%.2fs sha=%s",
             DTYPE_NAME, MAX_LEN, BATCH_SIZE, load_seconds, warm_seconds, sha[:16])


# --------------------------------------------------------------------------- #
# Inference
# --------------------------------------------------------------------------- #

def _embed(texts: list[str]) -> list[list[float]]:
    """Encode texts in length-sorted batches, then restore the input order.

    Sorting matters: padding a batch to its longest member is cheap only when
    the batch is length-homogeneous. With mixed order, one long clause forces
    all 31 neighbours to the 1024-token cap and throughput collapses.
    """
    model = STATE["model"]
    if model is None:
        raise RuntimeError("model not loaded")
    if not texts:
        return []

    order = sorted(range(len(texts)), key=lambda index: len(texts[index]), reverse=True)
    batches: list[list[int]] = []
    current: list[int] = []
    current_chars = 0
    for index in order:
        length = len(texts[index])
        if current and (len(current) >= BATCH_SIZE or current_chars + length > TOKEN_BUDGET):
            batches.append(current)
            current, current_chars = [], 0
        current.append(index)
        current_chars += length
    if current:
        batches.append(current)

    vectors: list[list[float] | None] = [None] * len(texts)
    with LOCK:
        for batch_index, indices in enumerate(batches, start=1):
            batch = [texts[index] for index in indices]
            with torch.inference_mode():
                array = model.encode(batch, batch_size=len(batch), normalize_embeddings=True,
                                     convert_to_numpy=True, show_progress_bar=False)
            array = np.asarray(array, dtype=np.float32)
            if array.ndim == 1:
                array = array[None, :]
            norms = np.linalg.norm(array, axis=1, keepdims=True)
            np.divide(array, np.maximum(norms, 1e-12), out=array)
            for index, vector in zip(indices, array.tolist()):
                vectors[index] = vector
            STATE["batches"] += 1
            if batch_index % EMPTY_CACHE_EVERY == 0 and DEVICE == "mps":
                torch.mps.empty_cache()
                LOG.debug("empty_cache after %d batches", batch_index)
        if (DEVICE == "mps" and batch_index >= BULK_CACHE_MIN_BATCHES
                and batch_index % EMPTY_CACHE_EVERY != 0):
            torch.mps.empty_cache()
            LOG.debug("empty_cache after bulk request of %d batches", batch_index)
    STATE["embeddings"] += len(texts)
    if any(vector is None for vector in vectors):
        raise RuntimeError("missing embedding")
    return vectors  # type: ignore[return-value]


def _token_count(text: str) -> int:
    model = STATE["model"]
    if model is None:
        return 0
    return len(model.tokenizer(text, truncation=True, max_length=MAX_LEN,
                               add_special_tokens=True)["input_ids"])


# --------------------------------------------------------------------------- #
# HTTP app
# --------------------------------------------------------------------------- #

class EmbedRequest(BaseModel):
    inputs: str | list[str]
    truncate: bool = False
    normalize: bool = True


class OpenAIEmbeddingRequest(BaseModel):
    input: str | list[str]
    model: str | None = None
    encoding_format: str | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _load_model()
    yield
    STATE["model"] = None


app = FastAPI(title="local-bge-m3-mps", version="1.0", lifespan=lifespan)


@app.middleware("http")
async def model_header(request: Request, call_next):
    response = await call_next(request)
    if STATE["sha256"]:
        response.headers["X-Model-SHA256"] = STATE["sha256"]
    return response


def _norm_batch(inputs: str | list[str]) -> tuple[list[str], bool]:
    if isinstance(inputs, str):
        return [inputs], True
    if not all(isinstance(text, str) for text in inputs):
        raise ValueError("inputs must be a string or a list of strings")
    return list(inputs), False


@app.get("/health")
def health():
    model = STATE["model"]
    ready = model is not None
    body = {
        "status": "ok" if ready else "loading",
        "model": MODEL_ID,
        "device": DEVICE,
        "dtype": DTYPE_NAME,
        "dim": DIM,
        "model_sha256": STATE["sha256"],
        "model_path": STATE["model_path"],
        "max_length": MAX_LEN,
        "batch_size": BATCH_SIZE,
        "token_budget": TOKEN_BUDGET,
        "bulk_cache_min_batches": BULK_CACHE_MIN_BATCHES,
        "pid": os.getpid(),
        "load_seconds": STATE["load_seconds"],
        "uptime_s": round(time.time() - STATE["loaded_at"], 1) if STATE["loaded_at"] else 0,
        "requests": STATE["requests"],
        "embeddings": STATE["embeddings"],
        "batches": STATE["batches"],
        "last_error": STATE["last_error"],
    }
    if ready and DEVICE == "mps":
        try:
            body["mps_allocated_mb"] = round(torch.mps.current_allocated_memory() / 1e6, 1)
            body["mps_driver_mb"] = round(torch.mps.driver_allocated_memory() / 1e6, 1)
        except Exception:
            pass
    return JSONResponse(body, status_code=200 if ready else 503)


@app.post("/embed")
def embed(request: EmbedRequest):
    try:
        texts, single = _norm_batch(request.inputs)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if not texts or any(not text.strip() for text in texts):
        return JSONResponse({"error": "inputs must not be empty"}, status_code=400)
    STATE["requests"] += 1
    try:
        vectors = _embed(texts)
    except Exception as exc:  # surface inference failures instead of hanging clients
        STATE["last_error"] = f"{type(exc).__name__}: {exc}"
        LOG.exception("embedding failed")
        return JSONResponse({"error": "inference failed"}, status_code=500)
    return vectors[0] if single else vectors


@app.post("/v1/embeddings")
def openai_embeddings(request: OpenAIEmbeddingRequest):
    if request.model and request.model not in EMBEDDING_MODELS:
        return JSONResponse(
            {"error": {"message": f"model {request.model!r} not served; use {MODEL_ID!r}",
                       "type": "invalid_request_error"}},
            status_code=400,
        )
    try:
        texts, _single = _norm_batch(request.input)
    except ValueError as exc:
        return JSONResponse({"error": {"message": str(exc), "type": "invalid_request_error"}},
                            status_code=400)
    if not texts or any(not text.strip() for text in texts):
        return JSONResponse(
            {"error": {"message": "input must not be empty", "type": "invalid_request_error"}},
            status_code=400)
    STATE["requests"] += 1
    try:
        vectors = _embed(texts)
    except Exception as exc:
        STATE["last_error"] = f"{type(exc).__name__}: {exc}"
        LOG.exception("embedding failed")
        return JSONResponse({"error": {"message": "inference failed", "type": "server_error"}},
                            status_code=500)

    tokens = sum(_token_count(text) for text in texts)
    data = []
    for index, vector in enumerate(vectors):
        if request.encoding_format == "base64":
            packed = struct.pack(f"<{len(vector)}f", *vector)
            payload: Any = base64.b64encode(packed).decode("ascii")
        else:
            payload = vector
        data.append({"object": "embedding", "index": index, "embedding": payload})
    return {
        "object": "list",
        "data": data,
        "model": MODEL_ID,
        "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
    }


@app.get("/")
def root():
    return {"service": "local-bge-m3-mps", "model": MODEL_ID, "health": "/health"}


def main() -> None:
    parser = argparse.ArgumentParser(description="Local MPS BGE-M3 embedding service")
    parser.add_argument("--host", default=os.environ.get("EMBED_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("EMBED_PORT") or os.environ.get("TEI_PORT") or "8081"))
    parser.add_argument("--log-level", default=os.environ.get("EMBED_LOG_LEVEL", "info"))
    args = parser.parse_args()
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("refusing to bind outside loopback")
    logging.basicConfig(level=args.log_level.upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level,
                access_log=False)


if __name__ == "__main__":
    main()
