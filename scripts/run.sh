#!/bin/bash
# Rebuild both feeds, validate them, and commit + push only if something changed.
# Run by launchd every 3 hours (see scripts/install_launchd.sh).
set -uo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")/.." || exit 1

LOCK=".git/rss-feeds.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "$(date '+%F %T') another run is in progress; exiting"
  exit 0
fi
trap 'rmdir "$LOCK"' EXIT

echo "== $(date '+%F %T') run start"
git pull --ff-only --quiet || echo "WARNING git pull failed; continuing with the local copy"

status=0
python3 -m rssfeeds.dario || { echo "WARNING dario run had errors (exit $?)"; status=1; }
python3 -m rssfeeds.morningbrew || { echo "WARNING morningbrew run had errors (exit $?)"; status=1; }

if ! python3 -m rssfeeds.validate feeds/*.xml; then
  echo "ERROR a feed failed validation; restoring the committed versions, nothing pushed"
  git checkout -- feeds state
  exit 2
fi

if [ -z "$(git status --porcelain -- feeds state)" ]; then
  echo "no changes"
  exit $status
fi

changed=$(git status --porcelain -- feeds | sed -E 's#.*feeds/([^.]+)\.xml#\1#' | sort -u | paste -sd, -)
git add -- feeds state
git commit --quiet -m "Update feeds: ${changed:-state}" && echo "committed: ${changed:-state}"
if git push --quiet; then
  echo "pushed"
else
  echo "ERROR git push failed; the commit stays local and goes out on the next successful run"
  status=3
fi
exit $status
