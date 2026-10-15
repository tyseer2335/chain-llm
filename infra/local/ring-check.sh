#!/usr/bin/env bash
# Smoke-test a prima-node image: start a 3-container ring on one machine, run one
# prompt on rank 0, and check that it generated text. Used locally and in CI.
#
#   infra/local/ring-check.sh [image] [model.gguf]
#
#   RING_CHECK_KEEP=1          leave the containers running for inspection
#   RING_CHECK_LAYER_WINDOW    layer split (default 8,8,8 for the 24-layer test model)
set -euo pipefail

# shellcheck source=infra/local/ring.sh
source "$(dirname "$0")/ring.sh"

RING_IMAGE="${1:-prima-node:dev}"
RING_MODEL="${2:-download/qwen2.5-0.5b-instruct-q4_k_m.gguf}"
RING_NODES=3
RING_PREFIX=prima-check
RING_NET=prima-ring-check
RING_SUBNET=172.28.0
timeout_s="${RING_CHECK_TIMEOUT:-300}"
prompt="Explain in one sentence what a distributed system is."

on_exit() { [[ -n "${RING_CHECK_KEEP:-}" ]] || ring_stop; }
trap on_exit EXIT

# Fixed layer split: Halda may drop slow nodes or keep the whole model on rank 0,
# which would leave the ring links untested.
ring_start PRIMA_N_PREDICT=32 PRIMA_LAYER_WINDOW="${RING_CHECK_LAYER_WINDOW:-8,8,8}" \
    "PRIMA_PROMPT=$prompt"

for ((i = 0; i < timeout_s; i += 2)); do
    [[ "$(docker inspect -f '{{.State.Running}}' "$RING_PREFIX-0")" == "false" ]] && break
    sleep 2
done
exit_code="$(docker inspect -f '{{.State.ExitCode}}' "$RING_PREFIX-0")"

# Read logs into variables: piping `docker logs` into an early-exiting grep trips pipefail
declare -a logs
for r in 0 1 2; do
    logs[r]="$(docker logs "$RING_PREFIX-$r" 2>&1)"
    window="$(grep -m1 -E "Using window size|No layer is assigned" <<<"${logs[r]}" || true)"
    link="$(grep -m1 "^\[netem\]" <<<"${logs[r]}" || true)"
    echo "rank $r: ${window:-no window info} | ${link:-no network emulation}"
done
log="${logs[0]}"
grep -E "prompt eval time|  eval time" <<<"$log" || true
echo "----- generated -----"
grep -m1 -F "$prompt" <<<"$log" || true

ok=1
for r in 0 1 2; do
    grep -q "^\[netem\]" <<<"${logs[r]}" || ok=0
done
for r in 1 2; do
    grep -q "Using window size: [1-9]" <<<"${logs[r]}" || ok=0
done

if [[ "$exit_code" != "0" ]] || ! grep -q "eval time" <<<"$log" || [[ "$ok" != "1" ]]; then
    echo "RING CHECK FAILED (rank 0 exit=$exit_code)" >&2
    for r in 0 1 2; do echo "== rank $r =="; docker logs --tail 30 "$RING_PREFIX-$r" 2>&1; done >&2
    exit 1
fi
echo "RING CHECK PASSED"
