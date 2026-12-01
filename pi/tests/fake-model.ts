// Test-only model "faux/m". The main agent follows SCRIPT; side checks get canned replies.
// Every request is appended to $FAKE_LOG as one JSON line.
import { appendFileSync, readFileSync } from "node:fs";
import { fauxAssistantMessage, fauxProvider, fauxToolCall } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

type Step = { tool: string; args: object } | { text: string };
type Script = { agent: Step[]; security?: string[]; headsUp?: string[] };

export default function (pi: ExtensionAPI) {
	const script: Script = JSON.parse(readFileSync(process.env.FAKE_SCRIPT!, "utf8"));
	const seen = { agent: 0, security: 0, headsUp: 0 };
	const faux = fauxProvider({ provider: "faux", models: [{ id: "m", contextWindow: 200_000 }] });

	const reply = (context: any) => {
		const msgs = context.messages.filter((m: any) => m.role !== "system");
		const text = JSON.stringify(msgs);
		const first = msgs[0]?.content?.[0]?.text ?? "";
		const who = first.startsWith("You are a senior application security engineer")
			? "security"
			: first.startsWith("You watch a coding agent's session")
				? "headsUp"
				: "agent";
		appendFileSync(process.env.FAKE_LOG!, `${JSON.stringify({ who, n: seen[who], text })}\n`);
		const i = seen[who]++;
		if (who !== "agent") return fauxAssistantMessage((script[who] ?? [])[Math.min(i, (script[who]?.length ?? 1) - 1)] ?? "{}");
		const step = script.agent[i];
		if (!step) return fauxAssistantMessage("ok");
		if ("text" in step) return fauxAssistantMessage(step.text);
		return fauxAssistantMessage(fauxToolCall(step.tool, step.args as any), { stopReason: "toolUse" });
	};

	faux.setResponses(Array.from({ length: 500 }, () => reply));
	pi.registerProvider(faux.provider);
}
