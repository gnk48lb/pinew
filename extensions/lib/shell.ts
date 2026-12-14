/**
 * Run a command that a person chose (the /verify check) in the right shell.
 *
 * Linux, macOS and WSL: `sh -c <command>`, exactly as before.
 *
 * Native Windows: `sh` is usually not on PATH. pi's own bash tool finds Git Bash (getShellConfig) and may hand the command over in an
 * environment variable or on stdin, because Git Bash cuts long or multi-line `-c` arguments; the same shell and the same hand-over are
 * used here, and a timeout kills the whole process tree (taskkill /T), because killing only bash.exe leaves its children holding the pipes.
 *
 * No import from pi, so this file can be tested on any machine (tools/check.py group "windows readiness"). It lives in lib/, which has
 * no index.ts, so pi does not try to load it as an extension.
 */
import { execFile } from "node:child_process";

const ANSI = /\u001b\[[0-9;?]*[ -/]*[@-~]/g;

/** What pi's getShellConfig() returns (older pi has no commandTransport: the command is appended to args). */
export interface ShellConfigLike {
	shell: string;
	args: string[];
	commandTransport?: "argv" | "stdin" | "env";
}

export interface ShellPlan {
	file: string;
	args: string[];
	env: Record<string, string>;
	stdin?: string;
}

export interface RunResult {
	ok: boolean;
	code: number;
	timedOut: boolean;
	out: string;
}

export interface RunOptions {
	platform?: string; // default: process.platform
	resolveShell?: () => ShellConfigLike | undefined; // pi's getShellConfig; only asked on Windows
	envVar?: string; // pi's SHELL_COMMAND_ENV_VAR (newer pi); default PI_BASH_COMMAND
	treeKill?: (pid: number) => void; // Windows only; default taskkill /T /F
	env?: Record<string, string>; // extra environment, below the plan's own
}

export const DEFAULT_COMMAND_ENV_VAR = "PI_BASH_COMMAND";

export function planShell(command: string, platform: string, resolveShell?: () => ShellConfigLike | undefined, envVar?: string): ShellPlan {
	if (platform !== "win32") return { file: "sh", args: ["-c", command], env: {} };
	let c: ShellConfigLike | undefined;
	try {
		c = resolveShell?.();
	} catch {
		c = undefined;
	}
	if (!c || typeof c.shell !== "string" || !c.shell || !Array.isArray(c.args)) return { file: "bash", args: ["-c", command], env: {} };
	if (c.commandTransport === "env") return { file: c.shell, args: [...c.args], env: { [envVar || DEFAULT_COMMAND_ENV_VAR]: command } };
	if (c.commandTransport === "stdin") return { file: c.shell, args: [...c.args], env: {}, stdin: command };
	return { file: c.shell, args: [...c.args, command], env: {} };
}

function taskkill(pid: number): void {
	execFile("taskkill", ["/pid", String(pid), "/T", "/F"], { windowsHide: true }, () => {});
}

export function runCommand(command: string, cwd: string, timeoutSec: number, o: RunOptions = {}): Promise<RunResult> {
	const platform = o.platform ?? process.platform;
	const plan = planShell(command, platform, o.resolveShell, o.envVar);
	const win = platform === "win32";
	return new Promise((resolve) => {
		let timer: ReturnType<typeof setTimeout> | undefined;
		let timedOutByUs = false;
		const child = execFile(
			plan.file,
			plan.args,
			{ cwd, timeout: win ? 0 : timeoutSec * 1000, maxBuffer: 16 * 1024 * 1024, encoding: "utf8", windowsHide: true, env: { ...process.env, CI: "1", ...(o.env ?? {}), ...plan.env } },
			(err, stdout, stderr) => {
				if (timer) clearTimeout(timer);
				const e = err as (NodeJS.ErrnoException & { killed?: boolean }) | null;
				let out = `${stdout ?? ""}${stderr ? `\n${stderr}` : ""}`.replace(ANSI, "").trim();
				if (!out && e?.code === "ENOENT") out = `could not start the shell (${plan.file})`;
				resolve({ ok: !e, code: e ? (typeof e.code === "number" ? e.code : 1) : 0, timedOut: timedOutByUs || !!e?.killed, out });
			},
		);
		if (win && child.pid) {
			const pid = child.pid;
			timer = setTimeout(() => {
				timedOutByUs = true;
				(o.treeKill ?? taskkill)(pid);
			}, timeoutSec * 1000);
		}
		child.stdin?.end(plan.stdin);
	});
}
