#!/bin/sh
# Render the SeaweedFS S3 identity configuration from environment variables so
# that development credentials are never committed to the repository.
#
# Four identities are configured:
#   lab_dev            - admin, used by the demo application and the initialiser
#   backup_repository  - scoped: read-only on the source bucket, read/write on
#                        the backup repository bucket. The backup worker cannot
#                        modify or delete the company's production objects.
#   verifier_reader    - read and list on the backup repository bucket only.
#                        The verification worker can therefore read a backup
#                        package but cannot alter or delete one, and has no
#                        access at all to the company's production bucket.
#   research_workload  - read, write and list on the research bucket only.
#                        The research runner generates and damages synthetic
#                        documents with this identity and has no access to the
#                        company bucket or to the backup repository.
#
# backup_repository also reads the research bucket, because the backup engine
# captures the research workload the same way it captures any other.
set -e

CONFIG_DIR=/etc/seaweedfs
CONFIG_FILE="$CONFIG_DIR/s3_config.json"

mkdir -p "$CONFIG_DIR"
sed -e "s|__S3_ACCESS_KEY__|${S3_ACCESS_KEY}|g" \
    -e "s|__S3_SECRET_KEY__|${S3_SECRET_KEY}|g" \
    -e "s|__BACKUP_S3_ACCESS_KEY__|${BACKUP_S3_ACCESS_KEY}|g" \
    -e "s|__BACKUP_S3_SECRET_KEY__|${BACKUP_S3_SECRET_KEY}|g" \
    -e "s|__VERIFIER_S3_ACCESS_KEY__|${VERIFIER_S3_ACCESS_KEY}|g" \
    -e "s|__VERIFIER_S3_SECRET_KEY__|${VERIFIER_S3_SECRET_KEY}|g" \
    -e "s|__RESEARCH_S3_ACCESS_KEY__|${RESEARCH_S3_ACCESS_KEY}|g" \
    -e "s|__RESEARCH_S3_SECRET_KEY__|${RESEARCH_S3_SECRET_KEY}|g" \
    -e "s|__RESEARCH_S3_BUCKET__|${RESEARCH_S3_BUCKET}|g" \
    -e "s|__DEMO_S3_BUCKET__|${DEMO_S3_BUCKET}|g" \
    -e "s|__BACKUP_S3_BUCKET__|${BACKUP_S3_BUCKET}|g" \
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
