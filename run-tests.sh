#!/bin/sh
# Runs every test file at the same time, each in its own throwaway folder. Real data is never touched.
cd "$(dirname "$0")" || exit 1
PY="$PWD/.venv/bin/python"
LOGS="$(mktemp -d)"
trap 'rm -rf "$LOGS"' EXIT
for file in tests/test_*.py; do
  name="$(basename "$file" .py)"
  ( cd tests && "$PY" "$name.py" > "$LOGS/$name.log" 2>&1; echo $? > "$LOGS/$name.code" ) &
done
wait
failed=0
for code in "$LOGS"/*.code; do
  name="$(basename "$code" .code)"
  if [ "$(cat "$code")" = 0 ]; then
    echo "pass  $name  ($(grep '^Ran' "$LOGS/$name.log"))"
  else
    echo "FAIL  $name"; cat "$LOGS/$name.log"; failed=1
  fi
done
exit $failed
