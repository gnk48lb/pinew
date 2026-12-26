/**
 * Preset Extension
 *
 * Allows defining named presets that configure model, thinking level, tools,
 * and system prompt instructions. Presets are defined in JSON config files
 * and can be activated via CLI flag, /preset command, or Ctrl+Shift+U to cycle.
 *
 * Config files (merged by preset name, later wins):
 * - <package>/config/presets.json (shipped with pinew; lowest layer, so `--preset` works without a copy in ~/.pi/agent)
 * - ~/.pi/agent/presets.json (global)
 * - <cwd>/.pi/presets.json (project-local)
 *
 * Example presets.json:
 * ```json
 * {
 *   "plan": {
 *     "provider": "openai-codex",
 *     "model": "gpt-5.2-codex",
 *     "thinkingLevel": "high",
 *     "tools": ["read", "grep", "find", "ls"],
 *     "instructions": "You are in PLANNING MODE. Your job is to deeply understand the problem and create a detailed implementation plan.\n\nRules:\n- DO NOT make any changes. You cannot edit or write files.\n- Read files IN FULL (no offset/limit) to get complete context. Partial reads miss critical details.\n- Explore thoroughly: grep for related code, find similar patterns, understand the architecture.\n- Ask clarifying questions if requirements are ambiguous. Do not assume.\n- Identify risks, edge cases, and dependencies before proposing solutions.\n\nOutput:\n- Create a structured plan with numbered steps.\n- For each step: what to change, why, and potential risks.\n- List files that will be modified.\n- Note any tests that should be added or updated.\n\nWhen done, ask the user if they want you to:\n1. Write the plan to a markdown file (e.g., PLAN.md)\n2. Create a GitHub issue with the plan\n3. Proceed to implementation (they should switch to 'implement' preset)"
 *   },
 *   "implement": {
 *     "provider": "anthropic",
 *     "model": "claude-sonnet-4-5",
 *     "thinkingLevel": "high",
 *     "tools": ["read", "bash", "edit", "write"],
 *     "instructions": "You are in IMPLEMENTATION MODE. Your job is to make focused, correct changes.\n\nRules:\n- Keep scope tight. Do exactly what was asked, no more.\n- Read files before editing to understand current state.\n- Make surgical edits. Prefer edit over write for existing files.\n- Explain your reasoning briefly before each change.\n- Run tests or type checks after changes if the project has them (npm test, npm run check, etc.).\n- If you encounter unexpected complexity, STOP and explain the issue rather than hacking around it.\n\nIf no plan exists:\n- Ask clarifying questions before starting.\n- Propose what you'll do and get confirmation for non-trivial changes.\n\nAfter completing changes:\n- Summarize what was done.\n- Note any follow-up work or tests that should be added."
 *   }
 * }
 * ```
 *
 * Usage:
 * - `pi --preset plan` - start with plan preset
 * - `/preset` - show selector to switch presets mid-session
 * - `/preset implement` - switch to implement preset directly
 * - `Ctrl+Shift+U` - cycle through presets
 *
 * CLI flags always override preset values.
 *
 * pinew changes (see CHANGELOG 1.1.0 / 1.2.0 / 2.1.12): `/preset none` (or `(none)`, `clear`, `off`) clears the preset; a clear is written into the
 * session at the next turn like a switch is, so resuming the session after that turn does not bring the old preset back; `/new` keeps the preset the
 * process last had (or none), whether it came from `--preset` or from `/preset` (pi rebuilds the extension on `/new`, so it is carried over in process memory).
 *
 * `readOnlyBash: true` on a preset (the shipped `review`) makes bash refuse anything that could write (CHANGELOG 2.1.12; extensions/lib/readonly.ts).
 *
 * Earlier pinew changes: the package's config/presets.json is the lowest layer; an explicit `--thinking`
 * (or `--model name:level`) on the command line now really wins over a preset's thinkingLevel; applying a preset's `tools` keeps
 * MCP entry tools (mcp__*, codemode, tool_search) instead of silently closing them; a preset may carry a one-line `description`
 * and a `budget` (the budget-guard profile; announced on the event bus as "pinew:preset" whenever the active preset changes).
 */

import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import type { Api, Model } from "@earendil-works/pi-ai";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { CONFIG_DIR_NAME, DynamicBorder, getAgentDir } from "@earendil-works/pi-coding-agent";
import { Container, Key, type SelectItem, SelectList, Text } from "@earendil-works/pi-tui";
import { READ_ONLY_HELP, readOnlyProblem } from "./lib/readonly.ts";

// Preset configuration
interface Preset {
	/** Provider name (e.g., "anthropic", "openai") */
	provider?: string;
	/** Model ID (e.g., "claude-sonnet-4-5") */
	model?: string;
	/** Thinking level */
	thinkingLevel?: "off" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";
	/** Tools to enable (replaces default set) */
	tools?: string[];
	/** Instructions to append to system prompt */
	instructions?: string;
	/** One line shown in the /preset list (pinew; never sent to the model) */
	description?: string;
	/** Name of the budget-guard profile this preset runs under (pinew; config/budget.json; none = the default profile) */
	budget?: string;
	/** pinew: while this preset is active, bash may only run read-only commands (a rule enforced in code, extensions/lib/readonly.ts, not a request in the prompt) */
	readOnlyBash?: boolean;
}

interface PresetsConfig {
	[name: string]: Preset;
}

/** Tools a preset must not switch off: MCP entry tools (direct ones are `mcp__<server>__<tool>`; the other exposure modes go through
 *  `codemode` / `tool_search`) and the `delegate` helper tool when it was switched on with `--delegate` or `/delegate on`. */
const MCP_ENTRY = /^(mcp__|codemode$|tool_search$|delegate$)/;

/** Names that clear the active preset when given to `/preset`. */
const CLEAR_WORDS = new Set(["none", "(none)", "clear", "off"]);

/** pi destroys and rebuilds every extension on `/new`, so a preset chosen with `/preset` would be lost; process memory outlives that. */
const CARRY = Symbol.for("pinew.preset.carry");
type Carry = { name: string | null };
function readCarry(): Carry | undefined {
	return (globalThis as unknown as Record<symbol, Carry | undefined>)[CARRY];
}
function writeCarry(name: string | undefined): void {
	(globalThis as unknown as Record<symbol, Carry | undefined>)[CARRY] = { name: name ?? null };
}

/** True when the command line itself gave a thinking level: `--thinking X`, `--thinking=X` or `--model name:level`. */
function cliGaveThinking(argv: string[]): boolean {
	const levels = /:(off|minimal|low|medium|high|xhigh|max)$/;
	for (let i = 0; i < argv.length; i++) {
		const a = argv[i];
		if (a === "--thinking" || a.startsWith("--thinking=")) return true;
		const model = a === "--model" ? argv[i + 1] : a.startsWith("--model=") ? a.slice("--model=".length) : undefined;
		if (model && levels.test(model)) return true;
	}
	return false;
}

/**
 * Load presets from config files.
 * Project-local presets override global presets with the same name.
 */
function loadPresets(cwd: string): PresetsConfig {
	const packagePath = join(dirname(fileURLToPath(import.meta.url)), "..", "config", "presets.json");
	const globalPath = join(getAgentDir(), "presets.json");
	const projectPath = join(cwd, CONFIG_DIR_NAME, "presets.json");

	let packagePresets: PresetsConfig = {};
	let globalPresets: PresetsConfig = {};
	let projectPresets: PresetsConfig = {};

	// Load the presets shipped inside the package (pinew change: single source, `git pull` updates it)
	if (existsSync(packagePath)) {
		try {
			packagePresets = JSON.parse(readFileSync(packagePath, "utf-8"));
		} catch (err) {
			console.error(`Failed to load packaged presets from ${packagePath}: ${err}`);
		}
	}

	// Load global presets
	if (existsSync(globalPath)) {
		try {
			const content = readFileSync(globalPath, "utf-8");
			globalPresets = JSON.parse(content);
		} catch (err) {
			console.error(`Failed to load global presets from ${globalPath}: ${err}`);
		}
	}

	// Load project presets
	if (existsSync(projectPath)) {
		try {
			const content = readFileSync(projectPath, "utf-8");
			projectPresets = JSON.parse(content);
		} catch (err) {
			console.error(`Failed to load project presets from ${projectPath}: ${err}`);
		}
	}

	// Merge (project overrides global overrides package)
	return { ...packagePresets, ...globalPresets, ...projectPresets };
}

interface OriginalState {
	model: Model<Api> | undefined;
	thinkingLevel: "off" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";
	tools: string[];
}

export default function presetExtension(pi: ExtensionAPI) {
	let presets: PresetsConfig = {};
	let activePresetName: string | undefined;
	let activePreset: Preset | undefined;
	let originalState: OriginalState | undefined;
	/** What this session's own `preset-state` entries say right now: a name, null (cleared) or undefined (the session never had one). */
	let persisted: string | null | undefined;

	// Register --preset CLI flag
	pi.registerFlag("preset", {
		description: "Preset configuration to use",
		type: "string",
	});

	/**
	 * Apply a preset configuration.
	 */
	async function applyPreset(name: string, preset: Preset, ctx: ExtensionContext): Promise<boolean> {
		// Snapshot state before the first preset is applied (i.e. only when transitioning from no-preset)
		if (activePresetName === undefined) {
			originalState = {
				model: ctx.model,
				thinkingLevel: pi.getThinkingLevel(),
				tools: pi.getActiveTools(),
			};
		}

		// Apply model if specified
		if (preset.provider && preset.model) {
			const model = ctx.modelRegistry.find(preset.provider, preset.model);
			if (model) {
				const success = await pi.setModel(model);
				if (!success) {
					ctx.ui.notify(`Preset "${name}": No API key for ${preset.provider}/${preset.model}`, "warning");
				}
			} else {
				ctx.ui.notify(`Preset "${name}": Model ${preset.provider}/${preset.model} not found`, "warning");
			}
		}

		// Apply thinking level if specified
		if (preset.thinkingLevel) {
			pi.setThinkingLevel(preset.thinkingLevel);
		}

		// Apply tools if specified
		if (preset.tools && preset.tools.length > 0) {
			const allToolNames = pi.getAllTools().map((t) => t.name);
			const validTools = preset.tools.filter((t) => allToolNames.includes(t));
			const invalidTools = preset.tools.filter((t) => !allToolNames.includes(t));

			if (invalidTools.length > 0) {
				ctx.ui.notify(`Preset "${name}": Unknown tools: ${invalidTools.join(", ")}`, "warning");
			}

			if (validTools.length > 0) {
				const keepMcp = pi.getActiveTools().filter((t) => MCP_ENTRY.test(t) && !validTools.includes(t));
				pi.setActiveTools([...validTools, ...keepMcp]);
			}
		}

		// Store active preset for system prompt injection
		activePresetName = name;
		activePreset = preset;

		return true;
	}

	/** Remember the current choice for `/new` (process memory: pi rebuilds the extension then). The session itself is written at the next turn (turn_start
	 *  below), not now: pi records its own tool set only at a turn, so an entry written earlier would disagree with the tools pi restores on a resume. */
	function remember(): void {
		writeCarry(activePresetName);
	}

	/** A switch the user asked for (command, selector or shortcut). */
	async function activate(name: string, preset: Preset, ctx: ExtensionContext): Promise<void> {
		await applyPreset(name, preset, ctx);
		remember();
		ctx.ui.notify(`Preset "${name}" activated`, "info");
		updateStatus(ctx);
	}

	/** Clear the active preset and restore what was there before the first one was applied. */
	async function clearPreset(ctx: ExtensionContext): Promise<void> {
		activePresetName = undefined;
		activePreset = undefined;
		if (originalState) {
			if (originalState.model) {
				await pi.setModel(originalState.model);
			}
			pi.setThinkingLevel(originalState.thinkingLevel);
			pi.setActiveTools(restoreTools(originalState.tools));
		} else {
			pi.setActiveTools(restoreTools(["read", "bash", "edit", "write"]));
		}
		remember();
		ctx.ui.notify("Preset cleared, defaults restored", "info");
		updateStatus(ctx);
	}

	/**
	 * Build description string for a preset.
	 */
	function buildPresetDescription(preset: Preset): string {
		const parts: string[] = [];

		if (preset.provider && preset.model) {
			parts.push(`${preset.provider}/${preset.model}`);
		}
		if (preset.thinkingLevel) {
			parts.push(`thinking:${preset.thinkingLevel}`);
		}
		if (preset.tools) {
			parts.push(`tools:${preset.tools.join(",")}`);
		}
		if (preset.instructions) {
			const truncated =
				preset.instructions.length > 30 ? `${preset.instructions.slice(0, 27)}...` : preset.instructions;
			parts.push(`"${truncated}"`);
		}

		return parts.join(" | ");
	}

	/**
	 * Show preset selector UI using custom SelectList component.
	 */
	async function showPresetSelector(ctx: ExtensionContext): Promise<void> {
		const presetNames = Object.keys(presets);

		if (presetNames.length === 0) {
			ctx.ui.notify(
				`No presets defined. Add presets to ${join(getAgentDir(), "presets.json")} or ${join(ctx.cwd, CONFIG_DIR_NAME, "presets.json")}`,
				"warning",
			);
			return;
		}

		// Build select items with descriptions
		const items: SelectItem[] = presetNames.map((name) => {
			const preset = presets[name];
			const isActive = name === activePresetName;
			return {
				value: name,
				label: isActive ? `${name} (active)` : name,
				description: preset.description ?? buildPresetDescription(preset),
			};
		});

		// Add "None" option to clear preset
		items.push({
			value: "(none)",
			label: "(none)",
			description: "Clear active preset, restore defaults",
		});

		const result = await ctx.ui.custom<string | null>((tui, theme, _kb, done) => {
			const container = new Container();
			container.addChild(new DynamicBorder((str) => theme.fg("accent", str)));

			// Header
			container.addChild(new Text(theme.fg("accent", theme.bold("Select Preset"))));

			// SelectList with themed styling
			const selectList = new SelectList(items, Math.min(items.length, 10), {
				selectedPrefix: (text) => theme.fg("accent", text),
				selectedText: (text) => theme.fg("accent", text),
				description: (text) => theme.fg("muted", text),
				scrollInfo: (text) => theme.fg("dim", text),
				noMatch: (text) => theme.fg("warning", text),
			});

			selectList.onSelect = (item) => done(item.value);
			selectList.onCancel = () => done(null);

			container.addChild(selectList);

			// Footer hint
			container.addChild(new Text(theme.fg("dim", "↑↓ navigate • enter select • esc cancel")));

			container.addChild(new DynamicBorder((str) => theme.fg("accent", str)));

			return {
				render(width: number) {
					return container.render(width);
				},
				invalidate() {
					container.invalidate();
				},
				handleInput(data: string) {
					selectList.handleInput(data);
					tui.requestRender();
				},
			};
		});

		if (!result) return;

		if (result === "(none)") {
			await clearPreset(ctx);
			return;
		}

		const preset = presets[result];
		if (preset) {
			await activate(result, preset, ctx);
		}
	}

	/**
	 * Update status indicator.
	 */
	function updateStatus(ctx: ExtensionContext) {
		// pinew: tell the other pinew extensions which preset is active (budget-guard picks its profile from it); nothing goes to the model
		pi.events.emit("pinew:preset", { name: activePresetName, budget: activePreset?.budget });
		if (activePresetName) {
			ctx.ui.setStatus("preset", ctx.ui.theme.fg("accent", `preset:${activePresetName}`));
		} else {
			ctx.ui.setStatus("preset", undefined);
		}
	}

	/** Tools to restore on (none): the snapshot plus MCP entries that connected after it was taken. */
	function restoreTools(snapshot: string[]): string[] {
		const extra = pi.getActiveTools().filter((t) => MCP_ENTRY.test(t) && !snapshot.includes(t));
		return [...snapshot, ...extra];
	}

	function getPresetOrder(): string[] {
		return Object.keys(presets).sort();
	}

	async function cyclePreset(ctx: ExtensionContext): Promise<void> {
		const presetNames = getPresetOrder();
		if (presetNames.length === 0) {
			ctx.ui.notify(
				`No presets defined. Add presets to ${join(getAgentDir(), "presets.json")} or ${join(ctx.cwd, CONFIG_DIR_NAME, "presets.json")}`,
				"warning",
			);
			return;
		}

		const cycleList = ["(none)", ...presetNames];
		const currentName = activePresetName ?? "(none)";
		const currentIndex = cycleList.indexOf(currentName);
		const nextIndex = currentIndex === -1 ? 0 : (currentIndex + 1) % cycleList.length;
		const nextName = cycleList[nextIndex];

		if (nextName === "(none)") {
			await clearPreset(ctx);
			return;
		}

		const preset = presets[nextName];
		if (!preset) return;

		await activate(nextName, preset, ctx);
	}

	pi.registerShortcut(Key.ctrlShift("u"), {
		description: "Cycle presets",
		handler: async (ctx) => {
			await cyclePreset(ctx);
		},
	});

	// Register /preset command
	pi.registerCommand("preset", {
		description: "Switch preset configuration",
		handler: async (args, ctx) => {
			// If preset name provided, apply directly
			if (args?.trim()) {
				const name = args.trim();
				if (CLEAR_WORDS.has(name.toLowerCase()) && !presets[name]) {
					await clearPreset(ctx);
					return;
				}
				const preset = presets[name];

				if (!preset) {
					const available = Object.keys(presets).join(", ") || "(none defined)";
					ctx.ui.notify(`Unknown preset "${name}". Available: ${available}, or "none" to clear`, "error");
					return;
				}

				await activate(name, preset, ctx);
				return;
			}

			// Otherwise show selector
			await showPresetSelector(ctx);
		},
	});

	// A preset with readOnlyBash turns "read-only" from a request in the prompt into a rule: a bash command that could write is refused (pinew 2.1.12).
	pi.on("tool_call", async (event) => {
		if ((event.toolName !== "bash" && event.toolName !== "powershell") || !activePreset?.readOnlyBash) return;
		const command = String((event.input as { command?: unknown }).command ?? "");
		// the read-only list is written for bash; pi's optional powershell tool (Windows) has none, so it is refused outright
		const problem = event.toolName === "powershell" ? "the powershell tool is not on the read-only list" : readOnlyProblem(command);
		if (!problem) return;
		return {
			block: true,
			reason: `Preset "${activePresetName}" is read-only: ${problem}.\n${READ_ONLY_HELP}\nTo change files, switch preset first (/preset none).\nCommand: ${command}`,
		};
	});

	// Inject preset instructions into system prompt
	pi.on("before_agent_start", async (event) => {
		if (activePreset?.instructions) {
			return {
				systemPrompt: `${event.systemPrompt}\n\n${activePreset.instructions}`,
			};
		}
	});

	// Initialize on session start
	pi.on("session_start", async (event, ctx) => {
		// Load presets from config files
		presets = loadPresets(ctx.cwd);

		// What this session's own entries say (the last one wins; a null name is a clear)
		const entries = ctx.sessionManager.getEntries();
		const presetEntry = entries
			.filter((e: { type: string; customType?: string }) => e.type === "custom" && e.customType === "preset-state")
			.pop() as { data?: { name?: string | null } } | undefined;
		persisted = presetEntry ? (presetEntry.data?.name ?? null) : undefined;

		// pinew: after `/new` this is a fresh session in the same process and pi has rebuilt the extension: keep what the process last had,
		// a preset from `--preset` or from `/preset`, or none after a clear (the flag is not read again: it is older than the user's last choice)
		const carry = (event as { reason?: string }).reason === "new" ? readCarry() : undefined;
		const levelFromCli = pi.getThinkingLevel();
		const presetFlag = carry ? undefined : pi.getFlag("preset");
		if (carry) {
			const preset = carry.name ? presets[carry.name] : undefined;
			if (carry.name && preset) {
				await applyPreset(carry.name, preset, ctx);
				if (cliGaveThinking(process.argv)) pi.setThinkingLevel(levelFromCli);
				// no notice: the footer shows `preset:<name>`, and pi (RPC mode at least) fires session_start twice on /new, so a notice would print twice
			}
		} else if (typeof presetFlag === "string" && presetFlag) {
			// Check for --preset flag
			const preset = presets[presetFlag];
			if (preset) {
				await applyPreset(presetFlag, preset, ctx);
				// pinew: an explicit thinking level on the command line wins over the preset's (FACTS G7)
				if (cliGaveThinking(process.argv)) pi.setThinkingLevel(levelFromCli);
				ctx.ui.notify(`Preset "${presetFlag}" activated`, "info");
			} else {
				const available = Object.keys(presets).join(", ") || "(none defined)";
				ctx.ui.notify(`Unknown preset "${presetFlag}". Available: ${available}`, "warning");
			}
		} else if (presetEntry?.data?.name) {
			// Restore preset from session state
			const preset = presets[presetEntry.data.name];
			if (preset) {
				activePresetName = presetEntry.data.name;
				activePreset = preset;
				// Don't re-apply model/tools on restore: pi restores them with the session; just keep the name for instructions
			}
		}

		writeCarry(activePresetName);
		updateStatus(ctx);
	});

	// Persist preset state
	pi.on("turn_start", async () => {
		if (activePresetName) {
			pi.appendEntry("preset-state", { name: activePresetName });
			persisted = activePresetName;
		} else if (typeof persisted === "string") {
			// a preset was active earlier in this session and has been cleared since: say so once
			pi.appendEntry("preset-state", { name: null });
			persisted = null;
		}
	});
}
