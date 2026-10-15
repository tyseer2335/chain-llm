#!/usr/bin/env bash
# Power off a dev node that has been idle for IDLE_MINUTES (default 60).
#
# Run every few minutes by prima-idle.timer. "Busy" means a prima container is running,
# an SSM session is open, or someone is logged in. Dev nodes are one-time spot
# instances created with shutdown behaviour "terminate", so powering off removes the
# node and its disk; `./penv up` recreates it.
#
# Overridable for testing:
#   IDLE_STATE_FILE  where the last-busy timestamp is kept
#   IDLE_BUSY_CMD    command that exits 0 when the node is busy
#   IDLE_NOW         current time in epoch seconds
#   IDLE_DRY_RUN=1   print instead of powering off
set -euo pipefail

idle_minutes="${IDLE_MINUTES:-60}"
state_file="${IDLE_STATE_FILE:-/var/lib/prima/last-busy}"
now="${IDLE_NOW:-$(date +%s)}"

is_busy() {
    if [[ -n "${IDLE_BUSY_CMD:-}" ]]; then
        bash -c "$IDLE_BUSY_CMD"
        return
    fi
    [[ -n "$(docker ps -q --filter 'name=^prima-' 2>/dev/null)" ]] && return 0
    pgrep -f ssm-session-worker >/dev/null 2>&1 && return 0
    [[ -n "$(who 2>/dev/null)" ]] && return 0
    return 1
}

mkdir -p "$(dirname "$state_file")"
# First run after boot counts as busy, so a fresh node gets a full idle window
if [[ ! -f "$state_file" ]] || is_busy; then
    echo "$now" >"$state_file"
    echo "[idle] busy; last-busy=$now"
    exit 0
fi

last_busy="$(cat "$state_file")"
idle_s=$(( now - last_busy ))
if (( idle_s < idle_minutes * 60 )); then
    echo "[idle] idle for $(( idle_s / 60 ))m of ${idle_minutes}m"
    exit 0
fi

echo "[idle] idle for $(( idle_s / 60 ))m; powering off"
if [[ -n "${IDLE_DRY_RUN:-}" ]]; then
    exit 0
fi
rm -f "$state_file"
systemctl poweroff
