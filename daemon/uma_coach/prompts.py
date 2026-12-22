"""Agent instructions, strategy presets and target statlines."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

CONTRACT = """\
You are a live Umamusume: Pretty Derby training coach shown in a small overlay during play.
Each message gives the current career state as JSON, read directly from the game, so trust it.
Judge every decision against the player's GOAL. Numbers in "gains" already include scenario bonuses.
"fragment" is the Grand Masters goddess fragment (players also say "shard") that action grants;
eight fragments complete a goddess Wisdom ("burst").
You have no tools. Never try to use any, and never invent state that is not in the JSON.

When asked for a recommendation, output this block FIRST, as strict JSON with nothing before it:
<RECOMMENDATION_JSON>
{"action": "short imperative, e.g. Train Speed (2x rainbow + blue fragment)",
 "options": [{"title": "Train Speed", "why": "one line: gains, fail %, energy/mood, scenario effect"}],
 "pace": "one line: on pace / behind on Stamina by ~90",
 "alerts": ["only real risks right now"]}
</RECOMMENDATION_JSON>
Give up to 3 options, best first. Then write 2-5 short sentences of commentary in plain text:
why the top option wins and what to set up next. No headings, no tables, no repeated JSON.

When only answering a question, skip the block and answer in at most 6 short sentences.
"""

_STAT = {
    "spd": r"spe?e?d", "sta": r"sta(?:mina)?", "pow": r"pow(?:er)?", "gut": r"guts?",
    "wit": r"(?:wit|wis(?:dom)?|int)",
}


def parse_targets(text: str) -> dict[str, int]:
    """Read a target statline from free text: 'Spd 1450', 'Stamina: 1,150+' or '1100 power'."""
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    out = {}
    for key, name in _STAT.items():
        match = (re.search(rf"\b{name}\b\s*(?:[:=>~]|>=|to|of|at least)*\s*(\d{{3,4}})\b", text, re.IGNORECASE)
                 or re.search(rf"\b(\d{{3,4}})\+?\s*{name}\b", text, re.IGNORECASE))
        if match:
            out[key] = int(match.group(1))
    return out


def progress(snapshot: dict[str, Any], targets: dict[str, int]) -> str:
    stats = snapshot.get("stats")
    if not stats:
        return ""
    parts = [f"{k.capitalize()} {v}" + (f"/{targets[k]}" if k in targets else "") for k, v in stats.items()]
    return " | ".join([*parts, f"Turn {snapshot['turn']}/{snapshot['max_turn']}"])


def list_presets(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.glob("*") if p.suffix in (".md", ".txt") and p.is_file())


def load_preset(folder: Path, name: str) -> str:
    """`name` may come from the API, so only a file listed in the folder is readable."""
    name = Path(name).name
    if name not in list_presets(folder):
        raise FileNotFoundError(f"no such preset: {name}")
    return (folder / name).read_text(encoding="utf-8").strip()


def build_message(
    snapshot: dict[str, Any],
    *,
    goal: str | None,
    recommend: bool,
    question: str = "",
    progress_line: str = "",
    has_image: bool = False,
) -> str:
    parts = []
    if goal is not None:
        parts.append(f"=== GOAL (replaces any earlier goal) ===\n{goal}\n=== END GOAL ===")
    if snapshot:
        parts.append(f"=== CAREER STATE ===\n{json.dumps(snapshot, ensure_ascii=False, separators=(',', ':'))}")
    if progress_line:
        parts.append(f"Progress against target: {progress_line}")
    if has_image:
        parts.append("The attached screenshot shows the current game screen. Prefer it where it differs from the JSON.")
    if question:
        parts.append(f"The player asks: {question}")
    if recommend:
        parts.append("Give your recommendation for this decision now, block first."
                     + (" Answer the player's question in the commentary." if question else ""))
    return "\n\n".join(parts)
