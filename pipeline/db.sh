#!/usr/bin/env bash
# Sourced by run.sh and query.sh: load node settings and connect to this environment's
# database: prod's RDS (credentials from Secrets Manager, never on disk) or dev's
# Postgres container on node 0.
#
#   db_psql [docker run flags ...] -- [psql args ...]
#       psql from the postgres image, already pointed at the database
set -euo pipefail

set -a
# shellcheck source=/dev/null
source "${PRIMA_NODE_ENV:-/etc/prima/node.env}"
set +a
: "${PRIMA_REGION:?}" "${PRIMA_POSTGRES_IMAGE:?}"

if [[ -n "${PRIMA_DB_SECRET_ARN:-}" ]]; then
    # shellcheck source=/dev/null
    source /opt/prima/node/db-env.sh
else
    # shellcheck source=/dev/null
    source "${PRIMA_DB_ENV:-/etc/prima/db.env}"  # POSTGRES_PASSWORD, written at boot
    DB_HOST=127.0.0.1 DB_PORT=5432 DB_NAME=prima DB_USER=prima PGPASSWORD="$POSTGRES_PASSWORD"
fi
export PGPASSWORD

db_psql() {
    local flags=()
    while [[ $# -gt 0 && "$1" != "--" ]]; do flags+=("$1"); shift; done
    [[ $# -gt 0 ]] && shift
    docker run --rm --network host -e PGPASSWORD "${flags[@]}" "$PRIMA_POSTGRES_IMAGE" \
        psql -X -q -v ON_ERROR_STOP=1 -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$@"
}
