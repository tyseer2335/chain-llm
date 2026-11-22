#!/usr/bin/env bash
# Shared helpers for running a prima ring in local Docker containers. Sourced by
# ring-check.sh (CI test) and `./penv local` (sandbox).
#
# Nodes are started through infra/node/launch.sh with per-node env files, the same way
# EC2 nodes are, including memory/CPU limits and emulated Wi-Fi on ring traffic.
#
# Settings (set before calling ring_start):
#   RING_IMAGE    image to run                      RING_MODEL   host path to a .gguf
#   RING_NODES    number of nodes (2-4)             RING_PREFIX  container name prefix
#   RING_NET      docker network name               RING_SUBNET  first three octets, e.g. 172.28.0
#   RING_PUBLISH  optional rank-0 port mapping, e.g. 127.0.0.1:8080:8080
#   RING_RAM      optional memory limit per rank, e.g. 3g,256m,256m (default: ring_ram below)
#   RING_ENV_ALL  optional KEY=VALUE settings for every node, space-separated, e.g.
#                 "PRIMA_UBATCH=64" (the chunk size must be the same on every node)

ring_launch="$(cd "$(dirname "${BASH_SOURCE[0]}")/../node" && pwd)/launch.sh"

# Per-rank limits: a stronger rank 0 and weaker workers on slower links
#                 rank: 0     1     2     3
ring_ram=(             3g    2g    2g    2g)
ring_cpus=(            3     2     2     2)
ring_delay_ms=(        3     5     7     7)
ring_mbit=(            610   500   320   320)

ring_ip() { echo "${RING_SUBNET}.1$1"; }

# Remove this ring's containers and network
ring_stop() {
    local r
    for r in 0 1 2 3; do docker rm -f "${RING_PREFIX}-$r" >/dev/null 2>&1 || true; done
    docker network rm "$RING_NET" >/dev/null 2>&1 || true
}

# ring_start [KEY=VALUE ...]: start workers, then rank 0 with the given settings
ring_start() {
    local host_cpus model_dir model_file env_dir rank next cpus env_file extra kv
    local rams=("${ring_ram[@]}")
    [[ -n "${RING_RAM:-}" ]] && IFS=, read -r -a rams <<<"$RING_RAM"
    (( RING_NODES >= 2 && RING_NODES <= 4 )) || { echo "RING_NODES must be 2-4" >&2; return 1; }
    [[ -f "$RING_MODEL" ]] || { echo "model not found: $RING_MODEL" >&2; return 1; }

    # Docker rejects CPU limits above the machine's core count (CI runners have 2)
    host_cpus="$(docker info --format '{{.NCPU}}')"
    model_dir="$(cd "$(dirname "$RING_MODEL")" && pwd)"
    model_file="$(basename "$RING_MODEL")"
    env_dir="$(mktemp -d)"

    ring_stop
    docker network create --subnet "${RING_SUBNET}.0/24" "$RING_NET" >/dev/null

    # Workers first (highest rank down), so they're listening when rank 0 starts
    for (( rank = RING_NODES - 1; rank >= 0; rank-- )); do
        next=$(( (rank + 1) % RING_NODES ))
        cpus="${ring_cpus[$rank]}"
        (( cpus > host_cpus )) && cpus="$host_cpus"
        extra=""
        if (( rank == 0 )) && [[ -n "${RING_PUBLISH:-}" ]]; then
            extra=" -p $RING_PUBLISH"
        fi
        env_file="$env_dir/node$rank.env"
        cat >"$env_file" <<ENV
PRIMA_IMAGE=$RING_IMAGE
PRIMA_CONTAINER_PREFIX=$RING_PREFIX
PRIMA_RANK=$rank
PRIMA_WORLD=$RING_NODES
PRIMA_MASTER=$(ring_ip 0)
PRIMA_NEXT=$(ring_ip "$next")
PRIMA_MODEL_DIR=$model_dir
PRIMA_MODEL=/models/$model_file
NODE_RAM=${rams[$rank]:-${ring_ram[$rank]}}
NODE_CPUS=$cpus
NODE_NET_DELAY_MS=${ring_delay_ms[$rank]}
NODE_NET_MBIT=${ring_mbit[$rank]}
NODE_RING_CIDR=${RING_SUBNET}.0/24
DOCKER_NET_ARGS="--network $RING_NET --ip $(ring_ip "$rank")$extra"
ENV
        for kv in ${RING_ENV_ALL:-}; do echo "$kv" >>"$env_file"; done
        if (( rank == 0 )); then
            PRIMA_NODE_ENV="$env_file" "$ring_launch" --detach "$@" >/dev/null
        else
            PRIMA_NODE_ENV="$env_file" "$ring_launch" --detach >/dev/null
        fi
    done
    rm -rf "$env_dir"
}

# ring_layers: one line per rank with its layer assignment
ring_layers() {
    local r log window
    for (( r = 0; r < RING_NODES; r++ )); do
        log="$(docker logs "${RING_PREFIX}-$r" 2>&1 || true)"
        window="$(grep -m1 -E "Using window size|No layer is assigned" <<<"$log" || true)"
        echo "rank $r: ${window:-starting...}"
    done
}
