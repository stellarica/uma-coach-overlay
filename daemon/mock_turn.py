#!/usr/bin/env python3
"""Post sample career packets to the daemon, so everything can be tried without the game.

    python daemon/mock_turn.py                 # a Grand Masters training turn
    python daemon/mock_turn.py event           # an event choice, then its reward preview
    python daemon/mock_turn.py --replay DIR    # packets saved with record_dir
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import msgpack

BASE_URL = "https://mock.invalid/umamusume/single_mode_venus"


def _params(**values: int) -> list[dict[str, int]]:
    ids = {"spd": 1, "sta": 2, "pow": 3, "gut": 4, "wit": 5, "energy": 10, "sp": 30}
    return [{"target_type": ids[k], "value": v} for k, v in values.items()]


def _command(cid: int, partners: list[int], hints: list[int], fail: int, **gains: int) -> dict[str, Any]:
    return {"command_type": 1, "command_id": cid, "is_enable": 1, "training_partner_array": partners,
            "tips_event_partner_array": hints, "params_inc_dec_info_array": _params(**gains), "failure_rate": fail}


def training_packet(turn: int = 48, **chara: Any) -> dict[str, Any]:
    """Shaped like SingleModeVenusExecCommandResponse; the numbers are made up."""
    cards = (30134, 20014, 20037, 30137, 30032, 20004)
    bonds = (92, 84, 61, 70, 88, 80)
    chara_info = {
        "single_mode_chara_id": 1, "start_time": "2026-12-22 12:00:00", "card_id": 105701, "scenario_id": 5,
        "speed": 820, "stamina": 610, "power": 640, "guts": 380, "wiz": 540,
        "max_speed": 1500, "max_stamina": 1400, "max_power": 1400, "max_guts": 1300, "max_wiz": 1500,
        "vital": 46, "max_vital": 108, "motivation": 4, "fans": 128000, "skill_point": 640,
        "turn": turn, "playing_state": 1, "race_program_id": 0,
        "proper_ground_turf": 7, "proper_ground_dirt": 1, "proper_distance_short": 1, "proper_distance_mile": 6,
        "proper_distance_middle": 7, "proper_distance_long": 8, "proper_running_style_nige": 1,
        "proper_running_style_senko": 3, "proper_running_style_sashi": 7, "proper_running_style_oikomi": 8,
        "skill_array": [{"skill_id": 100571, "level": 3}, {"skill_id": 200362, "level": 1}],
        "skill_tips_array": [{"group_id": 20033, "rarity": 1, "level": 3}, {"group_id": 20033, "rarity": 2, "level": 1},
                             {"group_id": 20001, "rarity": 1, "level": 2}],
        "support_card_array": [{"position": i, "support_card_id": c, "limit_break_count": 4}
                               for i, c in enumerate(cards, 1)],
        "evaluation_info_array": [{"target_id": i, "evaluation": b} for i, b in enumerate(bonds, 1)]
        + [{"target_id": 102, "evaluation": 40}],
        "training_level_info_array": [{"command_id": c, "level": 3} for c in (101, 102, 103, 105, 106)],
        "chara_effect_id_array": [7], "route_race_id_array": [],
        **chara,
    }
    commands = [
        _command(101, [2, 1, 4], [2], 14, spd=38, pow=17, sp=9, energy=-23),
        _command(105, [102], [], 12, sta=21, gut=8, sp=4, energy=-20),
        _command(102, [3, 5], [], 13, pow=27, sta=11, sp=5, energy=-21),
        _command(103, [6], [], 13, gut=19, spd=4, pow=5, sp=3, energy=-22),
        _command(106, [], [], 0, wit=12, spd=3, sp=5, energy=5),
    ]
    fragments = {101: 9, 105: 2, 102: 19, 103: 4, 106: 13}
    return {"response_code": 1, "data_headers": {"result_code": 1}, "data": {
        "chara_info": chara_info,
        "home_info": {"command_info_array": commands, "race_entry_restriction": 0, "disable_command_id_array": []},
        "unchecked_event_array": [],
        "venus_data_set": {
            "command_info_array": [{"command_type": 1, "command_id": 101, "params_inc_dec_info_array": _params(spd=6)}],
            "evaluation_info_array": [],
            "spirit_info_array": [{"spirit_num": n, "spirit_id": s, "effect_group_id": 11}
                                  for n, s in enumerate((9, 9, 10, 1, 17, 14, 13), 1)],
            "venus_chara_info_array": [{"chara_id": c, "venus_level": v} for c, v in ((9040, 1), (9041, 3), (9042, 1))],
            "venus_chara_command_info_array": [
                {"command_type": 1, "command_id": c, "spirit_id": s, "is_boost": int(c == 101)}
                for c, s in fragments.items()] + [{"command_type": 7, "command_id": 701, "spirit_id": 3, "is_boost": 0}],
            "venus_spirit_active_effect_info_array": [],
        },
    }}


def event_packet(turn: int = 48, choices: int = 2) -> dict[str, Any]:
    packet = training_packet(turn)
    packet["data"]["unchecked_event_array"] = [{
        "event_id": 1, "chara_id": 1057, "story_id": 80000001, "play_timing": 1,
        "event_contents_info": {"support_card_id": 0, "choice_array": [{"select_index": i + 1} for i in range(choices)]},
    }]
    return packet


def reward_packet() -> dict[str, Any]:
    def gain(display: int, *values: int) -> dict[str, int]:
        return {"display_id": display, **{f"effect_value_{i}": v for i, v in enumerate((*values, 0, 0, 0)[:3])}}
    return {"data": {"choice_reward_array": [
        {"select_index": 1, "gain_param_array": [gain(1, 10, 10), gain(6, 200332, 1)]},
        {"select_index": 2, "gain_param_array": [gain(1, 1, 15), gain(37, 6)]},
    ]}}


def race_packet(turn: int = 44) -> dict[str, Any]:
    packet = training_packet(turn, playing_state=2, race_program_id=76)
    packet["data"]["home_info"]["command_info_array"] = []
    return packet


SCENES = {
    "training": lambda turn: [("exec_command", training_packet(turn))],
    "event": lambda turn: [("exec_command", event_packet(turn)), ("get_choice_reward", reward_packet())],
    "race": lambda turn: [("race_entry", race_packet(turn))],
    "skills": lambda turn: [("gain_skills", training_packet(turn, skill_point=300))],
}


def post(base: str, path: str, url: str, body: bytes) -> str:
    headers = {"Content-Type": "application/octet-stream", "X-Hachimi-Request-Id": uuid.uuid4().hex,
               "X-Hachimi-Game-Url": url}
    request = urllib.request.Request(base + path, body, headers)
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read().decode()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scene", nargs="?", choices=SCENES, default="training")
    parser.add_argument("--turn", type=int, default=48)
    parser.add_argument("--daemon", default="http://127.0.0.1:4693")
    parser.add_argument("--replay", type=Path, metavar="DIR")
    args = parser.parse_args()
    if args.replay:
        packets = [(p.stem.split("_", 1)[-1].rsplit("-", 1)[-1], p.read_bytes())
                   for p in sorted(args.replay.glob("*.msgpack"))]
    else:
        packets = [(name, msgpack.packb(packet)) for name, packet in SCENES[args.scene](args.turn)]
    try:
        for name, body in packets:
            print(name, post(args.daemon, "/notify/response", f"{BASE_URL}/{name}", body))
    except OSError as exc:
        print(f"daemon not reachable at {args.daemon}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
