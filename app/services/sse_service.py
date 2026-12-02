"""Async SSE streaming service using short-lived DB reads (never holding connections across heartbeats)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

from app.config import get_settings
from app.db import run_db_read
from app.repo.case_repo import list_case_events_since, verify_user_and_case_access
from app.services.auth import SessionUser


def _format_sse_frame(
    *,
    event_name: str,
    data: dict[str, Any],
    event_id: int | None = None,
) -> str:
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {int(event_id)}")
    lines.append(f"event: {event_name}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    lines.append("")
    return "\n".join(lines) + "\n"


def parse_last_event_id(raw: str | None) -> tuple[int, bool]:
    """Parse ``Last-Event-ID`` into ``(cursor, is_valid)``."""
    if raw is None or not str(raw).strip():
        return 0, True
    try:
        parsed = int(str(raw).strip())
    except ValueError:
        return 0, False
    if parsed < 0:
        return 0, False
    return parsed, True


async def stream_case_events(
    *,
    case_id: int,
    current_user: SessionUser,
    last_event_id_raw: str | None = None,
    max_events: int | None = None,
) -> AsyncIterator[str]:
    """Yield committed ``case_event`` SSE frames strictly scoped to ``case_id``.

    Uses ``run_db_read`` for every short poll so DB connections are released
    before yielding or sleeping, keeping the asyncio event loop non-blocking.
    """
    settings = get_settings()
    poll_interval = max(0.05, float(settings.sse_poll_interval_seconds))
    heartbeat_interval = max(0.2, float(settings.sse_heartbeat_seconds))

    cursor, valid_last_id = parse_last_event_id(last_event_id_raw)
    resync_checked = False
    emitted_count = 0
    last_heartbeat_at = time.monotonic()

    if not valid_last_id:
        yield _format_sse_frame(
            event_name="snapshot_resync",
            data={
                "case_id": case_id,
                "reason": "invalid_last_event_id",
                "message": "Last-Event-ID 无效，请重新拉取事项快照",
            },
        )
        resync_checked = True
        emitted_count += 1
        if max_events is not None and emitted_count >= max_events:
            return

    while True:
        def _poll_once(conn: Any) -> dict[str, Any]:
            authorized = verify_user_and_case_access(
                conn,
                user_id=current_user.user_id,
                org_code=current_user.org_code,
                case_id=case_id,
            )
            if not authorized:
                return {"authorized": False, "events": [], "min_id": None, "max_id": None}
            events, min_id, max_id = list_case_events_since(
                conn,
                case_id=case_id,
                after_event_id=cursor,
                limit=100,
            )
            return {
                "authorized": True,
                "events": events,
                "min_id": min_id,
                "max_id": max_id,
            }

        snapshot = await run_db_read(_poll_once)

        if not snapshot["authorized"]:
            yield _format_sse_frame(
                event_name="access_revoked",
                data={
                    "case_id": case_id,
                    "reason": "access_revoked",
                    "message": "会话权限已失效或事项不可访问，已终止事件订阅",
                },
            )
            return

        min_id = snapshot["min_id"]
        max_id = snapshot["max_id"]
        if not resync_checked:
            resync_checked = True
            history_unavailable = False
            if cursor > 0:
                if min_id is not None and cursor < min_id:
                    history_unavailable = True
                elif max_id is not None and cursor > max_id:
                    history_unavailable = True
                elif min_id is None and cursor > 0:
                    history_unavailable = True
            if history_unavailable:
                cursor = int(max_id) if max_id is not None else 0
                yield _format_sse_frame(
                    event_name="snapshot_resync",
                    data={
                        "case_id": case_id,
                        "reason": "history_unavailable",
                        "message": "断点事件历史不可补发，请重新获取 GET /cases/{id} 快照",
                    },
                )
                emitted_count += 1
                if max_events is not None and emitted_count >= max_events:
                    return
                continue

        events = snapshot["events"]
        if events:
            for ev in events:
                eid = int(ev["event_id"])
                cursor = max(cursor, eid)
                detail = dict(ev.get("detail") or {})
                event_type = str(detail.get("event_type") or f"case_{ev['to_status']}")
                payload = {
                    "event_id": eid,
                    "case_id": int(ev["case_id"]),
                    "event_type": event_type,
                    "from_status": ev.get("from_status"),
                    "to_status": str(ev["to_status"]),
                    "fact_version": detail.get("fact_version"),
                    "actor": str(ev["actor"]),
                    "detail": detail,
                    "created_at": ev["created_at"].isoformat() if ev.get("created_at") else None,
                }
                yield _format_sse_frame(event_name=event_type, data=payload, event_id=eid)
                emitted_count += 1
                if max_events is not None and emitted_count >= max_events:
                    return
            last_heartbeat_at = time.monotonic()

        now = time.monotonic()
        if now - last_heartbeat_at >= heartbeat_interval:
            last_heartbeat_at = now
            yield _format_sse_frame(
                event_name="heartbeat",
                data={"case_id": case_id, "ts": int(time.time())},
            )
            emitted_count += 1
            if max_events is not None and emitted_count >= max_events:
                return

        await asyncio.sleep(poll_interval)
