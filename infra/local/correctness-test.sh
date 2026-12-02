#!/usr/bin/env bash
# Correctness test on your laptop: does pipelining change the generated text?
#
# For each test ring (docs/pipelining-implementation-plan.md, "Test rings"), runs the same
# prompt with pipelining off and then on, greedy (temperature 0) with a fixed seed, and
# compares a fingerprint of what rank 0 printed. With SCRAMBLE=1 (the default) every rank
# runs with PRIMA_TEST_SCRAMBLE, which corrupts the KV position and drops the graph after
# every message, so the output is only right if each chunk's state comes from the chunk
# table. This is the laptop check behind the report's "82 of 83 runs matched".
#
#   infra/local/correctness-test.sh                 # the five test rings, once each
#   RINGS="2,3,3 2,6,2" RUNS=3 infra/local/correctness-test.sh
#
# Settings (environment):
#   RINGS="8,8 5,5,6 2,3,3 2,2,2 2,6,2"   layer windows; one device per number (2-4)
#   UBATCH=64        chunk size on every node (64 gives 14 chunks for the default prompt)
#   DEPTH=8          PRIMA_PIPELINE_DEPTH for the pipelined run
#   RUNS=1           off/on pairs per ring
#   SCRAMBLE=1       0 runs without the test hook
#   N_PREDICT=16     tokens to generate
#   PROMPT_CHARS=3600    prompt length (from docs/pipelining-design.md; ~900 tokens)
#   MODEL=download/Llama-3.2-1B-Instruct-Q4_K_M.gguf   (./penv local models add llama3.2-1b)
#   IMAGE=prima-node:dev, built from your working copy first (BUILD=0 skips the build)
#   SAVE_LOGS=dir    keep each run's rank-0 log there
#
# Exit status: 0 when every pair matched and every "on" run really pipelined.
# The unmodified system already prints different text about once in 30 runs on some
# rings (report, section 6.1), so rerun a ring that differs once before calling it a bug.
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=infra/local/ring.sh
source "$repo/infra/local/ring.sh"

rings="${RINGS:-8,8 5,5,6 2,3,3 2,2,2 2,6,2}"
ub="${UBATCH:-64}" depth="${DEPTH:-8}" runs="${RUNS:-1}" n_predict="${N_PREDICT:-16}"
RING_MODEL="${MODEL:-$repo/download/Llama-3.2-1B-Instruct-Q4_K_M.gguf}"
RING_IMAGE="${IMAGE:-prima-node:dev}"
RING_PREFIX=prima-correct RING_NET=prima-correct RING_SUBNET=172.31.0
timeout_s="${TIMEOUT:-600}"

[[ -f "$RING_MODEL" ]] || { echo "model not found: $RING_MODEL (./penv local models add llama3.2-1b)" >&2; exit 1; }
for tool in docker python3; do
    command -v "$tool" >/dev/null || { echo "needs $tool" >&2; exit 1; }
done

work="$(mktemp -d)"
on_exit() { ring_stop; rm -rf "$work"; }
trap on_exit EXIT
head -c "${PROMPT_CHARS:-3600}" "$repo/docs/pipelining-design.md" >"$work/prompt.txt"
[[ -z "${SAVE_LOGS:-}" ]] || mkdir -p "$SAVE_LOGS"

if [[ "${BUILD:-1}" != "0" ]]; then
    echo "building $RING_IMAGE from your working copy (cached builds take seconds)"
    docker build -q -f "$repo/.devops/prima-node.Dockerfile" -t "$RING_IMAGE" "$repo" >/dev/null
fi

# The fingerprint the results pipeline uses: SHA-256 of the text llama-cli printed
fingerprint() {
    python3 - "$1" "$repo/pipeline" <<'PY'
import hashlib, sys
sys.path.insert(0, sys.argv[2])
from prima_pipeline.parse_log import printed_output
out = printed_output(open(sys.argv[1], errors="replace").read())
print(hashlib.sha256(out.encode()).hexdigest() if out else "none")
PY
}

# run_once <windows> <pipe> <log>: a fresh ring, one prompt on rank 0, its log saved
run_once() {
    local windows="$1" pipe="$2" log="$3" i all
    RING_NODES="$(tr ',' '\n' <<<"$windows" | wc -l | tr -d ' ')"
    all="PRIMA_UBATCH=$ub PRIMA_PROMPTS_DIR=$work"
    [[ "${SCRAMBLE:-1}" == "1" ]] && all+=" PRIMA_TEST_SCRAMBLE=1"  # any value turns it on
    RING_ENV_ALL="$all" ring_start PRIMA_MODE=cli PRIMA_PROMPT_FILE=/prompts/prompt.txt \
        PRIMA_N_PREDICT="$n_predict" PRIMA_TEMP=0 PRIMA_SEED=490 \
        PRIMA_LAYER_WINDOW="$windows" PRIMA_PIPELINE="$pipe" PRIMA_PIPELINE_DEPTH="$depth"
    for (( i = 0; i < timeout_s; i += 2 )); do
        [[ "$(docker inspect -f '{{.State.Running}}' "$RING_PREFIX-0")" == "false" ]] && break
        sleep 2
    done
    docker logs "$RING_PREFIX-0" >"$log" 2>&1 || true
    ring_stop
}

prompt_ms() { grep -m1 "prompt eval time" "$1" | sed -E 's/.*= *([0-9.]+) ms.*/\1/' || echo "?"; }

echo "rings: $rings | chunk $ub, depth $depth, $runs run(s) each, scramble ${SCRAMBLE:-1}"
printf '%-8s %-4s %-12s %-12s %-10s %-10s %s\n' ring run off on off_ms on_ms result
pairs=0 matched=0 bad=0
for windows in $rings; do
    for (( run = 1; run <= runs; run++ )); do
        off_log="$work/off.log" on_log="$work/on.log"
        run_once "$windows" 0 "$off_log"
        run_once "$windows" 1 "$on_log"
        off_fp="$(fingerprint "$off_log")" on_fp="$(fingerprint "$on_log")"
        if [[ -n "${SAVE_LOGS:-}" ]]; then
            cp "$off_log" "$SAVE_LOGS/${windows//,/-}-run$run-off.log"
            cp "$on_log" "$SAVE_LOGS/${windows//,/-}-run$run-on.log"
        fi
        pairs=$(( pairs + 1 ))
        if [[ "$off_fp" == none || "$on_fp" == none ]]; then
            result="FAILED (no output; see the log with SAVE_LOGS)"; bad=$(( bad + 1 ))
        elif ! grep -q "pipeline: on" "$on_log"; then
            result="NOT PIPELINED ($(grep -m1 -o "pipeline: off.*" "$on_log" || echo "no pipeline line"))"
            bad=$(( bad + 1 ))
        elif [[ "$off_fp" == "$on_fp" ]]; then
            result="same output"; matched=$(( matched + 1 ))
        else
            result="DIFFERENT OUTPUT"; bad=$(( bad + 1 ))
        fi
        printf '%-8s %-4s %-12s %-12s %-10s %-10s %s\n' "$windows" "$run" "${off_fp:0:10}" \
            "${on_fp:0:10}" "$(prompt_ms "$off_log")" "$(prompt_ms "$on_log")" "$result"
    done
done

echo "$matched of $pairs pairs matched"
(( bad == 0 ))
