#!/usr/bin/env python3
"""Copy the parts of an MSYS2 UCRT64 tree that Uma Coach needs into a standalone folder.

    python packaging/bundle_runtime.py C:/msys64/ucrt64 build/runtime

Needs objdump and glib-compile-schemas on PATH.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

SKIP_STDLIB = {"test", "idlelib", "tkinter", "turtledemo", "ensurepip", "venv", "pydoc_data", "site-packages",
               "Tools", "__pycache__"}
PACKAGES = ("gi", "msgpack", "requests", "urllib3", "idna", "certifi", "charset_normalizer")
TYPELIBS = ("Atk", "GLib", "GLibWin32", "GModule", "GObject", "Gdk", "GdkPixbuf", "GdkWin32", "Gio", "GioWin32",
            "Gtk", "HarfBuzz", "Pango", "PangoCairo", "cairo", "freetype2", "win32")
# Loaded by name at run time, so no import table mentions them.
SEEDS = ("python.exe", "libgtk-3-0.dll", "libgirepository-2.0-0.dll")


def objdump() -> str:
    found = shutil.which("x86_64-w64-mingw32-objdump") or shutil.which("objdump")
    if not found:
        sys.exit("objdump not found")
    return found


def add_libraries(prefix: Path, out: Path) -> None:
    """Follow the import tables of everything copied so far."""
    tool = objdump()
    available = {p.name.lower(): p for p in (prefix / "bin").glob("*.dll")}
    queue = [prefix / "bin" / name for name in SEEDS] + list(out.rglob("*.pyd")) + list(out.rglob("*.dll"))
    done: set[str] = set()
    while queue:
        file = queue.pop()
        if file.name.lower() in done:
            continue
        done.add(file.name.lower())
        if file.parent == prefix / "bin":
            shutil.copy2(file, out / "bin" / file.name)
        table = subprocess.run([tool, "-p", str(file)], capture_output=True, text=True, check=True).stdout
        queue += [available[n.lower()] for n in re.findall(r"DLL Name: (\S+)", table) if n.lower() in available]


def main() -> int:
    prefix, out = Path(sys.argv[1]), Path(sys.argv[2])
    if out.exists():
        sys.exit(f"{out} already exists")
    (out / "bin").mkdir(parents=True)
    stdlib = next((prefix / "lib").glob("python3.*"))
    target = out / "lib" / stdlib.name

    def skip(folder: str, names: list[str]) -> set[str]:
        top = Path(folder) == stdlib
        return {n for n in names if n == "__pycache__" or n.endswith(".a") or re.match(r"_(test|ctypes_test|tkinter)", n)
                or (top and (n in SKIP_STDLIB or n.startswith("config-")))}

    shutil.copytree(stdlib, target, ignore=skip)
    for name in PACKAGES:
        shutil.copytree(stdlib / "site-packages" / name, target / "site-packages" / name, ignore=skip)

    typelibs = out / "lib/girepository-1.0"
    typelibs.mkdir()
    for name in TYPELIBS:
        for file in (prefix / "lib/girepository-1.0").glob(f"{name}-[0-9]*.typelib"):
            if not re.match(r"(Gtk|Gdk|GdkWin32)-4", file.name):
                shutil.copy2(file, typelibs)

    schemas = out / "share/glib-2.0/schemas"
    schemas.mkdir(parents=True)
    for file in (prefix / "share/glib-2.0/schemas").glob("*.xml"):
        shutil.copy2(file, schemas)
    subprocess.run(["glib-compile-schemas", str(schemas)], check=True)

    add_libraries(prefix, out)
    shutil.copytree(prefix / "share/licenses", out / "licenses")
    fonts = prefix / "etc/fonts"
    if fonts.is_dir():
        shutil.copytree(fonts, out / "etc/fonts")
    print(f"{out}: {sum(p.stat().st_size for p in out.rglob('*') if p.is_file()) >> 20} MiB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
