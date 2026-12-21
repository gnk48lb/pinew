/**
 * Read-only bash check for presets that set `"readOnlyBash": true` (the shipped `review` preset).
 *
 * `readOnlyProblem(command)` returns undefined when the command only reads, or a short reason when it could write or run something else.
 * It is an accident guard in the same class as plan mode's list and the safety gate (it stops a model that drifts into editing during a
 * review; it is not a sandbox against a hostile repository). The rule is an allowlist on the FIRST word of every command in a pipeline or
 * `&&` / `;` chain, plus a few flag checks for programs that can write (sort -o, find -delete, git --output, rg --pre ...). Unlike plan
 * mode's word list it does not look inside quoted arguments, so `grep -rn "=>" src` and `git log -- src/code` are not blocked.
 *
 * Not allowed at all: command substitution ($(...), backticks, <(...)), here-documents, and redirects other than `2>&1` / `>/dev/null`.
 * Prefix cost: 0 (nothing is added to the system prompt or to the tool list; a block adds one tool result).
 */

const PLAIN = new Set([
	"cat", "head", "tail", "nl", "tac", "grep", "egrep", "fgrep", "rg", "find", "ls", "tree", "pwd", "echo", "printf", "wc", "sort", "uniq", "cut", "tr",
	"diff", "comm", "file", "stat", "du", "which", "type", "basename", "dirname", "realpath", "readlink", "jq", "cd", "true", "false",
]);

const GIT_READ = new Set([
	"status", "diff", "log", "show", "blame", "rev-parse", "rev-list", "merge-base", "describe", "shortlog", "cat-file", "ls-files", "ls-tree",
	"diff-tree", "name-rev", "show-ref", "for-each-ref",
]);

const BRANCH_FLAGS = new Set(["-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "--list", "-l", "--show-current"]);

const SUBST = "command substitution ($(...), backticks, <(...)) is not allowed; run the inner command first and use its output";
const REDIRECT = "output redirection would write a file (only 2>&1 and >/dev/null are allowed)";
const HEREDOC = "here-documents (<<) are not allowed";

// `>/dev/null`, `2>/dev/null`, `&>/dev/null`, and file-descriptor copies such as `2>&1`
const BENIGN_REDIRECT = [/^(?:\d+|&)?>>?\s*\/dev\/null(?=$|[\s;&|)])/, /^\d*>&\d+(?=$|[\s;&|)])/];

interface Segment {
	skel: string; // the command with the contents of quoted strings removed
	raw: string; // the command as written
}

function scan(cmd: string): { segs: Segment[]; problem?: string } {
	const segs: Segment[] = [];
	let skel = "";
	let raw = "";
	let q: "" | "'" | '"' = "";
	const push = () => {
		if (skel.trim() || raw.trim()) segs.push({ skel: skel.trim(), raw: raw.trim() });
		skel = "";
		raw = "";
	};
	let i = 0;
	while (i < cmd.length) {
		const c = cmd[i];
		if (q === "'") {
			raw += c;
			if (c === "'") {
				q = "";
				skel += c;
			}
			i++;
			continue;
		}
		if (q === '"') {
			raw += c;
			if (c === "\\" && i + 1 < cmd.length) {
				raw += cmd[i + 1];
				i += 2;
				continue;
			}
			if (c === "`" || (c === "$" && cmd[i + 1] === "(")) return { segs, problem: SUBST };
			if (c === '"') {
				q = "";
				skel += c;
			}
			i++;
			continue;
		}
		if (c === "'" || c === '"') {
			q = c;
			raw += c;
			skel += c;
			i++;
			continue;
		}
		if (c === "\\") {
			const next = cmd[i + 1] ?? "";
			raw += c + next;
			skel += next === "\n" ? " " : c + next; // an escaped character is opaque: `\rm` stays `\rm`, which is not on the list
			i += 2;
			continue;
		}
		if (c === "`" || (c === "$" && cmd[i + 1] === "(") || ((c === "<" || c === ">") && cmd[i + 1] === "(")) return { segs, problem: SUBST };
		if (c === "<") {
			if (cmd.startsWith("<<<", i)) {
				raw += "<<<"; // a here-string only reads
				skel += "<<<";
				i += 3;
				continue;
			}
			if (cmd[i + 1] === "<") return { segs, problem: HEREDOC };
			raw += c;
			skel += c;
			i++;
			continue;
		}
		// a redirect: `2>&1`, `>/dev/null` and the like are fine, anything else writes somewhere
		const startsToken = i === 0 || /[\s;&|]/.test(cmd[i - 1]);
		const redirectHere = c === ">" || (c === "&" && cmd[i + 1] === ">") || (startsToken && /^\d+>/.test(cmd.slice(i, i + 12)));
		if (redirectHere) {
			const rest = cmd.slice(i);
			const m = BENIGN_REDIRECT.map((re) => re.exec(rest)).find(Boolean);
			if (!m) return { segs, problem: REDIRECT };
			raw += m[0];
			i += m[0].length;
			continue;
		}
		if (c === ";" || c === "\n") {
			push();
			i++;
			continue;
		}
		if (c === "|") {
			push();
			i += cmd[i + 1] === "|" || cmd[i + 1] === "&" ? 2 : 1;
			continue;
		}
		if (c === "&") {
			push();
			i += cmd[i + 1] === "&" ? 2 : 1;
			continue;
		}
		raw += c;
		skel += c;
		i++;
	}
	if (q) return { segs, problem: "unterminated quote" };
	push();
	return { segs };
}

function gitProblem(tokens: string[]): string | undefined {
	let i = 1;
	for (; i < tokens.length; ) {
		if (tokens[i] === "--no-pager" || tokens[i] === "-P") i++;
		else if (tokens[i] === "-C" && i + 1 < tokens.length) i += 2;
		else break;
	}
	const sub = tokens[i];
	if (!sub) return undefined;
	if (sub.startsWith("-")) return `git option ${sub} is not allowed before the subcommand`;
	const rest = tokens.slice(i + 1);
	if (rest.some((t) => t.startsWith("--output"))) return "git --output writes a file";
	if (GIT_READ.has(sub)) return undefined;
	if (sub === "grep") return rest.some((t) => /^-[A-Za-z]*O/.test(t) || t.startsWith("--open-files-in-pager")) ? "git grep -O runs a program" : undefined;
	if (sub === "config") return /^(--get|--get-all|--get-regexp|--list|-l)$/.test(rest[0] ?? "") ? undefined : "git config is read-only here: only --get and --list";
	if (sub === "branch") return rest.every((t) => BRANCH_FLAGS.has(t)) ? undefined : "git branch is read-only here: only listing (-a, -r, -v, --show-current)";
	if (sub === "remote") return rest.every((t) => t === "-v" || t === "--verbose") ? undefined : "git remote is read-only here: only -v";
	return `git ${sub} is not on the read-only list`;
}

const SED_LINES = /^\s*(\d+|\$)(\s*,\s*(\d+|\$))?\s*p\s*$/; // 10,20p  5p  $p
const SED_MATCH = /^\s*\/[^/]*\/(\s*,\s*\/[^/]*\/)?\s*p\s*$/; // /re/p  /re/,/re/p

function segmentProblem(seg: Segment): string | undefined {
	const tokens = seg.skel.split(/\s+/).filter(Boolean);
	if (tokens.length === 0) return undefined;
	const prog = tokens[0];
	const args = tokens.slice(1);
	if (prog === "git") return gitProblem(tokens);
	if (prog === "sed") {
		// only `sed -n '10,20p' file` (print a line range); every other sed script can write (w, e, -i)
		const m = /^sed\s+-n\s+(?:'([^']*)'|"([^"]*)"|([^\s'"]+))(?:\s|$)/.exec(seg.raw);
		const script = m ? (m[1] ?? m[2] ?? m[3]) : undefined;
		return script !== undefined && (SED_LINES.test(script) || SED_MATCH.test(script)) ? undefined : "sed is read-only here only as sed -n 'N,Mp' file";
	}
	if (!PLAIN.has(prog)) return `${prog} is not on the read-only list`;
	if (prog === "find" && /\s-(delete|exec|execdir|ok|okdir|fprint0?|fprintf|fls)(\s|$)/.test(` ${seg.skel}`)) return "find -delete / -exec / -fprint can change files";
	if ((prog === "sort" || prog === "tree") && args.some((t) => /^-[A-Za-z]*o/.test(t) || t.startsWith("--output") || t.startsWith("--compress-program"))) {
		return `${prog} -o / --output writes a file`;
	}
	if (prog === "uniq" && args.filter((t) => !t.startsWith("-")).length > 1) return "uniq with an output file argument writes it";
	if (prog === "rg" && args.some((t) => t.startsWith("--pre") || t.startsWith("--hostname-bin"))) return "rg --pre runs a program";
	if (prog === "file" && args.some((t) => t === "-C" || t === "--compile")) return "file -C writes a file";
	return undefined;
}

/** undefined = the command only reads; otherwise why it is refused. */
export function readOnlyProblem(command: string): string | undefined {
	const { segs, problem } = scan(command);
	if (problem) return problem;
	for (const seg of segs) {
		const p = segmentProblem(seg);
		if (p) return p;
	}
	return undefined;
}

export const READ_ONLY_HELP =
	"Allowed in bash: git status/diff/log/show/blame/rev-parse/merge-base, grep/rg/find/ls/tree, cat/head/tail/nl/wc/sort/uniq/cut/tr/diff/jq, sed -n 'N,Mp'; pipes and && are fine; " +
	"no redirects (except 2>&1 and >/dev/null) and no $(...). The read/grep/find/ls tools need no bash.";
