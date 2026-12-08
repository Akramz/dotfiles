# `dotfiles`

I use this repo to keep my macOS and Linux setups consistent and easy to move
between machines. It manages my OS and app settings and installs the software
I use for personal projects and work.

A big part of the setup is working with coding agents: instructions, shared
skills, and settings for Claude Code and pi, plus tmux session management
across both CLIs.

Try the whole setup, take just the parts you need, or fork it and make it your own.

<p align="center">
  <img src="assets/akramz-files.png" alt="akramz . files — a quick terminal over a tmux window of three agents" width="70%">
</p>

## What a day looks like

- **ctrl+space, from anywhere.** A terminal drops down over whatever you are
  doing, using [Ghostty's quick terminal](config/ghostty/config).
  opt+shift+1..9 splits it into that many even panes, dropping idle shells
  first. ([`ghostty_panes.py`](home/bin/ghostty_panes.py))
- **`tp` is a queue of your agent chats.** Three lanes you fold with ←: *running*
  (yellow ◐), *your move* (red ▲ for a question, green ✓ for a stopped agent), and
  *empty* (blue ○ for a new or cleared chat, plus plain shells), folded at start. A chat
  stays in the queue until you clear or close it; tp reads that from the chat itself
  (Claude's and pi's per-process session files), so every session counts, old or new.
  Ctrl-X sweeps empty sessions older than 3 days. The header counts each state and
  keeps score: today's replies and their median wait, against yesterday.
  Shift+Ctrl+Down, from any session, jumps to the next waiting or ready one. Tab shows
  the project tree. Type to filter, Enter to jump in. Enter on a project lets you tick
  several sessions and opens them across the Ghostty splits, adding splits as needed.
  Sessions on your ssh hosts show up too, scanned in the background by the same code
  (tp sends itself over ssh), so a slow or stopped VM never holds up the list; Enter
  opens a VM session without an ssh step first.
  ([`tp_tui.py`](config/tp/tp_tui.py))
- **Agents survive a reboot.** Restart the Mac and every Claude and pi
  pane comes back in the same conversation, not a blank one.
  ([`agents.sh`](config/tmux-resurrect/agents.sh))
- **One skills folder for every agent.** Write a skill or a slash command once;
  Claude and pi both get it. ([`claude/skills`](claude/skills),
  [`claude/commands`](claude/commands))
- **Less typing in the shell.** `cd` and `z` list the new folder; `up` updates
  brew and Claude Code. A new shell starts in about 0.3 s.
  ([`home/.zshrc`](home/.zshrc))
- **One line under every Claude and pi prompt.** The tmux sessions you
  are not looking at that are *waiting* on you or *done* since you last had them
  open: `waiting: api-2 · done: docs`.
  ([`agent-bar`](claude/skills/agent-bar/hooks/register.ts),
  [`agent_bar.py`](home/bin/agent_bar.py))
- **The right GitHub account for each repo.** With two accounts signed in, `gh`
  picks the one with the most access to the repo a command is about, without
  switching the active account, so parallel agents don't trip over each other.
  `git push` and `git fetch` get the same account through the credential helper.
  ([`home/bin/gh`](home/bin/gh))
- **pi that feels like Claude Code.** [pi](https://pi.dev) runs Opus 5.5 at
  high effort on a GitHub Copilot seat, so it doesn't spend Claude budget. Small
  extensions give it what Claude Code has: `CLAUDE.md` with its `@` imports, the
  per-project memory, skills and plugins by their Claude names (`/push`, not
  `/skill:push`), plugin MCP servers, vim keys, sessions that name themselves,
  and the agent-bar line. It searches and reads the web through
  [Exa](https://exa.ai) ([`pi/mcp.json`](pi/mcp.json)). `pie name [dir]` starts
  it in tmux, like `cld`. ([`pi/`](pi))
- **pi gets Claude's security review and second pair of eyes.**
  [`security.ts`](pi/extensions/security.ts) ports Anthropic's
  `security-guidance` plugin: it warns on risky code as pi edits (pickle,
  `torch.load`, `yaml.load`, `shell=True`, `innerHTML`, …), and it has Opus
  review each commit, sending high-risk findings back to the agent. It reads the
  same `claude-security-guidance.md` rule files as Claude Code.
  [`heads-up.ts`](pi/extensions/heads-up.ts) works like Claude Code's "You should
  know": every 6 tool steps, and at the end of each reply that used tools, a
  side model flags the one thing you likely missed. These notes show in the chat
  but never reach the agent. It stays off in `pi -p` and subagents unless
  `PI_HEADS_UP=1`. `/heads-up on|off|now`.
  Tests: `node pi/tests/e2e.mjs`.
- **pi shares Claude's memory.** A rule tells pi where Claude Code keeps its
  per-project memory and how to add to it. ([`pi/memory.md`](pi/memory.md))
- **Agents browse out of sight.** Chrome DevTools MCP runs headless with a fresh
  profile per session, so two agents can browse at once and no window takes
  focus. Delete [`config/cd4a/config.json`](config/cd4a/config.json)'s `isolated`
  line to keep logins between sessions.
- **Keep your machine and the repo in sync.** Some apps replace a linked
  config with a regular file. `./install.sh doctor` detects this;
  `./install.sh pull` copies the changes back into the repo. `doctor` also
  checks that the tools still run: uv tools whose Python is gone, a deleted
  tmux socket, orphaned chrome-devtools-mcp processes.
- **Checked on every push.** [`verify.sh`](verify.sh) lints, then installs
  every link into a throwaway `$HOME` and runs `doctor` there, in a few
  seconds. CI runs it on macOS and Ubuntu.

A few useful skills:

| Skill | What it does |
|---|---|
| [`explainy`](claude/skills/explainy/SKILL.md) | explains a repo, folder or diff to a total beginner: big pictures, few words |
| [`pi`](claude/skills/pi/SKILL.md) | lets Claude hand a job to pi in a `delegated-<name>` tmux session you can attach to |
| [`hunk`](claude/skills/hunk/SKILL.md) | opens a live diff pane beside the agent |
| [`gog`](claude/skills/gog/SKILL.md) | lets agents read your Gmail, Calendar and Drive |

## Take just one piece

You don't need the whole setup.

**`tp`** (tmux, zsh, Python 3, no packages): copy
[`config/tp/tp_tui.py`](config/tp/tp_tui.py) to `~/.config/tp/` and the `tp`,
`_tp_new`, `_tp_new_remote`, `_tp_launch` and `pie` functions from [`home/.zshrc`](home/.zshrc) into your
`~/.zshrc` (ctrl-a in `tp` starts a pi session; point it at another agent in `tp`'s
`create` branch). The state tags read Claude Code's and pi's pane text; tune `WORKING_RE` and
`WAITING_RE` for other agents.

**Agents that resume after a reboot**: install
[TPM](https://github.com/tmux-plugins/tpm),
[tmux-resurrect](https://github.com/tmux-plugins/tmux-resurrect), and
[tmux-continuum](https://github.com/tmux-plugins/tmux-continuum), copy
[`agents.sh`](config/tmux-resurrect/agents.sh) into resurrect's
`save_command_strategies/`, copy
[`autostart.sh`](config/tmux-resurrect/autostart.sh) to `~/.tmux/`, then add (no
`@plugin` line for continuum: it stops restoring whenever any other tmux server runs, so
`autostart.sh` restores and calls its save script instead):

```tmux
set -g @resurrect-save-command-strategy 'agents'
set -g @resurrect-processes 'claude pi'
set -g @continuum-save-interval '5'
run '~/.tmux/plugins/tpm/tpm'
run -b '~/.tmux/autostart.sh'
```

**The ctrl+space terminal**: copy the quick-terminal block of
[`config/ghostty/config`](config/ghostty/config) into your Ghostty config and
give Ghostty Accessibility access. If the shortcut stops working, run
[`poke_ghostty.sh`](home/bin/poke_ghostty.sh).

## Install it all

> [!WARNING]
> Claude runs in auto mode, and pi without permission prompts. Read [Safety defaults](#safety-defaults)
> before you install.

```sh
xcode-select --install                    # Mac only; wait for it to finish
git clone https://github.com/Akramz/dotfiles.git ~/dotfiles
cd ~/dotfiles && ./install.sh
```

The first run creates `personal/`, a folder Git ignores, for your Git name and
email, a short profile the agents read, and your own aliases, apps, scripts,
and private skills. Fill in `personal/gitconfig` and `personal/profile.md`,
then run `./install.sh` again. [More on
`personal/`](personal.example/README.md).

Then follow [MANUAL.md](MANUAL.md) for sign-ins and settings that need manual
setup. Plan on about 45 minutes for the install and an hour for the manual steps.

- **Work machine?** `./install.sh --with-work` adds [`work/`](work): the
  Microsoft apps, the `workiq` skill and notes for a managed Mac. The machine
  remembers this choice for future installs.
- **Linux?** Run [`linux/setup.sh`](linux/setup.sh) instead (Debian/Ubuntu,
  passwordless sudo). It installs the prerequisites, then `install.sh`.
- **Day to day:** `./install.sh doctor` checks your setup, `./install.sh pull`
  copies changed configs back into the repo, and `./install.sh` syncs your
  machine with the repo. Every stage is safe to rerun, and anything replaced
  is backed up to `~/.dotfiles-backup/` first.
- `install.sh` asks before it changes macOS settings. `DOTFILES_YES=1` says
  yes for you.

## Safety defaults

These settings fit my workflow on my own machine. Review and adjust them
before using this setup.

| Where | What it does |
|---|---|
| `cld` in [`home/.zshrc`](home/.zshrc) | `claude --permission-mode auto`: a classifier approves routine actions; risky ones still ask. `cld test [dir]` starts it in dir (default: here); `cld test vm:dir` runs it in tmux on an ssh host (`vm:` alone is its `~`), survives disconnects, and reattaches when rerun. Dash args pass through: `cld test --chrome` gives the session browser tools |
| `pie` and ctrl-a in `tp` | `pi` on Opus 5.5 through GitHub Copilot. pi has no permission prompts: every tool call runs. It trusts every folder (`defaultProjectTrust` in [`pi/settings.json`](pi/settings.json)), so a repo's `.pi/` extensions load without asking |
| [`claude/settings.json`](claude/settings.json) | auto mode, `git push` allowed |
| [`vscode/settings.json`](vscode/settings.json) | agent tools auto-approved; every commit pushes; untrusted files open without asking |
| [`claude/init-submodules.sh`](claude/init-submodules.sh) | checks out submodules in every repo Claude opens, untrusted clones included |
| [MANUAL.md](MANUAL.md) | gives Ghostty and VS Code Full Disk Access |

## What's where

| Path | What it is |
|---|---|
| [`install.sh`](install.sh) | one script: install, `doctor`, `pull` |
| [`home/`](home) | zsh, tmux, and Git configs, plus small scripts for `~/bin` |
| [`config/`](config) | `tp`, the resurrect strategy, Ghostty, [Rex](https://www.superlogical.com/rex) |
| [`claude/`](claude) | agent instructions, settings, and skills (shared with pi) |
| [`pi/`](pi) | pi settings and the extensions that make it work like Claude Code |
| [`vscode/`](vscode) | its settings |
| `Brewfile.general`, `Brewfile.linux` | apps and tools for macOS, with a smaller set for Linux |
| [`personal.example/`](personal.example) | the template for your gitignored `personal/` |
| [`work/`](work) | installed only with `--with-work` |

To add a dotfile, put it in the repo and add one line to `LINKS_ALL` in
`install.sh`.

## Status

My personal setup, shared as-is. Issues are welcome, but I can't promise support.
Licensed under the MIT License; see [LICENSE](LICENSE).
