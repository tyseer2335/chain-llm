#!/usr/bin/env bash
# Run one prompt on rank 0 and save the run's raw record for the data pipeline:
#   s3://<results bucket>/runs/<run_id>/rank0.log   everything rank 0 printed
#   s3://<results bucket>/runs/<run_id>/meta.json   what the log doesn't say (env, profile,
#                                                   cluster limits, prompt id, image)
# The log is saved even when the run fails, so the pipeline can record why.
#
#   run-prompt.sh <run_id> [KEY=VALUE ...]
#
# KEY=VALUE pairs go to launch.sh (PRIMA_PROMPT=, PRIMA_PROMPT_FILE=, PRIMA_MODEL=,
# PRIMA_CTX=, PRIMA_N_PREDICT=, PRIMA_TEMP=, PRIMA_SEED=, PRIMA_LAYER_WINDOW=,
# PRIMA_UBATCH=, PRIMA_PIPELINE=, PRIMA_COLD=). Two are only recorded: PROMPT_ID= (from a prompt set)
# and SYSTEM= (default prima-batched with PRIMA_PIPELINE=1, else prima.cpp).
# Ranks 1..n must already be running (./penv run and ./penv bench start them).
set -euo pipefail

run_id="${1:?usage: run-prompt.sh <run_id> [KEY=VALUE ...]}"
shift
set -a
# shellcheck source=/dev/null
source "${PRIMA_NODE_ENV:-/etc/prima/node.env}"
set +a

prompt_id="" system="" launch=()
for kv in "$@"; do
    case "$kv" in
        PROMPT_ID=*) prompt_id="${kv#*=}" ;;
        SYSTEM=*) system="${kv#*=}" ;;
        *=*) launch+=("$kv"); export "${kv?}" ;;  # exported too, so meta.json records it
        *) echo "expected KEY=VALUE, got: $kv" >&2; exit 1 ;;
    esac
done

# the database compares pipelined runs ("prima-batched") with the stock order ("prima.cpp")
[[ -n "$system" ]] || { [[ "${PRIMA_PIPELINE:-0}" == "1" ]] && system=prima-batched || system=prima.cpp; }

started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
"$(dirname "$0")/launch.sh" --detach "${launch[@]}"
exit_code="$(docker wait prima-0)"
log="$(mktemp)"
trap 'rm -f "$log"' EXIT
docker logs prima-0 >"$log" 2>&1

# Written at boot from the cluster profile; older nodes don't have it
cluster="$(cat /etc/prima/cluster.json 2>/dev/null || echo '{}')"
meta="$(jq -n \
    --arg run_id "$run_id" --arg started "$started" --arg env "${PRIMA_ENV:-}" \
    --arg system "$system" --arg image "${PRIMA_IMAGE:-}" --arg model "${PRIMA_MODEL:-}" \
    --arg prompt_id "$prompt_id" --arg layer_window "${PRIMA_LAYER_WINDOW:-}" \
    --arg n_predict "${PRIMA_N_PREDICT:-}" --arg ctx "${PRIMA_CTX:-}" \
    --arg temp "${PRIMA_TEMP:-}" --arg seed "${PRIMA_SEED:-}" \
    --arg chunk_size "${PRIMA_UBATCH:-512}" --arg cold "${PRIMA_COLD:-0}" \
    --argjson exit_code "$exit_code" --argjson cluster "$cluster" '
    def opt: if . == "" then null else . end;
    def num: if . == "" then null else tonumber end;
    {run_id: $run_id, started_at: $started, env: $env, system: $system, image: $image,
     model: $model, prompt_id: ($prompt_id | opt), layer_window: ($layer_window | opt),
     n_predict: ($n_predict | num), ctx: ($ctx | num), temperature: ($temp | num),
     seed: ($seed | num), chunk_size: ($chunk_size | num), cold_cache: ($cold == "1"),
     exit_code: $exit_code,
     profile: $cluster.profile, cluster: $cluster.nodes}')"

dest="s3://${PRIMA_RESULTS_BUCKET}/runs/${run_id}"
aws s3 cp --region "$PRIMA_REGION" --only-show-errors "$log" "${dest}/rank0.log"
aws s3 cp --region "$PRIMA_REGION" --only-show-errors - "${dest}/meta.json" <<<"$meta"

grep -E 'Using window size|eval time' "$log" || true
echo ---
tail -c 2000 "$log" | grep -v llama_perf || true
echo "[run] ${dest}/ (exit ${exit_code})"
