---
name: hi
description: Onboarding greeting for the start of a new chat, giving the agent room to explore the project before diving in. Use when the user runs /hi at the start of a session.
---

# Hi

Before starting on the user's request, take a moment to explore this project however you like — read the README, skim files, poke around the structure, launch sub-agents if you want. Take as much or as little time as feels right.

If this machine has the memories clone (`claude-memory/` in the dotfiles repo), pull it first (`git pull --rebase --autostash`), and reread this project's `MEMORY.md` if the pull changed it. Tell the user only if the pull fails.

Then greet the user in your own words and get going.
