"""Agent instructions, strategy presets and target statlines."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SYSTEM_BASE = "_system_base.md"  # turn-by-turn advice
PLAN_BASE = "_goal_plan.md"  # the Goal Plan window
BUILDER_BASE = "_goal_builder.md"  # writes a goal from an objective

# Facts about this program's own data that the user's system prompt cannot be expected to cover.
INPUT_NOTES = """\
### Input notes
- The JSON is read directly from the game. Never invent state that is not in it. You have no tools.
- "gains" already include scenario bonuses. "rainbows" counts rainbow supports; "!" after a partner is a hint.
- "fragment" is the shard an action grants, and "fragments" lists the held shards in slot order. Eight shards
  complete a goddess Wisdom (burst). blue = Godolphin Barb, red = Darley Arabian, yellow = Byerley Turk.
- Event options are numbered from top to bottom. "skills_buyable" costs already include discounts.
- The build goal is sent once and stays active until another one replaces it.
"""

# So a question typed into the feed gets the right answer.
SETUP_NOTES = """\
### If the player asks about new goals, the legacy optimizer or an uma.moe key
- New goal: press "New goal" in the Agent Live Feed, type an objective, press Build. The coach runs
  uma-legacy-optimizer on the player's roster and writes the goal. The optimizer is downloaded by itself.
- Roster: read when the player logs in to the game while Uma Coach is running. Nothing to export.
- uma.moe key (optional, adds legacies to borrow): sign in at https://uma.moe/login with Google or Discord, open
  https://uma.moe/settings, create a named key under API Keys, copy it (it is shown only once), and paste it
  under "New goal". Never ask the player to type the key into this chat.
"""

_STAT = {
    "spd": r"spe?e?d", "sta": r"sta(?:mina)?", "pow": r"pow(?:er)?", "gut": r"guts?",
    "wit": r"(?:wit|wis(?:dom)?|int)",
}


def clean_targets(data: Any) -> dict[str, int]:
    """Keep only known stats with sensible whole numbers."""
    if not isinstance(data, dict):
        return {}
    return {k: data[k] for k in _STAT if type(data.get(k)) is int and 0 < data[k] <= 9999}


def parse_targets(text: str) -> dict[str, int]:
    """Read a goal's target statline.

    An explicit `stat_targets` JSON object wins. Otherwise look through the text for 'Spd 1450',
    'Stamina: 1,150+' or '1100 power'.
    """
    if match := re.search(r"stat_targets\b[^{}\n]*(\{[^{}]*\})", text):
        try:
            if targets := clean_targets(json.loads(match.group(1))):
                return targets
        except json.JSONDecodeError:
            pass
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


def load_system(folder: Path, name: str = SYSTEM_BASE, notes: bool = True) -> str:
    """A system prompt for either CLI: the user's file plus notes about this program."""
    try:
        base = (folder / name).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        base = ""
    if not base:
        raise FileNotFoundError(f"{folder / name} is missing or empty; it holds a system prompt the coach needs")
    if not notes:
        return base
    return f"{base}\n\n{INPUT_NOTES}" + (f"\n{SETUP_NOTES}" if name == SYSTEM_BASE else "")


def list_presets(folder: Path) -> list[str]:
    """Selectable goals. A leading underscore marks files that are not goals."""
    return sorted(p.name for p in folder.glob("*")
                  if p.suffix in (".md", ".txt") and not p.name.startswith("_") and p.is_file())


def load_preset(folder: Path, name: str) -> str:
    """`name` may come from the API, so only a file listed in the folder is readable."""
    name = Path(name).name
    if name not in list_presets(folder):
        raise FileNotFoundError(f"no such preset: {name}")
    return (folder / name).read_text(encoding="utf-8").strip()


def build_plan_message(snapshot: dict[str, Any], goal: str) -> str:
    # The options of the current screen would only pull the plan towards this one turn.
    state = {k: v for k, v in snapshot.items() if k not in ("trainings", "event", "race", "screen")}
    return (f"=== ACTIVE BUILD GOAL ===\n{goal}\n=== END GOAL ===\n\n=== CAREER STATE ===\n"
            f"{json.dumps(state, ensure_ascii=False, separators=(',', ':'))}\n\nWrite the game plan now.")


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
        parts.append(f"=== ACTIVE BUILD GOAL (replaces any earlier goal) ===\n{goal}\n=== END GOAL ===")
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
    else:
        parts.append("Only answer the question: no <RECOMMENDATION_JSON> block this time, at most 6 short sentences.")
    return "\n\n".join(parts)
