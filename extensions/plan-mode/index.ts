/**
 * Plan Mode Extension
 *
 * Read-only exploration mode for safe code analysis.
 * When enabled, built-in write tools are disabled.
 *
 * Features:
 * - /plan command or Ctrl+Alt+P to toggle
 * - Bash restricted to allowlisted read-only commands
 * - Extracts numbered plan steps from "Plan:" sections
 * - [DONE:n] markers to complete steps during execution
 * - Progress tracking widget during execution
 *
 * Adapted from pi's official example extensions/plan-mode (MIT, pi 1.5.0) for pinew v1.4.0. Changes:
 * - this is pinew's ONE plan entry point (the v1 `plan` prompt template is gone); `/plan <task>` turns plan mode on and sends the task
 * - no Ctrl+Alt+P shortcut and no pi-tui import (Alt combinations rarely reach a WSL terminal, and fewer imports means fewer ways to fail to load)
 * - the plan-mode tool list no longer names `questionnaire`, and the model-facing text no longer mentions it or a brave-search skill
 *   (neither exists in this package)
 * - UI texts (notifications, the what-next menu) are Chinese; everything sent to the model stays English
 * - utils.ts: a few more patterns in the destructive list
 * Prefix: no tool and no system-prompt text. While plan mode is on, ONE short message is appended before each user prompt
 * (append-only); switching plan mode on/off mid-session changes the tool table, which costs one cache miss (FACTS B5); `pi --plan`
 * starts in plan mode, so the tools are right from the first request.
 * Tags (v2.1.4): the model must write [DONE:n] for every step, and the LAST one is the tag it forgets (2 of 4 real plans, pi 1.8.0 / MiniMax-M3.1-Flash,
 * FACTS N56). A plan with an untagged step used to stay in execution mode for good: a stale `📋 k/n` line, and "[EXECUTING PLAN] Remaining steps" injected
 * into every later prompt. So the wording now asks for the last tag in so many words, and `agent_before_settle` (the hook verify.ts uses) asks ONCE for the
 * missing tags when a run ends cleanly with steps untagged; if they are still missing after that, tracking is closed with a notice. Escape or an error
 * keeps the state (the user carries on), and the extra request is only ever spent on a plan that would otherwise be stuck.
 */

import type { AgentMessage } from "@earendil-works/pi-agent-core";
import type { AssistantMessage, TextContent } from "@earendil-works/pi-ai";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { extractTodoItems, isSafeCommand, markCompletedSteps, type TodoItem } from "./utils.ts";

// Tools
const PLAN_MODE_TOOLS = ["read", "bash", "grep", "find", "ls"];
const NORMAL_MODE_TOOLS = ["read", "bash", "edit", "write"];
const PLAN_MODE_DISABLED_TOOLS = new Set<string>(["edit", "write", "powershell"]); // powershell (Windows, optional): no read-only list for it
const PLAN_MANAGED_TOOLS = new Set<string>([...PLAN_MODE_TOOLS, ...NORMAL_MODE_TOOLS]);

// UI texts (Chinese). The choice labels are compared as constants below.
const CHOICE_EXECUTE = "执行计划（跟踪进度）";
const CHOICE_STAY = "留在计划模式";
const CHOICE_REFINE = "修改计划";

// What the model is told about the tags (English, model-facing). Used by the execute message and by the context added to later prompts.
const DONE_RULE =
	"After you finish a step, write its tag, for example [DONE:2], in the same message. " +
	"Tag every step, the last one too: if your closing message covers steps you have not tagged yet, end it with their tags.";

// The one reminder sent when a run ends cleanly with steps still untagged. Custom-message text (model-facing, English).
function nudgeText(open: TodoItem[]): string {
	return (
		`[pinew plan] No [DONE:n] tag yet for:\n${open.map((t) => `${t.step}. ${t.text}`).join("\n")}\n` +
		`If they are finished, reply with just their tags (for example [DONE:${open[0]?.step ?? 1}]). ` +
		"If one is not finished, continue with it, or say what is blocking you."
	);
}

interface PlanModeState {
	enabled: boolean;
	todos?: TodoItem[];
	executing?: boolean;
	toolsBeforePlanMode?: string[];
}

// Type guard for assistant messages
function isAssistantMessage(m: AgentMessage): m is AssistantMessage {
	return m.role === "assistant" && Array.isArray(m.content);
}

// Extract text content from an assistant message
function getTextContent(message: AssistantMessage): string {
	return message.content
		.filter((block): block is TextContent => block.type === "text")
		.map((block) => block.text)
		.join("\n");
}

export default function planModeExtension(pi: ExtensionAPI): void {
	let planModeEnabled = false;
	let executionMode = false;
	let todoItems: TodoItem[] = [];
	let nudged = false; // the one reminder about untagged steps has been sent for this execution
	let toolsBeforePlanMode: string[] | undefined;

	pi.registerFlag("plan", {
		description: "Start in plan mode (read-only exploration)",
		type: "boolean",
		default: false,
	});

	function updateStatus(ctx: ExtensionContext): void {
		// Footer status
		if (executionMode && todoItems.length > 0) {
			const completed = todoItems.filter((t) => t.completed).length;
			ctx.ui.setStatus("plan-mode", ctx.ui.theme.fg("accent", `📋 ${completed}/${todoItems.length}`));
		} else if (planModeEnabled) {
			ctx.ui.setStatus("plan-mode", ctx.ui.theme.fg("warning", "⏸ plan"));
		} else {
			ctx.ui.setStatus("plan-mode", undefined);
		}

		// Widget showing todo list
		if (executionMode && todoItems.length > 0) {
			const lines = todoItems.map((item) => {
				if (item.completed) {
					return (
						ctx.ui.theme.fg("success", "☑ ") + ctx.ui.theme.fg("muted", ctx.ui.theme.strikethrough(item.text))
					);
				}
				return `${ctx.ui.theme.fg("muted", "☐ ")}${item.text}`;
			});
			ctx.ui.setWidget("plan-todos", lines);
		} else {
			ctx.ui.setWidget("plan-todos", undefined);
		}
	}

	function uniqueToolNames(toolNames: string[]): string[] {
		return [...new Set(toolNames)];
	}

	function getPlanModeTools(activeToolNames: string[]): string[] {
		return uniqueToolNames([
			...activeToolNames.filter((name) => !PLAN_MODE_DISABLED_TOOLS.has(name)),
			...PLAN_MODE_TOOLS,
		]);
	}

	function getNormalModeTools(activeToolNames: string[]): string[] {
		return uniqueToolNames([
			...NORMAL_MODE_TOOLS,
			...activeToolNames.filter((name) => !PLAN_MANAGED_TOOLS.has(name)),
		]);
	}

	function enablePlanModeTools(): void {
		if (toolsBeforePlanMode === undefined) {
			toolsBeforePlanMode = pi.getActiveTools();
		}
		pi.setActiveTools(getPlanModeTools(toolsBeforePlanMode));
	}

	function restoreNormalModeTools(): void {
		pi.setActiveTools(toolsBeforePlanMode ?? getNormalModeTools(pi.getActiveTools()));
		toolsBeforePlanMode = undefined;
	}

	function persistState(): void {
		pi.appendEntry("plan-mode", {
			enabled: planModeEnabled,
			todos: todoItems,
			executing: executionMode,
			toolsBeforePlanMode,
		});
	}

	function togglePlanMode(ctx: ExtensionContext): void {
		planModeEnabled = !planModeEnabled;
		executionMode = false;
		nudged = false;
		todoItems = [];

		if (planModeEnabled) {
			enablePlanModeTools();
			ctx.ui.notify("计划模式已开：写文件的工具已关，bash 只能跑只读命令。再输入 /plan 退出。");
		} else {
			restoreNormalModeTools();
			ctx.ui.notify("计划模式已关：全部工具已恢复。");
		}
		updateStatus(ctx);
		persistState();
	}

	// Stop tracking a plan whose steps are done (or abandoned) but not all tagged: no stale status line, no stale "remaining steps" in later prompts.
	function closeUnfinishedPlan(ctx: ExtensionContext, open: TodoItem[]): void {
		const total = todoItems.length;
		executionMode = false;
		nudged = false;
		todoItems = [];
		updateStatus(ctx);
		persistState();
		ctx.ui.notify(
			`计划进度已停止跟踪：${total} 步里有 ${open.length} 步（第 ${open.map((t) => t.step).join("、")} 步）模型没标 [DONE:n]，提醒过一次也没标。` +
				`如果它们其实没做完，直接说"接着做第 ${open[0]?.step ?? 1} 步"。`,
			"warning",
		);
	}

	pi.registerCommand("plan", {
		description: "Plan mode (read-only): /plan toggles it, /plan <task> turns it on and sends the task",
		handler: async (args, ctx) => {
			const task = (args ?? "").trim();
			if (!task) return togglePlanMode(ctx);
			if (!planModeEnabled) togglePlanMode(ctx);
			pi.sendUserMessage(task);
		},
	});

	pi.registerCommand("todos", {
		description: "Show current plan todo list",
		handler: async (_args, ctx) => {
			if (todoItems.length === 0) {
				ctx.ui.notify("现在没有进行中的计划（做完后清单会清空，进度要在它执行时看）。要出新计划用 /plan", "info");
				return;
			}
			const list = todoItems.map((item, i) => `${i + 1}. ${item.completed ? "✓" : "○"} ${item.text}`).join("\n");
			ctx.ui.notify(`计划进度：\n${list}`, "info");
		},
	});

	// Block destructive bash commands in plan mode
	pi.on("tool_call", async (event) => {
		if (!planModeEnabled || event.toolName !== "bash") return;

		const command = event.input.command as string;
		if (!isSafeCommand(command)) {
			return {
				block: true,
				reason: `Plan mode: command blocked (not allowlisted). Use /plan to disable plan mode first.\nCommand: ${command}`,
			};
		}
	});

	// Filter out stale plan mode context when not in plan mode
	pi.on("context", async (event) => {
		if (planModeEnabled) return;

		return {
			messages: event.messages.filter((m) => {
				const msg = m as AgentMessage & { customType?: string };
				if (msg.customType === "plan-mode-context") return false;
				if (msg.role !== "user") return true;

				const content = msg.content;
				if (typeof content === "string") {
					return !content.includes("[PLAN MODE ACTIVE]");
				}
				if (Array.isArray(content)) {
					return !content.some(
						(c) => c.type === "text" && (c as TextContent).text?.includes("[PLAN MODE ACTIVE]"),
					);
				}
				return true;
			}),
		};
	});

	// Inject plan/execution context before a user prompt. Runs started by custom messages, such as
	// background task notifications, skip it: the context from the last prompt is still in the
	// conversation, and adding it again on every notification would only repeat it.
	pi.on("before_agent_start", async (event) => {
		if (event.messageType !== "user") return;

		if (planModeEnabled) {
			return {
				message: {
					customType: "plan-mode-context",
					content: `[PLAN MODE ACTIVE]
You are in plan mode - a read-only exploration mode for safe code analysis.

Restrictions:
- Built-in edit and write tools are disabled
- Other currently active tools remain available
- Bash is restricted to an allowlist of read-only commands

If something essential is unclear, ask the user in plain text.

Create a detailed numbered plan under a "Plan:" header:

Plan:
1. First step description
2. Second step description
...

Do NOT attempt to make changes - just describe what you would do.`,
					display: false,
				},
			};
		}

		if (executionMode && todoItems.length > 0) {
			const remaining = todoItems.filter((t) => !t.completed);
			const todoList = remaining.map((t) => `${t.step}. ${t.text}`).join("\n");
			return {
				message: {
					customType: "plan-execution-context",
					content: `[EXECUTING PLAN - Full tool access enabled]

Remaining steps:
${todoList}

Execute each step in order.
${DONE_RULE}`,
					display: false,
				},
			};
		}
	});

	// Track progress after each turn
	pi.on("turn_end", async (event, ctx) => {
		if (!executionMode || todoItems.length === 0) return;
		if (!isAssistantMessage(event.message)) return;

		const text = getTextContent(event.message);
		if (markCompletedSteps(text, todoItems) > 0) {
			updateStatus(ctx);
		}
		persistState();
	});

	// The last actionable boundary of a run (the hook verify.ts uses; pi skips it after Escape). A run that ends cleanly while plan steps are still untagged gets ONE
	// reminder (appended to the same conversation, one more request); if the steps are still untagged when it ends again, tracking is closed with a notice.
	pi.on("agent_before_settle", async (event, ctx) => {
		if (!executionMode || todoItems.length === 0) return;
		if (event.outcome !== "completed") return; // aborted or failed: keep the state, the user carries on
		const open = todoItems.filter((t) => !t.completed);
		if (open.length === 0) return; // agent_end closes a finished plan
		if (!nudged) {
			nudged = true;
			ctx.ui.notify(`计划里还有 ${open.length} 步没标 [DONE:n]（第 ${open.map((t) => t.step).join("、")} 步）：已提醒模型补标一次。`, "info");
			return { entries: [...event.entries, { type: "custom_message", customType: "plan-mode-nudge", content: nudgeText(open), display: true }], continue: true };
		}
		closeUnfinishedPlan(ctx, open);
	});

	// Handle plan completion and plan mode UI
	pi.on("agent_end", async (event, ctx) => {
		// Check if execution is complete
		if (executionMode && todoItems.length > 0) {
			if (todoItems.every((t) => t.completed)) {
				const completedList = todoItems.map((t) => `~~${t.text}~~`).join("\n");
				pi.sendMessage(
					{ customType: "plan-complete", content: `**Plan Complete!** ✓\n\n${completedList}`, display: true },
					{ triggerTurn: false },
				);
				executionMode = false;
				nudged = false;
				todoItems = [];
				updateStatus(ctx);
				persistState(); // Save cleared state so resume doesn't restore old execution mode
			}
			return;
		}

		if (!planModeEnabled || !ctx.hasUI) return;

		// Extract todos from last assistant message
		const lastAssistant = [...event.messages].reverse().find(isAssistantMessage);
		if (lastAssistant) {
			const extracted = extractTodoItems(getTextContent(lastAssistant));
			if (extracted.length > 0) {
				todoItems = extracted;
			}
		}

		if (todoItems.length === 0) return;
		persistState();

		// Ask what to do next. The numbered steps are deliberately NOT sent as a message of their own (pinew v2.1.3): queued as a follow-up that
		// message started a model turn by itself, one wasted request answering a bare list before the real instruction below arrived (seen on
		// pi 1.5.0, 1.8.0 and 1.9.1). The steps are already in the model's own plan, in the execute message and in the status line / widget.
		const choice = await ctx.ui.select("计划模式：下一步？", [CHOICE_EXECUTE, CHOICE_STAY, CHOICE_REFINE]);

		if (choice === CHOICE_EXECUTE) {
			const firstTodoItem = todoItems[0];
			if (!firstTodoItem) return;

			planModeEnabled = false;
			executionMode = true;
			nudged = false;
			restoreNormalModeTools();
			updateStatus(ctx);
			persistState();

			const remainingList = todoItems.map((t) => `${t.step}. ${t.text}`).join("\n");
			const execMessage = `Execute the plan.

Remaining steps:
${remainingList}

Start with: ${firstTodoItem.text}
${DONE_RULE}`;
			pi.sendMessage(
				{ customType: "plan-mode-execute", content: execMessage, display: true },
				{ triggerTurn: true, deliverAs: "followUp" },
			);
		} else if (choice === CHOICE_REFINE) {
			const refinement = await ctx.ui.editor("怎么改这份计划：", "");
			if (refinement?.trim()) pi.sendUserMessage(refinement.trim(), { deliverAs: "followUp" });
		}
	});

	// Restore state on session start/resume
	pi.on("session_start", async (_event, ctx) => {
		if (pi.getFlag("plan") === true) {
			planModeEnabled = true;
		}

		const entries = ctx.sessionManager.getEntries();

		// Restore persisted state
		const planModeEntry = entries
			.filter((e: { type: string; customType?: string }) => e.type === "custom" && e.customType === "plan-mode")
			.pop() as { data?: PlanModeState } | undefined;

		if (planModeEntry?.data) {
			planModeEnabled = planModeEntry.data.enabled ?? planModeEnabled;
			todoItems = planModeEntry.data.todos ?? todoItems;
			executionMode = planModeEntry.data.executing ?? executionMode;
			toolsBeforePlanMode = planModeEntry.data.toolsBeforePlanMode ?? toolsBeforePlanMode;
		}

		// On resume: re-scan messages to rebuild completion state
		// Only scan messages AFTER the last "plan-mode-execute" to avoid picking up [DONE:n] from previous plans
		const isResume = planModeEntry !== undefined;
		if (isResume && executionMode && todoItems.length > 0) {
			// Find the index of the last plan-mode-execute entry (marks when current execution started)
			let executeIndex = -1;
			for (let i = entries.length - 1; i >= 0; i--) {
				const entry = entries[i] as { type: string; customType?: string };
				if (entry.customType === "plan-mode-execute") {
					executeIndex = i;
					break;
				}
			}

			// Only scan messages after the execute marker
			const messages: AssistantMessage[] = [];
			for (let i = executeIndex + 1; i < entries.length; i++) {
				const entry = entries[i];
				if (entry.type === "message" && "message" in entry && isAssistantMessage(entry.message as AgentMessage)) {
					messages.push(entry.message as AssistantMessage);
				}
			}
			const allText = messages.map(getTextContent).join("\n");
			markCompletedSteps(allText, todoItems);
		}

		if (planModeEnabled) {
			enablePlanModeTools();
		}
		updateStatus(ctx);
	});
}
