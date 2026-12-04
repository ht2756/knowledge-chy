"""Online embedding client contracts; every request uses a synthetic MockTransport."""

import json

import httpx
import pytest

from core.retrieval.embedding_client import (
    CachedEmbeddingService,
    EmbeddingClient,
    EmbeddingServiceUnavailable,
)

BASE = "http://embedding.test"
PIN = "a" * 64
DIM = 4


def vector(seed: float = 0.0) -> list[float]:
    return [1.0, seed + 1.0, 0.5, 0.25]


def content_sha256(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def client(handler, **overrides) -> EmbeddingClient:
    options = dict(timeout=1.0, expected_dim=DIM, batch_size=32,
                   transport=httpx.MockTransport(handler))
    return EmbeddingClient(BASE, **(options | overrides))


def json_request(request: httpx.Request) -> dict:
    return json.loads(request.content)


def test_embed_texts_batches_and_preserves_order():
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == BASE + "/embed"
        body = json_request(request)
        payloads.append(body)
        return httpx.Response(200, json=[vector(i) for i in range(len(body["inputs"]))])

    result = client(handler, batch_size=2).embed_texts(["甲", "乙", "丙"])

    assert [payload["inputs"] for payload in payloads] == [["甲", "乙"], ["丙"]]
    assert all(payload["truncate"] is False for payload in payloads)
    assert result == [vector(0), vector(1), vector(0)]


def test_embed_texts_empty_input_makes_no_request():
    assert client(lambda _: pytest.fail("unexpected request")).embed_texts([]) == []


def test_embed_query_returns_single_vector():
    def handler(request: httpx.Request) -> httpx.Response:
        assert json_request(request)["inputs"] == ["条文"]
        return httpx.Response(200, json=[vector()])

    assert client(handler).embed_query("条文") == vector()


def test_embed_texts_rejects_count_mismatch():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[vector()])

    with pytest.raises(EmbeddingServiceUnavailable, match="vectors for 2 inputs"):
        client(handler).embed_texts(["甲", "乙"])


def test_embed_texts_rejects_wrong_dimension():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[[1.0, 1.0, 1.0]])

    with pytest.raises(EmbeddingServiceUnavailable, match="dimension mismatch"):
        client(handler).embed_texts(["甲"])


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_embed_texts_rejects_non_finite_values(literal):
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=f"[[{literal},1.0,1.0,1.0]]".encode(),
                              headers={"content-type": "application/json"})

    with pytest.raises(EmbeddingServiceUnavailable, match="non-finite"):
        client(handler).embed_texts(["甲"])


def test_embed_texts_rejects_zero_vector():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[[0.0, 0.0, 0.0, 0.0]])

    with pytest.raises(EmbeddingServiceUnavailable, match="zero or non-finite norm"):
        client(handler).embed_texts(["甲"])


def test_embed_texts_rejects_non_numeric_values():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[[True, 1.0, 1.0, 1.0]])

    with pytest.raises(EmbeddingServiceUnavailable, match="non-finite or non-numeric"):
        client(handler).embed_texts(["甲"])


@pytest.mark.parametrize("status", [400, 500, 503])
def test_embed_texts_rejects_non_200(status):
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "unavailable"})

    with pytest.raises(EmbeddingServiceUnavailable, match=f"HTTP {status}"):
        client(handler).embed_texts(["甲"])


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("slow"), httpx.ConnectError("down")])
def test_embed_texts_maps_transport_failures(failure):
    def handler(_: httpx.Request) -> httpx.Response:
        raise failure

    with pytest.raises(EmbeddingServiceUnavailable):
        client(handler).embed_texts(["甲"])


@pytest.mark.parametrize("base_url", ["", "   ", None, "127.0.0.1:8081", "ftp://embedding.test",
                                      "http://", "http://embedding.test/embed?x=1"])
def test_invalid_base_url_rejected(base_url):
    with pytest.raises(EmbeddingServiceUnavailable):
        EmbeddingClient(base_url, transport=httpx.MockTransport(lambda _: pytest.fail("no request")))


def test_fetch_model_sha256_reads_health():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == BASE + "/health"
        return httpx.Response(200, json={"status": "ok", "model_sha256": PIN, "dim": DIM})

    assert client(handler).fetch_model_sha256() == PIN


@pytest.mark.parametrize("body", [
    {},
    {"model_sha256": None},
    {"model_sha256": ""},
    {"model_sha256": "abc"},
    {"model_sha256": "A" * 64},
    {"model_sha256": PIN, "dim": DIM + 1},
])
def test_fetch_model_sha256_rejects_invalid_health(body):
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    with pytest.raises(EmbeddingServiceUnavailable):
        client(handler).fetch_model_sha256()


def test_fetch_model_sha256_rejects_non_200_health():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"status": "loading", "model_sha256": PIN})

    with pytest.raises(EmbeddingServiceUnavailable, match="HTTP 503"):
        client(handler).fetch_model_sha256()


class QueryResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class CacheConnection:
    """Minimal SQLAlchemy Connection stand-in that records cache statements."""

    def __init__(self, rows=None, *, table_exists=True, vector_schema="public"):
        self.rows = dict(rows or {})
        self.table_exists = table_exists
        self.vector_schema = vector_schema
        self.selects = []
        self.inserts = []
        self.insert_sql = ""

    @staticmethod
    def _sql(statement) -> str:
        return " ".join(str(statement).split())

    def scalar(self, statement, parameters=None):
        sql = self._sql(statement)
        if "pg_extension" in sql:
            return f"{self.vector_schema}.halfvec(1024)" if self.vector_schema else None
        if "to_regclass" in sql:
            return "embedding_cache" if self.table_exists else None
        raise AssertionError(f"unexpected scalar: {sql}")

    def execute(self, statement, parameters=None):
        sql = self._sql(statement)
        if sql.startswith("SELECT"):
            hashes = parameters["content_hashes"]
            self.selects.append(list(hashes))
            assert parameters["model_sha256"] == PIN
            return QueryResult([(content_hash, json.dumps(self.rows[content_hash]))
                                for content_hash in hashes if content_hash in self.rows])
        if sql.startswith("INSERT INTO embedding_cache"):
            self.insert_sql = sql
            assert "ON CONFLICT (content_sha256, model_sha256) DO NOTHING" in sql
            self.inserts.extend(parameters if isinstance(parameters, list) else [parameters])
            return QueryResult([])
        raise AssertionError(f"unexpected execute: {sql}")


def cached(conn, handler, **overrides) -> CachedEmbeddingService:
    options = dict(expected_dim=DIM)
    return CachedEmbeddingService(conn, client(handler), PIN, **(options | overrides))


def test_cache_full_hit_issues_no_http():
    texts = ["条文甲", "条文乙", "条文甲"]
    conn = CacheConnection({
        content_sha256("条文甲"): [1.0, 0.0, 0.0, 0.0],
        content_sha256("条文乙"): [0.0, 1.0, 0.0, 0.0],
    })

    service = cached(conn, lambda _: pytest.fail("unexpected HTTP"))
    result = service.embed_texts(texts)

    assert result == [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]]
    assert conn.inserts == []
    assert service.last_stats == {"hits": 3, "misses": 0, "requested": 0}


def test_cache_partial_hit_requests_only_misses():
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json_request(request)
        payloads.append(body["inputs"])
        return httpx.Response(200, json=[vector(len(payloads)) for _ in body["inputs"]])

    conn = CacheConnection({content_sha256("乙"): [0.0, 1.0, 0.0, 0.0]})
    service = cached(conn, handler)
    result = service.embed_texts(["甲", "乙", "甲", "丙"])

    assert payloads == [["甲", "丙"]]
    assert result == [vector(1), [0.0, 1.0, 0.0, 0.0], vector(1), vector(1)]
    assert service.last_stats == {"hits": 1, "misses": 3, "requested": 2}
    assert [row["content_sha256"] for row in conn.inserts] == [
        content_sha256("甲"), content_sha256("丙")]


def test_cache_duplicate_texts_requested_once_and_written_once():
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json_request(request)
        payloads.append(body["inputs"])
        return httpx.Response(200, json=[vector() for _ in body["inputs"]])

    conn = CacheConnection()
    result = cached(conn, handler).embed_texts(["甲", "甲", "甲"])

    assert payloads == [["甲"]]
    assert result == [vector(), vector(), vector()]
    assert len(conn.inserts) == 1


def test_cache_write_uses_dynamic_vector_schema_and_on_conflict():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[vector()])

    conn = CacheConnection(vector_schema="wave01_isolated")
    cached(conn, handler).embed_texts(["甲"])

    assert "CAST(:emb AS wave01_isolated.halfvec(1024))" in conn.insert_sql
    assert "public.halfvec" not in conn.insert_sql
    assert conn.inserts[0]["content_sha256"] == content_sha256("甲")
    assert conn.inserts[0]["model_sha256"] == PIN
    assert conn.inserts[0]["dims"] == DIM
    assert json.loads(conn.inserts[0]["emb"]) == vector()


def test_cache_missing_table_raises_before_http():
    conn = CacheConnection(table_exists=False)

    with pytest.raises(EmbeddingServiceUnavailable, match="embedding_cache"):
        cached(conn, lambda _: pytest.fail("unexpected HTTP")).embed_texts(["甲"])


def test_cache_missing_vector_extension_raises_on_miss():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[vector()])

    conn = CacheConnection(vector_schema=None)

    with pytest.raises(EmbeddingServiceUnavailable, match="pgvector"):
        cached(conn, handler).embed_texts(["甲"])


def test_cache_rejects_invalid_cached_dimension():
    conn = CacheConnection({content_sha256("甲"): [1.0, 1.0, 1.0]})

    with pytest.raises(EmbeddingServiceUnavailable, match="dimension mismatch"):
        cached(conn, lambda _: pytest.fail("unexpected HTTP")).embed_texts(["甲"])


@pytest.mark.parametrize("pin", ["", "abc", "A" * 64])
def test_cache_rejects_invalid_model_pin(pin):
    with pytest.raises(EmbeddingServiceUnavailable):
        CachedEmbeddingService(CacheConnection(), client(lambda _: pytest.fail("no request")),
                               pin, expected_dim=DIM)
