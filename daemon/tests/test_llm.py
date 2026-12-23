import json
import os
import sys
import threading
import time

import pytest
from uma_coach import llm, prompts
from uma_coach.config import ConfigError, _replace_key
from uma_coach.output_parser import DualChannelParser, parse_recommendation

REC = ('{"primary_action": "Train Speed", "confidence": "high", "ranked_options": [{"action": "Speed", "reason": "best"}],'
       ' "stat_targets": {"spd": 1100}, "alerts": ["x"]}')


def script(code, **kw):
    return llm.Run("claude", [sys.executable, "-u", "-c", code], "{}\n", **kw)


# -- commands -----------------------------------------------------------------

def test_claude_command_is_locked_down():
    cmd = llm.build_command("claude", "/bin/claude", "SYSTEM", "sonnet", "sid")
    assert cmd[cmd.index("--system-prompt") + 1] == "SYSTEM"
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert {"-p", "--strict-mcp-config", "--disable-slash-commands", "--include-partial-messages"} <= set(cmd)
    assert "--bare" not in cmd, "would ignore the OAuth login"
    assert cmd[cmd.index("--resume") + 1] == "sid" and cmd[cmd.index("--model") + 1] == "sonnet"
    assert "--resume" not in llm.build_command("claude", "c", "s")


def test_agy_command_is_locked_down():
    cmd = llm.build_command("agy", "/bin/agy", "SYSTEM", "", "cid")
    denied = json.loads(cmd[cmd.index("--settings") + 1])["permissions"]
    assert denied["allow"] == [] and {"command(*)", "write_file(*)"} <= set(denied["deny"])
    assert cmd[cmd.index("--conversation") + 1] == "cid"
    assert "--dangerously-skip-permissions" not in cmd and "--model" not in cmd


def test_stdin_payloads():
    first = json.loads(llm.build_stdin("agy", "hi", system="SYSTEM"))
    assert first["event"] == "user" and first["message"]["content"] == "SYSTEM\nhi"
    assert json.loads(llm.build_stdin("agy", "hi"))["message"]["content"] == "hi"
    blocks = json.loads(llm.build_stdin("claude", "hi", image=b"png"))["message"]["content"]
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


def test_find_binary_on_windows_skips_script_wrappers(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "WINDOWS", True)
    monkeypatch.setattr(llm.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("UMA_COACH_CLAUDE_BIN", raising=False)
    installed = {"claude": "C:/npm/claude.cmd"}
    monkeypatch.setattr(llm.shutil, "which", installed.get)
    with pytest.raises(llm.LLMError, match="native Windows version"):
        llm.find_binary("claude")
    with pytest.raises(llm.LLMError, match="agy CLI not found"):
        llm.find_binary("agy")
    installed["claude.exe"] = "C:/bin/claude.exe"
    assert llm.find_binary("claude") == "C:/bin/claude.exe"


def test_finished_run_may_still_save_its_session(tmp_path):
    saved = tmp_path / "saved"
    result = 'print(\'{"type":"result","subtype":"success","result":"ok"}\', flush=True)'
    code = (f"import signal,time,pathlib\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n{result}\n"
            f"time.sleep(0.3)\npathlib.Path({str(saved)!r}).touch()")
    assert list(script(code, grace_s=5)) == [("done", "ok")]
    assert saved.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_cancel_kills_on_windows():
    started = time.monotonic()
    assert cancel_after_first_event(script(f"import time\n{INIT}\ntime.sleep(30)")) == 1
    assert time.monotonic() - started < 10


@pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGINT for one process")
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
    assert [r["primary_action"] for r in found] == ["Train Speed"]


def test_commentary_is_not_delayed_and_truncated_block_is_recovered():
    parser = DualChannelParser()
    assert parser.feed("Rest now")[0] == "Rest now"
    parser = DualChannelParser()
    parser.feed(f"<RECOMMENDATION_JSON>{REC}")
    assert parser.finish()[1]["primary_action"] == "Train Speed"


def test_recommendation_is_normalised():
    fenced = parse_recommendation(f"```json\n{REC}\n```")
    assert fenced == {"primary_action": "Train Speed", "confidence": "high", "alerts": ["x"],
                      "ranked_options": [{"action": "Speed", "reason": "best"}], "stat_targets": {"spd": 1100}}
    messy = parse_recommendation(json.dumps({
        "primary_action": " Rest\n now ", "confidence": "very", "alerts": "no",
        "stat_targets": {"spd": "fast", "sta": 900, "luck": 1},
        "ranked_options": ["A", {"x": 1}, {"action": "B"}, {"action": "C"}, {"action": "D"}]}))
    assert (messy["primary_action"], messy["confidence"], messy["alerts"]) == ("Rest now", "", [])
    assert messy["stat_targets"] == {"sta": 900}
    assert [o["action"] for o in messy["ranked_options"]] == ["A", "B", "C"]
    for bad in ("", "{}", "{oops}", '{"primary_action": 5}', "[1]"):
        assert parse_recommendation(bad) is None


# -- prompts and config -------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("Spd 1450 / Sta 1150 / Pow 1100", {"spd": 1450, "sta": 1150, "pow": 1100}),
    ("Speed: 1,450+, stamina >= 1150", {"spd": 1450, "sta": 1150}),
    ("1200 wit and 900 Stamina", {"wit": 1200, "sta": 900}),
    ('Speed 850-1000. Set `stat_targets` in JSON to: `{"spd": 950, "wit": 1300}`.', {"spd": 950, "wit": 1300}),
    ("stat_targets {broken} Spd 1000", {"spd": 1000}),
    ("Kyoto 3200m, turn 48, no targets", {}),
])
def test_parse_targets(text, expected):
    assert prompts.parse_targets(text) == expected


def test_presets_cannot_escape_the_folder(config):
    assert prompts.list_presets(config.prompts_dir) == ["a.md", "b.txt"]
    for name in ("_system_base.md", "../config.toml", "/etc/passwd", "missing.md"):
        with pytest.raises(FileNotFoundError):
            prompts.load_preset(config.prompts_dir, name)


def test_system_prompt_comes_from_the_base_file(config):
    assert prompts.load_system(config.prompts_dir).startswith("BASE RULES\n\n### Input notes")
    (config.prompts_dir / "_system_base.md").unlink()
    with pytest.raises(FileNotFoundError, match="_system_base.md"):
        prompts.load_system(config.prompts_dir)


def test_shipped_prompts():
    from uma_coach.config import ROOT
    folder = ROOT / "prompts"
    names = prompts.list_presets(folder)
    assert names
    for name in names:
        assert len(prompts.parse_targets(prompts.load_preset(folder, name))) == 5, name
    # The system prompt's own example must be readable by the parser it instructs the agent to satisfy.
    system = prompts.load_system(folder)
    example = system[system.index("{", system.index("<RECOMMENDATION_JSON>\n")):system.rindex("</RECOMMENDATION_JSON>\n")]
    parsed = parse_recommendation(example)
    assert parsed["primary_action"] and len(parsed["ranked_options"]) == 3 and len(parsed["stat_targets"]) == 5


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
