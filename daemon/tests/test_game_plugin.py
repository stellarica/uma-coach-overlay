import json

import pytest
from uma_coach import game_plugin as gp


@pytest.fixture
def root(tmp_path, monkeypatch):
    root = tmp_path / "app"
    root.mkdir()
    (root / "uma_coach.dll").write_bytes(b"new")
    (root / "config.example.toml").write_text('backend = "agy"\n')
    monkeypatch.setattr(gp, "game_folders", lambda: [])
    monkeypatch.setattr(gp, "_has", lambda backend: backend == "claude")
    return root


@pytest.fixture
def game(tmp_path):
    folder = tmp_path / "game"
    (folder / "hachimi").mkdir(parents=True)
    (folder / "UmamusumePrettyDerby.exe").write_bytes(b"exe")
    return folder


def settings(game):
    return json.loads((game / "hachimi/config.json").read_text(encoding="utf-8"))


def test_install_and_remove_keep_other_settings(root, game):
    original = {"language": "日本語", "ui_scale": 1.0, "load_libraries": ["HorseACT.dll"], "x": None}
    (game / "hachimi/config.json").write_text(json.dumps(original), encoding="utf-8-sig")
    for _ in range(2):  # again, as an update does
        assert gp.main(["--quiet", "--game", str(game)], root) == 0
        assert settings(game) == {**original, "load_libraries": ["HorseACT.dll", "uma_coach.dll"]}
    assert (game / "uma_coach.dll").read_bytes() == b"new"
    assert (game / "UmamusumePrettyDerby.exe").read_bytes() == b"exe"
    assert 'backend = "claude"' in (root / "config.toml").read_text(), "only claude is installed"
    assert gp.main(["--quiet", "--remove"], root) == 0
    assert settings(game) == original and not (game / "uma_coach.dll").exists()


def test_finds_the_game_by_itself(root, game, monkeypatch):
    (game / "hachimi/config.json").write_text("{}")
    monkeypatch.setattr(gp, "game_folders", lambda: [game])
    assert gp.main(["--quiet"], root) == 0
    assert settings(game)["load_libraries"] == ["uma_coach.dll"]


@pytest.mark.parametrize("content, reason", [
    (None, "does not exist yet"),
    ("{oops", "cannot read"),
    ("[]", "unexpected layout"),
    ('{"load_libraries": ["hachimi_httpforward_plugin.dll"]}', "cannot run together"),
])
def test_problems_change_nothing(root, game, capsys, content, reason):
    path = game / "hachimi/config.json"
    if content is not None:
        path.write_text(content)
    assert gp.main(["--quiet", "--game", str(game)], root) == 1
    assert reason in capsys.readouterr().err
    assert not (game / "uma_coach.dll").exists()
    assert (path.read_text() if content is not None else None) == content


def test_missing_game_or_hachimi(root, tmp_path, capsys):
    assert gp.main(["--quiet"], root) == 1
    assert "not found" in capsys.readouterr().err
    assert gp.main(["--quiet", "--game", str(tmp_path)], root) == 1
    assert "Hachimi-Edge is not installed" in capsys.readouterr().err
