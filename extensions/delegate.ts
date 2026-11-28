/**
 * delegate.ts - hand a read-heavy job to a helper agent (pinew v1.5.0). OFF by default.
 *
 *   pi --delegate         make the `delegate` tool available for this session
 *   /delegate on | off    switch it in the middle of a session (changes the tool table: one cache miss, FACTS B5)
 *   /delegate             state: on/off, how many helper runs and how much they cost so far
 *
 * What the tool does: starts a second `pi` process with an empty context, read-only tools (read, grep, find, ls) and the same model, gives
 * it the task text, and returns ONLY its final answer. Everything the helper reads stays out of the main conversation.
 *
 * Why it is off by default (lesson 8, FACTS I1-I10): it only pays when you must read a lot (~13k tokens of log) AND then ask many
 * follow-ups (break-even about 6 follow-ups) AND the reply stays short; a long reply makes it worthless (37.8k characters back = 1.04x
 * the cost of reading it yourself). So the limits are built in instead of left to the model:
 *   - the reply is cut at 6,000 characters (PINEW_DELEGATE_CAP) and the cut is announced in the text the model sees;
 *   - the model is told which files the helper read, so a detail the reply lacks is read directly instead of delegated a second time
 *     (re-delegating for a missing detail was the big cost in lesson 8: FACTS I4);
 *   - the helper's tokens and cost go into the top-level `usage` of the tool result, so pi's footer, /session and RPC stats include them
 *     (FACTS F4); the status bar shows the running helper total;
 *   - at most 8 helper runs per session (PINEW_DELEGATE_MAX), 3 at a time, 300 s each (PINEW_DELEGATE_TIMEOUT_SEC);
 *   - the helper cannot edit or run commands (PINEW_DELEGATE_TOOLS to change, at your own risk) and loads no extensions, so it cannot delegate again.
 *
 * Prefix cost: 0 while off (the tool is registered but not active); about +100 tokens per request while on.
 */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { basename } from "node:path";
import { Type } from "typebox";
import { defineTool, type ExtensionAPI } from "@earendil-works/pi-coding-agent";

const CAP = Number(process.env.PINEW_DELEGATE_CAP) || 6000;
const MAX_CALLS = Number(process.env.PINEW_DELEGATE_MAX) || 8;
const TIMEOUT_MS = (Number(process.env.PINEW_DELEGATE_TIMEOUT_SEC) || 300) * 1000;
const CHILD_TOOLS = process.env.PINEW_DELEGATE_TOOLS || "read,grep,find,ls";
const MAX_PARALLEL = 3;

/** Find pi itself, the same way pi's official subagent example does. */
function piInvocation(args: string[]): { command: string; args: string[] } {
	const script = process.argv[1];
	if (script && !script.startsWith("/$bunfs/root/") && existsSync(script)) return { command: process.execPath, args: [script, ...args] };
	if (!/^(node|bun)(\.exe)?$/.test(basename(process.execPath).toLowerCase())) return { command: process.execPath, args };
	return { command: "pi", args };
}

const zero = () => ({ input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } });

let calls = 0; // helper runs in this session
let running = 0;
const spent = zero();
let statusFn: ((text: string) => void) | undefined;

const delegate = defineTool({
	name: "delegate",
	label: "Delegate",
	description:
		`Run a read-and-report job in a helper agent: empty context, read-only tools (read, grep, find, ls). Only its final answer comes back (max ${CAP} chars) plus the files it read. ` +
		"It cannot see this chat: put file paths and exactly what to report in `task`.",
	parameters: Type.Object({
		task: Type.String({ description: "Self-contained instructions: which files, what to report." }),
	}),
	async execute(_id, params, signal, _onUpdate, ctx) {
		if (calls >= MAX_CALLS) return { content: [{ type: "text", text: `[delegate] limit reached: ${MAX_CALLS} helper runs in this session. Read the files yourself.` }], details: { limit: true } };
		if (running >= MAX_PARALLEL) return { content: [{ type: "text", text: `[delegate] ${MAX_PARALLEL} helpers are already running. Wait for them or read the files yourself.` }], details: { busy: true } };
		calls++;
		running++;
		const level = pi_level();
		const args = ["--mode", "json", "-p", "--no-session", "--no-extensions", "-ns", "-np", "-nc"];
		if (ctx.model) args.push("--model", `${ctx.model.provider}/${ctx.model.id}`);
		if (level !== "off") args.push("--thinking", "low");
		args.push("--tools", CHILD_TOOLS, params.task);

		const total = zero();
		const files: string[] = [];
		let turns = 0;
		let final = "";
		let stop = "";
		let err = "";
		let stderr = "";
		let timedOut = false;
		try {
			const code = await new Promise<number>((resolve) => {
				const inv = piInvocation(args);
				const proc = spawn(inv.command, inv.args, { cwd: ctx.cwd, shell: false, stdio: ["ignore", "pipe", "pipe"] });
				let buf = "";
				const onLine = (line: string) => {
					if (!line.trim()) return;
					let ev: any;
					try {
						ev = JSON.parse(line);
					} catch {
						return;
					}
					if (ev.type !== "message_end" || !ev.message || ev.message.role !== "assistant") return;
					const m = ev.message;
					const u = m.usage;
					if (u) {
						turns++;
						total.input += u.input || 0;
						total.output += u.output || 0;
						total.cacheRead += u.cacheRead || 0;
						total.cacheWrite += u.cacheWrite || 0;
						total.totalTokens += u.totalTokens || 0;
						for (const k of ["input", "output", "cacheRead", "cacheWrite", "total"] as const) total.cost[k] += u.cost?.[k] || 0;
					}
					let text = "";
					for (const part of m.content || []) {
						if (part.type === "toolCall" && part.name === "read" && typeof part.arguments?.path === "string" && !files.includes(part.arguments.path)) files.push(part.arguments.path);
						if (part.type === "text") text = part.text;
					}
					final = text;
					if (m.stopReason) stop = m.stopReason;
					if (m.errorMessage) err = m.errorMessage;
				};
				proc.stdout.on("data", (d) => {
					buf += d.toString();
					const ls = buf.split("\n");
					buf = ls.pop() || "";
					for (const l of ls) onLine(l);
				});
				proc.stderr.on("data", (d) => {
					stderr += d.toString();
				});
				proc.on("close", (c) => {
					clearTimeout(timer);
					if (buf.trim()) onLine(buf);
					resolve(c ?? 0);
				});
				proc.on("error", () => {
					clearTimeout(timer);
					resolve(1);
				});
				const kill = () => {
					proc.kill("SIGTERM");
					setTimeout(() => proc.kill("SIGKILL"), 5000);
				};
				const timer = setTimeout(() => {
					timedOut = true;
					kill();
				}, TIMEOUT_MS);
				if (signal) {
					if (signal.aborted) kill();
					else signal.addEventListener("abort", kill, { once: true });
				}
			});
			for (const k of ["input", "output", "cacheRead", "cacheWrite", "totalTokens"] as const) spent[k] += total[k];
			for (const k of ["input", "output", "cacheRead", "cacheWrite", "total"] as const) spent.cost[k] += total.cost[k];
			statusFn?.(`助手 ${calls} 次 $${spent.cost.total.toFixed(5)}`);

			const failed = code !== 0 || stop === "error" || stop === "aborted" || timedOut;
			let text: string;
			if (failed) {
				text = `[delegate] the helper failed${timedOut ? ` (timed out after ${TIMEOUT_MS / 1000}s)` : ""}: ${err || stderr.slice(0, 400) || final || "no output"}`;
			} else {
				text = final || "(the helper returned no text)";
				if (text.length > CAP) text = `${text.slice(0, CAP)}\n[delegate] reply truncated: ${CAP} of ${final.length} characters. Ask a narrower question, or read the files yourself.`;
				if (files.length > 0)
					text += `\n[delegate] files the helper read: ${files.slice(0, 20).join(", ")}${files.length > 20 ? ` (+${files.length - 20} more)` : ""}. ` +
						"A detail that is not in the reply above is in those files: read them yourself instead of delegating again.";
			}
			const res: any = { content: [{ type: "text", text }], details: { exit: code, turns, files, truncated: !failed && final.length > CAP, usage: total } };
			if (failed) res.isError = true;
			res.usage = total; // counted by pi's footer, /session and RPC stats; never sent to the model (FACTS F4)
			return res;
		} finally {
			running--;
		}
	},
});

let pi_level: () => string = () => "low";

export default function delegateExtension(pi: ExtensionAPI) {
	pi.registerTool(delegate);
	pi.registerFlag("delegate", { description: "Make the delegate (helper agent) tool available in this session (about +100 prompt tokens per request)", type: "boolean", default: false });
	pi_level = () => String(pi.getThinkingLevel());
	let enabled = false;

	const apply = (on: boolean) => {
		const active = pi.getActiveTools();
		const has = active.includes("delegate");
		if (on && !has) pi.setActiveTools([...active, "delegate"]);
		if (!on && has) pi.setActiveTools(active.filter((t) => t !== "delegate"));
	};

	pi.on("session_start", async (_event, ctx) => {
		calls = 0;
		running = 0;
		Object.assign(spent, zero());
		statusFn = (text) => ctx.ui.setStatus("pinew-delegate", text);
		enabled = pi.getFlag("delegate") === true || process.env.PINEW_DELEGATE === "1";
		apply(enabled);
		if (enabled) ctx.ui.setStatus("pinew-delegate", "助手:可用");
	});

	pi.registerCommand("delegate", {
		description: "Helper agent for read-heavy jobs: /delegate on | off (default off)",
		handler: async (args, ctx) => {
			const a = (args ?? "").trim();
			if (a === "on" || a === "off") {
				enabled = a === "on";
				apply(enabled);
				ctx.ui.setStatus("pinew-delegate", enabled ? "助手:可用" : undefined);
				ctx.ui.notify(enabled ? "助手（delegate）已开：每个请求多约 100 token，这次切换会断一次缓存" : "助手（delegate）已关：这次切换会断一次缓存", "info");
			} else {
				ctx.ui.notify(`助手（delegate）：${enabled ? "开" : "关"}；本会话已跑 ${calls} 次，花费 $${spent.cost.total.toFixed(5)}（上限 ${MAX_CALLS} 次，回传最多 ${CAP} 字符）。用法：/delegate on|off`, "info");
			}
		},
	});
}
