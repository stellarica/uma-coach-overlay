#!/usr/bin/env python3
"""Lay out README.md, CHANGELOG.md and docs/ as website pages in build/site-src, for mkdocs.yml.

The README stays the only copy of the install and use instructions.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build/site-src"
DOWNLOAD = "https://github.com/stellarica/uma-coach-overlay/releases/latest/download/UmaCoachSetup.exe"
PAGES = {"Install": "install.md", "Use": "use.md", "Limits": "how-it-works.md", "Design notes": "how-it-works.md",
         "Develop": "develop.md"}
TITLES = {"how-it-works.md": "Limits and design"}
BUTTONS = f"""
[Download for Windows]({DOWNLOAD}){{ .md-button .md-button--primary }}
[Install guide](install.md){{ .md-button }}
[How to use it](use.md){{ .md-button }}
"""


def anchors(text: str) -> set[str]:
    return {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-") for h in re.findall(r"^#+ (.+)$", text, re.M)}


def lists(text: str) -> str:
    """GitHub accepts a list right after a paragraph and 3-space nesting; Python-Markdown accepts neither."""
    out: list[str] = []
    code = False
    for line in text.split("\n"):
        code ^= line.lstrip().startswith("```")
        item = re.match(r"( *)([-*]|\d+\.) ", line)
        if item and not code and out and out[-1].strip() and not re.match(r" *([-*]|\d+\.) |  ", out[-1]):
            out.append("")
        if not code and (nested := re.match(r" {2,3}(?=([-*]|\d+\.) )", line)):
            line = "    " + line[nested.end():]
        out.append(line)
    return "\n".join(out)


def main() -> int:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    intro, *sections = re.split(r"^## (?=[^\n]+$)", readme, flags=re.M)
    intro = re.sub(r"^\*\*Website:.*\n", "", intro, flags=re.M)
    pages = {"index.md": intro.rstrip() + "\n" + BUTTONS}
    for section in sections:
        title, body = section.split("\n", 1)
        if title not in PAGES:
            sys.exit(f"README section {title!r} has no page: add it to PAGES in {Path(__file__).name}")
        name = PAGES[title]
        if name in TITLES:
            pages.setdefault(name, f"# {TITLES[name]}\n")
            pages[name] += f"\n## {title}\n{body}"
        else:
            pages[name] = f"# {title}\n" + re.sub(r"^###", "##", body, flags=re.M)
    where = {anchor: name for name, text in pages.items() for anchor in anchors(text)}
    pages["changelog.md"] = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    for file in (ROOT / "docs").glob("*.md"):
        pages[file.name] = file.read_text(encoding="utf-8")

    shutil.rmtree(OUT, ignore_errors=True)
    shutil.copytree(ROOT / "docs", OUT, ignore=shutil.ignore_patterns("*.md"))
    for name, text in pages.items():
        text = re.sub(r"\]\((?:\.\./)?README\.md#([\w-]+)\)", lambda m: f"]({where[m[1]]}#{m[1]})", text)
        text = text.replace("](docs/", "](").replace("](CHANGELOG.md)", "](changelog.md)")
        (OUT / name).write_text(lists(text), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
