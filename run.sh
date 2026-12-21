#!/usr/bin/env bash
# Auralis Runner Script
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"

# Ensure venv exists with system site packages for tray support (AppIndicator3 / GTK)
if [ ! -d ".venv" ]; then
    echo "Creating Python virtual environment..."
    python3 -m venv --system-site-packages .venv
    .venv/bin/pip install --upgrade pip
    .venv/bin/pip install pulsectl aiohttp
fi

echo "Starting Auralis..."
exec .venv/bin/python main.py "$@"
