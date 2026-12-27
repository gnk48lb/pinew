/**
 * One more, optional argument for pi's shell tool: `description`, a short line saying what the command does.
 *
 * A client that draws tool calls from their arguments needs that line from the model (pixie uses it as the call's title; read / edit / write
 * already carry a path). This replaces the built-in `bash` (and, on Windows, `powershell`) with the same definition plus the argument, and
 * drops the argument again before the command runs. pi's own terminal UI looks as before.
 *
 * - Registered in session_start, not at load time: a load-time registration turns bash back on for someone whose `defaultTools` leaves it out.
 * - Only pi's own tool is replaced. If another extension already replaced it (a sandbox, a remote shell), or it is not there (--tools,
 *   --exclude-tools, --no-builtin-tools), nothing happens.
 * - shellPath and shellCommandPrefix are passed on, as pi does for its own bash tool.
 *
 * Cost: a few dozen tokens more in the fixed (cached) part of every request, and one short sentence of output per command.
 * PINEW_BASH_DESCRIPTION=off turns it off.
 */
import { homedir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { createBashToolDefinition, createPowerShellToolDefinition, type ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const PARAM = "One short line in the user's language saying what this command does";

type Tool = Parameters<ExtensionAPI["registerTool"]>[0];

// What pi does to the `shellPath` setting before its own bash tool sees it (utils/paths.ts, not exported): drive paths the Git Bash way, ~, file://
function expandShellPath(p: string | undefined): string | undefined {
	if (!p) return p;
	const windows = process.platform === "win32";
	const drive = windows && !p.includes("\\") ? p.match(/^\/(?:mnt\/|cygdrive\/)?([a-z])(?:\/(.*))?$/i) : null;
	if (drive) p = `${drive[1].toUpperCase()}:\\${(drive[2] ?? "").replaceAll("/", "\\")}`;
	if (p === "~") return homedir();
	if (p.startsWith("~/") || (windows && p.startsWith("~\\"))) return join(homedir(), p.slice(2));
	return p.startsWith("file://") ? fileURLToPath(p) : p;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function withDescription(base: any): Tool {
	return {
		...base,
		parameters: Type.Object({ ...base.parameters.properties, description: Type.Optional(Type.String({ description: PARAM })) }),
		execute: (id: string, params: Record<string, unknown>, signal: AbortSignal | undefined, onUpdate: unknown, ctx: unknown) => {
			const { description: _forTheClient, ...rest } = params;
			return base.execute(id, rest, signal, onUpdate, ctx);
		},
	};
}

export default function (pi: ExtensionAPI) {
	if (process.env.PINEW_BASH_DESCRIPTION === "off") return;
	const replaced = new Set<string>(); // replaced by this instance: a later session_start registers them again, for the new cwd

	pi.on("session_start", (_event, ctx) => {
		const replace = (name: string, make: () => unknown) => {
			const now = pi.getAllTools().find((t) => t.name === name);
			if (!now || (now.sourceInfo?.source !== "builtin" && !replaced.has(name))) return;
			pi.registerTool(withDescription(make()));
			replaced.add(name);
		};
		const settings = pi.getSettings();
		replace("bash", () => createBashToolDefinition(ctx.cwd, { shellPath: expandShellPath(settings.shellPath), commandPrefix: settings.shellCommandPrefix }));
		if (process.platform === "win32") replace("powershell", () => createPowerShellToolDefinition(ctx.cwd));
	});
}
