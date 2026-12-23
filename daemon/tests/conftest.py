import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from uma_coach.__main__ import handle_signals  # noqa: E402
from uma_coach.config import Config  # noqa: E402
from uma_coach.master_db import MasterDB  # noqa: E402

handle_signals()  # the suite may itself run as a background job

SCHEMA = """
create table text_data (id int, category int, "index" int, text text);
create table single_mode_scenario (id int, turn_set_id int);
create table single_mode_turn (turn_set_id int, turn int, year int, month int, half int);
create table single_mode_training (command_id int, base_command_id int);
create table support_card_data (id int, command_id int, support_card_type int);
create table single_mode_program (id int, race_instance_id int, need_fan_count int);
create table race_instance (id int, race_id int);
create table race (id int, grade int, course_set int);
create table race_course_set (id int, distance int, ground int);
create table single_mode_route_race (id int, turn int, condition_type int, condition_id int, condition_value_1 int);
create table skill_data (id int, rarity int, group_id int, group_rate int);
create table single_mode_skill_need_point (id int, need_skill_point int);
create table single_mode_venus_spirit_group (spirit_id int, chara_id int, spirit_effect_group_id_1 int);
create table single_mode_venus_spirit_effect (spirit_effect_group_id int, effect_value_1 int);
create table single_mode_event_choice_reward (id int, effect_value_type_0 int, effect_value_type_1 int, effect_value_type_2 int);
"""
TEXT = [
    (4, 105701, "[Clear Bliss] Mr. C.B."), (6, 9041, "Godolphin Barb"), (28, 900, "Tenno Sho (Autumn)"),
    (47, 200332, "Corner Adept ○"), (47, 200331, "Professor of Curvature"), (47, 200333, "Corner Adept ×"),
    (75, 30134, "[Radiant] Mejiro Ramonu"), (75, 20014, "[Poolside High Tides] Narita Taishin"),
    (119, 5, "Grandmasters\\nLegacies Immortal"), (142, 6, "Practice Poor"), (142, 7, "Fast Learner"),
    (181, 80000001, "Prologue"), (394, 1, "{0} <color=#FF6D26>+{1}</color>"),
    (394, 6, "hint lvl <color=#FF6D26>+{0}</color>"), (394, 37, "Become {0}"),
]


@pytest.fixture
def mdb(tmp_path: Path) -> Path:
    """A tiny master.mdb with the same tables and columns the daemon reads from the real one."""
    path = tmp_path / "master.mdb"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)

    def rows(table: str, *values: tuple) -> None:
        db.executemany(f"insert into {table} values ({','.join('?' * len(values[0]))})", values)

    rows("text_data", *[(c, c, i, t) for c, i, t in TEXT])
    rows("single_mode_scenario", (5, 5))
    rows("single_mode_turn", (5, 48, 2, 12, 2), (5, 44, 2, 10, 2), (5, 78, 4, 1, 2))
    rows("single_mode_training", (101, 101), (601, 101))
    rows("support_card_data", (30134, 106, 1), (20014, 101, 1), (30137, 0, 3))
    rows("single_mode_program", (76, 900, 20000))
    rows("race_instance", (900, 90))
    rows("race", (90, 100, 1))
    rows("race_course_set", (1, 2000, 1))
    rows("single_mode_route_race", (1, 30, 1, 76, 5), (2, 60, 1, 76, 3))
    rows("skill_data", (200331, 2, 20033, 2), (200332, 1, 20033, 1), (200333, 1, 20033, -1))
    rows("single_mode_skill_need_point", (200331, 180), (200332, 180), (200333, 100))
    rows("single_mode_venus_spirit_group", (9, 9041, 11))
    rows("single_mode_venus_spirit_effect", (11, 1))
    rows("single_mode_event_choice_reward", (1, 2, 1, 0), (6, 4, 1, 0), (37, 5, 0, 0))
    db.commit()
    db.close()
    return path


@pytest.fixture
def db(mdb: Path) -> MasterDB:
    return MasterDB(mdb)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts/a.md").write_text("Win. Target: Spd 1450, Sta 1,150")
    (tmp_path / "prompts/_system_base.md").write_text("BASE RULES")
    (tmp_path / "prompts/_goal_plan.md").write_text("PLAN RULES")
    (tmp_path / "prompts/b.txt").write_text("Second goal")
    path = tmp_path / "config.toml"
    path.write_text('backend = "agy"  # note\ndebounce_ms = 30\nplan_every_turns = 0\nactive_prompt = "prompts/a.md"\n\n[triggers]\nrace = false\n')
    from uma_coach import config as cfg
    return cfg.load(path)
