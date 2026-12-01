// Port of Claude Code's security-guidance plugin: rule warnings on edits, and a model review of each
// commit whose high-risk findings go back to the agent. Rules: ~/.claude/claude-security-guidance.md
// and <repo>/.claude/claude-security-guidance.md(.local.md), shared with Claude Code.
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { matchRules } from "./lib/sec-patterns.ts";
import { ask, parseJson, pickModel } from "./lib/side-model.ts";

const MAX_DIFF = 100_000;
const MAX_FILES = 60_000;
const MAX_RULES = 8_000;
const MAX_PER_HOUR = 20;
const COMMIT = /\bgit\b(?:\s+-C\s+\S+)?[^|;&\n]*\bcommit\b/;

type Finding = { file: string; line?: number; category: string; severity: string; code?: string; explanation: string; fix: string };
type Review = { sha: string; done: boolean; findings: Finding[]; delivered: boolean };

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

async function review(pi: ExtensionAPI, ctx: any, sha: string): Promise<Finding[]> {
	const top = (await git(pi, ctx.cwd, ["rev-parse", "--show-toplevel"])).trim() || ctx.cwd;
	const diff = (await git(pi, top, ["show", "--format=commit %H%n%s%n", sha])).slice(0, MAX_DIFF);
	const changed = (await git(pi, top, ["show", "--format=", "--name-only", "--diff-filter=AM", sha])).split("\n").filter(Boolean);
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
	const reply = parseJson(await ask(ctx, model, prompt));
	return (reply?.findings ?? []).filter((f: Finding) => ["critical", "high"].includes(String(f.severity).toLowerCase()));
}

function report(r: Review) {
	const items = r.findings.map((f, i) => {
		const where = f.line ? `${f.file}:${f.line}` : f.file;
		return [`${i + 1}. [${f.severity.toUpperCase()}] ${f.category} in ${where}`, f.code && `   \`${f.code.trim()}\``, `   ${f.explanation}`, `   Fix: ${f.fix}`]
			.filter(Boolean)
			.join("\n");
	});
	return `Security review of commit ${r.sha.slice(0, 7)} found ${r.findings.length} issue(s). Fix them in a new commit, or tell the user why they are safe:\n\n${items.join("\n\n")}`;
}

export default function (pi: ExtensionAPI) {
	if (process.env.SECURITY_GUIDANCE_DISABLE === "1") return;
	const warned = new Set<string>();
	const reviews: Review[] = [];
	const running = new Set<Promise<void>>();
	const started: number[] = [];

	const deliver = () => {
		const ready = reviews.filter((r) => r.done && !r.delivered && r.findings.length);
		for (const r of ready) r.delivered = true;
		return ready.map((r) => ({ type: "custom_message" as const, customType: "security-review", content: report(r), display: true }));
	};

	pi.on("tool_result", async (event, ctx) => {
		const input = event.input as any;
		if (event.isError) return;

		if (event.toolName === "edit" || event.toolName === "write") {
			const path = String(input?.path ?? "");
			const text = event.toolName === "write" ? String(input?.content ?? "") : (input?.edits ?? []).map((e: any) => e.newText).join("\n");
			const hits = matchRules(path, text).filter((r) => !warned.has(`${path}\0${r.name}`));
			if (!hits.length) return;
			for (const r of hits) warned.add(`${path}\0${r.name}`);
			const note = hits.map((r) => `⚠️ Security (${r.name}): ${r.reminder}`).join("\n\n");
			return { content: [...event.content, { type: "text", text: `\n\n${note}` }] };
		}

		if (event.toolName !== "bash" || !COMMIT.test(String(input?.command ?? ""))) return;
		const sha = (await git(pi, ctx.cwd, ["rev-parse", "HEAD"])).trim();
		if (!sha || reviews.some((r) => r.sha === sha)) return;
		const now = Date.now();
		while (started.length && now - started[0] > 3_600_000) started.shift();
		if (started.length >= MAX_PER_HOUR) return;
		started.push(now);

		const r: Review = { sha, done: false, findings: [], delivered: false };
		reviews.push(r);
		if (ctx.hasUI) ctx.ui.setStatus("security", `security: reviewing ${sha.slice(0, 7)}…`);
		const job = review(pi, ctx, sha)
			.then((f) => void (r.findings = f))
			.catch((e) => {
				if (process.env.PI_SECURITY_DEBUG) console.error(`security review failed: ${e.message}`);
			})
			.finally(() => {
				r.done = true;
				running.delete(job);
				if (ctx.hasUI && !running.size) ctx.ui.setStatus("security", undefined);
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
