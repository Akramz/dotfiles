#!/usr/bin/env python3
"""tp — tmux session queue and project-grouped picker (curses TUI).

tp opens on a queue: the sessions that need you come first, the oldest first.
  ▲ waiting   the agent asks you a question (red)
  ✓ ready     the agent stopped and you have not opened it since (green)
  ○ new       the agent started and got no prompt yet (blue)
  ◐ running   the agent works (yellow)
  · parked    the agent stopped and you opened it (folded into one row)
claude/hooks/tp_state.sh (a Claude Code hook, and a pi event via
pi/extensions/claude-hooks.ts) writes each session's state and its time to
~/.cache/tp/state/<session>; the screen still decides waiting and running.
The header counts the states and keeps score from ~/.cache/tp/log: today's
replies to stopped sessions and their median wait, against yesterday.

Tab switches to the project tree: sessions grouped by the directory they were
launched from (tmux ``#{session_path}``), under their host: ``@local`` first
(open), then the ssh hosts in ~/.ssh/config (scanned in the background,
folded). Enter on a remote session opens it in a local NAME@HOST window.

Arguments pre-fill the filter (`tp_tui.py general`). Without the UI:
  --queue          print "state<TAB>session" per local session, in queue order
  --next [CUR]     print the first local session that needs you, other than CUR

Interaction (always-on type-to-filter):
  type          filter projects and sessions by name
  Backspace     edit the filter query
  Up/Down       move the cursor (also Ctrl-P/Ctrl-N)
  Right         expand the project under the cursor
  Left          collapse it (on a session, jump to & collapse its project)
  Enter         project -> pick sessions to open across Ghostty splits
                session -> attach to it
  Ctrl-A        name a new pi session in the project & enter it
  Ctrl-D        delete (project = all its sessions; session = just it), confirmed
  Ctrl-X        sweep parked sessions older than 3 days (of those shown, detached,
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
from typing import NamedTuple

SEP = "\t"
FIELDS = SEP.join(
    ["#{session_name}", "#{session_path}", "#{session_created}", "#{session_attached}",
     "#{session_last_attached}", "#{pane_current_command}"]
)

TMUX = shutil.which("tmux") or "/opt/homebrew/bin/tmux"

# --- live status ---------------------------------------------------------- #
# How a Claude (--permission-mode auto) pane reads, per state. Tune these against
# real `tmux capture-pane -p -t <session>` output if a state is misread.
# Claude prints "esc to interrupt"; pi prints a braille spinner and "Working".
WORKING_RE = re.compile(r"esc to interrupt|^ *[\u2800-\u28ff] Working", re.I | re.M)
# Blocked-needs-you = an interactive numbered selection cursor (`❯ 1.`), which
# every Claude dialog renders (permission / plan-approval / question), plus the
# exact permission phrase. Kept specific so ordinary prose ("would you like…")
# at an idle prompt doesn't read as waiting.
WAITING_RE = re.compile(r"❯[ \t]*\d+\.|Do you want to proceed\?|Enter to confirm · Esc to cancel", re.I)
POLL_INTERVAL = 1.0         # seconds between live status refreshes

STATE_DIR = os.path.expanduser("~/.cache/tp/state")
LOG = os.path.expanduser("~/.cache/tp/log")
LANES = ("waiting", "ready", "new", "running", "parked")
ACTION = ("waiting", "ready", "new")
LANE_OF = {"waiting": "YOUR MOVE", "ready": "YOUR MOVE", "new": "NEW",
           "running": "RUNNING", "parked": "PARKED"}
GLYPH = {"waiting": "▲", "ready": "✓", "new": "○", "running": "◐", "parked": "·"}
SWEEP_AFTER = 3 * 86400
SWEEPABLE = re.compile(r"-?(zsh|bash|sh|fish|claude|pi|node|\d+\.\d+\.\d+)")
SKIP = ("lane", "clear")
GROUPS = ("host", "parked")
PANE_SEP = "\x1f"

# --- remote hosts ---------------------------------------------------------- #
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
REMOTE_POLL = 5.0           # seconds between scans of a host that answered
RETRY_POLL = 3.0
OFFLINE_POLL = 60.0         # ...and of one that did not
# Brew's tmux first: a non-interactive shell on Linux lacks it, and an older
# system tmux there would talk to a different server.
REMOTE_PATH = "PATH=/home/linuxbrew/.linuxbrew/bin:/opt/homebrew/bin:$PATH"
# One line per session (S), then its active pane (P), as classify() reads it.
REMOTE_SCAN = REMOTE_PATH + "\nsessions() { tmux list-sessions -F '" + FIELDS + "' 2>/dev/null; }" + """
{ sessions || { pkill -USR1 -u "$(id -u)" -x 'tmux: server' && sleep 0.2 && sessions; }; } |
while IFS= read -r s; do
  printf 'S\t%s\n' "$s"
  sed 's/^/T\t/' ~/.cache/tp/state/"${s%%\t*}" 2>/dev/null
  tmux capture-pane -p -t "=${s%%\t*}:" | sed 's/^/P\t/'
done"""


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


class State(NamedTuple):
    state: str
    at: float


def parse_saved(text):
    parts = text.split()
    return (parts[0], int(parts[1])) if len(parts) == 2 and parts[1].isdigit() else None


def read_saved(name):
    try:
        with open(os.path.join(STATE_DIR, name)) as f:
            return parse_saved(f.read())
    except OSError:
        return None


def state_of(screen, saved, sess):
    state, at = saved or ("parked", 0)
    if screen in ("running", "waiting"):
        return screen, at if screen == state else None
    if state == "running":
        state = "ready"
    if state == "ready" and sess.last_attached >= at:
        state = "parked"
    if state == "parked":
        return state, max(at, sess.created, sess.last_attached)
    return state, at


def compute_states(sessions, raw, prev, now):
    out = {}
    for s in sessions:
        screen, saved = raw.get(s.key, ("done", None))
        state, at = state_of(screen, saved, s)
        if at is None:
            old = prev.get(s.key)
            at = old.at if old and old.state == state else now
        out[s.key] = State(state, at)
    return out


def local_raw():
    rc, out = tmux("list-sessions", "-F", FIELDS)
    names = [line.split(SEP)[0] for line in out.splitlines()] if rc == 0 else []
    args = []
    for n in names:
        args += ["capture-pane", "-p", "-t", f"={n}:", ";", "display-message", "-p", PANE_SEP, ";"]
    panes = tmux(*args[:-1])[1].split(PANE_SEP + "\n") if names else []
    return out, {n: (classify(pane), read_saved(n)) for n, pane in zip(names, panes)}


def local_queue():
    out, raw = local_raw()
    sessions = [s for p in load_projects(listing=out) for s in p.sessions]
    states = compute_states(sessions, raw, {}, time.time())
    return queue(sessions, states), states


def queue(sessions, states):
    def key(s):
        st = states[s.key]
        return LANES.index(st.state), -st.at if st.state == "parked" else st.at
    return sorted(sessions, key=key)


def scores(now):
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    days = ([], [])
    try:
        with open(LOG) as f:
            for line in f:
                parts = line.split(SEP)
                if len(parts) == 3 and int(parts[0]) >= midnight - 86400:
                    days[int(parts[0]) < midnight].append(int(parts[2]))
    except (OSError, ValueError):
        pass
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
    __slots__ = ("name", "path", "created", "attached", "is_current", "host", "linked",
                 "last_attached", "command")

    def __init__(self, name, path, created, attached, is_current, host=None, last_attached=0,
                 command=""):
        self.name = name
        self.path = path
        self.created = created
        self.attached = attached
        self.last_attached = last_attached
        self.command = command
        self.is_current = is_current
        self.host = host          # None for a local session
        self.linked = False       # a remote session with a local NAME@HOST window

    @property
    def key(self):
        """The tmux name here: its own, or that of a remote session's local window."""
        return f"{self.name}@{self.host}" if self.host else self.name


def parse_session(line, cur=None, host=None):
    """Session from one FIELDS line, or None if malformed."""
    parts = line.split(SEP)
    if len(parts) < 4:
        return None
    name, path, created, attached = parts[:4]
    last = parts[4] if len(parts) > 4 else ""
    return Session(name, path, int(created) if created.isdigit() else 0, attached not in ("", "0"),
                   name == cur, host, int(last) if last.isdigit() else 0,
                   parts[5] if len(parts) > 5 else "")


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


def load_projects(remote=(), listing=None):
    """Read sessions and group them into sorted Project objects. Remote sessions
    replace their local NAME@HOST windows."""
    rc, out = (0, listing) if listing is not None else tmux("list-sessions", "-F", FIELDS)
    cur = current_session()
    twins = {s.key: s for s in remote}
    for s in remote:
        s.linked = s.is_current = False
    groups = {}

    def add(sess):
        proj = groups.get((sess.host, sess.path))
        if proj is None:
            proj = groups[(sess.host, sess.path)] = Project(sess.path, sess.host)
        proj.sessions.append(sess)

    for line in out.splitlines() if rc == 0 else ():
        sess = parse_session(line, cur)
        if not sess:
            continue
        twin = twins.get(sess.name)
        if twin:
            twin.linked, twin.is_current = True, sess.is_current
            twin.last_attached = max(twin.last_attached, sess.last_attached)
        else:
            add(sess)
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


def ssh_run(host, command):
    """Run command on host; None when ssh itself fails or times out."""
    shared = subprocess.run(["ssh", "-O", "check", host], capture_output=True,
                            stdin=subprocess.DEVNULL).returncode == 0
    try:
        p = subprocess.run([*SSH, host, command], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=8 if shared else 20)
    except subprocess.TimeoutExpired:
        if shared:
            subprocess.run(["ssh", "-O", "stop", host], capture_output=True,
                           stdin=subprocess.DEVNULL)
        return None
    except OSError:
        return None
    return None if p.returncode == 255 else p.stdout


def parse_scan(host, out):
    """(sessions, (screen class, saved state) by session key) from REMOTE_SCAN output."""
    sessions, panes, saved = [], [], []
    for line in out.splitlines():
        kind, _, rest = line.partition(SEP)
        if kind == "S" and (sess := parse_session(rest, host=host)):
            sessions.append(sess)
            panes.append([])
            saved.append(None)
        elif kind == "T" and saved:
            saved[-1] = parse_saved(rest)
        elif kind == "P" and panes:
            panes[-1].append(rest)
    return sessions, {s.key: (classify("\n".join(p)), t) for s, p, t in zip(sessions, panes, saved)}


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


def next_session_name(base, existing):
    """First free ``base-N`` not already used by any session."""
    n = 1
    while f"{base}-{n}" in existing:
        n += 1
    return f"{base}-{n}"


# --------------------------------------------------------------------------- #
# TUI
# --------------------------------------------------------------------------- #
def init_attrs():
    attrs = {"host": curses.A_BOLD, "parked": curses.A_DIM, "waiting": curses.A_BOLD,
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
        self.remote = {}            # host -> (sessions, raw) or None if offline
        self.last = {}              # host -> last scan result, to skip unchanged scans
        self.hosts = None           # scanned host names, once read
        self.wake = {}              # host -> Event that cuts its scan_loop wait short
        self.lock = threading.Lock()
        self.fresh = False          # a scan finished since the last merge
        self.raw_local = local_raw()[1]   # session name -> (screen class, saved state)
        self.states = {}            # session key -> State
        self.projects = load_projects()
        self.update_states(self.raw_local)
        self.query = " ".join(sys.argv[1:])
        self.view = "queue"
        self.open = {}              # row_id -> bool (manual fold state)
        self.count = {}             # row_id -> sessions shown under a host, project or parked row
        self.attrs = init_attrs()
        self.cursor = 0             # index into self.rows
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
            scan = local_raw()
            if scan != last:
                last = scan
                with self.lock:
                    self.raw_local = scan[1]
                    self.fresh = True

    def start_scans(self):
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
            out = ssh_run(host, REMOTE_SCAN)
            if out is not None:
                break
            time.sleep(RETRY_POLL)
        result = None if out is None else parse_scan(host, out)
        # Agents redraw constantly; only the session list and their states matter.
        seen = result and ([(s.name, s.path, s.last_attached) for s in result[0]], result[1])
        if host in self.remote and seen == self.last.get(host):
            return
        with self.lock:
            self.last[host] = seen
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
            found = [r for r in self.remote.values() if r]
            raw = dict(self.raw_local)
        for _sessions, r in found:
            raw.update(r)
        return [s for sessions, _ in found for s in sessions], raw

    def update_states(self, raw):
        now = time.time()
        sessions = [s for p in self.projects for s in p.sessions]
        self.states = compute_states(sessions, raw, self.states, now)
        self.score = scores(now)

    def state(self, sess):
        return self.states[sess.key]

    # -- data / layout ----------------------------------------------------- #
    def visible_projects(self):
        """(project, sessions) pairs; a host- or project-name match keeps all its sessions."""
        q = self.query.strip().lower()
        out = []
        for p in self.projects:
            if not q or q in p.display.lower() or q in host_label(p.host):
                hits = p.sessions
            else:
                hits = [s for s in p.sessions if q in s.name.lower()]
            if hits:
                out.append((p, hits))
        return out

    def is_open(self, rid):
        # While filtering, matches reveal everything; otherwise only @local starts open.
        if self.query.strip():
            return True
        return self.open.get(rid, rid == ("host", None, None))

    def rebuild(self):
        self.shown = {}
        self.count = {}
        if self.view == "queue":
            self.rebuild_queue()
        else:
            self.rebuild_tree()
        if self.cursor >= len(self.rows):
            self.cursor = max(0, len(self.rows) - 1)
        self.settle()

    def rebuild_queue(self):
        owner = {}
        for p, sessions in self.visible_projects():
            self.shown[p.path] = sessions
            owner.update((s.key, p) for s in sessions)
        lanes = {}
        for s in queue([s for ss in self.shown.values() for s in ss], self.states):
            lanes.setdefault(LANE_OF[self.state(s).state], []).append(("session", owner[s.key], s))
        rows = [("lane", "YOUR MOVE", None), *(lanes.get("YOUR MOVE") or [("clear", None, None)])]
        for title in ("NEW", "RUNNING"):
            if lanes.get(title):
                rows += [("lane", title, None), *lanes[title]]
        parked = lanes.get("PARKED", [])
        if parked:
            prow = ("parked", None, None)
            rows.append(prow)
            self.count[row_id(prow)] = len(parked)
            if self.is_open(row_id(prow)):
                rows += parked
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

    def settle(self):
        if not self.rows or self.rows[self.cursor][0] not in SKIP:
            return
        for i in [*range(self.cursor, len(self.rows)), *range(self.cursor, -1, -1)]:
            if self.rows[i][0] not in SKIP:
                self.cursor = i
                return

    def cur_row(self):
        return self.rows[self.cursor] if self.rows else None

    def existing_names(self, host=None):
        return {s.name for p in self.projects if p.host == host for s in p.sessions}

    def sweep_targets(self, now):
        return [s for ss in self.shown.values() for s in ss
                if not s.is_current and not s.attached and self.state(s).state == "parked"
                and now - self.state(s).at > SWEEP_AFTER and SWEEPABLE.fullmatch(s.command)]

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

        counts = Counter(st.state for st in self.states.values())
        head = [(" tp ", curses.A_BOLD)]
        for st in ("waiting", "ready", "new", "running"):
            head.append((f" {GLYPH[st]} {counts[st]} ", self.attrs[st] if counts[st] else curses.A_DIM))
        head.append((f" · {counts['parked']} parked   ", curses.A_DIM))
        head.append((self.hosts_line(), curses.A_DIM))
        self._segs(0, head, w)
        self._segs(1, self.score_segs(), w)
        self._addstr(2, 0, f" filter  {self.query}_"[:w], curses.A_DIM)

        body_top, body_bot = 4, h - 2
        height = max(1, body_bot - body_top)
        if self.cursor < self.top:
            self.top = self.cursor
            while self.top > 0 and self.rows[self.top - 1][0] in SKIP:
                self.top -= 1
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
                self._segs(y, self.queue_segs(i, nw, pw, now), w)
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

    def queue_segs(self, i, nw, pw, now):
        kind, item, sess = self.rows[i]
        sel = i == self.cursor
        rev = curses.A_REVERSE if sel else 0
        cur = ">" if sel else " "
        if kind == "lane":
            return [(f" {item}", curses.A_DIM)]
        if kind == "clear":
            return [("   ", 0), ("✓ queue clear", self.attrs["ready"]),
                    (" · nothing needs you", curses.A_DIM)]
        if kind == "parked":
            fold = "-" if self.is_open(row_id(self.rows[i])) else "+"
            text = f" {cur} {fold} PARKED {self.count[row_id(self.rows[i])]}"
            old = len(self.sweep_targets(now))
            if old:
                text += f" · {old} older than 3 days · ^X sweep"
            return [(text, rev | curses.A_DIM)]
        st = self.state(sess)
        name = sess.key[:nw]
        tail = f"{item.display[:pw]:<{pw}}  {fmt_age(now - st.at):>4} "
        dim = curses.A_DIM if st.state == "parked" else 0
        segs = [(f" {cur} ", rev), (GLYPH[st.state], self.attrs[st.state] | rev),
                (f" {name[:len(sess.name)]}", rev | dim)]
        if len(name) > len(sess.name):
            segs.append((name[len(sess.name):], rev | curses.A_DIM))
        segs.append((" " * (nw - len(name) + 2) + tail, rev | dim))
        if sess.is_current:
            segs.append((" you", curses.A_DIM))
        return segs

    def tree_segs(self, i, now):
        row = self.rows[i]
        kind, proj, sess = row
        cursor = ">" if i == self.cursor else " "
        if kind == "session":
            st = self.state(sess)
            details = [st.state, fmt_age(now - st.at)]
            if sess.is_current:
                details.append("you")
            elif sess.linked:
                details.append("linked")
            elif sess.attached:
                details.append("attached")
            return [(f" {cursor}       ", 0), (GLYPH[st.state], self.attrs[st.state]),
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
        i = self.cursor + delta
        while 0 <= i < len(self.rows) and self.rows[i][0] in SKIP:
            i += delta
        if 0 <= i < len(self.rows):
            self.cursor = i

    def index_of(self, rid):
        for i, row in enumerate(self.rows):
            if row_id(row) == rid:
                return i
        return self.cursor

    def parent_id(self, row):
        kind, item, sess = row
        if kind == "session" and self.view == "queue":
            return ("parked", None, None) if self.state(sess).state == "parked" else None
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
        # lower-cased, e.g. blog-1, blog-2
        base = sanitize(proj.leaf).lower()
        default = next_session_name(base, self.existing_names(proj.host))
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
            self.message = "delete a project or a session (^X sweeps old parked ones)"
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
            self.message = "no parked session is older than 3 days"
            return
        targets.sort(key=lambda s: self.state(s).at)
        prompt = f"Sweep {len(targets)} parked session(s) older than 3 days?"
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
            with self.lock:   # the next scan confirms
                if self.remote.get(host):
                    sessions, raw = self.remote[host]
                    self.remote[host] = ([s for s in sessions if s not in mine], raw)
        self.refresh_data()
        return error

    def refresh_data(self):
        row = self.cur_row()
        sessions, raw = self.remote_sessions()
        self.projects = load_projects(sessions)
        self.update_states(raw)
        self.rebuild()
        if row:   # keep the cursor on the same row when scans add rows above it
            self.cursor = self.index_of(row_id(row))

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
                lines.append((f"{'>' if i == cur else ' '} [{mark}] {s.name}  {self.state(s).state}",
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
                    self.cursor = 0
                    self.rebuild(); continue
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
    order, states = local_queue()
    if args[0] == "--queue":
        for s in order:
            print(f"{states[s.key].state}{SEP}{s.key}")
        return 0
    cur = args[1] if len(args) > 1 else current_session()
    for s in order:
        if s.name != cur and states[s.key].state in ACTION:
            print(s.key)
            return 0
    return 1


def run():
    if sys.argv[1:2] in (["--queue"], ["--next"]):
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
