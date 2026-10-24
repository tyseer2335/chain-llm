#!/usr/bin/env bash
# Query this environment's database from node 0 (what `./penv db` runs).
#
#   query.sh                 row counts per table and the TTFT-by-prompt-length view
#   query.sh "<sql>"         any SQL
set -euo pipefail
# shellcheck source=pipeline/db.sh
source "$(dirname "$0")/db.sh"

if [[ $# -gt 0 ]]; then
    db_psql -- -c "$1"
    exit
fi
db_psql -- -c "select 'runs' as table_name, count(*) as rows from runs
    union all select 'run_devices', count(*) from run_devices
    union all select 'models', count(*) from models
    union all select 'prompts', count(*) from prompts
    union all select 'rejected_runs', count(*) from rejected_runs
    union all select 'reference_results', count(*) from reference_results" \
  -c "select system, model_id, cluster, split, length_bucket, n_runs,
             round(median_ttft_ms) as median_ttft_ms,
             round(median_prefill_ms_per_token::numeric) as prefill_ms_per_tok,
             round(median_tpot_ms::numeric) as median_tpot_ms
      from ttft_by_prompt_length order by 1, 2, 3, 4, 5"
