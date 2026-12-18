herdr end-to-end experiment, 2026-12-17 (sandbox, Linux; see docs/FACTS.md N59)

What ran: run.py (in this folder, exactly as it ran; sandbox paths are hard-coded, it is evidence, not a tool).
  pi 1.5.0 (pinned) in a pseudo-terminal, as a herdr pane would run it
  + pinew working tree of v2.1.5 in progress, installed into a throw-away agent dir
  + herdr's own pi extension (integration version 9, copied unchanged from a herdr checkout dated 2026-12-05, Cargo version 0.9.5)
  + a FAKE herdr socket that answers every request and records it (so this was not the real herdr program)
  + the mock gateway as the model ($0): its one step asks pi to run `rm -rf old`, pinew's safety-gate opens its menu, the script presses Esc.
n = 1 per variant. Seconds are since the fake socket started.

Run 1, with extensions/herdr-blocked.ts (the bridge):
  report_agent_session @0.67   idle @0.71
  report_agent_session @5.60   working @5.60
  blocked, message "Input required (select)" @5.63     <- the menu opened (dialog text was on the screen at 5.9 s)
  working @6.94                                       <- after Esc
  idle @6.95
  result: command denied, old/f.txt still there, final text "All done." on the screen

Run 2, control (extensions/herdr-blocked.ts moved out of the package for the run, put back afterwards):
  report_agent_session @0.43   idle @0.47
  report_agent_session @5.64   working @5.64
  idle @7.00
  result: same menu (on screen at 5.9 s), herdr was told "working" the whole time.

Not covered: the real herdr program, Alma, Windows, pi versions other than 1.5.0.
A cleaned-up version of this script (with a --control switch) was written but not run in that form, because auto mode blocked the run; it is not in the repo.
