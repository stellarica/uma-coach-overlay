"""Account data, uma.moe key and runs of uma-legacy-optimizer (github.com/stellarica/uma-legacy-optimizer).

The game sends the whole roster at login. This keeps the three lists the optimizer reads, in the same
files umadump writes, and drops everything else in that packet. The optimizer itself is downloaded on
first use and runs as a separate process.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .config import Config
from .master_db import TRAINEE, MasterDB

SCRIPT = "uma_legacy_optimizer.py"
RELEASE_URL = f"https://github.com/stellarica/uma-legacy-optimizer/releases/latest/download/{SCRIPT}"
KEY_URL = "https://uma.moe/api/v3/search?search_type=inheritance&page=0&limit=1"
AGENT = "uma-coach-overlay"
FILES = {"trainees": "card_data.json", "supports": "support_card_data.json", "veterans": "trained_chara_data.json"}
UPDATE_CHECK_S = 24 * 3600
RUN_TIMEOUT_S = 180
NEED_ACCOUNT = ("Your roster is not known yet. Keep Uma Coach running, then start the game (or return to its title "
                "screen and enter again). The coach reads your trainees, veterans and supports when you log in.")

# Options the agent may set. Fixed choices are read from the optimizer's own --help, so a new
# release with new presets needs no change here.
CHOICES = ("goal", "cm-preset", "cm-style", "parent-blue", "parent-pink", "debuff-role", "debuff-focus",
           "fan-priority", "tt-slot", "tt-style")
NAMES = ("trainee", "target-ace", "co-parent")
FLAGS = ("tt-564",)


class LegacyError(RuntimeError):
    pass


def _tls() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if importlib.util.find_spec("certifi"):  # the bundled Windows Python has no certificate folder
        import certifi
        context.load_verify_locations(certifi.where())
    return context


def _get(url: str, headers: dict[str, str] | None = None) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, **(headers or {})})
    with urllib.request.urlopen(request, timeout=20, context=_tls()) as response:
        return response.read()


def _replace(path: Path, data: bytes, private: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(f"{path.name}.new")
    new.unlink(missing_ok=True)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600 if private else 0o644), "wb") as file:
        file.write(data)
    os.replace(new, path)


def _rows(value: Any, key: str) -> list[dict[str, Any]] | None:
    """The list if it really holds `key` records; an empty list is not worth replacing good data."""
    if isinstance(value, list) and value and all(isinstance(v, dict) and key in v for v in value):
        return value
    return None


class Legacy:
    def __init__(self, config: Config, db: MasterDB) -> None:
        self.config, self.db = config, db
        self.folder = config.root / "legacy"
        self._lock = threading.Lock()

    @property
    def data_dir(self) -> Path:
        return self.config.resolve(self.config.legacy_data_dir) if self.config.legacy_data_dir else self.folder

    # -- account data --------------------------------------------------------

    def capture(self, packet: dict[str, Any]) -> bool:
        """Save the roster from a login or veteran-list response. Returns whether it held one."""
        data = packet.get("data")
        if not isinstance(data, dict):
            return False
        veterans = data["trained_chara"] if "trained_chara" in data else data.get("trained_chara_array")
        found = {
            "trainees": _rows(data.get("card_list"), "card_id"),
            "supports": _rows(data.get("support_card_list"), "support_card_id"),
            "veterans": _rows(veterans, "factor_info_array"),
        }
        with self._lock:
            for kind, rows in found.items():
                if rows:
                    if kind == "supports":
                        rows = [{**row, "extra_data": self._support_level(row)} for row in rows]
                    text = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
                    _replace(self.folder / FILES[kind], text.encode())
        return any(found.values())

    def _support_level(self, row: dict[str, Any]) -> dict[str, int]:
        """The game sends only experience. umadump adds the level, and the optimizer relies on it."""
        rarity = row["support_card_id"] // 10000
        limit = {1: 20, 2: 25, 3: 30}.get(rarity, 30) + 5 * row.get("limit_break_count", 0)
        levels = self.db.rows("select max(level) from support_card_level where rarity=? and total_exp<=?",
                              rarity, row.get("exp", 0))
        level = levels[0][0] if levels and levels[0][0] else 1
        return {"level": min(level, limit), "max_level": limit}

    def _load(self, kind: str) -> list[dict[str, Any]]:
        try:
            data = json.loads((self.data_dir / FILES[kind]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return data if isinstance(data, list) else []

    def trainees(self) -> list[str]:
        """`card id name` of every owned trainee."""
        return [f"{c['card_id']} {self.db.text(TRAINEE, c['card_id'])}" for c in self._load("trainees") if "card_id" in c]

    def trainee_facts(self, card_id: int) -> str:
        """Growth bonuses and innate aptitudes, so the agent does not have to remember them."""
        growth = self.db.rows("select talent_speed,talent_stamina,talent_pow,talent_guts,talent_wiz"
                              " from card_data where id=?", card_id)
        names = ("short", "mile", "middle", "long")
        styles = ("nige", "senko", "sashi", "oikomi")
        columns = ["proper_ground_turf", "proper_ground_dirt", *(f"proper_distance_{n}" for n in names),
                   *(f"proper_running_style_{n}" for n in styles)]
        aptitude = self.db.rows(f"select {','.join(columns)} from card_rarity_data where card_id=?"
                                " order by rarity desc limit 1", card_id)
        if not growth or not aptitude:
            return ""
        labels = ("Turf", "Dirt", "Sprint", "Mile", "Medium", "Long", "Front", "Pace", "Late", "End")
        bonus = ", ".join(f"{n} +{v}%" for n, v in zip(("Speed", "Stamina", "Power", "Guts", "Wit"), growth[0]) if v)
        ranks = ", ".join(f"{n} {'?GFEDCBAS'[v] if 0 < v < 9 else '?'}" for n, v in zip(labels, aptitude[0]))
        return f"{self.db.text(TRAINEE, card_id)}: growth {bonus or 'none'}; innate aptitudes {ranks}"

    # -- uma.moe key ---------------------------------------------------------

    def _key(self) -> str:
        for folder in dict.fromkeys((self.folder, self.data_dir)):
            try:
                text = (folder / ".env").read_text(encoding="utf-8")
            except OSError:
                continue
            if match := re.search(r"^\s*UMAMOE_API_KEY\s*=\s*[\"']?([^\s\"'#]+)", text, re.MULTILINE):
                return match.group(1)
        return ""

    def save_key(self, key: str) -> str:
        """Check the key with uma.moe and keep it; an empty one removes it. Returns a message for the player."""
        key = key.strip()
        path = self.folder / ".env"
        if not key:
            path.unlink(missing_ok=True)
            return "The uma.moe key was removed."
        if not re.fullmatch(r"[\x21-\x7e]{8,512}", key) or re.search(r"[\"'#]", key):
            raise LegacyError("That does not look like an API key. Copy it again from uma.moe, without spaces.")
        note = "The uma.moe key works and is saved. New goals now include legacies you can borrow."
        try:
            _get(KEY_URL, {"X-API-Key": key, "Accept": "application/json"})
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise LegacyError("uma.moe did not accept that key. Create a new one at https://uma.moe/settings "
                                  "and paste all of it.") from None
            note = f"The key is saved, but uma.moe could not check it (HTTP {exc.code})."
        except OSError:
            note = "The key is saved, but uma.moe could not be reached to check it."
        _replace(path, f"UMAMOE_API_KEY={key}\n".encode())
        return note

    def status(self) -> dict[str, Any]:
        counts = {kind: len(self._load(kind)) for kind in FILES}
        try:
            updated = min((self.data_dir / name).stat().st_mtime for name in FILES.values())
        except OSError:
            updated = None
        return {**counts, "ready": all(counts.values()), "updated": updated, "has_key": bool(self._key()),
                "can_borrow": importlib.util.find_spec("requests") is not None}

    # -- the optimizer -------------------------------------------------------

    def script(self) -> Path:
        """Path of the optimizer: downloaded on first use, then refreshed at most once a day."""
        path = self.folder / SCRIPT
        current = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
        if current and time.time() - path.stat().st_mtime < UPDATE_CHECK_S:
            return path
        try:
            expected = _get(f"{RELEASE_URL}.sha256").decode().split()[0].lower()
            if expected != current:
                data = _get(RELEASE_URL)
                if hashlib.sha256(data).hexdigest() != expected:
                    raise LegacyError("the optimizer download did not match its checksum; try again")
                _replace(path, data, private=False)
            os.utime(path)
        except (OSError, IndexError, UnicodeDecodeError, LegacyError) as exc:
            if not current:
                raise LegacyError(f"cannot download the legacy optimizer: {exc}") from exc
        return path

    def _python(self, *args: str, timeout: float) -> tuple[int, str]:
        key = self._key()
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "NO_COLOR": "1", "COLUMNS": "200"}
        env.pop("PYTHONPATH", None)
        if key:
            env["UMAMOE_API_KEY"] = key
        try:
            done = subprocess.run(
                [sys.executable, str(self.script()), *args], cwd=self.folder, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, encoding="utf-8", errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except subprocess.TimeoutExpired:
            raise LegacyError(f"the legacy optimizer took longer than {timeout:g}s") from None
        output = done.stdout.replace(key, "[key]") if key else done.stdout
        return done.returncode, output.strip()

    def help(self) -> str:
        code, text = self._python("--help", timeout=30)
        if code:
            raise LegacyError(f"the legacy optimizer does not start: {text[-300:]}")
        return text

    def arguments(self, wanted: dict[str, Any], help_text: str) -> list[str]:
        """Turn the agent's choice into arguments. Anything unknown is dropped, never passed on."""
        choices = {name: options.split(",") for name, options in re.findall(r"--([a-z0-9-]+) \{([^}]+)\}", help_text)}
        wanted = {str(k).lstrip("-").replace("_", "-"): v for k, v in wanted.items()}
        args = []
        for name in CHOICES:
            value = str(wanted.get(name) or "")
            if value and value in choices.get(name, ()):
                args.append(f"--{name}={value}")
        if not any(a.startswith("--goal=") for a in args):
            raise LegacyError("could not tell what kind of career this is. Name the Uma and the purpose, "
                              'for example "CM24 ace: Special Week, late surger".')
        for name in NAMES:
            value = str(wanted.get(name) or "").strip()
            if value and len(value) <= 80 and value.isprintable():
                args.append(f"--{name}={value}")
        args += [f"--{name}" for name in FLAGS if wanted.get(name) is True and f"--{name}" in help_text]
        return args

    def run(self, args: list[str]) -> str:
        status = self.status()
        if not status["ready"]:
            raise LegacyError(NEED_ACCOUNT)
        source = "both" if status["has_key"] and status["can_borrow"] else "own"
        mdb = [f"--master-mdb={self.db.path}"] if self.db.path else []
        code, text = self._python("--no-update-check", f"--data-dir={self.data_dir}", *mdb, *args,
                                  f"--source={source}", "--top=3", timeout=RUN_TIMEOUT_S)
        if code or "===" not in text:
            raise LegacyError(f"the legacy optimizer found nothing: {text.splitlines()[-1] if text else 'no output'}")
        return "\n".join(line for line in text.splitlines() if not line.startswith("[Catalog]")).strip()
