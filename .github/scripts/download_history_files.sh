#!/usr/bin/env bash
# Fetch the earlier history files named as arguments (e.g. 1h/HSI.parquet) from
# R2 to $PREVIOUS. A file that does not exist yet is fine; any other problem
# fails the job, because the new files replace the earlier ones.
set -euo pipefail

endpoint="${R2_ENDPOINT:-https://$R2_ACCOUNT_ID.r2.cloudflarestorage.com}"
for file in "$@"; do
  target="$PREVIOUS/$file"
  mkdir -p "$(dirname "$target")"
  if ! status=$(printf 'user = "%s:%s"\n' "$R2_ACCESS_KEY_ID" "$R2_SECRET_ACCESS_KEY" |
    curl --config - --aws-sigv4 "aws:amz:auto:s3" --silent --show-error \
      --retry 4 --retry-all-errors --max-time 600 --output "$target.part" \
      --write-out '%{http_code}' "$endpoint/$R2_BUCKET/${R2_PREFIX:-}$file"); then
    status="incomplete, ${status:-no answer}"
  fi
  case "$status" in
    200) mv "$target.part" "$target" && echo "$file: $(stat -c %s "$target") bytes" ;;
    404) rm -f "$target.part" && echo "$file: no earlier file" ;;
    *) echo "::error::Could not download the earlier $file (HTTP $status)"; exit 1 ;;
  esac
done
