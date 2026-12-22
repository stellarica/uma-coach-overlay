#!/bin/sh
# Start the daemon and the overlay together; stopping this script stops both.
set -eu
cd "$(dirname "$0")"
port=$(PYTHONPATH=daemon python3 -c 'from uma_coach import config; print(config.load().listen_port)')
PYTHONPATH=daemon python3 -m uma_coach &
daemon=$!
trap 'kill "$daemon" 2>/dev/null || true' EXIT INT TERM
python3 overlay/overlay.py --port "$port"
