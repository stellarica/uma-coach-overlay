# Configuration

Settings are in `config.toml`, copied from `config.example.toml` on first run. Restart `./run.sh`
(`run.cmd` on Windows) after editing it by hand. Changes made in the overlay apply at once and are written back to the file.
A setting missing from your file uses the default below.

| Setting | Default | Meaning |
|---|---|---|
| `backend` | `"agy"` | `"agy"` or `"claude"` |
| `agy_model`, `claude_model` | `""` | Model name; blank uses the CLI's own default |
| `fallback` | `true` | If the backend fails before answering, try the other one once |
| `auto_trigger` | `true` | The **Auto** switch: ask on every decision screen |
| `debounce_ms` | `500` | Wait for follow-up packets before asking |
| `turn_timeout_s` | `90` | Give up on an answer after this long |
| `recheck_s` | `5` | With Auto on, how often to look for a screen without advice; `0` = off |
| `plan_every_turns` | `6` | How often the Goal Plan is rewritten; `0` = only when asked |
| `listen_host`, `listen_port` | `"127.0.0.1"`, `4693` | Loopback addresses only |
| `active_prompt` | `""` | The goal in use, such as `"prompts/my_goal.md"` |
| `master_mdb` | `""` | Path to the game's `master.mdb`; blank finds it automatically |
| `record_dir` | `""` | Folder for raw career packets, for debugging |
| `legacy_data_dir` | `""` | Folder with `umadump` JSON files for new goals; blank uses the roster read at login |

`[triggers]` turns each kind of screen on or off for Auto: `training`, `event`, `race`, `skills`.

In Windows paths, use forward slashes or single quotes: `master_mdb = 'D:\Games\master.mdb'`.

To use fewer agent calls, set `plan_every_turns = 0`, turn off some triggers, or turn Auto off and
use the refresh hotkey.

## Commands

`./ctl.sh` (`ctl.cmd` on Windows) controls a running daemon:

| Command | Does |
|---|---|
| `toggle [recommendations\|feed\|plan\|all]` | Shows or hides windows |
| `quit` | Closes the windows and stops the daemon |
| `refresh` | Asks again about the current screen |
| `plan` | Rewrites the Goal Plan |
| `goal "objective"` | Builds a new goal with the legacy optimizer |
| `ask "question"` | Asks a follow-up question |
| `screenshot ["question"]` | Sends a capture of the game window |
| `backend agy\|claude` | Switches backend |
| `reset` | Starts a new agent session |
