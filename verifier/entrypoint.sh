#!/bin/sh
set -eu

echo "pg_restore version: $(pg_restore --version 2>/dev/null || echo 'NOT FOUND')"

# Clear any workspace left behind by a crashed run. The directory holds only
# this worker's temporary download files, never backup packages themselves.
if [ -n "${VERIFIER_WORK_DIR:-}" ] && [ -d "${VERIFIER_WORK_DIR}" ]; then
  find "${VERIFIER_WORK_DIR}" -mindepth 1 -maxdepth 1 -exec rm -rf {} + || true
fi

exec "$@"
