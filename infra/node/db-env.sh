#!/usr/bin/env bash
# Shared by backup.sh and restore.sh: load node settings and the managed database's
# credentials (from Secrets Manager, never stored on disk).
set -euo pipefail

set -a
# shellcheck source=/dev/null
source "${PRIMA_NODE_ENV:-/etc/prima/node.env}"
set +a

: "${PRIMA_REGION:?}" "${PRIMA_DB_HOST:?}" "${PRIMA_DB_SECRET_ARN:?}" \
  "${PRIMA_BACKUP_BUCKET:?}" "${PRIMA_BACKUP_PREFIX:?}" "${PRIMA_RESULTS_BUCKET:?}" \
  "${PRIMA_POSTGRES_IMAGE:?}"

DB_HOST="${PRIMA_DB_HOST%:*}"
DB_PORT="${PRIMA_DB_HOST##*:}"
DB_NAME="prima"

secret="$(aws secretsmanager get-secret-value --region "$PRIMA_REGION" \
    --secret-id "$PRIMA_DB_SECRET_ARN" --query SecretString --output text)"
DB_USER="$(jq -r .username <<<"$secret")"
PGPASSWORD="$(jq -r .password <<<"$secret")"
export DB_HOST DB_PORT DB_NAME DB_USER PGPASSWORD
