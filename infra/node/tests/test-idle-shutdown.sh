#!/usr/bin/env bash
# Tests for idle-shutdown.sh using fake busy probes and clock. Runs anywhere.
set -euo pipefail

script="$(cd "$(dirname "$0")/.." && pwd)/idle-shutdown.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export IDLE_STATE_FILE="$tmp/last-busy" IDLE_DRY_RUN=1 IDLE_MINUTES=60

fails=0
expect() {
    local name="$1" pattern="$2" out="$3"
    if grep -q "$pattern" <<<"$out"; then
        echo "ok   - $name"
    else
        echo "FAIL - $name: expected /$pattern/, got: $out"
        fails=$((fails + 1))
    fi
}

t0=1000000

out="$(IDLE_NOW=$t0 IDLE_BUSY_CMD=false "$script")"
expect "first run after boot counts as busy" "busy" "$out"

out="$(IDLE_NOW=$((t0 + 30 * 60)) IDLE_BUSY_CMD=false "$script")"
expect "idle 30m stays up" "idle for 30m of 60m" "$out"

out="$(IDLE_NOW=$((t0 + 45 * 60)) IDLE_BUSY_CMD=true "$script")"
expect "activity resets the clock" "busy" "$out"

out="$(IDLE_NOW=$((t0 + 100 * 60)) IDLE_BUSY_CMD=false "$script")"
expect "55m after last activity stays up" "idle for 55m of 60m" "$out"

out="$(IDLE_NOW=$((t0 + 106 * 60)) IDLE_BUSY_CMD=false "$script")"
expect "61m after last activity powers off" "powering off" "$out"

(( fails == 0 )) && echo "all idle-shutdown tests passed" || exit 1
