#!/bin/sh
# Starts prima control on macOS or Linux. The first run makes a Python environment in app/.venv
# and installs what the app needs (needs Python 3.12 or newer: python.org, or brew install python@3.13).
#   ./run.sh           the app
#   ./run.sh --demo    with simulated devices, to try it without any
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
    PY=""
    for c in python3.13 python3.12 python3; do
        if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
            PY="$c"
            break
        fi
    done
    if [ -z "$PY" ]; then
        echo "Python 3.12 or newer is needed: https://www.python.org/downloads/ (or: brew install python@3.13)"
        exit 1
    fi
    echo "Setting up prima control for the first time..."
    "$PY" -m venv .venv || exit 1
    if ! .venv/bin/python -m pip install --quiet -r requirements.txt; then
        echo "Installing the requirements failed."
        rm -rf .venv
        exit 1
    fi
fi
exec .venv/bin/python -m prima_control "$@"
