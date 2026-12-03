"""Repository queries for sanitized org-scoped buildings and pinned publish_id snapshots."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from app.config import get_settings
from app.repo.evidence_repo import (
    PublishVersionUnavailableError,
    ensure_clause_evidence_token,
    ensure_excel_cell_evidence_token,
    extract_272_cited_clauses,
    get_verified_clauses_for_edition,
    is_safe_excel_cell,
)
from app.services.auth import is_all_org_access

# Historical columns highlighted in S0-A / S0-B
from core.evidence_cells import HIGHLIGHT_CELL_COLS, CONTEXT_CELL_COLS
from core.report import resolve_abolished_edition_notices

ORDERED_CELL_COLS = HIGHLIGHT_CELL_COLS + CONTEXT_CELL_COLS

_INT_RE = re.compile(r"\d+")


def _s0_source_coords() -> tuple[str, str, int]:
    settings = get_settings()
    default = (
        "4a6ec02bc43fe483f20a44c4b8666e604dfdd17d52cb968758226541ef50aff0",
        "Sheet1",
        9,
    )
    path: Path = settings.s0_fixture_path
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        src = data.get("source", {})
        return (
            str(src.get("file_sha256") or default[0]),
            str(src.get("sheet_name") or default[1]),
            int(src.get("row_no") or default[2]),
        )
    except Exception:
        return default


def resolve_active_publish_id(conn: Connection) -> int | None:
    """Return latest published governance_publish.publish_id that exists in snapshot."""
    row = conn.execute(
        text(
            """
            SELECT gp.publish_id
            FROM governance_publish gp
            WHERE gp.status = 'published'
              AND EXISTS (
                  SELECT 1
                  FROM published_timeline_snapshot pts
                  WHERE pts.publish_id = gp.publish_id
              )
            ORDER BY gp.publish_id DESC
            LIMIT 1
            """
        )
    ).first()
    return int(row[0]) if row is not None else None


def assert_publish_snapshot_exists(conn: Connection, publish_id: int | None) -> int:
    """Verify pinned publish_id has snapshot rows; fail closed with 409-mapped error if not."""
    if publish_id is None:
        raise PublishVersionUnavailableError("评估事项未绑定有效的治理发布版本号（publish_id）")
    pid = int(publish_id)
    exists = conn.execute(
        text(
            """
            SELECT 1
            FROM published_timeline_snapshot
            WHERE publish_id = :publish_id
            LIMIT 1
            """
        ),
        {"publish_id": pid},
    ).first()
    if exists is None:
        raise PublishVersionUnavailableError(
            f"治理发布快照 publish_id={pid} 不可用或已失效，已阻断回退读取当前版本"
        )
    return pid


def resolve_s0_building_id(
    conn: Connection,
    org_code: str,
    *,
    publish_id: int,
) -> int | None:
    """Dynamically locate the S0 pilot building_id from the given publish_id snapshot."""
    sha, sheet, row_no = _s0_source_coords()
    params: dict[str, Any] = {
        "publish_id": publish_id,
        "sha": sha,
        "sheet": sheet,
        "row_no": row_no,
    }
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND pts.org_scope = 'assigned' AND pts.org_code = :org_code"
        params["org_code"] = org_code
    row = conn.execute(
        text(
            f"""
            SELECT pts.building_id
            FROM published_timeline_snapshot pts
            WHERE pts.publish_id = :publish_id
              {org_sql}
              AND pts.source_sha256 = :sha
              AND pts.sheet = :sheet
              AND pts.row_no = :row_no
            LIMIT 1
            """
        ),
        params,
    ).first()
    return int(row[0]) if row is not None and row[0] is not None else None


def _parse_int(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, int):
        return val
    m = _INT_RE.search(str(val))
    return int(m.group(0)) if m else None


def _extract_attrs_from_payload(
    payload: list[dict[str, Any]] | None,
    fallback_row: dict[str, Any] | None = None,
) -> tuple[str | None, int | None, int | None, str | None]:
    by_col = {
        str(item.get("col_letter", "")).upper().strip(): item.get("value")
        for item in (payload or [])
        if item.get("value") is not None and str(item.get("value")).strip() != ""
    }
    struct = str(by_col["O"]).strip() if "O" in by_col else (fallback_row or {}).get("structure_type")
    year = _parse_int(by_col.get("P")) or (fallback_row or {}).get("build_year")
    floors = _parse_int(by_col.get("I")) or (fallback_row or {}).get("floors_count")
    category = str(by_col["R"]).strip() if "R" in by_col else (fallback_row or {}).get("building_category")
    return struct, year, floors, category


def format_masked_aliases(
    *,
    building_id: int,
    build_year: int | None,
    floors_count: int | None,
    structure_type: str | None,
    is_s0_pilot: bool,
    zhuang_id: str | None = None,
    unique_code: str | None = None,
    address: str | None = None,
) -> tuple[str, str]:
    """Build building alias strings; uses real building code & address in internal unmasked mode."""
    year_txt = f"{build_year}年建" if build_year else "年代未知"
    floors_txt = f"{floors_count}层" if floors_count else "层数未知"
    struct_txt = structure_type.strip() if structure_type else "结构未知"
    if get_settings().internal_unmasked_mode:
        code = str(zhuang_id or unique_code or f"#{building_id}").strip()
        addr = (address or "").strip()
        short_alias = f"{addr}（编号 {code}）" if addr else f"编号 {code}"
    else:
        short_alias = "试点 A 楼" if is_s0_pilot else f"楼幢 #{building_id}"
    full_alias = f"{short_alias}｜{year_txt} · {floors_txt} · {struct_txt}"
    return full_alias, short_alias


def get_building_summary(
    conn: Connection,
    *,
    building_id: int,
    org_code: str,
    publish_id: int | None = None,
    strict_snapshot: bool = False,
) -> dict[str, Any] | None:
    """Fetch an org-scoped building summary strictly from published_timeline_snapshot."""
    if publish_id is not None:
        pid = assert_publish_snapshot_exists(conn, publish_id)
    else:
        pid_opt = resolve_active_publish_id(conn)
        if pid_opt is None:
            return None
        pid = assert_publish_snapshot_exists(conn, pid_opt)

    s0_bid = resolve_s0_building_id(conn, org_code, publish_id=pid)
    params: dict[str, Any] = {"publish_id": pid, "building_id": building_id}
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND pts.org_scope = 'assigned' AND pts.org_code = :org_code"
        params["org_code"] = org_code
    rows = conn.execute(
        text(
            f"""
            SELECT
                pts.building_id,
                pts.track,
                pts.detection_date,
                pts.payload,
                b.zhuang_id,
                b.unique_code,
                b.address,
                b.address_norm,
                b.structure_type,
                b.build_year,
                b.floors_count,
                b.building_category
            FROM published_timeline_snapshot pts
            LEFT JOIN buildings b ON b.building_id = pts.building_id
            WHERE pts.publish_id = :publish_id
              AND pts.building_id = :building_id
              {org_sql}
            ORDER BY (pts.detection_date IS NULL) ASC, pts.detection_date DESC, pts.row_no ASC
            """
        ),
        params,
    ).mappings().all()

    if not rows:
        if strict_snapshot:
            raise PublishVersionUnavailableError(
                f"楼幢 #{building_id} 在治理发布快照 publish_id={pid} 中不存在或不可恢复"
            )
        return None

    first = dict(rows[0])
    struct, year, floors, category = _extract_attrs_from_payload(
        first.get("payload"),
        fallback_row=first,
    )
    tracks = sorted({str(r["track"]) for r in rows})
    known_dates = [r["detection_date"] for r in rows if r["detection_date"] is not None]
    latest = max(known_dates) if known_dates else None
    is_s0 = s0_bid is not None and int(building_id) == s0_bid
    unmasked = get_settings().internal_unmasked_mode
    zid = str(first.get("zhuang_id") or "").strip() or None
    ucode = str(first.get("unique_code") or "").strip() or None
    addr = str(first.get("address") or "").strip() or None
    bcode = (zid or ucode or f"#{building_id}") if unmasked else None
    alias, short_alias = format_masked_aliases(
        building_id=int(building_id),
        build_year=year,
        floors_count=floors,
        structure_type=struct,
        is_s0_pilot=is_s0,
        zhuang_id=zid,
        unique_code=ucode,
        address=addr,
    )
    return {
        "building_id": int(building_id),
        "building_alias": alias,
        "short_alias": short_alias,
        "building_code": bcode,
        "zhuang_id": zid if unmasked else None,
        "unique_code": ucode if unmasked else None,
        "address": addr if unmasked else None,
        "display_name": short_alias if unmasked else None,
        "structure_type": struct,
        "build_year": year,
        "floors_count": floors,
        "building_category": category,
        "tracks": tracks,
        "event_count": len(rows),
        "known_date_count": len(known_dates),
        "unknown_date_count": len(rows) - len(known_dates),
        "latest_detection_date": latest.isoformat() if latest is not None else None,
        "is_s0_pilot": is_s0,
        "publish_id": pid,
    }


def search_buildings(
    conn: Connection,
    *,
    org_code: str,
    q: str = "",
    track: str | None = None,
    limit: int | None = 50,
) -> list[dict[str, Any]]:
    """Search org-scoped buildings (or all buildings for '*' full access)."""
    pid = resolve_active_publish_id(conn)
    if pid is None:
        return []
    assert_publish_snapshot_exists(conn, pid)
    s0_bid = resolve_s0_building_id(conn, org_code, publish_id=pid)
    q_clean = (q or "").strip()

    where_extra = []
    params: dict[str, Any] = {"publish_id": pid}
    if not is_all_org_access(org_code):
        where_extra.append("pts.org_scope = 'assigned'")
        where_extra.append("pts.org_code = :org_code")
        params["org_code"] = org_code
    if track and track.strip() and track.strip().lower() != "all":
        where_extra.append("pts.track = :track")
        params["track"] = track.strip()

    extra_sql = (" AND " + " AND ".join(where_extra)) if where_extra else ""
    rows = conn.execute(
        text(
            f"""
            SELECT
                pts.building_id,
                b.zhuang_id,
                b.unique_code,
                b.address,
                b.address_norm,
                b.structure_type,
                b.build_year,
                b.floors_count,
                b.building_category,
                array_agg(DISTINCT pts.track ORDER BY pts.track) AS tracks,
                count(*) AS event_count,
                count(pts.detection_date) AS known_date_count,
                count(*) - count(pts.detection_date) AS unknown_date_count,
                max(pts.detection_date) AS latest_detection_date,
                string_agg(DISTINCT COALESCE(pts.damage_desc, ''), ' ') AS damage_concat,
                string_agg(DISTINCT COALESCE(pts.suggestion, ''), ' ') AS suggestion_concat,
                (array_agg(pts.payload ORDER BY pts.detection_date DESC NULLS LAST, pts.row_no ASC))[1] AS sample_payload
            FROM published_timeline_snapshot pts
            LEFT JOIN buildings b ON b.building_id = pts.building_id
            WHERE pts.publish_id = :publish_id
              {extra_sql}
            GROUP BY pts.building_id, b.zhuang_id, b.unique_code, b.address, b.address_norm, b.structure_type, b.build_year, b.floors_count, b.building_category
            ORDER BY
                CASE WHEN pts.building_id = :s0_bid THEN 0 ELSE 1 END,
                (count(*) - count(pts.detection_date)) DESC,
                max(pts.detection_date) DESC NULLS LAST,
                pts.building_id ASC
            """
        ),
        {**params, "s0_bid": s0_bid or -1},
    ).mappings().all()

    range_match = re.fullmatch(r"(\d{4})\s*[-~到至]\s*(\d{4})", q_clean)
    year_match = re.fullmatch(r"(\d{4})", q_clean)
    id_match = re.fullmatch(r"#?(\d+)", q_clean) if not year_match else None

    unmasked = get_settings().internal_unmasked_mode
    results: list[dict[str, Any]] = []
    for row in rows:
        bid = int(row["building_id"])
        is_s0 = s0_bid is not None and bid == s0_bid
        zid = str(row.get("zhuang_id") or "").strip() or None
        ucode = str(row.get("unique_code") or "").strip() or None
        addr = str(row.get("address") or "").strip() or None
        addr_norm = str(row.get("address_norm") or "").strip() or None
        bcode = (zid or ucode or f"#{bid}") if unmasked else None
        struct, year, floors, category = _extract_attrs_from_payload(
            row.get("sample_payload"),
            fallback_row=dict(row),
        )
        alias, short_alias = format_masked_aliases(
            building_id=bid,
            build_year=year,
            floors_count=floors,
            structure_type=struct,
            is_s0_pilot=is_s0,
            zhuang_id=zid,
            unique_code=ucode,
            address=addr,
        )
        unk_cnt = int(row["unknown_date_count"])
        if q_clean:
            matched = False
            q_low = q_clean.lower()
            if range_match and year is not None:
                y1, y2 = int(range_match.group(1)), int(range_match.group(2))
                matched = min(y1, y2) <= int(year) <= max(y1, y2)
            elif year_match and year is not None:
                matched = int(year) == int(year_match.group(1))
            elif id_match:
                matched = bid == int(id_match.group(1))
            elif q_clean in {"日期未知", "未知日期"}:
                matched = unk_cnt > 0

            if not matched:
                searchable_parts = [
                    alias,
                    short_alias,
                    str(struct or ""),
                    str(category or ""),
                    " ".join(row["tracks"] or []),
                    str(row["damage_concat"] or ""),
                    str(row["suggestion_concat"] or ""),
                ]
                if unmasked:
                    searchable_parts.extend([
                        str(zid or ""),
                        str(ucode or ""),
                        str(addr or ""),
                        str(addr_norm or ""),
                        str(bid),
                    ])
                searchable = " ".join(searchable_parts).lower()
                matched = q_low in searchable
            if not matched:
                continue

        latest = row["latest_detection_date"]
        results.append(
            {
                "building_id": bid,
                "building_alias": alias,
                "short_alias": short_alias,
                "building_code": bcode,
                "zhuang_id": zid if unmasked else None,
                "unique_code": ucode if unmasked else None,
                "address": addr if unmasked else None,
                "display_name": short_alias if unmasked else None,
                "structure_type": struct,
                "build_year": year,
                "floors_count": floors,
                "building_category": category,
                "tracks": list(row["tracks"] or []),
                "event_count": int(row["event_count"]),
                "known_date_count": int(row["known_date_count"]),
                "unknown_date_count": unk_cnt,
                "latest_detection_date": latest.isoformat() if latest is not None else None,
                "is_s0_pilot": is_s0,
                "publish_id": pid,
            }
        )
        if limit is not None and len(results) >= limit:
            break
    return results


def _build_cell_citations(
    conn: Connection,
    *,
    payload: list[dict[str, Any]],
    publish_id: int,
    batch_id: int,
    sheet: str,
    row_no: int,
    source_file: str,
    source_sha256: str,
    org_code: str,
    building_id: int,
    case_id: int | None = None,
) -> list[dict[str, Any]]:
    by_col: dict[str, dict[str, Any]] = {}
    for item in payload or []:
        col_letter = str(item.get("col_letter", "")).upper().strip()
        header = item.get("header")
        val = item.get("value")
        if not col_letter or val is None or str(val).strip() == "":
            continue
        if not is_safe_excel_cell(col_letter, header):
            continue
        by_col[col_letter] = item

    ordered_cols = [c for c in ORDERED_CELL_COLS if c in by_col]
    for c in sorted(by_col):
        if c not in ordered_cols:
            ordered_cols.append(c)

    citations: list[dict[str, Any]] = []
    for col in ordered_cols:
        item = by_col[col]
        coord = f"{col}{row_no}"
        ev_id = ensure_excel_cell_evidence_token(
            conn,
            org_code=org_code,
            building_id=building_id,
            case_id=case_id,
            publish_id=publish_id,
            batch_id=batch_id,
            sheet=sheet,
            row_no=row_no,
            col_letter=col,
            source_file=source_file,
            source_sha256=source_sha256,
        )
        citations.append(
            {
                "cell": coord,
                "col_letter": col,
                "header": item.get("header"),
                "value": item.get("value"),
                "evidence_id": ev_id,
            }
        )
    return citations


def get_building_timeline(
    conn: Connection,
    *,
    building_id: int,
    org_code: str,
    track: str | None = None,
    case_id: int | None = None,
    publish_id: int | None = None,
    strict_snapshot: bool = False,
) -> dict[str, Any] | None:
    """Query published timeline strictly from published_timeline_snapshot for publish_id."""
    if publish_id is not None:
        pid = assert_publish_snapshot_exists(conn, publish_id)
    else:
        pid_opt = resolve_active_publish_id(conn)
        if pid_opt is None:
            return None
        pid = assert_publish_snapshot_exists(conn, pid_opt)

    summary = get_building_summary(
        conn,
        building_id=building_id,
        org_code=org_code,
        publish_id=pid,
        strict_snapshot=strict_snapshot,
    )
    if summary is None:
        return None

    track_clean = track.strip() if track and track.strip() and track.strip().lower() != "all" else None
    params: dict[str, Any] = {
        "publish_id": pid,
        "building_id": building_id,
    }
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND pts.org_scope = 'assigned' AND pts.org_code = :org_code"
        params["org_code"] = org_code
    track_sql = ""
    if track_clean:
        track_sql = " AND pts.track = :track"
        params["track"] = track_clean

    rows = conn.execute(
        text(
            f"""
            SELECT
                pts.building_id,
                pts.track,
                pts.detection_date,
                pts.editions_raw,
                pts.editions,
                pts.edition_era,
                pts.grade_code,
                pts.grade_raw,
                pts.source_column,
                pts.mapping_status,
                pts.defect_tags,
                pts.suggestion,
                pts.edition_matches_matrix,
                pts.batch_id,
                pts.appraisal_name,
                pts.appraisal_type,
                pts.project_type,
                pts.damage_desc,
                pts.conclusion_raw,
                pts.sheet,
                pts.row_no,
                pts.payload,
                pts.source_file,
                pts.source_sha256
            FROM published_timeline_snapshot pts
            WHERE pts.publish_id = :publish_id
              AND pts.building_id = :building_id
              {org_sql}
              {track_sql}
            ORDER BY
                (pts.detection_date IS NULL) ASC,
                pts.detection_date ASC,
                pts.row_no ASC
            """
        ),
        params,
    ).mappings().all()

    known_events: list[dict[str, Any]] = []
    unknown_events: list[dict[str, Any]] = []
    all_std_citations: dict[str, dict[str, Any]] = {}

    verified_272 = get_verified_clauses_for_edition(
        conn,
        edition_id="京建发〔2010〕272号",
        clause_nos=["1.2", "2.1", "2.2", "2.3", "4.5.1", "4.5.3"],
    )
    verified_map = {c["clause_no"]: c for c in verified_272}

    for r in rows:
        det_date = r["detection_date"]
        row_no = int(r["row_no"])
        sheet = str(r["sheet"])
        batch_id = int(r["batch_id"])
        source_file = Path(str(r["source_file"])).name
        source_sha256 = str(r["source_sha256"])

        cell_citations = _build_cell_citations(
            conn,
            payload=list(r["payload"] or []),
            publish_id=pid,
            batch_id=batch_id,
            sheet=sheet,
            row_no=row_no,
            source_file=source_file,
            source_sha256=source_sha256,
            org_code=org_code,
            building_id=building_id,
            case_id=case_id,
        )

        event_std_citations: list[dict[str, Any]] = []
        editions = list(r["editions"] or [])
        if "京建发〔2010〕272号" in editions or r["track"] == "repair_fund":
            h_val = next(
                (str(c["value"] or "") for c in cell_citations if c["col_letter"] == "H"),
                "",
            )
            ah_val = next(
                (str(c["value"] or "") for c in cell_citations if c["col_letter"] == "AH"),
                "",
            )
            cited_in_cells = extract_272_cited_clauses(
                h_val,
                ah_val,
                editions=editions,
                valid_clauses=set(verified_map.keys()),
            )
            ordered_nos = cited_in_cells + [
                no for no in ["1.2", "2.1", "2.2", "2.3", "4.5.1", "4.5.3"]
                if no not in cited_in_cells
            ]
            for cno in ordered_nos:
                cinfo = verified_map.get(cno)
                if not cinfo:
                    continue
                label = "当年引用" if cno in cited_in_cells else "核查对照条文（未确认当年引用或本案适用）"
                ev_id = ensure_clause_evidence_token(
                    conn,
                    org_code=org_code,
                    building_id=building_id,
                    case_id=case_id,
                    edition_id="京建发〔2010〕272号",
                    clause_no=cno,
                    citation_label=label,
                )
                page_from = cinfo["page_from"]
                pdf_ok = bool(cinfo["pdf_available"])
                sc = {
                    "evidence_id": ev_id,
                    "edition_code": "京建发〔2010〕272号",
                    "clause_no": cno,
                    "text_part": cinfo["text_part"],
                    "heading": cinfo["heading"],
                    "page_from": page_from if pdf_ok else None,
                    "page_to": cinfo["page_to"] if pdf_ok else None,
                    "citation_label": label,
                    "pdf_available": pdf_ok,
                    "pdf_url": (
                        f"/api/v1/evidence/{ev_id}/pdf#page={page_from}"
                        if (pdf_ok and page_from)
                        else None
                    ),
                }
                event_std_citations.append(sc)
                all_std_citations[ev_id] = sc

        ev_dict = {
            "event_key": f"ev_{pid}_{r['track']}_{batch_id}_{row_no}",
            "detection_date": det_date.isoformat() if det_date is not None else None,
            "date_unknown": det_date is None,
            "track": str(r["track"]),
            "grade_code": r["grade_code"],
            "grade_raw": r["grade_raw"],
            "source_column": r["source_column"],
            "mapping_status": str(r["mapping_status"]),
            "editions_raw": list(r["editions_raw"] or []),
            "editions": editions,
            "edition_era": r["edition_era"],
            "edition_matches_matrix": r["edition_matches_matrix"],
            "defect_tags": list(r["defect_tags"] or []),
            "suggestion": r["suggestion"],
            "appraisal_name": r["appraisal_name"],
            "appraisal_type": r["appraisal_type"],
            "project_type": r["project_type"],
            "damage_desc": r["damage_desc"],
            "conclusion_raw": r["conclusion_raw"],
            "sheet": sheet,
            "row_no": row_no,
            "source_file": source_file,
            "source_sha256": source_sha256,
            "cell_citations": cell_citations,
            "standard_citations": event_std_citations,
            "abolished_notices": resolve_abolished_edition_notices(
                list(editions) + list(r["editions_raw"] or [])
            ),
        }
        if det_date is not None:
            known_events.append(ev_dict)
        else:
            unknown_events.append(ev_dict)

    target_tracks = [track_clean] if track_clean else (list(summary["tracks"]) or ["repair_fund", "safety"])
    app_ed_rows = conn.execute(
        text(
            """
            SELECT
                tsr.track,
                se.edition_id,
                s.name AS standard_name,
                se.version,
                se.status,
                tsr.role
            FROM track_standard_rule tsr
            JOIN standard_edition se ON se.edition_id = tsr.edition_id
            JOIN standards s ON s.standard_id = se.standard_id
            WHERE tsr.track = ANY(:tracks)
              AND tsr.valid_to IS NULL
              AND se.status = '现行'
            ORDER BY tsr.track ASC, tsr.id ASC
            """
        ),
        {"tracks": target_tracks},
    ).mappings().all()
    applicable_editions = [
        {
            "track": str(er["track"]),
            "edition_id": str(er["edition_id"]),
            "standard_name": str(er["standard_name"]),
            "version": str(er["version"]),
            "status": str(er["status"]),
            "role": str(er["role"]) if er.get("role") is not None else None,
        }
        for er in app_ed_rows
    ]

    return {
        "building_id": building_id,
        "building_alias": summary["building_alias"],
        "short_alias": summary["short_alias"],
        "building_code": summary.get("building_code"),
        "zhuang_id": summary.get("zhuang_id"),
        "unique_code": summary.get("unique_code"),
        "address": summary.get("address"),
        "display_name": summary.get("display_name"),
        "publish_id": pid,
        "track": track_clean,
        "total_events": len(known_events) + len(unknown_events),
        "known_date_events": known_events,
        "unknown_date_events": unknown_events,
        "standard_citations": list(all_std_citations.values()),
        "applicable_editions": applicable_editions,
    }
