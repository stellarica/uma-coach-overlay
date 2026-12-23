"""Read-only name and rule lookups from the game's master.mdb."""

from __future__ import annotations

import os
import re
import sqlite3
from functools import lru_cache
from pathlib import Path
from typing import Any

# text_data categories, checked against the Global client's master.mdb
TRAINEE, CHARA, RACE, SKILL, SUPPORT, SCENARIO, STATUS, EVENT, REWARD = 4, 6, 28, 47, 75, 119, 142, 181, 394

_STEAM = (".local/share/Steam", ".steam/steam", ".var/app/com.valvesoftware.Steam/.local/share/Steam")
_GAMES = ("UmamusumePrettyDerby", "UmamusumePrettyDerby_Jpn")


def steam_libraries(steam: Path) -> list[Path]:
    """The Steam folder itself plus the libraries added on other drives."""
    try:
        text = (steam / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    return [steam, *(Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', text))]


def _windows_steam() -> Path:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except OSError:
        return Path("C:/Program Files (x86)/Steam")


def game_folders(home: Path | None = None) -> list[Path]:
    """Installed copies of the game in the Steam libraries."""
    libraries = steam_libraries(_windows_steam()) if os.name == "nt" and home is None else []
    libraries += [(home or Path.home()) / steam for steam in _STEAM]
    found: dict[Path, Path] = {}  # by real path: ~/.steam/steam is usually a link
    for game in _GAMES:
        for library in libraries:
            folder = library / "steamapps/common" / game
            if folder.is_dir():
                found.setdefault(folder.resolve(), folder)
    return list(found.values())


def find_master_mdb(override: str = "", home: Path | None = None) -> Path | None:
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() else None
    candidates = [folder / f"{folder.name}_Data/Persistent/master/master.mdb" for folder in game_folders(home)]
    home = home or Path.home()
    candidates += sorted((home / "AppData/LocalLow/Cygames").glob("*/master/master.mdb"))
    for steam in _STEAM:
        candidates += sorted((home / steam / "steamapps/compatdata").glob(
            "*/pfx/drive_c/users/steamuser/AppData/LocalLow/Cygames/*/master/master.mdb"))
    return next((p for p in candidates if p.is_file()), None)


class MasterDB:
    """Every lookup degrades to an ID-based placeholder when the database is missing."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._db: sqlite3.Connection | None = None
        if path:
            # mode=ro without immutable: the game may replace the file during an update.
            self._db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
        self.rows = lru_cache(maxsize=4096)(self._rows)

    def _rows(self, sql: str, *args: Any) -> list[tuple]:
        if self._db is None:
            return []
        try:
            return self._db.execute(sql, args).fetchall()
        except sqlite3.Error:
            return []

    def _one(self, sql: str, *args: Any) -> tuple | None:
        rows = self.rows(sql, *args)
        return rows[0] if rows else None

    def text(self, category: int, index: int, fallback: str = "") -> str:
        row = self._one('select text from text_data where category=? and "index"=?', category, index)
        if not row:
            return fallback or f"#{index}"
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", row[0]).replace("\\n", " ")).strip()

    def turn(self, scenario: int, turn: int) -> dict[str, int]:
        rows = self.rows(
            "select t.turn,t.year,t.month,t.half from single_mode_turn t join single_mode_scenario s"
            " on s.turn_set_id=t.turn_set_id where s.id=? order by t.turn", scenario)
        found = next((r for r in rows if r[0] == turn), None)
        out = {"max": rows[-1][0]} if rows else {}
        return {**out, "year": found[1], "month": found[2], "half": found[3]} if found else out

    def base_command(self, command_id: int) -> int:
        """Summer camp facilities (601-605) map onto the normal five."""
        row = self._one("select base_command_id from single_mode_training where command_id=?", command_id)
        return row[0] if row else {601: 101, 602: 105, 603: 102, 604: 103, 605: 106}.get(command_id, command_id)

    def support(self, card_id: int) -> tuple[int, int]:
        """(facility command id, support card type)."""
        return self._one("select command_id,support_card_type from support_card_data where id=?", card_id) or (0, 0)

    def race(self, program_id: int) -> dict[str, Any] | None:
        row = self._one(
            "select p.race_instance_id,r.grade,c.distance,c.ground,p.need_fan_count from single_mode_program p"
            " join race_instance i on i.id=p.race_instance_id join race r on r.id=i.race_id"
            " join race_course_set c on c.id=r.course_set where p.id=?", program_id)
        if not row:
            return None
        grade = {100: "G1", 200: "G2", 300: "G3", 400: "OP", 700: "Pre-OP"}.get(row[1], "")
        out = {"name": self.text(RACE, row[0]), "distance": row[2], "surface": "Turf" if row[3] == 1 else "Dirt"}
        if grade:
            out["grade"] = grade
        if row[4]:
            out["fans_needed"] = row[4]
        return out

    def goals(self, route_race_ids: tuple[int, ...]) -> list[tuple[int, int, int, int]]:
        """(turn, condition type, condition id, condition value) in turn order."""
        rows = [self._one("select turn,condition_type,condition_id,condition_value_1"
                          " from single_mode_route_race where id=?", i) for i in route_race_ids]
        return sorted(r for r in rows if r)

    def skill_group(self, group_id: int) -> list[tuple[int, int, int, int]]:
        """(skill id, rarity, rate, base cost) for the buyable tiers of a group, cheapest tier first."""
        return self.rows(
            "select s.id,s.rarity,s.group_rate,n.need_skill_point from skill_data s"
            " join single_mode_skill_need_point n on n.id=s.id"
            " where s.group_id=? and s.group_rate>0 order by s.group_rate", group_id)

    def fragment(self, spirit_id: int) -> tuple[int, int]:
        """(goddess chara id, stat parameter type) of a Grand Masters fragment."""
        row = self._one("select g.chara_id,e.effect_value_1 from single_mode_venus_spirit_group g"
                        " join single_mode_venus_spirit_effect e on e.spirit_effect_group_id=g.spirit_effect_group_id_1"
                        " where g.spirit_id=?", spirit_id)
        # IDs run in blocks of eight per goddess, including ones absent from the table.
        return row or (9040 + max(spirit_id - 1, 0) // 8, 0)

    def reward_value_types(self, display_id: int) -> tuple[int, int, int]:
        return self._one("select effect_value_type_0,effect_value_type_1,effect_value_type_2"
                         " from single_mode_event_choice_reward where id=?", display_id) or (0, 0, 0)
