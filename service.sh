#!/bin/sh
# Optional, macOS only: keep Kindle Dash running in the background and start it when you log in.
# While it runs, the Mac does not fall asleep on its own when plugged in. Closing the lid still puts it to sleep.
#   ./service.sh install | uninstall | status
set -eu
cd "$(dirname "$0")"
LABEL="local.kindle-dash"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
xml() { printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }

case "${1:-}" in
  install)
    if lsof -ti "tcp:${PORT:-8080}" -s tcp:listen >/dev/null 2>&1 && ! launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
      echo "Something is already using port ${PORT:-8080}. If that is Kindle Dash in a terminal, stop it with Ctrl-C first." >&2
      exit 1
    fi
    mkdir -p "$HOME/Library/LaunchAgents"
    cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/usr/bin/caffeinate</string><string>-s</string><string>/bin/sh</string><string>$(xml "$PWD")/start.sh</string></array>
  <key>EnvironmentVariables</key><dict><key>PORT</key><string>${PORT:-8080}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$(xml "$PWD")/server.log</string>
  <key>StandardErrorPath</key><string>$(xml "$PWD")/server.log</string>
</dict></plist>
PLIST
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "Kindle Dash now runs in the background and starts when you log in." ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Background service removed." ;;
  status)
    if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then echo "Installed and loaded."; else echo "Not installed."; fi ;;
  *) echo "Usage: ./service.sh install | uninstall | status"; exit 2 ;;
esac
