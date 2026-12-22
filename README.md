# Uma Coach Overlay

Live coaching for Umamusume careers. A Hachimi-Edge plugin forwards career packets to a local daemon,
which turns them into a compact state, asks `agy` or `claude` what to do, and streams the answer into
two floating windows:

- **Coach Recommendations**: the action to take, the top three options, target progress and alerts.
- **Agent Live Feed**: streamed commentary, status, and a box for follow-up questions.

```
game + Hachimi-Edge ── uma_coach.dll ──POST /notify/*──▶ daemon (127.0.0.1:4693) ──▶ agy / claude
                                                             │
                                                             └──GET /events (SSE)──▶ overlay windows
```

It only reads. It never sends anything to the game or its servers. Third-party plugins may still be
against the game's terms of service, so use it at your own risk.

## Install

Needs Linux with Sway (other layer-shell compositors should work but are untested), Python 3.11+,
Hachimi-Edge, and a logged-in `agy` or `claude` CLI.

```sh
sudo pacman -S python-msgpack python-gobject gtk3 gtk-layer-shell grim   # Arch names
./run.sh                          # starts the daemon and both windows
python daemon/mock_turn.py        # another terminal: posts a sample turn, no game needed
python daemon/mock_turn.py event  # also: race, skills
```

Then the plugin:

1. Copy `uma_coach.dll` from the release into the game folder, next to the game's `.exe`.
2. Add it to `load_libraries` in `hachimi/config.json`, keeping what is there:
   `"load_libraries": ["HorseACT.dll", "uma_coach.dll"]`.
3. Start the game. The Hachimi menu gets an **Uma Coach** section with connection status, window
   toggles and a re-evaluate button.

To use another port, set it in both `config.toml` and `hachimi/uma_coach.json`
(`{"daemon": "127.0.0.1:4693"}`). The plugin only accepts loopback addresses.

**Do not load it together with hachimi-httpforward-plugin.** Both hook the same game functions, and
the second one to load fails. The daemon accepts that plugin's packets too, so if you already use it,
point it at port 4693 and skip `uma_coach.dll`. HorseACT hooks different functions.

## Use

Drag a title bar to move a window and the corner to resize it. `▁` collapses, `✕` hides. Positions
are remembered. Neither window takes keyboard focus unless you click the feed's text boxes.

Hotkeys for `~/.config/sway/config` (adjust the path):

```
set $coach ~/Git/stellarica/uma-coach-overlay/ctl.sh
bindsym $mod+F9  exec $coach toggle recommendations
bindsym $mod+F10 exec $coach toggle feed
bindsym $mod+F11 exec $coach refresh
bindsym $mod+F12 exec $coach screenshot
```

`screenshot` captures only the game window and sends it to `claude`, for when packets are not enough.
It refuses if the game is not visible.

**Goals** are the `.md` and `.txt` files in `prompts/`. Write targets as `Spd 1450, Sta 1150` and the
progress strip picks them up. **Edit goal** in the feed changes the goal until you pick a preset or
restart; it does not touch the files.

**Settings** are in `config.toml`, created from `config.example.toml` on first run: backend, models,
fallback, and which screens trigger a turn automatically.

Rough time to a full answer in testing: `claude` (sonnet) 5–9 s, `agy` (gemini-4-hydrogen-low)
16–18 s. A newer turn always cancels the one in progress.

## Limits

- **Not yet tested in the running game.** The hooked classes and packet fields were checked against
  the installed Global version's metadata, and the DLL was run under Wine against a fake host. A game
  update can still break either. Set `record_dir` in `config.toml` to save real packets, then replay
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
plugin is therefore only a forwarder, and the windows are a separate layer-shell app.

**Reusing adstratica's copilot daemon.** It could not be used directly: it is built around audio
sessions, waits for whole replies instead of streaming, and needs a token the plugin contract does
not send. These parts were ported here, and adstratica is unchanged: the CLI lockdown flags and empty
working directory, process cancellation, quota cooldown with fallback to the other CLI, and the SSE
fan-out.

**Safety.** The daemon listens on loopback and refuses requests from web pages. Request bodies can
hold login data: they are dropped unread, and only decoded career state ever reaches a CLI.

| Endpoint | Purpose |
|---|---|
| `POST /notify/request`, `/notify/response` | Raw MessagePack from the plugin |
| `GET /state`, `GET /events` | Current state; SSE stream |
| `POST /ask` | `{"question": "..."}` |
| `POST /prompt` | `{"preset": "x.md"}` or `{"text": "..."}`, plus `"run": true` |
| `POST /config` | `backend`, `model`, `auto_trigger`, `reset_session` |
| `POST /refresh`, `/screenshot`, `/ui` | Re-evaluate; capture; `{"toggle": "feed"}` |

## Develop

```sh
cd daemon && python -m pytest
cd plugin && cargo test && cargo build --release --target x86_64-pc-windows-gnu   # needs mingw-w64
```

To release, set the same version in `plugin/Cargo.toml` and `daemon/uma_coach/__init__.py`, commit,
then push a matching tag such as `v0.1.0`. The workflow tests, builds the DLL, and publishes a GitHub
release with checksums.
