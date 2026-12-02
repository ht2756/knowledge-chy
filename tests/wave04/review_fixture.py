"""Synthetic citation proofs for disposable integration fixtures, never sign-offs.

The fixture intentionally binds a controlled DB row to a simulated review; the
real approval/import validation is covered separately by provenance tests.
"""
from hashlib import sha256
import json
import os
from pathlib import Path

from sqlalchemy import text


def synthetic_review_fields(row):
    review = {"reviewed_by": "SYNTHETIC-test-only-not-human", "reviewed_on": "2026-01-01",
              "differences": "SYNTHETIC integration fixture; not a business approval"}
    first, last = row["page_from"], row.get("page_to") or row["page_from"]
    ledger = {
        "edition": row["edition_id"], "standard_no": row.get("standard_code", row["edition_id"]),
        "pdf": Path(row["pdf_path"]).name, "pdf_sha256": row["doc_sha256"], "page_count": last,
        "pages": [{"number": n, "state": "readable", "review": review} for n in range(1, last + 1)],
        "clauses": [{"number": row["clause_no"], "text_part": row.get("text_part", "正文"),
                     "parent": row["clause_no"].split(".")[0], "tables": [], "text": row["text"], "first": first, "last": last,
                     "verified": True, "review": review}],
    }
    raw = json.dumps(ledger, ensure_ascii=False)
    return {"review_text_sha256": sha256(row["text"].encode()).hexdigest(),
            "review_provenance": {"raw": raw, "sha256": sha256(raw.encode()).hexdigest(),
                "standard_code": ledger["standard_no"], "edition_version": row.get("edition_version", "test"),
                "review_kind": "synthetic"}}


def install_synthetic_clause_reviews(conn, clause_ids=None):
    db_name = conn.scalar(text("SELECT current_database()"))
    if not (os.environ.get("APP_ENV") == "test" and (db_name.startswith("wave04_") or db_name == "wave03_disposable")):
        raise RuntimeError("synthetic proof fixtures require a disposable test database and APP_ENV=test")
    rows = conn.execute(text("""SELECT c.*, se.pdf_path,se.doc_sha256,se.version AS edition_version,s.code AS standard_code
        FROM clauses c JOIN standard_edition se USING(edition_id) JOIN standards s USING(standard_id)
        WHERE c.text_part='正文' AND c.download_verified AND c.page_from IS NOT NULL
          AND se.doc_sha256 IS NOT NULL""")).mappings().all()
    for row in rows:
        if clause_ids is not None and row["clause_id"] not in clause_ids:
            continue
        fields = synthetic_review_fields(row)
        proof = fields["review_provenance"]
        conn.execute(text("""INSERT INTO standard_review_ledger(ledger_sha256,ledger_raw,edition_id,edition_version,
            standard_code,doc_sha256,review_kind) VALUES(:digest,:raw,:edition,:version,:code,:pdf,'synthetic')
            ON CONFLICT(ledger_sha256) DO NOTHING"""), {
                "digest": proof["sha256"], "raw": proof["raw"], "edition": row["edition_id"],
                "version": row["edition_version"], "code": row["standard_code"], "pdf": row["doc_sha256"],
            })
        conn.execute(text("""UPDATE clauses SET review_ledger_sha256=:digest,review_text_sha256=:text_digest,
            transcription_verified=true WHERE clause_id=:clause"""), {"digest": proof["sha256"],
                "text_digest": fields["review_text_sha256"], "clause": row["clause_id"]})
