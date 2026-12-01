// One-shot model calls for side checks that stay out of the session.
import { uuidv7 } from "@earendil-works/pi-ai";

export function pickModel(ctx: any, envVar: string, fallback: string) {
	const [provider, ...rest] = (process.env[envVar] || fallback).split("/");
	return ctx.modelRegistry.find(provider, rest.join("/")) ?? ctx.model;
}

export async function ask(ctx: any, model: any, prompt: string, signal?: AbortSignal): Promise<string> {
	const r = await ctx.modelRegistry.complete(
		model,
		{ messages: [{ role: "user", content: [{ type: "text", text: prompt }], timestamp: Date.now() }] },
		{ cacheRetention: "none", sessionId: uuidv7(), signal },
	);
	if (r.stopReason === "error") throw new Error(r.errorMessage || "model call failed");
	return r.content.flatMap((b: any) => (b.type === "text" ? [b.text] : [])).join("\n");
}

export function parseJson(text: string): any {
	const start = text.indexOf("{");
	const end = text.lastIndexOf("}");
	if (start < 0 || end < start) return undefined;
	try {
		return JSON.parse(text.slice(start, end + 1));
	} catch {
		return undefined;
	}
}
