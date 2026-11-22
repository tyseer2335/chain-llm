#!/usr/bin/env bash
# Start this node's prima.cpp process as one rank of the ring.
#
# Required env:
#   PRIMA_RANK      this node's rank (0 = master: runs the scheduler and takes the prompt)
#   PRIMA_WORLD     number of nodes in the ring
#   PRIMA_MASTER    IP of rank 0
#   PRIMA_NEXT      IP of rank (PRIMA_RANK + 1) % PRIMA_WORLD
#   PRIMA_MODEL     path to the .gguf file inside the container
# Optional env:
#   PRIMA_THREADS   threads to use (default: CPUs this container may use, see below)
#   PRIMA_PROMPT    prompt (rank 0 only)
#   PRIMA_PROMPT_FILE  read the prompt from this file instead (rank 0 only; long prompts)
#   PRIMA_TEMP      sampling temperature (rank 0 only; 0 = greedy, repeatable output)
#   PRIMA_SEED      sampler seed (rank 0 only)
#   PRIMA_N_PREDICT tokens to generate (rank 0 only, default 64)
#   PRIMA_CTX       context size (rank 0 only, default 1024)
#   PRIMA_LAYER_WINDOW  fixed layers per rank, e.g. 8,8,8 (rank 0 only; unset = Halda decides)
#   PRIMA_PREFETCH  1 (default): ask the OS to load the next layer window while waiting
#                   (--prefetch); 0 turns that off, to measure what prefetching does
#   PRIMA_UBATCH    prompt chunk size in tokens (-ub; default 512). Every rank must use
#                   the same value or the ring hangs. Above 2048 it raises -b to match.
#   PRIMA_MODE      "cli" (default): rank 0 answers PRIMA_PROMPT and exits
#                   "server": rank 0 runs llama-server (OpenAI-style chat API) and stays up
#   PRIMA_SERVER_PORT  server port (default 8080)
# Any arguments are passed through to llama-cli / llama-server.
set -euo pipefail

: "${PRIMA_RANK:?}" "${PRIMA_WORLD:?}" "${PRIMA_MASTER:?}" "${PRIMA_NEXT:?}" "${PRIMA_MODEL:?}"

# The profiler counts all online CPUs, not the container's CPU quota, so pass the
# thread count explicitly. cgroup v2 cpu.max is "<quota> <period>" or "max <period>".
default_threads() {
    local quota period
    if [[ -r /sys/fs/cgroup/cpu.max ]]; then
        read -r quota period < /sys/fs/cgroup/cpu.max
        if [[ "$quota" != "max" ]]; then
            echo $(( (quota + period - 1) / period ))
            return
        fi
    fi
    nproc
}
threads="${PRIMA_THREADS:-$(default_threads)}"

if [[ ! -f "$PRIMA_MODEL" ]]; then
    echo "model not found: $PRIMA_MODEL" >&2
    exit 1
fi

args=(
    -m "$PRIMA_MODEL"
    --world "$PRIMA_WORLD" --rank "$PRIMA_RANK"
    --master "$PRIMA_MASTER" --next "$PRIMA_NEXT"
    -t "$threads"
)
[[ "${PRIMA_PREFETCH:-1}" != "0" ]] && args+=(--prefetch)
if [[ -n "${PRIMA_UBATCH:-}" ]]; then
    args+=(-ub "$PRIMA_UBATCH")
    (( PRIMA_UBATCH > 2048 )) && args+=(-b "$PRIMA_UBATCH")
fi

program=llama-cli
mode="${PRIMA_MODE:-cli}"
if [[ "$PRIMA_RANK" == "0" && "$mode" == "server" ]]; then
    program=llama-server
    args+=(
        -c "${PRIMA_CTX:-4096}"
        --host 0.0.0.0 --port "${PRIMA_SERVER_PORT:-8080}"
    )
elif [[ "$PRIMA_RANK" == "0" ]]; then
    args+=(
        -c "${PRIMA_CTX:-1024}"
        -n "${PRIMA_N_PREDICT:-64}"
    )
    if [[ -n "${PRIMA_PROMPT_FILE:-}" ]]; then
        args+=(-f "$PRIMA_PROMPT_FILE")
    else
        args+=(-p "${PRIMA_PROMPT:-What is edge AI?}")
    fi
fi
if [[ "$PRIMA_RANK" == "0" ]]; then
    if [[ -n "${PRIMA_LAYER_WINDOW:-}" ]]; then
        args+=(--layer-window "$PRIMA_LAYER_WINDOW")
    fi
    if [[ -n "${PRIMA_TEMP:-}" ]]; then
        args+=(--temp "$PRIMA_TEMP")
    fi
    if [[ -n "${PRIMA_SEED:-}" ]]; then
        args+=(--seed "$PRIMA_SEED")
    fi
fi

if [[ -n "${NODE_NET_DELAY_MS:-}${NODE_NET_MBIT:-}" ]]; then
    "$(dirname "$0")/netem.sh"
fi

echo "[prima-node] $program rank=$PRIMA_RANK/$PRIMA_WORLD master=$PRIMA_MASTER next=$PRIMA_NEXT threads=$threads"
exec "$program" "${args[@]}" "$@"
