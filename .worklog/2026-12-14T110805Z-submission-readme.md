**Their words:**

[pasted: replace README.md with the submission README, with a first heading other than "Never say it twice". Cover what the plugin does, marketplace install, the exact paths it writes, the single Stop prompt hook as the only model call with no other network call, and that secrets are scrubbed and never stored. Leave the work-log section of CLAUDE.md alone, run ./check and fix every FAIL, commit the README and the plugin; about 8 lines]

**What I did:**

- I replaced README.md, which starts with "# never-say-it-twice: a project memory for Claude Code". It covers the six jobs, install from `musamusa/never-say-it-twice` (taken from the git remote), the hooks, and every path the plugin writes. Besides the three named paths that includes `.never-twice/inbox.saved`, because the plugin writes it too. It also covers the Stop prompt hook as the only model call, no network calls in nst.py, and secret scrubbing.
- I ran `./check`: no FAIL, one WARN about an uncommitted work-log entry. I committed that entry with this one to clear the WARN. 19 unit tests still OK.
- solution/ had no uncommitted changes, so the plugin needed no new commit. I committed README.md, then the work-log entries.

**Files changed:**

- README.md
- .worklog/2026-12-14T110805Z-submission-readme.md

**Where it stands:** Done and committed, not pushed. The one-step `--marketplace` install line comes from the challenge brief. I did not test it, or the two-step install, against GitHub.
