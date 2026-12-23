"""config.toml loading and in-place updates."""

from __future__ import annotations

import dataclasses
import ipaddress
import json
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKENDS = ("agy", "claude")
TRIGGERS = ("training", "event", "race", "skills")


class ConfigError(ValueError):
    pass


@dataclasses.dataclass
class Config:
    path: Path | None = None
    backend: str = "agy"
    agy_model: str = ""
    claude_model: str = ""
    fallback: bool = True
    auto_trigger: bool = True
    debounce_ms: int = 500
    turn_timeout_s: float = 90
    recheck_s: float = 5
    plan_every_turns: int = 6
    listen_host: str = "127.0.0.1"
    listen_port: int = 4693
    active_prompt: str = ""
    master_mdb: str = ""
    record_dir: str = ""
    legacy_data_dir: str = ""
    triggers: dict[str, bool] = dataclasses.field(default_factory=lambda: dict.fromkeys(TRIGGERS, True))

    @property
    def root(self) -> Path:
        return self.path.parent if self.path else ROOT

    @property
    def prompts_dir(self) -> Path:
        return self.root / "prompts"

    def resolve(self, value: str) -> Path:
        return self.root / Path(value).expanduser()

    def model_for(self, backend: str) -> str:
        return self.agy_model if backend == "agy" else self.claude_model

    def update(self, changes: dict[str, Any]) -> None:
        """Validate and apply top-level settings, then write them back to config.toml."""
        merged = _validated(dict(changes))
        for key, value in merged.items():
            setattr(self, key, value)
        if self.path and self.path.is_file():
            text = self.path.read_text(encoding="utf-8")
            for key, value in merged.items():
                text = _replace_key(text, key, value)
            self.path.write_text(text, encoding="utf-8")


def _validated(data: dict[str, Any]) -> dict[str, Any]:
    types = {f.name: type(f.default) for f in dataclasses.fields(Config) if f.name not in ("path", "triggers")}
    for key, value in data.items():
        want = types.get(key)
        if want is None:
            raise ConfigError(f"unknown setting: {key}")
        ok = isinstance(value, want) and not (want is int and isinstance(value, bool))
        if want is float:
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not ok:
            raise ConfigError(f"{key} must be {want.__name__}")
    if data.get("backend", "agy") not in BACKENDS:
        raise ConfigError(f"backend must be one of {BACKENDS}")
    try:
        loopback = ipaddress.ip_address(data.get("listen_host", "127.0.0.1")).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ConfigError("listen_host must be a loopback address: packets contain account data")
    return data


def _replace_key(text: str, key: str, value: Any) -> str:
    """Replace a top-level `key = value`, keeping any trailing comment."""
    head, sep, tables = text.partition("\n[")
    line = f"{key} = {json.dumps(value, ensure_ascii=False)}"
    pattern = rf'^{re.escape(key)}\s*=\s*(?:"(?:[^"\\]|\\.)*"|[^#\n]*?)(?=\s*(?:#|$))'
    head, count = re.subn(pattern, lambda _: line, head, count=1, flags=re.MULTILINE)
    if not count:
        head = f"{head.rstrip()}\n{line}\n"
    return head + sep + tables


def load(path: Path | None = None) -> Config:
    path = path or ROOT / "config.toml"
    example = path.parent / "config.example.toml"
    if not path.is_file() and example.is_file():
        shutil.copyfile(example, path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    triggers = data.pop("triggers", {})
    config = Config(path=path, **_validated(data))
    config.triggers.update({k: bool(v) for k, v in triggers.items() if k in TRIGGERS})
    return config
