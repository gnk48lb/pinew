/**
 * verify.ts - the verification loop (pinew v1.4.2): when the agent is about to finish a message in which it changed files, run the
 * project's check command; if it fails, hand the output back to the model and let it fix the problem. At most 2 rounds per message,
 * then it stops and tells you. OFF by default.
 *
 *   pi --verify              start with the loop on
 *   /verify <command>        set the command (typed by you, so trusted), turn the loop on     e.g.  /verify npm test
 *   /verify on | off         switch the loop;  /verify  shows the state
 *   /verify run              run the check once now and show the result
 *   /verify save             write the current command to .pi/verify.json  ({"cmd": "npm test", "timeoutSec": 300, "maxRounds": 2})
 *
 * A command that comes from the project's .pi/verify.json is NOT run silently: the first time in a session pi asks you to confirm it
 * (a cloned repository must not be able to run commands on your machine just because you started pi in it). Without a UI (print / RPC
 * mode) set PINEW_VERIFY_TRUST=1 to allow it.
 *
 * How: pi's `agent_before_settle` is the last actionable boundary of a run. The handler returns the proposed entries plus one
 * custom_message and `continue: true`, which makes pi send one more request. The run is aborted (Escape) => pi skips this hook, so
 * Escape always wins. "Changed files" = an edit/write tool call, or a bash command that is not on plan mode's read-only list; a message
 * that only read things is never verified. The command runs with CI=1 (no watch mode), a timeout (default 300 s) and no stdin.
 *
 * Without a UI (pi -p) pi's notify() does nothing, so the outcome of the check would be invisible and the model's closing report
 * could read as success after the check had failed twice. There every event is written to stderr instead, one `[verify] ...` line
 * each (the way budget-guard and safety-gate report): on, passed, failed (round r/n), STILL FAILING, NOT RUN.
 * A check that cannot even start (exit 126 / 127: a tool such as uv is missing) is reported as NOT RUN too: it is an environment problem, so it is not handed to the
 * model and no fix round is spent on it.
 *
 * Prefix cost: 0 (no tool, no system-prompt text). A failure appends ONE message (the output tail, at most ~4,000 characters) per round.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import * as piPackage from "@earendil-works/pi-coding-agent";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { runCommand, type ShellConfigLike } from "./lib/shell.ts";
import { isSafeCommand } from "./plan-mode/utils.ts";

const MAX_OUTPUT = 4000;

interface Config {
	cmd: string;
	timeoutSec: number;
	maxRounds: number;
}

function clamp(n: number, lo: number, hi: number, dflt: number): number {
	return Number.isFinite(n) ? Math.min(hi, Math.max(lo, Math.floor(n))) : dflt;
}

function loadFile(cwd: string): { cfg?: Config; error?: string } {
	const p = join(cwd, ".pi", "verify.json");
	if (!existsSync(p)) return {};
	try {
		const j = JSON.parse(readFileSync(p, "utf-8"));
		const cmd = typeof j.cmd === "string" ? j.cmd.trim() : "";
		if (!cmd || cmd.length > 500) return { error: '.pi/verify.json needs a "cmd" string of 1-500 characters' };
		return { cfg: { cmd, timeoutSec: clamp(Number(j.timeoutSec ?? 300), 5, 1800, 300), maxRounds: clamp(Number(j.maxRounds ?? 2), 1, 3, 2) } };
	} catch (e) {
		return { error: `.pi/verify.json is not valid JSON (${e})` };
	}
}

// Linux / macOS / WSL: sh -c, as always. Native Windows: the shell pi's own bash tool uses (Git Bash); see lib/shell.ts.
function run(cmd: string, cwd: string, timeoutSec: number): Promise<{ ok: boolean; code: number; timedOut: boolean; out: string }> {
	const api = piPackage as unknown as { getShellConfig?: () => ShellConfigLike; SHELL_COMMAND_ENV_VAR?: string };
	return runCommand(cmd, cwd, timeoutSec, { resolveShell: () => api.getShellConfig?.(), envVar: api.SHELL_COMMAND_ENV_VAR });
}

function tail(out: string): string {
	const t = out.split("\n").slice(-80).join("\n");
	return t.length > MAX_OUTPUT ? `...${t.slice(-MAX_OUTPUT)}` : t;
}

/** The last few non-empty lines of the output on one line, for the stderr report. */
function lastLines(out: string, n: number): string {
	return out.split("\n").map((l) => l.trim()).filter(Boolean).slice(-n).map((l) => l.slice(0, 150)).join(" | ");
}

/** With a UI: a notification (Chinese). Without one: one English line on stderr, because pi's notify() is a no-op there. */
function say(ctx: ExtensionContext, level: "info" | "warning" | "error", zh: string, en: string): void {
	if (ctx.hasUI) ctx.ui.notify(zh, level);
	else console.error(`[verify] ${en.replace(/\s+/g, " ").slice(0, 500)}`);
}

export default function verifyExtension(pi: ExtensionAPI) {
	pi.registerFlag("verify", { description: "Run the project's check after the agent edits files and let it fix failures (see /verify)", type: "boolean", default: false });

	let enabled = false;
	let typed: Config | undefined; // /verify <cmd>: typed by the user, so trusted
	let confirmed: string | undefined; // a command from .pi/verify.json that the user confirmed in this session
	let rounds = 0; // continuations asked for in the current user message
	let edited = false; // did this user message change files?
	let continuing = false; // the next run is our own continuation: do not reset the counters

	const setStatus = (ctx: ExtensionContext, text?: string) => ctx.ui.setStatus("pinew-verify", text ?? (enabled ? "verify:on" : undefined));

	async function resolveConfig(ctx: ExtensionContext): Promise<Config | undefined> {
		if (typed) return typed;
		const f = loadFile(ctx.cwd);
		if (f.error) {
			say(ctx, "warning", `验证：${f.error}`, `check NOT RUN: ${f.error}`);
			return undefined;
		}
		if (!f.cfg) {
			say(ctx, "warning", '验证：还没有验证命令。用 /verify <命令>，或在项目里写 .pi/verify.json：{"cmd":"npm test"}', 'check NOT RUN: no check command; write .pi/verify.json, e.g. {"cmd":"npm test"}');
			return undefined;
		}
		if (confirmed === f.cfg.cmd || process.env.PINEW_VERIFY_TRUST === "1") return f.cfg;
		if (!ctx.hasUI) {
			say(ctx, "warning", "验证：.pi/verify.json 里的命令要先确认，这里没有界面；设 PINEW_VERIFY_TRUST=1，或用 /verify <命令>", `check NOT RUN: the command in .pi/verify.json (${f.cfg.cmd}) needs confirmation and there is no UI; set PINEW_VERIFY_TRUST=1`);
			return undefined;
		}
		const yes = await ctx.ui.confirm("运行这个验证命令？", `${f.cfg.cmd}\n\n来自这个项目的 .pi/verify.json。模型改完文件后会自动运行它，失败时把输出交给模型接着修。`);
		if (!yes) {
			enabled = false;
			setStatus(ctx);
			ctx.ui.notify("验证已关闭", "info");
			return undefined;
		}
		confirmed = f.cfg.cmd;
		return f.cfg;
	}

	pi.on("session_start", async (_event, ctx) => {
		enabled = pi.getFlag("verify") === true;
		rounds = 0;
		edited = false;
		continuing = false;
		setStatus(ctx);
		if (enabled) {
			const f = loadFile(ctx.cwd);
			const trusted = ctx.hasUI || process.env.PINEW_VERIFY_TRUST === "1";
			say(
				ctx,
				"info",
				f.cfg ? `验证已开：改完文件后会跑 ${f.cfg.cmd}（第一次会先问你）` : "验证已开，但还没有命令：/verify <命令> 或写 .pi/verify.json",
				f.cfg
					? trusted
						? `on: will run after file changes: ${f.cfg.cmd}`
						: `on, but the command in .pi/verify.json (${f.cfg.cmd}) will NOT run: there is no UI to confirm it; set PINEW_VERIFY_TRUST=1`
					: `on, but there is no usable check command (${f.error ?? "no .pi/verify.json"})`,
			);
		}
	});

	pi.on("before_agent_start", async () => {
		if (!continuing) {
			rounds = 0;
			edited = false;
		}
	});

	pi.on("tool_result", async (event) => {
		const e = event as { toolName?: string; isError?: boolean; input?: { command?: unknown } };
		if (e.isError) return;
		if (e.toolName === "edit" || e.toolName === "write") edited = true;
		else if (e.toolName === "bash" && typeof e.input?.command === "string" && !isSafeCommand(e.input.command)) edited = true;
		else if (e.toolName === "powershell") edited = true; // no read-only list for it: any command may have changed files
	});

	pi.on("agent_before_settle", async (event, ctx) => {
		if (!enabled) return;
		if (!edited && rounds === 0) return; // this message changed nothing: nothing to verify
		const cfg = await resolveConfig(ctx);
		if (!cfg) return;
		setStatus(ctx, `verify:运行中 ${cfg.cmd.slice(0, 28)}`);
		// A full test suite can take minutes: show that the check is alive (the elapsed time in the status line; without an interface one stderr line a minute), so nobody presses Ctrl-C on a run that is working.
		const started = Date.now();
		const beatMs = Number(process.env.PINEW_VERIFY_BEAT_MS) > 0 ? Number(process.env.PINEW_VERIFY_BEAT_MS) : 10_000; // the env var is for the tests
		let ticks = 0;
		const beat = setInterval(() => {
			ticks++;
			const s = Math.round((Date.now() - started) / 1000);
			if (ctx.hasUI) setStatus(ctx, `verify:运行中 ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} ${cfg.cmd.slice(0, 22)}`);
			else if (ticks % 6 === 0) say(ctx, "info", "", `still running (${s} s): ${cfg.cmd}`);
		}, beatMs);
		let r: Awaited<ReturnType<typeof run>>;
		try {
			r = await run(cfg.cmd, ctx.cwd, cfg.timeoutSec);
		} finally {
			clearInterval(beat);
		}
		setStatus(ctx);
		if (r.ok) {
			say(ctx, "info", `验证通过：${cfg.cmd}`, `passed: ${cfg.cmd}`);
			continuing = false;
			rounds = 0;
			edited = false;
			return;
		}
		const why = r.timedOut ? `timed out after ${cfg.timeoutSec}s` : `exit ${r.code}`;
		// 127 = command not found, 126 = found but not executable: the check itself could not start (a tool such as uv is missing, a PATH problem). Editing code cannot fix that,
		// so it is not handed to the model (it would spend its fix rounds on it and then write a closing report about a check that never ran): say what happened and stop.
		if (!r.timedOut && (r.code === 126 || r.code === 127)) {
			say(
				ctx,
				"error",
				`验证没跑起来（exit ${r.code}：命令或工具找不到、或不能执行）：${cfg.cmd}\n${tail(r.out).split("\n").slice(-4).join("\n")}\n这不是代码的问题，没有让模型去修。先在这台机器上装好或修好这条命令，再用 /verify run 试一次。`,
				`check NOT RUN: the command could not be started (exit ${r.code}: a tool is missing or not executable), so it was NOT handed to the model; install or fix it, then run the check by hand. Last output: ${lastLines(r.out, 3) || "(none)"}. Command: ${cfg.cmd}`,
			);
			continuing = false;
			return;
		}
		if (rounds >= cfg.maxRounds) {
			say(
				ctx,
				"error",
				`验证仍然没过（已让模型修了 ${rounds} 轮），停下来了：${cfg.cmd}\n${tail(r.out).split("\n").slice(-6).join("\n")}`,
				`STILL FAILING (${why}) after ${rounds} fix round(s), stopped; do not trust a "done" in the closing report. Last output: ${lastLines(r.out, 3) || "(none)"}. Command: ${cfg.cmd}`,
			);
			continuing = false;
			return;
		}
		rounds += 1;
		continuing = true;
		say(ctx, "warning", `验证没过（第 ${rounds}/${cfg.maxRounds} 轮）：已把输出交给模型接着修`, `failed (${why}), round ${rounds}/${cfg.maxRounds}: output handed back to the model: ${cfg.cmd}`);
		const content =
			`[pinew verify] The check command failed${r.timedOut ? ` (timed out after ${cfg.timeoutSec}s)` : ` (exit ${r.code})`}: ${cfg.cmd}\n\n${tail(r.out) || "(no output)"}\n\n` +
			"Fix the cause. Do not edit test files or test configuration, and do not skip tests, just to make the check pass unless the task asks for it. If you cannot fix it, say so plainly in your report. " +
			"Your closing report must still cover everything you changed for the original task (every file), not only this fix.";
		return { entries: [...event.entries, { type: "custom_message", customType: "pinew-verify", content, display: false }], continue: true };
	});

	pi.on("agent_settled", async () => {
		continuing = false; // pi will not continue by itself any more (also after an Escape)
	});

	pi.registerCommand("verify", {
		description: "Verification loop: /verify <command> | on | off | run | save",
		handler: async (args, ctx) => {
			const a = (args ?? "").trim();
			if (a === "") {
				const f = loadFile(ctx.cwd);
				const c = typed?.cmd ?? f.cfg?.cmd;
				ctx.ui.notify(`验证：${enabled ? "开" : "关"}；命令：${c ?? "（没有）"}${typed ? "（你输入的）" : f.cfg ? "（.pi/verify.json）" : ""}；这条消息里已让模型修了 ${rounds} 轮`, "info");
			} else if (a === "on") {
				enabled = true;
				setStatus(ctx);
				const f = loadFile(ctx.cwd);
				ctx.ui.notify(typed ? `验证已开：${typed.cmd}` : f.cfg ? `验证已开：改完文件后会跑 ${f.cfg.cmd}（第一次会先问你）` : "验证已开，但还没有命令：/verify <命令> 或写 .pi/verify.json", "info");
			} else if (a === "off") {
				enabled = false;
				setStatus(ctx);
				ctx.ui.notify("验证已关", "info");
			} else if (a === "run") {
				const cfg = await resolveConfig(ctx);
				if (!cfg) return;
				const r = await run(cfg.cmd, ctx.cwd, cfg.timeoutSec);
				ctx.ui.notify(r.ok ? `验证通过：${cfg.cmd}` : `验证没过（exit ${r.code}${r.timedOut ? "，超时" : ""}）：${cfg.cmd}\n${tail(r.out).split("\n").slice(-8).join("\n")}`, r.ok ? "info" : "warning");
			} else if (a === "save") {
				const cmd = typed?.cmd ?? loadFile(ctx.cwd).cfg?.cmd;
				if (!cmd) {
					ctx.ui.notify("没有可保存的命令：先 /verify <命令>", "warning");
					return;
				}
				mkdirSync(join(ctx.cwd, ".pi"), { recursive: true });
				writeFileSync(join(ctx.cwd, ".pi", "verify.json"), `${JSON.stringify({ cmd, timeoutSec: typed?.timeoutSec ?? 300, maxRounds: typed?.maxRounds ?? 2 }, null, 2)}\n`);
				ctx.ui.notify("已写入 .pi/verify.json", "info");
			} else if (a.length <= 500) {
				typed = { cmd: a, timeoutSec: 300, maxRounds: 2 };
				enabled = true;
				setStatus(ctx);
				ctx.ui.notify(`验证已开：改完文件后会跑 ${a}（最多让模型修 2 轮）`, "info");
			} else {
				ctx.ui.notify("命令太长（最多 500 字符）", "warning");
			}
		},
	});
}
