#!/usr/bin/env bash
# Create .venv and install the project's dependencies into it.
#
#   ./scripts/bootstrap.sh              # runtime + dev tools (default)
#   ./scripts/bootstrap.sh --runtime    # runtime dependencies only
#
# Safe to re-run: an existing .venv is reused.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

PYTHON="${PYTHON:-python3}"
VENV_DIR="${VENV_DIR:-.venv}"
REQUIREMENTS="requirements-dev.txt"

for arg in "$@"; do
  case "$arg" in
    --runtime) REQUIREMENTS="requirements.txt" ;;
    --dev|"") ;;
    -h|--help)
      sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "error: $PYTHON not found; install Python 3.10+ first" >&2
  exit 1
fi

if [ ! -d "$VENV_DIR" ]; then
  echo "==> creating $VENV_DIR with $($PYTHON --version)"
  "$PYTHON" -m venv "$VENV_DIR"
fi

PY="$VENV_DIR/bin/python"
[ -x "$PY" ] || PY="$VENV_DIR/Scripts/python.exe"

echo "==> installing $REQUIREMENTS"
"$PY" -m pip install --upgrade pip
"$PY" -m pip install -r "$REQUIREMENTS"

echo "==> verifying"
"$PY" -m pip check
"$PY" -c "import bs4, lxml, markdownify; print('runtime imports OK')"

echo
echo "Done. Activate the environment with:"
echo "    source $VENV_DIR/bin/activate    # Windows: $VENV_DIR\\Scripts\\activate"
echo "Then run the app with:  python main.py"
