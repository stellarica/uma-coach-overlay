"""From the player's objective to a goal file: choose optimizer options, run it, write the goal."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import prompts
from .legacy import NEED_ACCOUNT, Legacy, LegacyError

QUERY_SYSTEM = """\
You translate an Umamusume: Pretty Derby player's objective into options for a legacy optimizer.
Reply with one JSON object only: option names without dashes as keys. Leave out options that do not matter.
- "goal" is required: cm = race ace for a Champions Meeting, parent = farm a parent, debuff = debuffer,
  tt = Team Trials, fan = fan farming.
- "trainee" is the numeric card ID from the OWNED TRAINEES list that fits best. Leave it out only when the
  player names no Uma; then all are compared.
- When a parent is farmed for another Uma, put that Uma's name in "target-ace".
- Use only values the option list allows. If the player's event has no preset, take the one with the closest
  distance and surface.
You have no tools.
"""

Ask = Callable[[str, str], str]  # (system prompt, message) -> reply


def _json_object(text: str) -> dict[str, Any]:
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if start >= 0 else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise LegacyError("the agent did not choose optimizer options; try again or word the objective differently")
    return data


def _save(folder: Path, objective: str, text: str) -> str:
    slug = "_".join(re.findall(r"[a-z0-9]+", objective.lower()))[:48].strip("_") or "goal"
    name, n = f"my_{slug}.md", 2
    while (folder / name).exists():
        name, n = f"my_{slug}_{n}.md", n + 1
    (folder / name).write_text(text + "\n", encoding="utf-8")
    return name


def setup_section(goal: str) -> str:
    """The part the player acts on before starting the career."""
    match = re.search(r"^##[^\n]*Before the career[^\n]*\n(.*?)(?=^## |\Z)", goal, re.MULTILINE | re.DOTALL | re.IGNORECASE)
    return match.group(1).replace("`", "").strip() if match else ""  # the feed shows no code style


def build(objective: str, legacy: Legacy, folder: Path, example: str, ask: Ask, step: Callable[[str], None]) -> tuple[str, str]:
    """Returns the new file's name and its text."""
    if not legacy.status()["ready"]:
        raise LegacyError(NEED_ACCOUNT)
    writer = prompts.load_system(folder, prompts.BUILDER_BASE, notes=False)
    step("Preparing the legacy optimizer…")
    options = legacy.help()
    step("Choosing optimizer options…")
    owned = legacy.trainees()
    chosen = _json_object(ask(QUERY_SYSTEM, f"=== OPTIMIZER OPTIONS ===\n{options}\n\n=== OWNED TRAINEES ===\n"
                              + "\n".join(owned) + f"\n\n=== OBJECTIVE ===\n{objective}"))
    args = legacy.arguments(chosen, options)
    step("Comparing your legacies and supports…")
    results = legacy.run(args)
    facts = ""
    trainee = str(chosen.get("trainee") or "")
    if trainee.isdigit() and (line := legacy.trainee_facts(int(trainee))):
        facts = f"=== TRAINEE FACTS (from the game) ===\n{line}\n\n"
    step("Writing the goal…")
    text = ask(writer, f"=== OBJECTIVE ===\n{objective}\n\n=== OPTIMIZER OPTIONS USED ===\n{' '.join(args)}\n\n"
               f"=== OPTIMIZER RESULTS ===\n{results}\n\n{facts}"
               f"=== EXAMPLE GOAL (another career) ===\n{example}\n=== END EXAMPLE ===\n\nWrite the goal file now.").strip()
    text = re.sub(r"\A```\w*\n(.*)\n```\Z", r"\1", text, flags=re.DOTALL).strip()
    if len(prompts.parse_targets(text)) < 5:
        raise LegacyError("the agent's goal was incomplete, so it was not saved. Try again.")
    return _save(folder, objective, text), text
