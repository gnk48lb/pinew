# Changelog

## [2.5.0] - 2027-01-02

`explore`, `deep`, `review` and the default thinking level are now `max`; `quick` stays `low`. Windows pop-ups stay quiet when pi is driven over RPC, because the desktop app (Pincers) sends its own notifications.

Changed
- `config/presets.json`: `explore` (was `low`), `deep` (was `high`) and `review` (was `medium`) think at `max`. `config/settings.json`: `defaultThinkingLevel` is `max` (was `low`). `update` changes it only where pinew had set it; a level you chose yourself is kept and the plan says so.
- `extensions/notify.ts`: in RPC mode, with `PI_NOTIFY` unset or empty, no pop-up is sent. `PI_NOTIFY=1` turns them on and `PI_NOTIFY=0` still turns them off; `/notify on` works for the session, `/notify test` always sends, and `/notify` says they are off by default in RPC mode. Terminal use is unchanged.

Note: what `max` sends depends on the model. pi keeps `max` only for a model that declares it. A model on thinking budgets (MiniMax-M3.1-Flash through magpie) gets the same budget for `max` as for `high`, and magpie turns that budget into effort `high` (read in its source, not measured on a real gateway). So on that model the default and `explore` move from `low` to `high` and `review` from `medium` to `high`, not to the model's own `max` (FACTS N82).

Tests
- `tools/check.py`: every RPC pop-up case now sets `PI_NOTIFY=1` (with pop-ups off by default, "nothing popped up" would pass for the wrong reason). Two new checks for the RPC default; both fail against the v2.4.0 `notify.ts`.
- A new check with a mock model that takes `max`: the default, `explore`, `deep` and `review` send effort `max` and `quick` sends `low`; it fails against the v2.4.0 config. The two checks that a command-line level beats a preset now use `medium`, which differs from `max`.
- Full gate `--release` on pi 1.5.0: 494 checks, 0 failed; full run on pi 1.8.0: 493 checks, 0 failed; on pi 1.12.0: 493 checks, 3 failed, all three the golden request checks recorded on 1.5.0 (pi 1.9.1 and later add a `model` section to the system prompt). Mock gateway.
- Windows runner (pi 1.12.0, mock gateway): 59 checks, 0 failed, including a new one: over RPC `/notify` says pop-ups are off by default.
- Update rehearsal from v2.4.0 with pi 1.5.0 and a fake agent dir: a level pinew had set moves to `max`; a level changed by hand is kept and named in the plan.
- Not tried: a real model (what `max` costs there), and the desktop app with this build.

prefix: +0 tokens/request (system prompt and tools unchanged); output: more thinking, so more output tokens and time where the model honours the level (not measured). Payload fingerprint f2f894e5f679 (config f7de8323bc3b, extensions 351a904dfe26, prompts 3a81c4f8a6a2, skills cbb9b55cfe0b; v2.4.0 was f0d62fefa124).

## [2.4.0] - 2026-12-27

`bash` takes an optional one-line `description`, for clients that title a tool call with it (the user's own desktop app, pixie, drives `pi --mode rpc`). The terminal looks as before. Two messages are clearer.

Added
- `extensions/bash-description.ts`: replaces the built-in `bash` (on Windows also `powershell`) with the same definition plus an optional `description`, removed again before the command runs. `shellPath` and `shellCommandPrefix` still apply. Nothing changes when bash is not available (`--tools`, `--exclude-tools`, `--no-builtin-tools`, `--no-tools`, `defaultTools`, the read-only presets) or when another extension has already replaced it. `PINEW_BASH_DESCRIPTION=off` turns it off.

Changed
- `pinew.py update`: a clone that is ahead of the newest release (a fresh clone is) now says `already at vX` instead of `moving to vX`.
- `pinew.py doctor`: the command count reads `N of pinew's N loaded`; commands from pi or your own files are counted apart.

Tests
- `tools/check.py`: new group `bash description` (10 checks; removing the guard or registering at load time makes them fail) and one check each for the two messages.
- Windows runner: three checks for the description (bash in Git Bash, the tool list, powershell).
- Windows runner (pi 1.12.0, mock gateway): 57 checks, 0 failed.
- Full gate `--release` on pi 1.5.0: 491 checks, 0 failed; full run on pi 1.8.0: 490 checks, 0 failed; on pi 1.12.0: 490 checks, 3 failed, all three the golden request checks recorded on 1.5.0 (pi 1.9.1 and later add a `model` section to the system prompt). Mock gateway.
- Not tried: a real model (whether it fills the line, and in which language), and pixie itself.

prefix: +30 tokens/request (mock estimate, chars/4, pi 1.5.0, tools bash/edit/read/write; the system prompt is unchanged); output: one short sentence more per shell command. Payload fingerprint f0d62fefa124 (config b2030d2b0f5e, extensions 7663053b1afd, prompts 3a81c4f8a6a2, skills cbb9b55cfe0b; v2.3.0 was 2dd8432f72ae).

## [2.3.0] - 2026-12-26

Native Windows. The user is moving pi from WSL back to Windows: the installer, the four launchers, the safety gate, `/undo`, `/verify`, the helper and the scripts now work there, checked on a real Windows runner with a mock model. On WSL and Linux nothing changes in daily use.

Added
- `pinew.py install --launchers` on Windows writes `pq.cmd`, `pe.cmd`, `pd.cmd`, `prv.cmd` next to `pi` (already on PATH), usable from PowerShell and cmd.
- `.github/workflows/windows.yml` + `dev/windows_check.py`: on a GitHub Windows machine, the official pi installer, a clone, install / status / compact-at / doctor, the launchers, the safety gate, `/undo`, `/verify`, the delegate helper, `/notify test`, preflight, collect-state, session-stats, `update` and `undo --all`.
- `.gitattributes`: every file is checked out with LF endings.
- `docs/WINDOWS.md`: how to move from WSL, what was and was not tried. The model settings are written by magpie itself (no key files to copy).

Changed
- Safety gate: Windows delete, disk, registry, power, process-kill and environment-dump commands are caught; pi's optional `powershell` tool goes through the gate; Git Bash drive paths (`/c/...`) and letter case are understood; a quoted path with spaces is judged whole; from the file tools `/tmp/x` means `C:\tmp\x` and asks.
- Read-only presets and plan mode refuse the `powershell` tool; `/verify` counts its use as a change.
- `pinew.py`, `preflight.py`, `collect-state.py`: run under Windows Python (UTF-8 input and output, `pi.cmd`, Git Bash found the way pi finds it, no early return from `update`).

Fixed
- `/undo`: with `core.autocrlf` on (Git for Windows default), restoring could change the line endings of a file; snapshots and restores are now byte for byte.
- `/undo`: a file another program holds open (Windows) is reported as left over instead of stopping the restore.

Tests
- `tools/check.py`: new groups `undo: line endings` and `windows: gate and launchers`.
- Windows runner (pi 1.12.0, mock gateway, Windows Server 2025, PowerShell 5.1): 54 checks, 0 failed.
- Full gate `--release` on pi 1.5.0: 479 checks, 0 failed; full run on pi 1.8.0: 478 checks, 0 failed; on pi 1.12.0: 478 checks, 3 failed, all three the byte-for-byte golden request checks recorded on 1.5.0 (pi 1.9.1 and later add a `model` section to the system prompt). Mock gateway.
- Not tried: the user's own machine, a real model, the interactive screen (keys, dialogs), whether the pop-up appears on Windows.

prefix: +0 tokens; payload fingerprint 2dd8432f72ae (config b2030d2b0f5e, extensions a2968ff9d212, prompts 3a81c4f8a6a2, skills cbb9b55cfe0b; v2.2.2 was 14bebaaf09db).

## [2.2.2] - 2026-12-25

The last wrap-up release: two small things the lesson walkthrough turned up, and the guides updated to what the user ran on his own machine.

Fixed
- `update`: contacting GitHub printed nothing, for up to 90 seconds when the network was down, and a failed fetch still ended with the usual "your configuration needs no change" as if a check had been made. The user hit this when WSL could not reach GitHub. It now says it is connecting, waits at most 60 seconds (`PINEW_FETCH_TIMEOUT`), never stops to ask for a password, and on failure says why, that nothing was checked and that nothing was changed (exit 1). A newer release that was already downloaded is still installed, with a note.
- `/todos` after a finished plan said there were no plan steps yet; it now says the list is cleared when a plan is done.

Documents
- `docs/USAGE.md`, `docs/LESSON.md`: steering, `Esc` and the walk-away run are no longer listed as untried (the user did them on 2026-12-25, FACTS N75, N76); read the "assumptions" part of a report, and watch a plan for things the task did not ask for.

Tests
- `tools/check.py`: 4 new checks (GitHub unreachable; a connection that never answers; offline with a downloaded release; `/todos` after a finished plan). All four fail on the previous code.
- Full gate `--release` on pi 1.5.0: 472 checks, 0 failed; full run on pi 1.8.0: 471 checks, 0 failed (mock gateway).

prefix: +0 tokens; payload fingerprint 14bebaaf09db (config b2030d2b0f5e, extensions 40a799898006, prompts 3a81c4f8a6a2, skills cbb9b55cfe0b; v2.2.1 was b0064c2a78a2).

## [2.2.1] - 2026-12-24

The wrap-up of the v2 line: two small repairs and the documents brought up to date with what was decided and confirmed. No new features.

Fixed
- `update`: after pulling a new release the last line still said "already the latest, nothing to do" (it comes from `install`, which `update` runs next, and only the agent folder was unchanged). It now says that the configuration needs no change and that a running pi must be restarted if the version moved. Seen in a sandbox rehearsal of v2.1.13 → v2.2.0.
- Notification: pi opened in the home folder put that folder's name, which is the user name, at the top of the pop-up. It now shows `~`.

Documents
- `docs/LESSON.md`: lessons 2 to 4 walked through against this version on the mock gateway (pi 1.8.0, n = 1 each): the on-screen texts they quote, the plan menu's three choices and its pop-up, `/undo`, redo and undo again, the walk-away command line and `pi -c` after it. Added: caches a check creates do not count as a dirty tree, how to close lesson 2 before lesson 3, and the pop-ups. The last section is about herdr only (the user tried Alma and dropped it).
- `docs/USAGE.md`, `README.md`: brought up to date (pop-up, home folder, what was cut).

Tests
- `tools/check.py`: 2 new checks (heading in the home folder; the last line of an install with nothing to change); 2 older checks follow the new wording.
- Full gate `--release` on pi 1.5.0: 468 checks, 0 failed; full run on pi 1.8.0: 467 checks, 0 failed (mock gateway).

prefix: +0 tokens; payload fingerprint b0064c2a78a2 (config b2030d2b0f5e, extensions 0bdf04a51158, prompts 3a81c4f8a6a2, skills cbb9b55cfe0b; v2.2.0 was 5f2e7d9dd321).

## [2.2.0] - 2026-12-23

A Windows pop-up when a long task ends or a dialog is waiting, so you can go do something else. It was the one item of the long-task candidates the user picked (session handoff and a background-run tool are dropped).

Added
- `extensions/notify.ts`: on Windows and WSL, a toast when a run of 60 s or more ends (done, or stopped on an error) and when a confirmation dialog has been open for 10 s. A run you stop yourself is silent. `/notify test|on|off`; `PI_NOTIFY=0` turns it off; `PI_NOTIFY_MIN_SECONDS` / `PI_NOTIFY_WAIT_SECONDS` change the times. The pop-up carries the project folder's name and fixed text, never the prompt or a command. No tool and no message, so the model request is unchanged.
- herdr's own notifications were not enough: herdr 0.9.5 does not reach the Windows desktop from WSL (read from its source, FACTS N73).

Measured
- 13 checks against the mock gateway with a stand-in `powershell.exe`, pi 1.5.0, 1.8.0, 1.9.1 and 1.10.0.
- A first version of the toast script was tried on the user's Windows (2026-12-23, n=1): both ways of naming the application showed a pop-up, and filling the XML node by node raised an error there, so the script now loads the XML from a string. The final script then showed its pop-up on the user's Windows from `/notify test` (2026-12-24, n=1).

prefix: +0 tokens; payload fingerprint 5f2e7d9dd321.

## [2.1.13] - 2026-12-22

What a long session loses at a compaction, and what `/cost` forgot about it. Found by reading pi's compaction code and docs and then watching it on the mock gateway with a logging probe (FACTS N67, N68; pi 1.5.0, 1.8.0 and 1.10.0 behave alike). The payload changes (the new `extensions/compact-note.ts`, `extensions/cost-line.ts`), so the fingerprint changes: 6a758ac4603f (config b2030d2b0f5e, extensions 3251cf9af65d, prompts 3a81c4f8a6a2, skills cbb9b55cfe0b; v2.1.12 was 2923cba98f5e). Default request prefix: +0 tokens/request (a session that has not been compacted sends exactly the same requests as v2.1.12, checked byte for byte with the new extension on and off; after a compaction the summary carries one paragraph of about 176 tokens, counted at 4 characters per token, once per request, next to a summary of thousands).

Added
- `extensions/compact-note.ts`: after a compaction the model is told where the full earlier conversation is. pi replaces old turns by a summary the model wrote, and the summary is lossy (the summarizer itself reads every tool result cut to its first 2,000 characters), but the session file keeps every entry, which the model does not know. A `context` handler appends one paragraph to the compaction-summary message of the copy that is about to be sent: the session file path, how to search it without flooding the context (`grep -n 'keyword' <file> | cut -c1-400`, never cat it) and that a file read before the summary must be read again before it is edited. Nothing is written to the session, so the summarizer of a later compaction (it gets the previous summary as input) never sees the note, there is never a second copy, and the text is identical on every request, so the cache prefix stays append-only. pi does not run any request hook for the summary request itself (FACTS N67 (3)). No session file (`pi --no-session`): nothing is added. Switch off with `PINEW_COMPACT_NOTE=off`.

Fixed
- `/cost` and the totals line of `pi -p` now include the summary call of every compaction. pi writes that call's usage on the compaction entry, not on an assistant message, and its own `/session` counts it, so after a compaction pinew's totals no longer matched `/session`. `/cost` says how many compactions it holds and what they cost (`（含 1 次压缩摘要 0.000127）`); a session that never compacted prints exactly what it printed before. The per-turn status line still shows assistant turns only.

Considered and left alone
- `extensions/budget-guard.ts` still counts assistant messages only. It is a guard against a runaway, a compaction makes at most one summary call and happens only in sessions that have already counted hundreds of thousands of tokens; a rough estimate (my arithmetic, not a measurement: input $0.3 per million, a 330k-token context) is about $0.1 per summary against the $4 / $15 limits of the `long` profile.
- A default "additional focus" for the summarizer: automatic compaction has no such setting and no request hook (FACTS N67 (3)); taking the whole summary over means calling the model ourselves and depending on pi internals, and nothing shows that today's summaries fall short.
- Re-reading the most recently touched files after a compaction: it costs thousands of tokens each time and the worth cannot be measured on a mock gateway; the note already tells the model to read a file again before editing it.
- A `/context` command: pi's footer shows the context percentage and `/session` the statistics.
- Cache-warming refreshes (pi writes them as `usage` entries) are still not in `/cost`; they only happen for a model whose models.json entry declares `promptCache`, and none of the gateway's models does (FACTS N67 (5)).

Tests
- `tools/check.py`: new group "compact note" (15 checks: one note in every request after a compaction and none before or in the summary request, the same after `--continue`, the path is the session file and the file still holds the lost tool output, system prompt and tools byte-identical in every request, `PINEW_COMPACT_NOTE=off` and byte-identical requests before the compaction with it on and off, a second compaction gives one note and the summarizer's second round gets the first summary but not the note, `--no-session`, a session path with a space, five odd paths through the text builder) and new group "cost: compaction" (3 checks: `/cost` equals `get_session_stats` after a compaction and names the compaction part, no such part before). pi 1.5.0, 1.8.0 and 1.10.0, 0 failures on each; four deliberate breakages (the hook returns nothing, the note goes to the wrong message, the file test is missing, `/cost` ignores the compaction) are caught by 5, 5, 1 and 2 checks. `World.rpc_run` runs an RPC session with a "COMPACT" action and returns the events too (`rpc_script` uses it).

## [2.1.12] - 2026-12-21

Three presets problems and a few small repairs, found by checking a review document (written by a Grok bot and handed over by the user on 12-20; every claim was reproduced or checked against the code before anything was changed; one was left alone, see below). The payload changes (`extensions/preset.ts`, the new `extensions/lib/readonly.ts`, `config/presets.json`, `prompts/review.md`), so the fingerprint changes: 2923cba98f5e (config b2030d2b0f5e, extensions c325b7e941e7, prompts 3a81c4f8a6a2, skills cbb9b55cfe0b; v2.1.11 was 394d1014c31d). Default request prefix: +0 tokens/request (a session without a preset sends the same system prompt and tool list as v2.1.11; the `review` preset's instructions are about 96 characters longer, roughly 25 tokens, counted at 4 characters per token).

Fixed
- Presets: `/new` no longer drops the active preset. pi rebuilds the extensions on `/new`, so the preset name kept in memory was lost and the new conversation silently had the default, writable tools again unless `--preset` was on the command line. Reproduced on pi 1.5.0, 1.8.0 and 1.10.0 (mock gateway, n = 1 each): `/preset explore`, one turn, `/new`, one turn sent tools bash, edit, read, write and no READ-ONLY text. The active preset (or the fact that it was cleared) is now carried across `/new` inside the process; `--continue` already restored it from the session file.
- Presets: a cleared preset stays cleared. `/preset none`, the selector's "(none)" and cycling past the last preset only reset in-memory state, so a later `--continue` found the old `preset-state` entry in the session file and brought the old instructions and tool set back. The clear is now written to the session (a `preset-state` entry with `name: null`) at the next turn, not at once: pi records its tool snapshot only at a turn, so writing the marker earlier made a resumed session half cleared. `/preset none`, `(none)`, `clear` and `off` clear (a preset with that name wins), and an unknown name lists the presets and the way to clear. Known limit: a clear with no turn after it is not in the session file, so a resume then equals the last turn (consistent, not half cleared).
- `review` preset: read-only is enforced in code, not only asked for in the prompt. New preset field `"readOnlyBash": true` (any preset can use it, also from `~/.pi/agent/presets.json` and `.pi/presets.json`): `extensions/lib/readonly.ts` refuses a bash command that could write or run something else, with a message that says what is allowed. Allowed: git status/diff/log/show/blame/rev-parse/merge-base/..., grep/rg/find/ls/tree, cat/head/tail/wc/sort/uniq/cut/diff/jq, `sed -n 'N,Mp'`, pipes and `&&`. Refused: redirects other than `2>&1` and `>/dev/null`, `$(...)` and backticks, here-documents, `git branch <name>` / stash / `--output`, `sort -o`, `find -delete`, `sed -i`, python, make, pytest and every other program. Quoted arguments are data (`grep "=>" src` and `git log -- src/code` pass; plan mode's word list blocks both and lets `cat x | bash` and `git branch newb` through, so it was not reused). It is an accident guard, not a sandbox.
- `review` preset and `/review` template no longer disagree: the preset said "never run the code", the template said "run the relevant tests if you can". In the read-only preset the model now names the tests that should be run.

Changed
- `tools/check.py`, acceptance dry-run checks: the number of batches (16) was hard-coded, but the arena leaves out dev tasks that need a program the machine lacks, so it is 14 without `make`. The expected number and the two tasks named are now taken from the same selection `acceptance.py` uses (tested with and without `make` on PATH).
- README status section and the first lines of `docs/STATE.md` cut to the current state (the version history is in this file and in `docs/FACTS.md`); STATE's "not verified" list no longer says the helper agent was never measured (FACTS I13).
- No notice is printed when `/new` keeps a preset: the footer shows `preset:<name>`, and pi fires `session_start` twice on `/new` in RPC mode (observed on pi 1.5.0: every extension's status and notices appear twice), so a notice would print twice.

Considered and left alone
- `extensions/delegate.ts` lists only `read` paths as "files the helper read" (not the paths it searched with grep/find/ls). The helper is off by default, the real-gateway numbers (FACTS I13) were measured with this wording, and the same measurement showed a sentence in a tool result is not what stops a second delegation, so the wording is not changed.

Tests
- `tools/check.py`: new group "preset state" (10 checks: `/new` keeps the preset in both start paths, a clear survives `/new`, all clear words, the unknown-name message, the clear marker and `--continue`, the footer after `/new`), new group "review guard" (9 checks: a table of 145 commands, a whole `--preset review` run, `/preset` switching, `/new`, `--continue`, a project preset with `readOnlyBash`, the text agrees), new group "plan + verify" (2 checks: with the plan reminder and a failing check at the same settle there is ONE continuation that carries both messages, 7 requests not 8; with only the plan reminder, 6 requests). Each group passes on pi 1.5.0, 1.8.0 and 1.10.0 (mock gateway); deliberately broken variants (carry ignored, no clear marker, clear words empty, handler removed, flag removed, python on the allowlist, `...event.entries` dropped from verify) are caught. `Rpc` and `World.rpc_script` gained a `session` option and scripted tool steps.

## [2.1.11] - 2026-12-20

The first real-gateway result for the helper agent (`delegate`, off by default) is recorded, and the cost estimate of `tools/delegate-check.py` is replaced by the measured cost. Tools, documentation and tests only: the payload (config, extensions, prompts, skills) is byte-identical to v2.1.10, so the default request prefix: +0 tokens/request, and nothing the model reads is different. Payload fingerprint unchanged: 394d1014c31d (config 99b0668d20e3, extensions ce615c32daf5, prompts 5a7549dc9ce4, skills cbb9b55cfe0b).

Result (pi 1.8.0, magpie/minimax-code/MiniMax-M3.1-Flash, real gateway, tool version v2.1.10, n = 3 pairs + 1 probe; FACTS I13, `docs/evidence/delegate-check-20261220.txt`): PARTIAL. The helper works as designed (8 runs, 0 failed, usage counted in pi's totals, 9 of 9 answers right, none made up). A clean follow-up costs 0.17x of reading it yourself (acceptance: 0.25x) and the main conversation carried into the follow-ups is 1.9k instead of 18.9k tokens. The first question's extra cost ($0.0020) is paid back after 7.6 follow-ups (acceptance: 7), and for a detail the first reply lacked the model delegated again in 5 of 6 cases instead of reading the file, so the 5-prompt session cost 2.75x of reading it yourself. The helper stays off by default; `delegate.ts` is unchanged.

Changed
- `tools/delegate-check.py`: the cost line is the measured one ($0.0529 and 192 s of session time for the default run; the estimate made before from lesson 8 was $0.03-0.05 and 3-6 minutes). When the model delegated again for details, the Chinese conclusion now says to ask it to read the file itself. The probe sentence no longer has a stray space after the full stop.
- `docs/USAGE.md` section 5: the real-gateway result and when `/delegate on` is worth it; the `/delegate` line now says to leave it off as a rule.
- FACTS I13 (the result), I12 points to it; HANDOFF pitfall 37 (a sentence in a tool result is not a constraint: the model ignored "read the files yourself instead of delegating again" in 5 of 6 cases).

Tests
- `tools/check.py`, group "delegate check" (22 checks): the docs and `--dry-run` checks pin the measured cost, FACTS I13 and the evidence file; the conclusion check pins the tip and the missing space.

## [2.1.10] - 2026-12-20

Two holes in the verdict of `tools/delegate-check.py`, found by rehearsing the user's own command against a scripted model whose answers belonged to another log: both arms answered every question wrongly, and the check still printed PASS and "nothing was made up". Tools, documentation and tests only: the payload (config, extensions, prompts, skills) is byte-identical to v2.1.9, so the default request prefix: +0 tokens/request, and nothing the model reads is different. Payload fingerprint unchanged: 394d1014c31d (config 99b0668d20e3, extensions ce615c32daf5, prompts 5a7549dc9ce4, skills cbb9b55cfe0b).

Fixed
- `tools/delegate-check.py`: when the arm that reads the log itself answers wrongly (the first question wrong in more than half of the rounds, or fewer than half of the detail questions right), the verdict is INCONCLUSIVE ("this run cannot tell whether the helper loses or makes up anything") instead of PASS. A PASS now says how many detail questions could be judged and in how many rounds the first question was answered right after the helper.
- `tools/delegate-check.py`: a helper-arm session whose first question (the one the helper is sent to answer) is not answered correctly, in a round where reading the log itself got it right, is now counted: FAIL when that happens in most rounds, otherwise a PARTIAL problem. Before, only the follow-up details were judged.

Tests
- `tools/check.py`, group "delegate check" (22 checks, one more): nine new synthetic verdict cases (a baseline that is wrong in some rounds only is still usable; wrong in most rounds or on every detail is INCONCLUSIVE; a lost first answer is PARTIAL, a majority of them FAIL; an "I don't know" on the first question counts as lost; wrong in both arms of a round is not blamed on the helper) and one end-to-end case (a model that answers wrongly in both arms: INCONCLUSIVE, exit 1, numbers still printed). Four deliberate breakages of the new rules were each caught; pi 1.5.0, 1.8.0 and 1.10.0.

## [2.1.9] - 2026-12-20

A real-gateway check for the helper agent (`delegate`, off by default). Tools, documentation and tests only: the payload (config, extensions, prompts, skills) is byte-identical to v2.1.8, so the default request prefix: +0 tokens/request, and nothing the model reads is different. Payload fingerprint unchanged: 394d1014c31d (config 99b0668d20e3, extensions ce615c32daf5, prompts 5a7549dc9ce4, skills cbb9b55cfe0b).

Added
- `tools/delegate-check.py`: on YOUR model and gateway, does handing a big read to the helper work as designed, and when does it pay? The same fake build log (about 47 KB, about 12k tokens, three facts that occur once) per round; one arm reads it itself, the other is told to use the helper; alternating rounds (R D, D R, R D) plus one probe where the helper is on but the model is not told to use it. Each session asks five things in one conversation (which module failed; two clean follow-ups; two details the first question never asked for). It reports per answer correct / unknown / wrong, per follow-up the cost and what the main conversation carries, whether the helper's cost is in pi's totals, and what the model did when the helper's reply lacked a detail (read the file, delegated again, answered from what it had). Verdicts follow the v1.5.0 acceptance written down before any real run (a follow-up costs at most 0.25x of reading it yourself, the extra cost of the first question is paid back within 7 follow-ups) plus: the helper ran, its usage is counted, nothing was made up. Temp folders in /tmp hold only links to your models.json / auth.json (no key is copied) and are removed afterwards; `--dry-run` sends nothing. Cost and time are an ESTIMATE from lesson 8 (about $0.03-0.05, 3-6 minutes, MiniMax); it has not been measured with this tool on the real gateway yet.
- `docs/USAGE.md` section 5: a paragraph for the new check, and the note that pi's `--tools` allowlist also blocks extension tools (`--tools read --delegate` leaves the helper out; it must be `--tools read,delegate --delegate`; `/delegate on` cannot add it either). Found while writing the check (pi 1.5.0 and 1.8.0, FACTS I11).
- FACTS I11, I12; HANDOFF pitfalls 34 and 35.

Tests
- `tools/check.py`, new group "delegate check" (19 checks): the fake log (size under the 50 KB one `read` returns, every fact exactly once, same seed same log), answer classification, event parsing (the helper's cost is read from the delegate result), the verdict rules on synthetic sessions (PASS, each PARTIAL reason, FAIL, INCONCLUSIVE, a wrong answer that reading everything also got wrong is not blamed on the helper), the Chinese conclusions, `--dry-run`, bad input, and end to end on the mock with a model that behaves, one that ignores the instruction, one whose helper call always fails, one that makes details up and one that delegates again for every missing detail; plus the tool allowlist each arm is started with, a crash inside a session (INCONCLUSIVE, not a FAIL of the helper) and the temp folders. Eight deliberate breakages of the tool were each caught. Passes on pi 1.5.0, 1.8.0 and 1.10.0.

## [2.1.8] - 2026-12-19

Fixes found by reading lessons 2 and 3 the way a first-time user would (every slip in lesson 1 was of this kind). Documentation and tests only: the payload (config, extensions, prompts, skills) is byte-identical to v2.1.7. It is a release for the same reason as v2.1.6 and v2.1.7: `update` moves only to `Release vX.Y.Z` commits, so the corrected text reaches him only inside one.

prefix: +0 tokens/request, and nothing the model reads is different. Payload fingerprint unchanged: 394d1014c31d (config 99b0668d20e3, extensions ce615c32daf5, prompts 5a7549dc9ce4, skills cbb9b55cfe0b).

Changed
- Walk-away recipe (`docs/USAGE.md`, `docs/LESSON.md` lesson 3): the task, the report and the log now live in `~/pinew-runs/`, outside the project. With `> report.md 2> run.log` the shell creates both files, empty, inside the project before pi starts, and a later `/undo` (which puts every project file back to how it was when the task started) empties them again. Reproduced in the sandbox (pi 1.5.0, mock gateway, n = 1; FACTS N63). Outside the project they are also not extra lines in `git status`.
- Lesson 3 now starts with `preflight.py --cmd '<check>' --write`. No lesson step wrote `.pi/verify.json`, and without it `--verify` under `-p` runs the whole task with `check NOT RUN` (visible only in `run.log`, afterwards). The USAGE bullet names both ways to write it.
- Lesson 2: a `git status` that is not clean now says what to do (commit or stash your own changes first, so the practice diff is only the practice).
- FACTS N63.

Tests
- `tools/check.py`, group "undo": two new checks. `/undo` empties a `report.md` / `run.log` that a shell redirect created empty in the project (the behaviour the recipe works around, so a future change to `/undo` shows up); the recipe lines in USAGE and LESSON keep task, report and log outside the project, and lesson 3 writes `.pi/verify.json` before the run (putting the old recipe back makes it fail). 391 checks (392 with `--release`), 0 failed, about 3 minutes on pi 1.5.0 with the mock gateway.

## [2.1.7] - 2026-12-19

Fixes from the user's first real lesson. Documentation and tools only: the payload (config, extensions, prompts, skills) is byte-identical to v2.1.6. It is a release because `pinew.py update` moves only to the newest `Release vX.Y.Z` commit, so a change to the lesson text reaches his machine only inside a release.

prefix: +0 tokens/request, and nothing the model reads is different. Payload fingerprint unchanged: 394d1014c31d (config 99b0668d20e3, extensions ce615c32daf5, prompts 5a7549dc9ce4, skills cbb9b55cfe0b).

Changed
- `pinew.py update` on a modified clone: it still stops and still never discards anything, but the refusal now lists the changed files, says in Chinese that nothing was touched, and prints the one `git -C <repo> checkout HEAD -- <files>` line he can paste if he does not want the changes (`.` instead of the file names when there are more than eight, or a name git quotes, or a rename). It used to say only "commit or stash them first", in English, to a user who does not type git. This happened for real: after lesson 1 he opened a plain `pi` (it has write tools; `pe` does not) inside `~/pinew` and it appended two lines to README.md (FACTS N61).
- `docs/LESSON.md`, lesson 1: `Ctrl+O` opens and folds tool output, it does not fold the cost line (he pressed it expecting the line to fold); copy the screen before `/new`, which clears it; the `preset:explore` line at the bottom tells `pe` from a plain `pi`, and lesson 1 stays in `pe` because `~/pinew` is the installation folder.

Added
- Evidence: `docs/evidence/lesson1-20261219.txt` (his lesson 1 output: pi 1.8.0, magpie/minimax-code/MiniMax-M3.1-Flash, real gateway, n = 1) and `docs/evidence/pi-1.10.0-drill-20261219.txt` (the sandbox drill on pi 1.10.0).
- FACTS N61 (the lesson 1 run) and N62 (pi 1.10.0), three rows in FRICTION.

pi 1.10.0, drilled in the sandbox (mock gateway, n = 1; nothing on the real gateway): 383 functional checks pass; only the three `golden:` checks are red, with the same request fingerprint as pi 1.9.1 (58897f5ad3fc, about +30 tokens/request: the `<model>` section pi added in 1.9.1; pinew is still +46 over v1); the herdr probe passes with and without the bridge. Nothing in pinew had to change for it. The user stays on pi 1.8.0, where every real-gateway number was measured.

Tests
- `tools/check.py`, group "installer: update via git (release markers)": three new checks. The refusal names the file, says in Chinese that nothing was touched and prints a restore line; that line, pasted as printed, leaves the clone clean; the line copes with what git prints (a stripped first line, staged and unstaged changes, a space in a name, a rename, many files, nothing parseable). Two deliberate breakages (dropping HEAD from the line; reading only two-character status codes) are each caught by two of the three. 389 checks (390 with `--release`), 0 failed, about 3 minutes on pi 1.5.0 with the mock gateway.

## [2.1.6] - 2026-12-19

The closing lesson, and the first real-gateway results written down. Documentation and tools only: the payload (config, extensions, prompts, skills) is byte-identical to v2.1.5. It is a release because `pinew.py update` moves only to the newest `Release vX.Y.Z` commit and the user never touches git by hand, so a documentation change reaches his machine only inside a release.

prefix: +0 tokens/request, and nothing the model reads is different. Payload fingerprint unchanged: 394d1014c31d (config 99b0668d20e3, extensions ce615c32daf5, prompts 5a7549dc9ce4, skills cbb9b55cfe0b).

Added
- `docs/LESSON.md` (Chinese, for the user): five hands-on lessons, "how to use pinew sensibly" as something to do rather than read. Six rules first (ask before changing, pick the preset by task size, no "done" criterion means no walking away, preflight a new project, check the report against `git diff --stat`, back out with `/undo`); then lesson 1 read-only questions with `pe`, 2 one small change on a practice branch (try the check command by hand with `/verify run`, let the model change, read the diff, `/undo`), 3 one walk-away run (`pd --verify -p`), 4 steering / plan mode / budget in a real run, 5 (optional) the same small task in Claude Code and in pi, three numbers each, to answer "which task for which tool" with data instead of opinion. It says which keys have never been pressed in a real terminal (FACTS N59, N60) and asks for a friction report after every lesson.
- `dev/herdr_e2e.py` (opt-in, not part of `check.py`): the pseudo-terminal probe behind FACTS N59 and N60. It starts pi's real TUI, pinew, herdr's own pi integration extension (third-party; not in this repo, read it first; it imports only `node:net` and `node:path`) and a fake herdr socket in throw-away directories, makes pinew's safety-gate menu appear, and checks what herdr is told (with the bridge: `blocked` while the menu is open; with `--control`: nothing). It prints the pi version and the integration version, and kills only the pi process it started. Run on pi 1.5.0, 1.8.0 and 1.9.1, with and without the bridge, mock gateway, n = 1 each: 6/6 every time.
- Evidence: `docs/evidence/live-check-20261218.txt` (the user's own first `update && live-check` on v2.1.5: pi 1.8.0, magpie/minimax-code/MiniMax-M3.1-Flash, real gateway, n = 1) and `docs/evidence/herdr-e2e-20261218.txt` (the probe's full output).

Changed
- `tools/live-check.py`: the `unattended` scenario's time and cost are now the measured ones (7 requests, 26 s, $0.0019; the model did the work although the project rule says to wait for a confirmation, so the "unattended" header was not needed and its second run was not made), and the numbers for the other three now cover six full runs (16-20 requests, $0.0030-0.0034). The prediction in FACTS N58 that such a rule would stop `-p` at the plan did not come true on this model and this toy project (n = 1); no automatic "unattended" note is added to pinew.
- Docs: `docs/USAGE.md` (the real result of `unattended`, the probe's coverage, one line on pi 1.9.x's first-run Radius intro / login dialog in a fresh agent directory, which the probe ran into and which is pi's own), FACTS N60, ROADMAP, STATE, README, `dev/README.md`.

Tests
- `tools/check.py`: `/verify run` (run the check once by hand) is now tested: `验证通过：<command>` on success, `验证没过（exit N）` plus the last output lines on failure, and no model request (group "verify" 22 -> 23); a deliberate breakage of the message is caught. The live-check dry-run test follows the new wording. 386 checks (387 with `--release`), 0 failed, about 3 minutes on pi 1.5.0 with the mock gateway; the groups verify and live check are also 0 failed on pi 1.8.0 and pi 1.9.1.
- The probe above is the only new real-terminal evidence; the real herdr program, Alma and `herdr integration install pi` itself are still untried.

## [2.1.5] - 2026-12-18

A toolbox for the first real task on a new project, and a bridge for herdr. Two things drove it. (1) The user is about to give pi its first serious task on a real project, and two things can ruin such a run before the model has done anything useful: a project rule that says "give a plan and wait for my confirmation" (with `pi -p` nobody can answer, so the run may stop at the plan), and a check command that already fails or cannot even start (a missing tool such as `uv`) on the untouched tree, which `/verify` would blame on the model. Both can be found out in advance, without a model, in about a minute: `tools/preflight.py` does that for any project. (2) He plans to use herdr (a terminal-native agent multiplexer) and its GUI client Alma as the interface for pi and Claude Code. herdr does not touch pi by default (read from its source, FACTS N59); pinew's own menus (the safety gate's "allow / deny", `/verify`'s command dialog, plan mode's choices) were invisible to it, so a pane could show "working" while pi waited for a key.

Direction, set by the user on 2026-12-17: pinew stays general. Nothing in this release is tailored to one project; the project he works on is only the real-world sample the numbers were measured on (FACTS N58). The code, the tests, USAGE and README say "a project"; only FACTS, ROADMAP and STATE name it.

prefix: +0 tokens/request (no tool, no system-prompt text and no AGENTS.md line changed; the golden request fingerprints are unchanged), and nothing the model reads is different: the new check-could-not-start path deliberately does not reach the model, and the herdr bridge only emits an event on pi's own extension bus. Payload fingerprint 556316f13eb6 -> 394d1014c31d (config 99b0668d20e3, extensions ce615c32daf5, prompts 5a7549dc9ce4, skills cbb9b55cfe0b; changed: `extensions/verify.ts`, new `extensions/herdr-blocked.ts`).

Added
- `tools/preflight.py` (standard library only; no model, no tokens, $0): run it in a project before the first real task. It reports, line by line with PASS / WARN / FAIL / INFO: where the project lives (a folder under `/mnt/<drive>` is a Windows folder seen from WSL: slow, and `uv` / `node` would build a Linux environment inside it); which `AGENTS.md` / `CLAUDE.md` files pi will read (one per directory, pi 1.8.0's order), their sizes and a rough token range; rules in those files that wait for a person (only the line number and the matched phrase are printed, never the text); the project's check command (default: the `cmd` of `.pi/verify.json`; `--cmd` names one) and a baseline run of it on the tree as it is (a progress line every 30 s; exit 126 / 127 names the missing tool). `--write`, only after a passing baseline, writes `.pi/verify.json` (timeout 3 x the baseline rounded up to a minute, between 5 and 30 minutes; 2 fix rounds; an existing file is kept) and a `.pi/` line in `.git/info/exclude`, so nothing shows up in the project's `git status`. `--no-run` only looks. Home paths are printed as `~`. The conclusion is READY, LOOKED ONLY or NOT READY (n things to fix); exit code 0 / 1 / 2.
- `extensions/herdr-blocked.ts`: inside a herdr pane (`HERDR_ENV=1` and `HERDR_PANE_ID` set) it forwards pi's own `ui_prompt_start` / `ui_prompt_end` events (pi 1.5.0 to 1.9.1 emit them around every extension dialog) as `herdr:blocked` events on pi's shared extension bus, which is what herdr's optional pi integration turns into the pane's "blocked / needs input" state. The integration is herdr's own and is not installed by pinew: the user runs `herdr integration install pi` (one file in the agent dir; `herdr integration uninstall pi` removes it). The label is `Input required (select)` and so on, never the dialog's title, because a title can hold a command line and herdr shows labels in notifications. Nested dialogs are counted, a stray end is ignored, and a failing bus never throws into pi. Outside herdr the file returns at load and does nothing; without herdr's integration the events have no listener and nothing happens.
- `tools/live-check.py`: a fourth scenario, `unattended`. The `deep` preset, a toy project whose `AGENTS.md` carries a typical "give a plan first and wait for confirmation" rule, and a `-p` run (nobody to answer): does the model stop at the plan, or do the work? Only if it stops, a second run adds the one-sentence "unattended run" header that `docs/USAGE.md` now recommends putting at the top of such tasks, and says whether that was enough. Not yet run on a real gateway; the cost is an estimate (a few cents at most), unmeasured.

Fixed
- `/verify`: a check that cannot start (exit 126 or 127: the tool is missing or not executable) is no longer handed to the model. It used to look like a test failure, so two fix rounds were spent on a problem no edit can fix and the closing report then described a check that never ran. Now it is reported as "NOT RUN" (an interface notice, or a `[verify] check NOT RUN ...` line on stderr with `-p`) with the last output lines and what to do, and the run goes on without a hand-back.
- `/verify` looked frozen on a slow check: the status line now shows the elapsed time (`verify:运行中 m:ss <cmd>`, refreshed every 10 s), and without an interface a `[verify] still running (N s): <cmd>` line is written about once a minute.

Changed
- Docs: `docs/USAGE.md` (section 0 gets a row and section 2 a subsection for the preflight; a subsection on herdr + Alma, saying what was and was not verified; a bullet on how to word a task for an unattended run when a project rule waits for confirmation; sections 5 and 7); `docs/ROADMAP.md`; `README.md`; `docs/STATE.md`; FACTS N58 (what a real project's context files and check command look like, measured in the sandbox, n = 1, not the user's machine) and N59 (herdr and Alma, the bridge design, the pseudo-terminal run and what was not tested).
- Correction: STATE and USAGE said that a certain project's smoke script had been checked on 2026-12-14 as its test command. That was wrong: the project had retired the script on 2026-12-11 and moved its gate to a test runner. What it had been checked against was not recorded, so the slip cannot be traced; the rule since is to write down the commit and the date next to every "checked". The docs now say "run `preflight.py` and use what it finds", and FACTS N58 records the correction.

Tests
- `tools/check.py`: new group "preflight" (32 checks: a passing, a failing, an unstartable (exit 127, the missing tool named, `uv` gets its install pointer) and a never-finishing check (killed at `--timeout`); which context file pi reads (an `AGENTS.md` next to a `CLAUDE.md` shim, `AGENTS.override.md`, parent directories); rules that wait for a person in Chinese and English; the `/mnt/<drive>` warning; `--write` (only after a passing baseline, idempotent, never overwrites, and the file it writes is read by `/verify`); the output carries `~` and no rule text), new group "herdr bridge" (11: a stand-in for herdr's integration listens on the bus while pi runs a safety-gate "deny", a cancelled dialog, two dialogs in one run, a `/verify` confirm dialog, outside herdr, `HERDR_ENV=1` without a pane id; plus 5 node checks of the handlers), "verify" 16 -> 22 (exit 126 / 127 in print mode and with an interface, a fix that makes the check unstartable, the heartbeat with and without an interface), "live check" 23 -> 30 (the `unattended` scenario: goes ahead / stops and needs the header / stops even with it / goes ahead with wrong code / does nothing, plus the verdict rules and the dry-run text). Four deliberate breakages of `herdr-blocked.ts` (title in the label, no herdr gate, never clearing, no nesting count) are each caught. 385 checks (386 with `--release`), 0 failed, 183 s on pi 1.5.0 with the mock gateway; the groups herdr bridge, verify, live check, preflight and plan tracking are also 0 failed on pi 1.8.0 and pi 1.9.1.
- One pseudo-terminal run, outside the gate (pi 1.5.0 in its TUI, the mock gateway, herdr's own integration extension version 9 copied unchanged, a fake herdr socket, n = 1): with the bridge the pane went idle -> working -> blocked "Input required (select)" the moment the safety gate's menu opened (5.63 s) and back to working 1.3 s later when Esc denied it; without the bridge it went idle -> working -> idle and the menu was invisible. The script as it ran and the timeline are in `docs/evidence/herdr-e2e-20261217/`. Not tested: the real herdr program, Alma, `herdr integration install pi` itself, and the real-model behaviour of the "plan first" rule and the unattended header.

## [2.1.4] - 2026-12-16

The first real-gateway results of `tools/live-check.py`, and the two small defects they showed. The user ran it four times on 2026-12-15 (pi 1.8.0, magpie/minimax-code/MiniMax-M3.1-Flash, real gateway, n = 4 complete runs; the raw output is `docs/evidence/live-check-20261215.txt`): verify 4/4 PASS, steer 4/4 PASS, plan 2 PASS and 2 PARTIAL (the model wrote `[DONE:n]` for 3 of the 4 steps, so the progress line stopped at 3/4 although the work was done and the tests passed). A full run is 16-18 requests, $0.0030-0.0033 and 25-46 s of scenario time, an order of magnitude below the "20-40 requests, a few cents, a few minutes" that v2.1.3 promised. In all four verify runs the closing report described only the last fix (`api.lock`) and never mentioned `calc.py`, the file the task was about.

prefix: +0 tokens/request in the default request (no tool, no system-prompt text and no AGENTS.md line changed; the golden request fingerprints are unchanged). What the model reads differently: plan mode's one-time "Execute the plan" message and the context added to later prompts while a plan is executing (about 35 tokens longer, once per plan), `/verify`'s hand-back after a failed check (about 25 tokens longer, only then), and the new reminder message (only when a step was left untagged). Payload fingerprint 9f6ca8e46d05 -> 556316f13eb6 (config 99b0668d20e3, extensions ef48e482e26e, prompts 5a7549dc9ce4, skills cbb9b55cfe0b; changed: `extensions/plan-mode/index.ts`, `extensions/plan-mode/utils.ts`, `extensions/verify.ts`).

Fixed
- Plan mode: a plan whose last step was done but never tagged stayed in execution mode for good (2 of the 4 real plans). The `📋 k/n` status line and the widget stayed on the old progress, and "[EXECUTING PLAN] Remaining steps: ..." was added to every later prompt until the user typed `/plan`; v2.1.3 had called this cosmetic, which was wrong. Now the execute message and that context ask for the last tag in so many words ("Tag every step, the last one too"), and when a run ends cleanly with steps untagged (`agent_before_settle`, outcome completed: the hook `/verify` uses) the model gets ONE reminder (a custom message, one more request, spent only when a tag is missing; the user sees a line saying so). If the steps are still untagged when the run ends again, the tracking is closed with a warning that names the steps and says what to type if they were not finished. Escape or an error keeps the state as it was. `[DONE: 3]` (with spaces) now counts as a tag too.
- `/verify`: the hand-back message after a failed check now ends with "Your closing report must still cover everything you changed for the original task (every file), not only this fix." (the head `[pinew verify] The check command failed (exit N): <cmd>` is unchanged).

Changed
- `tools/live-check.py`: the verify verdict is PARTIAL, with its own Chinese conclusion (read `git diff --stat`), when the closing report never mentions `calc.py`; the plan scenario prints whether a reminder was sent, whether the tracking had to be closed, and the model's last two messages when steps stay untagged; a progress line that stops with neither a reminder nor a notice is a FAIL (the safety net did not act); the "Cosmetic" wording is gone. The cost and time figures in the docstring, `--dry-run`, USAGE and STATE are the measured ones (model, pi version and n named), and the Chinese `--dry-run` line is no longer mixed with English.

Tests
- `tools/check.py`: new group "plan tracking" (9 checks; the plan-mode handlers run under node with a fake pi: wording, tolerant tag, Escape and error keep the state, one reminder that keeps what other extensions appended, tracking closed with a notice, normal completion after a reminder, per-execution flag, silence when there is nothing to say), and the "live check" group from 18 to 23 checks (the old "forgets the last tag" case now expects the reminder, 7 requests, and the closed tracking; new cases: tags after the reminder = PASS in 7 requests, a closing report without `calc.py` = PARTIAL, the measured dry-run estimate, the conclusion chosen by reason, the verdict texts). 329 checks (330 with `--release`), green on pi 1.5.0; the groups live check, plan tracking, plan and verify are also green on pi 1.8.0 and 1.9.1.
- Docs: STATE, ROADMAP, README, USAGE (sections 5 and 7), FACTS N56 (the real results and the two defects), `docs/evidence/live-check-20261215.txt`.

## [2.1.3] - 2026-12-15

Real-gateway behaviour check, and the one plan-mode fix its first run against the mock exposed. The user's three worries for long, serious work are plan mode, interjecting (steering) and the verification loop; until now all three had only been tested against the mock gateway. `tools/live-check.py` runs each of them once on his real gateway with his real model.

prefix: +0 tokens/request (extension code only; no tool, no system-prompt text and no AGENTS.md line changed; the golden request fingerprints are unchanged). Payload fingerprint 4c7014099ed8 -> 9f6ca8e46d05 (config 99b0668d20e3, extensions ed6fa2623704, prompts 5a7549dc9ce4, skills cbb9b55cfe0b; only `extensions/plan-mode/index.ts` changed).

Added
- `tools/live-check.py`: the real-gateway check, run by the user in WSL (20-40 small model requests, a few cents, a few minutes; `--dry-run` says what it would do and sends nothing). It makes a throw-away agent dir under the temp folder (symlinks to his `models.json` and `auth.json`, its own `settings.json`), installs this checkout of pinew into it with `pinew.py install` (so the real extensions, AGENTS.md and presets are what the model sees; his `~/.pi`, his sessions and his settings are not touched), and runs three scenarios, each in its own toy git project: `verify` (`pi --preset quick --verify -p` with `PINEW_VERIFY_TRUST=1`, the walk-away command of USAGE.md: the task adds a function, the project's check wants a second thing the task does not mention, so it fails once, its output goes back to the model and the model has to fix it; if the model does that thing on its own the check never fails, and a second, less discoverable variant of the rule is tried; read from the `[verify]` lines on stderr and from the files afterwards; a model that edits the check itself is a FAIL), `steer` (`pi --mode rpc`: the model follows a chain of eight files one read at a time; right after the first read a `steer` message says "stop, answer PINEAPPLE"; PASS = the answer comes back within two more reads) and `plan` (`pi --mode rpc`, `/plan <task>`: the extension must recognise the plan, the question "计划模式：下一步？" is answered with "execute" through pi's RPC dialog protocol, then the task must be done with passing tests and the progress line should reach n/n; nothing may be written while planning). Per scenario a verdict (PASS / PARTIAL / FAIL / INCONCLUSIVE) with the reason, the numbers (requests, time, cost; the header carries pi version and model, n = 1) and a Chinese conclusion; exit 0 only when all PASS, 2 when it cannot start. Keys are never printed; a dialog it does not know is refused so nothing can stall or run unasked.
- `tools/check.py`: group "live check" (18 checks): the tool against the mock with scripted "models" that behave well and badly (a verify run that passes, falls back to the second variant, never fails, never gets fixed, edits the check; a steer that is obeyed, ignored, obeyed late, or never reached because the model read nothing; a plan that is tracked to 3/3, stops at 2/3 or cannot be read), the throw-away folders (a link to `models.json`, no copy of any key, mode 0700, this checkout registered as the package), bad input, and the verdict rules on synthetic events.

Fixed
- Plan mode (`extensions/plan-mode/index.ts`) spent one model request for nothing after you chose "execute" (and after "modify the plan"): the numbered steps were also sent as a message of their own ("Plan Steps (n)"), queued as a follow-up, and that message started a model turn by itself - a request whose newest message was a bare list with no instruction - before the real "Execute the plan" message arrived. Seen on pi 1.5.0, 1.8.0 and 1.9.1 with a scripted model: 7 requests for a 3-step plan, 6 after the fix. The steps are still in the model's own plan, in the execute message and in the status line and widget.

Tests
- `tools/check.py` from 297 to 315 checks (316 with `--release`); the live check group (about 23 s) is green on pi 1.5.0, 1.8.0 and 1.9.1.
- Docs: USAGE (sections 5 and 7), STATE, README, ROADMAP, FACTS N55 (the plan-mode finding and what the mock runs showed).

## [2.1.2] - 2026-12-14

Unattended-use release. The user works by "one prompt, then read the final output" (his words, 2026-12-11), and `pi -p` has no UI: pi's `ui.notify()` is a no-op there (`noOpUIContext` in pi 1.8.0's bundle; `confirm()` answers no). So until now the outcome of `/verify` was invisible in that mode: a check that failed twice and was abandoned left nothing but the model's own closing report, which could say "done". This release makes every such outcome a line on stderr, and also ships two fixes that had been waiting on main.

prefix: +0 tokens/request (stderr output only; no tool, no system-prompt text and no AGENTS.md line changed; the golden request fingerprints are unchanged). Payload fingerprint 7fe22fa09b8b -> 4c7014099ed8 (config 99b0668d20e3, extensions f4e9788ac7a1, prompts 5a7549dc9ce4, skills cbb9b55cfe0b; only `extensions/` changed).

Added
- `[verify] ...` lines on stderr when there is no UI (`extensions/verify.ts`; with a UI the notifications are exactly as before): `on: will run ...` at the start, or `on, but ... will NOT run` when `.pi/verify.json` needs a confirmation nobody can give (set `PINEW_VERIFY_TRUST=1`); `failed (exit N), round r/n: output handed back to the model`; `passed`; `STILL FAILING (...) after n fix round(s), stopped; do not trust a "done" in the closing report` followed by the last three lines of the check's output; `check NOT RUN: ...` (no command, bad JSON, needs confirmation).
- `[cost] 14 requests, 4m12s, cache hit 93%, input 412.3k, output 9.1k, cost $0.0712` on stderr when a run without a UI is over (`extensions/cost-line.ts`, at `agent_settled`; `PINEW_COST_LINE=off` silences it). Tokens are always printed in k with one decimal so that no bare three-digit number ends up on stderr: the evaluation arena reads `50x` on stderr as a gateway error.
- `docs/USAGE.md`, section "不盯着：给一个提示，回来读结果": the two ways to hand over work (walk away with `PINEW_VERIFY_TRUST=1 pd --verify -p "$(cat task.md)"`, or stay near in the TUI), what each does at a dangerous command (refuses vs waits for a click), a task file with a "no questions" line, the stderr lines and what they mean, and how to take it back: `pi -c`, then `/undo`. Both the command shape and the undo path are tested (below). The stale "not verified" bullets (compaction, Windows `/verify`, DeepSeek) were brought up to date.
- `python3 tools/check.py --release`: the whole gate plus release bookkeeping; the CHANGELOG top entry must name this checkout's payload fingerprint (see "Corrected").
- `docs/WINDOWS.md` (written since 2.1.1): what is fixed for native Windows, what is not tested, ordered by blocking risk.

Fixed
- `/verify` on native Windows (`extensions/lib/shell.ts`, used by `extensions/verify.ts`): it ran `sh -c`, which does not exist there. It now uses the shell pi's own bash tool uses (pi's `getShellConfig()`: the user's `shellPath`, Git Bash, then bash on PATH) with the command handed over the way pi does it (argv, env or stdin transport, whichever the installed pi reports), and kills the whole process tree on a timeout (`taskkill /T /F`). Linux, macOS and WSL are unchanged (`sh -c`). Windows itself cannot be run here: the Windows branch is exercised on this machine with an injected platform and a fake shell config (check group "windows readiness", 9 checks); a real native-Windows run is still outstanding.
- Installer (`tools/pinew.py`, attachment mode `update --from <file>`): a refused archive (unsafe path, no pinew folder inside, not a pinew repository, not an archive) left an empty `pinew-incoming-*` folder in the temp directory; the sandbox had collected 55 of them. Every refusal now removes it.

Corrected
- The payload fingerprint recorded for 2.1.0 and 2.1.1 (86f2a88a2e4d) was computed before the last edit of `config/` and never recomputed; both tagged commits give 7fe22fa09b8b (config 99b0668d20e3; extensions, prompts and skills as recorded). No evaluation row carries either value (the last arena runs were on 2482c01d0831), so no evidence is affected. `check.py --release` now makes the entry and the computed value agree before a release commit.

Tests
- `tools/check.py` from 288 to 297 checks (298 with `--release`), all green on pi 1.5.0 (145 s); the groups touched also on pi 1.8.0 and 1.9.1. New: group "verify" 5 (print mode: not trusted -> NOT RUN at the start and at the end; passing check; a check that never passes -> failed 1/2, 2/2, STILL FAILING with the last output lines; read-only message; no flag -> no line), group "cost" 2 (the stderr line equals pi's own usage numbers; `PINEW_COST_LINE=off`), group "undo" 1 (a `pi -p` run with its session kept is undone from a resumed session: `pi --continue`, `/undo`), group "installer: launchers" 1 (the documented shape `PINEW_VERIFY_TRUST=1 pd --verify -p "<multi-line Chinese task>"` end to end: deep preset, check run, failure handed back, stderr lines, stdout is exactly the closing report, session saved).
- Docs: STATE, README, ROADMAP, FACTS N50-N53 (N53 = what was measured about unattended runs), evidence `docs/evidence/compact-at-20261214.txt`.

## [2.1.1] - 2026-12-13

Tooling patch for v2.1.0: the check that lets the user verify compaction on his own gateway before he turns `compact-at` on, and one sentence in `status`. Nothing that reaches the model changed.

prefix: +0 tokens/request (tools and docs only; `extensions/`, `config/`, `prompts/`, `skills/` untouched, payload fingerprint still 86f2a88a2e4d [corrected in 2.1.2: the tagged commit gives 7fe22fa09b8b]).

Added
- `tools/compact-check.py`: a real-gateway check for automatic compaction (FACTS N48), run by the user in WSL (about 120k input tokens, a few cents, a few minutes). It makes a throw-away agent dir under the temp folder (symlinks to the user's `models.json` and `auth.json`, so no key is ever copied or printed; its own `settings.json` with `compaction.modelOverrides["provider/model"] = {reserveTokens: window - 20000, keepRecentTokens: 3000}`), writes four 32 KB files that each start with a code word, and runs `pi -p ... --mode json --no-session --tools read` with no extensions, skills or context files, asking the model to read them one at a time and finally list the four words. pi has to compact once or twice on the way; the verdict is read from pi's own events: PASS (compacted without error, the task finished, all words back in order), PARTIAL (a word is missing from the final answer), FAIL (a compaction error, the run failed, or the prompt went well past the trigger without a compaction), INCONCLUSIVE (the prompt never reached the trigger, or the gateway reports no token usage). It prints the model, the window and the pi version, the tokens before and after each compaction and an estimate of the summary request's price, and a Chinese conclusion that says whether to turn `compact-at 350k` on. Exit code 0 = PASS, 1 = anything else, 2 = could not start. `--dry-run` sends nothing. The user's `~/.pi`, sessions and settings are not touched.

Changed
- `tools/pinew.py status`: when the install record is older than the repository (an `update` that only changed files pi loads from the repository, such as `extensions/`, leaves the record at the old version), the conclusion now says so ("what was installed into the agent directory has not changed since vX; pi loads the extensions from the repository, now vY"). Before, `status` after a rehearsed update from 94a6732 to v2.1.0 said "pinew v2.0.2 installed", which could be read as a failed update.
- Tests: `tools/check.py` from 268 to 277 checks: a new group "compact check" (7: `--dry-run` sends nothing; against the mock a PASS run and a PARTIAL run; what the throw-away folder holds, with a fake `sk-selftest` key proving no copy of a key; the verdict rules on synthetic events, including a compaction error, no compaction past the trigger, and a gateway that reports no usage; undeclared model, too small a window, missing `models.json` and a pi that cannot be run all end in exit 2 with a reason; `redact()`), and two in "installer: status" (the conclusion is plain right after an install, and explains itself when the record is older). The group passes on pi 1.5.0, 1.8.0 and 1.9.1.
- Docs: STATE, README, ROADMAP, `docs/USAGE.md` (section 4: verify first, then turn compaction on), FACTS N48 (the real-gateway check exists now; the unverified list is what it measures).

## [2.1.0] - 2026-12-13

Long-task release. The user's real heavy use is in Claude Code, not in pi (FACTS N46: 612 runs, 12,343 calls, 2026-09-28 to 2026-12-10): 22.1% of those runs would have passed pinew's old soft budget limit (30 calls) and 10.5% (64 of 612) its hard limit (60 calls), 16.5% of the calls carried a prompt of 350k tokens or more, and he sent about 216 steering messages in the middle of runs. The old budget guard would have nudged one such run in five to "stop exploring" and cut one in ten in half, and pi's own compaction trigger for his 1M-window models (about 1,032,192 tokens) never fires. This version fixes both, without touching what short tasks feel like.

prefix: +0 tokens/request (no tool, no system-prompt text and no AGENTS.md line changed; the golden request fingerprints are unchanged). Payload fingerprint 2482c01d0831 -> 86f2a88a2e4d (config 679887fce788, extensions 53fe9ff3dfc9, prompts 5a7549dc9ce4, skills cbb9b55cfe0b; prompts and skills untouched). [Corrected in 2.1.2: the tagged commit gives 7fe22fa09b8b with config 99b0668d20e3; the config part had been computed before the last edit of `config/`.]

Added
- Budget profiles (`extensions/budget-guard.ts`, `config/budget.json`). `tight` is the old behaviour unchanged (reminder at 30 calls / 40k output tokens / $1 saying "wrap up", stop at 60 / 80k / $3) and is what the `quick` preset uses; `long` is the new default for everything else (check-in at 150 calls / 200k / $4 saying "check progress: if you are repeating yourself or stuck, stop and report, otherwise carry on"; stop at 400 / 800k / $15). Numbers can be overridden field by field in `~/.pi/agent/budget.json` and `<project>/.pi/budget.json` (`null` = no limit; a bad value is reported on stderr and ignored); new profiles inherit from `long`. `PI_BUDGET_PROFILE`, `PI_BUDGET_GUARD=off` and the new `/budget` command (show the profile and what this run has used, `tight|long|<name>` to switch, `off|on|reset`). A preset can carry `"budget": "<profile>"` (`preset.ts` announces the active preset on `pi.events` as `pinew:preset`). A steering message typed during a run and an automatic compaction in the middle of a run both leave the run's tally alone. The stderr prefixes `[budget-guard] soft limit` and `stopped` are unchanged (the arena counts them).
- `python3 tools/pinew.py compact-at 350k|off|show [--dry-run]`: opt-in, per model. Writes `compaction.modelOverrides["provider/model"].reserveTokens = contextWindow - 350000` into `~/.pi/agent/settings.json` for every model declared in `models.json` whose window is large enough for it to matter (only ids and windows are read; keys never printed), keeps a value the user set himself, records what it wrote in `.pinew/compact.json` (outside the install transactions, so an `undo` of an install cannot orphan it), saves the settings it replaced under `.pinew/backups/`, and reads the file back. `off` removes exactly what was written (a value changed since is kept). Sizes under 100k are refused. `status` hints at it. Measured (FACTS N48): with a 1M window pi compacts once in the middle of a run when the prompt passes the threshold and the run carries on; without the override a 136k-token run never compacts. pi 1.5.0, 1.8.0 and 1.9.1.
- `docs/USAGE.md`: the user's manual (which launcher for which job, steering / follow-up / abort keys including the WSL and Windows variants, how to hand over a long task, `/verify`, budgets, compaction, what is not verified yet).
- `tools/cc-stats.py` (read-only, numbers only): summarises Claude Code transcripts (runs by size, steering, compactions, per-model and per-month tables). Found by reading the user's own output: steering is recorded as `queue-operation enqueue` -> `attachment queued_command` -> `queue-operation remove` (FACTS N47). `tools/session-stats.py`: the same for pi sessions (FACTS N45). `tools/pi-roundtrip.mjs`: runs pi's own edit/write tools on awkward files and reports what happened to the bytes (FACTS N43, N44).
- Tests: `tools/check.py` from 212 to 268 checks (new groups "session stats", "cc stats" with a real Claude Code transcript and a real steering message, "budget guard" with steering over RPC, "compaction" with real pi runs on the mock, plus edit-fidelity and p05 count pins). The compaction and budget groups also pass on pi 1.8.0 and 1.9.1.

Changed
- `config/presets.json`: `quick` gets `"budget": "tight"`. `docs/baseline/intentional-changes.txt` lists `budget-guard.ts`, `preset.ts` and `presets.json` as intended changes against the v1 baseline.
- `experimental/edit-fidelity.ts` (not installed) no longer blocks edits to files with mixed line endings by default: pi 1.5.1 fixed that rewriting (FACTS N44). `tools/upgrade-drill.py` no longer calls pi 1.9.1 "do not upgrade" because the delegate check also compared the prefix with the golden file (that is now a separate check named `golden:`).
- Docs: `docs/FACTS.md` N40-N49 (p05 recomputation, pi 1.9.x drills, the user's real pi and Claude Code usage, steering records, compaction, budget profiles), evidence under `docs/evidence/`, ROADMAP (v4 "long tasks" re-opened in part; v2.2 plan), STATE, HANDOFF, README.

## [2.0.3] - 2026-12-10

Acceptance tooling patch, from the one run of the pi 1.8.0 re-validation (acc4) that sat still for 816 s and could not be explained afterwards (FACTS N38): its row had no event stream, and its wall time (869.9 s) was shorter than the harness limit (900 s) with no second clock to say why. From this version on a row keeps what is needed to say what a stalled or timed-out run was waiting for. Nothing that reaches the model changes.

prefix: +0 tokens/request (tools, bench and docs only; `extensions/`, `config/`, `prompts/`, `skills/` untouched, payload fingerprint still 2482c01d0831; overlay digest unchanged).

Added
- Result rows (`bench/arena/arena_core.py`, `arena_parse.py`) carry four new fields. `timeout_s`: the limit the run was started with. `wall_mono_s`: the run's wall time on the monotonic clock (the clock `proc.wait(timeout)` counts on), next to `wall_s` on the wall clock. `last_event_s`: when the last event of any kind arrived. `stall`: written when the run timed out or ended 60 s or more after its last event; it holds the silence, the tool calls that started and never ended (tool, first 100 characters of the command or path, start time), whether a model answer was still open and since when, how many streaming deltas came after the last other event, and the last 8 events (arrival time, type, tool or role). Home directories in a command are written as `~` and anything that looks like a key or token is hidden, because rows are committed. Only pi rows get `last_event_s` and `stall`; Claude Code rows get `timeout_s` and `wall_mono_s`.
- `tools/acceptance-summary.py`, for reading only (no ratio and no verdict changes):
  - a "stalls" block, printed only when a run sat still: the silence, what never ended and the last events. A stall (no event for 60 s) is told apart from a runaway (timed out while events were still flowing), and the "timed-out runs" line says which each one was.
  - rows from before this version have no event times. They are called "probably stalled" only when 300 s or more of the run were neither start-up, model nor tools: the other 247 runs of the five stored rounds never idled for more than 153 s, and the acc4 run that idled for 816 s is the one that gets the label.
  - the "what ran" block prints, per arm, the shape of the first request's cache read (A: a multiple of 64 tokens, B: not; FACTS N39), warns when the arms' shares of B differ by 50 points or more (of the five stored rounds only the 12-06 replication does: plain pi all A, pinew all B), and names the shape next to each size in the first-request size warning.
- Tests: the arena selftest goes from 407 to 419 checks (a timed-out pi run records the limit, both clocks and the `bash` call that never ended; a normal run records no stall); `tools/check.py` from 195 to 212 (a new group "stall diagnostics" for the parser's tail, `arg_head` and `stall_record`; the summary on synthetic stalled rows, on the five stored rounds and on the real acc4 stall). The count includes the two hygiene checks added after the acc4 record: no home directory path in any text or `.gz` file under version control, and a planted path is found.
- Docs: `docs/FACTS.md` N37-N39, `docs/ACCEPTANCE.md` section 4e (the pi 1.8.0 re-validation: no judged metric worse, 23/24 against 23/24, verdict "再看看" because only the total prompt could not be judged) and the acc4 evidence (`docs/evidence/acceptance-20261209-pi180-acc4/`).

Fixed
- Docs: N24, N28, N38 and two lines of `docs/ACCEPTANCE.md` spoke of a "fidelity gate" that had never fired in pinew rows. pinew has no fidelity gate (`experimental/edit-fidelity.ts` is not part of the payload).
- A home directory path that had slipped into `docs/FACTS.md` (M1), two archive logs and a lab README was removed.

Known gaps (documented, not fixed here)
- What the 816 s stall waited for is still unknown (its row has no events); the next stall will say what was open.
- The 870 s wall time against the 900 s limit is unexplained (a step of the wall clock is the guess, unverified); rows from this version carry both clocks.
- The two cache shapes of the first request and their link to decode speed are a hypothesis (FACTS N39); the routing experiment that would decide it is not built.
- `RM_RECURSIVE` in `extensions/safety-gate.ts` is quadratic for one huge alphabetic token after `rm -` (3.5 s at 50,000 letters). That input is unrealistic and the payload stays untouched in this release.

## [2.0.2] - 2026-12-08

Acceptance tooling patch, found on the day the first real pi upgrade (1.5.0 to 1.8.0) happened: the speed probe named the pi version that `arena.py setup` had recorded, not the one that runs, and the acceptance script never refreshed that record. Nothing that reaches the model changes.

prefix: +0 tokens/request (tools, bench and docs only; `extensions/`, `config/`, `prompts/`, `skills/` untouched, payload fingerprint still 2482c01d0831; overlay digest unchanged).

Fixed
- `arena.py speedprobe` took the pi version for its header from `configs/setup.json` (what `setup` saw when it ran), so after an upgrade it would have labelled 1.8.0 numbers "pi 1.5.0". It now runs `pi --version` itself, prints `WARNING: pi is X now, setup recorded Y` when they differ, puts X in the header and keeps it in every row (`pi_version`). Rows of a normal `arena.py run` were not affected: they already asked the binary (`agent_version`).
- `tools/acceptance.py` skipped `arena.py setup` whenever setup.json already named the model, so the recorded pi version went stale after an upgrade (every batch of a round would have printed the same warning). It now also compares the recorded version with `pi --version` of the recorded binary and runs `arena.py setup` again (free, a few seconds, asks no model) when they differ, when that binary does not run, or when no version was recorded; the plan of `--dry-run` says so.
- Tests: the arena selftest has 407 checks (one new in "speed probe": stale note, header, rows, warning); `tools/check.py` goes from 193 to 195 (a setup redone after an upgrade, a pi that does not run, no version note, a different model; `pi_version_of` on real scripts).

## [2.0.1] - 2026-12-08

Acceptance tooling patch. v2.0.0 left two questions open about what was actually running in a round (the overlay digest does not cover the payload folders, and the size of the first request moved without a known cause) and wrote a decode-speed premise check into the rules without a tool to run it. This release adds the missing records and the tool. Nothing that reaches the model changes.

prefix: +0 tokens/request (tooling and docs only; `extensions/`, `config/`, `prompts/`, `skills/` are byte-identical to 2.0.0, 1.5.4 and 1.5.1, payload fingerprint 2482c01d0831; `package.json` changes only the version; golden request fingerprint unchanged). The overlay folder is untouched too, so `pi_overlay_sha` is still 6e54413587d8 for this repo path and new rounds stay comparable with the four stored ones (2.0.0 expected this digest to change; it does not, because the fingerprint is kept in the rows, not in the overlay). The first acceptance run after updating repeats the free arena selftest once (about 3-4 minutes, no tokens), because its "passed" marker is now tied to the arena code.

Added
- Payload fingerprint (`bench/arena/arena_core.py`, `payload_parts` and `payload_sha`): per folder a 12-hex sha256 over relative paths and bytes (skipping `__pycache__`, `node_modules`, `.git`, `.cache`, `.DS_Store`, `*.pyc`), combined into one 12-hex value; it does not depend on where the repo lives or on the order the folders are given. `arena.py run --payload-dir DIR` (repeatable; `acceptance.py` passes the four payload folders itself) recomputes it at the start of every run and stores `variant.payload_sha` and `variant.payload_parts` in the row. `python3 tools/arena-candidate.py --fingerprint` prints it: 2482c01d0831 (config 6f126a48ddd2, extensions db127cb8fa54, prompts 5a7549dc9ce4, skills cbb9b55cfe0b) for every release from 1.5.1 to this one. `--resume` refuses (exit 2) when rows already under the label carry a different fingerprint ("One label holds one payload"); `--force` overrides.
- Every pi row now keeps `system_sections` (characters per section of the system prompt as pi reports it; pinew adds `project_context`) and `first_user_chars` (length of the first user message), so a change in first-request size can be traced to a section.
- `tools/acceptance-summary.py`: a "what ran" block. It prints the payload fingerprint, the system prompt layout per arm and "pinew minus plain pi" in characters, and warns when pooled rows disagree (different fingerprints, different section sizes, different first-user lengths, or a first-request spread of more than 8 tokens within one arm and task). Rows from before this version carry none of these fields; the block says so instead of guessing.
- Decode-speed probe, the premise check of the third supplement (`docs/ACCEPTANCE.md` section 3): `python3 tools/acceptance.py --probe [--probe-pairs N]` (`arena.py speedprobe`, `bench/arena/arena_speed.py`). Plain pi and pinew alternate, 4 pairs by default, on one request that needs about 3,000 output tokens and no tool. It prints the table of pairs, the decode speed per arm (output tokens per LLM second over runs with at least 2,000 output tokens), the first-request sizes, the system prompt layout and the fingerprint, and ends in OK or WARNING (arm medians 1.5x or more apart, the same line as the summary block). Estimated 4-10 minutes and about $0.02; not run on the real gateway yet. It skips the free selftest.
- The selftest "passed" marker (`bench/arena/configs/.acceptance-selftest-ok`) now holds a digest of the arena code; a marker without one, or with an old one, counts as stale and the selftest runs again.
- `tools/arena-candidate.py`: `--fingerprint`; unknown options are refused (before this, an option it did not know was taken as the output folder and created a folder named after it); it refuses to rebuild into a folder that holds anything besides its own two files.
- Tests: the arena selftest now has 406 checks (two new groups, "payload fingerprint" and "speed probe"; pi 1.5.0, mock gateway); `tools/check.py` goes from 170 to 193 checks (payload fingerprint, speed probe, and the new summary block on synthetic rows and on the four stored rounds).
- `docs/FACTS.md` N33-N34, `docs/ACCEPTANCE.md` third supplement, `docs/HANDOFF.md` pitfall 29, `docs/ROADMAP.md`, `bench/arena/README.md`.

Findings (recomputed from the four stored rounds, pi 1.5.0, MiniMax-M3.1-Flash, real gateway)
- The size of the first request is not a constant for one task and arm: 8 of the 16 task-by-arm cells moved between rounds, in steps of 13-16 tokens in both arms (plain +1 on p05), and in the first round it flipped between consecutive runs (pinew p06, 2,053 then 2,040, four minutes apart). The replication's +67 on pinew p05 (2,056 to 2,123; plain +1) is bigger than any such step and is still unexplained (FACTS N33).
- pi 1.5.0 does not write into a package folder it loads by path, so the fingerprint cannot drift because of pi's own runs (FACTS N34).

Known gaps (documented, not fixed here)
- The cause of the +67 first-request step and of the slow plain-pi arm in the replication is still unknown; rows from this version on hold what is needed to find the section that moved, and the probe is the cheap check for a speed asymmetry.
- Whether AGENTS.md causes the p05 runaways is still open.

## [2.0.0] - 2026-12-07

The v2.0 acceptance is closed: passed, with notes. The targeted p05 replication (2026-12-06, pi 1.5.0, `minimax-code/MiniMax-M3.1-Flash`, real gateway, 16 pairs = 32 runs, alternating run by run, 4 h 38 min, $0.87) did not confirm that pinew runs away more often than plain pi: runs with 40,000 or more output tokens, or a timeout, were 11 of 16 for plain pi and 6 of 16 for pinew (D = pinew minus plain = -5). The rule written before the first run (`docs/ACCEPTANCE.md` section 3, second supplement) needs D >= 3 and at least 4 pinew spirals for "confirmed", so it reads "not confirmed" and v2.0.0 is released. The release is weak evidence, not a clean bill of health:

- The control arm was abnormal in that window. Plain pi ran away 11 times in 16 against 1 in 12 in the three earlier rounds (Fisher p = 0.002); pinew was steady (6/16 against 3/9, p = 1.0). Plain pi decoded at a median of 45 output tokens per LLM second (range 28-61), pinew at 109 (58-130), and pinew was faster in 16 of 16 pairs (ratio 1.32-4.43, median 2.31) although the two runs of a pair started 3-9 s apart (sign test p = 3.1e-5). So something specific to one arm was slow; what, is not known (`docs/FACTS.md` N29-N30). Plain pi also had cache cliffs in 8 of 16 runs (pinew 0 of 16; 43.0 against 9.4 s per request), one ECONNRESET and one HTTP 500. All 11 plain timeouts had run the tests (19 tests, 0 failed) and then kept going; the arena records a timeout as a failure.
- "Not confirmed" is not "ruled out". With plain pi at a normal 8 % the same 6 pinew runaways would have read "confirmed" (a counterfactual, not a result).
- pinew's own p05 rate is about one in three: 9 of 25 runs over all rounds (Wilson 95 % interval 20-55 %), plain pi 12 of 28 (27-61 %), Fisher p = 0.78; against plain pi's earlier 1 of 12 it is p = 0.12 (post hoc). All 25 pinew p05 runs passed. The budget guard cut 4 of this round's pinew runs at 81-87k output tokens (630-813 s, $0.065-0.074) and 2 more runaways ended by themselves. The 63 pinew and 84 plain runs on the other tasks (earlier rounds) had none (largest 26,890 and 34,539 output tokens).
- The daily feel does not change: this release carries the same payload as v1.5.1.

prefix: +0 tokens/request (tooling and docs only; `extensions/`, `config/`, `prompts/`, `skills/` are byte-identical to 1.5.4 and to 1.5.1, `package.json` changes only the version; golden request fingerprint unchanged).

Added
- `tools/acceptance-summary.py`: a "decode speed per arm" block (output tokens per LLM second over the runs with at least 2,000 output tokens, median and range per arm) with a WARNING when the medians differ by 1.5x or more. On the four stored rounds: 131 vs 83 (warning, plain pi 1.6x), 140 vs 107, 133 vs 139, 45 vs 109 (warning, pinew 2.4x). Pi 1.5.0, MiniMax-M3.1-Flash, real gateway.
- `tools/acceptance.py`: a replication now also stops once "confirmed" is out of reach (`can_still_confirm`, `replication_verdict`, `replication_status`, `spiral_tally`); the 10,914 reachable prefixes were checked exhaustively against the full rule, 0 mismatches. It was written after 17 of the 32 runs had been seen and the real run did not use it; on the real data it would have stopped after run 25 and saved about 57 minutes. `--dry-run` now states the measured time and cost (a plain-pi runaway runs to the 15-minute timeout, only pinew's is cut by the guard), where the first estimate (45-90 min, $0.3-0.6) was wrong by a factor of three to six in time.
- `docs/evidence/acceptance-20261206-replication/` (the 32 result rows and the arena report, home path scrubbed), `docs/FACTS.md` N27-N32, `docs/ACCEPTANCE.md` section 4d, the continuation of the second supplement, a third supplement (a premise check for future replications and re-validations: a decode-speed WARNING, or 6 or more plain-pi runaways in 16, makes the round void, not "not confirmed"; no threshold changes) and a closing section 5, `docs/HANDOFF.md` pitfalls 28-30, `docs/ROADMAP.md` (v2.0.0 done; v2.0.x tooling patch and v2.1 p05 mitigation as next candidates).
- `tools/check.py`: 6 more checks (170 in total): the best-case stop (exhaustive), replayed interruptions, the stored real replication read back as plain pi 11 runaways, pinew 6, "not confirmed", and the decode-speed block on the four real rounds and on synthetic rows.

Known gaps (documented, not fixed here)
- The overlay digest (`pi_overlay_sha`, 6e54413587d8 in all four rounds) covers only the overlay folder (`settings.json` and `AGENTS.md`), not the `extensions/`, `prompts/` and `skills/` that pi loads by path, so "same digest" does not prove "same payload". It also includes the absolute repo path written in `settings.json`, so it changes with the path (rebuilt on 2026-12-07 with the user's repo path and this release's `config/`, it comes out as 6e54413587d8 again). A payload fingerprint, over content only, is planned for v2.0.x; it will change the overlay digest, which will then not be comparable with 6e54413587d8.
- pinew's first request was 387 tokens larger than plain pi's in this round (2,123 against 1,736 prompt tokens, p05) and 321 larger before (2,056 against 1,735); the cause is not found.
- Whether AGENTS.md causes the p05 runaways is still open (not confirmed is not excluded), and so is why plain pi was slow in the replication window.

## [1.5.4] - 2026-12-06

The second interleaved round (2026-12-05, flipped order, pi 1.5.0, `minimax-code/MiniMax-M3.1-Flash`, 48 runs, real gateway) pooled with the first (96 runs) still reads "keep looking", and by the rule written before that round (`docs/ACCEPTANCE.md` section 3, first supplement) the result is a bias, not a tie: cost 1.29, wall 1.33, uncached input 1.21, total input 1.34, output 1.30 (calls 1.12 is OK; no metric is WORSE; pass 45/48 vs 42/48). All of it comes from one task, p05: pinew ran away three times in a row (80k+ output tokens, cut by the budget guard, still passing), plain pi once in the first round (timeout, failing). The cause is not established (`docs/FACTS.md` N19-N26). This release stores the evidence and adds the targeted replication that the second supplement prescribes; it does not release v2.0.0.

prefix: +0 tokens/request (tooling and docs only; `extensions/`, `config/`, `prompts/`, `skills/` are byte-identical to 1.5.3 and to 1.5.1, `package.json` changes only the version; golden request fingerprint unchanged).

Added
- `tools/acceptance.py --tasks p05 --pairs 16` (with `--tag rep1`): the targeted replication. Up to 16 pairs, each one run of plain pi and one of pinew, alternating run by run (the order flips on every pair), one repetition per batch so every run keeps its event log. It counts spirals (a run with 40,000 or more output tokens, or a timed-out one) and stops by the rule written down before the first run (`docs/ACCEPTANCE.md` section 3, second supplement): at once when pinew has 4 more spirals than plain pi, after the last pair when it has at least 3 more and at least 4 in all. `rule_odds()` gives the exact false-alarm and detection chances quoted in the doc (4.1 % at 10 % / 10 %, 73 % at 8 % / 33 %). Resumable like the other designs; a restart after the rule has decided runs nothing new.
- `docs/evidence/acceptance-20261205-flipped/` (the 48 result rows and the arena report, home path scrubbed), `docs/FACTS.md` N19-N26 (every number re-checked against the raw rows and the event log), `docs/ACCEPTANCE.md` second supplement and 4c, `docs/HANDOFF.md` pitfalls 26-27.
- `tools/check.py`: 10 more checks (164 in total): the replication plan and its refusals, the rule on eight cases, spiral counting and pairing, `rule_odds` against exact enumeration, the whole replication loop against a scripted arena (stops after 4 pairs, runs all pairs when nothing spirals, confirms at the end with 3 more and 4 in all), the third real result alone and pooled, and the cut-off request.

Fixed
- `tools/acceptance-summary.py`: a request that the budget guard (or a timeout) cut off has no usage numbers (`usage_missing`, an all-zero last entry in `series`), and the arena's cliff finder read it as a full cache loss; the second round showed three runs with an 84,000-88,000 token "cliff" that nothing measured. The summary now counts neither that cliff nor that request (pooled cliff runs 4 -> 1). The arena's own `find_cliffs` is unchanged: it is part of the evidence.

## [1.5.3] - 2026-12-05

The first interleaved acceptance (2026-12-04, pi 1.5.0, `minimax-code/MiniMax-M3.1-Flash`, 48 runs, real gateway) judged "keep looking": no metric is worse, only wall time is undecided (ratio 1.17, 90 % interval 0.90-1.48; two heavy-tailed runs, `docs/FACTS.md` N14 and N18). This release stores that evidence and prepares the second round.

prefix: +0 tokens/request (tooling and docs only; `extensions/`, `config/`, `prompts/`, `skills/` are byte-identical to 1.5.2, `package.json` changes only the version; golden request fingerprint unchanged).

Added
- `tools/acceptance.py --flip`: the opposite order for every task, for a second interleaved round (`--tag acc3 --flip`); the labels stay unique per tag.
- `tools/acceptance-summary.py`: several packs can be pooled (`--pack A B`, `--rows` still works and can be combined); it warns when pooled rows differ in pi version or model label; it prints pinew's local overhead (start-up per run, time outside start-up, model and tools) and a robustness block (each judged ratio with one task left out, and without timed-out runs) next to the verdict. Both blocks are for reading, not for judging.
- `docs/evidence/acceptance-20261204-interleaved/` (the 48 result rows and the arena report, home path scrubbed), `docs/FACTS.md` N12-N18, `docs/ACCEPTANCE.md` section 3 supplement (how to close after the second round, written before its data exists), 4b (second result), 5 and 6.
- `tools/check.py`: more checks (the total is in the line below): the flipped plan, the summary tool on the second real result, one round alone, pooled rounds and mixed models.

Fixed
- `tools/acceptance-summary.py`: the drift check (two plain-pi batches of one task) is skipped when only one plain-pi batch exists per task; one interleaved round has no second batch to compare, and it used to print a meaningless "below both".

## [1.5.2] - 2026-12-04

The first v2.0 acceptance (2026-12-02, pi 1.5.0, MiniMax-M3.1-Flash, 72 runs on the real gateway) could not tell whether pinew is worse than plain pi: its batch fell into a slow, cache-hostile stretch of the gateway (`docs/FACTS.md` section N, `docs/ACCEPTANCE.md`). This release makes the next one answer.

prefix: +0 tokens/request (tooling and docs only; golden request fingerprint unchanged on pi 1.5.0, 1.7.0 and 1.8.0).

Added
- `tools/acceptance-summary.py`: reads the arena's result rows (labels under `bench/arena/runs`, a pack `.txt`, or raw `.jsonl[.gz]` rows) and reports, per metric, the geometric-mean ratio pinew / plain pi with a 90 % bootstrap interval, judged against the arena's tie bands (OK / UNSURE / WORSE; rules written down before the run in `docs/ACCEPTANCE.md`), cache health (cliffs, cold starts), a drift check when two plain-pi batches exist, and a verdict line (通过 / 再看看 / 不通过).
- `tools/acceptance.py` runs the arms side by side by default: for each dev task 3 runs plain pi then 3 runs pinew (order flips every second task), 16 batches `acc2-<task>-base|pinew`, 48 runs, about 1-1.5 h and $0.4. `--sequential` keeps the first design (72 runs); `--tag` names a new experiment. At the end it prints the verdict and packs only the new labels.
- `docs/ACCEPTANCE.md` (procedure, decision rules, the first result), `docs/FACTS.md` section N, `docs/evidence/acceptance-20261202-seq/` (the 72 result rows and the arena's report, home path scrubbed).
- `tools/check.py`: 6 more checks (149 in total): both acceptance plans, the summary tool on the real first-run data and on synthetic good / bad / empty inputs, and the update that must not stop at untracked files.

Fixed
- `tools/pinew.py`: in git mode `update` and `status` counted untracked files as "uncommitted changes", so the arena's own output (`bench/arena/arena-results-*.txt`, `bench/arena/day1/`, `bench/arena/suite/`) made the updater refuse. They now look at tracked files only (`git status --porcelain --untracked-files=no`); `.gitignore` also covers that output. A repo still on v1.5.1 has the strict check in its own updater, so its first hop to this version is `git pull --ff-only origin main`.
- `tools/check.py`: the `acceptance.py --dry-run` check read the ambient `PI_CODING_AGENT_DIR` instead of its fake HOME, so it failed on any machine that exports it (the dev sandbox does) and passed only by accident elsewhere.

Verified (sandbox, mock gateway, not the real gateway)
- `tools/upgrade-drill.py 1.7.0 1.8.0`: 143/143 on both, golden request fingerprint unchanged. pi 1.8.0 is the latest on npm (2026-12-04); nothing was changed on the user's machine.

## [1.5.1] - 2026-11-27

Tooling for the v2.0 acceptance run (the arena's dev tasks on the real gateway).

Added
- `tools/acceptance.py`: `--dry-run` prints the plan; without it, it runs `arena.py setup` (model read from your pi `settings.json`), `selftest`, then three suites of 8 dev tasks x 3 repetitions with pi, in the order `acc-base1` (plain pi), `acc-pinew` (pinew loaded by path), `acc-base2` (plain pi again: base1 vs base2 is the noise), then `report` and `pack`. Resumable: start it again after an interruption. About 2-3 hours, an estimated $0.4-1.5 on MiniMax-M3.1-Flash.
- `tools/arena-candidate.py`: the `--pi-config` overlay that makes the arena load this repo as a package (the way pi loads it on your machine) plus pinew's `AGENTS.md` and owned settings.
- `bench/arena/prices.json`: MiniMax-M3.1-Flash (0.15 / 0.6 / 0.015 per million tokens, from your `models.json`).
- `tools/check.py`: 4 checks (143 in total).

Changed
- `pinew.py update` carries `bench/arena/configs` and `bench/arena/runs` into the new folder (they live inside the repo folder, so an update used to leave the arena's state in the `.prev` copy).
- `.gitignore`: `bench/arena/configs/` (it holds the gateway settings).

prefix: +0 tokens/request (tools only). Dry run with the arena's scripted-solver mock and the real pi 1.5.0, also inside its Landlock sandbox: pinew solves the same tasks as the baseline; its first request is larger by the 9 AGENTS.md rules (FACTS F26).

## [1.5.0] - 2026-11-27

A helper agent for read-heavy jobs, OFF by default (lesson 8 said: not a default, FACTS I10).

Added
- `extensions/delegate.ts`: the `delegate` tool starts a second `pi` process with an empty context, the read-only tools (read, grep, find, ls), no extensions, skills, prompt templates or context files, the same model and thinking `low`, and returns only its final answer. `pi --delegate` (or `PINEW_DELEGATE=1`, or `/delegate on` in the middle of a session: one cache miss) makes the tool available; `/delegate` shows state, runs and cost. The limits lesson 8 asked for are built in: the reply is cut at 6,000 characters and the cut is announced to the model; the model is told which files the helper read, so a missing detail is read directly instead of delegated a second time (the big cost in lesson 8, FACTS I4); the helper's tokens and cost go into the tool result's top-level `usage`, so pi's footer, `/session` and RPC stats include them (FACTS F4); at most 8 helper runs per session, 3 at a time, 300 s each; the status bar shows the running helper total. Knobs: `PINEW_DELEGATE_CAP`, `_MAX`, `_TIMEOUT_SEC`, `_TOOLS`.
- `tools/check.py`: 12 delegate checks (the helper's tool table and prompt, answer plus file pointers, usage counted by pi, cap, run limit, timeout, toggle, preset interplay); `tools/measure-tiers.py` gets a `--delegate` row; `dev/mock_gw.py`: `when_first_user_contains` and a list of alternative steps per index (a main session and its helper share one script).

Changed
- `extensions/preset.ts`: a preset keeps the `delegate` tool when it was switched on (`pi --preset quick --delegate`), like MCP entry tools.

prefix: +0 tokens/request while off (golden fingerprint unchanged); about +125 tokens/request while on (mock estimate, 4 chars per token, pi 1.5.0; the real-gateway number comes from `python3 tools/measure-tiers.py`). Not done: the lesson-8 acceptance on the real gateway (follow-up cost <= 0.25x reading it yourself, payback <= 7 follow-ups, replies within the cap 10 of 10).

## [1.4.2] - 2026-11-27

The verification loop, and an upgrade drill for new pi versions.

Added
- `extensions/verify.ts`, OFF by default. `pi --verify` or `/verify <command>` turns it on. When the agent is about to finish a message in which it changed files (an edit/write call, or a bash command that is not on plan mode's read-only list), the project's check command runs; if it fails, the output tail goes back to the model as ONE appended message and it gets another go, at most 2 rounds per message, then it stops and tells you. `/verify on|off|run|save`, `.pi/verify.json` (`cmd`, `timeoutSec`, `maxRounds`). A command that comes from that file needs your confirmation (without a UI: `PINEW_VERIFY_TRUST=1`); a message that changed nothing is never verified; Escape skips pi's hook, so Escape wins; the command runs with `CI=1`, a timeout and no stdin.
- `tools/upgrade-drill.py`: installs a candidate pi version in the sandbox, runs `check.py` with it, sorts failures into version-bound (golden fingerprint) and functional, and lists the pi CHANGELOG lines that look breaking. First drill: pi 1.6.1, 114 of 114 checks green on the mock (FACTS F24).
- `pinew.py`: when pi >= 1.6.1's `notices` settings object is present, the legacy `showCacheMissNotices` key is not added back (pi 1.6.1 migrates the old key in memory and does not rewrite `settings.json`).
- `dev/mock_gw.py`: a step may carry `when_last_user_contains`. `tools/check.py`: 11 verify checks and 2 settings-compat checks (127 in total); its RPC helper now waits for a message's own `agent_settled` (a continuation makes several `agent_end` events), which also removed one timing flake.

prefix: +0 tokens/request (no tool, no system-prompt text). With the loop on, a failed check appends one message of at most about 4,000 characters per round.

## [1.4.1] - 2026-11-26

Fixes found by rehearsing the real-machine update.

Changed
- `pinew.py update --from` hands the job over to the `tools/pinew.py` of the NEW version when it differs from the installed one: the new version decides whether its own tree is acceptable and does the swap. New global option `--repo-dir` (the folder to replace; default: the folder the script lives in). Reason: the installed v1.3.0 updater refuses a tree that removes a baseline file on purpose (`prompts/plan.md`), so the first hop to 1.4.x runs the new updater from a staging folder: `python3 <staged>/tools/pinew.py --repo-dir ~/pinew update --from <staged>`.
- An empty `--from` is an error (it used to fall through to git mode).
- `tools/check.py`: 6 checks for the hand-over, including the real v1.3.0 case (108 -> 114 checks).

prefix: +0 tokens/request (tools only; golden fingerprint unchanged).

## [1.4.0] - 2026-11-26

Don't get lost: one plan mode, and a rule about specs versus tests. (The to-do tool and the verification loop of the v1.4 plan come as 1.4.1 / 1.4.2.)

Added
- `extensions/plan-mode/` (adapted from pi's official example, MIT; the file header lists every change): `/plan` toggles read-only plan mode, `/plan <task>` turns it on and sends the task, `pi --plan` starts in plan mode (the read-only tool table from the very first request), `/todos` shows plan progress, a what-next menu after a plan (execute / stay / refine, in Chinese), `[DONE:n]` progress tracking. The read-only bash allowlist is hardened: `find -delete/-exec`, `curl -o/-d/-X` and `sed -i` are blocked too (the official list let them through). No Ctrl+Alt+P shortcut, and no mention of a `questionnaire` tool or a brave-search skill (neither exists in this package).
- `config/AGENTS.md`: one more rule, "if the spec and the existing tests disagree, follow the spec, leave the tests alone and say so; never change test configuration or skip tests to make them pass" (FACTS J4). Its effect on MiniMax is untested.
- `tools/check.py`: 6 plan-mode checks (tool table, appended message instead of system-prompt text, blocked commands, append-only prefix, toggle, `/plan <task>`); `baseline_report` accepts a declared deletion.

Removed
- `prompts/plan.md` (the v1 `/plan` template): `/plan` is now the extension, the single plan entry point. `pinew.py` still recognises and migrates a copy of the old template.

prefix: +46 tokens/request for EVERY session (mock estimate, 4 chars per token, pi 1.5.0): the new AGENTS.md line, about +41 on the real tokenizer (FACTS C2); the golden fingerprint was regenerated for it. Plan mode adds no tool and no system-prompt text; while it is on, one message of about 110 tokens is appended after each user prompt (append-only), and switching it on or off in the middle of a session changes the tool table (one cache miss, FACTS B5), so start with `pi --plan` when you know you want it.

## [1.3.1] - 2026-11-26

Found by the first run on the real machine (WSL2; the projects and the archive folders live on a Windows drive).

Changed
- `pinew.py update --from auto` also looks in folders it has learned: the folder of any archive you gave with `--from FILE`, `--inbox DIR` (remembered in `~/.cache/pinew/inbox.json`) and `$PINEW_INBOX`. The Windows system profiles (Default, Public, ...) are no longer listed as download folders. A dry run learns nothing.
- `extensions/undo.ts`: the time limit of a checkpoint is 10 s (was 5 s) for projects under `/mnt/` (a Windows drive, where git is several times slower); a checkpoint that takes more than 2 s (`PINEW_UNDO_SLOW_MS`) is announced once with the measured time.
- `tools/smoke.py`: a failed or zero-token request is reported as a failure instead of being recorded (found by rehearsing the first-run command with a dead gateway); `tools/collect-state.py` also prints the remembered inbox.

prefix: +0 tokens/request (extensions and tools only; golden fingerprint unchanged).

## [1.3.0] - 2026-11-26

Take it back, and see what a turn cost.

Added
- `extensions/undo.ts`: `/undo` puts the files back to how they were before your last message (edited, deleted and previously untracked files; files created since are removed). `/undo redo` takes an undo back, `/undo list` lists the checkpoints, `/undo force` goes ahead although HEAD moved. One checkpoint per user message, taken in `before_agent_start` with a throw-away git index (your index, branches, stash and commits are never touched), kept under `refs/pinew/cp/` (newest 40). Limits are in the file header: files only (not commits/branches/index), ignored files are neither saved nor touched, 5 s per snapshot (`PINEW_UNDO_TIMEOUT_MS`) and 2,000 untracked files (`PINEW_UNDO_MAX_UNTRACKED`, above that only tracked files), not a git repository means it says so and does nothing. After an undo one short message is appended for the model ("files were restored, re-read before editing").
- `extensions/cost-line.ts`: a status-bar line after every assistant message, `本轮 $… · 命中 …% · 入 … / 出 … · 本条消息 N 轮 $…`; `/cost` prints the totals it counted (they equal pi's `get_session_stats`, checked); `PINEW_COST_LINE=off` switches it off.
- `tools/pinew.py doctor` also expects the commands the package's extensions register (`/preset`, `/undo`, `/cost`).
- `tools/check.py`: 23 undo/cost checks, including a synthetic 30,000-file repository (one checkpoint about 0.06 s, whole `/undo` about 0.7 s on the sandbox disk).

prefix: +0 tokens/request (no tool, no system-prompt text; golden fingerprint unchanged). After an `/undo`, one appended message (about 45 tokens) enters the context once, append-only.

## [1.2.0] - 2026-11-26

Start-up tiers. Pick the tier when you start pi (`pi --preset NAME`, or the launcher scripts), not in the middle of a session: a switch costs one cache miss.

Added
- Two new tiers in `config/presets.json`: `quick` (low thinking, the four default tools, "the smallest change that works") and `review` (medium thinking, read/bash/grep/find/ls, read-only commands only, findings by severity with file:line). `explore` and `deep` keep their v1 tools, thinking levels and instruction text. Every tier has a one-line `description` that the `/preset` list shows (it is never sent to the model).
- `pinew.py install --launchers` (opt-in): writes `pq` (quick), `pe` (explore), `pd` (deep) and `prv` (review) into `~/.local/bin` (`--bin-dir` / `PINEW_BIN_DIR` to change). It never overwrites or shadows an existing command, `undo` removes exactly what it wrote, and later installs/updates keep the scripts in sync. (`pr` and `pv` are real commands, so the review launcher is `prv`.)
- `tools/measure-tiers.py` (real gateway, about $0.001 per row): first-request prompt tokens per tier, plus the real price of the grep/find/ls tools.
- `tools/check.py`: tiers (tools, instruction text, thinking budget, quick <= +150 tokens), MCP survival through `/preset` (RPC session with the lesson-6 mini MCP server), launchers, and the `--thinking` precedence cases.

Fixed
- `pi --preset deep --thinking low` sent high and `--preset explore --thinking high` sent low: the preset was applied after pi had applied `--thinking`. `extensions/preset.ts` now puts the command line's level back (`--thinking X`, `--thinking=X`, `--model name:level`). FACTS G7/G8; measured with pi 1.5.0 on the mock gateway.
- A mid-session `/preset X` closed every MCP tool (`mcp__*`, `codemode`, `tool_search`) because `setActiveTools` replaces the whole set. `preset.ts` keeps them, also when going back to `(none)`. FACTS G3/G9. (The switch itself still costs one cache miss.)

prefix: +0 tokens/request for sessions without a preset (golden fingerprint unchanged). With a preset, per request vs no preset (mock estimate, 4 chars per token, pi 1.5.0): quick +84, explore -57, deep +65 (the unchanged v1 tiers), review +179. Real-gateway numbers: `python3 tools/measure-tiers.py`.

## [1.1.0] - 2026-11-26

Mechanism release: install, migrate, update, undo and self-check. Nothing the model sees changes.

Added
- `tools/pinew.py` (standard library only): `status`, `install [--dry-run]`, `update [--from auto|FILE|DIR] [--to X.Y.Z]`, `undo [--all]`, `doctor`.
  - `install` migrates a copy of v1 made by `install_v1.py`: the 11 copied files whose bytes equal the measured v1 (or the package's own file) are backed up and removed, so pi no longer loads two copies (the `--preset` flag conflict) and nothing shadows the package; a modified copy is backed up and removed too (undo puts it back); your own files, `models.json`, `auth.json` and `sessions/` are never touched. Then it registers the package in `settings.json` `packages` (relative path, the form pi itself writes), places `AGENTS.md` and merges the two settings keys pinew owns. Each placed file/value has a hash record: what you edited is reported, never overwritten.
  - Journal first, atomic writes, read-back check. `undo` restores the agent dir byte for byte, also after `kill -9` at any of the 13 steps (tested).
  - `update --from auto` takes the newest `pinew-*.tar.gz` of the Windows Downloads folder (attachment mode); `update` without `--from` moves a git checkout to the newest `Release vX.Y.Z` commit or `vX.Y.Z` tag (`--to` goes back). The old folder is kept as `pinew.prev-<time>` (roll back with `update --from <that folder> --allow-downgrade`). Archives with paths that escape their folder are refused.
  - `doctor`: `pi list` shows the package once and every command pi loads (`/preset`, 5 templates, 2 skills) comes from the package (no model request).
- `tools/check.py`: the regression gate (pi 1.5.0 + mock gateway, no network, $0): package load, presets, safety gate, append-only prefix over a 3-request session, golden system+tools fingerprint, baseline/secret hygiene, and the installer scenarios (fresh, copied v1, modified v1, user files, kill -9 at every step, update from archive/git, refusals).
- `tools/smoke.py`: the one real-gateway check for the install (about $0.001): first-request prompt tokens before vs after must match within 70.
- `tools/golden/request.json`: fingerprint of the model-facing request; `docs/baseline/intentional-changes.txt`: baseline files that were changed on purpose (check.py fails on undeclared changes).

Changed
- `extensions/preset.ts` (baseline file, intentional): reads `<package>/config/presets.json` as the lowest layer (global `~/.pi/agent/presets.json` and project `.pi/presets.json` still win, same-named). `pi --preset explore` no longer needs a copy of `presets.json` in `~/.pi/agent` (it was a silent no-op without it), and updating the package updates the presets.
- `tools/collect-state.py` also prints the Windows Downloads folder, any `pinew-*.tar.gz` in it and `pinew.py status`.
- `dev/seed-check.sh` is now a thin wrapper around `tools/check.py`.

prefix: +0 tokens/request. The system + tools bytes of a fresh pinew install are identical (sha256) to the copied v1 (3,375 + 2,952 chars, about 1,601 tokens by the 4-chars-per-token estimate; mock gateway, pi 1.5.0, `tools/golden/request.json`). Real gateway: `python3 tools/smoke.py compare before after` checks it on the user's machine.

Known issues:
- `--preset X` overrides an explicit `--thinking` (`pi --preset deep --thinking low` sends high). Measured with pi 1.5.0 on the mock gateway (`tools/check.py` pins it; `docs/FACTS.md` G7). Planned for 1.2.0.

## [1.0.0] - 2026-11-23

Baseline. The files in `extensions/`, `skills/`, `prompts/` and `config/` are byte-identical to the "v1" pack that was measured in rounds 2-4 and lessons 0-8 (older documents call it "v1.2"; `docs/baseline/v1-SHA256SUMS.txt` has the hashes, `python3 tools/verify-baseline.py` checks them). Only the packaging is new:

- `package.json` with a pi manifest, so the pack can be installed with `pi install <path-or-git>`; `config/` holds the three files a package cannot ship (`AGENTS.md`, `settings.json`, `presets.json`) and still needs an installer.
- Tooling around it: `dev/` (mock gateway, RPC command lister, `seed-check.sh`), `tools/` (read-only `collect-state.py`, `verify-baseline.py`, `real-gateway/` request inspectors, the legacy v1 installer), `labs/` (lessons 1-8), `bench/` (arena v0.3), `archive/` (evidence), `docs/` (handoff, facts, roadmap).

prefix: +0 tokens/request compared with the measured v1 (same files; measured with MiniMax-M3.1-Flash on pi 1.5.0 — see `docs/FACTS.md` section C for what each part costs).

Known issues:
- Installing this package on a machine that already has v1 copied into `~/.pi/agent/` (what `tools/legacy/install_v1.py` does) makes pi exit at startup with `Flag "--preset" conflicts`. Recover with `pi -ne`. The 1.1.0 installer is meant to remove the copies first.
- `--preset X` overrides an explicit `--thinking` (`pi --preset deep --thinking low` sends high), although the header of `extensions/preset.ts` says CLI flags win; `--tools` is not affected. Measured with pi 1.5.0 on the mock gateway (`dev/seed-check.sh` checks it; `docs/FACTS.md` G7). Planned for 1.2.0.
