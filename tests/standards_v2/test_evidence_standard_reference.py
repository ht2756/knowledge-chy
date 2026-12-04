"""P0-1 regression: optional standard references must pass TurnResponse validation."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import DataError, QueryCanceled

from app.api.cases import _evidence_ids_from
from app.main import create_app
from app.schemas.cases import EvidenceItemOut, TurnResponse
from app.services.standards_search_service import InvalidSearchInput


REFERENCE_EVIDENCE = {
    "evidence_id": None,
    "kind": "standard_reference",
    "title": "DB11/T 849-2021 第 5.2.10 条",
    "citation_label": "待核验参考（不可作依据）",
    "summary": "外墙裂缝的评定应结合裂缝宽度、深度及发展趋势综合判定。",
    "edition_code": "DB11/T 849-2021",
    "edition_status": "现行",
    "view": "clause",
    "clause_no": "5.2.10",
    "table_no": None,
    "parent_clause_no": None,
    "citable": False,
    "reference_only": True,
    "page_from": 12,
    "page_to": 13,
    "locator": {"edition_id": "DB11/T 849-2021", "clause_no": "5.2.10"},
    "score": 0.0168,
    "collapsed_count": 0,
    "folded_pages": [],
    "folded_page_from": None,
    "folded_page_to": None,
    "available": False,
    "pdf_available": False,
    "pdf_url": None,
}


def _turn_payload(evidence: list[dict]) -> dict:
    return {
        "turn_id": 0,
        "case_id": 1,
        "conversation_id": 1,
        "message_id": 1,
        "status": "asking",
        "intent": "new_case",
        "answer": "测试回答",
        "fact_version": 1,
        "evidence": evidence,
        # Persisted in turn_snapshot.response_json but not part of TurnResponse:
        "_report_sections": {},
        "_facts_summary": [],
        "_claims": [],
        "_building_alias": "测试楼",
    }


def test_evidence_item_accepts_standard_reference_without_token():
    item = EvidenceItemOut.model_validate(REFERENCE_EVIDENCE)
    assert item.evidence_id is None
    assert item.kind == "standard_reference"
    assert item.citable is False
    assert item.reference_only is True
    assert item.folded_pages == []
    assert item.locator is not None


def test_turn_response_accepts_reference_and_ignores_snapshot_extras():
    turn = TurnResponse.model_validate(_turn_payload([REFERENCE_EVIDENCE]))
    assert len(turn.evidence) == 1
    assert turn.evidence[0].kind == "standard_reference"


def test_evidence_ids_from_skips_optional_references():
    ids = _evidence_ids_from(
        [
            {"evidence_id": None},
            {"evidence_id": "ev-1"},
            {"kind": "standard_reference"},
            {"evidence_id": ""},
            object(),  # no evidence_id attribute
        ]
    )
    assert ids == ["ev-1"]


def test_global_error_handlers_map_input_errors():
    app = create_app()

    def _invalid_input():
        raise InvalidSearchInput("检索词包含非法控制字符")

    def _data_error():
        raise DataError("NUL not allowed")

    def _canceled():
        raise QueryCanceled("canceling statement due to statement timeout")

    app.add_api_route("/_test/invalid-input", _invalid_input, methods=["GET"])
    app.add_api_route("/_test/data-error", _data_error, methods=["GET"])
    app.add_api_route("/_test/canceled", _canceled, methods=["GET"])

    with TestClient(app) as client:
        assert client.get("/_test/invalid-input").status_code == 400
        assert client.get("/_test/data-error").status_code == 400
        assert client.get("/_test/canceled").status_code == 504


def test_s3_user_text_rejects_nul_but_allows_long_text(monkeypatch):
    import app.services.s3_qa as s3

    with pytest.raises(InvalidSearchInput):
        s3._validate_user_text("正常提问\x00含 NUL")

    long_text = "墙" * 1500
    assert s3._validate_user_text(long_text) == long_text
    # Newlines/tabs are normal in chat input and must not be treated as NUL.
    assert s3._validate_user_text("第一行\n第二行\t结束") == "第一行\n第二行\t结束"

    monkeypatch.setenv("S3_QA_MAX_INPUT_CHARS", "8")
    with pytest.raises(InvalidSearchInput):
        s3._validate_user_text("超过八个字符的提问")


class _Savepoint:
    def __init__(self):
        self.rolled_back = False
        self.committed = False

    def rollback(self):
        self.rolled_back = True

    def commit(self):
        self.committed = True


class _Conn:
    def __init__(self):
        self.savepoint = _Savepoint()

    def begin_nested(self):
        return self.savepoint


def test_reference_statement_timeout_degrades_to_empty(monkeypatch):
    import app.services.s3_qa as s3
    from sqlalchemy.exc import OperationalError

    conn = _Conn()
    monkeypatch.setattr(s3, "has_ready_standards_index", lambda _c: True)

    def _timeout(*_a, **_k):
        raise OperationalError(
            "SELECT ...", {}, QueryCanceled("canceling statement due to statement timeout")
        )

    monkeypatch.setattr(s3, "search_standards_hybrid", _timeout)
    items, timed_out = s3._build_standard_reference_evidence(
        conn, org_code="test", query="外墙裂缝如何评定", track=None, edition_ids=None
    )
    assert items == [] and timed_out is True
    assert conn.savepoint.rolled_back is True


def test_reference_embedding_failure_still_propagates(monkeypatch):
    import app.services.s3_qa as s3
    from core.retrieval.embedding_client import EmbeddingServiceUnavailable

    conn = _Conn()
    monkeypatch.setattr(s3, "has_ready_standards_index", lambda _c: True)

    def _down(*_a, **_k):
        raise EmbeddingServiceUnavailable("down")

    monkeypatch.setattr(s3, "search_standards_hybrid", _down)
    with pytest.raises(EmbeddingServiceUnavailable):
        s3._build_standard_reference_evidence(
            conn, org_code="test", query="外墙裂缝如何评定", track=None, edition_ids=None
        )
    assert conn.savepoint.rolled_back is True


def test_reference_skips_items_already_in_formal_clause_set(monkeypatch):
    import app.services.s3_qa as s3

    conn = _Conn()
    monkeypatch.setattr(s3, "has_ready_standards_index", lambda _c: True)
    monkeypatch.setattr(
        s3,
        "search_standards_hybrid",
        lambda *_a, **_k: {
            "items": [
                {
                    "edition_id": "DB11/T 849-2021",
                    "clause_no": "5.2.10",
                    "heading": "第 5.2.10 条",
                    "text": "外墙裂缝评定",
                    "collapsed_count": 2,
                    "folded_pages": [[13, 14]],
                    "folded_page_from": 13,
                    "folded_page_to": 14,
                }
            ]
        },
    )
    items, timed_out = s3._build_standard_reference_evidence(
        conn,
        org_code="test",
        query="外墙裂缝如何评定",
        track=None,
        edition_ids=None,
        exclude_clause_keys={("DB11/T 849-2021", "5.2.10")},
    )
    assert items == [] and timed_out is False

    kept, _ = s3._build_standard_reference_evidence(
        conn,
        org_code="test",
        query="外墙裂缝如何评定",
        track=None,
        edition_ids=None,
        exclude_clause_keys=set(),
    )
    assert kept[0]["collapsed_count"] == 2
    assert kept[0]["folded_pages"] == [[13, 14]]
    assert kept[0]["folded_page_from"] == 13
    assert kept[0]["folded_page_to"] == 14
