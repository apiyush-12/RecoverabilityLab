#!/bin/sh
set -eu

if [ "${RESEARCH_MODE_ENABLED:-false}" != "true" ]; then
  echo "RESEARCH_MODE_ENABLED is not true; the research runner will refuse to"
  echo "generate anything. Set it in .env and start the research profile."
fi

exec "$@"
