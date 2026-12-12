import { existsSync } from "node:fs";
import { type ExtensionAPI, getAgentDir } from "@earendil-works/pi-coding-agent";

const entry = `${getAgentDir()}/npm/node_modules/@injaneity/pi-computer-use/extensions/computer-use.ts`;
const skip = new Set(["launch_browser", "navigate_browser", "evaluate_browser"]);

export default async function (pi: ExtensionAPI) {
	if (process.platform !== "darwin" || !existsSync(entry)) return;
	const registerTool: ExtensionAPI["registerTool"] = (tool) => {
		if (!skip.has(tool.name)) pi.registerTool(tool);
	};
	(await import(entry)).default({ ...pi, registerTool });
}
