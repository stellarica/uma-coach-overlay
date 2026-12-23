import json
from pathlib import Path

import mock_turn
import msgpack
import pytest
from uma_coach import state_extractor as se
from uma_coach.master_db import MasterDB, find_master_mdb, steam_libraries


def feed(career, name, packet):
    return career.ingest(f"https://h/single_mode_venus/{name}", se.decode(msgpack.packb(packet)))


@pytest.fixture
def career(db):
    return se.CareerState(db)


def test_training_turn(career):
    assert feed(career, "exec_command", mock_turn.training_packet()) == "training"
    snap = career.snapshot()
    assert (snap["trainee"], snap["turn"], snap["max_turn"]) == ("[Clear Bliss] Mr. C.B.", 48, 78)
    assert (snap["date"], snap["mood"], snap["energy"]) == ("Classic Late Dec", "Good", 46)
    assert snap["scenario"] == "Grandmasters Legacies Immortal"
    assert snap["stats"] == {"spd": 820, "sta": 610, "pow": 640, "gut": 380, "wit": 540}
    assert snap["aptitudes"]["style"]["end"] == "S"
    assert snap["statuses"] == ["Fast Learner"]
    speed = snap["trainings"][0]
    assert speed["gains"]["spd"] == 44, "base 38 + scenario 6"
    assert speed["gains"]["energy"] == -23
    assert speed["rainbows"] == 1
    assert speed["partners"][:2] == ["Narita Taishin 84 rainbow !", "Mejiro Ramonu 92"]
    assert speed["fragment"] == "blue Speed x2"


def test_snapshot_is_compact_and_deterministic(career, db):
    feed(career, "exec_command", mock_turn.training_packet())
    other = se.CareerState(db)
    feed(other, "exec_command", mock_turn.training_packet())
    assert se.fingerprint(career.snapshot()) == se.fingerprint(other.snapshot())
    assert len(json.dumps(career.snapshot()).encode()) < 3072


def test_goddess_state_and_alert(career):
    feed(career, "exec_command", mock_turn.training_packet())
    snap = career.snapshot()
    state = snap["scenario_state"]
    assert state["fragments_until_wisdom"] == 1
    assert state["goddess_levels"] == {"red": 1, "blue": 3, "yellow": 1}
    assert any("completes a Wisdom" in a for a in se.local_alerts(snap))


def test_skill_costs_include_missing_lower_tier_and_discounts(career):
    feed(career, "exec_command", mock_turn.training_packet())
    skills = {s["skill"]: s for s in career.snapshot()["skills_buyable"]}
    # Fast Learner adds 10% to both the level 3 (30%) and level 1 (10%) hints.
    assert skills["Corner Adept ○"]["cost"] == 108
    assert skills["Professor of Curvature"]["cost"] == 108 + 144
    assert skills["Professor of Curvature"]["gold"]
    assert "Corner Adept ×" not in skills


def test_event_choices_then_rewards(career):
    assert feed(career, "exec_command", mock_turn.event_packet()) == "event"
    assert career.snapshot()["event"]["choices"] == [{"option": 1}, {"option": 2}]
    assert feed(career, "get_choice_reward", mock_turn.reward_packet()) == "event"
    event = career.snapshot()["event"]
    assert event["name"] == "Prologue"
    assert event["choices"][0]["effects"] == ["Energy +10", "Corner Adept ○ hint lvl +1"]
    assert event["choices"][1]["effects"] == ["Speed +15", "Become Practice Poor"]


def test_choice_queued_behind_a_story_scene_is_found(career):
    packet = mock_turn.event_packet()
    scene = mock_turn.event_packet(choices=1)["data"]["unchecked_event_array"]
    packet["data"]["unchecked_event_array"] = scene + packet["data"]["unchecked_event_array"]
    assert feed(career, "exec_command", packet) == "event"
    assert career.snapshot()["screen"] == "event"


def test_rewards_pair_by_position_not_outcome(career):
    packet = mock_turn.event_packet()
    for choice in packet["data"]["unchecked_event_array"][0]["event_contents_info"]["choice_array"]:
        choice["select_index"] = 1  # both options rolled their first outcome
    feed(career, "exec_command", packet)
    feed(career, "get_choice_reward", mock_turn.reward_packet())
    choices = career.snapshot()["event"]["choices"]
    assert choices[0]["effects"][0] == "Energy +10" and choices[1]["effects"][0] == "Speed +15"
    rewards = mock_turn.reward_packet()
    rewards["data"]["choice_reward_array"].pop()
    feed(career, "get_choice_reward", rewards)
    assert career.snapshot()["event"]["choices"] == [{"option": 1}, {"option": 2}], "unknown pairing shows nothing"


def test_other_screens(career):
    assert feed(career, "exec_command", mock_turn.event_packet(choices=1)) == "", "nothing to decide"
    assert feed(career, "race_entry", mock_turn.race_packet()) == "race"
    assert career.snapshot()["race"]["name"] == "Tenno Sho (Autumn)"
    assert feed(career, "race_start", mock_turn.race_packet()) == ""
    assert feed(career, "gain_skills", mock_turn.training_packet()) == "skills"


def test_next_goal_skips_past_goals(career):
    feed(career, "exec_command", mock_turn.training_packet(route_race_id_array=[2, 1]))
    assert career.snapshot()["next_goal"] == {"turn": 60, "race": "Tenno Sho (Autumn)", "finish_at_least": 3}


def test_irrelevant_and_broken_packets(career):
    assert se.decode(b"\xc1 not msgpack") is None
    assert se.decode(msgpack.packb([1, 2])) is None
    assert career.ingest("x/load", {"data": None}) == ""
    assert career.ingest("x/item_list", {"data": {"items": []}}) == ""
    assert career.snapshot() == {}


def test_works_without_master_mdb():
    career = se.CareerState(MasterDB(None))
    assert feed(career, "exec_command", mock_turn.training_packet()) == "training"
    snap = career.snapshot()
    assert snap["trainee"] == "#105701" and snap["trainings"][0]["action"] == "Train Speed"
    assert feed(career, "get_choice_reward", mock_turn.reward_packet()) == ""


def test_find_master_mdb(tmp_path):
    assert find_master_mdb(home=tmp_path) is None
    assert find_master_mdb(str(tmp_path / "missing")) is None
    game = "UmamusumePrettyDerby"
    path = tmp_path / f".local/share/Steam/steamapps/common/{game}/{game}_Data/Persistent/master/master.mdb"
    path.parent.mkdir(parents=True)
    path.touch()
    assert find_master_mdb(home=tmp_path) == path


def test_steam_libraries_on_other_drives(tmp_path):
    assert steam_libraries(tmp_path) == [tmp_path]
    (tmp_path / "steamapps").mkdir()
    (tmp_path / "steamapps/libraryfolders.vdf").write_text(
        '"libraryfolders"\n{\n\t"1"\n\t{\n\t\t"path"\t\t"D:\\\\Games\\\\Steam"\n\t}\n}\n')
    assert steam_libraries(tmp_path)[1:] == [Path("D:\\Games\\Steam")]


@pytest.mark.skipif(find_master_mdb() is None, reason="game not installed")
def test_against_installed_game():
    career = se.CareerState(MasterDB(find_master_mdb()))
    feed(career, "exec_command", mock_turn.training_packet())
    text = json.dumps(career.snapshot(), ensure_ascii=False)
    assert "Mr. C.B." in text and "#" not in text
    assert 1000 < len(text.encode()) < 3072
