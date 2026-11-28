#!/usr/bin/env bash
# Run a command inside the project virtual environment.
#
#   ./scripts/run.sh                     # start the desktop app
#   ./scripts/run.sh -m unittest -v test_converter.py
#   ./scripts/run.sh -m ruff check .
#
# Bootstraps .venv on first use if it is missing.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
VENV_DIR="${VENV_DIR:-.venv}"

PY="$VENV_DIR/bin/python"
[ -x "$PY" ] || PY="$VENV_DIR/Scripts/python.exe"

if [ ! -x "$PY" ]; then
  echo "==> no virtual environment found; bootstrapping" >&2
  ./scripts/bootstrap.sh
fi

if [ "$#" -eq 0 ]; then
  exec "$PY" main.py
fi
exec "$PY" "$@"
