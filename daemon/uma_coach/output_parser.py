"""Split a streamed reply into the recommendation block and live commentary."""

from __future__ import annotations

import json
import re
from typing import Any

from .prompts import clean_targets

OPEN, CLOSE = "<RECOMMENDATION_JSON>", "</RECOMMENDATION_JSON>"


def _held_back(text: str, tag: str) -> int:
    """Length of the tail of `text` that could be the start of `tag`."""
    return next((n for n in range(min(len(text), len(tag) - 1), 0, -1) if text.endswith(tag[:n])), 0)


class DualChannelParser:
    """Feed text chunks; get commentary as it arrives and the block once it closes."""

    def __init__(self) -> None:
        self._buffer = ""
        self._inside = False
        self._started = False

    def feed(self, chunk: str) -> tuple[str, dict[str, Any] | None]:
        self._buffer += chunk
        commentary, recommendation = "", None
        while True:
            tag = CLOSE if self._inside else OPEN
            before, found, after = self._buffer.partition(tag)
            if not found:
                break
            if self._inside:
                recommendation = parse_recommendation(before) or recommendation
            else:
                commentary += before
            self._buffer, self._inside = after, not self._inside
        if not self._inside:
            keep = _held_back(self._buffer, OPEN)
            split = len(self._buffer) - keep
            commentary, self._buffer = commentary + self._buffer[:split], self._buffer[split:]
        return self._trim(commentary), recommendation

    def finish(self) -> tuple[str, dict[str, Any] | None]:
        rest, self._buffer = self._buffer, ""
        if self._inside:  # the stream ended before the closing tag
            return "", parse_recommendation(rest)
        return self._trim(rest), None

    def _trim(self, text: str) -> str:
        if not self._started:
            text = text.lstrip()
            self._started = bool(text)
        return text


def parse_recommendation(text: str) -> dict[str, Any] | None:
    """Parse and normalise model output; None when there is no usable action."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    action = _line(data.get("primary_action"))
    if not action:
        return None
    raw = data.get("ranked_options")
    options = []
    for option in raw if isinstance(raw, list) else []:
        if isinstance(option, str):
            option = {"action": option}
        if isinstance(option, dict) and _line(option.get("action")):
            options.append({"action": _line(option["action"]), "reason": _line(option.get("reason"))})
    confidence = _line(data.get("confidence")).lower()
    alerts = data.get("alerts")
    return {
        "primary_action": action,
        "confidence": confidence if confidence in ("high", "medium", "low") else "",
        "ranked_options": options[:3],
        "stat_targets": clean_targets(data.get("stat_targets")),
        "alerts": [_line(a) for a in alerts if _line(a)][:5] if isinstance(alerts, list) else [],
    }


def _line(value: Any) -> str:
    return " ".join(value.split())[:300] if isinstance(value, str) else ""
