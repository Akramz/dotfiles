#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
tp_dir = repo / "config/tp"
tp = [sys.executable, str(tp_dir / "tp_tui.py")]
home = Path(tempfile.mkdtemp())
os.environ.update(HOME=str(home), TMUX_TMPDIR=str(home))
os.environ.pop("TMUX", None)
sys.path.insert(0, str(tp_dir))
import tp_tui  # noqa: E402

now = time.time()


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stdout


def tmux(*args):
    return run(["tmux", *args]).strip()


def queue():
    return [line.split("\t") for line in run([*tp, "--queue"]).splitlines()]


def iso(ago):
    return datetime.fromtimestamp(now - ago, timezone.utc).isoformat().replace("+00:00", "Z")


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def write(path, entries):
    put(path, "".join(json.dumps(e) + "\n" for e in entries))


def msg(uuid, parent, kind, ago, text, **extra):
    m = {"role": kind, "content": text} if kind == "user" else \
        {"model": extra.pop("model", "claude-x"), "content": [{"type": "text", "text": text}]}
    return {"uuid": uuid, "parentUuid": parent, "type": kind, "timestamp": iso(ago), "message": m, **extra}


def claude(pid, entries):
    sid = f"s{pid}"
    put(home / f".claude/sessions/{pid}.json", json.dumps({"sessionId": sid, "cwd": "/tmp/x"}))
    if entries is not None:
        write(home / f".claude/projects/-tmp-x/{sid}.jsonl", entries)


def pi(pid, entries):
    session = home / f".pi/agent/sessions/{pid}.jsonl"
    put(home / f".pi/agent/pids/{pid}", str(session))
    if entries is not None:
        write(session, entries)


def pi_msg(uid, parent, role, ago):
    return {"type": "message", "id": uid, "parentId": parent, "timestamp": iso(ago),
            "message": {"role": role, "content": [{"type": "text", "text": "x"}]}}


sessions = {
    "run": ("esc to interrupt", "running", claude, [msg("a", None, "user", 60, "go")]),
    "bg": ("✻ Waiting for 1 background agent to finish", "running", claude,
           [msg("a", None, "user", 900, "go"), msg("b", "a", "assistant", 800, "ok")]),
    "ask": ("❯ 1. Yes", "waiting", claude, [msg("a", None, "user", 900, "go"), msg("b", "a", "assistant", 800, "ok")]),
    "done": ("", "ready", claude, [msg("a", None, "user", 3600, "go"), msg("b", "a", "assistant", 3500, "ok"),
                                    msg("c", "b", "user", 3000, "more"), msg("d", "c", "assistant", 2900, "ok")]),
    "pidone": ("", "ready", pi, [{"type": "session", "id": "s"}, pi_msg("m1", "s", "user", 200),
                                 pi_msg("m2", "m1", "assistant", 100)]),
    "cleared": ("", "new", claude, [msg("a", None, "user", 6000, "<command-name>/clear</command-name>"),
                                     msg("b", "a", "user", 6000, "<system-reminder>x</system-reminder>", isMeta=True),
                                     msg("c", "b", "assistant", 5000, "No response requested.", model="<synthetic>")]),
    "rewound": ("", "new", claude, [msg("a", None, "user", 7000, "go"), msg("b", "a", "assistant", 6900, "ok"),
                                     msg("c", None, "user", 6000, "<command-name>/model</command-name>")]),
    "fresh": ("", "new", claude, None),
    "pinew": ("", "new", pi, None),
    "shell": ("", "idle", None, None),
}
want = {name: st for name, (_, st, *_r) in sessions.items()}
try:
    for i, (name, (text, _, agent, entries)) in enumerate(sessions.items()):
        tmux(*(["-f", "/dev/null"] if i == 0 else []), "new-session", "-d", "-s", name,
             f"printf '{text}'; exec sleep 600")
        if agent:
            agent(tmux("display", "-p", "-t", f"={name}:", "#{pane_pid}"), entries)

    deadline = time.time() + 5
    got = queue()
    while {n: st for st, n, _ in got} != want and time.time() < deadline:
        got = queue()
    assert {n: st for st, n, _ in got} == want, got
    kinds = {n: a.__name__ if a else "-" for n, (_, _, a, _) in sessions.items()}
    assert {n: k for _, n, k in got} == kinds, got
    lane = [tp_tui.LANE_OF[st] for st, *_ in got]
    assert lane == sorted(lane, key=tp_tui.LANE_TITLES.index), got
    assert [n for st, n, _ in got if tp_tui.LANE_OF[st] == "YOUR MOVE"] == ["pidone", "ask", "done"], got
    assert run([*tp, "--next"]).strip() == "pidone"
    assert run([*tp, "--next", "pidone"]).strip() == "ask"
    found = [s for p in tp_tui.load_projects() for s in p.sessions]
    (today, today_wait), (yesterday, yesterday_wait) = tp_tui.scores(found, time.time())
    assert today + yesterday == 1 and 500 in (today_wait, yesterday_wait)
finally:
    tmux("kill-server")
print("tp: ok")
