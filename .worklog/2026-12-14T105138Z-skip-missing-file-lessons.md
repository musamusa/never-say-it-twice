**Their words:**

[pasted: rehearsal report that the Stop hook forced a lesson for `cat src/api/handlers.js` failing with "No such file or directory". Asks to narrow the Stop prompt to durable facts with a one-sentence reason, skip inbox lessons for missing-file reads in on_tool_result while still recording real failures, add a unit test, re-run tests and validate, commit the fix and the work-log entry, not push, not replace README.md; about 10 lines]

**What I did:**

- I rewrote the Stop prompt in `solution/hooks/hooks.json`. It now requires a save only for an agreed decision, a stated or corrected rule, or a failure that shows how the project is meant to be run. It returns ok for a cat, ls, head, tail or Read of a missing path. It asks for a one-sentence reason in Claude's own words, shows an example, and says never to copy the instructions back.
- In `nst.py` I added `missing_file_read`. A Read of a missing file, or a cat, ls, head, tail, less, more, stat, wc or file command whose error lines are all "No such file or directory", no longer adds an inbox lesson or a hint. It still counts violations.
- I added the table-driven test `test_only_real_failures_become_lessons`. It has three missing-file cases that are skipped and two real failures that are recorded: a wrong test command, and node failing on a missing module. 19 tests OK. `claude plugin validate solution` passed with warnings (no author, no LICENSE for directory submission).
- I committed the fix and this entry.

**Files changed:**

- solution/hooks/hooks.json
- solution/scripts/nst.py
- solution/scripts/test_nst.py
- .worklog/2026-12-14T105138Z-skip-missing-file-lessons.md

**Where it stands:** Done and committed, not pushed. The new Stop prompt has not been tried in a live rehearsal yet. README.md is still the challenge brief, by instruction.
