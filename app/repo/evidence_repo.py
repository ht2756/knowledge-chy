"""Repository queries for opaque evidence tokens, snapshot Excel cells, and verified clauses."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from app.config import get_settings
from app.services.auth import is_all_org_access

from core.evidence_cells import is_safe_excel_cell
from core.ontology import is_unknown_value
from core.questions import SLOT_BY_KEY
from core.report import EvidenceRecord, ExportBlockedError
from pipeline.standards.clause_ledger import reviewed_entry, validate_ledger

KNOWN_272_CLAUSE_NOS = {
    "1.1", "1.2",
    "2.1", "2.2", "2.3", "2.4",
    "4.1.1", "4.1.2",
    "4.2.1", "4.2.2",
    "4.3.1", "4.3.2", "4.3.3", "4.3.4",
    "4.4.1", "4.4.2", "4.4.3", "4.4.4",
    "4.5.1", "4.5.2", "4.5.3",
    "4.6.1", "4.6.2",
    "4.7.1", "4.7.2",
    "4.8.1", "4.8.2",
    "4.9.1", "4.9.2",
    "4.10.1", "4.10.2",
}

_CLAUSE_NUM_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)+)(?![\d.])")
_EDITION_MARKER_RE = re.compile(
    r"(?P<target>住宅专项维修资金使用审核标准|(?<!\d)272\s*号)|(?:GB|DB|JGJ)\s*[/\d]", re.I
)


class PublishVersionUnavailableError(RuntimeError):
    """Raised when a pinned governance publish_id snapshot is missing or unrecoverable."""


def extract_272_cited_clauses(
    h_text: str,
    ah_text: str,
    *,
    editions: list[str] | None = None,
    valid_clauses: set[str] | None = None,
) -> list[str]:
    """Deterministically extract exact 272 clause numbers cited in H/AH cells.

    Uses strict numeric boundaries so ``14.5.10`` never matches ``4.5.1``,
    and never fabricates citations when none appear in the source cells.
    """
    h_str = (h_text or "").strip()
    ah_str = (ah_text or "").strip()
    combined = f"{h_str}\n{ah_str}"
    if not combined.strip():
        return []

    allowed = valid_clauses if valid_clauses is not None else KNOWN_272_CLAUSE_NOS
    found: list[str] = []
    markers = iter(_EDITION_MARKER_RE.finditer(combined))
    marker = next(markers, None)
    target = False
    for m in _CLAUSE_NUM_RE.finditer(combined):
        while marker and marker.start() < m.start():
            target = bool(marker.group('target'))
            marker = next(markers, None)
        cno = m.group(1)
        if target and cno in allowed and cno not in found:
            found.append(cno)
    return found


def make_evidence_id(
    *,
    org_code: str,
    building_id: int | None,
    case_id: int | None,
    kind: str,
    ref_key: str,
) -> str:
    """Create a deterministic, unguessable HMAC-based opaque evidence token."""
    secret = get_settings().session_secret.encode("utf-8")
    raw = f"{org_code}:{case_id or 0}:{building_id or 0}:{kind}:{ref_key}".encode("utf-8")
    digest = hmac.new(secret, raw, hashlib.sha256).hexdigest()[:24]
    return f"ev_{digest}"


def ensure_excel_cell_evidence_token(
    conn: Connection,
    *,
    org_code: str,
    building_id: int,
    case_id: int | None,
    publish_id: int,
    batch_id: int,
    sheet: str,
    row_no: int,
    col_letter: str,
    source_file: str,
    source_sha256: str,
) -> str:
    """Idempotently register an opaque evidence token pinned to publish_id."""
    col = col_letter.upper().strip()
    ref_key = f"{publish_id}:{batch_id}:{sheet}:{row_no}:{col}"
    ev_id = make_evidence_id(
        org_code=org_code,
        building_id=building_id,
        case_id=case_id,
        kind="excel_cell",
        ref_key=ref_key,
    )
    target_ref = {
        "publish_id": int(publish_id),
        "batch_id": int(batch_id),
        "sheet": sheet,
        "row_no": int(row_no),
        "col_letter": col,
        "cell": f"{col}{row_no}",
        "source_file": Path(source_file).name,
        "source_sha256": source_sha256,
    }
    conn.execute(
        text(
            """
            INSERT INTO evidence_token (
                evidence_id, org_code, case_id, building_id, kind, target_ref
            )
            VALUES (
                :evidence_id, :org_code, :case_id, :building_id, 'excel_cell', CAST(:target_ref AS JSONB)
            )
            ON CONFLICT (evidence_id) DO NOTHING
            """
        ),
        {
            "evidence_id": ev_id,
            "org_code": org_code,
            "case_id": case_id,
            "building_id": building_id,
            "target_ref": json.dumps(target_ref, ensure_ascii=False),
        },
    )
    return ev_id


def ensure_clause_evidence_token(
    conn: Connection,
    *,
    org_code: str,
    building_id: int | None,
    case_id: int | None,
    edition_id: str,
    clause_no: str,
    citation_label: str,
) -> str:
    """Idempotently register an opaque evidence token for a standard clause."""
    ref_key = f"{edition_id}:{clause_no}:{citation_label}"
    ev_id = make_evidence_id(
        org_code=org_code,
        building_id=building_id,
        case_id=case_id,
        kind="clause",
        ref_key=ref_key,
    )
    target_ref = {
        "edition_id": edition_id,
        "clause_no": clause_no,
        "citation_label": citation_label,
    }
    conn.execute(
        text(
            """
            INSERT INTO evidence_token (
                evidence_id, org_code, case_id, building_id, kind, target_ref
            )
            VALUES (
                :evidence_id, :org_code, :case_id, :building_id, 'clause', CAST(:target_ref AS JSONB)
            )
            ON CONFLICT (evidence_id) DO NOTHING
            """
        ),
        {
            "evidence_id": ev_id,
            "org_code": org_code,
            "case_id": case_id,
            "building_id": building_id,
            "target_ref": json.dumps(target_ref, ensure_ascii=False),
        },
    )
    return ev_id


def ensure_case_fact_evidence_token(
    conn: Connection,
    *,
    org_code: str,
    case_id: int,
    building_id: int | None,
    fact_id: int,
    fact_key: str,
    fact_version: int,
) -> str:
    """Idempotently register an opaque evidence token for a confirmed/unknown case_fact."""
    ref_key = f"{int(case_id)}:{int(fact_id)}:{fact_key}:{int(fact_version)}"
    ev_id = make_evidence_id(
        org_code=org_code,
        building_id=building_id,
        case_id=case_id,
        kind="case_fact",
        ref_key=ref_key,
    )
    target_ref = {
        "case_id": int(case_id),
        "fact_id": int(fact_id),
        "fact_key": str(fact_key),
        "fact_version": int(fact_version),
    }
    conn.execute(
        text(
            """
            INSERT INTO evidence_token (
                evidence_id, org_code, case_id, building_id, kind, target_ref
            )
            VALUES (
                :evidence_id, :org_code, :case_id, :building_id, 'case_fact', CAST(:target_ref AS JSONB)
            )
            ON CONFLICT (evidence_id) DO NOTHING
            """
        ),
        {
            "evidence_id": ev_id,
            "org_code": org_code,
            "case_id": int(case_id),
            "building_id": building_id,
            "target_ref": json.dumps(target_ref, ensure_ascii=False),
        },
    )
    return ev_id


def ensure_neighbor_chunk_evidence_token(
    conn: Connection,
    *,
    org_code: str,
    case_id: int,
    case_building_id: int | None,
    publish_id: int,
    chunk_id: int,
    neighbor_alias: str | None = None,
) -> str:
    """Idempotently register a case-scoped opaque evidence token for a neighbor kb_chunk."""
    ref_key = f"{int(case_id)}:{int(publish_id)}:{int(chunk_id)}"
    ev_id = make_evidence_id(
        org_code=org_code,
        building_id=case_building_id,
        case_id=case_id,
        kind="neighbor_chunk",
        ref_key=ref_key,
    )
    alias = (neighbor_alias or "").strip() or f"邻楼参考-{ev_id[3:9].upper()}"
    target_ref = {
        "case_id": int(case_id),
        "publish_id": int(publish_id),
        "chunk_id": int(chunk_id),
        "neighbor_alias": alias,
    }
    conn.execute(
        text(
            """
            INSERT INTO evidence_token (
                evidence_id, org_code, case_id, building_id, kind, target_ref
            )
            VALUES (
                :evidence_id, :org_code, :case_id, :building_id, 'neighbor_chunk', CAST(:target_ref AS JSONB)
            )
            ON CONFLICT (evidence_id) DO NOTHING
            """
        ),
        {
            "evidence_id": ev_id,
            "org_code": org_code,
            "case_id": int(case_id),
            "building_id": case_building_id,
            "target_ref": json.dumps(target_ref, ensure_ascii=False),
        },
    )
    return ev_id


def _read_verified_pdf(
    pdf_path: str | None,
    expected_sha256: str | None,
) -> tuple[bool, Path | None, bytes | None]:
    """Resolve standard PDF path safely and verify live disk SHA-256 matches doc_sha256."""
    if not pdf_path or not expected_sha256:
        return False, None, None
    expected_clean = expected_sha256.strip().lower()
    if len(expected_clean) != 64:
        return False, None, None

    settings = get_settings()
    candidate = Path(pdf_path)
    if not candidate.is_absolute():
        candidate = (settings.repo_root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    try:
        if not candidate.is_relative_to(settings.standards_pdf_dir):
            return False, None, None
    except ValueError:
        return False, None, None
    if not candidate.is_file():
        return False, None, None

    try:
        content = candidate.read_bytes()
    except OSError:
        return False, None, None
    if not content.startswith(b"%PDF-") or hashlib.sha256(content).hexdigest() != expected_clean:
        return False, None, None
    return True, candidate, content


def _validated_clause_review(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """Check retained approved bytes and exact current text/page/source bindings."""
    proof = row.get('review_provenance')
    if not isinstance(proof, Mapping):
        return None
    if proof.get('review_kind') not in {'human', 'synthetic'}:
        return None
    if proof['review_kind'] == 'synthetic' and get_settings().app_env != 'test':
        return None
    try:
        ledger = validate_ledger(proof['raw'].encode('utf-8'), proof['sha256'])
        if (ledger.edition != row['edition_id']
                or ledger.standard_no != proof['standard_code']
                or ledger.pdf_sha256 != row['doc_sha256']):
            return None
        text_digest = hashlib.sha256(row['text'].encode('utf-8')).hexdigest()
        if text_digest != row.get('review_text_sha256'):
            return None
        entry = reviewed_entry(ledger, number=row['clause_no'], text_part=row['text_part'],
                               text=row['text'], first=row['page_from'], last=row['page_to'])
        if entry is None:
            return None
        return {'ledger_sha256': proof['sha256'], 'text_sha256': text_digest,
                'pdf_sha256': ledger.pdf_sha256, 'edition_id': ledger.edition,
                'edition_version': proof['edition_version'],
                'review_kind': proof['review_kind'],
                'clause_no': entry.number, 'page_from': entry.first, 'page_to': entry.last,
                'review': entry.review.model_dump(mode='json')}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def evaluate_clause_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Shared verification & page-locator builder for clause rows."""
    review = _validated_clause_review(row)
    download_ok = bool(row.get("download_verified"))
    text_part = str(row.get("text_part") or "正文")
    text_part_ok = text_part == "正文"
    pages_readable = bool(row.get("pages_readable"))
    integrity_ok, pdf_file, _ = _read_verified_pdf(
        row.get("pdf_path"),
        row.get("doc_sha256"),
    )
    transcription_ok = bool(row.get('transcription_verified') and review is not None
                            and integrity_ok and download_ok and pages_readable)
    pdf_available = bool(
        transcription_ok
        and download_ok
        and text_part_ok
        and pages_readable
        and integrity_ok
        and pdf_file is not None
        and row.get("page_from") is not None
    )
    page_from = int(row["page_from"]) if (pdf_available and row.get("page_from") is not None) else None
    page_to = int(row["page_to"]) if (pdf_available and row.get("page_to") is not None) else None

    raw_text = str(row.get("text") or "").strip()
    first_line = raw_text.splitlines()[0].strip() if raw_text else ""
    if first_line.startswith("【") and "】" in first_line:
        heading = first_line[: first_line.index("】") + 1]
    elif first_line:
        heading = first_line[:30]
    else:
        heading = f"第 {row.get('clause_no')} 条"

    if review is None:
        reason = "条文缺少与原件、版次、条款文本及物理页一致的人工核验凭据"
    elif not integrity_ok:
        reason = "标准原件 PDF 缺失或指纹校验不一致，已禁用条文引用与下载"
    elif not transcription_ok or not text_part_ok:
        reason = "条文尚未完成核验或非正文栏位，暂不可展示或跳转原页"
    elif not pages_readable:
        reason = "条文所涉物理页尚未通过可读性审计，暂不可跳转原页"
    elif not pdf_available:
        reason = "标准原件 PDF 缺失或指纹校验不一致，已禁用页码定位与下载"
    else:
        reason = None

    return {
        "clause_id": str(row.get("clause_id") or ""),
        "edition_id": str(row.get("edition_id") or ""),
        "clause_no": str(row.get("clause_no") or ""),
        "text_part": text_part,
        "level": row.get("level"),
        "heading": heading,
        "text": raw_text if (transcription_ok and text_part_ok) else None,
        "page_from": page_from,
        "page_to": page_to,
        "doc_sha256": row.get("doc_sha256"),
        "transcription_verified": transcription_ok,
        "pdf_available": pdf_available,
        "pdf_file": pdf_file,
        "reason": reason,
        "review_provenance": review if transcription_ok else None,
    }


_PAGES_READABLE_SQL = """(
    c.page_from IS NOT NULL
    AND c.page_from >= 1
    AND COALESCE(c.page_to, c.page_from) >= c.page_from
    AND (
        SELECT COUNT(*)
        FROM standard_page_audit spa
        WHERE spa.edition_id = c.edition_id
          AND spa.page_no BETWEEN c.page_from AND COALESCE(c.page_to, c.page_from)
          AND spa.readability = 'readable'
    ) = (COALESCE(c.page_to, c.page_from) - c.page_from + 1)
) AS pages_readable"""

# Shared projection for every online evidence consumer. A legacy boolean or a
# ledger linked to a different edition/version/source can never satisfy it.
_CLAUSE_REVIEW_SQL = """c.review_text_sha256, (
    SELECT jsonb_build_object('raw', rl.ledger_raw, 'sha256', rl.ledger_sha256,
                             'review_kind', rl.review_kind,
                             'standard_code', rl.standard_code,
                             'edition_version', rl.edition_version)
    FROM standard_review_ledger rl
    WHERE rl.ledger_sha256 = c.review_ledger_sha256
      AND rl.edition_id = c.edition_id
      AND rl.edition_version = se.version
      AND rl.doc_sha256 = se.doc_sha256
      AND rl.standard_code = (SELECT code FROM standards WHERE standard_id = se.standard_id)
      AND rl.revoked_at IS NULL
) AS review_provenance"""


def get_verified_clauses_for_edition(
    conn: Connection,
    *,
    edition_id: str,
    clause_nos: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch verified clauses for an edition with live PDF SHA-256 verification."""
    params: dict[str, Any] = {"edition_id": edition_id}
    no_sql = ""
    if clause_nos:
        no_sql = " AND c.clause_no = ANY(:clause_nos)"
        params["clause_nos"] = clause_nos

    rows = conn.execute(
        text(
            f"""
            SELECT
                c.clause_id,
                c.edition_id,
                c.clause_no,
                c.text_part,
                c.level,
                c.text,
                c.page_from,
                c.page_to,
                c.download_verified,
                c.transcription_verified,
                {_PAGES_READABLE_SQL},
                {_CLAUSE_REVIEW_SQL},
                se.doc_sha256,
                se.pdf_path
            FROM clauses c
            JOIN standard_edition se ON se.edition_id = c.edition_id
            WHERE c.edition_id = :edition_id
              AND c.transcription_verified = true
              AND c.text_part = '正文'
              {no_sql}
            ORDER BY c.page_from NULLS LAST, c.clause_no
            """
        ),
        params,
    ).mappings().all()

    evaluated = [evaluate_clause_row(r) for r in rows]
    return [r for r in evaluated if r['transcription_verified'] and r['pdf_available']]


def get_evidence_token(
    conn: Connection,
    *,
    evidence_id: str,
    org_code: str,
) -> dict[str, Any] | None:
    """Fetch an evidence token strictly scoped to org_code (or global '*' access)."""
    params: dict[str, Any] = {"evidence_id": evidence_id}
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND org_code = :org_code"
        params["org_code"] = org_code
    row = conn.execute(
        text(
            f"""
            SELECT evidence_id, org_code, case_id, building_id, kind, target_ref
            FROM evidence_token
            WHERE evidence_id = :evidence_id
              {org_sql}
            LIMIT 1
            """
        ),
        params,
    ).mappings().first()
    return dict(row) if row is not None else None


def _collect_building_forbidden_tokens(
    conn: Connection,
    *,
    building_id: int,
    org_code: str,
) -> list[str]:
    """Collect sensitive raw identifiers for a building to scrub from neighbor excerpts."""
    forbidden: list[str] = []
    if org_code and len(org_code.strip()) >= 3:
        forbidden.append(org_code.strip())

    b_row = conn.execute(
        text(
            """
            SELECT zhuang_id, unique_code, org_code
            FROM buildings
            WHERE building_id = :building_id
            """
        ),
        {"building_id": building_id},
    ).mappings().first()
    if b_row:
        for k in ("zhuang_id", "unique_code", "org_code"):
            val = b_row.get(k)
            if val and len(str(val).strip()) >= 3:
                forbidden.append(str(val).strip())

    raw_rows = conn.execute(
        text(
            """
            SELECT i.raw_id, i.org_code, r.payload
            FROM inspections i
            LEFT JOIN raw_rows r ON r.raw_id = i.raw_id
            WHERE i.building_id = :building_id
            """
        ),
        {"building_id": building_id},
    ).mappings().all()
    for rr in raw_rows:
        if rr.get("raw_id") and len(str(rr["raw_id"]).strip()) >= 3:
            forbidden.append(str(rr["raw_id"]).strip())
        if rr.get("org_code") and len(str(rr["org_code"]).strip()) >= 3:
            forbidden.append(str(rr["org_code"]).strip())
        for item in rr.get("payload") or []:
            col = str(item.get("col_letter", "")).upper().strip()
            hdr = str(item.get("header", ""))
            if col in {"A", "B", "AM", "AT", "BG"} or any(
                kw in hdr for kw in ("地址", "坐落", "姓名", "电话", "建委", "唯一标记", "幢id")
            ):
                val = item.get("value")
                if val is not None and len(str(val).strip()) >= 3:
                    forbidden.append(str(val).strip())

    return sorted({x for x in forbidden if x}, key=len, reverse=True)


def _scrub_neighbor_text(text_val: str, forbidden: list[str]) -> str:
    """Scrub any sensitive identifiers, file paths, or raw Excel cell coordinates."""
    cleaned = (text_val or "").strip()
    for tok in forbidden:
        if tok in cleaned:
            cleaned = cleaned.replace(tok, "[已脱敏]")
    cleaned = re.sub(r"(?:/[\w.\-]+)+", "[已脱敏路径]", cleaned)
    return cleaned


def _scrub_optional_neighbor_text(value: Any, forbidden: list[str]) -> str | None:
    """Scrub an optional neighbor text field, returning ``None`` when empty."""
    if value is None:
        return None
    cleaned = _scrub_neighbor_text(str(value), forbidden)
    return cleaned or None


def get_standard_edition_displays(
    conn: Connection,
    edition_ids: list[str],
) -> list[dict[str, Any]]:
    """Resolve edition ids to public standard code/name/version for display."""
    unique_ids = list(
        dict.fromkeys(str(x).strip() for x in edition_ids if str(x or "").strip())
    )
    if not unique_ids:
        return []
    rows = conn.execute(
        text(
            """
            SELECT se.edition_id, s.code, s.name, se.version, se.status
            FROM standard_edition se
            JOIN standards s ON s.standard_id = se.standard_id
            WHERE se.edition_id = ANY(:ids)
            """
        ),
        {"ids": unique_ids},
    ).mappings().all()
    by_id = {str(r["edition_id"]): dict(r) for r in rows}
    return [by_id[edition_id] for edition_id in unique_ids if edition_id in by_id]


def _safe_neighbor_alias(
    raw_alias: Any,
    *,
    evidence_id: str,
    neighbor_building_id: int,
    forbidden: list[str],
) -> str:
    """Build a case-local temporary neighbor alias that never leaks building_id or raw IDs."""
    fallback = f"邻楼参考-{evidence_id[3:9].upper()}"
    cand = str(raw_alias or "").strip()
    if not cand:
        return fallback
    if re.search(rf"(?<!\d){int(neighbor_building_id)}(?!\d)", cand):
        return fallback
    if any(tok in cand for tok in forbidden):
        return fallback
    return cand


def _resolve_case_fact_record(
    conn: Connection,
    *,
    tok: Mapping[str, Any],
    org_code: str,
    case_id: int | None = None,
) -> dict[str, Any] | None:
    """Verify and project a case_fact evidence token against DB state."""
    ref = dict(tok.get("target_ref") or {})
    tok_case_id = tok.get("case_id")
    ref_case_id = ref.get("case_id")
    if tok_case_id is None or ref_case_id is None or int(tok_case_id) != int(ref_case_id):
        return None
    scoped_case_id = int(tok_case_id)
    if case_id is not None and scoped_case_id != int(case_id):
        return None

    try:
        fact_id = int(ref["fact_id"])
        fact_version = int(ref["fact_version"])
    except (KeyError, TypeError, ValueError):
        return None
    fact_key = str(ref.get("fact_key") or "").strip()
    if not fact_key:
        return None

    params_cf: dict[str, Any] = {"fact_id": fact_id, "case_id": scoped_case_id}
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND ac.org_code = :org_code"
        params_cf["org_code"] = org_code
    row = conn.execute(
        text(
            f"""
            SELECT
                cf.fact_id,
                cf.case_id,
                cf.question_id,
                cf.fact_key,
                cf.fact_value,
                cf.source,
                cf.verify_status,
                cf.fact_version,
                cf.created_at,
                ac.building_id AS case_building_id,
                ac.fact_version AS current_case_fact_version,
                ac.publish_id AS case_publish_id
            FROM case_fact cf
            JOIN assessment_case ac ON ac.case_id = cf.case_id
            WHERE cf.fact_id = :fact_id
              AND cf.case_id = :case_id
              {org_sql}
            LIMIT 1
            """
        ),
        params_cf,
    ).mappings().first()
    if row is None:
        return None

    if int(row["fact_version"]) != fact_version or str(row["fact_key"]) != fact_key:
        return None
    if (
        tok.get("building_id") is not None
        and row.get("case_building_id") is not None
        and int(tok["building_id"]) != int(row["case_building_id"])
    ):
        return None

    fv_raw = row.get("fact_value")
    display_val = fv_raw.get("value") if isinstance(fv_raw, dict) and "value" in fv_raw else fv_raw
    verify_status = str(row["verify_status"])
    available = verify_status in {"confirmed", "unknown"}
    if verify_status == "superseded":
        reason = "该事实记录已被新版本替代"
    elif verify_status == "pending":
        reason = "该事实记录尚未确认"
    else:
        reason = None

    confirmed_at = row["created_at"].isoformat() if row.get("created_at") is not None else None
    return {
        "evidence_id": str(tok["evidence_id"]),
        "kind": "case_fact",
        "case_id": scoped_case_id,
        "fact_id": int(row["fact_id"]),
        "question_id": row.get("question_id"),
        "fact_key": fact_key,
        "label": fact_key,
        "value": display_val,
        "source": str(row["source"]),
        "verify_status": verify_status,
        "fact_version": int(row["fact_version"]),
        "confirmed_at": confirmed_at,
        "available": available,
        "reason": reason,
        "_internal": {
            "case_id": scoped_case_id,
            "case_building_id": row.get("case_building_id"),
            "current_case_fact_version": int(row["current_case_fact_version"]),
            "case_publish_id": row.get("case_publish_id"),
        },
    }


def _resolve_neighbor_chunk_record(
    conn: Connection,
    *,
    tok: Mapping[str, Any],
    org_code: str,
    case_id: int | None = None,
) -> dict[str, Any] | None:
    """Verify and project a neighbor_chunk evidence token without leaking neighbor PK or raw sources."""
    ref = dict(tok.get("target_ref") or {})
    tok_case_id = tok.get("case_id")
    ref_case_id = ref.get("case_id")
    if tok_case_id is None or ref_case_id is None or int(tok_case_id) != int(ref_case_id):
        return None
    scoped_case_id = int(tok_case_id)
    if case_id is not None and scoped_case_id != int(case_id):
        return None

    try:
        chunk_id = int(ref["chunk_id"])
        ref_publish_id = int(ref["publish_id"])
    except (KeyError, TypeError, ValueError):
        return None

    params_nb: dict[str, Any] = {"chunk_id": chunk_id, "case_id": scoped_case_id}
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND ac.org_code = :org_code"
        params_nb["org_code"] = org_code
    row = conn.execute(
        text(
            f"""
            SELECT
                kc.chunk_id,
                kc.publish_id,
                kc.corpus,
                kc.view,
                kc.track,
                kc.building_id AS neighbor_building_id,
                kc.org_code AS chunk_org_code,
                kc.detection_date,
                kc.edition_era,
                kc.structure_type,
                kc.build_year,
                kc.floors_count,
                kc.defect_tags,
                kc.content,
                kc.active,
                ac.case_id,
                ac.publish_id AS case_publish_id,
                ac.building_id AS case_building_id,
                ac.tracks AS case_tracks,
                pts.grade_code AS nb_grade_code,
                pts.grade_raw AS nb_grade_raw,
                pts.conclusion_raw AS nb_conclusion_raw,
                pts.suggestion AS nb_suggestion,
                pts.project_type AS nb_project_type,
                pts.damage_desc AS nb_damage_desc,
                pts.appraisal_name AS nb_appraisal_name,
                pts.appraisal_type AS nb_appraisal_type,
                pts.editions AS nb_editions
            FROM kb_chunk kc
            JOIN assessment_case ac ON ac.case_id = :case_id
            LEFT JOIN published_timeline_snapshot pts
              ON pts.publish_id = kc.publish_id
             AND pts.building_id = kc.building_id
             AND pts.track = kc.track
             AND pts.inspection_id = kc.inspection_id
            WHERE kc.chunk_id = :chunk_id
              {org_sql}
            LIMIT 1
            """
        ),
        params_nb,
    ).mappings().first()
    if row is None:
        return None

    if str(row["corpus"]) != "case" or not bool(row["active"]):
        return None
    if not is_all_org_access(org_code) and str(row.get("chunk_org_code") or "") != org_code:
        return None
    if row["case_publish_id"] is None or int(row["publish_id"]) != int(row["case_publish_id"]):
        return None
    if int(row["publish_id"]) != ref_publish_id:
        return None
    if row["neighbor_building_id"] is None:
        return None
    neighbor_bid = int(row["neighbor_building_id"])
    if row["case_building_id"] is not None and neighbor_bid == int(row["case_building_id"]):
        return None
    if (
        tok.get("building_id") is not None
        and row.get("case_building_id") is not None
        and int(tok["building_id"]) != int(row["case_building_id"])
    ):
        return None
    case_tracks = list(row["case_tracks"] or [])
    if case_tracks and row["track"] not in case_tracks:
        return None

    forbidden = _collect_building_forbidden_tokens(
        conn,
        building_id=neighbor_bid,
        org_code=org_code,
    )
    ev_id = str(tok["evidence_id"])
    alias = _safe_neighbor_alias(
        ref.get("neighbor_alias"),
        evidence_id=ev_id,
        neighbor_building_id=neighbor_bid,
        forbidden=forbidden,
    )
    summary = _scrub_neighbor_text(str(row.get("content") or ""), forbidden)
    det_date = row["detection_date"].isoformat() if row.get("detection_date") is not None else None
    editions = [
        cleaned
        for raw in (row.get("nb_editions") or [])
        if (cleaned := _scrub_optional_neighbor_text(raw, forbidden))
    ]
    edition_details = get_standard_edition_displays(conn, editions)

    return {
        "evidence_id": ev_id,
        "kind": "neighbor_chunk",
        "neighbor_alias": alias,
        "track": row.get("track"),
        "edition_era": row.get("edition_era"),
        "structure_type": row.get("structure_type"),
        "build_year": int(row["build_year"]) if row.get("build_year") is not None else None,
        "floors_count": int(row["floors_count"]) if row.get("floors_count") is not None else None,
        "defect_tags": list(row.get("defect_tags") or []),
        "summary": summary,
        "detection_date": det_date,
        "date_unknown": det_date is None,
        "project_type": _scrub_optional_neighbor_text(row.get("nb_project_type"), forbidden),
        "damage_desc": _scrub_optional_neighbor_text(row.get("nb_damage_desc"), forbidden),
        "appraisal_name": _scrub_optional_neighbor_text(row.get("nb_appraisal_name"), forbidden),
        "appraisal_type": _scrub_optional_neighbor_text(row.get("nb_appraisal_type"), forbidden),
        "grade_code": row.get("nb_grade_code"),
        "grade_raw": _scrub_optional_neighbor_text(row.get("nb_grade_raw"), forbidden),
        "conclusion_raw": _scrub_optional_neighbor_text(row.get("nb_conclusion_raw"), forbidden),
        "suggestion": _scrub_optional_neighbor_text(row.get("nb_suggestion"), forbidden),
        "editions": editions,
        "edition_details": edition_details,
        "available": True,
        "reason": None,
        "_internal": {
            "case_id": scoped_case_id,
            "publish_id": int(row["publish_id"]),
            "neighbor_building_id": neighbor_bid,
            "track": row.get("track"),
            "detection_date": det_date,
            "neighbor_alias": alias,
        },
    }


def resolve_evidence_detail(
    conn: Connection,
    *,
    evidence_id: str,
    org_code: str,
    case_id: int | None = None,
) -> dict[str, Any] | None:
    """Resolve an authorized evidence token into sanitized projection JSON."""
    tok = get_evidence_token(conn, evidence_id=evidence_id, org_code=org_code)
    if tok is None:
        return None
    if case_id is not None and tok.get("case_id") is not None and int(tok["case_id"]) != int(case_id):
        return None

    ref = dict(tok["target_ref"] or {})
    if tok["kind"] == "case_fact":
        resolved = _resolve_case_fact_record(conn, tok=tok, org_code=org_code, case_id=case_id)
        if resolved is None:
            return None
        resolved.pop("_internal", None)
        return resolved

    if tok["kind"] == "neighbor_chunk":
        resolved = _resolve_neighbor_chunk_record(conn, tok=tok, org_code=org_code, case_id=case_id)
        if resolved is None:
            return None
        resolved.pop("_internal", None)
        return resolved

    if tok["kind"] == "excel_cell":
        col = str(ref.get("col_letter", "")).upper().strip()
        publish_id = ref.get("publish_id")
        batch_id = int(ref["batch_id"])
        sheet = str(ref["sheet"])
        row_no = int(ref["row_no"])
        if not is_safe_excel_cell(col, None):
            return None
        if publish_id is None:
            raise PublishVersionUnavailableError("证据令牌缺少治理发布版本号，无法验证快照归属")

        params_ex: dict[str, Any] = {
            "publish_id": int(publish_id),
            "batch_id": batch_id,
            "sheet": sheet,
            "row_no": row_no,
        }
        org_sql = ""
        if not is_all_org_access(org_code):
            org_sql = " AND pts.org_scope = 'assigned' AND pts.org_code = :org_code"
            params_ex["org_code"] = org_code
        row = conn.execute(
            text(
                f"""
                SELECT pts.payload, pts.source_file, pts.source_sha256
                FROM published_timeline_snapshot pts
                WHERE pts.publish_id = :publish_id
                  AND pts.batch_id = :batch_id
                  AND pts.sheet = :sheet
                  AND pts.row_no = :row_no
                  {org_sql}
                LIMIT 1
                """
            ),
            params_ex,
        ).mappings().first()
        if row is None:
            raise PublishVersionUnavailableError(
                f"所引用证据对应的治理发布快照 publish_id={publish_id} 不可用"
            )
        found_item: dict[str, Any] | None = None
        for item in row["payload"] or []:
            if str(item.get("col_letter", "")).upper().strip() == col:
                found_item = item
                break
        if found_item is None or not is_safe_excel_cell(col, found_item.get("header")):
            return None
        return {
            "evidence_id": evidence_id,
            "kind": "excel_cell",
            "cell": f"{col}{row_no}",
            "col_letter": col,
            "row_no": row_no,
            "sheet": sheet,
            "header": found_item.get("header"),
            "value": found_item.get("value"),
            "source_file": Path(str(row["source_file"])).name,
            "source_sha256": str(row["source_sha256"]),
            "available": True,
        }

    # kind == 'clause'
    edition_id = str(ref.get("edition_id") or "")
    clause_no = str(ref.get("clause_no") or "")
    citation_label = str(ref.get("citation_label") or "核查对照条文")
    row = conn.execute(
        text(
            f"""
            SELECT
                c.clause_id,
                c.edition_id,
                c.clause_no,
                c.text_part,
                c.level,
                c.text,
                c.page_from,
                c.page_to,
                c.download_verified,
                c.transcription_verified,
                {_PAGES_READABLE_SQL},
                {_CLAUSE_REVIEW_SQL},
                se.doc_sha256,
                se.pdf_path
            FROM clauses c
            JOIN standard_edition se ON se.edition_id = c.edition_id
            WHERE c.edition_id = :edition_id
              AND c.clause_no = :clause_no
              AND c.text_part = '正文'
            LIMIT 1
            """
        ),
        {"edition_id": edition_id, "clause_no": clause_no},
    ).mappings().first()

    if row is None:
        return {
            "evidence_id": evidence_id,
            "kind": "clause",
            "edition_id": edition_id,
            "clause_no": clause_no,
            "text_part": "正文",
            "citation_label": citation_label,
            "transcription_verified": False,
            "available": False,
            "pdf_available": False,
            "page_from": None,
            "page_to": None,
            "pdf_url": None,
            "reason": "未找到该标准条款记录",
        }

    evaluated = evaluate_clause_row(row)
    pdf_ok = bool(evaluated["pdf_available"])
    page_from = evaluated["page_from"]
    return {
        "evidence_id": evidence_id,
        "kind": "clause",
        "edition_id": evaluated["edition_id"],
        "clause_no": evaluated["clause_no"],
        "text_part": evaluated["text_part"],
        "level": evaluated["level"],
        "text": evaluated["text"],
        "page_from": page_from,
        "page_to": evaluated["page_to"],
        "doc_sha256": evaluated["doc_sha256"],
        "citation_label": citation_label,
        "transcription_verified": evaluated["transcription_verified"],
        "available": bool(evaluated["transcription_verified"] and pdf_ok),
        "pdf_available": pdf_ok,
        "pdf_url": f"/api/v1/evidence/{evidence_id}/pdf#page={page_from}" if (pdf_ok and page_from) else None,
        "reason": evaluated["reason"],
    }


def resolve_evidence_pdf_bytes(
    conn: Connection,
    *,
    evidence_id: str,
    org_code: str,
) -> tuple[bytes, str] | None:
    """Return exactly the authorized bytes hashed for this request."""
    tok = get_evidence_token(conn, evidence_id=evidence_id, org_code=org_code)
    if tok is None or tok["kind"] != "clause":
        return None
    ref = dict(tok["target_ref"] or {})
    edition_id = str(ref.get("edition_id") or "")
    clause_no = str(ref.get("clause_no") or "")
    row = conn.execute(
        text(
            f"""
            SELECT
                c.clause_id, c.edition_id, c.clause_no, c.text_part, c.level, c.text,
                c.page_from, c.page_to, c.download_verified, c.transcription_verified,
                {_PAGES_READABLE_SQL},
                {_CLAUSE_REVIEW_SQL},
                se.doc_sha256, se.pdf_path
            FROM clauses c
            JOIN standard_edition se ON se.edition_id = c.edition_id
            WHERE c.edition_id = :edition_id
              AND c.clause_no = :clause_no
              AND c.text_part = '正文'
            LIMIT 1
            """
        ),
        {"edition_id": edition_id, "clause_no": clause_no},
    ).mappings().first()
    if row is None:
        return None
    if not evaluate_clause_row(row)['pdf_available']:
        return None
    ok, path, content = _read_verified_pdf(row["pdf_path"], row["doc_sha256"])
    return (content, path.name) if ok and path and content is not None else None


def resolve_evidence_record_for_claim(
    conn: Connection,
    *,
    evidence_id: str,
    org_code: str,
    case_id: int,
    case_building_id: int | None,
    case_publish_id: int | None,
    case_short_alias: str,
    current_fact_version: int,
    strict_clause_pdf: bool = True,
) -> EvidenceRecord | None:
    """Resolve an evidence token into an authoritative server-side ``EvidenceRecord`` for Claim validation.

    Returns ``None`` if the token does not exist or belongs to another organization.
    Raises ``ExportBlockedError`` when cross-case, cross-building, or publish-version
    isolation invariants are violated.
    """
    tok = get_evidence_token(conn, evidence_id=evidence_id, org_code=org_code)
    if tok is None:
        return None

    kind = str(tok["kind"])
    ref = dict(tok.get("target_ref") or {})

    if kind == "case_fact":
        tok_case_id = tok.get("case_id")
        if tok_case_id is not None and int(tok_case_id) != int(case_id):
            raise ExportBlockedError(
                "subject_mismatch",
                f"当前事项事实证据 {evidence_id} 归属其他事项，禁止跨事项引用。",
                details={"evidence_id": evidence_id},
            )
        resolved = _resolve_case_fact_record(conn, tok=tok, org_code=org_code, case_id=case_id)
        if resolved is None:
            return None
        verify_status = str(resolved["verify_status"])
        if verify_status == "pending":
            raise ExportBlockedError(
                "hallucinated_fact",
                f"事实证据 {evidence_id} 尚未确认，禁止写入报告。",
                details={"evidence_id": evidence_id},
            )
        val = resolved.get("value")
        is_unk = verify_status == "unknown" or is_unknown_value(val)
        if verify_status == "superseded":
            raw_fv = int(resolved["fact_version"])
            eff_fv = raw_fv if raw_fv != current_fact_version else max(0, current_fact_version - 1)
        else:
            eff_fv = int(current_fact_version)

        return EvidenceRecord(
            evidence_id=evidence_id,
            kind="case_fact",
            subject_type="current_case",
            subject_id=f"case:{int(case_id)}",
            case_id=int(case_id),
            org_code=org_code,
            building_id=case_building_id,
            fact_version=eff_fv,
            event_date=None,
            verified=verify_status in {"confirmed", "unknown"},
            allowed_summary=f"{resolved['label']}：{val}",
            is_unknown_fact=is_unk,
            fact_key=str(resolved["fact_key"]),
            fact_label=(SLOT_BY_KEY[str(resolved["fact_key"])].label
                        if str(resolved["fact_key"]) in SLOT_BY_KEY else str(resolved["label"])),
            fact_value=val,
            fact_verify_status=verify_status,
        )

    if kind == "neighbor_chunk":
        tok_case_id = tok.get("case_id")
        if tok_case_id is None or int(tok_case_id) != int(case_id):
            raise ExportBlockedError(
                "subject_mismatch",
                f"邻楼参考证据 {evidence_id} 归属其他事项，跨事项不可复用。",
                details={"evidence_id": evidence_id},
            )
        resolved = _resolve_neighbor_chunk_record(conn, tok=tok, org_code=org_code, case_id=case_id)
        if resolved is None:
            raise ExportBlockedError(
                "subject_mismatch",
                f"邻楼参考证据 {evidence_id} 未通过发布号、机构或非本楼隔离校验。",
                details={"evidence_id": evidence_id},
            )
        internal = resolved["_internal"]
        return EvidenceRecord(
            evidence_id=evidence_id,
            kind="neighbor_chunk",
            subject_type="neighbor_case",
            subject_id=str(resolved["neighbor_alias"]),
            case_id=int(case_id),
            org_code=org_code,
            building_id=int(internal["neighbor_building_id"]),
            event_date=resolved.get("detection_date"),
            verified=True,
            allowed_summary=str(resolved.get("summary") or ""),
        )

    if kind == "excel_cell":
        if tok.get("case_id") is not None and int(tok["case_id"]) != int(case_id):
            raise ExportBlockedError(
                "subject_mismatch",
                f"历史台账证据 {evidence_id} 归属其他事项，禁止拼入当前报告。",
                details={"evidence_id": evidence_id},
            )
        tok_bid = tok.get("building_id")
        if case_building_id is None or tok_bid is None or int(tok_bid) != int(case_building_id):
            raise ExportBlockedError(
                "subject_mismatch",
                f"历史台账证据 {evidence_id} 所属楼幢与当前评估楼幢不一致，禁止拼入本幢历史。",
                details={"evidence_id": evidence_id},
            )
        col = str(ref.get("col_letter", "")).upper().strip()
        publish_id = ref.get("publish_id")
        if not is_safe_excel_cell(col, None) or publish_id is None:
            return None
        if case_publish_id is not None and int(publish_id) != int(case_publish_id):
            raise ExportBlockedError(
                "version_mismatch",
                f"历史台账证据 {evidence_id} 发布版本与当前事项锁定版本不一致。",
                details={"evidence_id": evidence_id},
            )
        try:
            batch_id = int(ref["batch_id"])
            sheet = str(ref["sheet"])
            row_no = int(ref["row_no"])
        except (KeyError, TypeError, ValueError):
            return None

        params_rec: dict[str, Any] = {
            "publish_id": int(publish_id),
            "building_id": int(case_building_id),
            "batch_id": batch_id,
            "sheet": sheet,
            "row_no": row_no,
        }
        org_sql = ""
        if not is_all_org_access(org_code):
            org_sql = " AND pts.org_scope = 'assigned' AND pts.org_code = :org_code"
            params_rec["org_code"] = org_code
        row = conn.execute(
            text(
                f"""
                SELECT pts.building_id, pts.detection_date, pts.payload
                FROM published_timeline_snapshot pts
                WHERE pts.publish_id = :publish_id
                  AND pts.building_id = :building_id
                  AND pts.batch_id = :batch_id
                  AND pts.sheet = :sheet
                  AND pts.row_no = :row_no
                  {org_sql}
                LIMIT 1
                """
            ),
            params_rec,
        ).mappings().first()
        if row is None:
            return None
        found_item: dict[str, Any] | None = None
        for item in row["payload"] or []:
            if str(item.get("col_letter", "")).upper().strip() == col:
                found_item = item
                break
        if found_item is None or not is_safe_excel_cell(col, found_item.get("header")):
            return None
        det_date = row["detection_date"].isoformat() if row["detection_date"] is not None else None
        return EvidenceRecord(
            evidence_id=evidence_id,
            kind="excel_cell",
            subject_type="self_history",
            subject_id=case_short_alias,
            case_id=int(case_id),
            org_code=org_code,
            building_id=int(row["building_id"]),
            event_date=det_date,
            verified=True,
            allowed_summary=str(found_item.get("value") or ""),
            cell_ref=f"{col}{row_no}",
            field_label=str(found_item.get("header") or "历史台账记录"),
        )

    if kind == "clause":
        if tok.get("case_id") is not None and int(tok["case_id"]) != int(case_id):
            raise ExportBlockedError(
                "subject_mismatch",
                f"条文证据 {evidence_id} 归属其他事项。",
                details={"evidence_id": evidence_id},
            )
        edition_id = str(ref.get("edition_id") or "")
        clause_no = str(ref.get("clause_no") or "")
        row = conn.execute(
            text(
                f"""
                SELECT
                    c.clause_id, c.edition_id, c.clause_no, c.text_part, c.level, c.text,
                    c.page_from, c.page_to, c.download_verified, c.transcription_verified,
                    {_PAGES_READABLE_SQL},
                    {_CLAUSE_REVIEW_SQL},
                    se.doc_sha256, se.pdf_path
                FROM clauses c
                JOIN standard_edition se ON se.edition_id = c.edition_id
                WHERE c.edition_id = :edition_id
                  AND c.clause_no = :clause_no
                ORDER BY (c.text_part = '正文') DESC
                LIMIT 1
                """
            ),
            {"edition_id": edition_id, "clause_no": clause_no},
        ).mappings().first()
        if row is None:
            return EvidenceRecord(
                evidence_id=evidence_id,
                kind="clause",
                subject_type="standard_clause",
                subject_id=f"{edition_id}#{clause_no}",
                case_id=tok.get("case_id"),
                org_code=org_code,
                verified=False,
                text_part="正文",
                edition_code=edition_id,
                clause_no=clause_no,
            )
        evaluated = evaluate_clause_row(row)
        # Keep the legacy parameter callable, but it cannot waive provenance or
        # original-file integrity for a newly resolved Claim (including S3).
        verified = bool(evaluated["transcription_verified"] and evaluated["pdf_available"]
                        and evaluated["text_part"] == "正文")
        return EvidenceRecord(
            evidence_id=evidence_id,
            kind="clause",
            subject_type="standard_clause",
            subject_id=f"{evaluated['edition_id']}#{evaluated['clause_no']}",
            case_id=tok.get("case_id"),
            org_code=org_code,
            verified=verified,
            text_part=str(evaluated["text_part"]),
            edition_code=str(evaluated["edition_id"]),
            clause_no=str(evaluated["clause_no"]),
            page_no=evaluated["page_from"],
            allowed_summary=str(evaluated["text"] or ""),
        )

    return None
