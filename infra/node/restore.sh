#!/usr/bin/env bash
# Restore prod's database and results from the latest backup (run on node 0).
#
#   restore.sh              restore only if the database has no tables (used at boot)
#   restore.sh --force      restore even if the database already has data
#   restore.sh <dump-key>   restore a specific dump, e.g. pg/20261015T030000Z.dump
#
# Env: same as backup.sh.
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "$0")/db-env.sh"

force=0
key=""
case "${1:-}" in
    --force) force=1 ;;
    "") ;;
    *) key="$1"; force=1 ;;
esac

psql() {
    docker run --rm --network host -e PGPASSWORD "$PRIMA_POSTGRES_IMAGE" \
        psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$@"
}

tables="$(psql -tAc "select count(*) from information_schema.tables where table_schema = 'public'")"
if (( tables > 0 && force == 0 )); then
    echo "[restore] database already has $tables tables; nothing to do (use --force)"
    exit 0
fi

src="s3://${PRIMA_BACKUP_BUCKET}/${PRIMA_BACKUP_PREFIX}"
if [[ -z "$key" ]]; then
    # `aws s3 ls` fails when there are no backups yet (no such prefix)
    key="$({ aws s3 ls --region "$PRIMA_REGION" "${src}/pg/" || true; } | awk '{print $4}' | sort | tail -1)"
    if [[ -z "$key" ]]; then
        echo "[restore] no backups found under ${src}/pg/; starting empty"
        exit 0
    fi
    key="pg/${key}"
fi

dump="/tmp/prima-restore.dump"
trap 'rm -f "$dump"' EXIT
aws s3 cp --region "$PRIMA_REGION" "${src}/${key}" "$dump"
docker run --rm --network host -e PGPASSWORD -v /tmp:/tmp "$PRIMA_POSTGRES_IMAGE" \
    pg_restore --clean --if-exists --no-owner \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$dump"

aws s3 sync --region "$PRIMA_REGION" "${src}/results/" "s3://${PRIMA_RESULTS_BUCKET}"

echo "[restore] restored ${key} and results"
