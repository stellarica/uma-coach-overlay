"""Turn raw career packets into a compact, deterministic snapshot.

Field names come from the Global client's own type metadata (SingleModeChara,
SingleModeHomeInfo, SingleModeVenusDataSet, ...).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import msgpack

from . import master_db as m
from .master_db import MasterDB

PARAMS = {1: "spd", 2: "sta", 3: "pow", 4: "gut", 5: "wit", 10: "energy", 20: "mood", 30: "sp"}
PARAM_NAMES = {1: "Speed", 2: "Stamina", 3: "Power", 4: "Guts", 5: "Wit", 10: "Energy", 20: "Mood", 30: "Skill Pts"}
STATS = (("spd", "speed"), ("sta", "stamina"), ("pow", "power"), ("gut", "guts"), ("wit", "wiz"))
MOODS = {1: "Awful", 2: "Bad", 3: "Normal", 4: "Good", 5: "Great"}
GRADES = dict(enumerate("GFEDCBAS", 1))
FACILITIES = {101: "Speed", 105: "Stamina", 102: "Power", 103: "Guts", 106: "Wit"}
YEARS = {1: "Junior", 2: "Classic", 3: "Senior", 4: "Finale"}
GODDESSES = {9040: "red (Darley Arabian)", 9041: "blue (Godolphin Barb)", 9042: "yellow (Byerley Turk)"}
NPCS = {102: "Director Akikawa", 103: "Etsuko Otonashi"}
APTITUDES = {
    "surface": {"turf": "proper_ground_turf", "dirt": "proper_ground_dirt"},
    "distance": {"sprint": "proper_distance_short", "mile": "proper_distance_mile",
                 "medium": "proper_distance_middle", "long": "proper_distance_long"},
    "style": {"front": "proper_running_style_nige", "pace": "proper_running_style_senko",
              "late": "proper_running_style_sashi", "end": "proper_running_style_oikomi"},
}
HINT_DISCOUNT = {0: 0, 1: 10, 2: 20, 3: 30, 4: 35, 5: 40}
FAST_LEARNER = 7
RAINBOW_BOND = 80
TURN_START, RACE_STATE, FACTOR_SELECT = 1, 2, 11
FRAGMENT_SLOTS = 8
DATA_SETS = ("venus_data_set", "ura_data_set", "team_data_set", "free_data_set", "live_data_set")
MAX_SKILLS = 16


def decode(body: bytes) -> dict[str, Any] | None:
    try:
        obj = msgpack.unpackb(body, raw=False, strict_map_key=False, unicode_errors="replace")
    except (ValueError, msgpack.UnpackException):
        return None
    return obj if isinstance(obj, dict) else None


def _items(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _gains(*sources: Any) -> dict[str, int]:
    """Sum base and scenario bonuses; the game sends them in separate arrays."""
    total: dict[str, int] = {}
    for source in sources:
        for p in _items(source):
            name = PARAMS.get(p.get("target_type", 0))
            if name:
                total[name] = total.get(name, 0) + p.get("value", 0)
    return {k: v for k, v in total.items() if v}


def _choice_array(event: dict[str, Any]) -> list[dict[str, Any]]:
    return _items((event.get("event_contents_info") or {}).get("choice_array"))


class CareerState:
    """Merges partial responses of one career and renders snapshots from them."""

    def __init__(self, db: MasterDB) -> None:
        self.db = db
        self.reset()

    def reset(self) -> None:
        self.chara: dict[str, Any] = {}
        self.home: dict[str, Any] = {}
        self.scenario: dict[str, Any] = {}
        self.event: dict[str, Any] | None = None
        self.rewards: list[dict[str, Any]] = []
        self.kind = ""

    @property
    def career_key(self) -> tuple[Any, Any] | None:
        return (self.chara.get("single_mode_chara_id"), self.chara.get("start_time")) if self.chara else None

    def ingest(self, url: str, packet: dict[str, Any]) -> str:
        """Merge one response. Returns the decision kind it opens, or "" if there is none."""
        data = packet.get("data")
        if not isinstance(data, dict):
            return ""
        rewards = data.get("choice_reward_array")
        if rewards is not None and "chara_info" not in data:
            self.rewards = _items(rewards)
            if self._choices():
                self.kind = "event"
                return "event"
            return ""
        chara = data.get("chara_info")
        if not isinstance(chara, dict) or "turn" not in chara:
            return ""

        if self.chara and self.career_key != (chara.get("single_mode_chara_id"), chara.get("start_time")):
            self.reset()
        self.chara = chara
        if isinstance(data.get("home_info"), dict):
            self.home = data["home_info"]
        for name in DATA_SETS:
            if isinstance(data.get(name), dict):
                self.scenario = {"_name": name, **data[name]}
        if "unchecked_event_array" in data:
            events = _items(data["unchecked_event_array"])
            # Story scenes without a choice can be queued ahead of the event that has one.
            self.event = next((e for e in events if len(_choice_array(e)) > 1), events[0] if events else None)
            self.rewards = []

        endpoint = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        self.kind = self._classify(endpoint)
        return self.kind

    def _classify(self, endpoint: str) -> str:
        if endpoint in ("race_start", "race_end", "finish"):
            return ""
        if self.event is not None:
            return "event" if self._choices() else ""
        if endpoint == "gain_skills" or self.chara.get("playing_state") == FACTOR_SELECT:
            return "skills"
        if self.chara.get("playing_state") == RACE_STATE or endpoint == "race_entry":
            return "race"
        if self.chara.get("playing_state") == TURN_START and self.home.get("command_info_array"):
            return "training"
        return ""

    def describe(self) -> str:
        """One log line of what the last packet looked like, to diagnose missed screens."""
        picks = [c.get("select_index") for c in _choice_array(self.event or {})]
        return (f"turn {self.chara.get('turn')} state {self.chara.get('playing_state')} -> {self.kind or 'no decision'}"
                + (f", event {self.event.get('story_id')} choices {picks}" if self.event else "")
                + (f", rewards {[r.get('select_index') for r in self.rewards]}" if self.rewards else ""))

    def _choices(self) -> list[dict[str, Any]]:
        choices = _choice_array(self.event or {})
        return choices if len(choices) > 1 else []

    # -- rendering ---------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        c = self.chara
        if not c:
            return {}
        turn = self.db.turn(c.get("scenario_id", 0), c["turn"])
        snap: dict[str, Any] = {
            "screen": self.kind or "other",
            "scenario": self.db.text(m.SCENARIO, c.get("scenario_id", 0)),
            "trainee": self.db.text(m.TRAINEE, c.get("card_id", 0)),
            "turn": c["turn"],
            "max_turn": turn.get("max", 78),
            "energy": c.get("vital", 0),
            "max_energy": c.get("max_vital", 100),
            "mood": MOODS.get(c.get("motivation", 0), "?"),
            "fans": c.get("fans", 0),
            "skill_points": c.get("skill_point", 0),
            "stats": {k: c.get(f, 0) for k, f in STATS},
            "stat_caps": {k: c.get(f"max_{f}", 0) for k, f in STATS},
            "aptitudes": {group: {k: GRADES.get(c.get(f, 0), "?") for k, f in fields.items()}
                          for group, fields in APTITUDES.items()},
        }
        if "year" in turn:
            half = "Early" if turn["half"] == 1 else "Late"
            month = "" if turn["year"] == 4 else f" {half} {_MONTHS[turn['month']]}"
            snap["date"] = YEARS.get(turn["year"], "?") + month
        optional = {
            "statuses": [self.db.text(m.STATUS, i) for i in c.get("chara_effect_id_array") or []],
            "next_goal": self._next_goal(),
            "supports": self._supports(),
            "scenario_state": self._scenario_state(),
            "skills_owned": [self.db.text(m.SKILL, s["skill_id"]) for s in _items(c.get("skill_array"))],
            "skills_buyable": self._buyable(),
        }
        if self.kind == "training":
            optional["trainings"] = self._trainings()
            optional["races_blocked"] = bool(self.home.get("race_entry_restriction"))
        elif self.kind == "event":
            optional["event"] = self._event()
        elif self.kind == "race":
            optional["race"] = self.db.race(c.get("race_program_id", 0))
        snap.update({k: v for k, v in optional.items() if v})
        return snap

    def _next_goal(self) -> dict[str, Any] | None:
        for turn, kind, target, value in self.db.goals(tuple(self.chara.get("route_race_id_array") or [])):
            if turn < self.chara["turn"]:
                continue
            goal: dict[str, Any] = {"turn": turn}
            race = self.db.race(target) if kind == 1 else None
            if race:
                goal["race"] = race["name"]
                if value:
                    goal["finish_at_least"] = value
            return goal
        return None

    def _cards(self) -> dict[int, dict[str, Any]]:
        return {s.get("position", 0): s for s in _items(self.chara.get("support_card_array"))}

    def _bonds(self) -> dict[int, int]:
        return {e.get("target_id", 0): e.get("evaluation", 0) for e in _items(self.chara.get("evaluation_info_array"))}

    def _partner_name(self, partner: int) -> str:
        card = self._cards().get(partner)
        if card:
            return _short_card(self.db.text(m.SUPPORT, card.get("support_card_id", 0)))
        if partner in NPCS:
            return NPCS[partner]
        for e in _items(self.scenario.get("evaluation_info_array")):
            if e.get("target_id") == partner and e.get("chara_id"):
                return self.db.text(m.CHARA, e["chara_id"])
        return self.db.text(m.CHARA, partner, f"NPC {partner}")

    def _supports(self) -> list[dict[str, Any]]:
        bonds = self._bonds()
        out = []
        for position, card in sorted(self._cards().items()):
            command, _ = self.db.support(card.get("support_card_id", 0))
            out.append({"name": _short_card(self.db.text(m.SUPPORT, card.get("support_card_id", 0))),
                        "type": FACILITIES.get(command, "Friend/Group"), "bond": bonds.get(position, 0)})
        return out

    def _trainings(self) -> list[dict[str, Any]]:
        extra = {(e.get("command_type"), e.get("command_id")): e for e in _items(self.scenario.get("command_info_array"))}
        fragments = {(e.get("command_type"), e.get("command_id")): e
                     for e in _items(self.scenario.get("venus_chara_command_info_array"))}
        levels = {t.get("command_id"): t.get("level") for t in _items(self.chara.get("training_level_info_array"))}
        cards, bonds = self._cards(), self._bonds()
        out = []
        for cmd in _items(self.home.get("command_info_array")):
            key = (cmd.get("command_type"), cmd.get("command_id"))
            frag = _fragment_text(self.db, fragments.get(key))
            if key[0] != 1:
                # Rest, recreation, infirmary and race only matter here for the fragment they grant.
                name = {3: "Recreation", 4: "Race", 7: "Rest", 8: "Infirmary"}.get(key[0])
                if name and frag and cmd.get("is_enable"):
                    out.append({"action": name, "fragment": frag})
                continue
            base = self.db.base_command(key[1])
            hints = set(cmd.get("tips_event_partner_array") or [])
            partners, rainbows = [], 0
            for p in cmd.get("training_partner_array") or []:
                label = self._partner_name(p)
                if p in bonds:
                    label += f" {bonds[p]}"
                specialty, card_type = self.db.support(cards[p].get("support_card_id", 0)) if p in cards else (0, 0)
                if card_type == 1 and specialty == base and bonds.get(p, 0) >= RAINBOW_BOND:
                    label += " rainbow"
                    rainbows += 1
                partners.append(label + (" !" if p in hints else ""))
            entry = {
                "action": f"Train {FACILITIES.get(base, key[1])}",
                "level": levels.get(key[1]) or levels.get(base),
                "gains": _gains(cmd.get("params_inc_dec_info_array"),
                                extra.get(key, {}).get("params_inc_dec_info_array")),
                "fail_pct": cmd.get("failure_rate", 0),
                "rainbows": rainbows,
                "partners": partners,
                "fragment": frag,
                "disabled": not cmd.get("is_enable", 1),
            }
            out.append({k: v for k, v in entry.items() if v or k == "fail_pct"})
        return out

    def _scenario_state(self) -> dict[str, Any] | None:
        s = self.scenario
        if s.get("_name") == "venus_data_set":
            slots = [x for x in _items(s.get("spirit_info_array"))
                     if x.get("spirit_id") and 1 <= x.get("spirit_num", 0) <= FRAGMENT_SLOTS]
            by_goddess: dict[str, int] = {}
            contents = []
            for slot in sorted(slots, key=lambda x: x["spirit_num"]):
                chara, stat = self.db.fragment(slot["spirit_id"])
                name = GODDESSES.get(chara, f"#{chara}")
                by_goddess[name] = by_goddess.get(name, 0) + 1
                contents.append(f"{name.split()[0]} {PARAM_NAMES.get(stat, '?')}")
            turn = self.chara["turn"]
            active = [{"goddess": GODDESSES.get(e.get("chara_id"), "?"), "last_turn": e.get("end_turn")}
                      for e in _items(s.get("venus_spirit_active_effect_info_array"))
                      if e.get("begin_turn", 0) <= turn <= e.get("end_turn", 0)]
            return {
                "fragments": contents,
                "fragments_by_goddess": by_goddess,
                "fragments_until_wisdom": FRAGMENT_SLOTS - len(slots),
                "goddess_levels": {GODDESSES.get(g.get("chara_id"), "?").split()[0]: g.get("venus_level")
                                   for g in _items(s.get("venus_chara_info_array"))},
                "active_wisdom": active,
            }
        if s.get("_name") == "free_data_set":
            return {"coins": s.get("coin_num"), "result_points": s.get("win_points")}
        if s.get("_name") == "team_data_set":
            info = s.get("team_info") or {}
            return {"team_rank": info.get("team_rank"), "team_power": info.get("team_power")}
        if s.get("_name") == "live_data_set":
            info = s.get("live_performance_info") or {}
            return {k: info.get(k) for k in ("dance", "passion", "vocal", "visual", "mental")}
        return None

    def _event(self) -> dict[str, Any]:
        event = self.event or {}
        options = self._choices()
        # Rewards come one per option, in order. `select_index` cannot pair them: in a choice it is
        # the outcome the server picked, so several options may share a value. When the counts
        # differ the pairing is unknown, and no effects are better than wrong ones.
        rewards = self.rewards if len(self.rewards) == len(options) else [{}] * len(options)
        choices = []
        for number, reward in enumerate(rewards, 1):
            effects = [self._reward(g) for g in _items(reward.get("gain_param_array"))]
            choices.append({"option": number, **({"effects": effects} if effects else {})})
        return {"name": self.db.text(m.EVENT, event.get("story_id", 0), "Unknown event"), "choices": choices}

    def _reward(self, gain: dict[str, Any]) -> str:
        display = gain.get("display_id", 0)
        values = [gain.get(f"effect_value_{i}", 0) for i in range(3)]
        names = [self._reward_value(t, v) for t, v in zip(self.db.reward_value_types(display), values)]
        template = self.db.text(m.REWARD, display, f"effect {display}: {values}")
        if display in (6, 7):  # skill hints: the game draws the skill name beside the text
            return f"{self.db.text(m.SKILL, values[0])} {template.replace('{0}', str(values[1]))}"
        for i, name in enumerate(names):
            template = template.replace(f"{{{i}}}", name)
        return template

    def _reward_value(self, kind: int, value: int) -> str:
        if kind == 2:
            return PARAM_NAMES.get(value, str(value))
        if kind == 3:
            return self.db.text(m.CHARA, value, str(value))
        if kind == 4:
            return self.db.text(m.SKILL, value)
        if kind == 5:
            return self.db.text(m.STATUS, value)
        if kind == 6:
            return FACILITIES.get(value, str(value))
        return str(value)

    def _buyable(self) -> list[dict[str, Any]]:
        """Hinted skills with the discounted cost, including any unowned lower tier."""
        owned = {s.get("skill_id") for s in _items(self.chara.get("skill_array"))}
        tips = {(t.get("group_id"), t.get("rarity")): t.get("level", 0) for t in _items(self.chara.get("skill_tips_array"))}
        extra = 10 if FAST_LEARNER in (self.chara.get("chara_effect_id_array") or []) else 0
        out = []
        for (group, rarity), level in tips.items():
            cost = 0
            for skill, tier_rarity, _, base in self.db.skill_group(group):
                if skill in owned:
                    continue
                discount = HINT_DISCOUNT.get(tips.get((group, tier_rarity), 0), 40) + extra
                cost += base * (100 - discount) // 100
                if tier_rarity == rarity:
                    out.append({"skill": self.db.text(m.SKILL, skill), "cost": cost, "hint": level,
                                **({"gold": True} if rarity >= 2 else {})})
        out.sort(key=lambda s: (-s["hint"], s["cost"], s["skill"]))
        return out[:MAX_SKILLS]


_MONTHS = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _short_card(name: str) -> str:
    """'[Radiant] Mejiro Ramonu' -> 'Mejiro Ramonu'"""
    return name.split("] ", 1)[-1]


def _fragment_text(db: MasterDB, info: dict[str, Any] | None) -> str:
    if not info or not info.get("spirit_id"):
        return ""
    chara, stat = db.fragment(info["spirit_id"])
    text = f"{GODDESSES.get(chara, '?').split()[0]} {PARAM_NAMES.get(stat, '')}".strip()
    return text + (" x2" if info.get("is_boost") else "")


def fingerprint(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def local_alerts(snapshot: dict[str, Any]) -> list[str]:
    """Guardrails that need no model, so they show instantly and even when it is offline."""
    alerts = []
    trainings = [t for t in snapshot.get("trainings", []) if "fail_pct" in t and not t.get("disabled")]
    if trainings:
        best = max(trainings, key=lambda t: sum(v for k, v in t.get("gains", {}).items() if k != "energy"))
        if best["fail_pct"] >= 20:
            alerts.append(f"{best['action']} has the biggest gains but fails {best['fail_pct']}% of the time")
    if snapshot.get("max_energy") and snapshot["energy"] * 100 < snapshot["max_energy"] * 35:
        alerts.append(f"Low energy: {snapshot['energy']}/{snapshot['max_energy']}")
    state = snapshot.get("scenario_state", {})
    if state.get("fragments_until_wisdom") == 1:
        held = ", ".join(f"{n} {g.split()[0]}" for g, n in state["fragments_by_goddess"].items())
        alerts.append(f"Next fragment completes a Wisdom (holding {held}): check its colour first")
    return alerts
