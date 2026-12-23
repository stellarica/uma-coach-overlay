"""`run.py setup`: put the plugin into the game folder and register it with Hachimi-Edge.

The Windows installer runs this, so a player never has to copy a DLL or edit JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import webbrowser
from pathlib import Path
from typing import Any

from . import config as cfg, llm
from .master_db import game_folders

DLL = "uma_coach.dll"
RECORD = "plugin_folders.json"  # where it was installed, for the uninstaller
HACHIMI_URL = "https://github.com/kairusds/Hachimi-Edge"
CLAUDE_URL = "https://code.claude.com/docs/en/setup"


class SetupError(RuntimeError):
    pass


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise SetupError(f"{path} does not exist yet. Start the game once with Hachimi-Edge, close it, "
                         "then run this again.") from None
    except (OSError, ValueError) as exc:
        raise SetupError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("load_libraries") or [], list):
        raise SetupError(f"{path} has an unexpected layout, so it was left alone")
    return data


def _write(path: Path, data: dict[str, Any]) -> None:
    shutil.copyfile(path, path.with_name("config.json.uma-coach.bak"))
    new = path.with_name("config.json.uma-coach.new")
    new.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(new, path)


def _refuse_while_running(folder: Path) -> None:
    """Hachimi rewrites its settings while the game runs, which would undo the change."""
    for exe in folder.glob("Umamusume*Derby*.exe"):
        try:
            with exe.open("r+b"):  # Windows refuses this for a running program; nothing is written
                pass
        except OSError as exc:
            raise SetupError(f"the game folder cannot be changed. Close the game and try again. ({exc})") from exc


def install(folder: Path, dll: Path) -> None:
    if not (folder / "hachimi").is_dir():
        raise SetupError(f"Hachimi-Edge is not installed in {folder}. Install it from {HACHIMI_URL}, start the "
                         "game once, close it, then run this again.")
    path = folder / "hachimi/config.json"
    data = _read(path)
    libraries = data.get("load_libraries") or []
    if any("httpforward" in str(name).lower().replace("-", "").replace("_", "") for name in libraries):
        raise SetupError("hachimi-httpforward-plugin is already loaded, and both cannot run together. Remove it from "
                         f"load_libraries in {path}, or point it at port 4693 and keep using it.")
    _refuse_while_running(folder)
    try:
        shutil.copyfile(dll, folder / DLL)
        if not any(str(name).lower() == DLL for name in libraries):
            data["load_libraries"] = [*libraries, DLL]
            _write(path, data)
    except OSError as exc:
        raise SetupError(f"cannot write to {folder}. Close the game and try again. ({exc})") from exc


def remove(folder: Path) -> None:
    path = folder / "hachimi/config.json"
    if path.is_file():
        data = _read(path)
        kept = [name for name in data.get("load_libraries") or [] if str(name).lower() != DLL]
        if kept != (data.get("load_libraries") or []):
            data["load_libraries"] = kept
            _write(path, data)
    (folder / DLL).unlink(missing_ok=True)


# -- dialogs (Windows) ---------------------------------------------------------

def message(text: str, *, problem: bool = False, ask: bool = False) -> bool:
    """Show a message box on Windows, or print. Returns True when a question is answered with Yes."""
    if os.name != "nt":
        print(text, file=sys.stderr if problem else sys.stdout)
        return False
    import ctypes
    flags = 0x40000 | 0x10000 | (0x30 if problem else 0x40) | (0x4 if ask else 0)  # topmost, foreground, icon, yes/no
    return ctypes.windll.user32.MessageBoxW(None, text, "Uma Coach", flags) == 6


def _choose_game() -> Path | None:
    if not message("The game was not found in your Steam libraries.\n\nChoose its .exe file now?",
                   problem=True, ask=True):
        return None
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk
    dialog = Gtk.FileChooserNative.new("Choose the Umamusume .exe", None, Gtk.FileChooserAction.OPEN, None, None)
    only = Gtk.FileFilter()
    only.set_name("Umamusume (*.exe)")
    only.add_pattern("*.exe")
    dialog.add_filter(only)
    return Path(dialog.get_filename()).parent if dialog.run() == Gtk.ResponseType.ACCEPT else None


def _has(backend: str) -> bool:
    try:
        return bool(llm.find_binary(backend))
    except llm.LLMError:
        return False


def _check_agent(root: Path, dialogs: bool) -> None:
    claude, agy = _has("claude"), _has("agy")
    if claude and not agy and not (root / "config.toml").exists():
        cfg.load(root / "config.toml").update({"backend": "claude"})
    if not (claude or agy) and dialogs and message(
            "One more thing: the coach needs Claude Code or agy on this PC, and neither was found.\n\n"
            "Open the Claude Code install page now? After installing it, run \"claude\" once in a terminal and sign in.",
            ask=True):
        webbrowser.open(CLAUDE_URL)


def main(argv: list[str], root: Path = cfg.ROOT) -> int:
    parser = argparse.ArgumentParser(prog="setup", description="Connect the coach to the game")
    parser.add_argument("--game", type=Path, help="game folder; found automatically when left out")
    parser.add_argument("--remove", action="store_true", help="take the plugin out again")
    parser.add_argument("--quiet", action="store_true", help="no dialogs")
    parser.add_argument("--installer", action="store_true", help="only show a dialog when something needs attention")
    args = parser.parse_args(argv)
    record = root / RECORD
    try:
        known = [Path(p) for p in json.loads(record.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        known = []
    if args.remove:
        code = 0
        for folder in [args.game] if args.game else known:
            try:
                remove(folder)
            except (SetupError, OSError) as exc:
                print(exc, file=sys.stderr)
                code = 1
        if not code:
            record.unlink(missing_ok=True)
        return code

    folders = [args.game] if args.game else game_folders() or [f for f in known if f.is_dir()]
    if not folders and not args.quiet and os.name == "nt":
        chosen = _choose_game()
        folders = [chosen] if chosen else []
    done, problems = [], []
    for folder in folders:
        try:
            install(folder, root / DLL)
            done.append(folder)
        except SetupError as exc:
            problems.append(str(exc))
    if done:
        record.write_text(json.dumps(sorted({str(f) for f in [*known, *done]})), encoding="utf-8")
    if not folders:
        problems.append("The game was not found.")
    again = '\n\nTo try again, open "Connect Uma Coach to the game" in the Start menu.' if os.name == "nt" else ""
    for text in problems:
        if args.quiet:
            print(text, file=sys.stderr)
        else:
            message(f"The plugin is not connected to the game yet.\n\n{text}{again}", problem=True)
    if done and not (args.quiet or args.installer):
        message("Connected. The plugin loads the next time you start the game.\n\n" + "\n".join(map(str, done)))
    _check_agent(root, dialogs=not args.quiet)
    return 0 if done else 1
