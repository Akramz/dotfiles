---
name: code-review
description: Review the current diff, or a PR number, branch or path, for bugs, using parallel reviewer subagents. Pass --fix to apply the fixes after the review. Use when the user runs /code-review or /review.
argument-hint: "[target] [--fix]"
---

# /code-review

Find the real bugs in a change. Report only problems that were checked against the code.

## What to review

The target the user gave: a PR (`gh pr diff <n>`), a branch (`git diff <default branch>...<branch>`) or a path. With no target, review committed and uncommitted work: `git diff --merge-base origin/HEAD`. If there is no change, say so and stop.

## How

Always send the review to `reviewer` subagents in parallel, whatever the size of the diff. They look at the change with fresh eyes. You decide how many to send and how to split the work. Tell each one the repo path and the command that shows the diff; do not paste the diff. Useful splits: read every changed line for mistakes, check what the removed lines used to guarantee, trace the callers of changed functions, and check the change against the repo's `CLAUDE.md`, `AGENTS.md` and `REVIEW.md`.

Then merge findings that point at the same line and cause, and send one more round of reviewers, one per finding, to confirm it against the code. Drop what they refute.

## Report

Most severe first, one entry per finding:

    1. 🔴 path/to/file.ext:123 — What goes wrong and what sets it off. Fix: the change to make.

🔴 a bug this change adds or makes worse. 🟣 a bug that was already there. 🟡 a nit. If nothing survives, say "No findings." End with how many subagents ran.

With `--fix`, apply the fixes after the report and run the repo's fast checks. Without it, change nothing.
