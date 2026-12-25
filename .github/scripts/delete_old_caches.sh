#!/usr/bin/env bash
# Delete the older data caches of the region that was just scanned. Each is
# about 2 GB, and GitHub drops the least recently used ones above 10 GB per
# repository, so without this a region can lose its only cache.
#
# CACHE_PREFIX: start of the region's cache keys, ending in "-".
# CACHE_KEY:    the cache this run saved. Nothing is deleted unless it exists.
#
# The scan is already done, so nothing here fails the job.
set -uo pipefail

if [ -z "${CACHE_PREFIX:-}" ] || [ "${CACHE_KEY#"${CACHE_PREFIX:-}"}" = "${CACHE_KEY:-}" ]; then
  echo "::warning::Old caches kept: '${CACHE_KEY:-}' does not start with '${CACHE_PREFIX:-}'"
  exit 0
fi
if ! caches=$(gh cache list --key "$CACHE_PREFIX" --ref "$GITHUB_REF" --limit 100 \
  --sort created_at --order desc --json id,key --jq '.[] | "\(.id) \(.key)"'); then
  echo "::warning::Old caches kept: could not list them"
  exit 0
fi
# The newest cache must be this run's, or it was not saved.
if [ "$(head -n 1 <<<"$caches" | cut -d ' ' -f 2-)" != "$CACHE_KEY" ]; then
  echo "::warning::Old caches kept: $CACHE_KEY is not the newest one"
  exit 0
fi
tail -n +2 <<<"$caches" | while read -r id key; do
  if gh cache delete "$id"; then
    echo "Deleted $key"
  else
    echo "::warning::Could not delete $key"
  fi
done
exit 0
