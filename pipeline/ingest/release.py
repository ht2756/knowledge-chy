"""Namespace-scoped publication from a separately reviewed JSON source inventory.

The manifest declares source_namespace, publish_mode, rows (one dict with all
KEY fields per expected timeline event), excluded_rows (source_sha256, sheet,
row_no, reason for raw rows without events), and index_exclusions (KEY + reason).
For incremental runs rows describe the complete resulting namespace, not the delta.
The manifest must come from the controlled source ledger, never the candidate DB.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy import Connection, text
from core.extract.rules import clauses, template


KEY = ("source_sha256", "sheet", "row_no", "building_id", "inspection_id", "track", "org_code")
COLUMNS = ("building_id track inspection_id detection_date editions_raw editions edition_era "
           "grade_code grade_raw source_column mapping_status defect_tags suggestion "
           "edition_matches_matrix mapping_version batch_id org_code org_scope raw_id payload "
           "source_file source_sha256 appraisal_name appraisal_type project_type damage_desc "
           "conclusion_raw sheet row_no").split()


def carry_snapshot(conn: Connection, parent: int, pid: int, bid: int, ns: str, mode: str) -> None:
    if not conn.scalar(text("SELECT EXISTS(SELECT FROM published_timeline_snapshot WHERE publish_id=:p)"), {"p": parent}):
        raise ValueError("Previous publish snapshot unavailable")
    cols = ', '.join(COLUMNS)
    selected = ', '.join('s.' + col for col in COLUMNS)
    conn.execute(text(f"""
        INSERT INTO published_timeline_snapshot (publish_id, {cols})
        SELECT :pid, {selected} FROM published_timeline_snapshot s
        JOIN import_batch b ON b.batch_id=s.batch_id
        WHERE s.publish_id=:parent AND (b.source_namespace <> :ns OR
            (:mode='incremental' AND NOT EXISTS (SELECT FROM inspection_source i
                WHERE i.batch_id=:bid AND i.inspection_id=s.inspection_id)))
    """), dict(parent=parent, pid=pid, bid=bid, ns=ns, mode=mode))


def _keys(rows, fields=KEY):
    keys = [tuple(row[k] for k in fields) for row in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate entries in source inventory")
    return set(keys)


def _difference(expected, actual):
    return {"missing": sorted(expected - actual, key=repr), "extra": sorted(actual - expected, key=repr)}


def compare_index_inputs(manifest: dict, index_rows) -> dict:
    """Compare actual exported source identities, not retrieval hits or chunk counts."""
    expected = _keys(manifest["rows"])
    excluded = _keys(manifest["index_exclusions"])
    if excluded - expected or any(not str(r.get("reason") or "").strip() for r in manifest["index_exclusions"]):
        raise ValueError("Invalid index exclusion or missing reason")
    if any(not k[-1] for k in expected - excluded):
        raise ValueError("Unassigned sources require an index exclusion")
    return _difference(expected - excluded, _keys(index_rows))


def iter_index_inputs(conn: Connection, pid: int, namespace: str):
    """Yield fixed-publish case input rows, including the original cell payload."""
    rows = conn.execute(text("""
        SELECT s.* FROM published_timeline_snapshot s JOIN import_batch b USING(batch_id)
        WHERE s.publish_id=:p AND b.source_namespace=:ns AND s.org_scope='assigned'
          AND s.org_code IS NOT NULL AND s.mapping_status='mapped' AND s.grade_code IS NOT NULL
        ORDER BY s.inspection_id, s.track
    """), {"p": pid, "ns": namespace}).mappings()
    for row in rows:
        if any(not template(sentence) for _, sentence in clauses(row['damage_desc'] or '')):
            yield row


def verify_manifest(conn, pid, batch, path: Path, mode: str) -> dict:
    data = Path(path).read_bytes()
    manifest = json.loads(data)
    if (manifest["source_namespace"], manifest["publish_mode"]) != (batch["source_namespace"], mode):
        raise ValueError("Manifest scope or publish mode mismatch")
    expected = _keys(manifest["rows"])
    excluded = manifest["excluded_rows"]
    excluded_keys = _keys(excluded, KEY[:3])
    if any(not str(r.get("reason") or "").strip() for r in excluded) or excluded_keys & {k[:3] for k in expected}:
        raise ValueError("Invalid raw source exclusion or missing reason")
    actual = conn.execute(text("""
        SELECT s.source_sha256,s.sheet,s.row_no,s.building_id,s.inspection_id,s.track,s.org_code
        FROM published_timeline_snapshot s JOIN import_batch b USING(batch_id)
        WHERE s.publish_id=:p AND b.source_namespace=:ns
    """), {"p": pid, "ns": batch["source_namespace"]}).mappings()
    actual_keys = _keys(actual)
    raw = conn.execute(text("SELECT sheet,row_no FROM raw_rows WHERE batch_id=:b"), {"b": batch["batch_id"]})
    expected_raw = {k[1:3] for k in expected | excluded_keys if k[0] == batch["source_sha256"]}
    audit = {"raw": _difference(expected_raw, set(raw)), "published": _difference(expected, actual_keys)}
    audit["index_input"] = compare_index_inputs(manifest, iter_index_inputs(conn, pid, batch['source_namespace']))
    if any(any(diff.values()) for diff in audit.values()) or not actual_keys:
        raise ValueError("Source manifest mismatch: " + json.dumps({**audit, "excluded_rows": excluded,
                         "index_exclusions": manifest['index_exclusions']}, ensure_ascii=False))
    return {**audit, "manifest_sha256": hashlib.sha256(data).hexdigest(), "manifest": manifest}
