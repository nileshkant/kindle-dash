#!/bin/sh
# Copy Kindle Dash to a Kindle plugged in over USB.
#
#   ./deploy-to-kindle.sh              install or update, then eject
#   ./deploy-to-kindle.sh --no-eject   leave the Kindle mounted
#
# Writes only Kindle Dash's own files: its KOReader plugin folder, two launchers in documents/, and
# kindle-dash.conf. Settings already in kindle-dash.conf are kept.
set -eu
cd "$(dirname "$0")"

MOUNT="${KINDLE_MOUNT:-/Volumes/Kindle}"
PORT="${PORT:-8080}"
EJECT=1
[ "${1:-}" = "--no-eject" ] && EJECT=0
export COPYFILE_DISABLE=1 # no ._ companion files on the Kindle

fail() { echo "Stopped: $1" >&2; exit 1; }

[ -d "$MOUNT" ] || fail "no Kindle at $MOUNT. Plug it in over USB, wait for it to appear in Finder, then run this again."
[ -d "$MOUNT/documents" ] || fail "$MOUNT does not look like a Kindle (it has no documents folder)."
touch "$MOUNT/.kindle-dash-write-test" 2>/dev/null || fail "$MOUNT is read-only. Unplug it, restart the Kindle and try again."
rm -f "$MOUNT/.kindle-dash-write-test"

# --- the server's address ---
alive() { curl -fsS --max-time 3 "$1/api/health" 2>/dev/null | grep -q '"kindle-dash"\|"ok": true'; }
if [ -n "${SERVER_URL:-}" ]; then
  URL="${SERVER_URL%/}"
else
  IP=""
  IFACE="$(route -n get default 2>/dev/null | awk '/interface:/ {print $2}')"
  [ -n "$IFACE" ] && IP="$(ipconfig getifaddr "$IFACE" 2>/dev/null || true)"
  [ -n "$IP" ] || IP="$(hostname -I 2>/dev/null | awk '{print $1}')" || true
  URL="${IP:+http://$IP:$PORT}"
fi

CONF="$MOUNT/kindle-dash.conf"
if [ -f "$CONF" ]; then
  OLD="$(sed -n 's/^[[:space:]]*SERVER_URL="\{0,1\}\([^"]*\)"\{0,1\}.*/\1/p' "$CONF" | tail -n 1)"
  if [ -z "${SERVER_URL:-}" ] && [ -n "$OLD" ] && { [ -z "$URL" ] || alive "${OLD%/}"; }; then
    URL="$OLD" # the saved address still works
  fi
fi
[ -n "$URL" ] || fail "could not work out this computer's address. Run: SERVER_URL=http://<address>:$PORT ./deploy-to-kindle.sh"
case "$URL" in *[\"\'\`\$\\\ ]*) fail "the address contains characters that are not allowed: $URL" ;; esac
[ -f "$CONF" ] || cp kindle-client/kindle-dash.conf "$CONF"

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
awk -v url="$URL" -v token="${KD_TOKEN:-}" '
  /^[[:space:]]*SERVER_URL=/ { if (!u++) print "SERVER_URL=\"" url "\""; next }
  /^[[:space:]]*TOKEN=/ && token != "" { if (!t++) print "TOKEN=\"" token "\""; next }
  { print }
  END { if (!u) print "SERVER_URL=\"" url "\""; if (token != "" && !t) print "TOKEN=\"" token "\"" }' "$CONF" > "$TMP"
cmp -s "$TMP" "$CONF" || cp "$TMP" "$CONF"
echo "Server address:   $URL"
alive "$URL" || echo "  Note: nothing is answering there right now. Start it with ./start.sh"

# --- launchers for use without KOReader ---
cp kindle-client/KindleDash.sh kindle-client/KindleDash_Stop.sh "$MOUNT/documents/"
rm -f "$MOUNT/._kindle-dash.conf" "$MOUNT/documents/._KindleDash.sh" "$MOUNT/documents/._KindleDash_Stop.sh"

# --- KOReader plugin: copy beside the old one, verify, then swap ---
PLUGINS="$MOUNT/koreader/plugins"
if [ -d "$PLUGINS" ]; then
  NEW="$PLUGINS/kindledash.incoming"
  rm -rf "$NEW"
  mkdir "$NEW"
  for f in kindle-client/kindledash.koplugin/*; do cp "$f" "$NEW/"; done
  find "$NEW" -name '._*' -delete
  diff -r -x '.*' kindle-client/kindledash.koplugin "$NEW" >/dev/null || { rm -rf "$NEW"; fail "the copy does not match the original. The old plugin was left in place."; }
  rm -rf "$PLUGINS/kindledash.koplugin"
  mv "$NEW" "$PLUGINS/kindledash.koplugin"
  # KOReader tries to load macOS companion files as plugins, and complains.
  find "$PLUGINS" -maxdepth 2 -name '._*' -delete
  echo "KOReader plugin:  version $(cat "$PLUGINS/kindledash.koplugin/VERSION")"
else
  echo "KOReader plugin:  skipped, KOReader was not found on this Kindle"
fi

sync
if [ "$EJECT" = 1 ] && command -v diskutil >/dev/null 2>&1 && [ "$MOUNT" = "/Volumes/Kindle" ]; then
  diskutil eject "$MOUNT" >/dev/null && echo "Ejected. You can unplug the Kindle."
fi
echo
echo "On the Kindle: restart KOReader, then open Tools > Kindle Dash > Open the dashboard."
