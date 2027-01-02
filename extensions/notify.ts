/**
 * notify.ts: a Windows pop-up when a long task ends, or when pi has been waiting for you for a while.
 *
 * You give pi a task and go do something else; without this you have to keep looking back at the terminal. herdr 0.9.5 does not reach the
 * Windows desktop from WSL (read from its source: "terminal" notifications skip Windows Terminal, "system" ones need a Linux notification
 * service). The toast call itself follows pi's own examples/extensions/notify.ts.
 *
 * - A run that took at least 60 s (PI_NOTIFY_MIN_SECONDS) ends: "done", or "stopped on an error". A run you stopped with Esc stays silent.
 * - A dialog (safety-gate, plan mode, /verify) is still open after 10 s (PI_NOTIFY_WAIT_SECONDS): "waiting for you". Answer sooner, no pop-up.
 * - Windows and WSL only (powershell.exe); anywhere else nothing is sent. PI_NOTIFY=0 turns it off; /notify shows, tests or switches it.
 * - In RPC mode it is off unless PI_NOTIFY is set to something (1 = on) or /notify on: there a graphical front end drives pi and sends its own
 *   notifications (Pincers does, and it sets no variable and knows no extension), so ours would be a second pop-up for the same thing.
 * - The pop-up holds the project folder's name and fixed text: never the prompt, a command or a file. 0 prompt tokens (no tool, no message).
 */
import { execFile } from "node:child_process";
import { homedir, release } from "node:os";
import { basename } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

// The name Windows prints above the pop-up. It is not a registered application ID; it showed on the machine this was built for (and pi's own
// example relies on the same thing). If a Windows stays silent, Windows PowerShell's own registered ID is the dependable one:
// {1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe
const APP_ID = "pi";
// Used when Windows programs are not on PATH inside WSL.
const FULL_PATH = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe";

/**
 * Text for the toast XML, which itself sits inside a PowerShell '...' string. All quote characters go (PowerShell reads the curly ones as quotes
 * too, and a " could be eaten on the way through the Windows command line), control characters are not allowed in XML, and &, <, > are escaped.
 */
const clean = (s: string) =>
	s.replace(/['"\u2018\u2019\u201a\u201b\u201c\u201d\u201e\x00-\x1f]/g, "").slice(0, 200).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

/**
 * The XML is loaded from a string: filling Windows' template node by node makes Windows PowerShell 5.1 report "Collection was modified" while it
 * still walks the node list, and with errors set to stop (so that /notify test can report them) no pop-up would appear.
 */
export function toastScript(title: string, body: string): string {
	const xml = `<toast><visual><binding template=''ToastText02''><text id=''1''>${clean(title)}</text><text id=''2''>${clean(body)}</text></binding></visual></toast>`;
	return [
		`$ErrorActionPreference = 'Stop'`,
		`[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null`,
		`[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null`,
		`$x = New-Object Windows.Data.Xml.Dom.XmlDocument`,
		`$x.LoadXml('${xml}')`,
		`[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('${APP_ID}').Show([Windows.UI.Notifications.ToastNotification]::new($x))`,
	].join("; ");
}

/** Fire and forget; `done` (used by /notify test) gets an error line, or nothing when powershell exited cleanly. */
function send(title: string, body: string, done?: (error?: string) => void): void {
	const args = ["-NoProfile", "-NonInteractive", "-Command", toastScript(title, body)];
	const run = (exe: string) => {
		try {
			execFile(exe, args, { timeout: 20_000, windowsHide: true }, (err: any, _out, stderr) => {
				if (err?.code === "ENOENT" && exe !== FULL_PATH) return run(FULL_PATH);
				done?.(err ? String(stderr || "").trim().split("\n")[0] || err.message : undefined);
			});
		} catch (e: any) {
			done?.(String(e?.message ?? e)); // a pop-up must never break a run
		}
	};
	run("powershell.exe");
}

function took(seconds: number): string {
	const s = Math.round(seconds);
	if (s < 60) return `${s} 秒`;
	if (s < 3600) return `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
	return `${Math.floor(s / 3600)} 小时 ${Math.floor((s % 3600) / 60)} 分`;
}

const seconds = (value: string | undefined, fallback: number) => {
	const n = Number(value);
	return value && Number.isFinite(n) && n >= 0 ? n : fallback;
};

export default function (pi: ExtensionAPI) {
	const supported = process.platform === "win32" || !!process.env.WSL_DISTRO_NAME || /microsoft/i.test(release());
	const minRun = seconds(process.env.PI_NOTIFY_MIN_SECONDS, 60);
	const minWait = seconds(process.env.PI_NOTIFY_WAIT_SECONDS, 10);
	const env = process.env.PI_NOTIFY || ""; // an empty value counts as not set
	let chosen: boolean | undefined; // /notify on|off, this session only
	// The mode is only known in an event or a command (ctx.mode), not when the extension is loaded.
	const isOn = (mode: string) => chosen ?? (env === "0" ? false : env !== "" || mode !== "rpc");

	let started: number | undefined; // first agent_start since pi was last idle
	let lastStop: string | undefined; // how the latest low-level run ended
	let waiting: ReturnType<typeof setTimeout> | undefined;

	const heading = (ctx: any) => {
		const cwd = ctx?.cwd ?? process.cwd();
		const home = homedir();
		const isHome = cwd === home || (process.platform === "win32" && cwd.toLowerCase() === home.toLowerCase());
		return isHome ? "~" : basename(cwd) || "/"; // the home folder is named after the user: show ~
	};
	const notify = (mode: string, title: string, body: string) => {
		if (supported && isOn(mode)) send(title, body);
	};
	const stopWaiting = () => {
		if (waiting) clearTimeout(waiting);
		waiting = undefined;
	};

	pi.on("agent_start", () => {
		started ??= Date.now();
	});
	pi.on("agent_end", (event: any) => {
		lastStop = [...(event?.messages ?? [])].reverse().find((m: any) => m?.role === "assistant")?.stopReason;
	});
	// agent_settled, not agent_end: retries, compaction and queued messages (verify's "fix it" turn) may still follow an agent_end.
	pi.on("agent_settled", (event: any, ctx) => {
		const since = started;
		started = undefined;
		if (since === undefined || event?.aborted || lastStop === "aborted") return;
		const elapsed = (Date.now() - since) / 1000;
		if (elapsed >= minRun) notify(ctx.mode, heading(ctx), `${lastStop === "error" ? "出错停下了" : "任务结束"}（用时 ${took(elapsed)}）`);
	});

	pi.on("ui_prompt_start", (_event, ctx) => {
		stopWaiting();
		const title = heading(ctx); // read now: the context may be stale when the timer fires
		const mode = ctx.mode;
		waiting = setTimeout(() => notify(mode, title, "在等你确认"), minWait * 1000);
		waiting.unref?.();
	});
	pi.on("ui_prompt_end", stopWaiting);
	pi.on("session_shutdown", stopWaiting);

	pi.registerCommand("notify", {
		description: "Windows 弹窗提醒：/notify 看状态，/notify test 发一条试试，/notify on|off 只管本次会话",
		handler: async (args, ctx) => {
			const what = (args ?? "").trim().toLowerCase();
			if (what === "on" || what === "off") {
				chosen = what === "on";
				ctx.ui.notify(`弹窗提醒已${chosen ? "开" : "关"}（只管本次会话）`, "info");
			} else if (what === "test") {
				if (!supported) return ctx.ui.notify("这里不是 Windows / WSL，发不了弹窗", "warning");
				const error = await new Promise<string | undefined>((resolve) => send(heading(ctx), "这是一条测试提醒", resolve));
				ctx.ui.notify(error ? `弹窗没发出去：${error}` : "发出去了。右下角没看到的话，按 Win+N 看通知中心", error ? "warning" : "info");
			} else {
				const on = isOn(ctx.mode);
				const rpc = ctx.mode !== "rpc" ? "" : on ? "（RPC 模式下默认关，现在是手动打开的）" : "（RPC 模式下默认关；/notify on 打开，或启动前设 PI_NOTIFY=1）";
				const state = !supported ? "这个系统上不可用" : `${on ? "开" : "关"}${rpc}`;
				ctx.ui.notify(`弹窗提醒：${state}。任务超过 ${minRun} 秒结束时提醒；确认框 ${minWait} 秒没人答也提醒`, "info");
			}
		},
	});
}
