/**
 * undo.ts - /undo puts the working tree back to how it was before your last message (pinew v1.3).
 *
 * How it works: before each user message pi fires `before_agent_start`. We snapshot the whole working tree (tracked + untracked,
 * honouring .gitignore) into a git tree object with a throw-away index (your real index is never touched), keep it alive with a ref
 * under refs/pinew/cp/ and remember it. `/undo` first snapshots the CURRENT state (so the undo itself can be taken back with
 * `/undo redo`), then rewrites exactly the files that differ and deletes the files that were created since.
 *
 *   /undo          back to the state before your last message (repeat to go further back)
 *   /undo redo     take the last /undo back
 *   /undo list     the checkpoints of this session
 *   /undo force    like /undo, even though HEAD moved since the checkpoint (a commit/checkout/reset happened)
 *
 * Limits (said out loud, not hidden): files only - not commits, branches or the git index; ignored files are neither saved nor touched;
 * a snapshot has a time limit (PINEW_UNDO_TIMEOUT_MS; default 5 s, 10 s under /mnt/ where git is slow; a checkpoint slower than
 * PINEW_UNDO_SLOW_MS = 2 s is announced once) and an untracked-file cap (PINEW_UNDO_MAX_UNTRACKED, default 2000;
 * above it only tracked files are covered) so a huge repo never blocks the agent. Not a git repository: /undo says so and does nothing.
 *
 * Line endings: Git for Windows converts CRLF/LF by default (core.autocrlf=true). The snapshot and the restore switch that off, so a
 * file comes back byte for byte. (Where a .gitattributes file itself demands a conversion, git's rule still applies.)
 *
 * Prefix cost: 0. No tool, no system-prompt change. After an undo ONE short message is appended for the model (append-only).
 */
import { execFile } from "node:child_process";
import { copyFileSync, existsSync, mkdtempSync, rmdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

const BASE_LIMIT_MS = 5000;
/** Time limit of one snapshot: PINEW_UNDO_TIMEOUT_MS, else 5 s, or 10 s on Windows drives (native or under /mnt/), where git is several times slower. */
const limitFor = (cwd: string) => Number(process.env.PINEW_UNDO_TIMEOUT_MS) || (process.platform === "win32" || cwd.startsWith("/mnt/") ? 2 * BASE_LIMIT_MS : BASE_LIMIT_MS);
/** git options under which `add` and `checkout-index` move bytes unchanged (Git for Windows turns autocrlf on by default). */
const RAW = ["-c", "core.autocrlf=false", "-c", "core.safecrlf=false"];
/** A checkpoint that takes longer than this is announced once (PINEW_UNDO_SLOW_MS). */
const SLOW_MS = Number(process.env.PINEW_UNDO_SLOW_MS ?? 2000);
const MAX_UNTRACKED = Number(process.env.PINEW_UNDO_MAX_UNTRACKED ?? 2000);
const KEEP_REFS = 40;
const IDENT = {
	GIT_AUTHOR_NAME: "pinew",
	GIT_AUTHOR_EMAIL: "pinew@localhost.invalid",
	GIT_COMMITTER_NAME: "pinew",
	GIT_COMMITTER_EMAIL: "pinew@localhost.invalid",
};

interface Cp {
	ref: string;
	tree: string;
	head: string;
	root: string;
	time: number;
	label: string;
	trackedOnly: boolean;
}
interface Snap {
	root: string;
	gitdir: string;
	head: string;
	tree: string;
	trackedOnly: boolean;
}
type Skip = { skip: string };
type GitResult = { code: number; stdout: string; stderr: string; killed: boolean };

function git(cwd: string, args: string[], o: { env?: Record<string, string>; timeout?: number; input?: string } = {}): Promise<GitResult> {
	return new Promise((resolve) => {
		const child = execFile(
			"git",
			args,
			{ cwd, env: { ...process.env, GIT_OPTIONAL_LOCKS: "0", ...o.env }, timeout: o.timeout ?? BASE_LIMIT_MS, maxBuffer: 256 * 1024 * 1024, encoding: "utf8" },
			(err, stdout, stderr) => {
				const e = err as (NodeJS.ErrnoException & { killed?: boolean }) | null;
				resolve({ code: e ? (typeof e.code === "number" ? e.code : 1) : 0, stdout: String(stdout ?? ""), stderr: String(stderr ?? ""), killed: !!e?.killed });
			},
		);
		if (o.input !== undefined) child.stdin?.end(o.input);
	});
}

/** Snapshot the working tree into a git tree object using a temporary copy of the index. */
async function snapshot(cwd: string, forceTrackedOnly = false): Promise<Snap | Skip> {
	const t0 = Date.now();
	const limit = limitFor(cwd);
	const left = () => Math.max(1, limit - (Date.now() - t0)); // never 0: Node reads 0 as "no timeout"
	const slow = { skip: `took longer than ${limit / 1000}s (PINEW_UNDO_TIMEOUT_MS)` };
	const top = await git(cwd, ["rev-parse", "--show-toplevel", "--absolute-git-dir"], { timeout: left() });
	if (top.killed) return slow;
	if (top.code !== 0) return { skip: "not a git repository" };
	const [root, gitdir] = top.stdout.trim().split("\n");
	const h = await git(root, ["rev-parse", "-q", "--verify", "HEAD"], { timeout: left() });
	if (h.killed) return slow;
	const head = h.code === 0 ? h.stdout.trim() : "";
	const dir = mkdtempSync(join(tmpdir(), "pinew-undo-"));
	const idx = join(dir, "index");
	try {
		if (existsSync(join(gitdir, "index"))) copyFileSync(join(gitdir, "index"), idx);
		const env = { GIT_INDEX_FILE: idx };
		let trackedOnly = forceTrackedOnly;
		if (!trackedOnly) {
			const un = await git(root, ["ls-files", "--others", "--exclude-standard", "-z"], { timeout: left() });
			if (un.killed) return slow;
			trackedOnly = un.stdout.split("\0").filter(Boolean).length > MAX_UNTRACKED;
		}
		const add = await git(root, [...RAW, "add", trackedOnly ? "-u" : "-A"], { env, timeout: left() });
		if (add.killed) return slow;
		if (add.code !== 0) return { skip: `git add failed: ${add.stderr.trim().slice(0, 100)}` };
		// Under autocrlf the copied index holds LF-converted copies of files that are CRLF on disk, and `add` does not re-read a file
		// whose stat did not change: re-read them all, so the snapshot is what is on disk.
		const conv = (await git(root, ["config", "--get", "core.autocrlf"], { timeout: left() })).stdout.trim().toLowerCase();
		if (conv === "true" || conv === "input") {
			const again = await git(root, [...RAW, "add", "--renormalize", "."], { env, timeout: left() });
			if (again.killed) return slow;
			if (again.code !== 0) return { skip: `git add --renormalize failed: ${again.stderr.trim().slice(0, 100)}` };
		}
		const wt = await git(root, ["write-tree"], { env, timeout: left() });
		if (wt.code !== 0) return { skip: "git write-tree failed" };
		return { root, gitdir, head, tree: wt.stdout.trim(), trackedOnly };
	} finally {
		rmSync(dir, { recursive: true, force: true });
	}
}

let seq = 0;

/** Keep a snapshot alive: a commit object (parent = HEAD) under refs/pinew/cp/<epoch ms>-<n>. */
async function keep(s: Snap, label: string): Promise<Cp | Skip> {
	const ref = `refs/pinew/cp/${String(Date.now()).padStart(13, "0")}-${String(++seq).padStart(3, "0")}`;
	const ct = await git(s.root, ["-c", "commit.gpgsign=false", "commit-tree", s.tree, ...(s.head ? ["-p", s.head] : []), "-m", `pinew checkpoint: ${label.slice(0, 60)}`], { env: IDENT });
	if (ct.code !== 0) return { skip: "git commit-tree failed" };
	const ur = await git(s.root, ["update-ref", ref, ct.stdout.trim()]);
	if (ur.code !== 0) return { skip: "git update-ref failed" };
	const old = await git(s.root, ["for-each-ref", "--sort=-refname", "--format=%(refname)", "refs/pinew/cp/"]);
	for (const r of old.stdout.split("\n").filter(Boolean).slice(KEEP_REFS)) await git(s.root, ["update-ref", "-d", r]);
	return { ref, tree: s.tree, head: s.head, root: s.root, time: Date.now(), label, trackedOnly: s.trackedOnly };
}

/** Make the working tree equal to `target`'s tree. Returns a human line, or throws an Error with the reason. */
async function restore(target: Cp): Promise<{ restored: number; removed: number; leftover: string[]; cur: Cp }> {
	const cur0 = await snapshot(target.root, target.trackedOnly);
	if ("skip" in cur0) throw new Error(`could not take a safety checkpoint first (${cur0.skip}); nothing was changed`);
	const cur = await keep(cur0, "before undo");
	if ("skip" in cur) throw new Error(`could not keep a safety checkpoint (${cur.skip}); nothing was changed`);
	const d = await git(target.root, ["diff-tree", "-r", "--no-renames", "-z", "--raw", cur.tree, target.tree], { timeout: 60000 });
	if (d.code !== 0) throw new Error(`git diff-tree failed: ${d.stderr.trim().slice(0, 100)}`);
	const parts = d.stdout.split("\0");
	const toRestore: string[] = [];
	const toDelete: string[] = [];
	for (let i = 0; i + 1 < parts.length; i += 2) {
		const f = parts[i].replace(/^:/, "").split(" "); // oldmode newmode oldsha newsha STATUS
		const path = parts[i + 1];
		const status = f[4]?.[0];
		if (status === "D") {
			if (f[0] !== "160000") toDelete.push(path);
		} else if (status === "A" || status === "M" || status === "T") {
			if (f[1] !== "160000") toRestore.push(path);
		}
	}
	for (const p of toDelete) {
		const full = join(target.root, p);
		try {
			rmSync(full, { force: true });
		} catch {
			continue; // Windows: a file another program holds open cannot be deleted; it is listed as left over below
		}
		for (let dir = dirname(full); dir.length > target.root.length; dir = dirname(dir)) {
			try {
				rmdirSync(dir); // only succeeds when the directory is empty
			} catch {
				break;
			}
		}
	}
	let failed = "";
	if (toRestore.length > 0) {
		const dir = mkdtempSync(join(tmpdir(), "pinew-undo-"));
		try {
			const env = { GIT_INDEX_FILE: join(dir, "index") };
			const rt = await git(target.root, ["read-tree", target.tree], { env, timeout: 60000 });
			if (rt.code !== 0) throw new Error(`git read-tree failed: ${rt.stderr.trim().slice(0, 100)}`);
			const co = await git(target.root, [...RAW, "checkout-index", "-f", "-q", "-z", "--stdin"], { env, input: `${toRestore.join("\0")}\0`, timeout: 60000 });
			if (co.code !== 0) failed = `git checkout-index failed: ${co.stderr.trim().slice(0, 160)}`; // some files may be done: see what is left
		} finally {
			rmSync(dir, { recursive: true, force: true });
		}
	}
	const after = await snapshot(target.root, target.trackedOnly);
	let leftover: string[] = [];
	if ("skip" in after || after.tree !== target.tree) {
		const names = "skip" in after ? { stdout: "" } : await git(target.root, ["diff-tree", "-r", "--no-renames", "--name-only", "-z", after.tree, target.tree], { timeout: 60000 });
		leftover = names.stdout.split("\0").filter(Boolean);
	}
	const stuck = new Set(leftover);
	const restored = toRestore.filter((p) => !stuck.has(p)).length;
	if (failed && restored === 0) throw new Error(failed);
	return { restored, removed: toDelete.filter((p) => !stuck.has(p)).length, leftover, cur };
}

export default function undoExtension(pi: ExtensionAPI) {
	const undoStack: Cp[] = [];
	const redoStack: Cp[] = [];
	const said = new Set<string>();

	function sayOnce(ctx: ExtensionContext, key: string, text: string, level: "info" | "warning" = "warning") {
		if (said.has(key)) return;
		said.add(key);
		ctx.ui.notify(text, level);
	}

	pi.on("session_start", async (_event, ctx) => {
		undoStack.length = 0;
		redoStack.length = 0;
		for (const e of ctx.sessionManager.getEntries() as Array<{ type: string; customType?: string; data?: { op: string; cp?: Cp; ref?: string } }>) {
			if (e.type !== "custom" || e.customType !== "pinew-cp" || !e.data) continue;
			if (e.data.op === "push" && e.data.cp) undoStack.push(e.data.cp);
			else if (e.data.op === "pop") {
				const i = undoStack.findIndex((c) => c.ref === e.data?.ref);
				if (i >= 0) undoStack.splice(i, 1);
			}
		}
	});

	// One checkpoint per user message (not per turn): the state BEFORE the agent touches anything.
	pi.on("before_agent_start", async (event, ctx) => {
		redoStack.length = 0; // a new message makes the old redo meaningless
		const t0 = Date.now();
		const s = await snapshot(ctx.cwd);
		const tookMs = Date.now() - t0;
		if ("skip" in s) {
			sayOnce(ctx, `skip:${s.skip}`, s.skip === "not a git repository" ? "pinew: not a git repository here, so /undo is unavailable" : `pinew: no checkpoint for this message (${s.skip}); /undo cannot go back to before it`);
			return;
		}
		if (tookMs > SLOW_MS)
			sayOnce(ctx, "slow", `pinew: each checkpoint takes about ${(tookMs / 1000).toFixed(1)} s in this folder${ctx.cwd.startsWith("/mnt/") ? " (it is on a Windows drive, where git is slow; a copy under ~/ is much faster)" : ""}; above ${limitFor(ctx.cwd) / 1000} s a message gets no checkpoint`, "info");
		const last = undoStack[undoStack.length - 1];
		if (last && last.tree === s.tree && last.root === s.root) return; // same state as the previous checkpoint
		if (s.trackedOnly) sayOnce(ctx, "tracked-only", `pinew: more than ${MAX_UNTRACKED} untracked files, so /undo covers tracked files only here`);
		const label = String((event as { prompt?: string }).prompt ?? event.messageType ?? "message").replace(/\s+/g, " ").trim();
		const cp = await keep(s, label);
		if ("skip" in cp) {
			sayOnce(ctx, `keep:${cp.skip}`, `pinew: no checkpoint for this message (${cp.skip})`);
			return;
		}
		undoStack.push(cp);
		pi.appendEntry("pinew-cp", { op: "push", cp });
	});

	async function undoOnce(ctx: ExtensionContext, force: boolean) {
		const cp = undoStack[undoStack.length - 1];
		if (!cp) {
			ctx.ui.notify("没有可撤销的检查点（这个会话里还没发过消息，或这里不是 git 仓库）", "info");
			return;
		}
		const h = await git(cp.root, ["rev-parse", "-q", "--verify", "HEAD"]);
		const head = h.code === 0 ? h.stdout.trim() : "";
		if (head !== cp.head && !force) {
			ctx.ui.notify(`HEAD 在检查点之后变过了（${cp.head.slice(0, 7) || "无"} → ${head.slice(0, 7) || "无"}：提交、切分支或 reset）。/undo 只恢复文件、不管提交；确实要恢复就用 /undo force`, "warning");
			return;
		}
		try {
			const r = await restore(cp);
			undoStack.pop();
			pi.appendEntry("pinew-cp", { op: "pop", ref: cp.ref });
			redoStack.push({ ...r.cur, label: cp.label }); // the state AFTER that message; carries its label for /undo redo
			const left = r.leftover.length ? `；还有 ${r.leftover.length} 个文件没能还原（${r.leftover.slice(0, 3).join(", ")}${r.leftover.length > 3 ? " …" : ""}）` : "";
			ctx.ui.notify(`已撤销：恢复 ${r.restored} 个文件、删除 ${r.removed} 个新建文件，回到“${cp.label.slice(0, 40)}”之前${cp.trackedOnly ? "（只含已跟踪文件）" : ""}${left}。/undo redo 可以反悔`, r.leftover.length ? "warning" : "info");
			await pi.sendMessage(
				{ customType: "pinew-undo", display: false, content: "[pinew] The user ran /undo: the files were restored to the state before their previous message, so edits you made after that message are gone. Re-read a file before editing it again." },
				{ triggerTurn: false, deliverAs: "nextTurn" },
			);
		} catch (err) {
			ctx.ui.notify(`撤销没有进行：${err instanceof Error ? err.message : String(err)}`, "error");
		}
	}

	pi.registerCommand("undo", {
		description: "Put the files back to how they were before your last message (/undo redo, /undo list, /undo force)",
		handler: async (args, ctx) => {
			const a = (args ?? "").trim();
			if (a === "list") {
				const lines = undoStack.slice(-10).reverse().map((c, i) => `${i === 0 ? "→" : " "} ${new Date(c.time).toLocaleTimeString()}  ${c.label.slice(0, 50)}  (${c.tree.slice(0, 7)})`);
				ctx.ui.notify(lines.length ? `检查点（新→旧；/undo 回到最上面那条“之前”）：\n${lines.join("\n")}` : "没有检查点", "info");
			} else if (a === "redo") {
				const target = redoStack[redoStack.length - 1];
				if (!target) {
					ctx.ui.notify("没有可以反悔的撤销", "info");
					return;
				}
				try {
					const r = await restore(target);
					redoStack.pop();
					const back = { ...r.cur, label: target.label }; // the state BEFORE that message again
					undoStack.push(back);
					pi.appendEntry("pinew-cp", { op: "push", cp: back });
					ctx.ui.notify(`已反悔：恢复 ${r.restored} 个文件、删除 ${r.removed} 个文件，回到撤销之前的样子`, "info");
				} catch (err) {
					ctx.ui.notify(`反悔没有进行：${err instanceof Error ? err.message : String(err)}`, "error");
				}
			} else if (a === "" || a === "force") {
				await undoOnce(ctx, a === "force");
			} else {
				ctx.ui.notify("用法：/undo · /undo redo · /undo list · /undo force", "warning");
			}
		},
	});
}
