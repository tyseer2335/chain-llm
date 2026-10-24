#!/usr/bin/env bash
# Tests for run.sh (the node-side pipeline runner) with fake aws/docker, as on a dev
# node. The fake S3 is the fixture bucket. With PG* variables set (CI), the fake docker
# runs psql against that database, so this is the whole extract -> clean -> load path;
# without them it only checks the steps.
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

cat >"$tmp/node.env" <<ENV
PRIMA_REGION=us-east-1
PRIMA_ENV=prima-dev-test
PRIMA_RESULTS_BUCKET=results
PRIMA_POSTGRES_IMAGE=postgres:16
ENV
echo "POSTGRES_PASSWORD=${PGPASSWORD:-}" >"$tmp/db.env"

mkdir -p "$tmp/bin"
# Fake aws: `s3 sync s3://results/<prefix> <dir>` copies from the fixture bucket
cat >"$tmp/bin/aws" <<'AWS'
#!/usr/bin/env bash
echo "aws $*" >>"$FAKE_LOG"
if [[ "$1 $2" == "s3 sync" ]]; then
    src="${@: -2:1}" dst="${@: -1}"
    mkdir -p "$dst"
    cp -R "$FAKE_BUCKET/${src#s3://results/}." "$dst"
fi
exit 0
AWS
# Fake docker: `docker run ... postgres:16 psql ...` runs the local psql, with the
# container's /sql and /work mounts mapped back to host paths
cat >"$tmp/bin/docker" <<'DOCKER'
#!/usr/bin/env bash
echo "docker $*" >>"$FAKE_LOG"
[[ "$1" == run ]] || exit 0
shift
sql="" work=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --rm) shift ;;
        -v) case "$2" in *:/sql:ro) sql="${2%%:*}" ;; *:/work) work="${2%%:*}" ;; esac; shift 2 ;;
        --network|-e|-w) shift 2 ;;
        *) break ;;
    esac
done
shift  # image
cmd="$1"; shift
[[ "$cmd" == psql && -n "${PGHOST:-}" ]] || exit 0
args=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|-p|-U|-d) shift 2 ;;  # the test database comes from PG* variables
        *) args+=("${1//\/sql\//$sql/}"); shift ;;
    esac
done
cd "$work" && psql "${args[@]}"
DOCKER
# macOS has no flock; the lock itself isn't under test
command -v flock >/dev/null || printf '#!/bin/sh\nexit 0\n' >"$tmp/bin/flock"
chmod +x "$tmp/bin/"*
export PATH="$tmp/bin:$PATH" PRIMA_NODE_ENV="$tmp/node.env" PRIMA_DB_ENV="$tmp/db.env" \
    PRIMA_PIPELINE_DIR="$tmp/work" FAKE_LOG="$tmp/log" FAKE_BUCKET="$here/tests/fixtures/raw/"

fails=0
expect() {
    local name="$1" pattern="$2" out="$3"
    if grep -qE -- "$pattern" <<<"$out"; then
        echo "ok   - $name"
    else
        echo "FAIL - $name: expected /$pattern/ in:"
        # shellcheck disable=SC2001  # indent every line of the output
        sed 's/^/       /' <<<"$out"
        fails=$((fails + 1))
    fi
}

out="$("$here/run.sh" 2>&1)" || { echo "run.sh failed:"; echo "$out"; exit 1; }
log="$(cat "$FAKE_LOG")"
expect "extracts the runs from the results bucket" "aws s3 sync .* s3://results/runs/ $tmp/work/raw/runs/" "$log"
expect "extracts only prompt manifests" "--include \*/manifest.jsonl s3://results/prompts/" "$log"
expect "reports what it cleaned" "7 runs seen, 4 clean, 3 rejected; 2 prompts" "$out"
expect "says why each run was rejected" "rejected 20261022T151500Z: duplicate of run 20261022T150000Z" "$out"
expect "loads schema, data and views in order" "psql .*-f /sql/schema.sql -f /sql/load.sql -f /sql/curated.sql" "$log"
expect "uses dev's local database" "-h 127.0.0.1 -p 5432 -U prima -d prima" "$log"
expect "keeps an audit copy of the summary" "aws s3 cp .*summary.json s3://results/pipeline/" "$log"
if [[ -n "${PGHOST:-}" ]]; then
    expect "the database has the clean runs" "runs: 4 rows" "$out"
fi

if (( fails > 0 )); then
    echo "$fails failed"
    exit 1
fi
echo "all run.sh tests passed"
