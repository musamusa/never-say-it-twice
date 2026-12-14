"""Unit tests for nst.py. Standard library only: python3 -m unittest solution/scripts/test_nst.py"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nst  # noqa: E402

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nst.py")
# Fake secrets are built from pieces so the repo's own secret scan never sees a whole one.
FAKE_SK = "sk-" + "ant-" + "a1B2c3D4e5F6g7H8i9J0kLmN"
FAKE_GH = "ghp" + "_" + "A" * 36
FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def add_args(**kw):
    base = dict(type="rule", text="", why="", source="", applies_to=[], tool="", pattern="", path_glob="", retire_when="")
    return argparse.Namespace(**{**base, **kw})


class Project(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def touch(self, path):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        open(full, "w").close()

    def claude_md(self):
        with open(os.path.join(self.root, "CLAUDE.md")) as f:
            return f.read()

    def hook(self, cmd, data):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": self.root}
        p = subprocess.run([sys.executable, SCRIPT, cmd], input=json.dumps(data), capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None


class TestUpsert(Project):
    def test_same_topic_replaces(self):
        cases = [
            ("same words", dict(text="Use pnpm for installs"), dict(text="Always use pnpm for installs", why="lockfile")),
            ("same match", dict(text="Run tests with pnpm", tool="Bash", pattern="npm test"),
             dict(text="Tests run through make test", tool="Bash", pattern="npm test")),
        ]
        for name, first, second in cases:
            with self.subTest(name):
                nst.add(self.root, add_args(**first))
                nst.add(self.root, add_args(**second))
                records = nst.load(self.root)
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0].text, second["text"])
                os.remove(os.path.join(self.root, ".never-twice", "memory.json"))

    def test_different_topics_are_kept(self):
        nst.add(self.root, add_args(text="Use pnpm for installs"))
        nst.add(self.root, add_args(text="Dates are stored in UTC"))
        self.assertEqual(len(nst.load(self.root)), 2)


class TestSecrets(Project):
    def test_secret_only_record_is_not_stored(self):
        for text in (FAKE_SK, f"OPENAI_API_KEY={FAKE_SK}", f"my token: {FAKE_GH}", FAKE_AWS, "password is hunter2"):
            with self.subTest(text=text[:12]):
                self.assertIn("not stored", nst.add(self.root, add_args(text=text)))
                self.assertFalse(os.path.exists(os.path.join(self.root, ".never-twice", "memory.json")))

    def test_secret_is_redacted_from_a_real_record(self):
        nst.add(self.root, add_args(text="Deploy uses the staging account", why=f"key {FAKE_AWS} is staging only",
                                    source=f"user ran curl -H 'Authorization: Bearer {FAKE_GH}'"))
        with open(os.path.join(self.root, ".never-twice", "memory.json")) as f:
            stored = f.read()
        for secret in (FAKE_AWS, FAKE_GH):
            self.assertNotIn(secret, stored)
        self.assertIn("staging account", stored)

    def test_scrub_table(self):
        cases = [
            ("DB_PASSWORD=s3cr3t", "DB_PASSWORD=[redacted]"),
            ("export STRIPE_TOKEN='abc def'", "export STRIPE_TOKEN=[redacted]"),
            ("NODE_ENV=test npm test", "NODE_ENV=test npm test"),
            ("postgres://" + "admin:hunter2" + "@db/app", "postgres://[redacted]@db/app"),
            ("plain text stays", "plain text stays"),
        ]
        for raw, want in cases:
            with self.subTest(raw=raw):
                self.assertEqual(nst.scrub(raw), want)

    def test_prompt_inbox_is_scrubbed(self):
        self.hook("on-prompt", {"prompt": f"use this key {FAKE_SK} for the deploy"})
        with open(os.path.join(self.root, ".never-twice", "inbox.jsonl")) as f:
            self.assertNotIn(FAKE_SK, f.read())


class TestRender(Project):
    def test_scoped_rule_stays_out_of_claude_md(self):
        with open(os.path.join(self.root, "CLAUDE.md"), "w") as f:
            f.write("# My project\n\nHand-written line.\n")
        self.touch("src/web/page.tsx")
        nst.add(self.root, add_args(text="Commits follow Conventional Commits", applies_to=["*"]))
        nst.add(self.root, add_args(text="Web components use Tailwind classes", applies_to=["src/web/**"]))
        md = self.claude_md()
        self.assertIn("Conventional Commits", md)
        self.assertNotIn("Tailwind", md)
        self.assertIn("Hand-written line.", md)
        self.assertEqual(md.count(nst.START), 1)

    def test_scoped_rule_is_injected_only_for_its_path(self):
        self.touch("src/web/page.tsx")
        nst.add(self.root, add_args(text="Web components use Tailwind classes", applies_to=["src/web/**"]))
        hit = self.hook("on-prompt", {"prompt": "fix the header in src/web/page.tsx"})
        self.assertIn("Tailwind", hit["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(self.hook("on-prompt", {"prompt": "fix the parser in src/api/parse.py"}))


class TestExpire(Project):
    def test_path_missing_retires(self):
        self.touch("src/web/legacy.tsx")
        nst.add(self.root, add_args(text="Leave the legacy page alone until the redesign merges",
                                    retire_when="path_missing:src/web/legacy.tsx"))
        records = nst.load(self.root)
        self.assertEqual(nst.expire(self.root, records), [])
        os.remove(os.path.join(self.root, "src/web/legacy.tsx"))
        self.assertEqual(len(nst.expire(self.root, records)), 1)
        self.assertEqual(records[0].status, "retired")
        self.assertIn("no longer exists", records[0].retired_reason)

    def test_scoped_rule_retires_after_its_files_are_deleted(self):
        self.touch("src/old/a.py")
        nst.add(self.root, add_args(text="Old module uses tabs", applies_to=["src/old/**"]))
        nst.add(self.root, add_args(text="Everything is UTF-8", applies_to=["*"]))
        records = nst.load(self.root)
        self.assertEqual(nst.expire(self.root, records), [])
        self.assertTrue(records[0].seen_match)
        os.remove(os.path.join(self.root, "src/old/a.py"))
        retired = nst.expire(self.root, records)
        self.assertEqual([r.text for r in retired], ["Old module uses tabs"])

    def test_new_rule_for_empty_folder_stays_active(self):
        cases = [("missing folder", None), ("empty folder", "src/new")]
        for name, folder in cases:
            with self.subTest(name):
                if folder:
                    os.makedirs(os.path.join(self.root, folder), exist_ok=True)
                nst.add(self.root, add_args(text=f"New API handlers stay thin ({name})", applies_to=["src/new/**"]))
                records = nst.load(self.root)
                self.assertEqual(nst.expire(self.root, records), [])
                self.assertTrue(all(r.status == "active" for r in records))


class TestPreTool(Project):
    def test_second_violation_denies(self):
        nst.add(self.root, add_args(type="lesson", text="Tests run with pnpm test", why="npm test misses the workspace",
                                    tool="Bash", pattern="npm test"))
        call = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "npm test"}}
        first = self.hook("pre-tool", {**call, "tool_use_id": "t1"})["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", first)
        self.assertIn("pnpm test", first["additionalContext"])
        second = self.hook("pre-tool", {**call, "tool_use_id": "t2"})["hookSpecificOutput"]
        self.assertEqual(second["permissionDecision"], "deny")
        self.assertIn("npm test misses the workspace", second["permissionDecisionReason"])
        self.assertEqual(nst.load(self.root)[0].status, "blocked")

    def test_post_tool_does_not_count_the_same_call_twice(self):
        nst.add(self.root, add_args(text="Tests run with pnpm test", tool="Bash", pattern="npm test"))
        call = {"tool_name": "Bash", "tool_input": {"command": "npm test"}, "tool_use_id": "t1"}
        self.hook("pre-tool", {**call, "hook_event_name": "PreToolUse"})
        self.hook("on-tool-result", {**call, "hook_event_name": "PostToolUseFailure", "error": "Exit code 1\nboom"})
        self.assertEqual(nst.load(self.root)[0].violations, 1)

    def test_unrelated_call_prints_nothing(self):
        nst.add(self.root, add_args(text="Tests run with pnpm test", tool="Bash", pattern="npm test"))
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Bash", "tool_input": {"command": "ls"}}))


class TestToolResult(Project):
    def test_failure_becomes_scrubbed_lesson_candidate(self):
        out = self.hook("on-tool-result", {"hook_event_name": "PostToolUseFailure", "tool_name": "Bash",
                                           "tool_input": {"command": "make deploy"},
                                           "error": f"Exit code 2\nAPI_KEY={FAKE_SK} rejected"})
        self.assertIn("lesson", out["hookSpecificOutput"]["additionalContext"])
        with open(os.path.join(self.root, ".never-twice", "inbox.jsonl")) as f:
            entry = json.loads(f.readline())
        self.assertEqual(entry["command"], "make deploy")
        self.assertNotIn(FAKE_SK, entry["error"])

    def test_only_real_failures_become_lessons(self):
        cases = [
            ("cat of a missing file", "Bash", {"command": "cat src/api/handlers.js"},
             "Exit code 1\ncat: src/api/handlers.js: No such file or directory", False),
            ("ls of a missing folder", "Bash", {"command": "ls src/api"},
             "Exit code 1\nls: src/api: No such file or directory", False),
            ("Read of a missing file", "Read", {"file_path": "src/api/handlers.js"}, "File does not exist.", False),
            ("wrong test command", "Bash", {"command": "npm test"},
             "Exit code 1\nnpm error Missing script: \"test\"", True),
            ("missing file inside a real run", "Bash", {"command": "node src/api/server.js"},
             "Exit code 1\nError: Cannot find module 'src/api/handlers.js'", True),
        ]
        for name, tool, tool_input, error, recorded in cases:
            with self.subTest(name):
                inbox = os.path.join(self.root, ".never-twice", "inbox.jsonl")
                if os.path.exists(inbox):
                    os.remove(inbox)
                out = self.hook("on-tool-result", {"hook_event_name": "PostToolUseFailure", "tool_name": tool,
                                                   "tool_input": tool_input, "error": error})
                self.assertEqual(os.path.exists(inbox), recorded)
                self.assertEqual(out is not None, recorded)


class TestInboxReplay(Project):
    def session_context(self):
        return self.hook("session-start", {"source": "startup"})["hookSpecificOutput"]["additionalContext"]

    def test_unsaved_prompts_are_listed_until_render(self):
        self.hook("on-prompt", {"prompt": "from now on we deploy only on Tuesdays"})
        self.hook("on-tool-result", {"hook_event_name": "PostToolUseFailure", "tool_name": "Bash",
                                     "tool_input": {"command": "npm test"}, "error": "Exit code 1\nuse pnpm"})
        ctx = self.session_context()
        self.assertIn("deploy only on Tuesdays", ctx)
        self.assertIn("npm test", ctx)
        self.assertIn("Before other work", ctx)
        env = {**os.environ, "CLAUDE_PROJECT_DIR": self.root}
        subprocess.run([sys.executable, SCRIPT, "render"], check=True, env=env)
        self.assertNotIn("deploy only on Tuesdays", self.session_context())

    def test_secrets_are_not_listed(self):
        self.hook("on-prompt", {"prompt": f"OPENAI_API_KEY={FAKE_SK}"})
        self.hook("on-prompt", {"prompt": f"staging deploys use the key {FAKE_SK} from the vault"})
        ctx = self.session_context()
        self.assertNotIn(FAKE_SK, ctx)
        self.assertNotIn("OPENAI_API_KEY", ctx)
        self.assertIn("staging deploys", ctx)


class TestSessionStart(Project):
    def test_lists_project_wide_and_counts_scoped(self):
        self.touch("src/web/page.tsx")
        nst.add(self.root, add_args(text="Dates are stored in UTC", why="reports compare regions", source='user: "UTC only"'))
        nst.add(self.root, add_args(text="Web components use Tailwind classes", applies_to=["src/web/**"]))
        ctx = self.hook("session-start", {"source": "startup"})["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Dates are stored in UTC", ctx)
        self.assertIn("reports compare regions", ctx)
        self.assertIn("1 more records", ctx)
        self.assertNotIn("Tailwind", ctx)
        self.assertIn("add --type", ctx)


if __name__ == "__main__":
    unittest.main()
