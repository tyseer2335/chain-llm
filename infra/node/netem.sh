#!/usr/bin/env bash
# Emulate a home Wi-Fi link on ring traffic sent by this node.
#
# Only packets to NODE_RING_CIDR are delayed/capped, so SSM, S3 and image pulls on a
# host-networked EC2 node stay at full speed. Safe to re-run: it replaces any
# previous setup. Needs CAP_NET_ADMIN.
#
#   NODE_NET_DELAY_MS=5 NODE_NET_MBIT=500 NODE_RING_CIDR=10.0.1.0/24 netem.sh
set -euo pipefail

delay="${NODE_NET_DELAY_MS:-}"
rate="${NODE_NET_MBIT:-}"
cidr="${NODE_RING_CIDR:?NODE_RING_CIDR is required}"
dev="${NODE_NET_DEV:-$(ip -o route get "${cidr%/*}" | sed -n 's/.* dev \([^ ]*\).*/\1/p')}"

netem=()
[[ -n "$delay" ]] && netem+=(delay "${delay}ms")
[[ -n "$rate" ]]  && netem+=(rate "${rate}mbit")
if (( ${#netem[@]} == 0 )); then
    exit 0
fi

tc qdisc del dev "$dev" root 2>/dev/null || true
# prio's bands 1-2 carry normal traffic; ring traffic is steered into band 3 with netem
tc qdisc add dev "$dev" root handle 1: prio
tc qdisc add dev "$dev" parent 1:3 handle 30: netem "${netem[@]}"
tc filter add dev "$dev" parent 1:0 protocol ip prio 1 u32 match ip dst "$cidr" flowid 1:3

echo "[netem] $dev -> $cidr: ${netem[*]}"
