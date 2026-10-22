#!/usr/bin/env bash
# Tests for restore.sh with fake aws/docker. Runs anywhere (needs jq).
set -euo pipefail

script="$(cd "$(dirname "$0")/.." && pwd)/restore.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

cat >"$tmp/node.env" <<'ENV'
PRIMA_REGION=us-east-1
PRIMA_DB_HOST=db.example:5432
PRIMA_DB_SECRET_ARN=arn:secret
PRIMA_BACKUP_BUCKET=backups
PRIMA_BACKUP_PREFIX=prod
PRIMA_RESULTS_BUCKET=results
PRIMA_POSTGRES_IMAGE=postgres:16
ENV

# Fake aws: S3 listing comes from $FAKE_DUMPS (empty = prefix doesn't exist, which
# makes the real CLI exit 1); everything else succeeds and is logged
mkdir -p "$tmp/bin"
cat >"$tmp/bin/aws" <<'AWS'
#!/usr/bin/env bash
echo "aws $*" >>"$FAKE_LOG"
case "$1 $2" in
    "secretsmanager get-secret-value") echo '{"username":"prima","password":"pw"}' ;;
    "s3 ls") [[ -n "$FAKE_DUMPS" ]] || exit 1; printf '2026-10-22 04:00:15 833 %s\n' $FAKE_DUMPS ;;
esac
AWS
# Fake docker: psql reports $FAKE_TABLES tables; pg_restore is logged
cat >"$tmp/bin/docker" <<'DOCKER'
#!/usr/bin/env bash
echo "docker $*" >>"$FAKE_LOG"
[[ "$*" == *"psql"* ]] && echo "$FAKE_TABLES"
exit 0
DOCKER
chmod +x "$tmp/bin/"*
export PATH="$tmp/bin:$PATH" PRIMA_NODE_ENV="$tmp/node.env" FAKE_LOG="$tmp/log"

fails=0
expect() {
    local name="$1" pattern="$2" out="$3"
    if grep -q -- "$pattern" <<<"$out"; then
        echo "ok   - $name"
    else
        echo "FAIL - $name: expected /$pattern/, got: $out"
        fails=$((fails + 1))
    fi
}

run() { : >"$FAKE_LOG"; FAKE_TABLES="$1" FAKE_DUMPS="$2" "$script" "${@:3}" 2>&1; echo "exit=$?"; }

out="$(run 0 "")"
expect "no backups yet: starts empty instead of failing (first prod boot)" "starting empty" "$out"
expect "no backups yet: exits 0" "exit=0" "$out"

out="$(run 0 "20261021T070000Z.dump 20261022T070000Z.dump")"
expect "empty database: restores the newest dump" "restored pg/20261022T070000Z.dump" "$out"
expect "empty database: runs pg_restore" "pg_restore" "$(cat "$FAKE_LOG")"
expect "empty database: copies results back" "s3 sync --region us-east-1 s3://backups/prod/results/ s3://results" "$(cat "$FAKE_LOG")"

out="$(run 3 "20261022T070000Z.dump")"
expect "database with data: leaves it alone" "nothing to do" "$out"

out="$(run 3 "20261022T070000Z.dump" --force)"
expect "--force restores over existing data" "restored pg/20261022T070000Z.dump" "$out"

out="$(run 3 "" pg/20261020T070000Z.dump)"
expect "a named dump is restored" "restored pg/20261020T070000Z.dump" "$out"

(( fails == 0 )) && echo "all restore tests passed" || exit 1
