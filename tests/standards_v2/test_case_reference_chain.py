"""P0-1 full-chain regression: messages with a standard reference returns 200 and
the persisted snapshot can be read back via GET /cases/{id}."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.deps import get_current_user
from app.db import get_engine
from app.main import create_app
from app.services.auth import SessionUser
from app.services.standards_search_service import has_ready_standards_index


REFERENCE_ITEM = {
    "heading": "第 5.2.10 条",
    "text": "外墙裂缝的评定应结合裂缝宽度、深度及发展趋势综合判定。",
    "edition_id": "DB11/T 849-2021",
    "edition_status": "现行",
    "view": "clause",
    "clause_no": "5.2.10",
    "table_no": None,
    "parent_clause_no": None,
    "page_from": 12,
    "page_to": 12,
    "locator": {"edition_id": "DB11/T 849-2021", "clause_no": "5.2.10"},
    "score": 0.016,
    "collapsed_count": 1,
    "folded_pages": [[13, 14]],
    "folded_page_from": 13,
    "folded_page_to": 14,
}


@pytest.fixture(scope="module")
def engine():
    eng = get_engine()
    try:
        with eng.connect() as conn:
            conn.scalar(text("SELECT 1"))
            if not has_ready_standards_index(conn):
                pytest.skip("no ready standards vector index")
            active = conn.scalar(
                text(
                    """SELECT 1 FROM governance_publish p
                       WHERE p.status = 'published'
                         AND EXISTS (
                             SELECT 1 FROM published_timeline_snapshot s
                             WHERE s.publish_id = p.publish_id
                         )
                       LIMIT 1"""
                )
            )
            if not active:
                pytest.skip("no published timeline snapshot")
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"PostgreSQL is unavailable: {exc}")
    return eng


def _cleanup_case(engine, case_id: int) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM report_revision WHERE case_id = :cid"), {"cid": case_id}
        )
        conn.execute(
            text("DELETE FROM turn_snapshot WHERE case_id = :cid"), {"cid": case_id}
        )
        conn.execute(
            text("DELETE FROM assessment_case WHERE case_id = :cid"), {"cid": case_id}
        )


def test_messages_with_reference_round_trip(monkeypatch, engine):
    import app.services.s3_qa as s3

    monkeypatch.setattr(
        s3,
        "search_standards_hybrid",
        lambda *_a, **_k: {"items": [dict(REFERENCE_ITEM)]},
    )

    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SessionUser(
        1, "test", "01029", "admin"
    )
    case_id: int | None = None
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/v1/cases",
                json={
                    "tracks": ["repair_fund"],
                    "case_mode": "new_case",
                    "initial_description": "外墙裂缝如何评定",
                },
            )
            assert created.status_code == 201, created.text
            case_id = int(created.json()["case_id"])

            conv = client.post(f"/api/v1/cases/{case_id}/conversations")
            assert conv.status_code == 201, conv.text
            conversation_id = int(conv.json()["conversation_id"])

            sent = client.post(
                f"/api/v1/conversations/{conversation_id}/messages",
                json={
                    "client_msg_id": f"p0-ref-{uuid4().hex}",
                    "text": "外墙裂缝如何评定",
                },
            )
            assert sent.status_code == 200, sent.text
            body = sent.json()
            refs = [e for e in body["evidence"] if e.get("kind") == "standard_reference"]
            assert refs, body["evidence"]
            assert refs[0]["evidence_id"] is None
            assert refs[0]["citable"] is False
            assert refs[0]["reference_only"] is True
            assert refs[0]["collapsed_count"] == 1
            assert refs[0]["folded_pages"] == [[13, 14]]
            assert body["sections_preview"].get("reference_clauses")
            section_item = body["sections_preview"]["reference_clauses"]["items"][0]
            assert section_item["folded_pages"] == [[13, 14]]

            detail = client.get(f"/api/v1/cases/{case_id}")
            assert detail.status_code == 200, detail.text
            latest = detail.json()["latest_turn"]
            assert latest is not None
            assert any(
                e.get("kind") == "standard_reference" for e in latest["evidence"]
            )
    finally:
        app.dependency_overrides.clear()
        if case_id is not None:
            _cleanup_case(engine, case_id)


def test_messages_with_nul_returns_400(engine):
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SessionUser(
        1, "test", "01029", "admin"
    )
    case_id: int | None = None
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/v1/cases",
                json={"tracks": ["repair_fund"], "case_mode": "new_case"},
            )
            assert created.status_code == 201, created.text
            case_id = int(created.json()["case_id"])
            conv = client.post(f"/api/v1/cases/{case_id}/conversations")
            assert conv.status_code == 201, conv.text
            conversation_id = int(conv.json()["conversation_id"])
            sent = client.post(
                f"/api/v1/conversations/{conversation_id}/messages",
                json={
                    "client_msg_id": f"p0-nul-{uuid4().hex}",
                    "text": "外墙裂缝\x00如何评定",
                },
            )
            assert sent.status_code == 400, sent.text
    finally:
        app.dependency_overrides.clear()
        if case_id is not None:
            _cleanup_case(engine, case_id)


def test_long_multiline_message_sanitizes_reference_query(monkeypatch, engine):
    """Chat messages are not search queries: whitespace is collapsed and the
    optional reference lookup is capped, so a long multi-line question must not
    turn into a 400 from the 300-char search input guard."""
    import app.services.s3_qa as s3

    seen: dict[str, str] = {}

    def fake_search(_conn, **kwargs):
        seen["q"] = kwargs.get("q")
        return {"items": []}

    monkeypatch.setattr(s3, "search_standards_hybrid", fake_search)
    long_text = ("外墙裂缝如何评定\n" + "请结合规范条文说明。\n" * 40).strip()
    assert 300 < len(long_text) < 4000

    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SessionUser(
        1, "test", "01029", "admin"
    )
    case_id: int | None = None
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/v1/cases",
                json={"tracks": ["repair_fund"], "case_mode": "new_case"},
            )
            assert created.status_code == 201, created.text
            case_id = int(created.json()["case_id"])
            conv = client.post(f"/api/v1/cases/{case_id}/conversations")
            assert conv.status_code == 201, conv.text
            conversation_id = int(conv.json()["conversation_id"])
            sent = client.post(
                f"/api/v1/conversations/{conversation_id}/messages",
                json={
                    "client_msg_id": f"p0-long-{uuid4().hex}",
                    "text": long_text,
                },
            )
            assert sent.status_code == 200, sent.text
            assert seen.get("q"), "optional reference lookup was not invoked"
            assert "\n" not in seen["q"]
            assert len(seen["q"]) <= 300
    finally:
        app.dependency_overrides.clear()
        if case_id is not None:
            _cleanup_case(engine, case_id)
