/**
 * herdr-blocked.ts: lets herdr (https://herdr.dev) and its GUI client Alma know when pi is waiting for a person.
 *
 * pi fires `ui_prompt_start` / `ui_prompt_end` whenever an extension opens a blocking dialog (select, confirm, input, editor,
 * custom): safety-gate's "allow this command?" menu, plan-mode's "next step?" menu, verify's "run this command?" question, ...
 * Herdr's own pi integration (the extension that `herdr integration install pi` writes; optional, herdr works without it) reports
 * working / idle by itself, but it shows "blocked" only when it hears an in-process `herdr:blocked` event ({ active, label }) on
 * pi.events (contract: herdr's src/integration/assets/pi/herdr-agent-state.ts, integration version 9, and its test file). Nothing
 * in pi turns a dialog into that event, so without this bridge a pane that waits for your click keeps showing "working" for as
 * long as you stay away, and Alma cannot move it to the top of its "waiting for you" list or push a notification.
 *
 * This file listens to the two pi events and re-emits them as `herdr:blocked`. It registers only inside a herdr pane (HERDR_ENV=1
 * and HERDR_PANE_ID set: the same gate herdr's extension uses), so everywhere else it does nothing at all. The label is fixed text
 * plus the dialog kind, never the dialog title: the title can hold a command line, and herdr shows the label in notifications.
 * Starts and ends are counted here, so a stray "end" never sends an unmatched clear. Costs 0 prompt tokens (no tool, no message).
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
	if (process.env.HERDR_ENV !== "1" || !process.env.HERDR_PANE_ID) return;

	let open = 0; // blocked signals sent and not yet cleared

	pi.on("ui_prompt_start", (event: any) => {
		try {
			open++;
			pi.events.emit("herdr:blocked", { active: true, label: `Input required (${event?.kind ?? "dialog"})` });
		} catch {
			// a reporting problem must never touch the dialog itself
		}
	});

	pi.on("ui_prompt_end", () => {
		try {
			if (open > 0) {
				open--;
				pi.events.emit("herdr:blocked", { active: false });
			}
		} catch {
			// same
		}
	});
}
