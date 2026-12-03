"""Idempotent ingestion of standards inventory and v2 extracted elements into PostgreSQL."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, text

from core.tracks.seeds import (
    STANDARD_ALIAS_SEEDS,
    STANDARD_EDITION_SEEDS,
    STANDARDS_SEEDS,
    StandardAliasSeed,
    StandardEditionSeed,
    StandardSeed,
)
from pipeline.ingest.db import REPO_ROOT, get_engine
from pipeline.standards.basis_codes import BASIS_CODE_MAP, OTHER_LABEL
from pipeline.standards.build_ocr_handoff import select_full_scans
from pipeline.standards.v2 import schema

DEFAULT_INVENTORY_REL = "data/standards_work/inventory/standards_inventory.json"
DEFAULT_ELEMENTS_V2_REL = schema.DEFAULT_OUT_ROOT

# Preserve canonical edition_id PKs already seeded in core/tracks/seeds.py and
# referenced by existing inspection_standards / track_standard_rule / tests.
INVENTORY_TO_CANONICAL_EDITION: dict[str, str] = {
    "DB11/637-2015": "DB11/ 637-2015",
    "DB11/509-2017": "DB11/ 509-2017",
    "CECS 252-2019": "T/CECS 252-2019",
}
CANONICAL_TO_INVENTORY_EDITION: dict[str, str] = {
    v: k for k, v in INVENTORY_TO_CANONICAL_EDITION.items()
}

_CATEGORY_TO_LEVEL: dict[str, str] = {
    "北京地标": "地标",
    "国标": "国标",
    "行标": "行标",
    "协会标准": "团标",
    "政策文件": "政策文件",
    "技术导则": "技术导则",
}

_SEED_STDS_BY_ID: dict[str, StandardSeed] = {s.standard_id: s for s in STANDARDS_SEEDS}
_SEED_STDS_BY_CODE: dict[str, StandardSeed] = {s.code: s for s in STANDARDS_SEEDS}
_SEED_EDS_BY_ID: dict[str, StandardEditionSeed] = {e.edition_id: e for e in STANDARD_EDITION_SEEDS}
_SEED_ALIASES_BY_ALIAS: dict[str, StandardAliasSeed] = {a.alias: a for a in STANDARD_ALIAS_SEEDS}

_CODE_PARTS_RE = re.compile(
    r"^(T/)?(DB\s*\d+|GB|JGJ|CECS|GBJ)\s*(?:/\s*(T))?\s*(\d+(?:\.\d+)?)(-\d{2,4})?$"
)
_VALID_READABILITY = {schema.READABLE, schema.OCR_SUSPECT, schema.UNREADABLE}


def canonical_edition_id(edition_id: str) -> str:
    """Map an inventory edition_id to its canonical DB ``standard_edition.edition_id``."""
    raw = str(edition_id or "").strip()
    return INVENTORY_TO_CANONICAL_EDITION.get(raw, raw)


def _derive_standard_id_and_code(ed: dict[str, Any]) -> tuple[str, str]:
    """Deterministically derive ``(standard_id, code)`` preserving ``core/tracks/seeds.py``."""
    raw_eid = str(ed["edition_id"]).strip()
    canon_eid = canonical_edition_id(raw_eid)
    sc = str(ed.get("standard_code") or "").strip()

    if canon_eid in _SEED_EDS_BY_ID:
        sid = _SEED_EDS_BY_ID[canon_eid].standard_id
        return sid, _SEED_STDS_BY_ID[sid].code

    if sc == "CECS":
        m = re.match(r"^(?:T/)?(CECS\s+\d+)", raw_eid)
        code = m.group(1) if m else raw_eid
        if code == "CECS 252":
            return "T_CECS252", _SEED_STDS_BY_ID["T_CECS252"].code
        return re.sub(r"[^A-Za-z0-9]+", "_", code).strip("_"), code

    if sc in _SEED_STDS_BY_CODE:
        sid = _SEED_STDS_BY_CODE[sc].standard_id
        return sid, _SEED_STDS_BY_ID[sid].code
    if sc == "DB11/637":
        return "DB11_637", _SEED_STDS_BY_ID["DB11_637"].code
    if sc == "DB11/509":
        return "DB11_509", _SEED_STDS_BY_ID["DB11_509"].code

    code = sc or raw_eid
    if re.fullmatch(r"[A-Za-z0-9/.\-\s]+", code):
        sid = re.sub(r"[/.\-\s]+", "_", code).strip("_")
        return sid, code

    m_jjf = re.match(r"^京建发〔(\d{4})〕(\d+)号$", code)
    m_jfx = re.match(r"^京房修字〔(\d{4})〕(\d+)号$", code)
    m_jch = re.match(r"^建村函〔(\d{4})〕(\d+)号$", code)
    m_jzh = re.match(r"^建质质函〔(\d{4})〕(\d+)号$", code)
    if m_jjf:
        sid = f"JJF_{m_jjf.group(1)}_{m_jjf.group(2)}"
    elif m_jfx:
        sid = f"JFXZ_{m_jfx.group(1)}_{m_jfx.group(2)}"
    elif m_jch:
        sid = f"JCH_{m_jch.group(1)}_{m_jch.group(2)}"
    elif m_jzh:
        sid = f"JZZH_{m_jzh.group(1)}_{m_jzh.group(2)}"
    else:
        digest = hashlib.sha1(code.encode("utf-8")).hexdigest()[:8]
        ascii_part = re.sub(r"[^A-Za-z0-9]+", "_", code).strip("_")
        sid = f"DOC_{ascii_part}_{digest}" if ascii_part else f"DOC_{digest}"
    return sid, code


def _parse_iso_date(val: Any) -> date | None:
    if not val:
        return None
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _extract_version(ed: dict[str, Any], seed_ed: StandardEditionSeed | None) -> str:
    ver = str(ed.get("version") or "").strip()
    if ver:
        return ver
    if seed_ed and seed_ed.version:
        return seed_ed.version
    raw_eid = str(ed.get("edition_id") or "")
    m = re.search(r"[〔(]((?:19|20)\d{2})[〕)]", raw_eid)
    if m:
        return m.group(1)
    m2 = re.search(r"〔(\d{2})〕", raw_eid)
    if m2:
        yr = int(m2.group(1))
        return str(1900 + yr if yr >= 50 else 2000 + yr)
    pub = str(ed.get("publish_date") or "").strip()
    if len(pub) >= 4 and pub[:4].isdigit():
        return pub[:4]
    return ""


def _resolve_status(ed: dict[str, Any], seed_ed: StandardEditionSeed | None) -> str:
    if seed_ed is not None:
        return seed_ed.status
    inv_status = str(ed.get("status") or "").strip().lower()
    if inv_status == "current":
        return "现行"
    if inv_status == "superseded" or (ed.get("replaced_by") or []):
        return "废止"
    return "unknown"


def _select_primary_master(ed: dict[str, Any]) -> dict[str, Any] | None:
    files = ed.get("files") or []
    for entry in files:
        if entry.get("role") == "primary_master":
            return entry
    return files[0] if files else None


def _generate_code_variants(code: str, *, allow_db_t_toggle: bool = False) -> set[str]:
    """Generate spacing, ``/T``, ``T/CECS``, and bracket variants for a standard code."""
    raw = str(code or "").strip()
    if not raw:
        return set()
    variants: set[str] = {raw}

    m = _CODE_PARTS_RE.match(raw)
    if m:
        t_prefix, org, slash_t, num, year = m.groups()
        org_ns = re.sub(r"\s+", "", org)
        yr = year or ""
        if t_prefix or org_ns == "CECS":
            variants.update(
                {
                    f"T/CECS {num}{yr}",
                    f"T/CECS{num}{yr}",
                    f"T/ CECS {num}{yr}",
                    f"CECS {num}{yr}",
                    f"CECS{num}{yr}",
                }
            )
        elif "/" in raw:
            if slash_t:
                variants.update(
                    {
                        f"{org_ns}/T {num}{yr}",
                        f"{org_ns}/T{num}{yr}",
                        f"{org_ns}/ T {num}{yr}",
                        f"{org_ns}/ T{num}{yr}",
                    }
                )
                if allow_db_t_toggle:
                    variants.update({f"{org_ns}/{num}{yr}", f"{org_ns}/ {num}{yr}"})
            else:
                variants.update(
                    {
                        f"{org_ns}/{num}{yr}",
                        f"{org_ns}/ {num}{yr}",
                        f"DB 11/{num}{yr}" if org_ns == "DB11" else f"{org_ns}/{num}{yr}",
                    }
                )
                if allow_db_t_toggle:
                    variants.update(
                        {
                            f"{org_ns}/T {num}{yr}",
                            f"{org_ns}/T{num}{yr}",
                            f"{org_ns}/ T {num}{yr}",
                            f"{org_ns}/ T{num}{yr}",
                        }
                    )
        else:
            variants.update({f"{org_ns} {num}{yr}", f"{org_ns}{num}{yr}"})

    if "〔" in raw and "〕" in raw:
        for lb, rb in (("〔", "〕"), ("【", "】"), ("[", "]"), ("（", "）"), ("(", ")")):
            variants.add(raw.replace("〔", lb).replace("〕", rb))
    return {v for v in variants if v}


def _is_clean_name_alias(name: str) -> bool:
    s = name.strip()
    if not s or len(s) < 2:
        return False
    if "待核" in s or "疑为" in s or "疑误" in s or s.startswith("（") or s.startswith("("):
        return False
    return True


def _build_catalog_rows(
    inventory: dict[str, Any],
    *,
    elements_root: Path,
    repo_root: Path,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, dict[str, Any]],
]:
    """Prepare ``standards``, ``standard_edition``, and ``standard_aliases`` rows."""
    editions = inventory.get("editions") or []

    std_acc: dict[str, dict[str, Any]] = {}
    edition_rows: list[dict[str, Any]] = []
    ed_meta_by_canon: dict[str, dict[str, Any]] = {}
    concrete_editions_by_std: dict[str, list[str]] = defaultdict(list)

    for ed in editions:
        raw_eid = str(ed["edition_id"]).strip()
        canon_eid = canonical_edition_id(raw_eid)
        sid, std_code = _derive_standard_id_and_code(ed)
        seed_std = _SEED_STDS_BY_ID.get(sid)
        seed_ed = _SEED_EDS_BY_ID.get(canon_eid)

        pm = _select_primary_master(ed)
        rel_pdf_path = str(pm["file_path"]) if pm and pm.get("file_path") else None
        inv_sha256 = str(pm["file_sha256"]) if pm and pm.get("file_sha256") else None

        slug = schema.edition_slug(raw_eid)
        el_path = elements_root / slug / schema.ELEMENTS_FILE
        rel_el_path: str | None = None
        if el_path.exists():
            try:
                rel_el_path = el_path.resolve().relative_to(repo_root.resolve()).as_posix()
            except ValueError:
                rel_el_path = el_path.as_posix()

        # Recompute disk SHA-256 when PDF exists on disk (catches source file changes)
        disk_sha256: str | None = None
        if rel_pdf_path:
            pdf_abs = Path(rel_pdf_path)
            if not pdf_abs.is_absolute():
                pdf_abs = repo_root / pdf_abs
            if pdf_abs.is_file():
                disk_sha256 = schema.file_sha256(pdf_abs)

        effective_sha256 = disk_sha256 or inv_sha256

        if sid not in std_acc:
            if seed_std is not None:
                std_acc[sid] = {
                    "standard_id": sid,
                    "code": seed_std.code,
                    "name": seed_std.name,
                    "level": seed_std.level,
                    "mandatory": seed_std.mandatory,
                    "scope": seed_std.scope,
                    "doc_path": rel_el_path or seed_std.doc_path,
                }
            else:
                name_zh = str(ed.get("name_zh") or std_code).strip()
                cat = str(ed.get("category") or "").strip()
                level = _CATEGORY_TO_LEVEL.get(cat, cat or None)
                mandatory = bool(std_code.startswith("GB 55"))
                std_acc[sid] = {
                    "standard_id": sid,
                    "code": std_code,
                    "name": name_zh,
                    "level": level,
                    "mandatory": mandatory,
                    "scope": cat or None,
                    "doc_path": rel_el_path,
                }
        elif rel_el_path and (not std_acc[sid]["doc_path"] or "elements_v2" not in str(std_acc[sid]["doc_path"])):
            std_acc[sid]["doc_path"] = rel_el_path

        replaces_list = [canonical_edition_id(x) for x in (ed.get("replaces") or []) if x]
        supersedes = replaces_list[0] if replaces_list else (seed_ed.supersedes if seed_ed else None)
        effective_from = _parse_iso_date(ed.get("implement_date")) or (seed_ed.effective_from if seed_ed else None)
        effective_to = seed_ed.effective_to if seed_ed else None
        version = _extract_version(ed, seed_ed)
        status = _resolve_status(ed, seed_ed)
        doc_path = rel_el_path or (seed_ed.doc_path if seed_ed else None)

        ed_row = {
            "edition_id": canon_eid,
            "standard_id": sid,
            "version": version,
            "effective_from": effective_from,
            "effective_to": effective_to,
            "status": status,
            "supersedes": supersedes,
            "doc_path": doc_path,
            "doc_sha256": effective_sha256,
            "pdf_path": rel_pdf_path,
        }
        edition_rows.append(ed_row)
        ed_meta_by_canon[canon_eid] = {
            "raw_edition_id": raw_eid,
            "canonical_edition_id": canon_eid,
            "standard_id": sid,
            "standard_code": std_code,
            "slug": slug,
            "elements_dir": elements_root / slug,
            "rel_pdf_path": rel_pdf_path,
            "inv_sha256": inv_sha256,
            "disk_sha256": disk_sha256,
            "effective_sha256": effective_sha256,
            "has_files": bool(ed.get("files")),
        }
        if ed.get("files") or version:
            concrete_editions_by_std[sid].append(canon_eid)

    # Ensure every seeded standard / edition exists even if absent from inventory
    for s in STANDARDS_SEEDS:
        if s.standard_id not in std_acc:
            std_acc[s.standard_id] = {
                "standard_id": s.standard_id,
                "code": s.code,
                "name": s.name,
                "level": s.level,
                "mandatory": s.mandatory,
                "scope": s.scope,
                "doc_path": s.doc_path,
            }
    for se in STANDARD_EDITION_SEEDS:
        if se.edition_id not in ed_meta_by_canon:
            edition_rows.append(
                {
                    "edition_id": se.edition_id,
                    "standard_id": se.standard_id,
                    "version": se.version,
                    "effective_from": se.effective_from,
                    "effective_to": se.effective_to,
                    "status": se.status,
                    "supersedes": se.supersedes,
                    "doc_path": se.doc_path,
                    "doc_sha256": None,
                    "pdf_path": None,
                }
            )
            concrete_editions_by_std[se.standard_id].append(se.edition_id)

    # Build aliases with strict precedence:
    # 1. Seeded aliases (core/tracks/seeds.py)
    # 2. basis_codes.py codes and names
    # 3. Exact edition codes + formatting variants (space/no-space, DB11 /T, T/CECS, brackets)
    # 4. Yearless standard codes (edition_id if single concrete edition, else NULL)
    # 5. Clean name_zh and non-colliding excel_names
    aliases: dict[str, tuple[str, str | None]] = {}

    def _put_alias(alias: str, std_id: str, ed_id: str | None, *, overwrite: bool = False) -> None:
        key = alias.strip()
        if not key:
            return
        if overwrite or key not in aliases:
            aliases[key] = (std_id, ed_id)

    for al in STANDARD_ALIAS_SEEDS:
        _put_alias(al.alias, al.standard_id, al.edition_id, overwrite=True)

    # basis_codes.py codes & full 《...》 strings
    for bcode, bname in BASIS_CODE_MAP.items():
        if bname == OTHER_LABEL or bcode == "9999991":
            continue
        # Resolve target via seeded alias or matching edition
        if bcode in aliases:
            sid, eid = aliases[bcode]
            _put_alias(bname, sid, eid)
        elif "637-2024" in bname:
            _put_alias(bcode, "DB11_637", "DB11/T 637-2024")
            _put_alias(bname, "DB11_637", "DB11/T 637-2024")
        elif "637-2015" in bname:
            _put_alias(bcode, "DB11_637", "DB11/ 637-2015")
            _put_alias(bname, "DB11_637", "DB11/ 637-2015")
        elif "50023-2009" in bname:
            _put_alias(bcode, "GB50023", "GB 50023-2009")
            _put_alias(bname, "GB50023", "GB 50023-2009")
        elif "50011-2010" in bname:
            _put_alias(bcode, "GB50011", "GB 50011-2010")
            _put_alias(bname, "GB50011", "GB 50011-2010")

    # Canonical name_zh set per standard_id so noisy excel_names from another standard never hijack it
    canonical_name_to_sids: dict[str, set[str]] = defaultdict(set)
    for ed in editions:
        sid, _ = _derive_standard_id_and_code(ed)
        nzh = str(ed.get("name_zh") or "").strip()
        if _is_clean_name_alias(nzh):
            canonical_name_to_sids[nzh].add(sid)

    for ed in editions:
        raw_eid = str(ed["edition_id"]).strip()
        canon_eid = canonical_edition_id(raw_eid)
        sid, std_code = _derive_standard_id_and_code(ed)
        allow_db_toggle = sid in {"DB11_637", "DB11_509"} or raw_eid.startswith("DB11/")

        sc_raw = str(ed.get("standard_code") or "").strip()
        is_yearless_gap = (
            (not ed.get("files"))
            and (not str(ed.get("version") or "").strip())
            and raw_eid == sc_raw
        )
        ed_target = None if is_yearless_gap else canon_eid

        for eid_str in {raw_eid, canon_eid}:
            for variant in _generate_code_variants(eid_str, allow_db_t_toggle=allow_db_toggle):
                _put_alias(variant, sid, ed_target)

        # Yearless standard code variants
        concrete = sorted(set(concrete_editions_by_std.get(sid, [])))
        yearless_ed_target = concrete[0] if len(concrete) == 1 else None
        for variant in _generate_code_variants(std_code, allow_db_t_toggle=allow_db_toggle):
            _put_alias(variant, sid, yearless_ed_target)

        # name_zh (clean)
        nzh = str(ed.get("name_zh") or "").strip()
        if _is_clean_name_alias(nzh):
            _put_alias(nzh, sid, yearless_ed_target)

    # Secondary pass: excel_names (only when they don't belong to another standard's name_zh)
    excel_name_sids: dict[str, set[str]] = defaultdict(set)
    for ed in editions:
        sid, _ = _derive_standard_id_and_code(ed)
        for ex in ed.get("excel_names") or []:
            ex_s = str(ex or "").strip()
            if _is_clean_name_alias(ex_s):
                excel_name_sids[ex_s].add(sid)

    for ed in editions:
        sid, _ = _derive_standard_id_and_code(ed)
        concrete = sorted(set(concrete_editions_by_std.get(sid, [])))
        yearless_ed_target = concrete[0] if len(concrete) == 1 else None
        for ex in ed.get("excel_names") or []:
            ex_s = str(ex or "").strip()
            if not _is_clean_name_alias(ex_s):
                continue
            # Skip if this string is the canonical name_zh of a different standard
            owner_sids = canonical_name_to_sids.get(ex_s, set())
            if owner_sids and sid not in owner_sids:
                continue
            # Skip if ambiguous across multiple distinct standards unless already seeded
            if len(excel_name_sids.get(ex_s, set())) > 1 and ex_s not in aliases:
                continue
            _put_alias(ex_s, sid, yearless_ed_target)

    alias_rows = [
        {"alias": alias, "standard_id": sid, "edition_id": eid}
        for alias, (sid, eid) in sorted(aliases.items())
    ]

    return list(std_acc.values()), edition_rows, alias_rows, ed_meta_by_canon


def _passes_l2(ed_dir: Path, elements: dict[str, Any]) -> bool:
    """Match ``batch_report.py`` L2 check: clauses > 0, full page coverage, 0 structure_error."""
    clauses = elements.get("clauses") or []
    if not clauses:
        return False

    cov_path = ed_dir / schema.PAGE_COVERAGE_FILE
    anom_path = ed_dir / schema.ANOMALY_QUEUE_FILE
    if not cov_path.exists() or not anom_path.exists():
        return False

    coverage = json.loads(cov_path.read_text(encoding="utf-8"))
    pages = coverage.get("pages") or []
    page_count = int((elements.get("metadata") or {}).get("page_count") or 0)
    numbers = [p.get("page") for p in pages]
    if page_count <= 0 or len(pages) != page_count or numbers != list(range(1, page_count + 1)):
        return False

    queue = json.loads(anom_path.read_text(encoding="utf-8"))
    for item in queue.get("items") or []:
        if item.get("type") == schema.ANOM_STRUCTURE and item.get("severity") == schema.SEVERITY_ERROR:
            return False
    return True


def _select_ingestion_targets(
    inventory: dict[str, Any],
    ed_meta_by_canon: dict[str, dict[str, Any]],
    *,
    only: str | None = None,
    include_scans: bool = False,
) -> list[dict[str, Any]]:
    """Select which editions' clauses, tables, and page audits to ingest."""
    scan_raw_ids = {str(e["edition_id"]) for e, _ in select_full_scans(inventory)}
    scan_canon_ids = {canonical_edition_id(eid) for eid in scan_raw_ids}

    if only is not None:
        only_clean = only.strip()
        target_canon = canonical_edition_id(only_clean)
        if target_canon not in ed_meta_by_canon:
            # Also allow lookup by slug
            by_slug = {m["slug"]: k for k, m in ed_meta_by_canon.items()}
            if only_clean in by_slug:
                target_canon = by_slug[only_clean]
            else:
                raise ValueError(f"Unknown edition_id for --only: {only!r}")
        meta = ed_meta_by_canon[target_canon]
        el_path = Path(meta["elements_dir"]) / schema.ELEMENTS_FILE
        if not el_path.exists():
            raise FileNotFoundError(f"No v2 elements.json found for {target_canon}: {el_path}")
        return [meta]

    targets: list[dict[str, Any]] = []
    for canon_eid in sorted(ed_meta_by_canon):
        meta = ed_meta_by_canon[canon_eid]
        is_scan = canon_eid in scan_canon_ids
        if is_scan and not include_scans:
            continue
        ed_dir = Path(meta["elements_dir"])
        el_path = ed_dir / schema.ELEMENTS_FILE
        if not el_path.exists():
            continue
        elements = json.loads(el_path.read_text(encoding="utf-8"))
        clauses = elements.get("clauses") or []
        if not clauses:
            continue
        if is_scan:
            if include_scans:
                targets.append(meta)
        elif _passes_l2(ed_dir, elements):
            targets.append(meta)
    return targets


def _prepare_edition_payload(
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Read ``elements.json`` and ``page_coverage.json`` and prepare upsert rows."""
    canon_eid = meta["canonical_edition_id"]
    ed_dir = Path(meta["elements_dir"])
    elements = json.loads((ed_dir / schema.ELEMENTS_FILE).read_text(encoding="utf-8"))
    metadata = elements.get("metadata") or {}
    extractor_version = str(metadata.get("extractor_version") or schema.EXTRACTOR_VERSION)

    meta_sha256 = str(metadata.get("source_pdf_sha256") or "").strip() or None
    disk_sha256 = meta.get("disk_sha256")
    inv_sha256 = meta.get("inv_sha256")
    effective_sha256 = disk_sha256 or meta_sha256 or inv_sha256

    expected_sha = meta_sha256 or inv_sha256
    download_verified = bool(
        disk_sha256 is not None and expected_sha is not None and disk_sha256 == expected_sha
    )

    clause_rows: list[dict[str, Any]] = []
    seen_clause_keys: set[tuple[str, str]] = set()
    for c in elements.get("clauses") or []:
        clause_no = str(c.get("clause_no") or "").strip()
        if not clause_no:
            continue
        text_part = str(c.get("part") or schema.PART_BODY).strip() or schema.PART_BODY
        ckey = (clause_no, text_part)
        if ckey in seen_clause_keys:
            continue
        seen_clause_keys.add(ckey)

        clause_text = str(c.get("clean_text") or c.get("raw_text") or "").strip()
        text_sha = str(c.get("text_sha256") or schema.text_sha256(clause_text))
        bp_from = c.get("book_page_from")
        bp_to = c.get("book_page_to")
        page_from = int(c["page_from"]) if c.get("page_from") is not None else None
        page_to = int(c["page_to"]) if c.get("page_to") is not None else None

        if canon_eid == "京建发〔2010〕272号":
            clause_id = (
                f"JJF_2010_272:{clause_no}"
                if text_part == schema.PART_BODY
                else f"JJF_2010_272:{text_part}:{clause_no}"
            )
        else:
            clause_id = f"{canon_eid}::{text_part}::{clause_no}"

        clause_rows.append(
            {
                "clause_id": clause_id,
                "edition_id": canon_eid,
                "clause_no": clause_no,
                "parent_id": str(c.get("parent_id") or "").strip() or None,
                "level": "clause",
                "text": clause_text,
                "text_part": text_part,
                "mandatory": bool(c.get("is_mandatory")),
                "page_from": page_from,
                "page_to": page_to,
                "download_verified": download_verified,
                "applicability_status": "unconfirmed",
                "source_pdf_sha256": effective_sha256,
                "clause_text_sha256": text_sha,
                "book_page_from": str(bp_from) if bp_from is not None else None,
                "book_page_to": str(bp_to) if bp_to is not None else None,
                "page_spans": json.dumps(c.get("page_spans") or [], ensure_ascii=False),
                "synthetic_id": bool(c.get("synthetic_id", False)),
                "extractor_version": extractor_version,
            }
        )

    table_rows: list[dict[str, Any]] = []
    unnamed_counters: dict[tuple[str, int | None], int] = defaultdict(int)
    seen_table_keys: dict[tuple[str, str, int | None], int] = defaultdict(int)
    for t in elements.get("tables") or []:
        text_part = str(t.get("part") or schema.PART_BODY).strip() or schema.PART_BODY
        page_from = int(t["page_from"]) if t.get("page_from") is not None else None
        page_to = int(t["page_to"]) if t.get("page_to") is not None else None
        raw_table_no = str(t.get("table_no") or "").strip()
        if not raw_table_no:
            unnamed_counters[(text_part, page_from)] += 1
            seq = unnamed_counters[(text_part, page_from)]
            table_no = f"__unnamed_p{page_from if page_from is not None else 0}_{seq}"
        else:
            table_no = raw_table_no

        tkey = (text_part, table_no, page_from)
        seen_table_keys[tkey] += 1
        if seen_table_keys[tkey] > 1:
            table_no = f"{table_no}#{seen_table_keys[tkey]}"

        bbox_val = t.get("bbox")
        table_rows.append(
            {
                "table_id": f"{canon_eid}::{text_part}::{table_no}::{page_from if page_from is not None else 0}",
                "edition_id": canon_eid,
                "parent_clause_no": str(t.get("parent_clause_no") or "").strip() or None,
                "table_no": table_no,
                "title": str(t.get("title") or "").strip() or None,
                "text_part": text_part,
                "page_from": page_from,
                "page_to": page_to,
                "headers_json": json.dumps(t.get("headers") or [], ensure_ascii=False),
                "rows_json": json.dumps(t.get("rows_json") or [], ensure_ascii=False),
                "markdown": str(t.get("markdown") or ""),
                "units": json.dumps(t.get("units") or [], ensure_ascii=False),
                "footnotes": json.dumps(t.get("footnotes") or [], ensure_ascii=False),
                "bbox": json.dumps(bbox_val, ensure_ascii=False) if bbox_val is not None else None,
                "source_pdf_sha256": effective_sha256,
                "needs_review": bool(t.get("needs_review", False) or not raw_table_no),
                "extractor_version": extractor_version,
            }
        )

    page_audit_rows: list[dict[str, Any]] = []
    cov_path = ed_dir / schema.PAGE_COVERAGE_FILE
    if cov_path.exists():
        coverage = json.loads(cov_path.read_text(encoding="utf-8"))
        pages = coverage.get("pages") or []
        if not pages and coverage.get("page_profiles"):
            pages = [
                {"page": p.get("physical_page"), "readable": p.get("readable")}
                for p in coverage["page_profiles"]
            ]
        seen_pages: set[int] = set()
        for p in pages:
            pno = p.get("page")
            if not isinstance(pno, int) or pno < 1 or pno in seen_pages:
                continue
            seen_pages.add(pno)
            readability = str(p.get("readable") or schema.UNREADABLE).strip()
            if readability not in _VALID_READABILITY:
                readability = schema.OCR_SUSPECT
            page_audit_rows.append(
                {
                    "edition_id": canon_eid,
                    "page_no": pno,
                    "readability": readability,
                }
            )

    return {
        "edition_id": canon_eid,
        "effective_sha256": effective_sha256,
        "download_verified": download_verified,
        "clauses": clause_rows,
        "tables": table_rows,
        "page_audit": page_audit_rows,
    }


def _upsert_catalog(
    conn: Connection,
    std_rows: list[dict[str, Any]],
    edition_rows: list[dict[str, Any]],
    alias_rows: list[dict[str, Any]],
) -> dict[str, int]:
    """Idempotently upsert ``standards``, ``standard_edition``, and ``standard_aliases``."""
    existing_shas: dict[str, str | None] = dict(
        conn.execute(text("SELECT edition_id, doc_sha256 FROM standard_edition")).all()
    )
    sha_invalidated: list[str] = []

    for ed in edition_rows:
        eid = ed["edition_id"]
        old_sha = existing_shas.get(eid)
        new_sha = ed.get("doc_sha256")
        if old_sha is not None and new_sha is not None and old_sha != new_sha:
            sha_invalidated.append(eid)
            # Update ONLY revoked_at to satisfy 0008 protect_standard_review_ledger() trigger
            conn.execute(
                text(
                    """
                    UPDATE standard_review_ledger
                    SET revoked_at = now()
                    WHERE edition_id = :eid AND revoked_at IS NULL
                    """
                ),
                {"eid": eid},
            )
            conn.execute(
                text(
                    """
                    UPDATE clauses
                    SET transcription_verified = false,
                        review_ledger_sha256 = NULL,
                        review_text_sha256 = NULL,
                        verification_tier = 'nav_only'
                    WHERE edition_id = :eid
                    """
                ),
                {"eid": eid},
            )
            conn.execute(
                text(
                    """
                    UPDATE standard_edition
                    SET review_status = 'pending'
                    WHERE edition_id = :eid
                    """
                ),
                {"eid": eid},
            )

    if std_rows:
        conn.execute(
            text(
                """
                INSERT INTO standards (standard_id, code, name, level, mandatory, scope, doc_path)
                VALUES (:standard_id, :code, :name, :level, :mandatory, :scope, :doc_path)
                ON CONFLICT (standard_id) DO UPDATE SET
                    level = COALESCE(standards.level, EXCLUDED.level),
                    scope = COALESCE(standards.scope, EXCLUDED.scope),
                    doc_path = COALESCE(EXCLUDED.doc_path, standards.doc_path)
                """
            ),
            std_rows,
        )

    if edition_rows:
        conn.execute(
            text(
                """
                INSERT INTO standard_edition (
                    edition_id, standard_id, version, effective_from, effective_to,
                    status, supersedes, doc_path, doc_sha256, pdf_path, review_status
                )
                VALUES (
                    :edition_id, :standard_id, :version, :effective_from, :effective_to,
                    :status, :supersedes, :doc_path, :doc_sha256, :pdf_path, 'pending'
                )
                ON CONFLICT (edition_id) DO UPDATE SET
                    standard_id = EXCLUDED.standard_id,
                    version = COALESCE(NULLIF(EXCLUDED.version, ''), standard_edition.version),
                    effective_from = COALESCE(EXCLUDED.effective_from, standard_edition.effective_from),
                    effective_to = COALESCE(EXCLUDED.effective_to, standard_edition.effective_to),
                    status = EXCLUDED.status,
                    supersedes = COALESCE(EXCLUDED.supersedes, standard_edition.supersedes),
                    doc_path = COALESCE(EXCLUDED.doc_path, standard_edition.doc_path),
                    doc_sha256 = COALESCE(EXCLUDED.doc_sha256, standard_edition.doc_sha256),
                    pdf_path = COALESCE(EXCLUDED.pdf_path, standard_edition.pdf_path)
                """
            ),
            edition_rows,
        )

    if alias_rows:
        conn.execute(
            text(
                """
                INSERT INTO standard_aliases (alias, standard_id, edition_id)
                VALUES (:alias, :standard_id, :edition_id)
                ON CONFLICT (alias) DO UPDATE SET
                    standard_id = EXCLUDED.standard_id,
                    edition_id = EXCLUDED.edition_id
                """
            ),
            alias_rows,
        )

    return {"sha_invalidated_editions": len(sha_invalidated)}


def _upsert_edition_content(conn: Connection, payload: dict[str, Any]) -> dict[str, int]:
    """Idempotently upsert ``standard_page_audit``, ``clauses``, and ``clause_tables`` for 1 edition."""
    canon_eid = payload["edition_id"]
    page_audit_rows = payload["page_audit"]
    clause_rows = payload["clauses"]
    table_rows = payload["tables"]

    if page_audit_rows:
        conn.execute(
            text(
                """
                INSERT INTO standard_page_audit (edition_id, page_no, readability)
                VALUES (:edition_id, :page_no, :readability)
                ON CONFLICT (edition_id, page_no) DO UPDATE SET
                    readability = EXCLUDED.readability
                """
            ),
            page_audit_rows,
        )

    if clause_rows:
        # Preserve existing clause_id (e.g. JJF_2010_272:1.1 from seed_272) and
        # preserve transcription_verified ONLY when a non-revoked ledger exists and
        # the clause text still matches review_text_sha256.
        conn.execute(
            text(
                """
                INSERT INTO clauses (
                    clause_id, edition_id, clause_no, parent_id, level, text, text_part,
                    mandatory, page_from, page_to, download_verified,
                    transcription_verified, applicability_status,
                    source_pdf_sha256, clause_text_sha256, book_page_from, book_page_to,
                    page_spans, synthetic_id, verification_tier, extractor_version
                )
                VALUES (
                    :clause_id, :edition_id, :clause_no, :parent_id, :level, :text, :text_part,
                    :mandatory, :page_from, :page_to, :download_verified,
                    false, :applicability_status,
                    :source_pdf_sha256, :clause_text_sha256, :book_page_from, :book_page_to,
                    CAST(:page_spans AS jsonb), :synthetic_id, 'nav_only', :extractor_version
                )
                ON CONFLICT ON CONSTRAINT uq_clauses_edition_no_part DO UPDATE SET
                    parent_id = EXCLUDED.parent_id,
                    level = COALESCE(clauses.level, EXCLUDED.level),
                    text = EXCLUDED.text,
                    mandatory = EXCLUDED.mandatory,
                    page_from = EXCLUDED.page_from,
                    page_to = EXCLUDED.page_to,
                    download_verified = EXCLUDED.download_verified,
                    applicability_status = CASE
                        WHEN clauses.applicability_status = 'confirmed' THEN 'confirmed'
                        ELSE EXCLUDED.applicability_status
                    END,
                    source_pdf_sha256 = EXCLUDED.source_pdf_sha256,
                    clause_text_sha256 = EXCLUDED.clause_text_sha256,
                    book_page_from = EXCLUDED.book_page_from,
                    book_page_to = EXCLUDED.book_page_to,
                    page_spans = EXCLUDED.page_spans,
                    synthetic_id = EXCLUDED.synthetic_id,
                    extractor_version = EXCLUDED.extractor_version,
                    transcription_verified = CASE
                        WHEN clauses.transcription_verified = true
                         AND clauses.review_ledger_sha256 IS NOT NULL
                         AND clauses.review_text_sha256 = encode(sha256(convert_to(EXCLUDED.text, 'UTF8')), 'hex')
                         AND EXISTS (
                             SELECT 1 FROM standard_review_ledger rl
                             WHERE rl.ledger_sha256 = clauses.review_ledger_sha256
                               AND rl.edition_id = clauses.edition_id
                               AND rl.revoked_at IS NULL
                         )
                        THEN true
                        ELSE false
                    END,
                    review_ledger_sha256 = CASE
                        WHEN clauses.transcription_verified = true
                         AND clauses.review_ledger_sha256 IS NOT NULL
                         AND clauses.review_text_sha256 = encode(sha256(convert_to(EXCLUDED.text, 'UTF8')), 'hex')
                         AND EXISTS (
                             SELECT 1 FROM standard_review_ledger rl
                             WHERE rl.ledger_sha256 = clauses.review_ledger_sha256
                               AND rl.edition_id = clauses.edition_id
                               AND rl.revoked_at IS NULL
                         )
                        THEN clauses.review_ledger_sha256
                        ELSE NULL
                    END,
                    review_text_sha256 = CASE
                        WHEN clauses.transcription_verified = true
                         AND clauses.review_ledger_sha256 IS NOT NULL
                         AND clauses.review_text_sha256 = encode(sha256(convert_to(EXCLUDED.text, 'UTF8')), 'hex')
                         AND EXISTS (
                             SELECT 1 FROM standard_review_ledger rl
                             WHERE rl.ledger_sha256 = clauses.review_ledger_sha256
                               AND rl.edition_id = clauses.edition_id
                               AND rl.revoked_at IS NULL
                         )
                        THEN clauses.review_text_sha256
                        ELSE NULL
                    END,
                    verification_tier = CASE
                        WHEN clauses.transcription_verified = true
                         AND clauses.review_ledger_sha256 IS NOT NULL
                         AND clauses.review_text_sha256 = encode(sha256(convert_to(EXCLUDED.text, 'UTF8')), 'hex')
                         AND EXISTS (
                             SELECT 1 FROM standard_review_ledger rl
                             WHERE rl.ledger_sha256 = clauses.review_ledger_sha256
                               AND rl.edition_id = clauses.edition_id
                               AND rl.revoked_at IS NULL
                         )
                        THEN clauses.verification_tier
                        ELSE 'nav_only'
                    END
                """
            ),
            clause_rows,
        )

    if table_rows:
        db_clause_ids: dict[tuple[str, str], str] = {
            (str(r[0]), str(r[1])): str(r[2])
            for r in conn.execute(
                text("SELECT clause_no, text_part, clause_id FROM clauses WHERE edition_id = :eid"),
                {"eid": canon_eid},
            ).all()
        }
        enriched_tables: list[dict[str, Any]] = []
        for t in table_rows:
            parent_no = t["parent_clause_no"]
            cid = None
            if parent_no:
                cid = db_clause_ids.get((parent_no, t["text_part"])) or db_clause_ids.get(
                    (parent_no, schema.PART_BODY)
                )
            enriched_tables.append({**t, "clause_id": cid})

        conn.execute(
            text(
                """
                INSERT INTO clause_tables (
                    table_id, edition_id, clause_id, parent_clause_no, table_no, title,
                    text_part, page_from, page_to, headers_json, rows_json, markdown,
                    units, footnotes, bbox, source_pdf_sha256, needs_review, extractor_version
                )
                VALUES (
                    :table_id, :edition_id, :clause_id, :parent_clause_no, :table_no, :title,
                    :text_part, :page_from, :page_to, CAST(:headers_json AS jsonb),
                    CAST(:rows_json AS jsonb), :markdown,
                    CAST(:units AS jsonb), CAST(:footnotes AS jsonb),
                    CAST(:bbox AS jsonb), :source_pdf_sha256, :needs_review, :extractor_version
                )
                ON CONFLICT ON CONSTRAINT uq_clause_tables_edition_part_no_page DO UPDATE SET
                    clause_id = EXCLUDED.clause_id,
                    parent_clause_no = EXCLUDED.parent_clause_no,
                    title = EXCLUDED.title,
                    page_to = EXCLUDED.page_to,
                    headers_json = EXCLUDED.headers_json,
                    rows_json = EXCLUDED.rows_json,
                    markdown = EXCLUDED.markdown,
                    units = EXCLUDED.units,
                    footnotes = EXCLUDED.footnotes,
                    bbox = EXCLUDED.bbox,
                    source_pdf_sha256 = EXCLUDED.source_pdf_sha256,
                    needs_review = EXCLUDED.needs_review,
                    extractor_version = EXCLUDED.extractor_version
                """
            ),
            enriched_tables,
        )

    return {
        "clauses": len(clause_rows),
        "tables": len(table_rows),
        "page_audit": len(page_audit_rows),
    }


def ingest_v2(
    engine: Engine | None = None,
    *,
    database_url: str | None = None,
    inventory_path: Path | None = None,
    elements_root: Path | None = None,
    repo_root: Path | None = None,
    dry_run: bool = False,
    only: str | None = None,
    include_scans: bool = False,
) -> dict[str, Any]:
    """Ingest standards catalog, aliases, clauses, tables, and page audits idempotently."""
    resolved_repo = Path(repo_root or REPO_ROOT).resolve()
    resolved_inv = Path(inventory_path or (resolved_repo / DEFAULT_INVENTORY_REL)).resolve()
    resolved_el_root = Path(elements_root or (resolved_repo / DEFAULT_ELEMENTS_V2_REL)).resolve()

    if not resolved_inv.exists():
        raise FileNotFoundError(f"Standards inventory not found: {resolved_inv}")

    inventory = json.loads(resolved_inv.read_text(encoding="utf-8"))
    std_rows, edition_rows, alias_rows, ed_meta_by_canon = _build_catalog_rows(
        inventory, elements_root=resolved_el_root, repo_root=resolved_repo
    )
    targets = _select_ingestion_targets(
        inventory,
        ed_meta_by_canon,
        only=only,
        include_scans=include_scans,
    )
    payloads = [_prepare_edition_payload(meta) for meta in targets]

    total_clauses = sum(len(p["clauses"]) for p in payloads)
    total_tables = sum(len(p["tables"]) for p in payloads)
    total_pages = sum(len(p["page_audit"]) for p in payloads)

    if dry_run:
        return {
            "dry_run": True,
            "only": only,
            "include_scans": include_scans,
            "standards_planned": len(std_rows),
            "editions_planned": len(edition_rows),
            "aliases_planned": len(alias_rows),
            "content_editions_planned": len(payloads),
            "clauses_planned": total_clauses,
            "tables_planned": total_tables,
            "page_audit_planned": total_pages,
            "edition_ids": [p["edition_id"] for p in payloads],
        }

    db_engine = engine or get_engine(database_url)
    with db_engine.begin() as conn:
        catalog_stats = _upsert_catalog(conn, std_rows, edition_rows, alias_rows)
        ingested_clauses = 0
        ingested_tables = 0
        ingested_pages = 0
        for payload in payloads:
            counts = _upsert_edition_content(conn, payload)
            ingested_clauses += counts["clauses"]
            ingested_tables += counts["tables"]
            ingested_pages += counts["page_audit"]

        db_counts = {
            "standards": int(conn.scalar(text("SELECT count(*) FROM standards")) or 0),
            "standard_edition": int(conn.scalar(text("SELECT count(*) FROM standard_edition")) or 0),
            "standard_aliases": int(conn.scalar(text("SELECT count(*) FROM standard_aliases")) or 0),
            "clauses": int(conn.scalar(text("SELECT count(*) FROM clauses")) or 0),
            "clause_tables": int(conn.scalar(text("SELECT count(*) FROM clause_tables")) or 0),
            "standard_page_audit": int(conn.scalar(text("SELECT count(*) FROM standard_page_audit")) or 0),
            "verified_clauses": int(
                conn.scalar(text("SELECT count(*) FROM clauses WHERE transcription_verified")) or 0
            ),
        }

    return {
        "dry_run": False,
        "only": only,
        "include_scans": include_scans,
        "standards_upserted": len(std_rows),
        "editions_upserted": len(edition_rows),
        "aliases_upserted": len(alias_rows),
        "content_editions_ingested": len(payloads),
        "clauses_upserted": ingested_clauses,
        "tables_upserted": ingested_tables,
        "page_audit_upserted": ingested_pages,
        "sha_invalidated_editions": catalog_stats["sha_invalidated_editions"],
        "db_counts": db_counts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotently ingest standards inventory and elements_v2 into PostgreSQL"
    )
    parser.add_argument("--dry-run", action="store_true", help="Plan ingestion without writing to DB")
    parser.add_argument("--only", default=None, help="Ingest content only for the specified edition_id")
    parser.add_argument(
        "--include-scans",
        action="store_true",
        help="Also ingest scan/pseudo-text editions that have elements_v2 clauses",
    )
    parser.add_argument("--database-url", default=None, help="Optional SQLAlchemy database URL")
    args = parser.parse_args(argv)

    result = ingest_v2(
        database_url=args.database_url,
        dry_run=args.dry_run,
        only=args.only,
        include_scans=args.include_scans,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
