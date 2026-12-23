# Writing goals and prompts

A goal is a `.md` or `.txt` file in `prompts/`. Its name must not start with `_`. Pick it in the
overlay; after editing the active goal, pick it again to reload it.

The agent gets the whole file as plain text, so no layout is required. These parts are worth including:

| Part | Why |
|---|---|
| Trainee, course and role | The Goal Plan warns when the career's trainee does not match |
| Guardrails | Things to never do. The coach raises them as alerts |
| `stat_targets` | Drives the progress strip |
| Race schedule | Used for the Races section of the Goal Plan |
| Skill priorities, in order | Used on skill screens and in the Goal Plan |

## Example

```markdown
## Build Goal: Long pace chaser
- **Trainee:** Super Creek, Kyoto 3200m.

## Guardrails
1. Never train above 20% fail chance.

## Stats
Stamina first, then speed.
Set `stat_targets` in JSON to: `{"spd": 1100, "sta": 1100, "pow": 900, "gut": 600, "wit": 900}`.

## Skills, in order
1. Corner Recovery ○
2. Straightaway Recovery
```

The keys are `spd`, `sta`, `pow`, `gut` and `wit`, with whole numbers. You may leave some out.

## The two system prompts

| File | Used for | When an edit applies |
|---|---|---|
| `_system_base.md` | Turn-by-turn advice | Next turn, in a new agent session |
| `_goal_plan.md` | Goal Plan window | Next plan (press **⟳ Update**) |

Keep the `<RECOMMENDATION_JSON>` tags and field names in `_system_base.md`: the recommendations window
reads them. The daemon appends a few notes about its own data to both files (`INPUT_NOTES` in
`daemon/uma_coach/prompts.py`).
