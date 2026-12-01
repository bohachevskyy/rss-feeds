#!/bin/bash
# Install (or reinstall) the launchd agents, one per feed, in local time:
#   com.bohachevskyy.rss-feeds.morningbrew  daily at 05:00 (the email lands about 03:00 Pacific)
#   com.bohachevskyy.rss-feeds.dario        daily at 09:00
#   scripts/install_launchd.sh            install and load
#   scripts/install_launchd.sh --remove   unload and delete
set -euo pipefail
PREFIX="com.bohachevskyy.rss-feeds"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
AGENTS="$HOME/Library/LaunchAgents"
LOG="$HOME/Library/Logs/rss-feeds.log"
SCHEDULE=("morningbrew 5 0" "dario 9 0")

# Also clears the old single every-3-hours agent ($PREFIX).
for label in "$PREFIX" "$PREFIX.morningbrew" "$PREFIX.dario"; do
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  rm -f "$AGENTS/$label.plist"
done
if [ "${1:-}" = "--remove" ]; then
  echo "removed $PREFIX agents"
  exit 0
fi

mkdir -p "$AGENTS" "$(dirname "$LOG")"
for entry in "${SCHEDULE[@]}"; do
  read -r feed hour minute <<<"$entry"
  label="$PREFIX.$feed"
  plist="$AGENTS/$label.plist"
  cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$REPO/scripts/run.sh</string><string>$feed</string></array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>$hour</integer><key>Minute</key><integer>$minute</integer></dict>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
EOF
  plutil -lint "$plist" >/dev/null
  launchctl bootstrap "gui/$(id -u)" "$plist"
  printf 'installed %s: daily at %02d:%02d, log at %s\n' "$label" "$hour" "$minute" "$LOG"
done
