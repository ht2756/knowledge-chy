"""Read-only audit for P1-8 "numeric wall" clause chunks.

Reproduces the independent review's finding: clause-view chunks whose body
(the text after the ``[edition standard] 条文 <no>`` prefix) is only digits,
dots, parentheses and minor OCR letters, i.e. table bodies that leaked into
the clause stream.

The output whitelist is used by ``pipeline.standards_chunk_ingest`` as a
regression fallback in addition to the density-based classifier.

Usage::

    python -m pipeline.standards.slice_quality_audit \
        --index-version wave02-standards-v1 \
        --output data/standards_work/inventory/numeric_wall_clause_whitelist.json

This script only runs SELECTs; it never writes the database.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy import text

from app.db import get_engine

PREFIX_RE = re.compile(r"^\[[^\]]*\]\s*条文\s+\S+\s*")
# Digits/dots/parentheses plus the OCR letters seen in the review sample
# (``o`` for 0, ``I``/``l`` for 1) and table pipes.
NUMERIC_BODY_RE = re.compile(r"^[0-9.()\s|oOIl/\-±]+$")

# The review counted one OCR-degraded fragment in GB/T 50621-2010 3.4.4 whose
# body still contains a little Chinese; it is kept as a manually reviewed
# entry so the whitelist matches the 84 chunk / 80 clause_id baseline.
MANUAL_REVIEW = (
    ("GB/T 50621-2010", "GB/T 50621-2010::附录::3.4.4"),
)


def _body(content: str) -> str:
    return PREFIX_RE.sub("", content or "").strip()


def audit(conn, index_version: str) -> dict:
    rows = conn.execute(
        text(
            """SELECT chunk_id, edition_id, clause_id, clause_no, content
               FROM kb_chunk
               WHERE index_version = :iv
                 AND corpus = 'standard'
                 AND active
                 AND view = 'clause'
               ORDER BY edition_id, clause_id, chunk_id"""
        ),
        {"iv": index_version},
    ).mappings().all()

    entries: dict[tuple[str, str], dict] = {}
    for row in rows:
        body = _body(row["content"])
        if not NUMERIC_BODY_RE.match(body):
            continue
        key = (row["edition_id"], row["clause_id"])
        entry = entries.setdefault(
            key,
            {
                "edition_id": row["edition_id"],
                "clause_id": row["clause_id"],
                "clause_no": row["clause_no"],
                "chunk_ids": [],
                "max_body_chars": 0,
                "source": "density_rule",
            },
        )
        entry["chunk_ids"].append(int(row["chunk_id"]))
        entry["max_body_chars"] = max(entry["max_body_chars"], len(body))

    for edition_id, clause_id in MANUAL_REVIEW:
        key = (edition_id, clause_id)
        if key in entries:
            entries[key]["source"] = "manual_review"
            continue
        chunk_rows = conn.execute(
            text(
                """SELECT chunk_id, clause_no
                   FROM kb_chunk
                   WHERE edition_id = :ed AND clause_id = :cid
                     AND index_version = :iv AND view = 'clause'
                   ORDER BY chunk_id"""
            ),
            {"ed": edition_id, "cid": clause_id, "iv": index_version},
        ).mappings().all()
        entries[key] = {
            "edition_id": edition_id,
            "clause_id": clause_id,
            "clause_no": chunk_rows[0]["clause_no"] if chunk_rows else None,
            "chunk_ids": [int(row["chunk_id"]) for row in chunk_rows],
            "max_body_chars": 0,
            "source": "manual_review",
        }

    ordered = sorted(entries.values(), key=lambda item: (item["edition_id"], item["clause_id"]))
    chunk_total = sum(len(item["chunk_ids"]) for item in ordered)
    return {
        "index_version": index_version,
        "rule": (
            "clause-view chunk body matches ^[0-9.()\\s|oOIl/\\-±]+$ "
            "after stripping the '[edition standard] 条文 <no>' prefix"
        ),
        "chunk_count": chunk_total,
        "clause_id_count": len(ordered),
        "by_edition": dict(sorted(Counter(item["edition_id"] for item in ordered).items())),
        "entries": ordered,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit numeric-wall clause chunks (read-only)")
    parser.add_argument("--index-version", default="wave02-standards-v1")
    parser.add_argument(
        "--output",
        default="data/standards_work/inventory/numeric_wall_clause_whitelist.json",
    )
    args = parser.parse_args(argv)

    engine = get_engine()
    with engine.connect() as conn:
        payload = audit(conn, args.index_version)

    output = Path(args.output)
    if not output.is_absolute():
        output = get_settings_repo_root() / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"numeric-wall chunks={payload['chunk_count']} "
        f"clause_ids={payload['clause_id_count']} -> {output}",
        file=sys.stderr,
    )
    for edition_id, count in payload["by_edition"].items():
        print(f"  {edition_id}: {count}", file=sys.stderr)
    return 0


def get_settings_repo_root() -> Path:
    from app.config import get_settings

    return get_settings().repo_root


if __name__ == "__main__":
    raise SystemExit(main())
