"""The coach engine: packets in, debounced agent turns out."""

from __future__ import annotations

import dataclasses
import itertools
import json
import queue
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from . import llm, prompts, state_extractor as se
from .config import Config
from .master_db import MasterDB
from .output_parser import DualChannelParser

FEED_MESSAGES = 30  # about 15 exchanges
UI_ACTIONS = ("toggle", "show", "hide")
UI_WINDOWS = ("recommendations", "feed", "all")


def log(message: str) -> None:
    print(f"[uma-coach] {message}", file=sys.stderr, flush=True)


class EventHub:
    """SSE fan-out. A subscriber that stops reading is dropped, never waited for."""

    def __init__(self) -> None:
        self._subscribers: list[queue.Queue] = []
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=512)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def emit(self, event: str, data: Any) -> None:
        with self._lock:
            for q in list(self._subscribers):
                try:
                    q.put_nowait((event, data))
                except queue.Full:
                    self._subscribers.remove(q)


@dataclasses.dataclass
class Job:
    recommend: bool
    question: str = ""
    image: bytes | None = None
    delay_s: float = 0.0

    def absorb(self, older: Job) -> None:
        """Take over what an interrupted job still owed the player."""
        self.recommend = self.recommend or older.recommend
        self.question = "\n".join(filter(None, (older.question, self.question)))
        self.image = self.image or older.image


class Coach:
    def __init__(self, config: Config, db: MasterDB, run_factory: Any = llm.Run) -> None:
        self.config = config
        self.hub = EventHub()
        self.cooldown = llm.Cooldown()
        self._run_factory = run_factory
        self._lock = threading.RLock()
        self._wake = threading.Condition(self._lock)
        self._career = se.CareerState(db)
        self._snapshot: dict[str, Any] = {}
        self._last_fingerprint = ""
        self._feed: deque[dict[str, Any]] = deque(maxlen=FEED_MESSAGES)
        self._ids = itertools.count(1)
        self._recommendation: dict[str, Any] | None = None
        self._status = {"state": "idle", "latency_ms": None, "backend": config.backend, "session_id": None, "error": ""}
        self._sessions: dict[str, str] = {}
        self._goal_sent: dict[str, str] = {}
        self._pending: Job | None = None
        self._current: Job | None = None
        self._run: llm.Run | None = None
        self._closed = False
        self._goal, self._goal_name = self._load_goal()
        self._worker = threading.Thread(target=self._loop, name="coach", daemon=True)
        self._worker.start()

    # -- inputs ------------------------------------------------------------

    def ingest_response(self, url: str, body: bytes) -> str:
        packet = se.decode(body)
        if packet is None:
            return ""
        self._record(url, body)
        with self._lock:
            before = self._career.career_key
            kind = self._career.ingest(url, packet)
            if before and self._career.career_key != before:
                self._reset_locked("New career detected, session reset.")
            snapshot = self._career.snapshot()
            if snapshot and snapshot != self._snapshot:
                self._snapshot = snapshot
                self._emit_state()
            if not kind or not self.config.auto_trigger or not self.config.triggers.get(kind, False):
                return kind
            digest = se.fingerprint(snapshot)
            if digest != self._last_fingerprint:
                self._last_fingerprint = digest
                self._submit(Job(recommend=True, delay_s=self.config.debounce_ms / 1000))
        return kind

    def refresh(self) -> bool:
        with self._lock:
            if not self._snapshot:
                return False
            self._submit(Job(recommend=True))
            return True

    def ask(self, question: str) -> None:
        with self._lock:
            self._add_message("you", question)
            self._submit(Job(recommend=False, question=question))

    def screenshot(self, image: bytes, question: str = "") -> None:
        with self._lock:
            self._add_message("you", question or "Screenshot sent")
            self._submit(Job(recommend=True, question=question, image=image))

    def set_prompt(self, *, preset: str | None = None, text: str | None = None, run: bool = False) -> None:
        with self._lock:
            if preset is not None:
                self._goal = prompts.load_preset(self.config.prompts_dir, preset)
                self._goal_name = Path(preset).name
                self.config.update({"active_prompt": f"prompts/{self._goal_name}"})
            else:
                self._goal, self._goal_name = (text or "").strip(), "custom"
            self._emit_state()
            if run:
                self.refresh()

    def configure(self, changes: dict[str, Any]) -> None:
        with self._lock:
            changes = dict(changes)
            reset = changes.pop("reset_session", False)
            if "model" in changes:
                changes[f"{changes.get('backend', self.config.backend)}_model"] = changes.pop("model")
            if changes:
                self.config.update(changes)
                if "backend" in changes:
                    self.cooldown.clear()  # an explicit choice deserves a real attempt
                    self._set_status(backend=self.config.backend,
                                     session_id=self._sessions.get(self.config.backend))
            if reset:
                self._reset_locked("Session reset.")
            self._emit_state()

    def ui(self, action: str, window: str) -> None:
        if action not in UI_ACTIONS or window not in UI_WINDOWS:
            raise ValueError(f"expected one of {UI_ACTIONS} with one of {UI_WINDOWS}")
        self.hub.emit("ui", {"action": action, "window": window})

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._run:
                self._run.cancel()
            self._wake.notify_all()
        self._worker.join(5)

    # -- outputs -----------------------------------------------------------

    def state(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._summary(),
                "recommendation": self._recommendation,
                "feed": [dict(m) for m in self._feed],
                "status": dict(self._status),
            }

    def _summary(self) -> dict[str, Any]:
        targets = prompts.parse_targets(self._goal)
        return {
            "state": self._snapshot,
            "progress": prompts.progress(self._snapshot, targets),
            "targets": targets,
            "goal": self._goal,
            "alerts": se.local_alerts(self._snapshot),
            "config": {
                "backend": self.config.backend,
                "model": self.config.model_for(self.config.backend),
                "auto_trigger": self.config.auto_trigger,
                "active_prompt": self._goal_name,
                "presets": prompts.list_presets(self.config.prompts_dir),
            },
        }

    # -- internals ---------------------------------------------------------

    def _load_goal(self) -> tuple[str, str]:
        name = Path(self.config.active_prompt).name
        try:
            return prompts.load_preset(self.config.prompts_dir, name), name
        except OSError as exc:
            log(f"no active prompt ({exc}); using a generic goal")
            return "Finish the career with the strongest balanced build.", "none"

    def _record(self, url: str, body: bytes) -> None:
        if not self.config.record_dir:
            return
        folder = self.config.resolve(self.config.record_dir)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        endpoint = "".join(c if c.isalnum() or c == "_" else "-" for c in "/".join(url.split("/")[-2:]))
        (folder / f"{time.time_ns()}_{endpoint[:80]}.msgpack").write_bytes(body)

    def _emit_state(self) -> None:
        self.hub.emit("state_update", self._summary())

    def _set_status(self, **changes: Any) -> None:
        self._status.update(changes)
        self.hub.emit("status", dict(self._status))

    def _add_message(self, role: str, text: str = "") -> dict[str, Any]:
        message = {"id": next(self._ids), "role": role, "text": text, "turn": self._snapshot.get("turn")}
        self._feed.append(message)
        self.hub.emit("feedback_message", dict(message))
        return message

    def _reset_locked(self, reason: str) -> None:
        self._sessions.clear()
        self._goal_sent.clear()
        self._pending = self._current = None
        if self._run:
            self._run.cancel()
        self._feed.clear()
        self._recommendation = None
        self._last_fingerprint = ""
        self.hub.emit("reset", {})
        self._add_message("system", reason)
        self._set_status(state="idle", session_id=None, latency_ms=None, error="")

    def _submit(self, job: Job) -> None:
        """Queue the newest job. Anything unfinished is cancelled and folded into it."""
        for older in (self._pending, self._current):
            if older:
                job.absorb(older)
        self._pending = job
        self._current = None
        if self._run:
            self._run.cancel()
        self._wake.notify_all()

    def _loop(self) -> None:
        while True:
            with self._lock:
                while not self._pending and not self._closed:
                    self._wake.wait()
                if self._closed:
                    return
                job = self._pending
                if job.delay_s:  # debounce: a newer job replaces this one while it waits
                    delay, job.delay_s = job.delay_s, 0.0
                    self._wake.wait(delay)
                    continue
                self._pending, self._current = None, job
            try:
                self._execute(job)
            except llm.Cancelled:
                pass
            except Exception as exc:  # keep the worker alive whatever a turn does
                log(f"turn failed: {exc}")
                with self._lock:
                    if self._current is job:
                        self._add_message("system", str(exc))
                        self._set_status(state="error", error=str(exc))
            finally:
                with self._lock:
                    self._run = None
                    if self._current is job:
                        self._current = None

    def _backends(self, job: Job) -> list[str]:
        if job.image:
            return ["claude"]  # agy's stream input has no verified image format
        chosen = self.config.backend
        other = "claude" if chosen == "agy" else "agy"
        if not self.config.fallback:
            return [chosen]
        return [other, chosen] if self.cooldown.active(chosen) else [chosen, other]

    def _execute(self, job: Job) -> None:
        backends = self._backends(job)
        for i, backend in enumerate(backends):
            try:
                return self._attempt(job, backend)
            except llm.LLMError as exc:
                if exc.is_quota:
                    self.cooldown.start(backend)
                if i + 1 == len(backends):
                    raise
                log(f"{exc}; falling back to {backends[i + 1]}")

    def _attempt(self, job: Job, backend: str) -> None:
        """Run on one backend; a dead saved session gets one retry as a new session."""
        while True:
            with self._lock:
                session = self._sessions.get(backend)
            try:
                return self._stream(job, backend, session)
            except llm.LLMError as exc:
                if not session or exc.is_quota:
                    raise
                log(f"{exc}; retrying with a new session")
                with self._lock:
                    if self._sessions.get(backend) == session:
                        del self._sessions[backend]
                        self._goal_sent.pop(backend, None)

    def _stream(self, job: Job, backend: str, session: str | None) -> None:
        with self._lock:
            if self._current is not job:
                raise llm.Cancelled
            goal, turn = self._goal, self._snapshot.get("turn")
            message = prompts.build_message(
                self._snapshot,
                goal=goal if not session or self._goal_sent.get(backend) != goal else None,
                recommend=job.recommend,
                question=job.question,
                progress_line=prompts.progress(self._snapshot, prompts.parse_targets(goal)),
                has_image=job.image is not None,
            )
            run = self._run = self._run_factory(
                backend,
                llm.build_command(backend, llm.find_binary(backend), self.config.model_for(backend), session),
                llm.build_stdin(backend, message, first=session is None, image=job.image),
                self.config.turn_timeout_s,
            )
            self._set_status(state="thinking", backend=backend, session_id=session, latency_ms=None, error="")

        started = time.monotonic()
        parser = DualChannelParser()
        entry: dict[str, Any] | None = None

        def publish(commentary: str, recommendation: dict[str, Any] | None) -> None:
            nonlocal entry
            if recommendation:
                self._recommendation = {**recommendation, "turn": turn, "backend": backend}
                job.recommend = False  # delivered: an interruption no longer owes it
                self.hub.emit("recommendation_update", self._recommendation)
            if commentary:
                if entry is None:
                    entry = self._add_message("coach")
                    entry["backend"] = backend
                entry["text"] += commentary
                self.hub.emit("feedback_delta", {"id": entry["id"], "delta": commentary})

        for kind, text in run:
            with self._lock:
                if self._current is not job:
                    raise llm.Cancelled
                if kind == "session":
                    self._sessions[backend] = text
                    self._set_status(session_id=text)
                elif kind == "delta":
                    if self._status["state"] == "thinking":
                        self._set_status(state="streaming", latency_ms=int((time.monotonic() - started) * 1000))
                    publish(*parser.feed(text))
        with self._lock:
            if self._current is not job:
                raise llm.Cancelled
            publish(*parser.finish())
            self._goal_sent[backend] = goal
            if job.recommend:
                self._add_message("system", "The reply had no usable recommendation. Press Refresh to retry.")
            self.hub.emit("feedback_done", {"id": entry["id"] if entry else None,
                                            "total_ms": int((time.monotonic() - started) * 1000)})
            self._set_status(state="idle")


def sse_frame(event: str, data: Any) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()
