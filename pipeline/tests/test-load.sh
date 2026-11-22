#!/usr/bin/env bash
# Load the fixture bucket into a real, empty Postgres database twice and check the
# tables, the views and that the second load changes nothing.
#
#   PGHOST=127.0.0.1 PGPORT=5432 PGUSER=prima PGPASSWORD=... PGDATABASE=prima pipeline/tests/test-load.sh
#
# Uses the PG* variables; CI runs it against a postgres:16 service container.
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT

PYTHONPATH="$here" python3 -m prima_pipeline ingest \
    --raw "$here/tests/fixtures/raw" --out "$out" --env prima-dev-test >/dev/null

load() {
    (cd "$out" && psql -X -q -v ON_ERROR_STOP=1 \
        -f "$here/sql/schema.sql" -f "$here/sql/load.sql" -f "$here/sql/curated.sql")
}
q() { psql -X -tA -c "$1"; }

fails=0
expect() {
    local name="$1" want="$2" got
    got="$(q "$3")"
    if [[ "$got" == "$want" ]]; then
        echo "ok   - $name"
    else
        echo "FAIL - $name: expected '$want', got '$got'"
        fails=$((fails + 1))
    fi
}

load
load  # again: must be a no-op

expect "clean runs loaded once" 6 "select count(*) from runs"
expect "one device row per rank (4 runs x 4 nodes, 2 runs x 3 nodes)" 22 "select count(*) from run_devices"
expect "bad runs quarantined with reasons" 3 "select count(*) from rejected_runs where cardinality(reasons) > 0"
expect "model metadata from the log" "16|2048 32|4096" \
    "select string_agg(num_layers || '|' || hidden_dim, ' ' order by num_layers) from models"
expect "prompts from the manifests" 3 "select count(*) from prompts"
expect "every pipeline run audited" 2 "select count(*) from pipeline_runs"
expect "TTFT by prompt length leaves the outlier out" "halda|512|2" \
    "select split || '|' || length_bucket || '|' || n_runs from ttft_by_prompt_length where cluster = 'hetero-4'"
expect "a cold-start decode speed is an outlier" "20261022T153000Z|{tpot_ms}" \
    "select run_id || '|' || metrics::text from run_outliers"
expect "bottleneck estimate per Halda run" 3 "select count(*) from run_bottleneck"
expect "repeat runs at temp 0 print the same output" "t" \
    "select outputs_match from correctness_checks where prompt_id = 'synthetic-v1-512'"
expect "speedup of the pipelined run over the same prompt and split" "docs-v1-926|64|5.70" \
    "select prompt_id || '|' || chunk_size || '|' || round(ttft_speedup::numeric, 2) from speedup_vs_baseline"
expect "pipelined and normal order print the same output" "t" \
    "select outputs_match from correctness_checks where prompt_id = 'docs-v1-926'"
expect "disk reads per device from stage timing (once vs every chunk)" "228.1|3261" \
    "select string_agg(prefill_disk_read_mb::text, '|' order by run_id) from run_devices where rank = 1 and prefill_disk_read_mb is not null"
expect "runs after an emptied page cache are flagged" 2 "select count(*) from runs where 'cold_cache' = any(flags)"
expect "published results load (header-only CSV until filled in)" 0 "select count(*) from reference_results"
expect "tables in public (restore.sh checks this)" 7 \
    "select count(*) from information_schema.tables where table_schema = 'public' and table_type = 'BASE TABLE'"

if (( fails > 0 )); then
    echo "$fails failed"
    exit 1
fi
echo "all load tests passed"
