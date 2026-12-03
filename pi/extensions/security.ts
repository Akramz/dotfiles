import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { resolve } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { matchRules } from "./lib/sec-patterns.ts";
import { ask, parseJson, pickModel } from "./lib/side-model.ts";

const MAX_DIFF = 100_000;
const MAX_FILES = 60_000;
const MAX_RULES = 8_000;
const MAX_PER_HOUR = 20;
const REVIEW_TIMEOUT = 180_000;
const EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904";
const COMMIT = /\bgit(?:\s+-[cC]\s+\S+)*\s+commit(?![\w-])/;

type Finding = { file: string; line?: number; category: string; severity: string; code?: string; explanation: string; fix: string };
type Review = { sha: string; label: string; done: boolean; findings: Finding[]; delivered: boolean };

const read = (p: string) => (existsSync(p) ? readFileSync(p, "utf8").trim() : "");

const PROMPT = `You are a senior application security engineer reviewing one git commit.
Report only vulnerabilities this commit introduces that have a concrete attack path from untrusted
input (any request field, uploaded or fetched file, project config from a cloned repo, another user)
to a dangerous sink. Most commits are benign: an empty list is the usual answer.

Look for: injection (SQL, shell, argv flags, templates, code eval), XSS, SSRF and allowlist bypasses,
path traversal and arbitrary file access, unsafe deserialization (pickle, torch.load, yaml.load),
XXE, auth bypass, IDOR and missing ownership checks (compare against sibling handlers), hardcoded
real secrets, weak randomness or crypto for security values, TLS verification turned off, secrets
written world-readable, untrusted env passed to subprocesses, GitHub Actions injection, and agents or
subprocesses started with permission checks turned off. A comment that claims safety is not proof.

Do not report: DoS, missing rate limits or timeouts, theoretical races, log spoofing, crashes,
parameterized SQL or ORM queries, non-secret config values, dev fallback secrets, web bugs in CLI
tools or scripts whose inputs are the user's own (CLI args and env vars are trusted), issues
unrelated to this commit, or lines whose comment explains why they are safe.

Severity: critical = exploitable RCE, auth bypass or data breach; high = a real vulnerability such
as IDOR, SQLi or XSS; medium = defense in depth; low = best practice.

Reply with JSON only:
{"findings": [{"file": "path", "line": 12, "category": "short name", "severity": "critical|high|medium|low",
"code": "the vulnerable line", "explanation": "how an attacker exploits it", "fix": "the change to make"}]}`;

async function git(pi: ExtensionAPI, cwd: string, args: string[]) {
	const r = await pi.exec("git", args, { cwd, timeout: 15_000 });
	return r.code === 0 ? r.stdout : "";
}

function repoDir(command: string, cwd: string) {
	const m = command.match(/\bgit\s+-C\s+("[^"]+"|'[^']+'|\S+)/) ?? command.match(/^\s*cd\s+("[^"]+"|'[^']+'|\S+)\s*&&/);
	if (!m) return cwd;
	return resolve(cwd, m[1].replace(/^["']|["']$/g, "").replace(/^~(?=\/|$)/, homedir()));
}

async function review(pi: ExtensionAPI, ctx: any, r: Review, dir: string, before: string, signal: AbortSignal): Promise<Finding[]> {
	const top = (await git(pi, dir, ["rev-parse", "--show-toplevel"])).trim() || dir;
	const sha = r.sha;
	const commits = (await git(pi, top, ["rev-list", "--reverse", before ? `${before}..${sha}` : sha])).split("\n").filter(Boolean);
	if (!commits.length) return [];
	if (commits.length > 1) r.label = `commits ${commits[0].slice(0, 7)}..${sha.slice(0, 7)}`;
	const base = (await git(pi, top, ["rev-parse", "--verify", "-q", `${commits[0]}^`])).trim() || EMPTY_TREE;
	const log = await git(pi, top, ["show", "-s", "--format=commit %H%n%s%n", ...commits]);
	const diff = (log + (await git(pi, top, ["diff", base, sha]))).slice(0, MAX_DIFF);
	const changed = (await git(pi, top, ["diff", "--name-only", "--diff-filter=AM", base, sha])).split("\n").filter(Boolean);
	let files = "";
	for (const f of changed) {
		const body = await git(pi, top, ["show", `${sha}:${f}`]);
		if (body.includes("\0") || files.length + body.length > MAX_FILES) continue;
		files += `<file path="${f}">\n${body}\n</file>\n`;
	}
	const rules = [
		read(`${homedir()}/.claude/claude-security-guidance.md`),
		read(`${top}/.claude/claude-security-guidance.md`),
		read(`${top}/.claude/claude-security-guidance.local.md`),
	]
		.filter(Boolean)
		.join("\n\n")
		.slice(0, MAX_RULES);

	const prompt = [
		PROMPT,
		rules && `\nProject security rules:\n<rules>\n${rules}\n</rules>`,
		`\n<diff>\n${diff}\n</diff>`,
		files && `\nFull text of the changed files after the commit:\n${files}`,
	]
		.filter(Boolean)
		.join("\n");
	const model = pickModel(ctx, "PI_SECURITY_MODEL", "github-copilot/claude-opus-5.5");
	const reply = parseJson(await ask(ctx, model, prompt, signal));
	return (reply?.findings ?? []).filter((f: Finding) => ["critical", "high"].includes(String(f.severity).toLowerCase()));
}

function report(r: Review) {
	const items = r.findings.map((f, i) => {
		const where = f.line ? `${f.file}:${f.line}` : f.file;
		return [`${i + 1}. [${f.severity.toUpperCase()}] ${f.category} in ${where}`, f.code && `   \`${f.code.trim()}\``, `   ${f.explanation}`, `   Fix: ${f.fix}`]
			.filter(Boolean)
			.join("\n");
	});
	return `Security review of ${r.label} found ${r.findings.length} issue(s). Fix them in a new commit, or tell the user why they are safe:\n\n${items.join("\n\n")}`;
}

export default function (pi: ExtensionAPI) {
	if (process.env.SECURITY_GUIDANCE_DISABLE === "1") return;
	const warned = new Set<string>();
	const reviews: Review[] = [];
	const running = new Set<Promise<void>>();
	const started: number[] = [];
	const pending = new Map<string, { dir: string; head: string }>();

	const deliver = () => {
		const ready = reviews.filter((r) => r.done && !r.delivered && r.findings.length);
		for (const r of ready) r.delivered = true;
		return ready.map((r) => ({ type: "custom_message" as const, customType: "security-review", content: report(r), display: true }));
	};

	const status = (ctx: any, text?: string) => {
		try {
			if (ctx.hasUI) ctx.ui.setStatus("security", text);
		} catch {}
	};

	pi.on("tool_call", async (event, ctx) => {
		const command = String((event.input as any)?.command ?? "");
		if (event.toolName !== "bash" || !COMMIT.test(command)) return;
		const dir = repoDir(command, ctx.cwd);
		pending.set(event.toolCallId, { dir, head: (await git(pi, dir, ["rev-parse", "-q", "--verify", "HEAD"])).trim() });
	});

	pi.on("tool_result", async (event, ctx) => {
		const input = event.input as any;

		if (event.toolName === "edit" || event.toolName === "write") {
			if (event.isError) return;
			const path = String(input?.path ?? "");
			const text = event.toolName === "write" ? String(input?.content ?? "") : (input?.edits ?? []).map((e: any) => e.newText).join("\n");
			const hits = matchRules(path, text).filter((r) => !warned.has(`${path}\0${r.name}`));
			if (!hits.length) return;
			for (const r of hits) warned.add(`${path}\0${r.name}`);
			const note = hits.map((r) => `⚠️ Security (${r.name}): ${r.reminder}`).join("\n\n");
			return { content: [...event.content, { type: "text", text: `\n\n${note}` }] };
		}

		const before = pending.get(event.toolCallId);
		if (!before) return;
		pending.delete(event.toolCallId);
		const sha = (await git(pi, before.dir, ["rev-parse", "-q", "--verify", "HEAD"])).trim();
		if (!sha || sha === before.head || reviews.some((r) => r.sha === sha)) return;
		const now = Date.now();
		while (started.length && now - started[0] > 3_600_000) started.shift();
		if (started.length >= MAX_PER_HOUR) return;
		started.push(now);

		const r: Review = { sha, label: `commit ${sha.slice(0, 7)}`, done: false, findings: [], delivered: false };
		reviews.push(r);
		status(ctx, `security: reviewing ${sha.slice(0, 7)}…`);
		const signal = AbortSignal.any([AbortSignal.timeout(REVIEW_TIMEOUT), ...(ctx.signal ? [ctx.signal] : [])]);
		const job = review(pi, ctx, r, before.dir, before.head, signal)
			.then((f) => void (r.findings = f))
			.catch((e) => {
				if (process.env.PI_SECURITY_DEBUG) console.error(`security review failed: ${e.message}`);
			})
			.finally(() => {
				r.done = true;
				running.delete(job);
				if (!running.size) status(ctx, undefined);
			});
		running.add(job);
	});

	pi.on("turn_end", async (event) => {
		const entries = deliver();
		if (entries.length) return { entries: [...event.entries, ...entries] };
	});

	pi.on("agent_before_settle", async (event) => {
		await Promise.all(running);
		const entries = deliver();
		if (entries.length) return { entries: [...event.entries, ...entries], continue: true };
	});
}
