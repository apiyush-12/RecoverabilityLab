#!/bin/sh
# Object storage for the isolated recovery environment.
#
# This is a *separate* SeaweedFS instance with its own volume and its own
# credentials. It holds only data restored during verification, never company
# data, so the single identity here is intentionally broad: the verification
# worker creates and destroys a bucket per run.
#
# The isolation that matters is at the boundary, not inside: these credentials
# are valid only against this instance, which is reachable only from the
# recovery network, and the verification worker holds no credentials for the
# production instance beyond read-only access to the backup repository.
set -e

CONFIG_DIR=/etc/seaweedfs
CONFIG_FILE="$CONFIG_DIR/s3_config.json"

mkdir -p "$CONFIG_DIR"
sed -e "s|__RECOVERY_S3_ACCESS_KEY__|${RECOVERY_S3_ACCESS_KEY}|g" \
    -e "s|__RECOVERY_S3_SECRET_KEY__|${RECOVERY_S3_SECRET_KEY}|g" \
    /templates/s3_config.json.template > "$CONFIG_FILE"

exec weed server \
  -dir=/data \
  -master.volumeSizeLimitMB=256 \
  -volume.max=10 \
  -s3 \
  -s3.port=8333 \
  -s3.config="$CONFIG_FILE" \
  -filer \
  -ip=0.0.0.0 \
  -ip.bind=0.0.0.0
