#!/usr/bin/env bash
# The site branch: master's code plus the files the scans generate, always as
# one commit without a parent, so old versions never pile up in git. The hosts
# build the site from it. See RUNNERS.md, "The site branch".
#
#   site_branch.sh restore        put the branch's generated files in this folder
#   site_branch.sh publish-scan   master's code + this folder's generated files
#   site_branch.sh seed           master as it is, while scans still commit there
#   site_branch.sh publish-code   master's code + the branch's generated files
#   site_branch.sh commit-assets  commit this folder's changed asset lists to master
#
# SITE_BRANCH:    the branch (default: site)
# COMMIT_MESSAGE: subject of the commit
# SCAN_OUTCOME:   publish-scan: a run that only changed status/ is published
#                 only when this is not "success"
set -euo pipefail

branch="${SITE_BRANCH:-site}"
if [ "$branch" = master ]; then
  echo "::error::SITE_BRANCH must not be master: its history would be replaced"
  exit 1
fi
cd "$(git rev-parse --show-toplevel)"
# scans/markets.json is written by hand and stays on master: only files in the
# folders below scans/ are generated.
generated=(output lab/data status 'scans/*/*')
index="$(mktemp -d)"
trap 'rm -rf "$index"' EXIT

# Sets $site to the branch's commit, or to nothing when there is no branch.
fetch_site() {
  local line
  line="$(git ls-remote origin "refs/heads/$branch")"
  site="${line%%[[:space:]]*}"
  [ -z "$site" ] || git fetch -q --no-tags --depth 1 origin "$site"
}

fetch_master() {
  git fetch -q --no-tags ${1:+--depth "$1"} origin master
  master="$(git rev-parse FETCH_HEAD)"
}

# git with an index of its own, so the checkout's stays as it is.
scratch() { GIT_INDEX_FILE="$index/index" git "$@"; }

as_bot() {
  GIT_AUTHOR_NAME="github-actions[bot]" GIT_COMMITTER_NAME="github-actions[bot]" \
  GIT_AUTHOR_EMAIL="github-actions[bot]@users.noreply.github.com" \
  GIT_COMMITTER_EMAIL="github-actions[bot]@users.noreply.github.com" git "$@"
}

output() { [ -z "${GITHUB_OUTPUT:-}" ] || echo "$1" >> "$GITHUB_OUTPUT"; }

restore() {
  fetch_site
  if [ -z "$site" ]; then
    echo "::error::There is no $branch branch to read the generated files from"
    exit 1
  fi
  git restore --source="$site" --worktree -- "${generated[@]}"
  echo "Generated files restored from $branch ($site)"
}

# The Lab's history cannot be downloaded again, so a tree without one of the
# files that are on the branch now is never published.
check_lab_files() {
  local before missing
  before="$(git ls-tree -r --name-only "$1" -- lab/data/history)"
  missing="$(comm -23 <(sort <<<"$before") <(git ls-tree -r --name-only "$2" -- lab/data/history | sort))"
  if [ -z "$before" ] || [ -n "$missing" ]; then
    echo "::error::Not published: Lab history files are missing: ${missing:-all of them}"
    exit 1
  fi
}

publish() {
  local mode="$1" tree commit attempt
  for attempt in 1 2 3 4 5; do
    fetch_site
    fetch_master 1
    rm -f "$index/index"
    scratch read-tree "$master"
    # Workflows run from master, and GITHUB_TOKEN may not push workflow files.
    scratch rm -r -f -q --cached --ignore-unmatch -- .github
    if [ "$mode" = scan ]; then
      scratch rm -r -f -q --cached --ignore-unmatch -- "${generated[@]}"
      scratch add -f -- 'output/sum/*.csv' 'output/cloud/*-recent.csv' \
        lab/data status 'scans/*/*'
    elif [ "$mode" = code ] && [ -n "$site" ]; then
      scratch rm -r -f -q --cached --ignore-unmatch -- "${generated[@]}"
      GIT_INDEX_FILE="$index/site" git read-tree "$site"
      GIT_INDEX_FILE="$index/site" git ls-files -s -- "${generated[@]}" |
        scratch update-index --index-info
    fi  # else: with the generated files that master still has
    tree="$(scratch write-tree)"
    check_lab_files "${site:-$master}" "$tree"

    if [ -n "$site" ]; then
      if git diff --quiet "$site" "$tree" --; then
        echo "Nothing changed"
        return
      fi
      # status/runs.json changes on every run. Quiet runs publish nothing, but
      # a failure always shows on the status page.
      if [ "$mode" = scan ] && [ "${SCAN_OUTCOME:-}" = success ] &&
        git diff --quiet "$site" "$tree" -- . ':(exclude)status'; then
        echo "No output changes to publish"
        return
      fi
    fi

    commit="$(as_bot commit-tree "$tree" -m "${COMMIT_MESSAGE:-Publish the site}" -m "Code: $master")"
    # Only replaces the commit read above: if another run published in the
    # meantime, start again from its files.
    if git push -q --force-with-lease="refs/heads/$branch:$site" origin "$commit:refs/heads/$branch"; then
      echo "Published $commit to $branch"
      output "pushed=true"
      output "sha=$commit"
      return
    fi
    echo "Push failed (attempt $attempt); trying again"
    sleep "${RETRY_SECONDS:-5}"
  done
  echo "::error::Could not publish to $branch"
  exit 1
}

commit_assets() {
  local changed tree attempt
  mapfile -t changed < <(git diff --name-only --diff-filter=AM HEAD -- asset_list
                         git ls-files --others --exclude-standard -- asset_list)
  if [ "${#changed[@]}" = 0 ]; then
    echo "No asset list changes"
    return
  fi
  for attempt in 1 2 3 4 5; do
    fetch_master
    rm -f "$index/index"
    scratch read-tree "$master"
    scratch add -- "${changed[@]}"
    tree="$(scratch write-tree)"
    if git diff --quiet "$master" "$tree" --; then
      echo "Asset lists are up to date"
      return
    fi
    if git push -q origin "$(as_bot commit-tree "$tree" -p "$master" -m "Asset lists: ${COMMIT_MESSAGE:-update}"):refs/heads/master"; then
      echo "Committed ${changed[*]} to master"
      return
    fi
    echo "Push failed (attempt $attempt); trying again"
    sleep "${RETRY_SECONDS:-5}"
  done
  echo "::error::Could not commit the asset lists"
  exit 1
}

case "${1:-}" in
  restore) restore ;;
  publish-scan) publish scan ;;
  seed) publish seed ;;
  publish-code) publish code ;;
  commit-assets) commit_assets ;;
  *) echo "usage: $0 restore | seed | publish-scan | publish-code | commit-assets" >&2; exit 2 ;;
esac
