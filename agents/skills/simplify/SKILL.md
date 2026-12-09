---
name: simplify
description: Clean up the changed code without changing what it does, using 4 parallel reviewer subagents, then apply the fixes. Use when the user runs /simplify.
argument-hint: "[target]"
---

# /simplify

Make the changed code simpler without changing what it does.

Review the target the user gave (a path, branch, commit range or PR). With no target, review `git diff HEAD` plus the untracked files. If there is no change, say so and stop.

Always send the review to four `reviewer` subagents in parallel, whatever the size of the diff. Give each one the repo path, the command that shows the diff, and one check:

- **Reuse**: new code that repeats something the codebase already has.
- **Simpler code**: extra state, copy-paste, deep nesting, dead code.
- **Wasted work**: repeated computation or I/O, steps that could run together, slow work on startup or hot paths.
- **Root cause**: a fix that patches a symptom where a deeper, more general change would do.

Each one returns `file:line`, the problem and the simpler form. If one finds a bug along the way, it reports that too.

Then fix what they found yourself. Skip a fix that would change behavior, reach well outside the diff, or looks wrong to you. Run the repo's fast checks.

End with what you fixed, what you skipped and why, any bugs the reviewers found, and how many subagents ran.
