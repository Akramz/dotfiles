#!/usr/bin/env python3
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
tp = [sys.executable, str(repo / "config/tp/tp_tui.py")]
hook = str(repo / "claude/hooks/tp_state.sh")
home = Path(tempfile.mkdtemp())
env = {**os.environ, "HOME": str(home), "TMUX_TMPDIR": str(home)}
env.pop("TMUX", None)
env.pop("TMUX_PANE", None)
state = home / ".cache/tp/state"


def run(cmd, extra=None, stdin=""):
    return subprocess.run(cmd, env={**env, **(extra or {})}, input=stdin,
                          capture_output=True, text=True)


def tmux(*args):
    return run(["tmux", *args]).stdout.strip()


def fire(session, name, stdin="{}"):
    run([hook, name], {"TMUX_PANE": tmux("display", "-p", "-t", f"={session}:", "#{pane_id}")}, stdin)


def queue():
    return [line.split("\t") for line in run([*tp, "--queue"]).stdout.splitlines()]


def until(want):
    deadline = time.time() + 5
    while (got := queue()) != want and time.time() < deadline:
        pass
    return got


screens = {"ask": "❯ 1. Yes", "done": "", "fresh": "", "run": "esc to interrupt", "old": ""}
try:
    for i, (name, text) in enumerate(screens.items()):
        tmux(*(["-f", "/dev/null"] if i == 0 else []), "new-session", "-d", "-s", name,
             f"printf '{text}'; exec sleep 60")

    fire("fresh", "new", '{"source": "startup"}')
    fire("old", "new", '{"source":"resume"}')
    fire("run", "running")
    fire("done", "running")
    fire("done", "ready")
    assert not (state / "old").exists()

    want = [["waiting", "ask"], ["ready", "done"], ["new", "fresh"], ["running", "run"], ["parked", "old"]]
    got = until(want)
    assert got == want, got
    assert run([*tp, "--next"]).stdout.strip() == "ask"
    assert run([*tp, "--next", "ask"]).stdout.strip() == "done"

    run(["tmux", "-C", "attach", "-t", "=done"])
    got = until([["waiting", "ask"], ["new", "fresh"], ["running", "run"], ["parked", "done"], ["parked", "old"]])
    assert [s for st, s in got if st == "parked"] == ["done", "old"], got

    fire("done", "running")
    log = (home / ".cache/tp/log").read_text().split("\t")
    assert log[1] == "done" and 0 <= int(log[2]) < 60, log
    assert (state / "done").read_text().startswith("running ")
finally:
    tmux("kill-server")
print("tp: ok")
