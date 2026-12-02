# Repository Guidelines

## Project Structure

Start with the master plan and Wave 01 implementation plan linked from `README.md`. Use `docs/archive/` for historical context only.

- `core/tracks/` holds classification, grading, and normalization rules. Keep these rules independent of web frameworks and databases.
- `pipeline/ingest/` contains the ingestion CLI, Excel loader, reconciliation logic, and timeline queries. Use `pipeline/standards/` for standards extraction and verification, and `pipeline/explore/` for exploratory scripts.
- `migrations/versions/` holds Alembic revisions. `docker/` contains the PostgreSQL and report-worker build definitions.
- `data/` holds local workbooks, standards PDFs, and intermediate outputs. Keep raw records out of commits; use anonymized examples in `tests/wave01/golden/`.

## Local Development

Run these commands from the repository root with Python 3.11+ and Docker Compose:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
cp -n .env.example .env  # Preserve any existing local settings.
docker compose up -d --build --wait db
alembic upgrade head
python -m pipeline.ingest --help
```

Before migrating or testing, confirm `DATABASE_URL` points to the disposable local database. Keep credentials in `.env`, never in fixtures or documentation.

## Coding Conventions

Use four-space indentation, `snake_case` for modules and functions, and `PascalCase` for classes. Follow neighboring functions' type annotations. Name migrations with a numeric revision and descriptive suffix, as in `0002_wave01_review_fixes.py`. No formatter or linter is configured in `pyproject.toml`.

## Testing

Run `python -m pytest` for the full suite. Some tests under `tests/wave01/unit/` require PostgreSQL; golden and acceptance tests also read local data. Name regression tests `test_<behavior>` in `test_*.py`. For ingestion changes, test that reruns preserve records and that timeline entries remain traceable to source cells. Use `tests/wave01/test_gates_e2e.py` to check the Wave 01 acceptance criteria; no percentage coverage threshold is configured.

## Commits and Pull Requests

Existing commits use `docs:` followed by a concise Chinese summary. Follow that pattern for documentation changes. In pull requests, identify the affected stage or acceptance criterion, describe the behavior change, and list the tests run. Flag migrations and identify any local inputs needed to reproduce results without attaching sensitive workbooks.
