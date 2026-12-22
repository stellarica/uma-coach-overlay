import json
import sys
import threading
import time

import pytest
from uma_coach import llm, prompts
from uma_coach.config import ConfigError, _replace_key
from uma_coach.output_parser import DualChannelParser, parse_recommendation

REC = '{"action": "Train Speed", "options": [{"title": "Speed", "why": "best"}], "pace": "ok", "alerts": ["x"]}'


def script(code, **kw):
    return llm.Run("claude", [sys.executable, "-u", "-c", code], "{}\n", **kw)


# -- commands -----------------------------------------------------------------

def test_claude_command_is_locked_down():
    cmd = llm.build_command("claude", "/bin/claude", "sonnet", "sid")
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert {"-p", "--strict-mcp-config", "--disable-slash-commands", "--include-partial-messages"} <= set(cmd)
    assert "--bare" not in cmd, "would ignore the OAuth login"
    assert cmd[cmd.index("--resume") + 1] == "sid" and cmd[cmd.index("--model") + 1] == "sonnet"
    assert "--resume" not in llm.build_command("claude", "c")


def test_agy_command_is_locked_down():
    cmd = llm.build_command("agy", "/bin/agy", "", "cid")
    denied = json.loads(cmd[cmd.index("--settings") + 1])["permissions"]
    assert denied["allow"] == [] and {"command(*)", "write_file(*)"} <= set(denied["deny"])
    assert cmd[cmd.index("--conversation") + 1] == "cid"
    assert "--dangerously-skip-permissions" not in cmd and "--model" not in cmd


def test_stdin_payloads():
    first = json.loads(llm.build_stdin("agy", "hi", first=True))
    assert first["event"] == "user" and first["message"]["content"].startswith("You are a live")
    assert json.loads(llm.build_stdin("agy", "hi", first=False))["message"]["content"] == "hi"
    blocks = json.loads(llm.build_stdin("claude", "hi", first=True, image=b"png"))["message"]["content"]
    assert [b["type"] for b in blocks] == ["image", "text"]


# -- streams ------------------------------------------------------------------

def test_parse_claude_stream():
    lines = [
        {"type": "system", "subtype": "init", "session_id": "s1"},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "h"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi"}}},
        {"type": "assistant", "message": {}},
        {"type": "result", "subtype": "success", "is_error": False, "result": "Hi"},
    ]
    events = [e for line in lines for e in llm.parse_line("claude", json.dumps(line))]
    assert events == [("session", "s1"), ("delta", "Hi"), ("done", "Hi")]
    with pytest.raises(llm.LLMError):
        list(llm.parse_line("claude", '{"type":"result","is_error":true,"result":"Not logged in"}'))


def test_parse_agy_stream():
    lines = [
        {"event": "init", "conversation_id": "c1"},
        {"event": "step_update", "step_update": {"step_type": "tool", "text_delta": "no"}},
        {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Hi"}},
        {"event": "result", "result": {"status": "SUCCESS", "response": "Hi"}},
    ]
    events = [e for line in ["warning: x", *map(json.dumps, lines)] for e in llm.parse_line("agy", line)]
    assert events == [("session", "c1"), ("delta", "Hi"), ("done", "Hi")]
    with pytest.raises(llm.LLMError) as error:
        list(llm.parse_line("agy", '{"event":"result","result":{"status":"ERROR","error":"RESOURCE_EXHAUSTED"}}'))
    assert error.value.is_quota


def cancel_after_first_event(run):
    seen = threading.Event()
    result = []

    def consume():
        try:
            for _ in run:
                seen.set()
        except Exception as exc:
            result.append(exc)

    thread = threading.Thread(target=consume)
    thread.start()
    assert seen.wait(5)
    started = time.monotonic()
    run.cancel()
    assert time.monotonic() - started < 0.1, "cancel() must not block the caller"
    thread.join(5)
    assert isinstance(result[0], llm.Cancelled)
    return run._proc.returncode


INIT = 'print(\'{"type":"system","subtype":"init","session_id":"s"}\');'


def test_cancel_interrupts_then_kills():
    polite = f"import time,sys\n{INIT}\ntry:\n time.sleep(30)\nexcept KeyboardInterrupt:\n sys.exit(7)"
    assert cancel_after_first_event(script(polite)) == 7, "SIGINT comes first"
    stubborn = f"import signal,time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n{INIT}\ntime.sleep(30)"
    assert cancel_after_first_event(script(stubborn, grace_s=0.2)) == -9


def test_timeout_and_crash_are_reported():
    with pytest.raises(llm.LLMError, match="timed out"):
        list(script("import time; time.sleep(30)", timeout_s=0.3, grace_s=0.2))
    with pytest.raises(llm.LLMError, match="boom"):
        list(script("import sys; sys.exit('boom')"))
    with pytest.raises(llm.LLMError, match="cannot start"):
        list(llm.Run("agy", ["/nonexistent"], ""))


# -- dual channel output ------------------------------------------------------

@pytest.mark.parametrize("size", [1, 3, 7, 1000])
def test_dual_channel_split_at_any_chunk_size(size):
    text = f"<RECOMMENDATION_JSON>\n{REC}\n</RECOMMENDATION_JSON>\nGo for it: 3 < 4 <REC ok."
    parser, commentary, found = DualChannelParser(), "", []
    for i in range(0, len(text), size):
        chunk, rec = parser.feed(text[i:i + size])
        commentary += chunk
        found += [rec] if rec else []
    commentary += parser.finish()[0]
    assert commentary == "Go for it: 3 < 4 <REC ok."
    assert [r["action"] for r in found] == ["Train Speed"]


def test_commentary_is_not_delayed_and_truncated_block_is_recovered():
    parser = DualChannelParser()
    assert parser.feed("Rest now")[0] == "Rest now"
    parser = DualChannelParser()
    parser.feed(f"<RECOMMENDATION_JSON>{REC}")
    assert parser.finish()[1]["action"] == "Train Speed"


def test_recommendation_is_normalised():
    fenced = parse_recommendation(f"```json\n{REC}\n```")
    assert fenced["options"] == [{"title": "Speed", "why": "best"}]
    messy = parse_recommendation('{"action":" Rest\\n now ","options":["A",{"x":1},{"title":"B"},{"title":"C"},{"title":"D"}],"alerts":"no"}')
    assert messy["action"] == "Rest now" and messy["alerts"] == []
    assert [o["title"] for o in messy["options"]] == ["A", "B", "C"]
    for bad in ("", "{}", "{oops}", '{"action": 5}', "[1]"):
        assert parse_recommendation(bad) is None


# -- prompts and config -------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("Spd 1450 / Sta 1150 / Pow 1100", {"spd": 1450, "sta": 1150, "pow": 1100}),
    ("Speed: 1,450+, stamina >= 1150", {"spd": 1450, "sta": 1150}),
    ("1200 wit and 900 Stamina", {"wit": 1200, "sta": 900}),
    ("Kyoto 3200m, turn 48, no targets", {}),
])
def test_parse_targets(text, expected):
    assert prompts.parse_targets(text) == expected


def test_presets_cannot_escape_the_folder(config):
    assert prompts.list_presets(config.prompts_dir) == ["a.md", "b.txt"]
    for name in ("../config.toml", "/etc/passwd", "missing.md"):
        with pytest.raises(FileNotFoundError):
            prompts.load_preset(config.prompts_dir, name)


def test_shipped_presets_have_targets():
    from uma_coach.config import ROOT
    names = prompts.list_presets(ROOT / "prompts")
    assert len(names) == 4
    for name in names:
        assert len(prompts.parse_targets(prompts.load_preset(ROOT / "prompts", name))) >= 3, name


def test_config_update_keeps_file_readable(config):
    config.update({"backend": "claude", "claude_model": "opus"})
    text = config.path.read_text()
    assert 'backend = "claude"  # note' in text
    assert text.index("claude_model") < text.index("[triggers]")
    from uma_coach import config as cfg
    again = cfg.load(config.path)
    assert (again.backend, again.claude_model, again.triggers["race"]) == ("claude", "opus", False)
    for bad in ({"backend": "gpt"}, {"listen_host": "0.0.0.0"}, {"auto_trigger": 1}, {"nope": 1}):
        with pytest.raises(ConfigError):
            config.update(bad)
    assert _replace_key('a = "x # y"  # c\n', "a", "z") == 'a = "z"  # c\n'
