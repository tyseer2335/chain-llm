#!/usr/bin/env bash
# Low-memory ring test on your laptop (Track A, A5): how much does each device read
# from disk per prompt, with pipelining off and on?
#
#   infra/local/lowmem-test.sh                      # defaults below
#   PIPE=1 RAM=280m UBATCH=64 RUNS=3 infra/local/lowmem-test.sh
#
# Settings (environment):
#   PIPE=0|1         pipelined prompt processing on rank 0 (default 0)
#   RAM=280m         memory limit of each worker (rank 0 gets RAM0, default 3g)
#   UBATCH=64        chunk size, on every node
#   RUNS=3           measured prompts, after one warm-up prompt
#   LAYER_WINDOW=2,2,2   3 rounds on Llama-3.2-1B's 16 layers
#   MODEL=download/Llama-3.2-1B-Instruct-Q4_K_M.gguf   (./penv local models add llama3.2-1b)
#   PROMPT_CHARS=3600    prompt length (from docs/pipelining-design.md; ~900 tokens)
#   IMAGE=prima-node:dev (build first: ./penv local start, or docker build)
#   PREFETCH=1       0 runs every node without --prefetch
#   MODE=server      server: one ring, cgroup counters around each prompt (below)
#                    cli: a fresh ring per prompt (llama-cli, PRIMA_STAGE_TIMING=1), then
#                    the per-device summary from the log, with each device's own count
#                    of what it read (python3 -m prima_pipeline stages)
#
# A 3-node ring with llama-server on rank 0. Two things make the memory limits real:
# - each rank reads its OWN copy of the model (one Docker volume per rank), and
# - the page cache is dropped before the ring starts.
# Otherwise pages cached by one container are charged to it, and another container
# that maps them is not charged at all, so its limit does not apply to them.
#
# Around each prompt it reads every container's cgroup counters and prints the change:
#   read MB   bytes read from the block device (io.stat rbytes)
#   majflt    page faults that waited for disk (memory.stat pgmajfault)
#   refault   pages read back in after being evicted (memory.stat workingset_refault_file)
# plus one "result" line per prompt for collecting into a table.
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
pipe="${PIPE:-0}" ram="${RAM:-280m}" ram0="${RAM0:-3g}" ub="${UBATCH:-64}" runs="${RUNS:-3}"
window="${LAYER_WINDOW:-2,2,2}" image="${IMAGE:-prima-node:dev}" mode="${MODE:-server}"
prefetch="${PREFETCH:-1}"
model_path="${MODEL:-$repo/download/Llama-3.2-1B-Instruct-Q4_K_M.gguf}"
model="$(basename "$model_path")"
nodes=3 prefix=prima-lowmem net=prima-lowmem subnet=172.30.0 port="${PORT:-18080}"

[[ -f "$model_path" ]] || { echo "model not found: $model_path (./penv local models add llama3.2-1b)" >&2; exit 1; }
for tool in docker jq curl awk; do
    command -v "$tool" >/dev/null || { echo "needs $tool" >&2; exit 1; }
done

stop() {
    local r
    for r in 0 1 2; do docker rm -f "$prefix-$r" >/dev/null 2>&1 || true; done
    docker network rm "$net" >/dev/null 2>&1 || true
}
stop

# one copy of the model per rank (separate files, so separate page cache pages)
for (( r = 0; r < nodes; r++ )); do
    vol="prima-lowmem-model-r$r"
    if ! docker run --rm -v "$vol:/m" --entrypoint test "$image" -f "/m/$model" 2>/dev/null; then
        echo "copying $model into volume $vol"
        docker run --rm -v "$vol:/m" -v "$(dirname "$model_path"):/src:ro" --entrypoint cp "$image" "/src/$model" /m/
    fi
done

envdir="$(mktemp -d)"
trap 'rm -rf "$envdir"' EXIT
prompt="$(head -c "${PROMPT_CHARS:-3600}" "$repo/docs/pipelining-design.md")"
printf '%s' "$prompt" >"$envdir/prompt.txt"

# start_ring KEY=VALUE...: a cold ring; the settings go to rank 0
start_ring() {
    local r extra
    stop
    # start cold (needs a privileged container; Docker Desktop's VM allows it)
    docker run --rm --privileged --entrypoint sh "$image" -c 'sync; echo 3 > /proc/sys/vm/drop_caches'
    docker network create --subnet "$subnet.0/24" "$net" >/dev/null
    for (( r = nodes - 1; r >= 0; r-- )); do
        extra=""
        (( r == 0 )) && extra=" -p 127.0.0.1:$port:8080"
        cat >"$envdir/node$r.env" <<ENV
PRIMA_IMAGE=$image
PRIMA_CONTAINER_PREFIX=$prefix
PRIMA_RANK=$r
PRIMA_WORLD=$nodes
PRIMA_MASTER=$subnet.10
PRIMA_NEXT=$subnet.1$(( (r + 1) % nodes ))
PRIMA_MODEL_DIR=prima-lowmem-model-r$r
PRIMA_MODEL=/models/$model
PRIMA_PROMPTS_DIR=$envdir
PRIMA_UBATCH=$ub
PRIMA_PREFETCH=$prefetch
NODE_RAM=${rams[$r]}
NODE_CPUS=2
NODE_NET_DELAY_MS=${delays[$r]}
NODE_NET_MBIT=${mbits[$r]}
NODE_RING_CIDR=$subnet.0/24
DOCKER_NET_ARGS="--network $net --ip $subnet.1$r$extra"
ENV
        if (( r == 0 )); then
            PRIMA_NODE_ENV="$envdir/node$r.env" "$repo/infra/node/launch.sh" --detach \
                PRIMA_CTX=2048 PRIMA_LAYER_WINDOW="$window" PRIMA_PIPELINE="$pipe" "$@" >/dev/null
        else
            PRIMA_NODE_ENV="$envdir/node$r.env" "$repo/infra/node/launch.sh" --detach >/dev/null
        fi
    done
}

rams=("$ram0" "$ram" "$ram") delays=(3 5 7) mbits=(610 500 320)
echo "pipe=$pipe worker_ram=$ram ubatch=$ub window=$window prefetch=$prefetch mode=$mode model=$model"

if [[ "$mode" == cli ]]; then
    for (( run = 1; run <= runs; run++ )); do
        start_ring PRIMA_MODE=cli PRIMA_PROMPT_FILE=/prompts/prompt.txt PRIMA_N_PREDICT=1 \
            PRIMA_TEMP=0 PRIMA_STAGE_TIMING=1
        docker wait "$prefix-0" >/dev/null
        docker logs "$prefix-0" >"$envdir/rank0.log" 2>&1
        echo "--- run $run"
        grep -m1 -E "pipeline: (on|off)" "$envdir/rank0.log" || true
        if ! (cd "$repo/pipeline" && python3 -m prima_pipeline stages "$envdir/rank0.log"); then
            tail -20 "$envdir/rank0.log"
        fi
        [[ -z "${SAVE_LOGS:-}" ]] || cp "$envdir/rank0.log" "$SAVE_LOGS-run$run.log"
    done
    stop
    exit 0
fi

start_ring PRIMA_MODE=server PRIMA_SERVER_PORT=8080
for (( i = 0; i < 120; i++ )); do
    curl -sf "http://127.0.0.1:$port/health" >/dev/null 2>&1 && break
    if [[ "$(docker inspect -f '{{.State.Running}}' "$prefix-0" 2>/dev/null)" != true ]]; then
        docker logs --tail 30 "$prefix-0" >&2
        echo "rank 0 exited" >&2
        exit 1
    fi
    sleep 2
done
curl -sf "http://127.0.0.1:$port/health" >/dev/null || { echo "server did not come up" >&2; exit 1; }

# counters of one container: read bytes, major faults, refaults, file bytes, anon bytes
counters() {
    # shellcheck disable=SC2016  # expanded inside the container
    docker exec "$1" sh -c '
        rb=$(awk "{for (i = 2; i <= NF; i++) if (\$i ~ /^rbytes=/) {split(\$i, a, \"=\"); s += a[2]}} END {print s + 0}" /sys/fs/cgroup/io.stat 2>/dev/null)
        awk -v rb="${rb:-0}" "/^pgmajfault /{m=\$2} /^workingset_refault_file /{f=\$2} /^file /{fi=\$2} /^anon /{an=\$2} END {print rb, m, f, fi, an}" /sys/fs/cgroup/memory.stat'
}
mb() { awk -v b="$1" 'BEGIN { printf "%.1f", b / 1048576 }'; }

body="$(jq -cn --arg p "$prompt" '{prompt: $p, n_predict: 1, temperature: 0, cache_prompt: false}')"

for (( run = 0; run <= runs; run++ )); do
    before=()
    for (( r = 0; r < nodes; r++ )); do before[r]="$(counters "$prefix-$r")"; done
    resp="$(curl -sf "http://127.0.0.1:$port/completion" -H 'Content-Type: application/json' -d "$body")"
    tokens="$(jq -r .timings.prompt_n <<<"$resp")"
    ms="$(jq -r '.timings.prompt_ms | floor' <<<"$resp")"
    label="run $run"
    (( run == 0 )) && label="warm-up"
    printf '%-8s prompt %s tokens in %s ms\n' "$label" "$tokens" "$ms"
    result="result pipe=$pipe ram=$ram ubatch=$ub window=$window run=$run tokens=$tokens prompt_ms=$ms"
    for (( r = 0; r < nodes; r++ )); do
        read -r b_rb b_mf b_rf _ _ <<<"${before[r]}"
        read -r a_rb a_mf a_rf a_file a_anon <<<"$(counters "$prefix-$r")"
        printf '   rank %d: read %8s MB  majflt %6d  refault %7d  (now file %s MB, anon %s MB)\n' "$r" \
            "$(mb $(( a_rb - b_rb )))" $(( a_mf - b_mf )) $(( a_rf - b_rf )) "$(mb "$a_file")" "$(mb "$a_anon")"
        result+=" r${r}_read_mb=$(mb $(( a_rb - b_rb ))) r${r}_majflt=$(( a_mf - b_mf ))"
    done
    echo "$result"
done
docker logs "$prefix-0" 2>&1 | grep -m1 -E "pipeline: (on|off)" || true
[[ -n "${KEEP:-}" ]] || stop
