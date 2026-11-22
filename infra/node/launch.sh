#!/usr/bin/env bash
# Host-side launcher: start this node's prima-node container with its resource limits.
#
# The node's fixed settings come from an env file written at boot (EC2 user-data) or by
# the local ring check. Per-run settings can be overridden as KEY=VALUE arguments.
#
#   launch.sh [--detach] [KEY=VALUE ...]
#   launch.sh --detach PRIMA_MODEL=/models/llama3-8b.gguf
#
# Node env file ($PRIMA_NODE_ENV, default /etc/prima/node.env):
#   PRIMA_IMAGE         image to run, e.g. ghcr.io/org/prima-node:<sha>
#   PRIMA_RANK, PRIMA_WORLD, PRIMA_MASTER, PRIMA_NEXT   ring position
#   PRIMA_MODEL_DIR     host directory with .gguf files (mounted read-only at /models)
#   PRIMA_MODEL         model path inside the container, e.g. /models/x.gguf
#   PRIMA_PROMPTS_DIR   host directory with prompt sets (default /var/lib/prima/prompts;
#                       mounted read-only at /prompts when it exists)
#   NODE_RAM            memory limit, e.g. 6g (unset = no limit)
#   NODE_CPUS           CPU limit, e.g. 2 (unset = no limit)
#   NODE_DISK_MBPS      disk read limit in MB/s on the device holding PRIMA_MODEL_DIR
#   NODE_NET_DELAY_MS   added one-way delay on ring traffic sent by this node
#   NODE_NET_MBIT       bandwidth cap on ring traffic sent by this node
#   NODE_RING_CIDR      subnet of the ring; only traffic to it is delayed/capped
#   DOCKER_NET_ARGS     extra docker flags, e.g. networking (default: --network host)
#   PRIMA_CONTAINER_PREFIX  container name prefix (default prima → prima-<rank>)
#   PRIMA_COLD=1        empty this machine's page cache before starting, so the node
#                       reads its weights from disk under its own memory limit (see below)
#   PRIMA_*             anything else is passed to start-ring.sh (PROMPT, N_PREDICT, ...)
set -euo pipefail

detach=0
if [[ "${1:-}" == "--detach" ]]; then
    detach=1
    shift
fi

node_env="${PRIMA_NODE_ENV:-/etc/prima/node.env}"
if [[ ! -r "$node_env" ]]; then
    echo "node env file not readable: $node_env" >&2
    exit 1
fi
set -a
# shellcheck source=/dev/null
source "$node_env"
for kv in "$@"; do
    [[ "$kv" == *=* ]] || { echo "expected KEY=VALUE, got: $kv" >&2; exit 1; }
    export "${kv?}"
done
set +a

: "${PRIMA_IMAGE:?}" "${PRIMA_RANK:?}" "${PRIMA_MODEL_DIR:?}"
name="${PRIMA_CONTAINER_PREFIX:-prima}-${PRIMA_RANK}"

args=(--name "$name")
# shellcheck disable=SC2206  # DOCKER_NET_ARGS is a list of flags
args+=(${DOCKER_NET_ARGS:---network host})
args+=(-v "${PRIMA_MODEL_DIR}:/models:ro")
# Prompt sets fetched by ./penv bench, readable as /prompts/<dataset>/<version>/<id>.txt
prompts_dir="${PRIMA_PROMPTS_DIR:-/var/lib/prima/prompts}"
[[ -d "$prompts_dir" ]] && args+=(-v "${prompts_dir}:/prompts:ro")

[[ -n "${NODE_RAM:-}" ]]  && args+=(--memory "$NODE_RAM" --memory-swap "$NODE_RAM")
[[ -n "${NODE_CPUS:-}" ]] && args+=(--cpus "$NODE_CPUS")

if [[ -n "${NODE_DISK_MBPS:-}" ]]; then
    # Throttle the whole disk that holds the models (and Docker's data, so the
    # profiler's fio probe sees the same limit). Needs a real block device.
    src="$(findmnt -no SOURCE -T "$PRIMA_MODEL_DIR" 2>/dev/null || true)"
    parent="$(lsblk -no PKNAME "$src" 2>/dev/null | head -1 || true)"
    disk="/dev/${parent:-$(basename "$src")}"
    if [[ -b "$disk" ]]; then
        args+=(--device-read-bps "${disk}:${NODE_DISK_MBPS}mb")
    else
        echo "[launch] warning: no block device for $PRIMA_MODEL_DIR; disk limit skipped" >&2
    fi
fi

if [[ -n "${NODE_NET_DELAY_MS:-}${NODE_NET_MBIT:-}" ]]; then
    args+=(--cap-add NET_ADMIN)
fi

# Pass every PRIMA_* and NODE_NET_*/NODE_RING_CIDR variable through to the container
while IFS='=' read -r key _; do
    case "$key" in
        PRIMA_IMAGE|PRIMA_MODEL_DIR|PRIMA_PROMPTS_DIR|PRIMA_NODE_ENV|PRIMA_CONTAINER_PREFIX) ;;
        PRIMA_*|NODE_NET_*|NODE_RING_CIDR) args+=(-e "$key") ;;
    esac
done < <(env)

docker rm -f "$name" >/dev/null 2>&1 || true

# Weights cached while an earlier container ran stay charged to that container after it
# is gone, and a new container that maps them is not charged, so its memory limit does
# not apply to them. With PRIMA_COLD=1 the page cache is emptied first. A privileged
# container shares the kernel, so this works on EC2 and in Docker Desktop alike.
if [[ "${PRIMA_COLD:-0}" == "1" ]]; then
    docker run --rm --privileged --entrypoint sh "$PRIMA_IMAGE" \
        -c 'sync; echo 3 > /proc/sys/vm/drop_caches' >/dev/null
fi

if (( detach )); then
    docker run -d "${args[@]}" "$PRIMA_IMAGE" >/dev/null
    echo "[launch] started $name (detached)"
else
    exec docker run "${args[@]}" "$PRIMA_IMAGE"
fi
