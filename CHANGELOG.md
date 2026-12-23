# Changelog

## 0.3.0 - 2026-12-23

### Added
- **Windows installer.** `UmaCoachSetup.exe` includes everything, needs no administrator rights, and
  connects the plugin to the game and Hachimi-Edge by itself. Updating keeps your settings and prompts.
- Windows support throughout: the overlay, `screenshot`, and finding the game in any Steam library.
  `run.cmd` and `ctl.cmd` match the Linux scripts.
- `ctl quit` closes the coach. `run.py setup` connects the plugin to the game.

### Changed
- Starting the coach a second time shows its windows again instead of opening another set.
- `run.sh` now calls `run.py`, which both systems share.

The plugin is unchanged apart from its version number.

## 0.2.0 - 2026-12-22

### Added
- Goal Plan window: standing advice from your goal (focus, races, bursts, skills to buy or avoid),
  driven by `prompts/_goal_plan.md`. New `plan_every_turns` setting, `ctl.sh plan` and `POST /plan`.
- With Auto on, a screen still without advice is tried again every `recheck_s` seconds, at most twice.
- The recommendations window says when its advice belongs to an earlier screen.
- The daemon prints one line per career packet, showing how it read the screen.
- Goal for a CM24 Special Week parent.
- Guides in `docs/`.

### Changed
- `prompts/_system_base.md` is now the system prompt for every goal, and is required.
- Goals can set exact targets with a `stat_targets` line.
- Removed the Mr. C.B., Super Creek and general parent-farming sample goals.

### Fixed
- Event choices queued behind another event were missed.
- Event effects could be shown against the wrong option. They are now left out when they cannot be matched.
- Windows closed in one session stayed hidden in the next.

The plugin is unchanged apart from its version number; a 0.1.0 `uma_coach.dll` keeps working.

## 0.1.0 - 2026-12-22

First version: Hachimi-Edge plugin, local daemon for `agy` and `claude`, and the Coach Recommendations
and Agent Live Feed windows. Tagged only, with no published release.
