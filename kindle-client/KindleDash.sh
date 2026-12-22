#!/bin/sh
# Name: Kindle Dash
# Author: Kindle Dash
# Description: Fullscreen dashboard without KOReader (display only, no touch)

# Defaults. Change them in /mnt/us/kindle-dash.conf, not here.
SERVER_URL="http://192.168.1.10:8080"
REFRESH_SECONDS=60
FULL_REFRESH_EVERY=10
TOKEN=""
CONF="/mnt/us/kindle-dash.conf"
[ -f "$CONF" ] && . "$CONF"

PIDFILE="/tmp/kindle-dash.pid"
STOPFILE="/tmp/kindle-dash.stop"
LOGFILE="/mnt/us/kindle-dash.log"
IMG="/tmp/kindle-dash.png"
HEAD="/tmp/kindle-dash.head"
BASE="${SERVER_URL%/}"

# Stop an earlier copy, but only if that process really is this script.
if [ -f "$PIDFILE" ]; then
  OLD_PID="$(cat "$PIDFILE" 2>/dev/null)"
  if [ -n "$OLD_PID" ] && grep -q "KindleDash" "/proc/$OLD_PID/cmdline" 2>/dev/null; then
    kill "$OLD_PID" 2>/dev/null
    sleep 1
  fi
fi
rm -f "$STOPFILE"
echo "$$" > "$PIDFILE"
echo "[$(date)] started, server $BASE" > "$LOGFILE"

cleanup() {
  trap - EXIT
  rm -f "$PIDFILE" "$IMG" "$IMG.tmp" "$HEAD"
  lipc-set-prop com.lab126.powerd preventScreenSaver 0 2>/dev/null
  echo "[$(date)] stopped" >> "$LOGFILE"
}
trap cleanup EXIT
trap 'cleanup; exit 0' INT TERM

lipc-set-prop com.lab126.powerd preventScreenSaver 1 2>/dev/null

FBINK=""
if command -v fbink >/dev/null 2>&1; then
  FBINK="fbink"
elif [ -x /mnt/us/koreader/fbink ]; then
  FBINK="/mnt/us/koreader/fbink"
elif [ -x /mnt/us/libkh/bin/fbink ]; then
  FBINK="/mnt/us/libkh/bin/fbink"
fi

draw() { # $1 = 1 for a full flash
  if [ -n "$FBINK" ]; then
    if [ "$1" = 1 ]; then "$FBINK" -q -f -c -g file="$IMG" >/dev/null 2>&1; else "$FBINK" -q -g file="$IMG" >/dev/null 2>&1; fi
  elif [ "$1" = 1 ]; then
    eips -f -g "$IMG" >/dev/null 2>&1
  else
    eips -g "$IMG" >/dev/null 2>&1
  fi
}

header() { # value of one response header
  tr -d '\r' < "$HEAD" | grep -i "^$1:" | tail -n 1 | sed 's/^[^:]*: *//'
}

SEEN=""
COUNT=0
FAILS=0
while [ ! -f "$STOPFILE" ]; do
  BATTERY="$(lipc-get-prop com.lab126.powerd battLevel 2>/dev/null)"
  CODE="$(curl -sS --max-time 20 -H "X-Kindle-Token: $TOKEN" -D "$HEAD" -o "$IMG.tmp" -w '%{http_code}' \
    "$BASE/frame.png?dev=kindle-shell&nav=tick&orient=portrait&have=$SEEN&bat=$BATTERY&pv=shell" 2>> "$LOGFILE")"
  WAIT="$REFRESH_SECONDS"
  if [ "$CODE" = 200 ] && [ -s "$IMG.tmp" ]; then
    mv "$IMG.tmp" "$IMG"
    SEEN="$(header X-Kindle-Frame)"
    if [ $((COUNT % FULL_REFRESH_EVERY)) -eq 0 ] || [ "$(header X-Kindle-Flash)" = 1 ]; then draw 1; else draw 0; fi
    COUNT=$((COUNT + 1))
    FAILS=0
  elif [ "$CODE" = 204 ]; then
    FAILS=0
  else
    FAILS=$((FAILS + 1))
    [ "$FAILS" -le 5 ] && echo "[$(date)] no picture (HTTP $CODE)" >> "$LOGFILE"
    if [ "$COUNT" -eq 0 ] && [ "$FAILS" -eq 1 ]; then
      eips 2 4 "Kindle Dash cannot reach $BASE" >/dev/null 2>&1
      eips 2 6 "Check the Wi-Fi and that the computer is on." >/dev/null 2>&1
    fi
    WAIT=20
  fi
  if [ "$FAILS" -eq 0 ]; then
    NEXT="$(header X-Kindle-Next)"
    NEXT="${NEXT%%.*}"
    case "$NEXT" in ''|*[!0-9]*) ;; *) WAIT=$((NEXT + 1)) ;; esac
  fi
  # Short naps, so that Stop is quick.
  while [ "$WAIT" -gt 0 ] && [ ! -f "$STOPFILE" ]; do
    sleep 2
    WAIT=$((WAIT - 2))
  done
done
