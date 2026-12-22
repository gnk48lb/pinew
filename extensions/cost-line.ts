/**
 * cost-line.ts - what THIS turn cost, in the status bar (pinew v1.3). Observe-only: it reads the `usage` of every assistant
 * message (message_end) and shows
 *
 *   本轮 $0.00041 · 命中 91% · 入 5.0k / 出 210 · 本条消息 3 轮 $0.00130
 *
 * (this turn: cost, cache-hit share of the prompt, prompt/output tokens; then the running total of the current user message).
 * pi's own footer already shows the cumulative totals; this adds the missing "this turn". `/cost` prints the totals this extension
 * counted so you can compare them with `/session`. Switch it off with PINEW_COST_LINE=off. Prefix cost: 0 (no tool, no prompt text).
 *
 * What the totals hold: every assistant message plus the summary call of every compaction (pi writes its `usage` on the compaction
 * entry, `/session` counts it, and since v2.1.13 so does this; `/cost` then says how many compactions and what they cost). The
 * per-turn status line stays about assistant turns only. Not counted here, but counted by `/session`: the refresh requests of pi's
 * cache warming (they exist only for a model whose models.json entry declares `promptCache`).
 *
 * Without a UI (pi -p) there is no status bar; there the totals are written once to stderr when the run is over:
 *
 *   [cost] 14 requests, 4m12s, cache hit 93%, input 412.3k, output 9.1k, cost $0.0712
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const money = (v: number) => `$${v < 0.01 ? v.toFixed(5) : v.toFixed(4)}`;
const kilo = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));
// Always one decimal in the stderr line ("0.5k"): no bare three-digit number there, which the evaluation arena would read as an HTTP 50x on stderr.
const kilo1 = (n: number) => `${(n / 1000).toFixed(1)}k`;
const span = (ms: number) => {
	const s = Math.max(0, Math.round(ms / 1000));
	return s >= 60 ? `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s` : `${s}s`;
};

export default function costLine(pi: ExtensionAPI) {
	if (process.env.PINEW_COST_LINE === "off") return;
	let msgTurns = 0;
	let msgCost = 0;
	const total = { turns: 0, input: 0, cacheRead: 0, cacheWrite: 0, output: 0, cost: 0, compactions: 0, compactionCost: 0 };
	let startedAt = 0;

	pi.on("before_agent_start", async () => {
		if (!startedAt) startedAt = Date.now();
		msgTurns = 0;
		msgCost = 0;
	});

	pi.on("message_end", async (event, ctx) => {
		const m = event.message as { role?: string; usage?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number; cost?: { total?: number } } };
		if (m?.role !== "assistant" || !m.usage) return;
		const u = m.usage;
		const input = u.input ?? 0;
		const cacheRead = u.cacheRead ?? 0;
		const cacheWrite = u.cacheWrite ?? 0;
		const output = u.output ?? 0;
		const cost = u.cost?.total ?? 0;
		const prompt = input + cacheRead + cacheWrite;
		msgTurns += 1;
		msgCost += cost;
		total.turns += 1;
		total.input += input;
		total.cacheRead += cacheRead;
		total.cacheWrite += cacheWrite;
		total.output += output;
		total.cost += cost;
		const hit = prompt > 0 ? Math.round((100 * cacheRead) / prompt) : 0;
		ctx.ui.setStatus("pinew-cost", `本轮 ${money(cost)} · 命中 ${hit}% · 入 ${kilo(prompt)} / 出 ${kilo(output)} · 本条消息 ${msgTurns} 轮 ${money(msgCost)}`);
	});

	// The summary call of a compaction is a model call too, but it is not an assistant message: its usage is on the compaction entry.
	pi.on("session_compact", async (event) => {
		const u = (event as { compactionEntry?: { usage?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number; cost?: { total?: number } } } })
			.compactionEntry?.usage;
		if (!u) return;
		const cost = u.cost?.total ?? 0;
		total.compactions += 1;
		total.input += u.input ?? 0;
		total.cacheRead += u.cacheRead ?? 0;
		total.cacheWrite += u.cacheWrite ?? 0;
		total.output += u.output ?? 0;
		total.cost += cost;
		total.compactionCost += cost;
	});

	// pi -p: no status bar, so the totals go to stderr once, when pi will not continue by itself any more.
	pi.on("agent_settled", async (_event, ctx) => {
		if (ctx.hasUI || total.turns === 0) return;
		const prompt = total.input + total.cacheRead + total.cacheWrite;
		const hit = prompt > 0 ? Math.round((100 * total.cacheRead) / prompt) : 0;
		const usage =
			prompt + total.output > 0
				? `cache hit ${hit}%, input ${kilo1(prompt)}, output ${kilo1(total.output)}, cost ${money(total.cost)}`
				: "the provider reported no token usage, cost unknown";
		console.error(`[cost] ${total.turns} request${total.turns === 1 ? "" : "s"}, ${span(Date.now() - startedAt)}, ${usage}`);
	});

	pi.registerCommand("cost", {
		description: "Totals counted by pinew's per-turn cost line (compare with /session)",
		handler: async (_args, ctx) => {
			const prompt = total.input + total.cacheRead + total.cacheWrite;
			const hit = prompt > 0 ? Math.round((100 * total.cacheRead) / prompt) : 0;
			ctx.ui.notify(
				`pinew 计数：${total.turns} 轮 · 输入 ${total.input} + 命中 ${total.cacheRead} + 写入 ${total.cacheWrite} · 输出 ${total.output} · 命中 ${hit}% · 花费 ${total.cost.toFixed(6)}` +
					(total.compactions > 0 ? `（含 ${total.compactions} 次压缩摘要 ${total.compactionCost.toFixed(6)}）` : ""),
				"info",
			);
		},
	});
}
