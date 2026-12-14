#!/usr/bin/env python3
"""never-say-it-twice: a project memory for Claude Code that survives sessions.

All state lives in the target project, never in the plugin:
  .never-twice/memory.json   the records (decisions, rules, lessons, blocks)
  .never-twice/inbox.jsonl   scrubbed prompts and failed commands, raw material for lessons
  CLAUDE.md                  only a short block of project-wide records, between two markers

Hook commands read the hook JSON on stdin and print one JSON object (or nothing).
Python 3 standard library only, no network.
"""
import argparse
import datetime as dt
import fnmatch
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field

STATE_DIR = ".never-twice"
START = "<!-- never-say-it-twice:start -->"
END = "<!-- never-say-it-twice:end -->"
TYPES = ("decision", "rule", "lesson", "block")
TOOLS = ("", "Bash", "Edit", "Write")
LIVE = ("active", "blocked")  # blocked records are still in force, only stricter
BLOCK_AT = 2  # violations before a rule turns into a PreToolUse deny
MAX_BLOCK_LINES = 15
INBOX_SAVED = "inbox.saved"  # how many inbox lines the last `render` command covered
INBOX_SHOWN = 20  # most unsaved inbox entries listed at session start
SAME_TOPIC = 0.6  # word overlap at which two texts count as one topic
SKIP_DIRS = {".git", STATE_DIR, "node_modules", "__pycache__", ".venv", "venv"}
PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.abspath(__file__)

# ---------------------------------------------------------------- secrets

REDACTED = "[redacted]"
_SENSITIVE = r"[A-Za-z0-9_]*(?:passw(?:or)?d|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|credential)[A-Za-z0-9_]*"
_VALUE = r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,;]+)"
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----.*?(?:-----END[A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b[Bb]earer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),  # user:password@host in URLs
]
# name=value, name: value, "password is x", --password x: keep the name, drop the value.
ASSIGNMENT = re.compile(rf"(\b{_SENSITIVE}\b\"?(?:\s*[:=]\s*|\s+is\s+)|--{_SENSITIVE}[= ])({_VALUE})", re.I)
# A line that is nothing but NAME=value, the shape of a .env file.
ENV_LINE = re.compile(rf"^(\s*(?:export\s+)?[A-Z][A-Z0-9_]*=){_VALUE}\s*$", re.M)


def scrub(text):
    """Return text with every secret-looking value replaced by [redacted]."""
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    text = ASSIGNMENT.sub(lambda m: m.group(1) + REDACTED, text)
    return ENV_LINE.sub(lambda m: m.group(1) + REDACTED, text)


def only_secret(original, scrubbed):
    """True when scrubbing left too little real text to be worth keeping."""
    if original == scrubbed and REDACTED not in scrubbed:  # text from the inbox was scrubbed on the way in
        return False
    # The name in front of a redacted value ("API_KEY=", "my token:") carries no meaning either.
    rest = re.sub(r"\S*\s*" + re.escape(REDACTED), "", scrubbed)
    return len(re.sub(r"[^A-Za-z]", "", rest)) < 12


# ---------------------------------------------------------------- records


@dataclass
class Match:
    """A deterministic check for the action a record forbids, run with no model."""

    tool: str = ""
    pattern: str = ""
    path_glob: str = ""

    def empty(self):
        return not (self.tool or self.pattern or self.path_glob)


@dataclass
class Record:
    id: str
    type: str
    text: str
    why: str
    source: str
    created_at: str
    applies_to: list
    match: Match = field(default_factory=Match)
    retire_when: str = ""
    status: str = "active"
    violations: int = 0
    retired_reason: str = ""
    last_violation_id: str = ""  # stops pre-tool and post-tool counting one call twice
    seen_match: bool = False  # a scoped record retires for "no file matches" only after it matched a file once

    @staticmethod
    def from_dict(d):
        return Record(**{**d, "applies_to": d.get("applies_to") or ["*"], "match": Match(**(d.get("match") or {}))})

    def project_wide(self):
        return "*" in self.applies_to


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def state_path(root, name):
    return os.path.join(root, STATE_DIR, name)


def load(root):
    path = state_path(root, "memory.json")
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return [Record.from_dict(d) for d in json.load(f)["records"]]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"read {path}: {e}") from e


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def save(root, records):
    for r in records:
        r.text, r.why, r.source = scrub(r.text), scrub(r.why), scrub(r.source)
        r.match.pattern = scrub(r.match.pattern)
    data = {"records": [asdict(r) for r in records]}
    write_text(state_path(root, "memory.json"), json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def unsaved_inbox(root):
    """Inbox entries written after the last `render` command, the backup for what the Stop hook missed."""
    path = state_path(root, "inbox.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    entries = []
    for n, line in enumerate(lines[inbox_saved(root):], 1):
        try:
            entries.append(json.loads(line))
        except ValueError as e:
            raise RuntimeError(f"read {path} new line {n}: {e}") from e
    return entries


def inbox_saved(root):
    path = state_path(root, INBOX_SAVED)
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8") as f:
        text = f.read().strip()
    if not text.isdigit():
        raise RuntimeError(f"read {path}: expected a line count, got {text!r}")
    return int(text)


def mark_inbox_saved(root):
    path = state_path(root, "inbox.jsonl")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            write_text(state_path(root, INBOX_SAVED), f"{sum(1 for _ in f)}\n")


def append_inbox(root, entry):
    path = state_path(root, "inbox.jsonl")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    clean = {k: scrub(v) if isinstance(v, str) else v for k, v in entry.items()}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(clean, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- paths


def rel(root, path):
    """A project-relative path with forward slashes."""
    if root and os.path.isabs(path):
        path = os.path.relpath(path, root)
    path = path.replace(os.sep, "/")
    return path[2:] if path.startswith("./") else path


def glob_match(path, glob):
    """fnmatch, plus: ** also matches zero folders, and a plain folder covers what is inside it."""
    path, glob = rel("", path).strip("/"), rel("", glob.strip()).rstrip("/")
    if glob in ("*", "**"):
        return True
    if fnmatch.fnmatchcase(path, glob):
        return True
    if glob.startswith("**/") and fnmatch.fnmatchcase(path, glob[3:]):
        return True
    if glob.endswith("/**") and path == glob[:-3]:
        return True
    return path.startswith(glob + "/")


def mentions(path, glob):
    """A path in a prompt hits a glob when it matches it or names the folder the glob covers."""
    if glob_match(path, glob):
        return True
    prefix = re.split(r"[*?\[]", glob, maxsplit=1)[0].rstrip("/")
    return bool(prefix) and prefix == path.rstrip("/")


def paths_in(text, root):
    """Path-like words in free text: anything with a slash, or a name with a file extension."""
    found = []
    for word in re.findall(r"[\w./~@*-]+", re.sub(r"\w+://\S+", " ", text)):
        word = word.rstrip(".")
        if "/" not in word and not re.search(r"\w\.[A-Za-z0-9]{1,6}$", word):
            continue
        if word.startswith(root):
            word = word[len(root):].lstrip("/")
        found.append(rel("", word))
    return found


def project_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            yield rel(root, os.path.join(dirpath, name))


# ---------------------------------------------------------------- core


def topic_words(text):
    stop = {"a", "an", "the", "to", "of", "in", "on", "for", "and", "or", "is", "are", "be", "we", "use", "always",
            "never", "dont", "don", "do", "not", "must", "should", "only", "with", "it", "this", "that", "all", "instead"}
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in stop and len(w) > 1}


def same_topic(a, b):
    """How sure we are that two records talk about the same thing, 0..1."""
    if not a.match.empty() and a.match == b.match:
        return 1.0
    wa, wb = topic_words(a.text), topic_words(b.text)
    if not wa or not wb:
        return 1.0 if a.text.strip().lower() == b.text.strip().lower() else 0.0
    return len(wa & wb) / len(wa | wb)


def upsert(records, new):
    """Replace the record on the same topic, or append. Returns (record, created)."""
    best = max(records, key=lambda r: same_topic(r, new), default=None)
    if best is None or same_topic(best, new) < SAME_TOPIC:
        numbers = [int(r.id[1:]) for r in records if re.fullmatch(r"m\d+", r.id)]
        new.id = f"m{max(numbers, default=0) + 1}"
        records.append(new)
        return new, True
    corrected = best.text != new.text or best.status == "retired"
    best.text, best.why, best.source, best.match, best.applies_to = new.text, new.why, new.source, new.match, new.applies_to
    best.retire_when = new.retire_when or best.retire_when
    if corrected or new.type == "block":
        best.status, best.violations, best.retired_reason = new.status, 0, ""
    return best, False


def retire_reason(root, r, today, files):
    kind, _, arg = r.retire_when.partition(":")
    if kind == "path_missing" and not os.path.exists(os.path.join(root, arg)):
        return f"{arg} no longer exists"
    if kind == "path_exists" and os.path.exists(os.path.join(root, arg)):
        return f"{arg} now exists"
    if kind == "date" and today >= arg:
        return f"end date {arg} reached"
    if r.project_wide():
        return ""
    if has_files(r, files()):
        r.seen_match = True
        return ""
    if r.seen_match:  # a rule written ahead of its folder stays until that folder existed once
        return f"no file matches {', '.join(r.applies_to)} anymore"
    return ""


def has_files(r, files):
    return any(glob_match(f, g) for g in r.applies_to for f in files)


def expire(root, records, today=None):
    """Retire records whose condition came true. Returns the records retired now."""
    today = today or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    cache = []

    def files():  # walked once, and only if a scoped record needs it
        if not cache:
            cache.append(list(project_files(root)))
        return cache[0]

    retired = []
    for r in records:
        if r.status == "retired":
            continue
        reason = retire_reason(root, r, today, files)
        if reason:
            r.status, r.retired_reason = "retired", f"{reason} ({now()})"
            retired.append(r)
    return retired


def render(root, records):
    """Rewrite only the marked block in CLAUDE.md with the live project-wide records."""
    live = [r for r in records if r.status in LIVE and r.project_wide()]
    lines = []
    for r in live:
        line = f"- {r.text}" + (f" (why: {r.why})" if r.why else "")
        lines.append(scrub(line if len(line) <= 200 else line[:197] + "..."))
    if len(lines) > MAX_BLOCK_LINES:
        lines = lines[: MAX_BLOCK_LINES - 1] + [f"- ...and {len(live) - MAX_BLOCK_LINES + 1} more in {STATE_DIR}/memory.json"]
    block = "\n".join([START, *lines, END])
    path = os.path.join(root, "CLAUDE.md")
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
    i = text.find(START)
    j = text.find(END, i) if i >= 0 else -1
    if i >= 0 and j >= 0:
        new = text[:i] + block + text[j + len(END):]
    else:
        new = text + ("\n" if text and not text.endswith("\n") else "") + ("\n" if text else "") + block + "\n"
    if new != text:
        write_text(path, new)


def violates(root, r, tool, tool_input):
    """Run a record's match against one tool call."""
    m = r.match
    if m.empty() or (m.tool and m.tool != tool):
        return False
    if tool == "Bash":
        command = str(tool_input.get("command", ""))
        if not (m.pattern or m.path_glob):
            return False
        if m.pattern and m.pattern not in command:
            return False
        return not m.path_glob or any(glob_match(p, m.path_glob) for p in paths_in(command, root))
    if tool not in ("Edit", "Write"):
        return False
    if m.path_glob and not glob_match(rel(root, str(tool_input.get("file_path", ""))), m.path_glob):
        return False
    if m.pattern:
        return m.pattern in str(tool_input.get("new_string") or tool_input.get("content") or "")
    return bool(m.path_glob)


def count_violations(root, records, data):
    """Count a violation on each active record the call breaks. Returns all records it hits."""
    tool, tool_input, call_id = data.get("tool_name", ""), data.get("tool_input") or {}, data.get("tool_use_id", "")
    hits = [r for r in records if r.status in LIVE and violates(root, r, tool, tool_input)]
    for r in hits:
        if r.status != "active" or (call_id and r.last_violation_id == call_id):
            continue
        r.violations, r.last_violation_id = r.violations + 1, call_id
        if r.violations >= BLOCK_AT:
            r.status = "blocked"
    return hits


def describe(r):
    return f"{r.text}" + (f" Why: {r.why}" if r.why else "") + (f" Source: {r.source}" if r.source else "")


def add_command(script=SCRIPT):
    return (f'python3 "{script}" add --type <decision|rule|lesson|block> --text "..." --why "..." '
            '--source "<who>: \\"<short quote or failed command>\\"" --applies-to "<glob, or * for project-wide>" '
            '--tool "<Bash|Edit|Write or empty>" --pattern "<substring of the forbidden command or edit, or empty>" '
            '--path-glob "<glob of the forbidden path, or empty>" '
            '--retire-when "<empty | path_missing:rel/path | path_exists:rel/path | date:YYYY-MM-DD>"')


# ---------------------------------------------------------------- hooks


def one_line(text, limit=300):
    text = " ".join(scrub(str(text)).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def inbox_lines(entries):
    """Unsaved inbox entries as short, scrubbed lines; entries that are only a secret are left out."""
    lines = []
    for e in entries[-INBOX_SHOWN:]:
        if "prompt" in e:
            text = one_line(e["prompt"])
            if not only_secret(str(e["prompt"]), text):
                lines.append(f'- {e.get("ts", "")} user said: "{text}"')
        elif e.get("kind") == "failed_command":
            error = [l for l in str(e.get("error", "")).splitlines() if l.strip()]
            lines.append(f'- {e.get("ts", "")} failed {e.get("tool", "")} command `{one_line(e.get("command", ""), 150)}`: '
                         + one_line(error[-1] if error else "", 150))
    if len(entries) > INBOX_SHOWN:
        lines.insert(0, f"({len(entries) - INBOX_SHOWN} older entries are in {STATE_DIR}/inbox.jsonl)")
    return lines


def session_start(root, data):
    pending = inbox_lines(unsaved_inbox(root))  # read before anything renders
    records = load(root)
    retired = expire(root, records)
    if records:
        save(root, records)  # expire may also have noted seen_match
    if retired:
        render(root, records)
    wide = [r for r in records if r.status in LIVE and r.project_wide()]
    scoped = [r for r in records if r.status in LIVE and not r.project_wide()]
    lines = [f"This project keeps a memory in {STATE_DIR}/memory.json (never-say-it-twice plugin)."]
    if wide:
        lines.append("Project-wide decisions and rules:")
        lines += [f"- [{r.type}{', blocked' if r.status == 'blocked' else ''}] {describe(r)}" for r in wide]
    if scoped:
        lines.append(f"{len(scoped)} more records apply only to specific paths; they are shown when work touches those paths.")
    if retired:
        lines.append("Retired since last session: " + "; ".join(f"{r.text} ({r.retired_reason})" for r in retired))
    if pending:
        lines += ["", f"Not saved yet ({STATE_DIR}/inbox.jsonl): earlier prompts and failures that no render covered. "
                  "Before other work, save each one that states a decision, rule, correction of an old rule, or a lesson "
                  "with the add command below (skip ones that hold none), then run render, which marks them saved:", *pending]
    lines += [
        "",
        "How this project keeps its memory: before you end a turn in which the user agreed a decision, stated a rule, "
        "corrected an earlier rule, or a command failed in a way that shows how the project really works, save it with",
        f"  {add_command()}",
        f'and then run: python3 "{SCRIPT}" render',
        "(that script is $CLAUDE_PLUGIN_ROOT/scripts/nst.py). The same topic replaces the old record instead of adding one. "
        "--tool, --pattern and --path-glob describe the action the rule forbids; leave them empty when no exact check fits. "
        f"Use --applies-to with a path glob when a rule belongs to one folder. A rule broken {BLOCK_AT} times is blocked before the tool runs.",
    ]
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(lines)}}


def on_prompt(root, data):
    prompt = scrub(str(data.get("prompt", "")))
    if prompt.strip():
        append_inbox(root, {"ts": now(), "prompt": prompt})
    paths = paths_in(prompt, root)
    if not paths:
        return None
    hits = [r for r in load(root) if r.status == "active" and not r.project_wide()
            and any(mentions(p, g) for p in paths for g in r.applies_to)]
    if not hits:
        return None
    text = "Project memory for the paths in this request:\n" + "\n".join(
        f"- [{r.type}, applies to {', '.join(r.applies_to)}] {describe(r)}" for r in hits)
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}


def pre_tool(root, data):
    records = load(root)
    hits = count_violations(root, records, data)
    if not hits:
        return None
    save(root, records)
    blocked = [r for r in hits if r.status == "blocked"]
    if blocked:
        reason = "Blocked by project memory (never-say-it-twice), this rule was already broken before: " + " | ".join(
            f"{describe(r)} (violations: {r.violations})" for r in blocked
        ) + ". If the user says this rule is outdated, save the correction on the same topic with nst.py add."
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}
    text = "Project memory: this action goes against a recorded rule. " + " | ".join(
        f"{describe(r)} (violation {r.violations} of {BLOCK_AT}; at {BLOCK_AT} it is blocked)" for r in hits)
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}


def failure_text(data):
    """The error text of a failed call, or None when it did not fail."""
    if data.get("hook_event_name") == "PostToolUseFailure":
        return None if data.get("is_interrupt") else str(data.get("error", ""))
    response = data.get("tool_response")
    if isinstance(response, str):  # the docs: a failed call's tool_response is the error text
        return response
    if isinstance(response, dict) and not response.get("interrupted"):
        code = next((response[k] for k in ("exit_code", "exitCode", "returncode") if isinstance(response.get(k), int)), 0)
        if code:
            return f"Exit code {code}\n{response.get('stderr', '')}"
    return None


READ_COMMANDS = {"cat", "ls", "head", "tail", "less", "more", "stat", "wc", "file"}


def missing_file_read(tool, tool_input, error):
    """A read of a path that does not exist yet. It says nothing durable about the project, so it is no lesson."""
    if tool == "Read":
        return "does not exist" in error or "No such file or directory" in error
    words = str(tool_input.get("command", "")).split()
    if tool != "Bash" or not words or words[0] not in READ_COMMANDS:
        return False
    lines = [l for l in error.splitlines() if l.strip() and not l.startswith("Exit code")]
    return bool(lines) and all("No such file or directory" in l for l in lines)


def on_tool_result(root, data):
    event = data.get("hook_event_name") or "PostToolUse"
    tool_input = data.get("tool_input") or {}
    error = failure_text(data)
    context = []
    if error is not None and not missing_file_read(data.get("tool_name", ""), tool_input, error):
        command = tool_input.get("command") or tool_input.get("file_path") or ""
        append_inbox(root, {"ts": now(), "kind": "failed_command", "tool": data.get("tool_name", ""),
                            "command": str(command), "error": error[-1500:]})
        context.append("This command failed. If the failure shows how this project really works, save a lesson "
                       f"before ending the turn: python3 \"{SCRIPT}\" add --type lesson ... (same flags as always), then render.")
    records = load(root)
    hits = count_violations(root, records, data)
    if hits:
        save(root, records)
        context.append("Project memory: this call went against: " + " | ".join(describe(r) for r in hits))
    if not context:
        return None
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(context)}}


HOOKS = {"session-start": session_start, "on-prompt": on_prompt, "pre-tool": pre_tool, "on-tool-result": on_tool_result}


# ---------------------------------------------------------------- CLI


def project_root(data):
    """$CLAUDE_PROJECT_DIR, else the nearest folder up from cwd holding .never-twice or .git."""
    root = os.environ.get("CLAUDE_PROJECT_DIR")
    if not root:
        start = os.path.abspath(data.get("cwd") or os.getcwd())
        root = start
        while not (os.path.isdir(os.path.join(root, STATE_DIR)) or os.path.exists(os.path.join(root, ".git"))):
            parent = os.path.dirname(root)
            if parent == root:
                root = start
                break
            root = parent
    root = os.path.realpath(root)
    plugin = os.path.realpath(PLUGIN_ROOT)
    if root == plugin or root.startswith(plugin + os.sep):
        raise RuntimeError(f"refusing to write state into the plugin directory {plugin}; set CLAUDE_PROJECT_DIR")
    return root


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="nst.py", description="never-say-it-twice project memory")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("expire", "render", "list", *HOOKS):
        sub.add_parser(name)
    add = sub.add_parser("add", help="save a decision, rule, lesson or block; the same topic replaces the old record")
    add.add_argument("--type", required=True, choices=TYPES)
    add.add_argument("--text", required=True)
    add.add_argument("--why", default="")
    add.add_argument("--source", default="")
    add.add_argument("--applies-to", action="append", default=[], help="path glob, repeat or comma-separate; * = project-wide")
    add.add_argument("--tool", default="", choices=TOOLS)
    add.add_argument("--pattern", default="")
    add.add_argument("--path-glob", default="")
    add.add_argument("--retire-when", default="")
    args = parser.parse_args(argv)
    if args.cmd == "add" and args.retire_when:
        kind, _, arg = args.retire_when.partition(":")
        if kind not in ("path_missing", "path_exists", "date") or not arg:
            parser.error("--retire-when must be path_missing:rel/path, path_exists:rel/path or date:YYYY-MM-DD")
        if kind == "date":
            try:
                dt.date.fromisoformat(arg)
            except ValueError:
                parser.error(f"--retire-when date {arg!r} is not YYYY-MM-DD")
    return args


def add(root, args):
    text = scrub(args.text.strip())
    if not text or only_secret(args.text, text):
        return "not stored: the text is only a secret"
    globs = [g.strip() for a in args.applies_to for g in a.split(",") if g.strip()] or ["*"]
    new = Record(id="", type=args.type, text=text, why=scrub(args.why.strip()), source=scrub(args.source.strip()),
                 created_at=now(), applies_to=globs, match=Match(args.tool, args.pattern, args.path_glob),
                 retire_when=args.retire_when, status="blocked" if args.type == "block" else "active")
    records = load(root)
    record, created = upsert(records, new)
    if not record.project_wide():
        record.seen_match = has_files(record, list(project_files(root)))
    save(root, records)
    render(root, records)
    return f"{'added' if created else 'updated'} {record.id}: {record.text}"


def list_text(records):
    if not records:
        return "no records yet"
    rows = []
    for r in records:
        rows.append(f"{r.id} [{r.status}] {r.type} applies_to={','.join(r.applies_to)} violations={r.violations}: {r.text}")
        if r.retired_reason:
            rows.append(f"    retired: {r.retired_reason}")
    return "\n".join(rows)


def main(argv):
    args = parse_args(argv)
    if args.cmd in HOOKS:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        out = HOOKS[args.cmd](project_root(data), data)
        if out:
            print(json.dumps(out, ensure_ascii=False))
        return 0
    root = project_root({})
    if args.cmd == "add":
        print(add(root, args))
    elif args.cmd == "expire":
        records = load(root)
        retired = expire(root, records)
        if records:
            save(root, records)
        if retired:
            render(root, records)
        print("\n".join(f"retired {r.id}: {r.text} ({r.retired_reason})" for r in retired) or "nothing to retire")
    elif args.cmd == "render":
        render(root, load(root))
        mark_inbox_saved(root)
    elif args.cmd == "list":
        print(list_text(load(root)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # the edge: report on stderr, non-zero exit is a non-blocking hook error
        print(f"nst.py {' '.join(sys.argv[1:2])}: {e}", file=sys.stderr)
        sys.exit(1)
