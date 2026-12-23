import http.client
import json
import threading
import time

import mock_turn
import msgpack
import pytest
from uma_coach import llm, screenshot
from uma_coach.coach import Coach
from uma_coach.server import Server

URL = "https://h/single_mode_venus/exec_command"
REPLY = ['<RECOMMENDATION_JSON>{"primary_action": "Train Speed", "stat_targets": {"gut": 600}}</RECOMMENDATION_JSON>', "Because ", "rainbow."]


class FakeCLI:
    """Stands in for llm.Run. `plan` maps a backend to deltas, an exception, or a gate to wait on."""

    def __init__(self):
        self.calls = []
        self.plan = {}
        self.gate = None

    def __call__(self, backend, command, stdin, timeout_s):
        fake = self

        class Run:
            cancelled = threading.Event()

            def cancel(self):
                self.cancelled.set()

            def __iter__(self):
                yield "session", f"{backend}-session"
                outcome = fake.plan.get(backend, REPLY)
                if isinstance(outcome, Exception):
                    raise outcome
                for delta in outcome:
                    yield "delta", delta
                while fake.gate and not fake.gate.is_set():
                    if self.cancelled.wait(0.01):
                        raise llm.Cancelled
                yield "done", ""

        run = Run()
        run.cancelled = threading.Event()
        self.calls.append((backend, command, stdin, run))
        return run


def wait(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setattr(llm, "find_binary", lambda backend: backend)
    return FakeCLI()


@pytest.fixture
def coach(config, db, cli):
    coach = Coach(config, db, cli)
    yield coach
    coach.close()


def send(coach, packet, name="exec_command"):
    return coach.ingest_response(f"https://h/single_mode_venus/{name}", msgpack.packb(packet))


def idle(coach):
    return lambda: coach.state()["status"]["state"] == "idle" and coach.state()["feed"]


def test_turn_fills_both_channels(coach, cli):
    q = coach.hub.subscribe()
    send(coach, mock_turn.training_packet())
    wait(idle(coach))
    state = coach.state()
    assert state["recommendation"]["primary_action"] == "Train Speed" and state["recommendation"]["turn"] == 48
    assert state["feed"][-1]["text"] == "Because rainbow."
    assert state["progress"].startswith("Spd 820/1450 | Sta 610/1150 | Pow 640 |")
    assert state["progress"].endswith("Turn 48/78")
    names = []
    while not q.empty():
        names.append(q.get()[0])
    assert names.index("recommendation_update") < names.index("feedback_delta") < names.index("feedback_done")
    assert "=== ACTIVE BUILD GOAL" in cli.calls[0][2]


def test_duplicates_are_ignored_and_bursts_debounced(coach, cli):
    for turn in (46, 47, 48):
        send(coach, mock_turn.training_packet(turn))
    wait(idle(coach))
    send(coach, mock_turn.training_packet(48))
    time.sleep(0.1)
    assert len(cli.calls) == 1 and '\\"turn\\":48' in cli.calls[0][2]


def test_disabled_triggers_do_not_run(coach, cli):
    assert send(coach, mock_turn.race_packet(), "race_entry") == "race"  # race = false in config.toml
    coach.configure({"auto_trigger": False})
    send(coach, mock_turn.training_packet())
    time.sleep(0.1)
    assert cli.calls == []
    assert coach.refresh()
    wait(lambda: len(cli.calls) == 1)


def test_newer_turn_cancels_and_keeps_the_question(coach, cli):
    cli.gate = threading.Event()
    send(coach, mock_turn.training_packet(48))
    wait(lambda: len(cli.calls) == 1)
    coach.ask("Buy Nimble Navigator now?")
    wait(lambda: len(cli.calls) == 2)
    assert cli.calls[0][3].cancelled.is_set()
    send(coach, mock_turn.training_packet(49))
    wait(lambda: len(cli.calls) == 3)
    assert cli.calls[1][3].cancelled.is_set()
    assert "Nimble Navigator" in cli.calls[2][2] and '\\"turn\\":49' in cli.calls[2][2]
    cli.gate.set()
    wait(idle(coach))
    assert coach.state()["recommendation"]["turn"] == 49


def test_session_resumes_and_goal_is_resent_only_when_changed(coach, cli):
    send(coach, mock_turn.training_packet(48))
    wait(idle(coach))
    send(coach, mock_turn.training_packet(49))
    wait(lambda: len(cli.calls) == 2)
    wait(idle(coach))
    assert "agy-session" in cli.calls[1][1] and "=== ACTIVE BUILD GOAL" not in cli.calls[1][2]
    coach.set_prompt(preset="b.txt", run=True)
    wait(lambda: len(cli.calls) == 3)
    assert "Second goal" in cli.calls[2][2]
    assert "prompts/b.txt" in coach.config.path.read_text()


def test_editing_the_system_prompt_starts_a_new_session(coach, cli):
    send(coach, mock_turn.training_packet(48))
    wait(idle(coach))
    assert "BASE RULES" in cli.calls[0][2]
    (coach.config.prompts_dir / "_system_base.md").write_text("NEW RULES")
    send(coach, mock_turn.training_packet(49))
    wait(lambda: len(cli.calls) == 2)
    wait(idle(coach))
    assert "--conversation" not in cli.calls[1][1]
    assert "NEW RULES" in cli.calls[1][2] and "=== ACTIVE BUILD GOAL" in cli.calls[1][2]


def test_missing_system_prompt_is_shown(coach, cli):
    (coach.config.prompts_dir / "_system_base.md").unlink()
    send(coach, mock_turn.training_packet())
    wait(lambda: coach.state()["status"]["state"] == "error")
    assert "_system_base.md" in coach.state()["feed"][-1]["text"] and cli.calls == []


def test_agent_targets_fill_in_for_goals_without_any(coach, cli):
    coach.set_prompt(text="Just win")
    send(coach, mock_turn.training_packet())
    wait(idle(coach))
    assert coach.state()["targets"] == {"gut": 600}


def test_deleted_active_goal_falls_back_to_an_existing_one(config, db, cli):
    config.active_prompt = "prompts/gone.md"
    coach = Coach(config, db, cli)
    assert coach.state()["config"]["active_prompt"] == "a.md"
    assert coach.state()["config"]["presets"] == ["a.md", "b.txt"]
    coach.close()


def test_recheck_retries_a_failed_turn_then_stops(coach, cli):
    coach.config.recheck_s = 0.05
    cli.plan = {"agy": llm.LLMError("agy: down"), "claude": llm.LLMError("claude: down")}
    send(coach, mock_turn.training_packet())
    wait(lambda: len(cli.calls) == 10)  # one try, then two rechecks that also retry without the session
    time.sleep(0.3)
    assert len(cli.calls) == 10
    cli.plan = {}
    send(coach, mock_turn.training_packet(49))
    wait(lambda: (coach.state()["recommendation"] or {}).get("turn") == 49)
    time.sleep(0.3)
    assert len(cli.calls) in (11, 12), "an answered screen is not asked about again"


def test_turning_auto_on_answers_the_current_screen(coach, cli):
    coach.configure({"auto_trigger": False})
    send(coach, mock_turn.event_packet())
    time.sleep(0.1)
    assert cli.calls == []
    coach.configure({"auto_trigger": True})
    wait(lambda: coach.state()["recommendation"])
    assert coach.state()["recommendation"]["screen"] == "event"


def test_goal_plan_is_written_per_goal_and_every_few_turns(coach, cli):
    coach.config.plan_every_turns = 6
    cli.plan["agy"] = ["**Focus now**\n", "- Bonds"]

    def plans():
        return [c for c in cli.calls if "PLAN RULES" in c[2]]

    for turn, expected in ((10, 1), (15, 1), (16, 2)):
        send(coach, mock_turn.training_packet(turn))
        wait(lambda: len(plans()) == expected and not coach.state()["plan"]["busy"])
        time.sleep(0.05)
        assert len(plans()) == expected
    assert coach.state()["plan"] == {"text": "**Focus now**\n- Bonds", "turn": 16, "busy": False, "error": ""}
    assert "Win. Target" in plans()[0][2] and "trainings" not in plans()[0][2]
    assert "--conversation" not in plans()[1][1], "plans stay out of the coaching session"
    coach.set_prompt(preset="b.txt", run=True)
    wait(lambda: len(plans()) == 3)


def test_new_career_resets_the_session(coach, cli):
    send(coach, mock_turn.training_packet(48))
    wait(idle(coach))
    send(coach, mock_turn.training_packet(1, single_mode_chara_id=2))
    wait(lambda: len(cli.calls) == 2)
    assert "agy-session" not in cli.calls[1][1]
    assert "New career" in coach.state()["feed"][0]["text"]


def test_quota_failure_falls_back_and_cools_down(coach, cli):
    cli.plan["agy"] = llm.LLMError("agy: RESOURCE_EXHAUSTED")
    send(coach, mock_turn.training_packet(48))
    wait(idle(coach))
    send(coach, mock_turn.training_packet(49))
    wait(lambda: len(cli.calls) == 3)
    wait(idle(coach))
    assert [c[0] for c in cli.calls] == ["agy", "claude", "claude"]
    assert coach.state()["recommendation"]["backend"] == "claude"


def test_total_failure_is_shown(coach, cli):
    cli.plan = {"agy": llm.LLMError("agy: down"), "claude": llm.LLMError("claude: down")}
    send(coach, mock_turn.training_packet())
    wait(lambda: coach.state()["status"]["state"] == "error")
    assert "claude: down" in coach.state()["feed"][-1]["text"]


def test_dead_session_is_replaced(coach, cli):
    send(coach, mock_turn.training_packet(48))
    wait(idle(coach))
    cli.plan["agy"] = llm.LLMError("agy: conversation not found")
    original = cli.__class__.__call__

    def heal(self, backend, command, stdin, timeout_s):
        if "--conversation" not in command:
            self.plan.pop("agy", None)
        return original(self, backend, command, stdin, timeout_s)

    coach._run_factory = lambda *a: heal(cli, *a)
    send(coach, mock_turn.training_packet(49))
    wait(lambda: len(cli.calls) == 3)
    wait(idle(coach))
    assert coach.state()["recommendation"]["turn"] == 49
    assert "--conversation" not in cli.calls[2][1]


# -- HTTP ---------------------------------------------------------------------

@pytest.fixture
def server(coach):
    server = Server(("127.0.0.1", 0), coach)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def call(server, method, path, body=None, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    data = body if isinstance(body, bytes) else json.dumps(body or {})
    connection.request(method, path, data, {k.replace("_", "-"): v for k, v in headers.items()})
    response = connection.getresponse()
    return response.status, json.loads(response.read())


def test_api(server, coach, cli):
    assert call(server, "GET", "/health")[1]["service"] == "uma-coach"
    assert call(server, "POST", "/refresh")[0] == 400
    assert call(server, "POST", "/notify/request", b"\x00secret")[0] == 200
    body = msgpack.packb(mock_turn.training_packet())
    assert call(server, "POST", "/notify/response", body, X_Hachimi_Game_Url=URL)[1]["decision"] == "training"
    wait(idle(coach))
    assert call(server, "GET", "/state")[1]["recommendation"]["primary_action"] == "Train Speed"
    assert call(server, "POST", "/ask", {"question": "why?"})[0] == 202
    assert call(server, "POST", "/ask", {"question": " "})[0] == 400
    assert call(server, "POST", "/prompt", {"preset": "../config.toml"})[0] == 400
    assert call(server, "POST", "/prompt", {"text": "Pow 1200"})[0] == 200
    assert coach.state()["targets"] == {"pow": 1200} and coach.state()["goal"] == "Pow 1200"
    assert call(server, "POST", "/config", {"backend": "claude", "model": "opus"})[0] == 200
    assert coach.state()["config"]["model"] == "opus"
    assert call(server, "POST", "/config", {"listen_host": "0.0.0.0"})[0] == 400
    assert call(server, "POST", "/plan")[0] == 202
    assert call(server, "POST", "/ui", {"toggle": "plan"})[0] == 200
    assert call(server, "POST", "/ui", {"explode": "feed"})[0] == 400
    assert call(server, "GET", "/nope")[0] == 404


def test_browsers_and_rebinding_are_refused(server):
    assert call(server, "POST", "/ask", {"question": "x"}, Origin="https://evil.example")[0] == 403
    assert call(server, "GET", "/state", Sec_Fetch_Site="cross-site")[0] == 403
    assert call(server, "GET", "/state", Host="evil.example:4693")[0] == 403


def test_sse_stream(server, coach):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    connection.request("GET", "/events")
    response = connection.getresponse()
    assert response.readline() == b"event: snapshot\n"
    response.readline(), response.readline()
    coach.ui("toggle", "feed")
    assert response.readline() == b"event: ui\n"
    assert json.loads(response.readline()[6:]) == {"action": "toggle", "window": "feed"}
    connection.close()


def test_screenshot_only_targets_the_game():
    def window(cls, visible=True):
        return {"window_properties": {"class": cls}, "visible": visible, "rect": {"x": 1, "y": 2, "width": 3, "height": 4}}
    tree = {"nodes": [{"nodes": [window("firefox")], "floating_nodes": [window("steam_app_3224770")]}]}
    assert screenshot.game_rect(tree) == "1,2 3x4"
    assert screenshot.game_rect({"nodes": [window("firefox"), window("umamusume.exe", visible=False)]}) is None
