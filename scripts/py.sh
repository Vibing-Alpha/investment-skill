#!/bin/sh
# Run Python from the repo root, with the repo's venv when there is one:
#   sh "<repo root>/scripts/py.sh" -m scripts.<module> ...
cd "$(dirname "$0")/.." || exit 1
PYBIN="$PWD/.venv/bin/python"
[ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"
[ -x "$PYBIN" ] || PYBIN=python3
exec "$PYBIN" "$@"
