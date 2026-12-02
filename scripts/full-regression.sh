#!/usr/bin/env bash
# Run from any directory: bash scripts/full-regression.sh
# Requires the running local house-safety-db baseline, both built Compose images,
# repository .venv (dev dependencies), local standards/workbooks and Docker Compose.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
root=$(pwd -P)
if [[ ${1:-} != --clean-env ]]; then
    exec env -i PATH="$PATH" HOME="$HOME" LANG="${LANG:-en_US.UTF-8}" \
        bash "$root/scripts/full-regression.sh" --clean-env
fi
py="$root/.venv/bin/python"
project="r0reg$($py -c 'import secrets; print(secrets.token_hex(10))')"
result=$(mktemp -d "/tmp/${project}.XXXXXXXX")
result=$(cd "$result" && pwd -P)
printf 'Review directory: %s\n' "$result"
exec > >(tee "$result/run.log") 2>&1
export COMPOSE_PROJECT_NAME="$project" COMPOSE_FILE="$root/docker-compose.yml"
export APP_ENV=test PYTHON_DOTENV_DISABLED=1
export HOUSE_DB_CONTAINER="$project-db" HOUSE_WORKER_CONTAINER="$project-worker"
export HOUSE_DB_IMAGE=house-safety-kb-db HOUSE_WORKER_IMAGE=house-safety-kb-report-worker
export REPORT_OUTPUT_DIR="$result/reports" G3_ARTIFACT_DIR="$result/browser" POSTGRES_DB=wave03_disposable POSTGRES_USER=r0_runner
export POSTGRES_PASSWORD="$("$py" -c 'import secrets; print(secrets.token_hex(24))')"
export POSTGRES_PORT=127.0.0.1:0 POSTGRES_HOST=127.0.0.1
mkdir "$REPORT_OUTPUT_DIR"
dc=(docker compose -p "$project" -f "$COMPOSE_FILE" --profile report)
label=com.docker.compose.project
filter="label=$label=$project"
resources() {
    docker ps -aq --filter "$filter"
    docker volume ls -q --filter "$filter"
    docker network ls -q --filter "$filter"
}
[[ $(docker context inspect --format '{{.Endpoints.docker.Host}}') == unix://* ]]
[[ $(docker inspect -f "{{index .Config.Labels \"$label\"}}" house-safety-db) == house-safety-kb ]]
[[ $(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' house-safety-db) == db ]]
existing=$(resources)
[[ -z $existing ]]
baseline=$(docker inspect -f '{{.Id}}' house-safety-db)
cleanup() {
    rc=$?
    trap - EXIT
    if ! "${dc[@]}" down -v --timeout 5; then rc=1; fi
    if ! leftovers=$(resources) || [[ -n $leftovers ]]; then rc=1; fi
    printf 'project=%s exit=%s remaining_project_resources=%s\n' "$project" "$rc" "${leftovers:-none}" | tee "$result/status.txt"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"${dc[@]}" up --no-build -d --wait db
db=$("${dc[@]}" ps -q db)
[[ -n $db && $db != "$baseline" && $(docker inspect -f "{{index .Config.Labels \"$label\"}}" "$db") == "$project" ]]
binding=$("${dc[@]}" port db 5432)
[[ $binding =~ ^127\.0\.0\.1:([0-9]+)$ ]]
port=${BASH_REMATCH[1]}
export WAVE03_PG_URL="postgresql://$POSTGRES_USER:$POSTGRES_PASSWORD@127.0.0.1:$port/$POSTGRES_DB"
export DATABASE_URL="${WAVE03_PG_URL/postgresql:/postgresql+psycopg:}"
export R0_TEST_DATABASE_URL="${DATABASE_URL%/*}/r0_test" S4_TEST_PG16=1
cluster=$(docker exec "$db" psql -XAt -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'select system_identifier from pg_control_system()')
docker exec "$db" createdb -U "$POSTGRES_USER" r0_test
EXPECTED_CLUSTER="$cluster" "$py" - <<'PY'
import os
from sqlalchemy import create_engine, text
from pipeline.indexing.postgres import _connection_params
import psycopg

for var, db in [('DATABASE_URL', 'wave03_disposable'), ('R0_TEST_DATABASE_URL', 'r0_test')]:
    with create_engine(os.environ[var]).connect() as c:
        actual = c.execute(text('select current_database(), system_identifier::text from pg_control_system()')).one()
        if tuple(actual) != (db, os.environ['EXPECTED_CLUSTER']):
            raise SystemExit('wrong SQLAlchemy target')
with psycopg.connect(**_connection_params()) as c:
    if c.execute('select current_database(), system_identifier::text from pg_control_system()').fetchone() != ('wave03_disposable', os.environ['EXPECTED_CLUSTER']):
        raise SystemExit('wrong retrieval target')
PY
printf 'project=%s db=%s worker=%s cluster=%s endpoint=%s baseline_id=%s\n' "$project" "$db" "$HOUSE_WORKER_CONTAINER" "$cluster" "$binding" "$baseline"
# Stream directly: do not leave a baseline dump in the results directory.
docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$baseline" sh -ec \
    'exec pg_dump -Fc --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"' |
    docker exec -i "$db" pg_restore --exit-on-error --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"
"$py" -m alembic upgrade head
"${dc[@]}" up --no-build -d --wait report-worker
[[ $(docker inspect -f "{{index .Config.Labels \"$label\"}}" "$HOUSE_WORKER_CONTAINER") == "$project" ]]
[[ $(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/reports"}}{{.Source}}{{end}}{{end}}' "$HOUSE_WORKER_CONTAINER") == "$REPORT_OUTPUT_DIR" ]]
"$py" -m pytest -ra --junitxml="$result/pytest.xml"
"$py" - "$result/pytest.xml" <<'PY'
import sys
from xml.etree import ElementTree
root = ElementTree.parse(sys.argv[1])
if not root.findall('.//testcase') or root.findall('.//skipped'):
    raise SystemExit('Incomplete full regression: missing or skipped tests')
PY
