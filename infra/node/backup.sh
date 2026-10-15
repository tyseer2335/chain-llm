#!/usr/bin/env bash
# Back up prod's database and results into the backup bucket (run on node 0).
#
# The backup bucket belongs to bootstrap, not to prod, so these copies survive
# `./penv prod-destroy`. restore.sh reads them back.
#
# Env (from /etc/prima/node.env): PRIMA_REGION, PRIMA_DB_HOST, PRIMA_DB_SECRET_ARN,
#   PRIMA_BACKUP_BUCKET, PRIMA_BACKUP_PREFIX, PRIMA_RESULTS_BUCKET, PRIMA_POSTGRES_IMAGE
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "$0")/db-env.sh"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
dump="/tmp/prima-${stamp}.dump"
trap 'rm -f "$dump"' EXIT

docker run --rm --network host -e PGPASSWORD -v /tmp:/tmp "$PRIMA_POSTGRES_IMAGE" \
    pg_dump --format=custom --no-owner \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -f "$dump"

dest="s3://${PRIMA_BACKUP_BUCKET}/${PRIMA_BACKUP_PREFIX}"
aws s3 cp --region "$PRIMA_REGION" "$dump" "${dest}/pg/${stamp}.dump"
aws s3 sync --region "$PRIMA_REGION" --delete \
    "s3://${PRIMA_RESULTS_BUCKET}" "${dest}/results/"

echo "[backup] ${dest}/pg/${stamp}.dump + results synced"
