"""Online TEI-compatible embedding client with a strict fail-fast contract.

The client speaks the local MPS BGE-M3 service's native TEI protocol:
``POST {base_url}/embed`` with ``{"inputs": [...], "truncate": false}`` and a
``list[list[float]]`` response. ``GET {base_url}/health`` exposes the serving
``model_sha256`` used as the cache key.

Every failure mode is explicit: missing configuration, connection errors,
timeouts, non-200 responses, mismatched result counts, wrong dimensions and
non-finite or zero vectors raise :class:`EmbeddingServiceUnavailable`. There is
no retry, fallback model, or silent empty/zero vector.

``CachedEmbeddingService`` adds the persistent ``embedding_cache`` table (created
by migration ``0011``). Callers supply an open SQLAlchemy ``Connection``; this
module intentionally does not read application settings or create engines.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from typing import Any, Sequence

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Connection

_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_EMBED_PATH = "/embed"
_HEALTH_PATH = "/health"
_LOG = logging.getLogger(__name__)


class EmbeddingServiceUnavailable(RuntimeError):
    """The embedding service or its persistent cache is unavailable or invalid."""


def _positive_number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EmbeddingServiceUnavailable(f"{name} must be a positive number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise EmbeddingServiceUnavailable(f"{name} must be a positive finite number")
    return number


def _positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise EmbeddingServiceUnavailable(f"{name} must be a positive integer")
    return value


def _validate_base_url(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise EmbeddingServiceUnavailable("embedding base URL is not configured")
    base_url = raw.strip().rstrip("/")
    try:
        parts = httpx.URL(base_url)
        host = parts.host
    except (httpx.InvalidURL, ValueError) as exc:
        raise EmbeddingServiceUnavailable(f"invalid embedding base URL: {raw!r}") from exc
    if parts.scheme not in {"http", "https"} or not host or parts.query or parts.fragment:
        raise EmbeddingServiceUnavailable(f"invalid embedding base URL: {raw!r}")
    return base_url


def _validate_texts(texts: Any) -> list[str]:
    if isinstance(texts, str) or not isinstance(texts, (list, tuple)):
        raise EmbeddingServiceUnavailable("texts must be a list of strings")
    items = list(texts)
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise EmbeddingServiceUnavailable("texts must contain non-empty strings")
    return items


def _validate_vector(value: Any, expected_dim: int) -> list[float]:
    """Normalize a JSON-ish vector and reject malformed, non-finite or zero vectors."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise EmbeddingServiceUnavailable("embedding vector is not valid JSON") from exc
    elif hasattr(value, "tolist"):
        value = value.tolist()
    if not isinstance(value, (list, tuple)) or len(value) != expected_dim:
        got = len(value) if isinstance(value, (list, tuple)) else "non-list"
        raise EmbeddingServiceUnavailable(
            f"embedding dimension mismatch: expected {expected_dim}, got {got}"
        )
    vector: list[float] = []
    for item in value:
        if type(item) not in (int, float) or not math.isfinite(item):
            raise EmbeddingServiceUnavailable("embedding contains a non-finite or non-numeric value")
        vector.append(float(item))
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm == 0.0:
        raise EmbeddingServiceUnavailable("embedding vector has zero or non-finite norm")
    return vector


class EmbeddingClient:
    """Fail-fast client for the TEI ``/embed`` protocol."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 30.0,
        expected_dim: int = 1024,
        batch_size: int = 32,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = _validate_base_url(base_url)
        self.timeout = _positive_number("timeout", timeout)
        self.expected_dim = _positive_int("expected_dim", expected_dim)
        self.batch_size = _positive_int("batch_size", batch_size)
        self._client = httpx.Client(
            transport=transport,
            timeout=self.timeout,
            trust_env=False,
            follow_redirects=False,
        )

    def __enter__(self) -> "EmbeddingClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _request(self, method: str, path: str, *, json_body: Any = None) -> Any:
        try:
            response = self._client.request(method, f"{self.base_url}{path}", json=json_body)
        except httpx.TimeoutException as exc:
            raise EmbeddingServiceUnavailable("embedding service request timed out") from exc
        except httpx.HTTPError as exc:
            raise EmbeddingServiceUnavailable(f"embedding service request failed: {exc}") from exc
        if response.status_code != 200:
            raise EmbeddingServiceUnavailable(
                f"embedding service returned HTTP {response.status_code} for {path}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise EmbeddingServiceUnavailable("embedding service returned invalid JSON") from exc

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Embed texts in ``batch_size`` chunks, preserving input order."""
        items = _validate_texts(texts)
        vectors: list[list[float]] = []
        for start in range(0, len(items), self.batch_size):
            batch = items[start:start + self.batch_size]
            body = self._request(
                "POST",
                _EMBED_PATH,
                json_body={"inputs": batch, "truncate": False},
            )
            if not isinstance(body, list) or len(body) != len(batch):
                got = len(body) if isinstance(body, list) else "a non-list"
                raise EmbeddingServiceUnavailable(
                    f"embedding service returned {got} vectors for {len(batch)} inputs"
                )
            for vector in body:
                vectors.append(_validate_vector(vector, self.expected_dim))
        return vectors

    def embed_query(self, text_value: str) -> list[float]:
        if not isinstance(text_value, str) or not text_value.strip():
            raise EmbeddingServiceUnavailable("query text must be a non-empty string")
        return self.embed_texts([text_value])[0]

    def fetch_model_sha256(self) -> str:
        """Return the serving model fingerprint used as the cache key."""
        body = self._request("GET", _HEALTH_PATH)
        if not isinstance(body, dict):
            raise EmbeddingServiceUnavailable("embedding service /health returned invalid JSON")
        value = body.get("model_sha256")
        if not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None:
            raise EmbeddingServiceUnavailable(
                "embedding service /health did not report a valid model_sha256"
            )
        dim = body.get("dim")
        if dim is not None and dim != self.expected_dim:
            raise EmbeddingServiceUnavailable(
                f"embedding service reports dim {dim}, expected {self.expected_dim}"
            )
        return value


class CachedEmbeddingService:
    """Batch cache over ``embedding_cache`` keyed by content and model SHA-256."""

    def __init__(
        self,
        conn: Connection,
        client: EmbeddingClient,
        model_sha256: str,
        expected_dim: int = 1024,
    ) -> None:
        if conn is None:
            raise EmbeddingServiceUnavailable("an open SQLAlchemy connection is required")
        if not isinstance(model_sha256, str) or _DIGEST_RE.fullmatch(model_sha256) is None:
            raise EmbeddingServiceUnavailable("model_sha256 must be 64 lowercase hex characters")
        self.expected_dim = _positive_int("expected_dim", expected_dim)
        if getattr(client, "expected_dim", expected_dim) != self.expected_dim:
            raise EmbeddingServiceUnavailable("client and cache expected_dim disagree")
        self._conn = conn
        self._client = client
        self.model_sha256 = model_sha256
        self._table_checked = False
        self._halfvec_type: str | None = None
        # Per-call statistics for the caller: cache hits and misses are counted
        # per input text (duplicates included), ``requested`` is the number of
        # distinct texts actually sent to the embedding service.
        self.last_stats: dict[str, int] = {"hits": 0, "misses": 0, "requested": 0}

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        items = _validate_texts(texts)
        if not items:
            self.last_stats = {"hits": 0, "misses": 0, "requested": 0}
            return []

        hashes = [_content_sha256(item) for item in items]
        unique: dict[str, str] = {}
        for content_hash, item in zip(hashes, items, strict=True):
            unique.setdefault(content_hash, item)

        self._ensure_cache_table()
        cached = self._lookup(list(unique))
        missing = [content_hash for content_hash in unique if content_hash not in cached]
        computed: dict[str, list[float]] = {}
        if missing:
            fresh = self._client.embed_texts([unique[content_hash] for content_hash in missing])
            if len(fresh) != len(missing):
                raise EmbeddingServiceUnavailable(
                    f"embedding service returned {len(fresh)} vectors for {len(missing)} inputs"
                )
            for content_hash, vector in zip(missing, fresh, strict=True):
                computed[content_hash] = _validate_vector(vector, self.expected_dim)
            self._write(computed)

        hits = sum(1 for content_hash in hashes if content_hash in cached)
        self.last_stats = {
            "hits": hits,
            "misses": len(items) - hits,
            "requested": len(missing),
        }
        _LOG.info(
            "embedding_cache hits=%d misses=%d requested=%d model_sha256=%s",
            self.last_stats["hits"], self.last_stats["misses"],
            self.last_stats["requested"], self.model_sha256[:16],
        )

        resolved = {**cached, **computed}
        return [list(resolved[content_hash]) for content_hash in hashes]

    def _ensure_cache_table(self) -> None:
        if self._table_checked:
            return
        if self._conn.scalar(text("SELECT to_regclass('embedding_cache')")) is None:
            raise EmbeddingServiceUnavailable(
                "embedding_cache table is missing; apply migration 0011"
            )
        self._table_checked = True

    def _lookup(self, content_hashes: Sequence[str]) -> dict[str, list[float]]:
        rows = self._conn.execute(
            text(
                """SELECT content_sha256::text AS content_sha256, emb::text AS emb
                   FROM embedding_cache
                   WHERE model_sha256 = :model_sha256
                     AND content_sha256::text = ANY(CAST(:content_hashes AS text[]))"""
            ),
            {"model_sha256": self.model_sha256, "content_hashes": list(content_hashes)},
        ).all()
        found: dict[str, list[float]] = {}
        for content_hash, raw_vector in rows:
            found[str(content_hash).strip()] = _validate_vector(raw_vector, self.expected_dim)
        return found

    def _halfvec_cast(self) -> str:
        # The vector extension may live outside the application's search_path.
        if self._halfvec_type is None:
            self._halfvec_type = self._conn.scalar(
                text(
                    """SELECT format('%I.halfvec(%s)', n.nspname, :dim)
                       FROM pg_catalog.pg_extension e
                       JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
                       WHERE e.extname = 'vector'"""
                ),
                {"dim": self.expected_dim},
            )
            if not isinstance(self._halfvec_type, str) or not self._halfvec_type:
                raise EmbeddingServiceUnavailable(
                    "pgvector extension is missing; cannot store halfvec embeddings"
                )
        return self._halfvec_type

    def _write(self, computed: dict[str, list[float]]) -> None:
        halfvec = self._halfvec_cast()
        parameters = [
            {
                "content_sha256": content_hash,
                "model_sha256": self.model_sha256,
                "dims": self.expected_dim,
                "emb": json.dumps(vector, allow_nan=False),
            }
            for content_hash, vector in computed.items()
        ]
        self._conn.execute(
            text(
                f"""INSERT INTO embedding_cache (content_sha256, model_sha256, dims, emb)
                    VALUES (:content_sha256, :model_sha256, :dims, CAST(:emb AS {halfvec}))
                    ON CONFLICT (content_sha256, model_sha256) DO NOTHING"""
            ),
            parameters,
        )


def _content_sha256(text_value: str) -> str:
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()
