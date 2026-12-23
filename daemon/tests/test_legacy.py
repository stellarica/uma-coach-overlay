import hashlib
import json
import sqlite3
import sys
import urllib.error

import msgpack
import pytest
from uma_coach import goal_builder, legacy, llm, prompts
from uma_coach.coach import Coach
from uma_coach.master_db import MasterDB

from .test_coach import FakeCLI, wait

# Stands in for the real script: same option syntax, echoes how it was called.
OPTIMIZER = '''
import os, sys
if "--help" in sys.argv:
    print("  --goal {fan,tt,cm,debuff,parent}  mode\\n  --cm-preset {cm23,cm24}\\n  --cm-style {front,pace,late,end}\\n  --tt-564")
else:
    print("[Catalog] /home/someone/master.mdb")
    print("=== RESULTS ===\\n#12 Nice Nature", *sys.argv[1:], os.environ.get("UMAMOE_API_KEY"))
'''
LOGIN = {"data": {
    "user_info": {"viewer_id": 1, "secret": "PRIVATE"},
    "card_list": [{"card_id": 105701, "rarity": 3, "talent_level": 5}],
    "support_card_list": [{"support_card_id": 30134, "exp": 100, "limit_break_count": 4},
                          {"support_card_id": 20014, "exp": 0, "limit_break_count": 0}],
    "trained_chara": [{"trained_chara_id": 12, "card_id": 105701, "factor_info_array": []}],
}}
GOAL = """```markdown
## Build Goal: test
## Before the career
Pick #12 Nice Nature.
## Stat targets
Set `stat_targets` in JSON to: `{"spd": 1100, "sta": 1000, "pow": 900, "gut": 600, "wit": 800}`.
```"""


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setattr(llm, "find_binary", lambda backend: backend)
    return FakeCLI()


@pytest.fixture
def web(monkeypatch):
    """Serves the optimizer and accepts the key 'good-key-123'."""
    pages = {legacy.RELEASE_URL: OPTIMIZER.encode(),
             f"{legacy.RELEASE_URL}.sha256": f"{hashlib.sha256(OPTIMIZER.encode()).hexdigest()}  x.py\n".encode()}

    def get(url, headers=None):
        if url == legacy.KEY_URL:
            if headers["X-API-Key"] != "good-key-123":
                raise urllib.error.HTTPError(url, 401, "no", None, None)
            return b"{}"
        if url not in pages:
            raise OSError("offline")
        return pages[url]

    monkeypatch.setattr(legacy, "_get", get)
    return pages


@pytest.fixture
def coach(config, mdb, cli, web):
    with sqlite3.connect(mdb) as db:
        db.execute("create table support_card_level (rarity, level, total_exp)")
        db.executemany("insert into support_card_level values (?,?,?)", [(3, 1, 0), (3, 9, 100), (3, 10, 101), (2, 1, 0)])
    (config.prompts_dir / "_goal_builder.md").write_text("WRITE A GOAL")
    coach = Coach(config, MasterDB(mdb), cli)
    yield coach
    coach.close()


def login(coach, packet=LOGIN, url="https://h/umamusume/load/index"):
    return coach.ingest_response(url, msgpack.packb(packet))


def test_login_writes_only_the_three_umadump_files(coach, config, tmp_path):
    config.record_dir = "records"
    q = coach.hub.subscribe()
    assert login(coach) == ""
    folder = tmp_path / "legacy"
    assert sorted(p.name for p in folder.iterdir()) == sorted(legacy.FILES.values())
    assert "PRIVATE" not in "".join(p.read_text() for p in folder.iterdir())
    assert not (tmp_path / "records").exists(), "account data must not be recorded"
    supports = json.loads((folder / "support_card_data.json").read_text())
    assert [s["extra_data"] for s in supports] == [{"level": 9, "max_level": 50}, {"level": 1, "max_level": 25}]
    event, state = q.get_nowait()
    assert event == "legacy_update" and state["ready"] and state["supports"] == 2
    # The game refreshes veterans on their own; an empty or partial answer never wipes the files.
    login(coach, {"data": {"trained_chara_array": LOGIN["data"]["trained_chara"] * 2}}, "https://h/trained_chara/load")
    login(coach, {"data": {"trained_chara_array": [], "card_list": []}})
    assert (coach.legacy.status()["veterans"], coach.legacy.status()["trainees"]) == (2, 1)


def test_key_is_checked_stored_and_never_shown(coach, tmp_path):
    with pytest.raises(legacy.LegacyError, match="did not accept"):
        coach.save_key("wrong-key-123")
    for bad in ("short", "two words here", 'quote"d-key-123'):
        with pytest.raises(legacy.LegacyError, match="does not look like"):
            coach.save_key(bad)
    assert not coach.legacy.status()["has_key"]
    assert "works" in coach.save_key(" good-key-123 ")
    file = tmp_path / "legacy/.env"
    assert file.read_text() == "UMAMOE_API_KEY=good-key-123\n"
    if sys.platform != "win32":
        assert file.stat().st_mode & 0o077 == 0
    assert "good-key-123" not in json.dumps(coach.state())
    login(coach)
    assert "good-key-123" not in coach.legacy.run(["--goal=cm"])
    coach.save_key("")
    assert not file.exists()


def test_objective_becomes_the_selected_goal(coach, cli, config, web):
    login(coach)
    coach.save_key("good-key-123")
    replies = iter([['Sure: {"goal": "cm", "cm_preset": "cm24", "cm-style": "sideways", "trainee": "105701", "update": true}'],
                    [GOAL]])

    class Plan(dict):
        def get(self, backend, default=None):
            return next(replies, default)

    cli.plan = Plan()
    coach.build_goal("CM24 ace: Mr. C.B.!")
    with pytest.raises(legacy.LegacyError, match="already"):
        coach.build_goal("again")
    wait(lambda: not coach.state()["legacy"]["build"]["busy"], 15)
    state = coach.state()
    assert state["legacy"]["build"]["error"] == ""
    assert state["config"]["active_prompt"] == "my_cm24_ace_mr_c_b.md"
    text = (config.prompts_dir / "my_cm24_ace_mr_c_b.md").read_text()
    assert text.startswith("## Build Goal: test") and "```" not in text
    assert state["targets"]["spd"] == 1100
    assert "Pick #12 Nice Nature." in state["feed"][-1]["text"]
    query, writer = cli.calls[0][2], cli.calls[1][2]
    assert "105701" in query and "CM24 ace" in query
    assert "--goal=cm --cm-preset=cm24 --trainee=105701" in writer and "#12 Nice Nature" in writer
    assert "sideways" not in writer and "update" not in writer.replace("--no-update-check", "")
    assert "good-key-123" not in query + writer and "/home/someone" not in writer
    assert "--source=both" in writer or not state["legacy"]["can_borrow"]


@pytest.mark.parametrize("reply, reason", [
    (["no idea"], "did not choose"), (['{"goal": "win"}'], "Name the Uma"), (['{"goal": "cm"}'], "incomplete")])
def test_failures_are_explained_and_save_nothing(coach, cli, config, reply, reason):
    login(coach)
    cli.plan = {"agy": reply, "claude": reply}
    coach.build_goal("x")
    wait(lambda: not coach.state()["legacy"]["build"]["busy"], 15)
    assert reason in coach.state()["legacy"]["build"]["error"] and reason in coach.state()["feed"][-1]["text"]
    assert not list(config.prompts_dir.glob("my_*"))


def test_missing_roster_gives_instructions(coach, cli):
    coach.build_goal("x")
    wait(lambda: not coach.state()["legacy"]["build"]["busy"])
    assert "start the game" in coach.state()["feed"][-1]["text"] and not cli.calls


def test_download_is_verified_and_an_old_copy_survives(coach, web):
    path = coach.legacy.script()
    assert path.read_text() == OPTIMIZER
    web[legacy.RELEASE_URL] = b"tampered"
    web[f"{legacy.RELEASE_URL}.sha256"] = b"0" * 64
    import os
    os.utime(path, (0, 0))
    assert coach.legacy.script().read_text() == OPTIMIZER
    path.unlink()
    with pytest.raises(legacy.LegacyError, match="checksum"):
        coach.legacy.script()


def test_goal_files_are_never_overwritten(tmp_path):
    names = [goal_builder._save(tmp_path, o, "x") for o in ("CM24: ../Ace", "CM24: ../Ace", "日本")]
    assert names == ["my_cm24_ace.md", "my_cm24_ace_2.md", "my_goal.md"]
    assert prompts.list_presets(tmp_path) == sorted(names)
