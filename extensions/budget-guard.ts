/**
 * budget-guard.ts: stops a runaway before it eats your wallet, without getting in the way of real work.
 *
 * One "run" = everything the agent does for one message you send (messages you type while it works steer the same run). While it
 * runs, this extension adds up what the model has generated (output tokens, reasoning included), the number of model calls and, if
 * your models.json has prices, the dollars. Then:
 *
 *   soft limit  say something to the model, once (a check-in, or a "wrap up" on the tight profile)
 *   hard limit  abort the run (send another message to continue with a fresh budget)
 *
 * Two profiles (config/budget.json; a preset picks one with its "budget" field, no preset = "long"):
 *
 *   tight  soft 40k output tokens / 30 calls / $1, hard 80k / 60 / $3, the soft message says "stop exploring": for small
 *          jobs (the quick preset). Why it exists: in one of 24 default-thinking test runs the model produced 134k output tokens
 *          over 27 turns without converging, 17x the cost of that task's median run, mostly turns of 14-19k tokens of thinking:
 *          not an endless loop, just "keeps thinking and never converges", which a per-request cap would not catch.
 *   long   soft 200k / 150 calls / $4, hard 800k / 400 / $15, the soft message is a check-in ("carry on if you are making
 *          progress, stop and report if you are stuck"): for real work. Why: the user's own Claude Code runs (FACTS N46: 612
 *          runs, median 10 calls, p90 48, longest 293 calls / 624k output tokens) show that the tight numbers would have cut
 *          10.5% of them in half and nudged 22.1% to stop exploring.
 *
 * Layers (later wins, per profile and per field): the built-in numbers, <package>/config/budget.json, ~/.pi/agent/budget.json,
 * <project>/.pi/budget.json. A limit of null means "no limit on this one". Switch for one session: /budget tight|long|off|on|reset
 * (/budget alone shows the numbers and what this run has used); for one process: PI_BUDGET_PROFILE=tight pi, PI_BUDGET_GUARD=off pi.
 *
 * Costs 0 prompt tokens (the message is sent only when the soft limit is hit).
 */
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { CONFIG_DIR_NAME, getAgentDir } from "@earendil-works/pi-coding-agent";

export interface Limits {
	softOutputTokens: number;
	hardOutputTokens: number;
	softTurns: number;
	hardTurns: number;
	softUsd: number; // only counts if your model has prices in models.json
	hardUsd: number;
	nudge: "wrap-up" | "check-in";
}

export const BUILTIN: Record<string, Limits> = {
	tight: { softOutputTokens: 40_000, hardOutputTokens: 80_000, softTurns: 30, hardTurns: 60, softUsd: 1.0, hardUsd: 3.0, nudge: "wrap-up" },
	long: { softOutputTokens: 200_000, hardOutputTokens: 800_000, softTurns: 150, hardTurns: 400, softUsd: 4.0, hardUsd: 15.0, nudge: "check-in" },
};

export interface Tally {
	output: number;
	turns: number;
	usd: number;
	softSent: boolean;
}

export type Verdict = "ok" | "soft" | "hard";

export function judge(t: Tally, lim: Limits = BUILTIN.long): { verdict: Verdict; why: string } {
	const facts = `${t.output.toLocaleString("en-US")} output tokens, ${t.turns} model calls, $${t.usd.toFixed(2)}`;
	if (t.output >= lim.hardOutputTokens || t.turns >= lim.hardTurns || t.usd >= lim.hardUsd) return { verdict: "hard", why: facts };
	if (!t.softSent && (t.output >= lim.softOutputTokens || t.turns >= lim.softTurns || t.usd >= lim.softUsd)) return { verdict: "soft", why: facts };
	return { verdict: "ok", why: facts };
}

const NUMBERS = ["softOutputTokens", "hardOutputTokens", "softTurns", "hardTurns", "softUsd", "hardUsd"] as const;

export interface BudgetConfig {
	def: string;
	profiles: Record<string, Limits>;
}

function warn(msg: string) {
	console.error(`[budget-guard] ${msg}`);
}

/** The fields of one profile as written in a config file; anything that is not a positive number (or null = no limit) is ignored. */
function cleanProfile(raw: any, where: string): Partial<Limits> {
	const out: Partial<Limits> = {};
	if (!raw || typeof raw !== "object" || Array.isArray(raw)) return out;
	for (const k of NUMBERS) {
		const v = raw[k];
		if (v === undefined) continue;
		if (v === null) out[k] = Number.POSITIVE_INFINITY;
		else if (typeof v === "number" && Number.isFinite(v) && v > 0) out[k] = v;
		else warn(`${where}: ${k} must be a positive number or null (no limit); ignored`);
	}
	if (raw.nudge === "wrap-up" || raw.nudge === "check-in") out.nudge = raw.nudge;
	else if (raw.nudge !== undefined) warn(`${where}: nudge must be "wrap-up" or "check-in"; ignored`);
	return out;
}

function readLayer(path: string): any {
	if (!existsSync(path)) return undefined;
	try {
		return JSON.parse(readFileSync(path, "utf-8"));
	} catch (err) {
		warn(`failed to read ${path}: ${err}`);
		return undefined;
	}
}

/** Built-in numbers, then the package's config/budget.json, then the global and the project file (later wins, field by field). */
export function loadConfig(cwd: string, agentDir: string = getAgentDir(), packageDir: string = join(dirname(fileURLToPath(import.meta.url)), "..", "config")): BudgetConfig {
	const profiles: Record<string, Limits> = { tight: { ...BUILTIN.tight }, long: { ...BUILTIN.long } };
	let def = "long";
	for (const path of [join(packageDir, "budget.json"), join(agentDir, "budget.json"), join(cwd, CONFIG_DIR_NAME, "budget.json")]) {
		const layer = readLayer(path);
		if (!layer || typeof layer !== "object" || Array.isArray(layer)) continue;
		if (typeof layer.default === "string") def = layer.default;
		const given = layer.profiles && typeof layer.profiles === "object" && !Array.isArray(layer.profiles) ? layer.profiles : {};
		for (const name of Object.keys(given)) {
			profiles[name] = { ...(profiles[name] ?? BUILTIN.long), ...cleanProfile(given[name], `${path} profile "${name}"`) };
		}
	}
	if (!profiles[def]) {
		warn(`default profile "${def}" does not exist; using "long"`);
		def = "long";
	}
	return { def, profiles };
}

const kilo = (n: number) => (!Number.isFinite(n) ? "no limit" : n >= 1000 ? `${n / 1000}k` : String(n));
const usd = (n: number) => (!Number.isFinite(n) ? "no limit" : `$${n}`);
const calls = (n: number) => (!Number.isFinite(n) ? "no limit" : `${n} calls`);

export function describe(name: string, lim: Limits, t: Tally, off: boolean, names: string[]): string {
	return (
		`Budget guard${off ? " is OFF for this session" : ""}, profile "${name}". This run so far: ${t.turns} model calls, ${t.output.toLocaleString("en-US")} output tokens, $${t.usd.toFixed(2)}. ` +
		`${lim.nudge === "check-in" ? "Check-in" : "Wrap-up reminder"} at ${calls(lim.softTurns)} / ${kilo(lim.softOutputTokens)} output / ${usd(lim.softUsd)}; ` +
		`the run is stopped at ${calls(lim.hardTurns)} / ${kilo(lim.hardOutputTokens)} output / ${usd(lim.hardUsd)} (whichever comes first). ` +
		`Profiles: ${names.join(", ")}. /budget <profile> | off | on | reset`
	);
}

export default function (pi: ExtensionAPI) {
	let cfg = loadConfig(process.cwd());
	let tally: Tally = { output: 0, turns: 0, usd: 0, softSent: false };
	let aborted = false;
	let presetBudget: string | undefined; // the active preset's "budget" (preset.ts tells us over the event bus)
	let override: string | undefined; // /budget <profile>
	let off = false; // /budget off
	let warnedEnv = false;

	function resolve(): { name: string; lim: Limits } {
		const forced = process.env.PI_BUDGET_PROFILE;
		if (forced && !cfg.profiles[forced] && !warnedEnv) {
			warnedEnv = true;
			warn(`PI_BUDGET_PROFILE="${forced}" is not a profile (${Object.keys(cfg.profiles).join(", ")}); ignored`);
		}
		for (const n of [forced, override, presetBudget, cfg.def]) {
			if (n && cfg.profiles[n]) return { name: n, lim: cfg.profiles[n] };
		}
		return { name: "long", lim: cfg.profiles.long ?? BUILTIN.long };
	}

	pi.events.on("pinew:preset", (data: any) => {
		presetBudget = data && typeof data.budget === "string" ? data.budget : undefined;
	});

	pi.on("session_start", async (_event, ctx) => {
		cfg = loadConfig(ctx.cwd);
	});

	pi.on("before_agent_start", async (event) => {
		if (event.messageType === "user") {
			tally = { output: 0, turns: 0, usd: 0, softSent: false };
			aborted = false;
		}
	});

	pi.on("message_end", async (event, ctx) => {
		if (process.env.PI_BUDGET_GUARD === "off") return undefined;
		const m: any = event.message;
		if (m?.role !== "assistant" || !m.usage || aborted) return undefined;
		tally.output += Number(m.usage.output) || 0;
		tally.turns += 1;
		tally.usd += Number(m.usage.cost?.total) || 0;
		if (off) return undefined;

		const { name, lim } = resolve();
		const { verdict, why } = judge(tally, lim);
		if (verdict === "hard") {
			aborted = true;
			if (ctx.hasUI) ctx.ui.notify(`Budget guard: stopped this run (${why}; profile ${name}). Send a message to continue with a fresh budget, or /budget to see and change the limits.`, "warning");
			else console.error(`[budget-guard] stopped this run (${why})`);
			ctx.abort();
		} else if (verdict === "soft") {
			tally.softSent = true;
			if (ctx.hasUI) ctx.ui.notify(`Budget guard: ${why}. ${lim.nudge === "check-in" ? "Asking the model for a check-in." : "Asking the model to wrap up."}`, "warning");
			else console.error(`[budget-guard] soft limit reached (${why})`);
			pi.sendUserMessage(
				lim.nudge === "check-in"
					? `[budget-guard] Check-in: this task has used ${why}. If you are making steady progress, carry on. ` +
							"If you are repeating yourself, stuck, or already finished, stop and report what you did, what you saw and what is left."
					: `[budget-guard] This task has already used ${why}. Stop exploring. If you are nearly done, finish and report. ` +
							"If you are blocked, stop now and tell me what you tried, what you saw and your best hypothesis.",
				{ deliverAs: "steer" },
			);
		}
		return undefined;
	});

	pi.registerCommand("budget", {
		description: "Show the per-run budget, or switch it: /budget tight | long | off | on | reset",
		handler: async (args, ctx) => {
			const a = (args ?? "").trim();
			if (a === "off") {
				off = true;
				ctx.ui.notify("Budget guard is OFF for this session (/budget on turns it back on).", "warning");
				return;
			}
			if (a === "on" || a === "reset") {
				off = false;
				if (a === "reset") override = undefined;
			} else if (a) {
				if (!cfg.profiles[a]) {
					ctx.ui.notify(`Unknown budget profile "${a}". Profiles: ${Object.keys(cfg.profiles).join(", ")}`, "error");
					return;
				}
				override = a;
				off = false;
			}
			const { name, lim } = resolve();
			ctx.ui.notify(describe(name, lim, tally, off, Object.keys(cfg.profiles)), "info");
		},
	});
}
