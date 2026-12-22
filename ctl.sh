#!/bin/sh
# Control the running daemon, e.g. from a hotkey: ctl.sh toggle feed
PYTHONPATH="$(dirname "$0")/daemon" exec python3 -m uma_coach ctl "$@"
