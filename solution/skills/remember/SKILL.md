---
name: remember
description: Save project memory that survives sessions. Use when the user states or agrees a decision, states a rule ("always", "never", "leave X alone until..."), corrects an earlier rule, or when a command fails in a way that shows how the project really works.
---

# Remember it once

This project keeps its memory in `.never-twice/memory.json`, written by the never-say-it-twice plugin. Save a record before you end the turn when:

- the user states or agrees a **decision** ("we'll keep the REST API, no GraphQL");
- the user states a **rule** ("never edit generated files", "leave `src/web/legacy.tsx` alone until the redesign merges");
- the user **corrects** an earlier rule. Save it on the same topic and it replaces the old record;
- a **command failed** and the failure shows how the project works ("tests run with `pnpm test`, not `npm test`"). Save it as a lesson.

## The command

The script lives at `${CLAUDE_PLUGIN_ROOT}/scripts/nst.py`. The session-start context gives its full path, so use that path if the variable is not set in your shell.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/nst.py" add \
  --type rule \
  --text "Do not edit src/web/legacy.tsx until the redesign is merged" \
  --why "The redesign branch rewrites it; edits here cause merge conflicts" \
  --source 'user: "leave that page alone until the redesign is merged"' \
  --applies-to "src/web/**" \
  --tool Edit --pattern "" --path-glob "src/web/legacy.tsx" \
  --retire-when "path_missing:src/web/legacy.tsx"
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/nst.py" render
```

| Flag | What goes in it |
|---|---|
| `--type` | `decision`, `rule`, `lesson` (learned from a failure), or `block` (enforced from the start) |
| `--text` | the rule in one short line |
| `--why` | the reason. Always ask for it or infer it. A rule without a why gets broken |
| `--source` | who said it plus a short quote, or the failed command |
| `--applies-to` | path glob(s) where it matters, or `*` for project-wide. Only project-wide records go into CLAUDE.md. Scoped ones are injected by hooks when a prompt or tool call touches those paths |
| `--tool`, `--pattern`, `--path-glob` | a deterministic check for the **forbidden action**: the tool (`Bash`, `Edit`, `Write`), a substring of the command or edit, and a path glob. Example lesson: `--tool Bash --pattern "npm test"`. Leave all three empty when no exact check fits |
| `--retire-when` | empty, `path_missing:rel/path`, `path_exists:rel/path`, or `date:YYYY-MM-DD`. The record retires itself when this becomes true |

Never put a secret (key, token, password, `.env` value) in any flag. The script redacts secrets and refuses a record that is only a secret.

## What happens next

- A later session starts with the project-wide records and their reasons.
- A scoped record shows up only when a prompt or tool call touches its paths.
- When a tool call matches a record's check, Claude gets a reminder and the record counts a violation. **At the second violation the record becomes blocked, and the PreToolUse hook denies that action from then on**, with the rule and its reason.
- `python3 .../nst.py expire` retires records whose `retire_when` came true, or whose `applies_to` matched files once and matches none anymore. A rule written for a folder that does not exist yet stays active. `list` shows everything.
- Every prompt and failed command goes to `.never-twice/inbox.jsonl` (scrubbed). The next session start lists the entries that no `render` covered, so a decision the Stop hook missed is still saved. `render` marks them saved.
