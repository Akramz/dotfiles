import { convertToLlm, type ExtensionAPI, serializeConversation } from "@earendil-works/pi-coding-agent";
import { Box, Text } from "@earendil-works/pi-tui";
import { ask, parseJson, pickModel } from "./lib/side-model.ts";

const EVERY = Number(process.env.PI_HEADS_UP_EVERY || 6);
const MAX_CHECKS = 30;
const MAX_CHARS = 60_000;
const TIMEOUT = 60_000;
const LABEL = { heads_up: "Heads up", you_should_know: "You should know" } as const;

type Note = { kind: keyof typeof LABEL; text: string };

const PROMPT = `You watch a coding agent's session for its user. Flag at most ONE thing the user would
want to know now and has likely missed. The bar is high: most checks should return null.

Flag only:
- heads_up: a decision the agent made without telling the user: a tradeoff, a requirement it
  relaxed or dropped, a test or check it skipped or weakened, an assumption it never stated, a result
  that is probably wrong, or work that drifted from what the user asked.
- you_should_know: how something works (a tool, the codebase, a library) that matters for the
  user's goal and that the session shows they don't know.

Never flag: what the agent already said plainly to the user, style nits, normal progress, things
already in earlier notes, or guesses without evidence in the session.

Reply with JSON only, either {"note": null} or
{"note": {"kind": "heads_up" | "you_should_know", "text": "one or two plain sentences", "evidence": "what in the session shows it"}}`;

export default function (pi: ExtensionAPI) {
	let enabled = process.env.PI_HEADS_UP !== "0";
	let steps = 0;
	let checks = 0;
	let running: Promise<void> | undefined;

	const notes = (ctx: any): Note[] =>
		ctx.sessionManager.getBranch().flatMap((e: any) => (e.type === "custom" && e.customType === "heads-up" ? [e.data] : []));

	const check = (ctx: any) => {
		if (running || checks >= MAX_CHECKS) return running;
		checks++;
		steps = 0;
		running = (async () => {
			const branch = ctx.sessionManager.getBranch().flatMap((e: any) => (e.type === "message" ? [e.message] : []));
			const firstUser = branch.find((m: any) => m.role === "user");
			const earlier = notes(ctx);
			const prompt = [
				PROMPT,
				firstUser && `\n<first_request>\n${serializeConversation(convertToLlm([firstUser]))}\n</first_request>`,
				`\n<session>\n${serializeConversation(convertToLlm(branch)).slice(-MAX_CHARS)}\n</session>`,
				earlier.length && `\n<earlier_notes>\n${earlier.map((n) => `- ${n.text}`).join("\n")}\n</earlier_notes>`,
			]
				.filter(Boolean)
				.join("\n");
			const model = pickModel(ctx, "PI_HEADS_UP_MODEL", "github-copilot/claude-sonnet-5.5");
			const note = parseJson(await ask(ctx, model, prompt, AbortSignal.timeout(TIMEOUT)))?.note;
			if (!note?.text || !(note.kind in LABEL)) return;
			pi.appendEntry("heads-up", { kind: note.kind, text: String(note.text).trim() });
		})()
			.catch((e) => {
				if (process.env.PI_HEADS_UP_DEBUG) console.error(`heads-up check failed: ${e.message}`);
			})
			.finally(() => (running = undefined));
		return running;
	};

	pi.registerEntryRenderer("heads-up", (entry: any, _opts, theme) => {
		const n = entry.data as Note;
		const box = new Box(1, 0, (t: string) => theme.bg("customMessageBg", t));
		box.addChild(new Text(`${theme.bold(theme.fg("warning", LABEL[n.kind] ?? "Heads up"))}  ${n.text}`));
		return box;
	});

	const active = (ctx: any) => enabled && (ctx.hasUI || process.env.PI_HEADS_UP === "1");

	pi.on("turn_end", async (event, ctx) => {
		if (!active(ctx)) return;
		steps += event.toolResults.length;
		if (steps >= EVERY) void check(ctx);
	});

	pi.on("agent_before_settle", async (_event, ctx) => {
		if (!active(ctx)) return;
		const settle = async () => {
			await running;
			if (steps > 0) await check(ctx);
		};
		if (ctx.hasUI) void settle();
		else await settle();
	});

	pi.registerCommand("heads-up", {
		description: "Side checks that flag what you might have missed: on, off, or now",
		handler: async (arg, ctx) => {
			const a = arg.trim();
			if (a === "on" || a === "off") {
				enabled = a === "on";
				return ctx.ui.notify(`heads-up ${a}`, "info");
			}
			if (a === "now") {
				ctx.ui.setStatus("heads-up", "heads-up: checking…");
				const before = notes(ctx).length;
				checks = Math.min(checks, MAX_CHECKS - 1);
				await check(ctx);
				ctx.ui.setStatus("heads-up", undefined);
				if (notes(ctx).length === before) ctx.ui.notify("heads-up: nothing to flag", "info");
				return;
			}
			ctx.ui.notify(`heads-up is ${enabled ? "on" : "off"}. Usage: /heads-up on|off|now`, "info");
		},
	});
}
