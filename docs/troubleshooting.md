# Troubleshooting

On Windows, read `run.cmd` for `./run.sh` and `ctl.cmd` for `./ctl.sh`.

The Windows installer puts these, with `config.toml` and `prompts`, in `%LOCALAPPDATA%\Programs\UmaCoach`.

**Windows: the plugin is not connected.** Close the game and open **Connect Uma Coach to the game** in the
Start menu. It says what is missing. Hachimi-Edge must be installed and have been started once.

**Windows: the overlay is not visible over the game.** Switch the game to windowed or borderless mode.

**Windows: `claude is only installed as a script`.** Install the native version of Claude Code, or set
`UMA_COACH_CLAUDE_BIN` to a `claude.exe`. The same applies to `agy` with `UMA_COACH_AGY_BIN`.

**Nothing updates by itself.** Check that **Auto** is on in the recommendations window, and that the
screen's trigger is on in `config.toml`.

**The daemon gets no packets.** Open the Hachimi menu and look for the **Uma Coach** section, which
shows the connection status. If the section is missing, the DLL did not load: check that it is next to
the game's `.exe` and listed in `load_libraries`. If it is disconnected, check that `./run.sh` is running
and that both sides use the same port. Loading hachimi-httpforward-plugin as well makes one of them fail.

**An event or screen is missed.** The `./run.sh` terminal prints one line per career packet:

- No line: the game sent nothing the daemon recognises as career data.
- `-> no decision`: the packet arrived, but no choice was found in it.
- `-> event`: it was read correctly, so look at the feed for an agent error.

To investigate further, set `record_dir`, restart, reach the screen again, then replay the packets with
`python daemon/mock_turn.py --replay DIR`. Recorded packets are raw game data and may contain account
details, so do not share them unchecked.

**"Old advice" banner.** The advice is for an earlier screen. With Auto on it is replaced when the new
answer arrives; otherwise press Refresh.

**Names show as numbers.** The daemon did not find `master.mdb`. Set `master_mdb` in `config.toml`.

**`_system_base.md is missing or empty`.** That file is required. Restore it from git or the release.

**The agent fails or is slow.** Run `agy` or `claude` once in a terminal to check that it is logged in.
Try a faster model, or the other backend.

**A window is gone.** Run `./ctl.sh toggle all`, or restart `./run.sh`: every window is shown at start.

**New goal says the roster is not known.** Keep the coach running, then start the game or go back to its title
screen and enter again. The terminal then prints `roster saved`. If it does not, `uma_coach.dll` is probably
older than the coach: run the installer again, or copy the new one. As a fallback, point `legacy_data_dir` at a
folder with `umadump` files.

**A new goal has no legacies to borrow.** Add a uma.moe key under **New goal**. On Linux this also needs
`python-requests`.

**The port is taken.** Another daemon is still running. Stop it, or change `listen_port` and
`hachimi/uma_coach.json` together.
