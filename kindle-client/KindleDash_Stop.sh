#!/bin/sh
# Name: Kindle Dash Stop
# Author: Kindle Dash
# Description: Stop the dashboard and let the Kindle sleep normally again

touch /tmp/kindle-dash.stop
PID="$(cat /tmp/kindle-dash.pid 2>/dev/null)"
if [ -n "$PID" ] && grep -q "KindleDash" "/proc/$PID/cmdline" 2>/dev/null; then
  kill "$PID" 2>/dev/null
fi
rm -f /tmp/kindle-dash.pid
lipc-set-prop com.lab126.powerd preventScreenSaver 0 2>/dev/null
eips -c >/dev/null 2>&1
eips 2 4 "Kindle Dash stopped. Press Home." >/dev/null 2>&1
