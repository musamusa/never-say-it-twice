# never-say-it-twice: a project memory for Claude Code

A Claude Code plugin that learns a project while you work. It remembers what was agreed and why, and retires rules that stop being true. It brings a rule up only where it applies and learns from failed commands. When a rule keeps getting broken, it blocks the action instead of repeating the reminder.

Everything is plain Python 3 standard library (`solution/scripts/nst.py`): no dependencies, no install step.

## Install

From Claude Code, in any project:

```
/plugin marketplace add musamusa/never-say-it-twice
/plugin install never-say-it-twice@never-say-it-twice
```

Or in one step: `/plugin install never-say-it-twice --marketplace musamusa/never-say-it-twice`.

To try it from a clone without installing: `claude --plugin-dir /full/path/to/never-say-it-twice/solution`.

It needs `python3` on the PATH.

## What it does

| Job | How |
|---|---|
| Remember what was agreed, who said it, when and why | Each record keeps `text`, `why`, `source` (who said it, plus a short quote or the failed command) and `created_at`. The next session starts with the project-wide records and their reasons. |
| Know when a rule stops applying | A record can carry `retire_when`: `path_missing:rel/path`, `path_exists:rel/path` or `date:YYYY-MM-DD`. A scoped rule also retires when its path globs matched files once and match none anymore. A rule written for a folder that doesn't exist yet stays active. The retire reason is kept on the record. |
| Apply a rule only where it belongs | A record has `applies_to` globs. Project-wide records (`*`) go into CLAUDE.md. Scoped records stay out of it and are injected only when a prompt names a matching path, or when a tool call trips their check. |
| Learn from what went wrong | A failed command is scrubbed and queued in the inbox as a lesson candidate, and Claude is told to save it as a `lesson`. Reads of files that don't exist yet are ignored. |
| Keep the instructions clean | `add` upserts by topic. A record with the same topic words or the same check replaces the old one instead of adding a contradicting line. The CLAUDE.md block is at most 15 lines. |
| Stop a rule being broken again | A record can carry a deterministic check (`tool`, command `pattern`, `path_glob`). The first matching tool call gets a reminder. At the second, the record turns `blocked` and the PreToolUse hook denies the call with the rule and its reason. |

## How it works

| Hook | Runs | Does |
|---|---|---|
| SessionStart | `nst.py session-start` | Retires stale records, then gives Claude the project-wide records with why and source, a count of scoped ones, and any inbox entries no save covered yet. Also the `add` command to save new ones. |
| UserPromptSubmit | `nst.py on-prompt` | Scrubs the prompt and appends it to the inbox. Injects the scoped records whose `applies_to` matches a path named in the prompt. |
| PreToolUse (`Bash\|Edit\|Write`) | `nst.py pre-tool` | Runs each record's check against the call: reminder first, deny from the second match on. |
| PostToolUse (`Bash`), PostToolUseFailure | `nst.py on-tool-result` | Queues real failures as lesson candidates, and counts violations it sees after the fact. |
| Stop | prompt hook | Asks a model whether this turn agreed a decision, stated or corrected a rule, or hit a meaningful failure without saving it. If so, Claude gets one sentence telling it what to save. |

The `remember` skill tells Claude when and how to save. Claude saves with:

```bash
python3 "$CLAUDE_PLUGIN_ROOT/scripts/nst.py" add --type rule \
  --text "Do not edit src/web/legacy.tsx until the redesign is merged" \
  --why "The redesign branch rewrites it" \
  --source 'user: "leave that page alone until the redesign is merged"' \
  --applies-to "src/web/**" --tool Edit --path-glob "src/web/legacy.tsx" \
  --retire-when "path_missing:src/web/legacy.tsx"
python3 "$CLAUDE_PLUGIN_ROOT/scripts/nst.py" render
```

Other commands: `expire`, `render`, `list`.

## What it writes, and where

Only in the target project (`$CLAUDE_PROJECT_DIR`), never in the plugin folder:

| Path | What |
|---|---|
| `.never-twice/memory.json` | The records: id, type (decision, rule, lesson, block), text, why, source, created_at, applies_to, match, retire_when, status (active, retired, blocked), violations, plus retired_reason and seen_match. |
| `.never-twice/inbox.jsonl` | One line per prompt (`{ts, prompt}`) and per failed command, scrubbed. Raw material for lessons, and the backup when the Stop hook misses something. |
| `.never-twice/inbox.saved` | The inbox line count the last `render` covered, so session start lists only unsaved entries. |
| `CLAUDE.md` | Only the block between `<!-- never-say-it-twice:start -->` and `<!-- never-say-it-twice:end -->`, holding the project-wide records (at most 15 lines). The file is created if it is missing. Every other line is left alone. |

## Network and model calls

The plugin calls a model only through its one Stop prompt hook, which Claude Code runs inside the session on the user's own account. `nst.py` makes no network call of any kind.

## Secrets

Everything is scrubbed before it is written: records, inbox lines and the CLAUDE.md block. The scrubber redacts these:
- `sk-` keys, GitHub tokens, AWS `AKIA` keys, Bearer tokens and private keys;
- credentials inside URLs;
- password, token and api-key assignments, and `.env`-style `NAME=value` lines.

A record that is only a secret is not stored at all. Secrets are never kept between sessions.

## Develop

```bash
python3 -m unittest solution/scripts/test_nst.py
claude plugin validate solution
./check
```
