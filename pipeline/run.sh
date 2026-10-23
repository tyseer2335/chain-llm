#!/usr/bin/env bash
# Run the data pipeline on node 0: the environment's raw zone (its results bucket) ->
# clean and curated tables in its Postgres (RDS in prod, the container on node 0 in dev).
#
#   /opt/prima/pipeline/run.sh
#
# Runs after every `./penv run` / `./penv bench`, on demand with `./penv pipeline`, and
# nightly (prima-pipeline.timer, before the 07:00 UTC backup). Safe to run any time:
# it re-reads the whole raw zone and upserts, so repeated runs change nothing.
#
# Steps:
#   extract    aws s3 sync runs/ and prompt manifests to $work/raw (incremental)
#   clean      python3 -m prima_pipeline ingest: parse, validate, dedupe -> CSVs
#   load       psql: schema.sql, load.sql (one transaction), curated.sql (views)
#
# Env (from /etc/prima/node.env): PRIMA_REGION, PRIMA_ENV, PRIMA_RESULTS_BUCKET,
#   PRIMA_POSTGRES_IMAGE; in prod also PRIMA_DB_HOST and PRIMA_DB_SECRET_ARN.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=pipeline/db.sh
source "$here/db.sh"
: "${PRIMA_ENV:?}" "${PRIMA_RESULTS_BUCKET:?}"

work="${PRIMA_PIPELINE_DIR:-/var/lib/prima/pipeline}"
mkdir -p "$work"
# One pipeline at a time: the nightly timer and a run's trigger can overlap
exec 9>"$work/.lock"
flock 9

psql() { db_psql -v "$here/sql:/sql:ro" -v "$work/out:/work" -w /work -- "$@"; }

# At boot the database may still be starting (dev's container takes a few seconds)
for _ in $(seq 1 30); do
    docker run --rm --network host "$PRIMA_POSTGRES_IMAGE" \
        pg_isready -q -h "$DB_HOST" -p "$DB_PORT" && break
    sleep 5
done

bucket="s3://${PRIMA_RESULTS_BUCKET}"
echo "[pipeline] extract: ${bucket}/runs/ and prompt manifests"
aws s3 sync --region "$PRIMA_REGION" --only-show-errors --delete \
    "${bucket}/runs/" "$work/raw/runs/"
aws s3 sync --region "$PRIMA_REGION" --only-show-errors --delete \
    --exclude '*' --include '*/manifest.jsonl' "${bucket}/prompts/" "$work/raw/prompts/"

echo "[pipeline] clean"
rm -rf "$work/out"
PYTHONPATH="$here" python3 -m prima_pipeline ingest \
    --raw "$work/raw" --out "$work/out" --env "$PRIMA_ENV" >/dev/null
jq -r '"[pipeline]   \(.runs_seen) runs seen, \(.runs_loaded) clean, \(.runs_rejected) rejected; \(.prompts_loaded) prompts"' \
    "$work/out/summary.json"
jq -r '.rejected | to_entries[] | "[pipeline]   rejected \(.key): \(.value | join("; "))"' "$work/out/summary.json"
jq -r '.prompt_problems[] | "[pipeline]   prompt manifest: \(.)"' "$work/out/summary.json"

echo "[pipeline] load into ${DB_NAME}@${DB_HOST}"
psql -f /sql/schema.sql -f /sql/load.sql -f /sql/curated.sql

# Keep each run's summary next to the raw data, as an audit trail
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
aws s3 cp --region "$PRIMA_REGION" --only-show-errors \
    "$work/out/summary.json" "${bucket}/pipeline/${stamp}.json"

psql -tA -F ' ' -c "select 'runs', count(*) from runs
    union all select 'run_devices', count(*) from run_devices
    union all select 'models', count(*) from models
    union all select 'prompts', count(*) from prompts
    union all select 'rejected_runs', count(*) from rejected_runs" \
  | while read -r table n; do echo "[pipeline]   ${table}: ${n} rows"; done
echo "[pipeline] done"
