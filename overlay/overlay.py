#!/usr/bin/env python3
"""Uma Coach overlay: three independent floating windows above the game.

Uses gtk-layer-shell on Sway and other wlroots compositors, so the windows sit above a fullscreen
game and never take keyboard focus by themselves. Elsewhere, including Windows, it falls back to
keep-above windows.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import signal
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell
except (ValueError, ImportError):
    GtkLayerShell = None

LAYOUT_FILE = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "uma-coach" / "overlay.json"
MIN_W, MIN_H = 260, 120
MAX_MESSAGES = 30
EMPHASIS = re.compile(r"\*\*(.+?)\*\*|\*(\S[^*\n]*?)\*")  # **bold** or *italic*
ON_SWAY = "SWAYSOCK" in os.environ
WINDOWS = os.name == "nt"
CSS = b"""
window { background: transparent; }
.panel { background: rgba(18, 20, 28, 0.88); border-radius: 10px; border: 1px solid rgba(255,255,255,0.14); }
.panel, .panel label, .panel textview, .panel text { color: #e9ebf2; font-size: 13px; }
.panel textview, .panel text { background: transparent; }
.header { background: rgba(255,255,255,0.07); border-radius: 10px 10px 0 0; padding: 3px 8px; }
.header label { font-weight: bold; }
.panel button { background: rgba(255,255,255,0.10); color: #e9ebf2; border: none; box-shadow: none;
                text-shadow: none; border-radius: 6px; padding: 2px 8px; min-height: 22px; }
.panel button:hover { background: rgba(255,255,255,0.22); }
.panel button:disabled { color: #7d8396; background: rgba(255,255,255,0.05); }
.panel button:checked { background: rgba(86,156,255,0.45); }
.panel entry { background: rgba(255,255,255,0.10); color: #ffffff; border: none; border-radius: 6px; }
.action { background: rgba(70,150,95,0.38); border-radius: 8px; padding: 8px 10px; }
.panel .action label { font-size: 17px; font-weight: bold; }
.panel .dim { color: #a5abbd; font-size: 12px; }
.alert { background: rgba(214,96,52,0.34); border-radius: 6px; padding: 4px 8px; }
.badge { background: rgba(255,255,255,0.12); border-radius: 6px; padding: 1px 7px; }
.badge.busy { background: rgba(86,156,255,0.45); }
.badge.error { background: rgba(220,70,70,0.60); }
"""


class Client:
    """Daemon connection. Nothing here runs on the GTK thread except the callbacks."""

    def __init__(self, port: int, on_event: Callable[[str, Any], None]) -> None:
        self.port, self.on_event = port, on_event
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        while True:
            try:
                connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
                connection.request("GET", "/events")
                response = connection.getresponse()
                event = ""
                while line := response.readline():
                    text = line.decode("utf-8").rstrip("\r\n")
                    if text.startswith("event: "):
                        event = text[7:]
                    elif text.startswith("data: "):
                        GLib.idle_add(self._deliver, event, json.loads(text[6:]))
            except (OSError, http.client.HTTPException, json.JSONDecodeError):
                pass
            GLib.idle_add(self._deliver, "offline", None)
            time.sleep(2)

    def _deliver(self, event: str, data: Any) -> bool:
        self.on_event(event, data)
        return False

    def post(self, path: str, then: Callable[[bool, str], None] | None = None, **body: Any) -> None:
        """`then(ok, note)` gets the outcome on the GTK thread; without it, errors go to the feed."""
        def report(ok: bool, note: str) -> bool:
            then(ok, note)
            return False

        def send() -> None:
            try:
                connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
                connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
                response = connection.getresponse()
                reply = json.loads(response.read())
                if then:
                    ok = response.status < 400
                    GLib.idle_add(report, ok, reply.get("note" if ok else "error", ""))
                elif response.status >= 400:
                    GLib.idle_add(self._deliver, "request_error", reply.get("error", "request failed"))
            except (OSError, http.client.HTTPException, json.JSONDecodeError):
                GLib.idle_add(self._deliver, "offline", None)
                if then:
                    GLib.idle_add(report, False, "The coach is not running.")

        threading.Thread(target=send, daemon=True).start()


def label(text: str = "", css: str = "", wrap: bool = True) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=0)
    if wrap:
        widget.set_line_wrap(True)
        widget.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        widget.set_max_width_chars(1)  # let the window decide the width
        widget.set_hexpand(True)
    if css:
        widget.get_style_context().add_class(css)
    return widget


def button(text: str, action: Callable[[], None], tooltip: str = "") -> Gtk.Button:
    widget = Gtk.Button(label=text, can_focus=False, tooltip_text=tooltip or None)
    widget.connect("clicked", lambda _: action())
    return widget


def clear(box: Gtk.Container) -> None:
    for child in box.get_children():
        box.remove(child)


class Panel(Gtk.Window):
    """A movable, resizable, collapsible window that remembers its place."""

    def __init__(self, name: str, title: str, geometry: dict[str, Any], save: Callable[[], None], typing: bool):
        super().__init__(title=title)
        self._save = save
        self.geometry = geometry
        self._grab: tuple[str, float, float] | None = None
        self._origin = (0, 0)
        self._settling = 0  # frames to wait until a move has been presented
        self.layered = bool(GtkLayerShell and GtkLayerShell.is_supported())
        self.set_decorated(False)
        self.set_app_paintable(True)
        visual = self.get_screen().get_rgba_visual()
        if visual:
            self.set_visual(visual)
        if self.layered:
            GtkLayerShell.init_for_window(self)
            GtkLayerShell.set_namespace(self, f"uma-coach-{name}")
            GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
            # -1: ignore bars' reserved space, so positions are true screen coordinates.
            GtkLayerShell.set_exclusive_zone(self, -1)
            mode = GtkLayerShell.KeyboardMode.ON_DEMAND if typing else GtkLayerShell.KeyboardMode.NONE
            GtkLayerShell.set_keyboard_mode(self, mode)
        else:
            self.set_keep_above(True)
            self.set_accept_focus(typing)
            if WINDOWS:
                self.set_focus_on_map(False)
                self.set_skip_taskbar_hint(True)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.get_style_context().add_class("panel")
        self.add(outer)
        outer.pack_start(self._header(title), False, False, 0)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
        outer.pack_start(self.content, True, True, 0)
        self._grip = self._handle("resize", label("◢", "dim", wrap=False), "se-resize")
        self._grip.set_halign(Gtk.Align.END)
        outer.pack_end(self._grip, False, False, 0)
        self._place()

    def _header(self, title: str) -> Gtk.Widget:
        row = Gtk.Box(spacing=4)
        row.get_style_context().add_class("header")
        name = label(title, wrap=False)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        row.pack_start(self._handle("move", name, "grab"), True, True, 0)
        row.pack_end(button("✕", self.toggle, "Hide (bring back with the hotkey or the game menu)"), False, False, 0)
        row.pack_end(button("▁", self.toggle_collapsed, "Collapse"), False, False, 0)
        return row

    def _handle(self, kind: str, child: Gtk.Widget, cursor: str) -> Gtk.EventBox:
        box = Gtk.EventBox(visible_window=False)
        box.add(child)
        box.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                       | Gdk.EventMask.POINTER_MOTION_MASK)
        box.connect("button-press-event", self._press, kind)
        box.connect("motion-notify-event", self._motion)
        box.connect("button-release-event", self._release)
        box.connect("realize", lambda w: w.get_window().set_cursor(
            Gdk.Cursor.new_from_name(w.get_display(), cursor)) if w.get_window() else None)
        return box

    def _press(self, _: Gtk.Widget, event: Gdk.EventButton, kind: str) -> bool:
        if event.button == 1:
            if not (self.layered or WINDOWS):
                if kind == "move":
                    self.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
                else:
                    self.begin_resize_drag(Gdk.WindowEdge.SOUTH_EAST, event.button, int(event.x_root),
                                           int(event.y_root), event.time)
                return True
            self._grab = (kind, event.x_root, event.y_root)
            self._origin = (self.geometry["x"], self.geometry["y"])
        return True

    def _motion(self, _: Gtk.Widget, event: Gdk.EventMotion) -> bool:
        if not self._grab:
            return False
        kind, x, y = self._grab
        dx, dy = round(event.x_root - x), round(event.y_root - y)
        g = self.geometry
        if kind == "move":
            if ON_SWAY or WINDOWS:
                # Windows reports true screen coordinates.
                # While a button is held, Sway reports positions relative to where the window was
                # when it was pressed, so the total offset applies to the starting position.
                g["x"], g["y"] = self._origin[0] + dx, self._origin[1] + dy
            else:
                # Elsewhere they are relative to the window, which follows the pointer. Until one
                # move is on screen, further events would count it twice, so skip them. Measuring
                # from the grab point means nothing is lost.
                if self._settling or not (dx or dy):
                    return True
                g["x"], g["y"] = g["x"] + dx, g["y"] + dy
                self._settling = 2
                self.queue_draw()
                self.add_tick_callback(self._settle)
        else:
            g["w"], g["h"] = max(MIN_W, g["w"] + dx), max(MIN_H, g["h"] + dy)
            self._grab = (kind, event.x_root, event.y_root)
        self._place()
        return True

    def _settle(self, *_: Any) -> bool:
        self._settling -= 1
        if self._settling > 0:
            self.queue_draw()
        return self._settling > 0

    def _release(self, *_: Any) -> bool:
        if self._grab:
            self._grab = None
            self._save()
        return True

    def _place(self) -> None:
        g = self.geometry
        display = Gdk.Display.get_default()
        # Layer-shell positions are relative to one monitor. Windows ones span all of them.
        monitor = display.get_monitor_at_point(g["x"] + g["w"] // 2, g["y"]) if WINDOWS else display.get_monitor(0)
        if monitor:  # keep the header reachable
            area = monitor.get_geometry()
            left, top = (area.x, area.y) if WINDOWS else (0, 0)
            g["x"] = min(max(g["x"], left + 60 - g["w"]), left + area.width - 60)
            g["y"] = min(max(g["y"], top), top + area.height - 30)
        height = 1 if g.get("collapsed") else g["h"]
        self.set_size_request(g["w"], height if height > 1 else -1)
        self.resize(g["w"], height)
        if self.layered:
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, g["x"])
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, g["y"])
        else:
            self.move(g["x"], g["y"])

    def start(self) -> None:
        self.get_child().show_all()
        self._apply_collapsed()
        self.show()  # always: a window hidden last time must not look like a failed start

    def _apply_collapsed(self) -> None:
        shown = not self.geometry.get("collapsed")
        self.content.set_visible(shown)
        self._grip.set_visible(shown)
        self._place()

    def toggle_collapsed(self) -> None:
        self.geometry["collapsed"] = not self.geometry.get("collapsed")
        self._apply_collapsed()
        self._save()

    def toggle(self, show: bool | None = None) -> None:
        show = not self.get_visible() if show is None else show
        self.set_visible(show)


def add_emphasis_tags(buffer: Gtk.TextBuffer) -> None:
    buffer.create_tag("bold", weight=Pango.Weight.BOLD)
    buffer.create_tag("italic", style=Pango.Style.ITALIC)


def insert_styled(buffer: Gtk.TextBuffer, text: str) -> None:
    """Append text, styling Markdown **bold** and *italic*."""
    position = 0
    for match in EMPHASIS.finditer(text):
        buffer.insert(buffer.get_end_iter(), text[position:match.start()])
        buffer.insert_with_tags_by_name(buffer.get_end_iter(), match[1] or match[2], "bold" if match[1] else "italic")
        position = match.end()
    buffer.insert(buffer.get_end_iter(), text[position:])


def scrolled(child: Gtk.Widget) -> Gtk.ScrolledWindow:
    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
    scroll.add(child)
    return scroll


class Recommendations(Panel):
    def __init__(self, client: Client, geometry: dict[str, Any], save: Callable[[], None]) -> None:
        super().__init__("recommendations", "Coach Recommendations", geometry, save, typing=False)
        self.client = client
        self.backend = ""
        controls = Gtk.Box(spacing=4)
        controls.pack_start(button("⟳ Refresh", lambda: client.post("/refresh"), "Re-evaluate now"), False, False, 0)
        self._backend = button("…", self._switch_backend, "Switch between agy and claude")
        controls.pack_start(self._backend, False, False, 0)
        self._auto = Gtk.ToggleButton(label="Auto", can_focus=False, tooltip_text="Ask on every decision screen")
        self._auto_handler = self._auto.connect(
            "toggled", lambda w: client.post("/config", auto_trigger=w.get_active()))
        controls.pack_start(self._auto, False, False, 0)
        # An inline list instead of a combo box: popups need keyboard focus this window never takes.
        self._preset = button("Goal", self._toggle_presets, "Choose the strategy prompt")
        self._preset.get_child().set_ellipsize(Pango.EllipsizeMode.END)
        controls.pack_start(self._preset, True, True, 0)
        self.content.pack_start(controls, False, False, 0)
        self._presets = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, no_show_all=True)
        self.content.pack_start(self._presets, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._action = label("Waiting for a career turn…")
        banner = Gtk.Box()
        banner.get_style_context().add_class("action")
        banner.pack_start(self._action, True, True, 0)
        body.pack_start(banner, False, False, 0)
        self._age = label("", "dim")
        self._progress = label("", "dim")
        self._confidence = label("", "dim")
        self._options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._alerts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        for widget in (self._age, self._confidence, self._alerts, self._options, self._progress):
            body.pack_start(widget, False, False, 0)
        self.content.pack_start(scrolled(body), True, True, 0)
        self._local: list[str] = []
        self._advice: dict[str, Any] | None = None
        self._now: tuple[int | None, str] = (None, "")
        self.new_goal: Callable[[], None] = lambda: None  # set by Overlay: opens the form in the feed

    def _open_new_goal(self) -> None:
        self._presets.hide()
        self.new_goal()

    def _switch_backend(self) -> None:
        self.client.post("/config", backend="claude" if self.backend == "agy" else "agy")

    def _toggle_presets(self) -> None:
        self._presets.set_visible(not self._presets.get_visible())

    def _choose(self, name: str) -> None:
        self._presets.hide()
        self.client.post("/prompt", preset=name, run=True)

    def show_summary(self, data: dict[str, Any]) -> None:
        config = data["config"]
        self.backend = config["backend"]
        self._backend.set_label(self.backend)
        self._auto.handler_block(self._auto_handler)
        self._auto.set_active(config["auto_trigger"])
        self._auto.handler_unblock(self._auto_handler)
        self._preset.set_label(f"Goal: {Path(config['active_prompt']).stem}")
        self._preset.get_child().set_ellipsize(Pango.EllipsizeMode.END)
        clear(self._presets)
        create = button("＋ New goal from an objective…", self._open_new_goal)
        create.show()
        self._presets.pack_start(create, False, False, 0)
        for name in config["presets"]:
            row = button(Path(name).stem, lambda name=name: self._choose(name))
            row.show()
            self._presets.pack_start(row, False, False, 0)
        self._progress.set_text(data["progress"])
        self._now = (data["state"].get("turn"), data["state"].get("screen", ""))
        self._local = data["alerts"]
        self._render()

    def show_recommendation(self, advice: dict[str, Any] | None) -> None:
        self._advice = advice
        self._render()

    def _render(self) -> None:
        advice = self._advice or {}
        self._action.set_text(advice.get("primary_action") or "Waiting for a career turn…")
        turn, screen = self._now
        # "other" is a pause between decisions, so advice for the same turn is not outdated yet.
        stale = bool(advice) and turn is not None and (
            advice["turn"] != turn or screen not in (advice["screen"], "other"))
        self._age.set_text(f"Old advice: turn {advice['turn']} ({advice['screen']}). "
                           f"Now turn {turn} ({screen})." if stale else "")
        self._age.set_visible(stale)
        confidence = advice.get("confidence")
        self._confidence.set_text(f"Confidence: {confidence}" if confidence else "")
        self._confidence.set_visible(bool(confidence))
        clear(self._options)
        for i, option in enumerate(advice.get("ranked_options", []), 1):
            row = label()
            row.set_markup(f"<b>{i}. {GLib.markup_escape_text(option['action'])}</b>  "
                           f"{GLib.markup_escape_text(option['reason'])}")
            self._options.pack_start(row, False, False, 0)
        clear(self._alerts)
        for text in dict.fromkeys([*self._local, *([] if stale else advice.get("alerts", []))]):
            self._alerts.pack_start(label(f"⚠ {text}", "alert"), False, False, 0)
        self._options.show_all()
        self._alerts.show_all()


class GoalForm(Gtk.Box):
    """Objective in, goal out: uses the legacy optimizer, and walks through what it needs."""

    KEY_URL = "https://uma.moe/settings"
    KEY_STEPS = ("Optional: a free uma.moe key also searches legacies you can borrow.\n"
                 "1. Press Get a key and sign in with Google or Discord.\n"
                 "2. In Settings, under API Keys, create a key with any name.\n"
                 "3. Copy it at once, it is shown only once, and paste it here.")

    def __init__(self, client: Client, close: Callable[[], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.client = client
        self._has_key = self._editing_key = False
        self.pack_start(label("What should the next career achieve?"), False, False, 0)
        self._objective = Gtk.Entry(placeholder_text="e.g. CM24 ace: Special Week, late surger")
        self._objective.connect("activate", lambda _: self._build())
        self.pack_start(self._objective, False, False, 0)
        row = Gtk.Box(spacing=4)
        self._go = button("Build goal", self._build, "Compare your legacies and supports, then write a goal")
        row.pack_start(self._go, False, False, 0)
        row.pack_start(button("Close", close), False, False, 0)
        self.pack_start(row, False, False, 0)
        self._progress = label("", "badge")
        self.pack_start(self._progress, False, False, 0)
        self._roster = label("", "dim")
        self.pack_start(self._roster, False, False, 0)
        self._key_note = label("", "dim")
        self.pack_start(self._key_note, False, False, 0)
        self._key_row = Gtk.Box(spacing=4)
        self._key_row.pack_start(button("Get a key", lambda: webbrowser.open(self.KEY_URL), self.KEY_URL), False, False, 0)
        self._key = Gtk.Entry(placeholder_text="Paste the key", visibility=False)
        self._key.connect("activate", lambda _: self._save_key())
        self._key_row.pack_start(self._key, True, True, 0)
        self._key_row.pack_start(button("Save", self._save_key), False, False, 0)
        self.pack_start(self._key_row, False, False, 0)
        self._change = button("Change key", self._change_key)
        self._change.set_halign(Gtk.Align.START)
        self.pack_start(self._change, False, False, 0)
        self.update({})

    def focus(self) -> None:
        self._objective.grab_focus()

    def update(self, legacy: dict[str, Any]) -> None:
        self._legacy = legacy
        build = legacy.get("build", {})
        ready = legacy.get("ready", False)
        if ready:
            when = time.strftime("%d %b %H:%M", time.localtime(legacy["updated"])) if legacy.get("updated") else "?"
            self._roster.set_text(f"✓ Your roster: {legacy['trainees']} trainees, {legacy['veterans']} veterans, "
                                  f"{legacy['supports']} supports ({when})")
        else:
            self._roster.set_text("○ Your roster is not known yet. Leave this running and start the game, or go back "
                                  "to its title screen and enter again. It is read when you log in.")
        self._go.set_sensitive(ready and not build.get("busy"))
        progress = build.get("step") if build.get("busy") else build.get("error")
        self._progress.set_text(progress or "")
        self._progress.set_visible(bool(progress))
        self._has_key = legacy.get("has_key", False)
        self._show_key()

    def _show_key(self, note: str = "") -> None:
        entering = self._editing_key or not self._has_key
        saved = "✓ uma.moe key saved: goals can use legacies you borrow."
        if self._has_key and not self._legacy.get("can_borrow", True):
            saved = "uma.moe key saved, but borrowing needs the Python package requests."
        self._key_note.set_text(note or (self.KEY_STEPS if entering else saved))
        self._key_row.set_visible(entering)
        self._change.set_visible(not entering)

    def _change_key(self) -> None:
        self._editing_key = True
        self._show_key("Paste a new key, or save an empty box to remove the current one.")

    def _save_key(self) -> None:
        key = self._key.get_text().strip()
        if not key and not self._has_key:
            return

        def done(ok: bool, note: str) -> None:
            self._editing_key = self._editing_key and not ok
            if ok:
                self._key.set_text("")
                self._has_key = bool(key)
            self._show_key(note)

        self._key_note.set_text("Checking the key with uma.moe…")
        self.client.post("/legacy", then=done, key=key)

    def _build(self) -> None:
        objective = self._objective.get_text().strip()
        if objective and self._go.get_sensitive():
            self.client.post("/goal", objective=objective)


class Feed(Panel):
    STATES = {"idle": "Idle", "thinking": "Thinking…", "streaming": "Streaming", "error": "Error", "offline": "Offline"}

    def __init__(self, client: Client, geometry: dict[str, Any], save: Callable[[], None]) -> None:
        super().__init__("feed", "Agent Live Feed", geometry, save, typing=True)
        self.client = client
        self.messages: list[dict[str, Any]] = []
        top = Gtk.Box(spacing=6)
        self._badge = label("Offline", "badge", wrap=False)
        self._detail = label("", "dim", wrap=False)
        self._detail.set_ellipsize(Pango.EllipsizeMode.END)
        top.pack_start(self._badge, False, False, 0)
        top.pack_start(self._detail, True, True, 0)
        top.pack_end(button("Reset", lambda: client.post("/config", reset_session=True),
                            "Clear the feed and start a new agent session"), False, False, 0)
        top.pack_end(button("Edit goal", self._toggle_editor, "Change the coaching prompt for this session"),
                     False, False, 0)
        top.pack_end(button("New goal", self.toggle_form, "Write a goal from an objective, using your legacies"),
                     False, False, 0)
        self.content.pack_start(top, False, False, 0)
        self.form = GoalForm(client, self.toggle_form)
        self.form.show_all()
        self.form.update({})
        self.form.set_no_show_all(True)
        self.form.hide()
        self._building = False
        self.content.pack_start(self.form, False, False, 0)
        self._goal = ""
        self._editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, no_show_all=True)
        self._goal_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self._editor.pack_start(scrolled(self._goal_view), True, True, 0)
        self._editor.pack_start(button("Use this goal", self._apply_goal), False, False, 0)
        self.content.pack_start(self._editor, True, True, 0)
        self._view = Gtk.TextView(editable=False, cursor_visible=False, can_focus=False,
                                  wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self._buffer = self._view.get_buffer()
        self._buffer.create_tag("you", foreground="#8fc1ff", weight=Pango.Weight.BOLD)
        self._buffer.create_tag("system", foreground="#a5abbd", style=Pango.Style.ITALIC)
        add_emphasis_tags(self._buffer)
        self._buffer.create_tag("head", foreground="#a5abbd", scale=0.85)
        self._scroll = scrolled(self._view)
        self.content.pack_start(self._scroll, True, True, 0)
        entry_row = self._entry_row = Gtk.Box(spacing=4)
        self._entry = Gtk.Entry(placeholder_text="Ask about this turn…")
        self._entry.connect("activate", lambda _: self._send())
        entry_row.pack_start(self._entry, True, True, 0)
        entry_row.pack_end(button("Send", self._send), False, False, 0)
        self.content.pack_start(entry_row, False, False, 0)

    def set_goal(self, text: str) -> None:
        self._goal = text

    def toggle_form(self, show: bool | None = None) -> None:
        show = not self.form.get_visible() if show is None else show
        self._editor.hide()
        self.form.set_visible(show)
        self._scroll.set_visible(not show)
        self._entry_row.set_visible(not show)
        if show:
            self.form.focus()

    def show_legacy(self, legacy: dict[str, Any]) -> None:
        self.form.update(legacy)
        build = legacy["build"]
        if self._building and not build["busy"] and not build["error"]:
            self.toggle_form(False)  # the new goal and what to pick are in the feed
        self._building = build["busy"]

    def _toggle_editor(self) -> None:
        show = not self._editor.get_visible()
        self.toggle_form(False)
        if show:
            self._goal_view.get_buffer().set_text(self._goal)
            for child in self._editor.get_children():
                child.show_all()
        self._editor.set_visible(show)
        self._scroll.set_visible(not show)

    def _apply_goal(self) -> None:
        text = self._goal_view.get_buffer().props.text.strip()
        if text:
            self.client.post("/prompt", text=text, run=True)
            self._toggle_editor()

    def _send(self) -> None:
        question = self._entry.get_text().strip()
        if question:
            self.client.post("/ask", question=question)
            self._entry.set_text("")

    def set_status(self, status: dict[str, Any]) -> None:
        state = status["state"]
        self._badge.set_text(self.STATES.get(state, state))
        style = self._badge.get_style_context()
        for css, on in (("busy", state in ("thinking", "streaming")), ("error", state in ("error", "offline"))):
            (style.add_class if on else style.remove_class)(css)
        parts = [status.get("backend") or ""]
        if status.get("latency_ms") is not None:
            parts.append(f"{status['latency_ms']} ms")
        if status.get("session_id"):
            parts.append(status["session_id"][:8])
        self._detail.set_text(" · ".join(filter(None, parts)))

    def set_messages(self, messages: list[dict[str, Any]]) -> None:
        self.messages = messages[-MAX_MESSAGES:]
        self._buffer.set_text("")
        for message in self.messages:
            self._write(message)
        self._to_end()

    def add_message(self, message: dict[str, Any]) -> None:
        if len(self.messages) >= MAX_MESSAGES:
            self.set_messages([*self.messages, message])
            return
        self.messages.append(message)
        self._write(message)
        self._to_end()

    def append_text(self, message_id: int, text: str) -> None:
        message = next((m for m in self.messages if m["id"] == message_id), None)
        if message is None:
            return
        message["text"] += text
        if message is not self.messages[-1]:
            self.set_messages(self.messages)
            return
        follow = self._at_end()
        self._buffer.insert(self._buffer.get_end_iter(), text)
        if follow:
            self._to_end()

    def finish(self) -> None:
        """Redraw once a reply is complete, so its Markdown emphasis is styled."""
        if self._at_end():
            self.set_messages(self.messages)

    def _write(self, message: dict[str, Any]) -> None:
        end = self._buffer.get_end_iter
        gap = "\n\n" if self._buffer.get_char_count() else ""
        role = message["role"]
        if role == "coach":
            turn = f"Turn {message['turn']}" if message.get("turn") else "Coach"
            self._buffer.insert_with_tags_by_name(end(), f"{gap}{turn}\n", "head")
            insert_styled(self._buffer, message["text"])
        else:
            prefix = "You: " if role == "you" else ""
            self._buffer.insert_with_tags_by_name(end(), f"{gap}{prefix}{message['text']}", role)

    def _at_end(self) -> bool:
        a = self._scroll.get_vadjustment()
        return a.get_value() + a.get_page_size() >= a.get_upper() - 40

    def _to_end(self) -> None:
        def scroll() -> bool:
            a = self._scroll.get_vadjustment()
            a.set_value(a.get_upper())
            return False
        GLib.idle_add(scroll, priority=GLib.PRIORITY_LOW)


class Plan(Panel):
    """Standing advice drawn from the goal prompt, refreshed every few turns."""

    HINT = "Appears once a career is loaded and Auto is on. Press ⟳ Update to write one now."

    def __init__(self, client: Client, geometry: dict[str, Any], save: Callable[[], None]) -> None:
        super().__init__("plan", "Goal Plan", geometry, save, typing=False)
        top = Gtk.Box(spacing=6)
        self._note = label("", "dim", wrap=False)
        self._note.set_ellipsize(Pango.EllipsizeMode.END)
        top.pack_start(self._note, True, True, 0)
        top.pack_end(button("⟳ Update", lambda: client.post("/plan"), "Rewrite the plan now"), False, False, 0)
        self.content.pack_start(top, False, False, 0)
        view = Gtk.TextView(editable=False, cursor_visible=False, can_focus=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self._buffer = view.get_buffer()
        add_emphasis_tags(self._buffer)
        self.content.pack_start(scrolled(view), True, True, 0)

    def show_plan(self, plan: dict[str, Any]) -> None:
        note = f"Written on turn {plan['turn']}" if plan["turn"] else ""
        if plan["busy"]:
            note = "Writing…"
        elif plan["error"]:
            note = f"Failed: {plan['error']}"
        self._note.set_text(note)
        self._buffer.set_text("")
        insert_styled(self._buffer, plan["text"] or ("" if plan["busy"] else self.HINT))


class Overlay:
    DEFAULTS = {"recommendations": {"x": 24, "y": 80, "w": 380, "h": 380},
                "feed": {"x": 24, "y": 490, "w": 380, "h": 360},
                "plan": {"x": 420, "y": 80, "w": 340, "h": 380}}

    def __init__(self, port: int) -> None:
        self.layout = {name: dict(g) for name, g in self.DEFAULTS.items()}
        try:
            saved = json.loads(LAYOUT_FILE.read_text())
            for name, geometry in self.layout.items():
                for key, value in saved.get(name, {}).items():
                    if key in ("x", "y", "w", "h", "collapsed") and isinstance(value, int):
                        geometry[key] = value
        except (OSError, ValueError, AttributeError):
            pass
        client = Client(port, self.on_event)
        self.recommendations = Recommendations(client, self.layout["recommendations"], self.save)
        self.feed = Feed(client, self.layout["feed"], self.save)
        self.plan = Plan(client, self.layout["plan"], self.save)
        self.recommendations.new_goal = self.open_form
        self.panels = {"recommendations": self.recommendations, "feed": self.feed, "plan": self.plan}
        for panel in self.panels.values():
            panel.start()

    def open_form(self) -> None:
        self.feed.toggle(True)
        if self.layout["feed"].get("collapsed"):
            self.feed.toggle_collapsed()
        self.feed.toggle_form(True)

    def save(self) -> None:
        LAYOUT_FILE.parent.mkdir(parents=True, exist_ok=True)
        LAYOUT_FILE.write_text(json.dumps(self.layout, indent=2))

    def on_event(self, event: str, data: Any) -> None:
        if event == "snapshot":
            self.recommendations.show_summary(data)
            self.feed.set_goal(data["goal"])
            self.recommendations.show_recommendation(data["recommendation"])
            self.feed.set_messages(data["feed"])
            self.plan.show_plan(data["plan"])
            self.feed.show_legacy(data["legacy"])
            self.feed.set_status(data["status"])
        elif event == "state_update":
            self.recommendations.show_summary(data)
            self.feed.set_goal(data["goal"])
        elif event == "recommendation_update":
            self.recommendations.show_recommendation(data)
        elif event == "plan_update":
            self.plan.show_plan(data)
        elif event == "legacy_update":
            self.feed.show_legacy(data)
        elif event == "feedback_message":
            self.feed.add_message(data)
        elif event == "feedback_delta":
            self.feed.append_text(data["id"], data["delta"])
        elif event == "feedback_done":
            self.feed.finish()
        elif event == "status":
            self.feed.set_status(data)
        elif event == "reset":
            self.recommendations.show_recommendation(None)
            self.feed.set_messages([])
        elif event == "request_error":
            self.feed.add_message({"id": -1, "role": "system", "text": data})
        elif event == "offline":
            self.feed.set_status({"state": "offline"})
        elif event == "ui" and data["action"] == "quit":
            Gtk.main_quit()
        elif event == "ui":
            names = list(self.panels) if data["window"] == "all" else [data["window"]]
            show = {"show": True, "hide": False}.get(data["action"])
            if show is None and len(names) > 1:  # toggling both: hide if any is visible
                show = not any(self.panels[n].get_visible() for n in names)
            for name in names:
                self.panels[name].toggle(show)


def main() -> int:
    parser = argparse.ArgumentParser(description="Uma Coach overlay windows")
    parser.add_argument("--port", type=int, default=4693)
    args = parser.parse_args()
    if not Gtk.init_check()[0]:
        print("no display available", file=sys.stderr)
        return 1
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    Overlay(args.port)
    signal.signal(signal.SIGTERM, lambda *_: Gtk.main_quit())
    signal.signal(signal.SIGINT, lambda *_: Gtk.main_quit())
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
