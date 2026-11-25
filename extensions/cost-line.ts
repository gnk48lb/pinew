/**
 * cost-line.ts - what THIS turn cost, in the status bar (pinew v1.3). Observe-only: it reads the `usage` of every assistant
 * message (message_end) and shows
 *
 *   本轮 $0.00041 · 命中 91% · 入 5.0k / 出 210 · 本条消息 3 轮 $0.00130
 *
 * (this turn: cost, cache-hit share of the prompt, prompt/output tokens; then the running total of the current user message).
 * pi's own footer already shows the cumulative totals; this adds the missing "this turn". `/cost` prints the totals this extension
 * counted so you can compare them with `/session`. Switch it off with PINEW_COST_LINE=off. Prefix cost: 0 (no tool, no prompt text).
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const money = (v: number) => `$${v < 0.01 ? v.toFixed(5) : v.toFixed(4)}`;
const kilo = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

export default function costLine(pi: ExtensionAPI) {
	if (process.env.PINEW_COST_LINE === "off") return;
	let msgTurns = 0;
	let msgCost = 0;
	const total = { turns: 0, input: 0, cacheRead: 0, cacheWrite: 0, output: 0, cost: 0 };

	pi.on("before_agent_start", async () => {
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

	pi.registerCommand("cost", {
		description: "Totals counted by pinew's per-turn cost line (compare with /session)",
		handler: async (_args, ctx) => {
			const prompt = total.input + total.cacheRead + total.cacheWrite;
			const hit = prompt > 0 ? Math.round((100 * total.cacheRead) / prompt) : 0;
			ctx.ui.notify(
				`pinew 计数：${total.turns} 轮 · 输入 ${total.input} + 命中 ${total.cacheRead} + 写入 ${total.cacheWrite} · 输出 ${total.output} · 命中 ${hit}% · 花费 ${total.cost.toFixed(6)}`,
				"info",
			);
		},
	});
}
