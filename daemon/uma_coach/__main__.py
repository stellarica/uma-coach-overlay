"""`python -m uma_coach` runs the daemon; `python -m uma_coach ctl ...` controls a running one."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__, config as cfg
from .coach import UI_WINDOWS, Coach, log
from .master_db import MasterDB, find_master_mdb
from .server import Server


def handle_signals() -> None:
    """Stop cleanly on SIGINT and SIGTERM.

    A shell starts background jobs with SIGINT ignored, and the agent CLIs would inherit that and
    never see the interrupt that cancels a turn. Installing a handler undoes it for them too.
    """
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    if hasattr(signal, "SIGBREAK"):  # how run.py stops the daemon on Windows
        signal.signal(signal.SIGBREAK, signal.default_int_handler)


def serve(config: cfg.Config) -> int:
    handle_signals()
    mdb = find_master_mdb(config.master_mdb)
    log(f"master.mdb: {mdb or 'not found, names will show as IDs'}")
    coach = Coach(config, MasterDB(mdb))
    try:
        server = Server((config.listen_host, config.listen_port), coach)
    except OSError as exc:
        log(f"cannot listen on {config.listen_host}:{config.listen_port}: {exc}")
        return 1
    log(f"v{__version__} on http://{config.listen_host}:{config.listen_port} using {config.backend}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        coach.close()
    return 0


def control(config: cfg.Config, args: argparse.Namespace) -> int:
    path, body = {
        "toggle": ("/ui", {"toggle": args.value or "all"}),
        "quit": ("/ui", {"quit": "all"}),
        "refresh": ("/refresh", {}),
        "plan": ("/plan", {}),
        "screenshot": ("/screenshot", {"question": args.value or ""}),
        "goal": ("/goal", {"objective": args.value or ""}),
        "ask": ("/ask", {"question": args.value or ""}),
        "reset": ("/config", {"reset_session": True}),
        "backend": ("/config", {"backend": args.value or ""}),
    }[args.command]
    request = urllib.request.Request(
        f"http://{config.listen_host}:{config.listen_port}{path}",
        json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=20).close()
        return 0
    except urllib.error.HTTPError as exc:
        print(exc.read().decode(errors="replace"), file=sys.stderr)
    except OSError as exc:
        print(f"daemon not reachable: {exc}", file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="uma-coach")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="mode")
    ctl = sub.add_parser("ctl", help="control a running daemon (for hotkeys)")
    ctl.add_argument("command", choices=("toggle", "quit", "refresh", "plan", "screenshot", "goal", "ask", "reset", "backend"))
    ctl.add_argument("value", nargs="?", help=f"toggle: {', '.join(UI_WINDOWS)}; ask/screenshot: a question; goal: an objective")
    args = parser.parse_args()
    try:
        config = cfg.load(args.config)
    except cfg.ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    return control(config, args) if args.mode == "ctl" else serve(config)


if __name__ == "__main__":
    sys.exit(main())
