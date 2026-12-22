#!/bin/sh
# Start Kindle Dash. The first run sets up a private Python environment in .venv.
set -e
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null || { echo "Kindle Dash needs Python 3.10 or newer (python3)." >&2; exit 1; }
  python3 -m venv .venv
fi
if ! cmp -s requirements.txt .venv/installed-requirements.txt; then
  .venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt
  cp requirements.txt .venv/installed-requirements.txt
fi
exec .venv/bin/python server.py
