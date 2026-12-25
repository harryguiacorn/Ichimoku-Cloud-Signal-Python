#!/usr/bin/env bash
# Fetch the hourly patch file from R2 (see cloud_signal/patches.py). Without it
# the scans still run, so nothing here fails the job.
set -uo pipefail

if [ -z "${R2_ACCOUNT_ID:-}" ] || [ -z "${R2_ACCESS_KEY_ID:-}" ] || [ -z "${R2_SECRET_ACCESS_KEY:-}" ]; then
  echo "No R2 secrets set"
  exit 0
fi
endpoint="${R2_ENDPOINT:-https://$R2_ACCOUNT_ID.r2.cloudflarestorage.com}"
target="$CLOUD_SIGNAL_PATCH_DIR/1h.parquet"
mkdir -p "$CLOUD_SIGNAL_PATCH_DIR"
status=$(printf 'user = "%s:%s"\n' "$R2_ACCESS_KEY_ID" "$R2_SECRET_ACCESS_KEY" |
  curl --config - --aws-sigv4 "aws:amz:auto:s3" --silent --show-error --retry 3 \
    --max-time 120 --output "$target.part" --write-out '%{http_code}' \
    "$endpoint/$R2_BUCKET/patches/1h.parquet")
case "$status" in
  200) mv "$target.part" "$target" && echo "Patch file: $(stat -c %s "$target") bytes" ;;
  404) rm -f "$target.part"; echo "No patch file" ;;
  *) rm -f "$target.part"; echo "::warning::Could not download the patch file (HTTP $status)" ;;
esac
exit 0
