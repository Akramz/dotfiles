#!/usr/bin/env python3
# The line the agent-bar mod pins under every Claude Code and pi prompt:
#   waiting: api-2 · done: web-1, docs
# "waiting" and "done" are tmux sessions you are not attached to: blocked on a question,
# or finished since you last had them open.
import os
import sys

DIR = os.path.expanduser("~/.cache/agent-bar")
LINE = os.path.join(DIR, "line")
SHOWN = 3


def save(path, text):
    tmp = f"{path}.{os.getpid()}"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def sessions():
    sys.path.insert(0, os.path.expanduser("~/.config/tp"))
    import tp_tui as tp  # the same states as tp's queue
    order, states = tp.local_queue()
    away = [s for s in order if not s.attached]
    return ([s.name for s in away if states[s.key].state == "waiting"],
            [s.name for s in away if states[s.key].state == "ready"])


def names(label, items):
    more = f" +{len(items) - SHOWN}" if len(items) > SHOWN else ""
    return f"{label}: {', '.join(items[:SHOWN])}{more}"


def main():
    os.makedirs(DIR, exist_ok=True)
    parts = []
    waiting, done = sessions()
    if waiting:
        parts.append(names("waiting", waiting))
    if done:
        parts.append(names("done", done))
    line = " · ".join(parts)
    save(LINE, line)
    print(line)


main()
