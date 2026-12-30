#!/usr/bin/env bash
# Upload what the Lab needs to rebuild its history to R2, under lab-archive/:
#   sessions/<market>/<date>-{cloud,chikou}.csv.gz  each session's last tables
#   history/<ISO week>.tar.gz                       the week's last lab/data/history
# Nothing there is ever deleted. See RUNNERS.md, "The Lab's data".
set -euo pipefail

export AWS_ACCESS_KEY_ID="$R2_ACCESS_KEY_ID" AWS_SECRET_ACCESS_KEY="$R2_SECRET_ACCESS_KEY"
export AWS_DEFAULT_REGION=auto
# R2 does not need the newer default request checksums.
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required
root="$CLOUD_SIGNAL_LAB_ARCHIVE_DIR"
if [ ! -d "$root/sessions" ]; then
  echo "No Lab sessions to archive"
  exit 0
fi
mkdir -p "$root/history"
tar -czf "$root/history/$(date -u +%G-W%V).tar.gz" lab/data/history
aws s3 cp "$root" "s3://$R2_BUCKET/lab-archive/" --recursive --only-show-errors \
  --endpoint-url "https://$R2_ACCOUNT_ID.r2.cloudflarestorage.com"
echo "Archived $(find "$root" -type f | wc -l) files"
