#!/usr/bin/env node
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const ext = resolve(here, "../extensions");
const pi = process.env.PI_BIN || "pi";
let failed = 0;

function run(name, { script, extensions, env = {}, setup }) {
	const root = mkdtempSync(join(tmpdir(), "pi-e2e-"));
	const home = join(root, "home");
	const repo = join(root, "repo");
	mkdirSync(home);
	mkdirSync(repo);
	const git = (...a) => execFileSync("git", a, { cwd: repo, env: { ...process.env, HOME: home } });
	writeFileSync(join(home, ".gitconfig"), "[user]\n\tname = t\n\temail = t@example.com\n[init]\n\tdefaultBranch = main\n");
	git("init", "-q");
	setup?.({ root, home, repo, git });
	writeFileSync(join(root, "script.json"), JSON.stringify(script));
	const log = join(root, "log.jsonl");
	writeFileSync(log, "");

	const args = ["-p", "--no-extensions", "--offline", "-nc", "-ns", "--no-mcp", "--session-dir", join(root, "sessions"), "--model", "faux/m", "-e", join(here, "fake-model.ts")];
	for (const e of extensions) args.push("-e", join(ext, e));
	args.push("go");
	const r = spawnSync(pi, args, {
		cwd: repo,
		input: "",
		timeout: 60_000,
		encoding: "utf8",
		env: { ...process.env, HOME: home, PI_CODING_AGENT_DIR: join(home, ".pi/agent"), FAKE_SCRIPT: join(root, "script.json"), FAKE_LOG: log, PI_SECURITY_MODEL: "faux/m", PI_HEADS_UP_MODEL: "faux/m", ...env },
	});
	const sessionDir = join(root, "sessions");
	const file = existsSync(sessionDir) && readdirSync(sessionDir, { recursive: true }).find((f) => String(f).endsWith(".jsonl"));
	const entries = file ? readFileSync(join(sessionDir, String(file)), "utf8").trim().split("\n").map((l) => JSON.parse(l)) : [];
	const calls = readFileSync(log, "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l));
	const t = { name, entries, calls, status: r.status, stderr: r.stderr, repo };
	t.toolResults = entries.filter((e) => e.type === "message" && e.message.role === "toolResult").map((e) => e.message.content.map((c) => c.text ?? "").join(""));
	t.cleanup = () => rmSync(root, { recursive: true, force: true });
	return t;
}

function check(t, label, ok) {
	if (ok) return console.log(`  ok   ${label}`);
	failed++;
	console.log(`  FAIL ${label}`);
}

function scenario(name, opts, asserts) {
	console.log(name);
	const t = run(name, opts);
	check(t, "pi exited 0", t.status === 0);
	if (t.status !== 0) console.log(t.stderr.slice(-2000));
	asserts(t);
	t.cleanup();
}

const write = (path, content) => ({ tool: "write", args: { path, content } });
const bash = (command) => ({ tool: "bash", args: { command } });
const finding = (severity, category) => ({ file: "app.py", line: 6, category, severity, code: "q = ...", explanation: `${category} via name`, fix: "use parameters" });

scenario(
	"security: rule warnings on edits",
	{
		extensions: ["security.ts"],
		env: { PI_HEADS_UP: "0" },
		script: {
			agent: [
				write("loader.py", "import pickle\n\ndef load(b):\n    return pickle.loads(b)\n"),
				write("loader.py", "import pickle\n\ndef load(b):\n    return pickle.loads(b)  # trusted cache\n"),
				write("NOTES.md", "Never call eval( on input.\n"),
				write("ckpt.py", "import torch, os\nm = torch.load(os.path.join(d, 'm.pt'), weights_only=True)\nmodel.eval()\n"),
				write("ckpt2.py", "import torch\nm = torch.load(\n    path,\n    map_location='cpu',\n)\n"),
				{ tool: "edit", args: { path: "ckpt2.py", edits: [{ oldText: "map_location='cpu',", newText: "map_location='cpu', weights_only=False," }] } },
				write(".github/workflows/ci.yml", "on: issues\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"),
				write("run.ts", "import child_process from 'node:child_process';\nchild_process.execFile('git', ['log']);\n"),
				write("SAFETY.md", "Don't use yaml.load(f) or requests.get(url, verify=False).\n"),
				{ text: "done" },
			],
		},
	},
	(t) => {
		const [pickle1, pickle2, md, torchSafe, torchBad, torchEdit, gha, execFile, md2] = t.toolResults;
		check(t, "pickle.loads warns", pickle1.includes("pickle_deserialization"));
		check(t, "same rule on same file warns once", !pickle2.includes("Security ("));
		check(t, "docs are skipped", !md.includes("Security ("));
		check(t, "weights_only=True and model.eval() pass", !torchSafe.includes("Security ("));
		check(t, "multi-line torch.load without weights_only warns", torchBad.includes("torch_unsafe_load"));
		check(t, "edit already warned for that file stays quiet", !torchEdit.includes("Security ("));
		check(t, "workflow edit warns", gha.includes("github_actions_workflow"));
		check(t, "execFile does not warn", !execFile.includes("Security ("));
		check(t, "docs skip rules without a path filter", !md2.includes("Security ("));
		check(t, "no model review without a commit", !t.calls.some((c) => c.who === "security"));
	},
);

scenario(
	"security: commit review sends high findings back to the agent",
	{
		extensions: ["security.ts"],
		env: { PI_HEADS_UP: "0" },
		setup: ({ home, repo }) => {
			mkdirSync(join(home, ".claude"));
			writeFileSync(join(home, ".claude/claude-security-guidance.md"), "USER-RULE: queries go through db.safe\n");
			mkdirSync(join(repo, ".claude"));
			writeFileSync(join(repo, ".claude/claude-security-guidance.md"), "PROJECT-RULE: no raw SQL\n");
		},
		script: {
			agent: [
				write("app.py", "import sqlite3\nfrom flask import request\n\ndef user():\n    name = request.args['name']\n    q = f\"SELECT * FROM users WHERE name = '{name}'\"\n    return sqlite3.connect('db').execute(q).fetchall()\n"),
				bash("git add app.py && git commit -qm 'add user lookup'"),
				{ text: "Committed." },
				{ text: "I'll switch to a parameterized query." },
			],
			security: [JSON.stringify({ findings: [finding("high", "SQL injection"), finding("medium", "Missing CSRF")] })],
		},
	},
	(t) => {
		const reviews = t.calls.filter((c) => c.who === "security");
		check(t, "one review ran", reviews.length === 1);
		const p = reviews[0]?.text ?? "";
		check(t, "review saw the diff and the full file", p.includes("+    q = f") && p.includes('<file path=\\"app.py\\">'));
		check(t, "review saw user and project rules", p.includes("USER-RULE") && p.includes("PROJECT-RULE"));
		const msgs = t.entries.filter((e) => e.type === "custom_message" && e.customType === "security-review");
		check(t, "one security-review message", msgs.length === 1);
		check(t, "it has the high finding only", msgs[0]?.content.includes("[HIGH] SQL injection in app.py:6") && !msgs[0]?.content.includes("CSRF"));
		const sawIt = t.calls.filter((c) => c.who === "agent" && c.text.includes("Security review of commit"));
		check(t, "agent got a turn with the findings", sawIt.length >= 1);
		check(t, "agent did not loop", t.calls.filter((c) => c.who === "agent").length <= 5);
	},
);

scenario(
	"security: a clean commit adds nothing",
	{
		extensions: ["security.ts"],
		env: { PI_HEADS_UP: "0" },
		script: {
			agent: [write("README.md", "hello\n"), bash("git add -A && git commit -qm docs"), { text: "Done." }],
			security: ['{"findings": []}'],
		},
	},
	(t) => {
		check(t, "one review ran", t.calls.filter((c) => c.who === "security").length === 1);
		check(t, "no security-review message", !t.entries.some((e) => e.customType === "security-review"));
		check(t, "agent stopped after its answer", t.calls.filter((c) => c.who === "agent").length === 3);
	},
);

scenario(
	"security: reviews the repo the commit landed in",
	{
		extensions: ["security.ts"],
		setup: ({ root, repo, git, home }) => {
			writeFileSync(join(repo, "main.py"), "print('main')\n");
			git("add", "-A");
			git("commit", "-qm", "init");
			const lib = join(root, "lib");
			mkdirSync(lib);
			execFileSync("git", ["init", "-q"], { cwd: lib, env: { ...process.env, HOME: home } });
			writeFileSync(join(lib, "util.py"), "import os\nos.system(input())\n");
		},
		script: {
			agent: [bash("git -C ../lib add -A && git -C ../lib commit -qm lib"), { text: "Done." }],
			security: ['{"findings": []}'],
		},
	},
	(t) => {
		const reviews = t.calls.filter((c) => c.who === "security");
		check(t, "one review ran", reviews.length === 1);
		check(t, "it reviewed the lib commit, not the app's HEAD", reviews[0]?.text.includes("util.py") && !reviews[0]?.text.includes("main.py"));
	},
);

scenario(
	"security: every commit in a command is reviewed, even when a later step fails",
	{
		extensions: ["security.ts"],
		setup: ({ repo, git }) => {
			writeFileSync(join(repo, "main.py"), "print('main')\n");
			git("add", "-A");
			git("commit", "-qm", "init");
		},
		script: {
			agent: [
				bash("git config commit.gpgsign false && git log --grep commit"),
				write("a.py", "A = 1\n"),
				write("b.py", "B = 2\n"),
				bash("git add a.py && git commit -qm a && git add b.py && git commit -qm b && false"),
				{ text: "Done." },
			],
			security: ['{"findings": []}'],
		},
	},
	(t) => {
		const reviews = t.calls.filter((c) => c.who === "security");
		check(t, "git commands that don't commit add no review", reviews.length === 1);
		const p = reviews[0]?.text ?? "";
		check(t, "the review covers both commits", p.includes("a.py") && p.includes("b.py") && !p.includes("main.py"));
	},
);

scenario(
	"heads-up: a note shows in the transcript but never reaches the agent",
	{
		extensions: ["heads-up.ts"],
		env: { PI_HEADS_UP_EVERY: "2", PI_HEADS_UP: "1" },
		script: {
			agent: [bash("echo one"), bash("echo two"), bash("echo three"), { text: "All tests pass." }],
			headsUp: [
				JSON.stringify({ note: { kind: "heads_up", text: "NOTE-1: the agent skipped the slow test suite.", evidence: "x" } }),
				'{"note": null}',
			],
		},
	},
	(t) => {
		const checks = t.calls.filter((c) => c.who === "headsUp");
		check(t, "checks ran after steps and at the end", checks.length === 2);
		const notes = t.entries.filter((e) => e.type === "custom" && e.customType === "heads-up");
		check(t, "one note saved", notes.length === 1 && notes[0].data.kind === "heads_up" && notes[0].data.text.startsWith("NOTE-1"));
		check(t, "agent never saw the note", !t.calls.some((c) => c.who === "agent" && c.text.includes("NOTE-1")));
		check(t, "second check was told about the first note", checks[1]?.text.includes("<earlier_notes>") && checks[1]?.text.includes("NOTE-1"));
		check(t, "check saw the session", checks[0]?.text.includes("echo two"));
	},
);

scenario(
	"heads-up: off in print mode and subagents unless PI_HEADS_UP=1",
	{
		extensions: ["heads-up.ts"],
		env: { PI_HEADS_UP_EVERY: "1", PI_HEADS_UP: "" },
		script: { agent: [bash("echo a"), { text: "ok" }], headsUp: ["not json"] },
	},
	(t) => check(t, "no checks ran", !t.calls.some((c) => c.who === "headsUp")),
);

scenario(
	"heads-up: a reply that isn't JSON adds no note",
	{
		extensions: ["heads-up.ts"],
		env: { PI_HEADS_UP_EVERY: "1", PI_HEADS_UP: "1" },
		script: { agent: [bash("echo a"), { text: "ok" }], headsUp: ["sure, here's a thought"] },
	},
	(t) => {
		check(t, "a check ran", t.calls.some((c) => c.who === "headsUp"));
		check(t, "no note saved", !t.entries.some((e) => e.customType === "heads-up"));
	},
);

console.log(failed ? `\n${failed} check(s) failed` : "\nall checks passed");
process.exit(failed ? 1 : 0);
