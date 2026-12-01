#!/bin/bash
# Rebuild feeds, validate them, and commit + push only if something changed.
#   scripts/run.sh                 both feeds
#   scripts/run.sh dario           one feed (launchd runs each on its own schedule,
#   scripts/run.sh morningbrew     see scripts/install_launchd.sh)
set -uo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")/.." || exit 1

feeds=("$@")
[ ${#feeds[@]} -eq 0 ] && feeds=(dario morningbrew)
for f in "${feeds[@]}"; do
  case "$f" in dario|morningbrew) ;; *) echo "unknown feed: $f"; exit 64 ;; esac
done

# One run at a time: a second run waits up to 10 minutes. A lock older than
# an hour is left over from a crashed run and is taken over.
LOCK=".git/rss-feeds.lock"
locked=
for _ in $(seq 120); do
  if mkdir "$LOCK" 2>/dev/null; then locked=1; break; fi
  if [ -n "$(find "$LOCK" -maxdepth 0 -mmin +60 2>/dev/null)" ]; then
    echo "removing stale lock"; rmdir "$LOCK" 2>/dev/null; continue
  fi
  sleep 5
done
if [ -z "$locked" ]; then
  echo "$(date '+%F %T') another run still holds the lock; skipping ${*:-all}"
  exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

echo "== $(date '+%F %T') run start: ${feeds[*]}"
git pull --ff-only --quiet || echo "WARNING git pull failed; continuing with the local copy"

status=0
for f in "${feeds[@]}"; do
  python3 -m "rssfeeds.$f" || { echo "WARNING $f run had errors"; status=1; }
done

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
