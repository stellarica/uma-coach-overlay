#!/usr/bin/env python3
"""Start the daemon and the overlay together; stopping this script stops both.

`run.py ctl ...` controls a running daemon, and `run.py setup` connects the plugin to the game. Use the run.sh/ctl.sh or run.cmd/ctl.cmd wrappers.
"""

from __future__ import annotations

import http.client
import importlib.util
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
PACKAGES = ("pacman -S mingw-w64-ucrt-x86_64-python-msgpack mingw-w64-ucrt-x86_64-python-gobject "
            "mingw-w64-ucrt-x86_64-gtk3" if WINDOWS else "see Install in README.md")


def stop(process: subprocess.Popen, sig: int) -> None:
    if process.poll() is None:
        try:
            process.send_signal(sig)
            process.wait(8)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()


def show_running(port: int) -> bool:
    """If the coach is already running, bring its windows back instead of starting a second one."""
    try:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        connection.request("GET", "/health")
        if b'"uma-coach"' not in connection.getresponse().read():
            return False
        connection.request("POST", "/ui", '{"show": "all"}')
        connection.getresponse().read()
        return True
    except (OSError, http.client.HTTPException):
        return False


def start_all() -> int:
    from uma_coach import config
    from uma_coach.game_plugin import message
    try:
        port = config.load().listen_port
    except config.ConfigError as exc:
        message(f"config error: {exc}", problem=True)  # the console is minimised when started from a shortcut
        return 2
    if show_running(port):
        print("Uma Coach is already running; its windows are shown again.")
        return 0
    env = {**os.environ, "PYTHONPATH": str(ROOT / "daemon"), "PYTHONUTF8": "1"}
    # Windows can only interrupt a process cleanly through Ctrl+Break sent to its own group.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    daemon = subprocess.Popen([sys.executable, "-m", "uma_coach"], env=env, creationflags=flags)
    overlay = None
    try:
        overlay = subprocess.Popen([sys.executable, str(ROOT / "overlay" / "overlay.py"), "--port", str(port)], env=env)
        while True:  # an endless wait() would ignore Ctrl+C on Windows
            try:
                return overlay.wait(0.5)
            except subprocess.TimeoutExpired:
                pass
    except KeyboardInterrupt:
        return 130
    finally:
        if overlay:
            stop(overlay, signal.SIGTERM)
        stop(daemon, signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGTERM)


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    ctl = mode == "ctl"
    missing = [m for m in (("msgpack",) if ctl else ("msgpack", "gi")) if importlib.util.find_spec(m) is None]
    if missing:
        print(f"missing Python modules: {', '.join(missing)}. To install: {PACKAGES}", file=sys.stderr)
        return 1
    sys.path.insert(0, str(ROOT / "daemon"))
    if ctl:
        from uma_coach.__main__ import main as control
        return control()
    if mode == "setup":
        from uma_coach.game_plugin import main as setup
        return setup(sys.argv[2:])
    return start_all()


if __name__ == "__main__":
    sys.exit(main())
