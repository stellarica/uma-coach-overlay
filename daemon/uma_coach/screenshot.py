"""Manual fallback: capture only the game window, on Sway or Windows."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from typing import Any


class ScreenshotError(RuntimeError):
    pass


def _windows(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        yield from _windows(child)


def game_rect(tree: dict[str, Any]) -> str | None:
    """`grim -g` geometry of the visible game window, matched by window class or Steam app ID."""
    for node in _windows(tree):
        props = node.get("window_properties") or {}
        names = f"{props.get('class', '')} {props.get('instance', '')} {node.get('app_id') or ''}".lower()
        if node.get("visible") and any(s in names for s in ("umamusume", "steam_app_3224770", "steam_app_3564400")):
            r = node["rect"]
            return f"{r['x']},{r['y']} {r['width']}x{r['height']}"
    return None


def capture_game() -> bytes:
    """PNG of the game window. Refuses rather than capture the rest of the desktop."""
    if os.name == "nt":
        from .screenshot_windows import capture
        try:
            image = capture()
        except OSError as exc:
            raise ScreenshotError(f"screenshot failed: {exc}") from exc
        if image is None:
            raise ScreenshotError("the game window is not visible")
        return image
    try:
        tree = subprocess.run(["swaymsg", "-t", "get_tree"], capture_output=True, check=True, timeout=5).stdout
        rect = game_rect(json.loads(tree))
        if rect is None:
            raise ScreenshotError("the game window is not visible")
        return subprocess.run(["grim", "-g", rect, "-"], capture_output=True, check=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ScreenshotError(f"screenshot failed: {exc}") from exc
