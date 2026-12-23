#!/bin/sh
# Start the daemon and the overlay together; stopping this script stops both.
exec python3 "$(dirname "$0")/run.py"
