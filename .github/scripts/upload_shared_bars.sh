#!/usr/bin/env bash
# Upload the shared bars to R2 (S3 API), the manifest last: a reader that sees
# a manifest then finds the files it lists. See RUNNERS.md, "Shared bars".
# R2_PREFIX (e.g. "history/") puts everything in a subfolder.
set -euo pipefail

root="$CLOUD_SIGNAL_SHARED_BARS_DIR"
endpoint="${R2_ENDPOINT:-https://$R2_ACCOUNT_ID.r2.cloudflarestorage.com}"

upload() {
  # The key goes in through stdin, so it never shows in the process list.
  printf 'user = "%s:%s"\n' "$R2_ACCESS_KEY_ID" "$R2_SECRET_ACCESS_KEY" |
    curl --config - --aws-sigv4 "aws:amz:auto:s3" --fail-with-body --silent --show-error \
      --retry 4 --retry-all-errors --max-time 300 \
      --header "Content-Type: $2" --upload-file "$root/$1" "$endpoint/$R2_BUCKET/${R2_PREFIX:-}$1"
  echo "Uploaded $1 ($(stat -c %s "$root/$1") bytes)"
}

if ! compgen -G "$root/manifest/*.json" > /dev/null; then
  echo "No shared bars to upload"
  exit 0
fi
cd "$root"
for file in */*.parquet; do
  upload "$file" application/vnd.apache.parquet
done
for file in manifest/*.json; do
  upload "$file" application/json
done
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  echo "uploaded=true" >> "$GITHUB_OUTPUT"
fi
