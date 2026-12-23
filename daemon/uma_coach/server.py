"""Loopback HTTP API, packet listener and SSE stream on one port."""

from __future__ import annotations

import json
import os
import queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import __version__, prompts, screenshot
from .coach import Coach, log, sse_frame
from .config import ConfigError
from .legacy import LegacyError

MAX_BODY = 32 * 1024 * 1024
KEEPALIVE_S = 10


class BadRequest(ValueError):
    pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let a second daemon share the port instead of failing.
    allow_reuse_address = os.name != "nt"

    def __init__(self, address: tuple[str, int], coach: Coach) -> None:
        self.coach = coach
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    server: Server

    def log_message(self, *args: Any) -> None:
        pass

    def _trusted(self) -> bool:
        """Keep web pages out. The packet contract has no token, so instead refuse anything a
        browser sends (Origin / Sec-Fetch-Site) and any non-loopback Host (DNS rebinding)."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        browser = self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site")
        return host in ("127.0.0.1", "localhost", "::1") and not browser

    def _reply(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            self.close_connection = True
            raise BadRequest("bad Content-Length")
        return self.rfile.read(length)

    def _json(self) -> dict[str, Any]:
        try:
            data = json.loads(self._body() or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise BadRequest(f"invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise BadRequest("expected a JSON object")
        return data

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch({"/health": self._health, "/state": self._state, "/events": self._events})

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch({
            "/notify/request": self._notify_request, "/notify/response": self._notify_response,
            "/prompt": self._prompt, "/ask": self._ask, "/config": self._config,
            "/refresh": self._refresh, "/plan": self._plan, "/ui": self._ui, "/screenshot": self._screenshot,
            "/goal": self._goal, "/legacy": self._legacy,
        })

    def _dispatch(self, routes: dict[str, Any]) -> None:
        try:
            if not self._trusted():
                self.close_connection = True
                return self._reply(403, {"error": "forbidden"})
            handler = routes.get(self.path.split("?")[0])
            if handler is None:
                self.close_connection = True
                return self._reply(404, {"error": "not found"})
            handler()
        except (BadRequest, ConfigError, screenshot.ScreenshotError, LegacyError, FileNotFoundError) as exc:
            self._reply(400, {"error": str(exc)})
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as exc:
            log(f"{self.path}: {exc!r}")
            self._reply(500, {"error": "internal error, see the daemon log"})

    # -- routes ------------------------------------------------------------

    def _health(self) -> None:
        self._reply(200, {"ok": True, "service": "uma-coach", "version": __version__})

    def _state(self) -> None:
        self._reply(200, self.server.coach.state())

    def _notify_request(self) -> None:
        # Accepted for contract compatibility, then dropped: request bodies carry login
        # credentials and nothing in them is missing from the responses.
        self._body()
        self._reply(200, {"ok": True})

    def _notify_response(self) -> None:
        kind = self.server.coach.ingest_response(self.headers.get("X-Hachimi-Game-Url") or "", self._body())
        self._reply(200, {"ok": True, "decision": kind})

    def _prompt(self) -> None:
        data = self._json()
        preset, text = data.get("preset"), data.get("text")
        if not isinstance(preset if preset is not None else text, str):
            raise BadRequest("send preset or text")
        self.server.coach.set_prompt(preset=preset, text=text, run=bool(data.get("run")))
        self._reply(200, {"ok": True, "presets": prompts.list_presets(self.server.coach.config.prompts_dir)})

    def _ask(self) -> None:
        question = self._json().get("question")
        if not isinstance(question, str) or not question.strip():
            raise BadRequest("question is empty")
        self.server.coach.ask(question.strip()[:2000])
        self._reply(202, {"ok": True})

    def _config(self) -> None:
        data = self._json()
        allowed = {"backend", "model", "agy_model", "claude_model", "auto_trigger", "reset_session"}
        if unknown := set(data) - allowed:
            raise BadRequest(f"not configurable at runtime: {', '.join(sorted(unknown))}")
        self.server.coach.configure(data)
        self._reply(200, {"ok": True})

    def _refresh(self) -> None:
        self._body()
        if not self.server.coach.refresh():
            raise BadRequest("no career state yet")
        self._reply(202, {"ok": True})

    def _plan(self) -> None:
        self._body()
        if not self.server.coach.refresh_plan():
            raise BadRequest("no career state yet")
        self._reply(202, {"ok": True})

    def _goal(self) -> None:
        objective = self._json().get("objective")
        if not isinstance(objective, str) or not objective.strip():
            raise BadRequest("say what the next career should achieve")
        self.server.coach.build_goal(objective.strip()[:1000])
        self._reply(202, {"ok": True})

    def _legacy(self) -> None:
        key = self._json().get("key")
        if not isinstance(key, str):
            raise BadRequest('expected {"key": "..."}; an empty key removes it')
        self._reply(200, {"ok": True, "note": self.server.coach.save_key(key)})

    def _ui(self) -> None:
        data = self._json()
        if len(data) != 1:
            raise BadRequest('expected e.g. {"toggle": "feed"}')
        try:
            self.server.coach.ui(*next(iter(data.items())))
        except (ValueError, TypeError) as exc:
            raise BadRequest(str(exc)) from exc
        self._reply(200, {"ok": True})

    def _screenshot(self) -> None:
        question = self._json().get("question") or ""
        self.server.coach.screenshot(screenshot.capture_game(), str(question)[:2000])
        self._reply(202, {"ok": True})

    def _events(self) -> None:
        coach = self.server.coach
        q = coach.hub.subscribe()
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(sse_frame("snapshot", coach.state()))
            while True:
                try:
                    frame = sse_frame(*q.get(timeout=KEEPALIVE_S))
                except queue.Empty:
                    frame = b": keepalive\n\n"
                self.wfile.write(frame)
        except OSError:
            pass
        finally:
            coach.hub.unsubscribe(q)
