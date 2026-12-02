"""Preserve G3 rendering coverage with explicitly synthetic test review proofs."""
import os

import pytest
from sqlalchemy import create_engine

from tests.wave04.review_fixture import install_synthetic_clause_reviews
from pipeline.standards.seed_272 import S0_REQUIRED_CLAUSES, STANDARD_ID


@pytest.fixture(scope="module", autouse=True)
def synthetic_citation_baseline():
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("Run G3 through scripts/full-regression.sh against its disposable database")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            install_synthetic_clause_reviews(conn, {f"{STANDARD_ID}:{c}" for c in S0_REQUIRED_CLAUSES})
        yield
    finally:
        engine.dispose()
