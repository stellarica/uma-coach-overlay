# Uma Coach Overlay

Live coaching for Umamusume careers. A Hachimi-Edge plugin forwards career packets to a local daemon,
which turns them into a compact state, asks `agy` or `claude` what to do, and streams the answer into
three floating windows:

- **Coach Recommendations**: the action to take, the top three options, target progress and alerts.
- **Agent Live Feed**: streamed commentary, status, and a box for follow-up questions.
- **Goal Plan**: standing advice from your goal: focus, races, bursts, skills to buy or avoid.

```
game + Hachimi-Edge ── uma_coach.dll ──POST /notify/*──▶ daemon (127.0.0.1:4693) ──▶ agy / claude
                                                             │
                                                             └──GET /events (SSE)──▶ overlay windows
```

It only reads. It never sends anything to the game or its servers. Third-party plugins may still be
against the game's terms of service, so use it at your own risk.

**Website:** <https://stellarica.github.io/uma-coach-overlay/>

## Install

### Windows

You need [Hachimi-Edge](https://github.com/kairusds/Hachimi-Edge) in the game, and
[Claude Code](https://code.claude.com/docs/en/setup) or `agy`, signed in.

1. Download **[UmaCoachSetup.exe](https://github.com/stellarica/uma-coach-overlay/releases/latest/download/UmaCoachSetup.exe)**
   and run it with the game closed. Everything else is included, and it needs no administrator rights.
2. Start **Uma Coach** from the desktop, then start the game.

The installer finds the game, adds the plugin and registers it with Hachimi-Edge. If something is missing
it says what to do. Afterwards, open **Connect Uma Coach to the game** in the Start menu to try again.

- Windows may show "Windows protected your PC", because the installer is not signed. Choose **More info**,
  then **Run anyway**. `SHA256SUMS` in the release lets you check the download.
- Run the game windowed or borderless. Nothing can be drawn over exclusive fullscreen.
- To quit, close the minimised Uma Coach window in the taskbar, or use **Quit Uma Coach** in the Start menu.
- To update, run the newer installer. Your settings, goals and edited prompts are kept; the current
  original prompts are in `prompts\defaults`.
- `claude` must be the native Windows version (`claude.exe`), not the npm one, whose `.cmd` wrapper
  cannot pass on the system prompt.

### Linux

Needs Sway (other layer-shell compositors should work but are untested), Python 3.11+, Hachimi-Edge, and
a logged-in `agy` or `claude` CLI.

```sh
sudo pacman -S python-msgpack python-requests python-gobject gtk3 gtk-layer-shell grim   # Arch names
./run.sh                          # starts the daemon and all windows
python daemon/mock_turn.py        # another terminal: posts a sample turn, no game needed
python daemon/mock_turn.py event  # also: race, skills
```

Then the plugin:

1. Copy `uma_coach.dll` from the release into the game folder, next to the game's `.exe`.
2. Add it to `load_libraries` in `hachimi/config.json`:
   `"load_libraries": ["uma_coach.dll"]`.
3. Start the game. The Hachimi menu gets an **Uma Coach** section with connection status, window
   toggles and a re-evaluate button.

If you put `uma_coach.dll` in this folder instead, `python run.py setup` does steps 1 and 2.

To use another port, set it in both `config.toml` and `hachimi/uma_coach.json`
(`{"daemon": "127.0.0.1:4693"}`). The plugin only accepts loopback addresses.

**Do not load it together with hachimi-httpforward-plugin.** Both hook the same game functions, and
the second one to load fails. The daemon accepts that plugin's packets too, so if you already use it,
point it at port 4693 and skip `uma_coach.dll`.

## Use

Drag a title bar to move a window and the corner to resize it. `▁` collapses, `✕` hides. Positions
are remembered, and hidden windows come back the next time you start the overlay. No window takes keyboard focus unless you click the feed's text boxes.

`ctl.sh` (`ctl.cmd` on Windows) controls the windows from hotkeys. For `~/.config/sway/config` (adjust
the path):

```
set $coach ~/Git/stellarica/uma-coach-overlay/ctl.sh
bindsym $mod+F9  exec $coach toggle recommendations
bindsym $mod+F10 exec $coach toggle feed
bindsym $mod+F11 exec $coach refresh
bindsym $mod+F8  exec $coach toggle plan
bindsym $mod+F12 exec $coach screenshot
```

On Windows, for example with [AutoHotkey](https://www.autohotkey.com) v2:

```
coach := EnvGet("LOCALAPPDATA") "\Programs\UmaCoach\ctl.cmd"
^!F9::Run '"' coach '" toggle recommendations', , "Hide"
^!F10::Run '"' coach '" toggle feed', , "Hide"
^!F11::Run '"' coach '" refresh', , "Hide"
```

`screenshot` captures only the game window and sends it to `claude`, for when packets are not enough.
It refuses if the game is not visible.

### New goal from an objective

Press **New goal** in the Agent Live Feed (or **Goal → New goal from an objective…**), type what the next
career should achieve, such as `CM24 ace: Special Week, late surger`, and press **Build goal**. The coach
compares your own legacies and supports with
[uma-legacy-optimizer](https://github.com/stellarica/uma-legacy-optimizer), then writes a goal and selects it.
The feed shows which legacies and cards to pick. It takes about a minute.

![The New goal form](docs/images/new-goal.png)

- **Your roster** is read when you log in to the game while Uma Coach is running. There is nothing to export.
- **The optimizer** is downloaded on first use, checked against its checksum, and refreshed daily.
- **Borrowed legacies** are optional and need a free uma.moe API key:
  1. Sign in at <https://uma.moe/login> with Google or Discord.
  2. Open <https://uma.moe/settings> and create a key under **API Keys**, with any name.
  3. Copy it at once, because it is shown only once, and paste it under **New goal**.

Goals are saved as `prompts/my_*.md`, so you can edit them like any other.

**Prompts** live in `prompts/`:

- `_system_base.md` is the system prompt for every goal: the coach's role, its output format and its
  commentary style. The daemon reads it on every turn, so an edit applies to the next one, which starts
  a new agent session. It is required. Keep the `<RECOMMENDATION_JSON>` field names, because the
  recommendations window reads them.
- `_goal_plan.md` is the system prompt for the Goal Plan window. Edits apply to the next plan.
- `_goal_builder.md` is the system prompt that writes new goals.
- Every other `.md` or `.txt` file is a goal you can pick in the overlay. Files starting with `_` are
  never listed. After editing the active goal, pick it again to reload it.

The progress strip uses the goal's `stat_targets` line, e.g. `{"spd": 950, "sta": 900}`. Without one it
looks for text such as `Spd 1450, Sta 1150`, then falls back to the agent's own `stat_targets`.
**Edit goal** in the feed changes the goal until you pick a preset or restart; it does not touch files.

**Settings** are in `config.toml`, created from `config.example.toml` on first run: backend, models,
fallback, and which screens trigger a turn automatically.

**Auto** must be on for automatic updates. Advice is then requested as soon as a decision arrives, and
every `recheck_s` (5) seconds the daemon looks for a screen still without advice, trying it at most twice
more. A screen that already has advice is not asked about again. The Goal Plan is rewritten for a new
goal or career and every `plan_every_turns` (6) turns, as a separate agent call.

Rough time to a full answer in testing: `claude` (sonnet) 5–9 s, `agy` (gemini-4-hydrogen-low)
16–18 s. A newer turn always cancels the one in progress.

More detail: [writing goals](docs/writing-goals.md), [configuration and commands](docs/configuration.md),
[troubleshooting](docs/troubleshooting.md), [changelog](CHANGELOG.md).

## Limits

- A game update can break the hooks or
  packet fields. The daemon prints one line per career packet, showing how it read the screen. If one
  is wrong, set `record_dir` in `config.toml` to save real packets, then replay
  them with `python daemon/mock_turn.py --replay DIR`.
- **Opening the skill screen cannot trigger a turn**, because the game sends no request for it. The
  "skills" trigger fires after skills are bought and at the end of the career. Buyable skills and
  costs are in every snapshot, so press Refresh or ask before buying.
- Scenario details (fragments, Wisdoms) are decoded for Grand Masters only. Other scenarios get
  everything else.
- `agy` has no switch to turn tools off, so the daemon denies every tool permission instead.
  `claude` runs with no tools at all.

## Design notes

**Why not in-game windows?** Hachimi-Edge v0.34's plugin windows are fixed at the screen centre, at
most 320×250, and cannot be moved, resized or collapsed, so two of them would cover each other. The
plugin is therefore only a forwarder, and the windows are a separate app.

**Safety.** The daemon listens on loopback and refuses requests from web pages. Request bodies can
hold login data: they are dropped unread, and login requests are never even forwarded. From the login
response only the trainee, veteran and support lists are kept, in `legacy/`. Your agent CLI gets decoded career
state and, when you build a goal, your trainee names and the optimizer's results. The uma.moe key is stored in
`legacy/.env`, readable only by you, and sent only to uma.moe.

| Endpoint | Purpose |
|---|---|
| `POST /notify/request`, `/notify/response` | Raw MessagePack from the plugin |
| `GET /state`, `GET /events` | Current state; SSE stream |
| `POST /ask` | `{"question": "..."}` |
| `POST /prompt` | `{"preset": "x.md"}` or `{"text": "..."}`, plus `"run": true` |
| `POST /goal` | `{"objective": "..."}`: build a goal with the legacy optimizer |
| `POST /legacy` | `{"key": "..."}`: check and save the uma.moe key; empty removes it |
| `POST /config` | `backend`, `model`, `auto_trigger`, `reset_session` |
| `POST /refresh`, `/plan`, `/screenshot`, `/ui` | Re-evaluate; rewrite the plan; capture; `{"toggle": "feed"}` |

## Develop

```sh
cd daemon && python -m pytest
cd plugin && cargo test && cargo build --release --target x86_64-pc-windows-gnu   # needs mingw-w64
```

### Windows from source

Install [MSYS2](https://www.msys2.org) in its default folder, open **MSYS2 UCRT64** and run
`pacman -S mingw-w64-ucrt-x86_64-{python-msgpack,python-requests,python-gobject,gtk3}`. Then use `run.cmd` and `ctl.cmd`.
`packaging/build_site.py` and `mkdocs.yml` make the website from this file and `docs/`.
CI builds the installer from `packaging/`; every run keeps it as an artifact.

To release, set the same version in `plugin/Cargo.toml`, `plugin/Cargo.lock` and
`daemon/uma_coach/__init__.py`, add a `CHANGELOG.md` section for it, commit, then push a matching tag
such as `v0.2.0`. The workflow tests, builds the DLL and the Windows installer, and publishes a GitHub release with that section
as its notes, plus checksums.
