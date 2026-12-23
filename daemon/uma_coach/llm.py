"""Locked-down, cancellable streaming runners for the `agy` and `claude` CLIs.

The lockdown flags, empty working directory, quota cooldown and cross-CLI fallback are carried
over from adstratica's copilot daemon; streaming replaces its wait-for-the-whole-JSON calls.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

WORK_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "uma-coach" / "cwd"
QUOTA_COOLDOWN_S = 900.0
WINDOWS = os.name == "nt"
_QUOTA = re.compile(r"RESOURCE_EXHAUSTED|quota|rate.?limit|usage limit|\b429\b|overloaded", re.IGNORECASE)

# agy has no "no tools" switch, so every permission category is denied. Headless mode also
# auto-denies anything that would prompt.
AGY_SETTINGS = {
    "permissions": {
        "allow": [],
        "deny": ["command(*)", "write_file(*)", "read_file(*)", "read_url(*)", "mcp(*)"],
    },
    "toolPermission": "request-review",
}

# (kind, text): kind is "session", "delta" or "done"
Event = tuple[str, str]


class LLMError(RuntimeError):
    @property
    def is_quota(self) -> bool:
        return bool(_QUOTA.search(str(self)))


class Cancelled(Exception):
    pass


def find_binary(backend: str) -> str:
    override = os.environ.get(f"UMA_COACH_{backend.upper()}_BIN")
    name = f"{backend}.exe" if WINDOWS else backend
    local = Path.home() / ".local/bin" / name
    path = override or (str(local) if local.is_file() else shutil.which(name))
    if not path and WINDOWS and shutil.which(backend):
        # npm installs a .cmd wrapper. cmd.exe would cut the system prompt at its first line break.
        raise LLMError(f"{backend} is only installed as a script; install its native Windows version, "
                       f"or set UMA_COACH_{backend.upper()}_BIN to an .exe")
    if not path:
        raise LLMError(f"{backend} CLI not found")
    return path


def build_command(
    backend: str, binary: str, system: str, model: str = "", session_id: str | None = None
) -> list[str]:
    if backend == "claude":
        # Not --bare: that mode never reads the OAuth login, so it only works with an API key.
        # These flags give the same isolation: no tools, MCP, skills, settings, hooks or CLAUDE.md.
        cmd = [
            binary, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
            "--setting-sources", "", "--effort", "low", "--system-prompt", system,
        ]
        if session_id:
            cmd += ["--resume", session_id]
    elif backend == "agy":
        cmd = [
            binary, "--input-format", "stream-json", "--output-format", "stream-json",
            "--disable-slash-commands", "--sandbox", "--settings", json.dumps(AGY_SETTINGS),
            # Self-contained process: faster to start, and killing it really stops the turn.
            "--no-server",
        ]
        if session_id:
            cmd += ["--conversation", session_id]
    else:
        raise ValueError(f"unknown backend: {backend}")
    return cmd + (["--model", model] if model else [])


def build_stdin(backend: str, message: str, *, system: str | None = None, image: bytes | None = None) -> str:
    """One NDJSON user message.

    agy has no system prompt flag, so pass `system` when opening a session and it leads the first
    message. claude gets it from `build_command` instead.
    """
    if backend == "agy":
        content = f"{system}\n{message}" if system else message
        return json.dumps({"event": "user", "message": {"role": "user", "content": content}}) + "\n"
    blocks: list[dict[str, Any]] = [{"type": "text", "text": message}]
    if image:
        source = {"type": "base64", "media_type": "image/png", "data": base64.b64encode(image).decode()}
        blocks.insert(0, {"type": "image", "source": source})
    return json.dumps({"type": "user", "message": {"role": "user", "content": blocks}}) + "\n"


def parse_line(backend: str, line: str) -> Iterator[Event]:
    """Translate one stdout line. Raises LLMError when the CLI reports a failure."""
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return  # both CLIs may print plain-text warnings
    if not isinstance(data, dict):
        return
    if backend == "agy":
        kind = data.get("event")
        if kind == "init" and data.get("conversation_id"):
            yield "session", data["conversation_id"]
        elif kind == "step_update":
            step = data.get("step_update") or {}
            if step.get("step_type") == "agent_response" and step.get("text_delta"):
                yield "delta", step["text_delta"]
        elif kind == "result":
            result = data.get("result") or {}
            if result.get("status") != "SUCCESS":
                reason = str(result.get("error") or result.get("status") or "failed")
                raise LLMError(f"agy: {reason.splitlines()[0]}")  # the rest can be a long model list
            yield "done", result.get("response") or ""
        return
    kind = data.get("type")
    if kind == "system" and data.get("subtype") == "init" and data.get("session_id"):
        yield "session", data["session_id"]
    elif kind == "stream_event":
        delta = (data.get("event") or {}).get("delta") or {}
        if delta.get("type") == "text_delta" and delta.get("text"):
            yield "delta", delta["text"]
    elif kind == "result":
        if data.get("is_error") or data.get("subtype") not in (None, "success"):
            raise LLMError(f"claude: {data.get('result') or data.get('subtype') or 'failed'}")
        yield "done", data.get("result") or ""


class Run:
    """One CLI invocation. Iterate it on a worker thread; `cancel()` is safe from any thread."""

    def __init__(self, backend: str, command: list[str], stdin: str, timeout_s: float = 90, grace_s: float = 1.0):
        self.backend, self.command, self.stdin = backend, command, stdin
        self.timeout_s, self.grace_s = timeout_s, grace_s
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._cancelled = False
        self._timed_out = False

    def cancel(self) -> None:
        with self._lock:
            if self._cancelled:
                return
            self._cancelled = True
            proc = self._proc
        if proc:
            self._stop(proc)

    def _stop(self, proc: subprocess.Popen[str], finished: bool = False) -> None:
        """SIGINT now, SIGKILL after the grace period, without blocking the caller.

        Windows has no SIGINT for a single process, so a turn is killed at once there. One that has
        `finished` answering still gets the grace period, to save its session.
        """
        if proc.poll() is not None:
            return
        if not WINDOWS:
            proc.send_signal(signal.SIGINT)
        elif not finished:
            proc.kill()
            return

        def kill() -> None:
            try:
                proc.wait(self.grace_s)
            except subprocess.TimeoutExpired:
                proc.kill()

        threading.Thread(target=kill, daemon=True).start()

    def _expire(self) -> None:
        self._timed_out = True
        if self._proc:
            self._stop(self._proc)

    def __iter__(self) -> Iterator[Event]:
        WORK_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as stderr:
            with self._lock:
                if self._cancelled:
                    raise Cancelled
                try:
                    proc = self._proc = subprocess.Popen(
                        self.command, cwd=WORK_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                        text=True, encoding="utf-8", errors="replace", bufsize=1,
                        creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
                except OSError as exc:
                    raise LLMError(f"cannot start {self.backend}: {exc}") from exc
            timer = threading.Timer(self.timeout_s, self._expire)
            timer.daemon = True
            timer.start()
            done = False
            try:
                try:
                    proc.stdin.write(self.stdin)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass  # it exited early; the reason is reported below
                for line in proc.stdout:
                    if self._cancelled:
                        break
                    for event in parse_line(self.backend, line):
                        done = done or event[0] == "done"
                        yield event
                    if done:
                        break
            finally:
                timer.cancel()
                self._stop(proc, finished=done)
                proc.stdout.close()
                proc.wait(self.grace_s + 5)
            if self._cancelled:
                raise Cancelled
            if self._timed_out:
                raise LLMError(f"{self.backend} timed out after {self.timeout_s:g}s")
            if not done:
                stderr.seek(0)
                detail = " ".join(stderr.read()[-400:].split()) or f"exit code {proc.returncode}"
                raise LLMError(f"{self.backend}: {detail}")


class Cooldown:
    """Skip a backend for a while after it reports a quota or rate limit."""

    def __init__(self) -> None:
        self._until: dict[str, float] = {}

    def start(self, backend: str, seconds: float = QUOTA_COOLDOWN_S) -> None:
        self._until[backend] = time.monotonic() + seconds

    def active(self, backend: str) -> bool:
        return self._until.get(backend, 0) > time.monotonic()

    def clear(self) -> None:
        self._until.clear()
