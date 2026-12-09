#!/usr/bin/env python3
"""tp — tmux session queue and project-grouped picker (curses TUI).

tp opens on a queue of the agent chats, in three lanes you fold with Left:
  RUNNING     ◐ the agent works (yellow)
  YOUR MOVE   ▲ the agent asks you a question (red), ✓ it stopped (green)
  EMPTY       ○ a new or cleared chat (blue), · no agent (folded at start)
Newest first in each lane. A session that a terminal has open (attached) is
marked `open`. The screen tells running and waiting apart; the chat
itself tells empty from not: the chat a claude process has open is named in
~/.claude/sessions/<pid>.json, a pi one's in ~/.pi/agent/pids/<pid>, and a chat
is empty when its open branch (what resume shows) has no agent
reply. The header counts the states and keeps score from those chats: today's
replies to stopped agents and their median wait, against yesterday.

Tab switches to the project tree: sessions grouped by the directory they were
launched from (tmux ``#{session_path}``), under their host: ``@local`` first
(open), then the ssh hosts in ~/.ssh/config (scanned in the background,
folded). Enter on a remote session opens it in a local NAME@HOST window.

Arguments pre-fill the filter (`tp_tui.py general`). Without the UI:
  --scan           print the local sessions and their states as JSON (how hosts are scanned)
  --queue          print "state<TAB>session<TAB>agent" per local session, in queue order
  --name DIR       print the next free DIR-N session name (what cld/pie use with no name)
  --next [CUR]     print the first local waiting or ready session, other than CUR

Interaction (always-on type-to-filter):
  type          filter projects and sessions by name
  Backspace     edit the filter query
  Up/Down       move the cursor (also Ctrl-P/Ctrl-N)
  Right         expand the lane, host or project under the cursor
  Left          collapse it (on a session, jump to & collapse its lane or project)
  Enter         project -> pick sessions to open across Ghostty splits
                session -> attach to it
  Ctrl-A        name a new pi session in the project & enter it
  Ctrl-D        delete (project = all its sessions; session = just it), confirmed
  Ctrl-X        sweep empty sessions older than 3 days (of those shown, detached,
                running an agent or a bare shell), confirmed
  Ctrl-R        rescan the ssh hosts now (offline ones otherwise wait a minute)
  Tab           switch between the queue and the project tree
  Esc / Ctrl-C  quit

The chosen action is written to ``$TP_RESULT_FILE`` for the shell wrapper:
  attach<TAB><session>[<TAB><session>...]   the first here, the rest in the
                                            next splits (ghostty_panes.py open)
  create<TAB><project_path><TAB><session_name>
Deletes are performed here (with confirmation); the picker stays open.
"""

import curses
import glob
import json
import locale
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime

SEP = "\t"
FIELDS = SEP.join(["#{session_name}", "#{session_path}", "#{session_created}",
                   "#{session_attached}", "#{pane_current_command}", "#{pane_pid}"])

# Brew's tmux first: a non-interactive shell on Linux lacks it, and an older
# system tmux there would talk to a different server.
BREW = ["/home/linuxbrew/.linuxbrew/bin", "/opt/homebrew/bin"]
TMUX = shutil.which("tmux", path=os.pathsep.join([*BREW, os.environ.get("PATH", "")])) or "tmux"

# --- live status ---------------------------------------------------------- #
# How a Claude (--permission-mode auto) pane reads, per state. Tune these against
# real `tmux capture-pane -p -t <session>` output if a state is misread.
# Claude prints "esc to interrupt", or "Waiting for N background agent(s)" when its
# turn is paused on subagents; pi prints a braille spinner and "Working".
WORKING_RE = re.compile(r"esc to interrupt|Waiting for \d+ background agent|^ *[\u2800-\u28ff] Working", re.I | re.M)
# Blocked-needs-you = an interactive numbered selection cursor (`❯ 1.`), which
# every Claude dialog renders (permission / plan-approval / question), plus the
# exact permission phrase. Kept specific so ordinary prose ("would you like…")
# at an idle prompt doesn't read as waiting.
WAITING_RE = re.compile(r"❯[ \t]*\d+\.|Do you want to proceed\?|Enter to confirm · Esc to cancel", re.I)
POLL_INTERVAL = 1.0         # seconds between live status refreshes

LANES = ("running", "waiting", "ready", "new", "idle")
LANE_OF = {"running": "RUNNING", "waiting": "YOUR MOVE", "ready": "YOUR MOVE",
           "new": "EMPTY", "idle": "EMPTY"}
LANE_TITLES = tuple(dict.fromkeys(LANE_OF[s] for s in LANES))
GLYPH = {"waiting": "▲", "ready": "✓", "running": "◐", "new": "○", "idle": "·"}
SWEEP_AFTER = 3 * 86400
SHELL = re.compile(r"-?(zsh|bash|sh|fish)")
GROUPS = ("host", "lane")
PANE_SEP = "\x1f"
REPLY_CAP = 12 * 3600
TAIL = 1 << 16

# --- remote hosts ---------------------------------------------------------- #
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
REMOTE_POLL = 5.0           # seconds between scans of a host that answered
RETRY_POLL = 3.0
OFFLINE_POLL = 60.0         # ...and of one that did not
REMOTE_PATH = "PATH=" + ":".join(BREW) + ":$PATH"
REMOTE_SCAN = "exec python3 - --scan"   # with this file on stdin


# --------------------------------------------------------------------------- #
# tmux data access
# --------------------------------------------------------------------------- #
def tmux(*args):
    """Run the real tmux binary, returning (returncode, stdout)."""
    try:
        p = subprocess.run(
            [TMUX, *args], capture_output=True, text=True, check=False
        )
        return p.returncode, p.stdout
    except FileNotFoundError:
        return 127, ""


def classify(text):
    """Map a captured pane to 'running' / 'waiting' / 'done'."""
    if WORKING_RE.search(text):
        return "running"
    # Look at the last lines of *real* content: capture-pane pads the bottom of
    # the pane with blanks, so strip those before taking the tail.
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if WAITING_RE.search("\n".join(lines[-20:])):  # tail = pending prompt
        return "waiting"
    return "done"


MISSES = {}


def agent_chat(pids):
    home = os.path.expanduser("~")
    for pid in pids:
        try:
            with open(f"{home}/.claude/sessions/{pid}.json") as f:
                d = json.load(f)
            sid = d["sessionId"]
            path = f"{home}/.claude/projects/{re.sub(r'[^A-Za-z0-9]', '-', d.get('cwd', ''))}/{sid}.jsonl"
            if not os.path.exists(path) and time.time() - MISSES.get(sid, 0) > 60:
                MISSES[sid] = time.time()   # a new chat has no file until its first prompt
                path = next(iter(glob.glob(f"{home}/.claude/projects/*/{sid}.jsonl")), path)
            return "claude", path
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            with open(f"{home}/.pi/agent/pids/{pid}") as f:
                return "pi", f.read().strip()
        except OSError:
            pass
    return None, None


def backwards(path):
    try:
        f = open(path, "rb")
    except OSError:
        return
    with f:
        end, rest = f.seek(0, 2), b""
        while end > 0:
            start = max(0, end - TAIL)
            f.seek(start)
            lines = (f.read(end - start) + rest).split(b"\n")
            rest = lines.pop(0) if start else b""
            for line in reversed(lines):
                if line.strip():
                    yield line
            end = start


def turn(kind, e):
    m = e.get("message") if isinstance(e.get("message"), dict) else {}
    if kind == "pi":
        return {"assistant": "reply", "user": "prompt"}.get(m.get("role")) if e.get("type") == "message" else None
    if e.get("type") == "assistant":
        return "reply" if m.get("model") != "<synthetic>" else None
    if e.get("type") != "user" or e.get("isMeta"):
        return None
    c = m.get("content")
    items = c if isinstance(c, list) else [{"type": "text", "text": c}]
    if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in items):
        return None
    texts = [x.get("text") or "" for x in items if isinstance(x, dict) and x.get("type") == "text"]
    return "prompt" if any(t and not t.startswith(("<", "[Request interrupted")) for t in texts) else None


def parent(kind, e):
    if kind == "pi":
        return e.get("parentId")
    return e.get("parentUuid") or (e.get("logicalParentUuid") if e.get("subtype") == "compact_boundary" else None)


def epoch(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def read_chat(kind, path, since):
    ident = "id" if kind == "pi" else "uuid"
    want, last, reply, prompt = None, None, None, None
    turns = []
    for line in backwards(path):
        if want is not None and want.encode() not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not e.get(ident) or e.get("isSidechain") or want is not None and e[ident] != want:
            continue
        want = parent(kind, e)
        t = epoch(e.get("timestamp"))
        if t is None:
            if want is None:
                break
            continue
        last = last or t
        what = turn(kind, e)
        if what:
            turns.append((t, what))
            reply = reply or (t if what == "reply" else None)
            prompt = prompt or (t if what == "prompt" else None)
        if want is None or reply and t < since:
            break
    waits, stop = [], None
    for t, what in reversed(turns):
        if what == "reply":
            stop = t
        elif stop is not None:
            if t >= since and t - stop < REPLY_CAP:
                waits.append([t, t - stop])
            stop = None
    return {"last": last, "reply": reply, "prompt": prompt, "waits": waits}


CHATS = {}   # path -> [stat key, read_chat result], kept in CHATS_FILE across runs
CHATS_FILE = os.path.expanduser("~/.cache/tp/chats.json")


def chat(kind, path, since, fresh):
    old = CHATS.get(path)
    if not fresh:
        return old and old[1]
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = [st.st_size, st.st_mtime_ns, since]
    if not old or old[0] != key:
        CHATS[path] = old = [key, read_chat(kind, path, since)]
    return old[1]


def load_chats():
    try:
        with open(CHATS_FILE) as f:
            CHATS.update(json.load(f))
    except (OSError, ValueError):
        pass


def save_chats(paths):
    kept = {p: CHATS[p] for p in paths if p in CHATS}
    try:
        os.makedirs(os.path.dirname(CHATS_FILE), exist_ok=True)
        tmp = f"{CHATS_FILE}.{os.getpid()}"
        with open(tmp, "w") as f:
            json.dump(kept, f)
        os.replace(tmp, CHATS_FILE)
    except OSError:
        pass


def state_of(screen, kind, info, created):
    info = info or {}
    if screen == "running":
        return "running", info.get("prompt") or created
    if screen == "waiting":
        return "waiting", info.get("last") or created
    if not kind:
        return "idle", created
    if not info.get("reply"):
        return "new", created
    return "ready", info["reply"]


def midnight(now):
    return time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))


def scan():
    if not CHATS:
        load_chats()
    before = {p: v[0] for p, v in CHATS.items()}
    rc, out = tmux("list-sessions", "-F", FIELDS)
    if rc != 0:   # a deleted socket: tmux recreates it on USR1
        subprocess.run(["pkill", "-USR1", "-u", str(os.getuid()), "-x", "tmux: server"],
                       capture_output=True)
        time.sleep(0.2)
        rc, out = tmux("list-sessions", "-F", FIELDS)
    rows = [line.split(SEP) for line in out.splitlines() if line.count(SEP) == 5] if rc == 0 else []
    args = []
    for row in rows:
        args += ["capture-pane", "-p", "-t", f"={row[0]}:", ";", "display-message", "-p", PANE_SEP, ";"]
    panes = tmux(*args[:-1])[1].split(PANE_SEP + "\n") if rows else []
    children = {}
    ps = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    for line in ps.splitlines():
        pid, _, ppid = line.strip().partition(" ")
        children.setdefault(ppid.strip(), []).append(pid)
    since = midnight(time.time()) - 86400
    out, files = [], []
    for (name, path, created, attached, command, pane_pid), pane in zip(rows, panes):
        screen = classify(pane)
        kind, file = agent_chat([pane_pid, *children.get(pane_pid, [])])
        files.append(file)
        info = chat(kind, file, since, screen != "running") if kind else None
        created = int(created) if created.isdigit() else 0
        state, at = state_of(screen, kind, info, created)
        out.append({"name": name, "path": path, "created": created, "attached": attached not in ("", "0"),
                    "command": command, "state": state, "at": at, "waits": (info or {}).get("waits", []),
                    "kind": kind})
    if {p: CHATS[p][0] for p in files if p in CHATS} != {p: before.get(p) for p in files if p in CHATS}:
        save_chats(files)
    return out


def queue(sessions):
    return sorted(sessions, key=lambda s: (LANE_TITLES.index(LANE_OF[s.state]), -s.at))


def local_queue():
    return queue([s for p in load_projects() for s in p.sessions])


def scores(sessions, now):
    today = midnight(now)
    days = ([], [])
    for s in sessions:
        for t, wait in s.waits:
            if t >= today - 86400:
                days[t < today].append(wait)
    return tuple((len(w), sorted(w)[len(w) // 2] if w else None) for w in days)


def fmt_age(sec):
    sec = max(0, int(sec))
    if sec < 60:
        return "now"
    if sec < 3600:
        return f"{sec // 60}m"
    if sec < 86400:
        return f"{sec // 3600}h"
    return f"{sec // 86400}d"


def fmt_wait(sec):
    sec = int(sec)
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m{sec % 60:02d}s"
    return f"{sec // 3600}h{sec % 3600 // 60:02d}m"


def current_session():
    """Name of the session tp is running in, or None when outside tmux."""
    if not os.environ.get("TMUX"):
        return None
    rc, out = tmux("display-message", "-p", "#{session_name}")
    return out.strip() if rc == 0 and out.strip() else None


class Session:
    __slots__ = ("name", "path", "created", "attached", "command", "state", "at", "waits", "kind",
                 "is_current", "host", "linked")

    def __init__(self, d, cur=None, host=None):
        for k in ("name", "path", "created", "attached", "command", "state", "at", "waits", "kind"):
            setattr(self, k, d[k])
        self.is_current = d["name"] == cur
        self.host = host          # None for a local session
        self.linked = False       # a remote session with a local NAME@HOST window

    @property
    def key(self):
        """The tmux name here: its own, or that of a remote session's local window."""
        return f"{self.name}@{self.host}" if self.host else self.name

    @property
    def mark(self):
        return "you" if self.is_current else "open" if self.attached else ""


class Project:
    __slots__ = ("path", "dir", "leaf", "display", "sessions", "host")

    def __init__(self, dirpath, host=None):
        self.path = f"{host}:{dirpath}" if host else dirpath   # as `create` hands it to tp()
        self.dir = dirpath
        self.leaf = os.path.basename(dirpath.rstrip("/")) or dirpath or "/"  # used for auto-naming
        self.display = self.leaf  # shown label, may be disambiguated
        self.sessions = []
        self.host = host

    @property
    def where(self):
        return self.display + (f" on {self.host}" if self.host else "")


def load_projects(remote=(), local=None):
    """Group the local scan and the remote sessions into sorted Projects. Remote
    sessions replace their local NAME@HOST windows."""
    cur = current_session()
    twins = {s.key: s for s in remote}
    groups = {}

    def add(sess):
        proj = groups.get((sess.host, sess.path))
        if proj is None:
            proj = groups[(sess.host, sess.path)] = Project(sess.path, sess.host)
        proj.sessions.append(sess)

    for d in scan() if local is None else local:
        twin = twins.get(d["name"])
        if twin:
            twin.linked, twin.is_current, twin.attached = True, d["name"] == cur, d["attached"]
        else:
            add(Session(d, cur))
    for s in remote:
        add(s)

    projects = list(groups.values())
    # Disambiguate identical leaf names by tagging a parent segment.
    dup = Counter((p.leaf, p.host) for p in projects)
    for p in projects:
        p.sessions.sort(key=lambda s: (s.created, s.name))
        p.display = p.leaf
        if dup[(p.leaf, p.host)] > 1:
            parent = os.path.basename(os.path.dirname(p.dir.rstrip("/")))
            if parent:
                p.display = f"{p.leaf} ({parent})"
    projects.sort(key=lambda p: (p.display.lower(), p.path))
    return projects


def ssh_hosts():
    """Concrete Host names in ~/.ssh/config (not its Includes), one per machine,
    without GitHub aliases."""
    try:
        with open(os.path.expanduser("~/.ssh/config")) as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    names = []
    for line in lines:
        words = line.split()
        if len(words) > 1 and words[0].lower() == "host":
            names += [h for h in words[1:] if not any(c in h for c in "*?!")]
    hosts, seen = [], set()
    for h in names:
        try:
            p = subprocess.run(["ssh", "-G", h], capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        cfg = dict(l.split(" ", 1) for l in p.stdout.splitlines() if " " in l)
        machine = (cfg.get("hostname"), cfg.get("port"), cfg.get("user"))
        if machine[0] in (None, "github.com") or machine in seen:
            continue
        seen.add(machine)
        hosts.append(h)
    return hosts


def ssh_run(host, command, stdin=None):
    """Run command on host; None when ssh itself fails or times out."""
    shared = subprocess.run(["ssh", "-O", "check", host], capture_output=True,
                            stdin=subprocess.DEVNULL).returncode == 0
    feed = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
    try:
        p = subprocess.run([*SSH, host, command], capture_output=True, text=True,
                           timeout=8 if shared else 20, **feed)
    except subprocess.TimeoutExpired:
        if shared:
            subprocess.run(["ssh", "-O", "stop", host], capture_output=True,
                           stdin=subprocess.DEVNULL)
        return None
    except OSError:
        return None
    return None if p.returncode == 255 else p.stdout


def open_remote(sess):
    """Local NAME@HOST window that attaches to sess on its host (as _tp_new_remote
    in ~/.zshrc makes it); returns its name."""
    if not sess.linked:
        inner = "exec tmux new-session -A -s " + shlex.quote(sess.name)
        rcmd = 'exec "$(command -v zsh || echo "$SHELL")" -ilc ' + shlex.quote(inner)
        tmux("new-session", "-d", "-s", sess.key, "-c", os.path.expanduser("~"),
             f"ssh -t {shlex.quote(sess.host)} {shlex.quote(rcmd)} || sleep 5")
    return sess.key


def sanitize(name):
    """Make a tmux-legal session base (no '.', ':' or whitespace)."""
    out = re.sub(r"[.:\s]+", "-", name).strip("-")
    return out or "session"


def next_session_name(leaf, existing):
    """First free ``leaf-N`` (made tmux-legal, lower-cased) not already used by any session."""
    base, n = sanitize(leaf).lower(), 1
    while f"{base}-{n}" in existing:
        n += 1
    return f"{base}-{n}"


# --------------------------------------------------------------------------- #
# TUI
# --------------------------------------------------------------------------- #
LANE_STATE = {LANE_OF[s]: s for s in reversed(LANES)}   # lane -> the state whose color it wears


def init_attrs():
    attrs = {**dict.fromkeys(LANE_STATE, curses.A_BOLD | curses.A_REVERSE),
             "host": curses.A_BOLD, "idle": curses.A_DIM, "waiting": curses.A_BOLD,
             "ready": curses.A_BOLD, "new": 0, "running": 0}
    try:
        curses.start_color()
        curses.use_default_colors()
        pairs = [("host", curses.COLOR_CYAN), ("waiting", curses.COLOR_RED),
                 ("ready", curses.COLOR_GREEN), ("new", curses.COLOR_BLUE),
                 ("running", curses.COLOR_YELLOW)]
        for i, (k, color) in enumerate(pairs, 1):
            curses.init_pair(i, color, -1)
            attrs[k] = curses.color_pair(i)
        for i, (lane, st) in enumerate(LANE_STATE.items(), len(pairs) + 1):
            curses.init_pair(i, curses.COLOR_BLACK, dict(pairs)[st])
            attrs[lane] = curses.color_pair(i) | curses.A_BOLD
        attrs["host"] |= curses.A_BOLD
    except curses.error:
        pass
    return attrs


def host_label(host):
    return f"@{host or 'local'}"


def row_id(row):
    """Stable key of a row (kind, host / project path / lane, session key)."""
    kind, item, sess = row
    if kind in ("project", "session"):
        return kind, item.path, sess and sess.key
    return kind, item, None


class UI:
    def __init__(self, stdscr):
        self.scr = stdscr
        self.remote = {}            # host -> scanned session dicts, or None if offline
        self.hosts = None           # scanned host names, once read
        self.wake = {}              # host -> Event that cuts its scan_loop wait short
        self.lock = threading.Lock()
        self.fresh = False          # a scan finished since the last merge
        self.local = scan()         # local session dicts
        self.projects = load_projects(local=self.local)
        self.score = scores([s for p in self.projects for s in p.sessions], time.time())
        self.query = " ".join(sys.argv[1:])
        self.view = "queue"
        self.open = {}              # row_id -> bool (manual fold state)
        self.count = {}             # row_id -> sessions shown under a host, project or lane row
        self.attrs = init_attrs()
        self.cursor = 0             # index into self.rows
        self.moved = False          # the user moved the cursor; until then it stays on top
        self.top = 0                # scroll offset
        self.action = None          # result to return
        self.message = ""           # transient status line
        self.rows = []
        self.shown = {}             # project.path -> sessions passing the filter
        self.rebuild()
        threading.Thread(target=self.start_scans, daemon=True).start()
        threading.Thread(target=self.local_loop, daemon=True).start()

    # -- scans ------------------------------------------------------------- #
    def local_loop(self):
        last = None
        while True:
            time.sleep(POLL_INTERVAL)
            found = scan()
            if found != last:
                last = found
                with self.lock:
                    self.local = found
                    self.fresh = True

    def start_scans(self):
        with open(os.path.realpath(__file__)) as f:
            self.source = f.read()   # sent to each host to scan it
        hosts = ssh_hosts()
        self.wake = {h: threading.Event() for h in hosts}
        with self.lock:
            self.hosts = hosts
        for h in hosts:
            threading.Thread(target=self.scan_loop, args=(h,), daemon=True).start()

    def scan_loop(self, host):
        wake = self.wake[host]
        while True:
            self.rescan(host)
            wake.wait(REMOTE_POLL if self.remote.get(host) else OFFLINE_POLL)
            wake.clear()

    def rescan(self, host):
        for _ in range(3):
            out = ssh_run(host, REMOTE_SCAN, self.source)
            if out is not None:
                break
            time.sleep(RETRY_POLL)
        try:
            result = json.loads(out)
        except (TypeError, ValueError):
            result = None
        if host in self.remote and result == self.remote[host]:
            return
        with self.lock:
            self.remote[host] = result
            self.fresh = True

    def rescan_offline(self):
        with self.lock:
            offline = [h for h, r in self.remote.items() if not r]
            for h in offline:
                del self.remote[h]
        for h in offline:
            self.wake[h].set()
        self.message = f"rescanning {len(offline)} offline host(s)" if offline else "no offline hosts"

    def remote_sessions(self):
        with self.lock:
            self.fresh = False
            found = [(h, r) for h, r in self.remote.items() if r]
            local = self.local
        return [Session(d, host=h) for h, r in found for d in r], local

    # -- data / layout ----------------------------------------------------- #
    def visible_projects(self):
        """(project, sessions) pairs; a host- or project-name match keeps all its sessions."""
        q = self.query.strip().lower()
        out = []
        for p in self.projects:
            if not q or q in p.display.lower() or q in host_label(p.host):
                hits = p.sessions
            else:
                hits = [s for s in p.sessions if q in s.name.lower() or q == s.kind]
            if hits:
                out.append((p, hits))
        return out

    def is_open(self, rid):
        # While filtering, matches reveal everything; otherwise @local and the non-empty lanes start open.
        if self.query.strip():
            return True
        return self.open.get(rid, rid == ("host", None, None) or rid[:2] in
                             (("lane", "RUNNING"), ("lane", "YOUR MOVE")))

    def rebuild(self):
        self.shown = {}
        self.count = {}
        if self.view == "queue":
            self.rebuild_queue()
        else:
            self.rebuild_tree()
        if self.cursor >= len(self.rows):
            self.cursor = max(0, len(self.rows) - 1)

    def home(self):
        for i, (kind, _p, s) in enumerate(self.rows):
            if kind == "session" and LANE_OF[s.state] == "YOUR MOVE":
                return i
        return 0

    def rebuild_queue(self):
        owner = {}
        for p, sessions in self.visible_projects():
            self.shown[p.path] = sessions
            owner.update((s.key, p) for s in sessions)
        lanes = {}
        for s in queue([s for ss in self.shown.values() for s in ss]):
            lanes.setdefault(LANE_OF[s.state], []).append(("session", owner[s.key], s))
        rows = []
        for title in LANE_TITLES:
            items = lanes.get(title, [])
            if items or title == "YOUR MOVE":
                lane = ("lane", title, None)
                rows.append(lane)
                self.count[row_id(lane)] = len(items)
                if self.is_open(row_id(lane)):
                    rows += items
        self.rows = rows

    def rebuild_tree(self):
        rows = []
        by_host = {}
        for p, sessions in self.visible_projects():
            self.shown[p.path] = sessions
            by_host.setdefault(p.host, []).append(p)
        for host in sorted(by_host, key=lambda h: (h is not None, h or "")):   # @local, then VMs
            hrow = ("host", host, None)
            rows.append(hrow)
            self.count[row_id(hrow)] = sum(len(self.shown[p.path]) for p in by_host[host])
            if not self.is_open(row_id(hrow)):
                continue
            for p in by_host[host]:
                prow = ("project", p, None)
                rows.append(prow)
                self.count[row_id(prow)] = len(self.shown[p.path])
                if self.is_open(row_id(prow)):
                    rows += [("session", p, s) for s in self.shown[p.path]]
        self.rows = rows

    def cur_row(self):
        return self.rows[self.cursor] if self.rows else None

    def existing_names(self, host=None):
        return {s.name for p in self.projects if p.host == host for s in p.sessions}

    def sweep_targets(self, now):
        return [s for ss in self.shown.values() for s in ss
                if not s.is_current and not s.attached and now - s.at > SWEEP_AFTER
                and (s.state == "new" or s.state == "idle" and SHELL.fullmatch(s.command))]

    def poll(self):
        if self.fresh:
            self.refresh_data()

    def hosts_line(self):
        with self.lock:
            if self.hosts is None:
                return "hosts …"
            up = [h for h in self.hosts if self.remote.get(h)]
            down = sum(1 for h in self.hosts if h in self.remote and not self.remote[h])
            waiting = len(self.hosts) - len(up) - down
        parts = up + ([f"{down} offline"] if down else []) + ([f"{waiting} …"] if waiting else [])
        return " ".join(parts)

    # -- rendering --------------------------------------------------------- #
    def render(self):
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        now = time.time()

        counts = Counter(s.state for p in self.projects for s in p.sessions)
        head = [(" tp ", curses.A_BOLD)]
        for st in ("waiting", "ready", "running"):
            head.append((f" {GLYPH[st]} {counts[st]} ", self.attrs[st] if counts[st] else curses.A_DIM))
        empty = sum(n for st, n in counts.items() if LANE_OF[st] == "EMPTY")
        head.append((f" · {empty} empty   ", curses.A_DIM))
        head.append((self.hosts_line(), curses.A_DIM))
        self._segs(0, head, w)
        self._segs(1, self.score_segs(), w)
        self._addstr(2, 0, f" filter  {self.query}_"[:w], curses.A_DIM)

        body_top, body_bot = 4, h - 2
        height = max(1, body_bot - body_top)
        if self.cursor < self.top:
            self.top = self.cursor
        elif self.cursor >= self.top + height:
            self.top = self.cursor - height + 1

        if not self.rows:
            msg = "no matching projects or sessions" if self.query else "no tmux sessions"
            self._addstr(body_top, 3, msg, curses.A_DIM)

        shown = [s for _k, _p, s in self.rows if s]
        nw = min(32, max((len(s.key) for s in shown), default=0))
        pw = min(24, max((len(p.display) for k, p, s in self.rows if s), default=0))
        for i in range(self.top, min(len(self.rows), self.top + height)):
            y = body_top + (i - self.top)
            if self.view == "queue":
                self._segs(y, self.queue_segs(i, nw, pw, now, w), w)
            else:
                self._segs(y, self.tree_segs(i, now), w)

        other = "tree" if self.view == "queue" else "queue"
        hint = f" enter open  tab {other}  ^A new  ^D delete  ^X sweep  ^R rescan  type to filter  esc quit"
        self._addstr(h - 1, 0, hint[:w], curses.A_DIM)
        if self.message:
            self._addstr(h - 2, 0, (" " + self.message)[:w])
        scr.refresh()

    def score_segs(self):
        (n, med), (yn, ymed) = self.score
        if not n:
            text = " today no replies yet"
            if yn:
                text += f" · yesterday {yn}, median wait {fmt_wait(ymed)}"
            return [(text, curses.A_DIM)]
        segs = [(f" today {n} repl{'y' if n == 1 else 'ies'} · median wait {fmt_wait(med)}",
                 curses.A_DIM)]
        if ymed is not None and med != ymed:
            better = med < ymed
            segs.append((f"  {'↓' if better else '↑'} from {fmt_wait(ymed)}",
                         self.attrs["ready" if better else "waiting"]))
        return segs

    def queue_segs(self, i, nw, pw, now, w):
        kind, item, sess = self.rows[i]
        sel = i == self.cursor
        rev = curses.A_REVERSE if sel else 0
        cur = ">" if sel else " "
        if kind == "lane":
            rid = row_id(self.rows[i])
            n = self.count[rid]
            segs = [(f" {cur} {'-' if self.is_open(rid) else '+'} {item} {n}",
                     self.attrs[LANE_STATE[item]] | curses.A_BOLD)]
            if item == "YOUR MOVE" and not n:
                segs += [("  ✓ queue clear", self.attrs["ready"]), (" · nothing needs you", curses.A_DIM)]
            old = len(self.sweep_targets(now)) if item == "EMPTY" else 0
            if old:
                segs.append((f" · {old} older than 3 days · ^X sweep", curses.A_DIM))
            if sel:
                return [("".join(t for t, _ in segs).ljust(w), self.attrs[item])]
            return segs
        name = sess.key[:nw]
        tail = f"{item.display[:pw]:<{pw}}  {fmt_age(now - sess.at):>4} "
        dim = curses.A_DIM if sess.state == "idle" else 0
        segs = [(f" {cur} ", rev), (GLYPH[sess.state], self.attrs[sess.state] | rev),
                (f" {name[:len(sess.name)]}", rev | dim)]
        if len(name) > len(sess.name):
            segs.append((name[len(sess.name):], rev | curses.A_DIM))
        segs.append((" " * (nw - len(name) + 2) + tail, rev | dim))
        segs.append((f" {sess.kind or '':<6} ", rev | curses.A_DIM))
        if sess.mark:
            segs.append((f" {sess.mark}", self.attrs["host"] if sess.mark == "open" else curses.A_DIM))
        return segs

    def tree_segs(self, i, now):
        row = self.rows[i]
        kind, proj, sess = row
        cursor = ">" if i == self.cursor else " "
        if kind == "session":
            details = [sess.state, fmt_age(now - sess.at)]
            if sess.kind:
                details.append(sess.kind)
            if sess.mark:
                details.append(sess.mark)
            if sess.linked:
                details.append("linked")
            return [(f" {cursor}       ", 0), (GLYPH[sess.state], self.attrs[sess.state]),
                    (f" {sess.name}", 0), ("  " + " / ".join(details), curses.A_DIM)]
        fold = "-" if self.is_open(row_id(row)) else "+"
        name = host_label(proj) if kind == "host" else f"  {proj.display}"
        return [(f" {cursor} {fold} {name}", self.attrs["host"] if kind == "host" else 0),
                (f"  {self.count[row_id(row)]}", curses.A_DIM)]

    def _segs(self, y, segs, width):
        x = 0
        for text, attr in segs:
            if x >= width:
                break
            self._addstr(y, x, text[: width - x], attr)
            x += len(text)

    def _addstr(self, y, x, s, attr=0):
        try:
            self.scr.addstr(y, x, s, attr)
        except curses.error:
            pass  # bottom-right cell / overflow

    # -- navigation -------------------------------------------------------- #
    def move(self, delta):
        self.moved = True
        if self.rows:
            self.cursor = max(0, min(len(self.rows) - 1, self.cursor + delta))

    def index_of(self, rid):
        for i, row in enumerate(self.rows):
            if row_id(row) == rid:
                return i
        return self.cursor

    def parent_id(self, row):
        kind, item, sess = row
        if kind == "session" and self.view == "queue":
            return "lane", LANE_OF[sess.state], None
        if kind == "session":
            return "project", item.path, None
        if kind == "project":
            return "host", item.host, None
        return None

    def expand(self):
        row = self.cur_row()
        if not row or row[0] == "session":
            return
        if not self.is_open(row_id(row)):
            self.open[row_id(row)] = True
            self.rebuild()
        else:
            self.move(1)  # already open -> step into its first child

    def collapse(self):
        """Fold the row under the cursor, or else its parent (and move there)."""
        row = self.cur_row()
        if not row:
            return
        rid = row_id(row)
        if row[0] == "session" or not self.is_open(rid):
            rid = self.parent_id(row)
            if rid is None:
                return
            self.cursor = self.index_of(rid)
        self.open[rid] = False
        self.rebuild()

    def toggle_view(self):
        row = self.cur_row()
        self.view = "tree" if self.view == "queue" else "queue"
        self.top = 0
        if row and row[0] == "session" and self.view == "tree":
            self.open[("host", row[1].host, None)] = True
            self.open[("project", row[1].path, None)] = True
        self.rebuild()
        if row:
            self.cursor = self.index_of(row_id(row))

    # -- actions ----------------------------------------------------------- #
    def on_enter(self):
        row = self.cur_row()
        if not row:
            return
        kind, proj, sess = row
        if kind in GROUPS:
            self.open[row_id(row)] = not self.is_open(row_id(row))
            self.rebuild()
            return
        if kind == "session":
            picked = [sess]
        else:
            picked = self.pick_modal(proj, self.shown[proj.path])
            if not picked:
                return
        names = [open_remote(s) if s.host else s.name for s in picked]
        self.action = SEP.join(["attach", *names])
        return "quit"

    def on_new(self):
        row = self.cur_row()
        if not row:
            return
        if row[0] in GROUPS:
            self.message = "pick a project or a session for the new session"
            return
        proj = row[1]
        default = next_session_name(proj.leaf, self.existing_names(proj.host))
        name = self.text_modal(f"New pi session in {proj.where}", default)
        if name is None:
            return
        name = name.strip()
        if not name:
            self.message = "empty name — cancelled"
            return
        if name in self.existing_names(proj.host):
            self.message = f"session '{name}' already exists"
            return
        self.action = f"create{SEP}{proj.path}{SEP}{name}"
        return "quit"

    def on_delete(self):
        row = self.cur_row()
        if not row:
            return
        kind, proj, sess = row
        if kind in GROUPS:
            self.message = "delete a project or a session (^X sweeps old empty ones)"
            return
        if kind == "session":
            if sess.is_current:
                self.message = "can't delete the session tp is running in"
                return
            targets = [sess]
            what = f"session '{sess.name}'"
        else:
            targets = [s for s in proj.sessions if not s.is_current]
            skipped = len(proj.sessions) - len(targets)
            if not targets:
                self.message = "only the current session here — nothing to delete"
                return
            what = f"project '{proj.display}' — {len(targets)} session(s)"
            if skipped:
                what += " (keeping the current one)"
        if proj.host:
            what += f" on {proj.host}"
        if not self.confirm_modal(f"Delete {what}?", [s.key for s in targets]):
            self.message = "delete cancelled"
            return
        self.message = self.kill(targets) or f"deleted {len(targets)} session(s)"

    def on_sweep(self):
        targets = self.sweep_targets(time.time())
        if not targets:
            self.message = "no empty session is older than 3 days"
            return
        targets.sort(key=lambda s: s.at)
        prompt = f"Sweep {len(targets)} empty session(s) older than 3 days?"
        if not self.confirm_modal(prompt, [s.key for s in targets]):
            self.message = "sweep cancelled"
            return
        self.message = self.kill(targets) or f"swept {len(targets)} session(s)"

    def kill(self, targets):
        error = None
        for s in targets:
            tmux("kill-session", "-t", "=" + s.key)
        for host in sorted({s.host for s in targets if s.host}):
            mine = [s for s in targets if s.host == host]
            kills = "; ".join(f"tmux kill-session -t {shlex.quote('=' + s.name)}" for s in mine)
            if ssh_run(host, f"{REMOTE_PATH}; {kills}") is None:
                error = f"could not reach {host}"
                continue
            gone = {s.name for s in mine}
            with self.lock:   # the next scan confirms
                if self.remote.get(host):
                    self.remote[host] = [d for d in self.remote[host] if d["name"] not in gone]
        self.refresh_data()
        return error

    def refresh_data(self):
        row = self.cur_row() if self.moved else None
        remote, local = self.remote_sessions()
        self.projects = load_projects(remote, local)
        self.score = scores([s for p in self.projects for s in p.sessions], time.time())
        self.rebuild()
        self.cursor = self.index_of(row_id(row)) if row else 0   # same row when scans add rows above

    # -- modals ------------------------------------------------------------ #
    def _popup(self, lines, height, width):
        h, w = self.scr.getmaxyx()
        width = min(width, w - 2)
        height = min(height, h - 2)
        y0 = max(0, (h - height) // 2)
        x0 = max(0, (w - width) // 2)
        win = curses.newwin(height, width, y0, x0)
        win.keypad(True)
        try:
            win.border()
        except curses.error:
            pass
        for i, (text, attr) in enumerate(lines):
            if i + 1 >= height - 1:
                break
            try:
                win.addstr(i + 1, 2, text[: width - 4], attr)
            except curses.error:
                pass
        return win

    def text_modal(self, prompt, default):
        """Editable single-line input. Returns text or None if cancelled."""
        text = default
        while True:
            width = max(len(prompt) + 6, 44)
            win = self._popup(
                [
                    (prompt, 0),
                    ("", 0),
                    ("> " + text, 0),
                    ("", 0),
                    ("enter accept / esc cancel", curses.A_DIM),
                ],
                height=7,
                width=width,
            )
            win.refresh()
            try:
                ch = win.get_wch()
            except (curses.error, KeyboardInterrupt):
                return None
            if isinstance(ch, str):
                if ch in ("\n", "\r"):
                    return text
                if ch == "\x1b":
                    return None
                if ch in ("\x7f", "\x08"):
                    text = text[:-1]
                elif ch == "\x15":  # Ctrl-U clear
                    text = ""
                elif ch.isprintable():
                    text += ch
            elif ch in (curses.KEY_BACKSPACE,):
                text = text[:-1]
            elif ch == curses.KEY_ENTER:
                return text

    def pick_modal(self, proj, sessions):
        """Checklist of sessions. Returns the picked sessions (the one under the
        cursor when none is ticked), or None if cancelled."""
        picked, cur, top = set(), 0, 0
        while True:
            rows = max(1, self.scr.getmaxyx()[0] - 10)
            top = min(max(top, cur - rows + 1), cur)
            lines = [(f"Open sessions of {proj.where} across splits", 0), ("", 0)]
            for i in range(top, min(len(sessions), top + rows)):
                s = sessions[i]
                mark = "x" if s.name in picked else " "
                lines.append((f"{'>' if i == cur else ' '} [{mark}] {s.name}  {s.state}",
                              curses.A_BOLD if i == cur else 0))
            lines += [("", 0), ("space pick  a all  enter open  esc cancel", curses.A_DIM)]
            width = max(len(t) for t, _ in lines) + 6
            win = self._popup(lines, height=len(lines) + 2, width=width)
            win.refresh()
            try:
                ch = win.get_wch()
            except (curses.error, KeyboardInterrupt):
                return None
            if ch in ("\x1b", "\x03"):
                return None
            if ch in ("\n", "\r", curses.KEY_ENTER):
                chosen = [s for s in sessions if s.name in picked]
                return chosen or [sessions[cur]]
            if ch == " ":
                picked ^= {sessions[cur].name}
            elif ch == "a":
                everyone = {s.name for s in sessions}
                picked = set() if picked == everyone else everyone
            elif ch in (curses.KEY_UP, "\x10"):
                cur = max(0, cur - 1)
            elif ch in (curses.KEY_DOWN, "\x0e"):
                cur = min(len(sessions) - 1, cur + 1)

    def confirm_modal(self, prompt, targets):
        preview = ", ".join(targets)
        lines = [
            (prompt, 0),
            ("", 0),
            (preview, curses.A_DIM),
            ("", 0),
            ("y confirm / any other key cancel", 0),
        ]
        width = max(len(prompt) + 6, min(len(preview) + 6, 70), 40)
        win = self._popup(lines, height=7, width=width)
        win.refresh()
        try:
            ch = win.get_wch()
        except (curses.error, KeyboardInterrupt):
            return False
        return isinstance(ch, str) and ch in ("y", "Y")

    # -- main loop --------------------------------------------------------- #
    def loop(self):
        while True:
            self.render()
            try:
                ch = self.scr.get_wch()
            except KeyboardInterrupt:
                return None
            except curses.error:
                self.poll()          # idle tick -> live status refresh
                continue
            self.message = ""
            if isinstance(ch, str):
                if ch == "\x1b":            # Esc
                    return None
                if ch == "\x03":            # Ctrl-C
                    return None
                if ch in ("\n", "\r"):
                    if self.on_enter() == "quit":
                        return self.action
                    continue
                if ch == "\x04":            # Ctrl-D
                    self.on_delete()
                    continue
                if ch == "\x01":            # Ctrl-A
                    if self.on_new() == "quit":
                        return self.action
                    continue
                if ch == "\t":
                    self.toggle_view(); continue
                if ch == "\x18":            # Ctrl-X
                    self.on_sweep(); continue
                if ch == "\x12":            # Ctrl-R
                    self.rescan_offline(); continue
                if ch == "\x0e":            # Ctrl-N
                    self.move(1); continue
                if ch == "\x10":            # Ctrl-P
                    self.move(-1); continue
                if ch in ("\x7f", "\x08"):  # Backspace
                    self.query = self.query[:-1]
                    self.rebuild(); continue
                if ch == "\x15":            # Ctrl-U clear query
                    self.query = ""
                    self.rebuild(); continue
                if ch.isprintable():
                    self.query += ch
                    self.rebuild()
                    self.cursor, self.moved = self.home(), True; continue
            else:
                if ch == curses.KEY_UP:
                    self.move(-1)
                elif ch == curses.KEY_DOWN:
                    self.move(1)
                elif ch == curses.KEY_RIGHT:
                    self.expand()
                elif ch == curses.KEY_LEFT:
                    self.collapse()
                elif ch in (curses.KEY_ENTER,):
                    if self.on_enter() == "quit":
                        return self.action
                elif ch == curses.KEY_BACKSPACE:
                    self.query = self.query[:-1]
                    self.rebuild()
                elif ch == curses.KEY_RESIZE:
                    pass


def main(stdscr):
    curses.curs_set(0)
    try:
        curses.set_escdelay(25)
    except (curses.error, AttributeError):
        pass
    stdscr.keypad(True)
    stdscr.timeout(int(POLL_INTERVAL * 1000))   # wake up ~1s to refresh status
    return UI(stdscr).loop()


def cli(args):
    if args[0] == "--scan":
        print(json.dumps(scan()))
        return 0
    if args[0] == "--name":
        print(next_session_name(Project(args[1]).leaf, set(tmux("list-sessions", "-F", "#{session_name}")[1].split())))
        return 0
    order = local_queue()
    if args[0] == "--queue":
        for s in order:
            print(f"{s.state}{SEP}{s.key}{SEP}{s.kind or '-'}")
        return 0
    cur = args[1] if len(args) > 1 else current_session()
    for s in order:
        if s.name != cur and LANE_OF[s.state] == "YOUR MOVE":
            print(s.key)
            return 0
    return 1


def run():
    if sys.argv[1:2] in (["--scan"], ["--queue"], ["--next"], ["--name"]):
        sys.exit(cli(sys.argv[1:]))
    locale.setlocale(locale.LC_ALL, "")
    action = curses.wrapper(main)
    if action:
        dest = os.environ.get("TP_RESULT_FILE")
        if dest:
            with open(dest, "w") as f:
                f.write(action + "\n")
        else:
            sys.stdout.write(action + "\n")


if __name__ == "__main__":
    run()
