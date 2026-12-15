#!/bin/sh
# Prepare the control plane before the API starts.
set -e

echo "pg_dump version: $(pg_dump --version 2>/dev/null || echo 'NOT FOUND')"

# The temporary backup working directory is recreated on every start so a
# crashed run cannot leave stale partial artifacts behind.
WORK_DIR="${BACKUP_WORK_DIR:-/var/lib/recoverabilitylab/work}"
rm -rf "${WORK_DIR:?}"/* 2>/dev/null || true
mkdir -p "$WORK_DIR"

echo "Applying Alembic migrations to the control plane database..."
alembic upgrade head

exec "$@"
