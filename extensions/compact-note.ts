/**
 * compact-note.ts: after a compaction, tell the model where the full earlier conversation is (pinew v2.1.13).
 *
 * pi compacts a long session by replacing its old turns with a summary the model wrote. A summary is lossy: exact tool output, file
 * contents, error text and the user's own words are gone from what the model sees (the summarizer itself reads every tool result cut
 * to its first 2,000 characters). They are not gone from disk: compaction changes what pi sends, the session file keeps every entry.
 * So this extension adds one short paragraph to the summary: where that file is, how to search it without flooding the context
 * (grep, bounded output), and that a file read before the summary must be read again before it is edited.
 *
 * How: a `context` handler (pi runs it before every model request, on a copy of the conversation) rewrites the compaction-summary
 * message of that copy. Nothing is written to the session, so the summarizer of a later compaction (it gets the previous summary as
 * input) never sees the note, there is never a second copy of it, and the text is the same on every request, so the cache prefix stays
 * append-only. pi does not run `context` (or any other request hook) for the summary request itself: FACTS N67.
 *
 * Prefix cost: 0 in a session that has not been compacted (the handler returns nothing); after a compaction about 175 tokens
 * (704 characters with a typical 130-character session path, which appears twice; chars / 4), once, next to a summary of thousands.
 * No session file (`pi --no-session`): there is nothing to point at, so nothing is added. Switch off: PINEW_COMPACT_NOTE=off.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/** The path as a shell word: left alone when it is plain, single-quoted when it holds a space or anything a shell would act on. */
export const shellWord = (s: string) => (/^[\w@%+=:,./-]+$/.test(s) ? s : `'${s.replace(/'/g, `'\\''`)}'`);

/** The paragraph added to the summary. It starts with a blank line because the summary text comes first. */
export function noteFor(sessionFile: string): string {
	const f = shellWord(sessionFile);
	return (
		"\n\n[pinew] The turns before this summary were compacted away. The complete original conversation (exact tool output, file contents, " +
		`error messages, the user's own words) is saved in ${f}, one JSON entry per line. If the summary lacks a detail you need, search that file, ` +
		`for example: grep -n 'keyword' ${f} | cut -c1-400 (never read or cat the whole file). What you remember of a file's contents may be out of ` +
		"date: read a file again before you edit it."
	);
}

export default function compactNote(pi: ExtensionAPI) {
	if (process.env.PINEW_COMPACT_NOTE === "off") return;

	pi.on("context", (event: any, ctx: any) => {
		try {
			const messages = event?.messages;
			if (!Array.isArray(messages)) return undefined;
			const at = messages.findIndex((m: any) => m?.role === "compactionSummary");
			if (at < 0 || typeof messages[at].summary !== "string") return undefined;
			const file = ctx.sessionManager?.getSessionFile?.();
			if (typeof file !== "string" || !file) return undefined;
			const out = messages.slice();
			out[at] = { ...messages[at], summary: messages[at].summary + noteFor(file) };
			return { messages: out };
		} catch {
			return undefined; // a note that cannot be added must never break the request
		}
	});
}
