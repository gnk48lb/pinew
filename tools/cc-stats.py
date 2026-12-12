#!/usr/bin/env python3
"""cc-stats.py: a read-only summary of the Claude Code sessions on this machine.

  python3 tools/cc-stats.py                       # finds ~/.claude/projects, $CLAUDE_CONFIG_DIR/projects, %USERPROFILE%/.claude/projects
                                                  # and, inside WSL, the Windows side: /mnt/<drive>/Users/*/.claude/projects
  python3 tools/cc-stats.py --dir PATH            # a projects folder of your own (repeatable)
  python3 tools/cc-stats.py --only TEXT           # only project folders whose name contains TEXT (case-insensitive; TEXT is never printed back)
  python3 tools/cc-stats.py --since 2026-12-01    # only sessions that started on or after this day (UTC)

Why: pinew is being shaped for long, serious coding work, and the numbers that decide it (how long one request runs, how big the
context gets, how often Claude Code compacts, how often you steer or interrupt, whether plan mode and subagents get used, which tools
carry the work) are in the transcripts Claude Code already keeps. This is the Claude Code twin of tools/session-stats.py (pi).

Read-only: it opens the .jsonl files for reading, writes nothing, needs no network. It prints NUMBERS and names only: tool names,
model names, subagent types, MCP server names, attachment / record types, built-in slash command names, versions. It never prints a
message, a file path, a project name or a session id (a name that does not look like a plain identifier is printed as "(other)").

Claude Code keeps transcripts for about 30 days (setting cleanupPeriodDays), so this covers roughly the last month.

A "run" is everything the model does for one message you type (from your message to the next one you type); tool results and the
notices Claude Code feeds back to itself do not start a new run. The format changes between Claude Code versions, so unknown record
types are only counted (see the last lines), never fatal.
"""
import argparse
import collections
import datetime
import glob
import json
import math
import os
import re
import sys
from pathlib import Path

ACTIVE_GAP_S = 300                  # a gap between two rows longer than this is you being away, not Claude Code working
SOFT = {"output": 40_000, "calls": 30}      # extensions/budget-guard.ts: per run, soft / hard (the cost limit is left out: Claude Code's prices differ)
HARD = {"output": 80_000, "calls": 60}
PEAK_STEPS = (50_000, 100_000, 150_000, 200_000, 350_000, 500_000, 1_000_000)
CTX_STEPS = (100_000, 150_000, 200_000, 250_000, 350_000, 500_000)
QUEUE_WAIT_S = 2.0                  # a queued message that waited at least this long (and then ran as its own prompt) was typed while the model was busy
TOOL_GAP_S = 1800                   # a gap that ends at a tool result counts as work (a long test run) up to this long
BUCKETS = ((0, 9, "<10"), (10, 29, "10-29"), (30, 59, "30-59"), (60, 10 ** 9, ">=60"))     # runs by model calls
BIG_PROMPT = 350_000                # the compaction threshold the user asked for, used for the by-month and by-model counts
MAX_LINE = 64 * 1024 * 1024
SAFE = re.compile(r"^[A-Za-z0-9_.:+/-]{1,60}$")
HUMAN_KINDS = {"human", "user", "external", "typed", "keyboard", "interactive", "cli", "sdk"}
SYSTEM_WORDS = ("notification", "hook", "schedule", "cron", "wakeup", "system", "loop", "monitor", "task")
SYSTEM_TEXT = ("<task-notification>", "<system-reminder>", "<local-command-", "<bash-input>", "<bash-stdout>", "<bash-stderr>",
               "<user-prompt-submit-hook>", "<command-message>", "Caveat:")
SKIP_ROWS = (b"api-request", b"atis-latch", b"last-prompt", b"tools-used", b"file-history-snapshot", b"progress")
SUBAGENT_TOOLS = ("Agent", "Task")
BUILTIN_SLASH = {"compact", "clear", "resume", "model", "plan", "init", "review", "memory", "config", "context", "cost", "usage", "status",
                 "help", "agents", "mcp", "permissions", "hooks", "ide", "login", "logout", "doctor", "export", "vim", "terminal-setup",
                 "bug", "add-dir", "rewind", "rename", "fast", "output-style", "todos", "tasks", "skills", "plugin", "plugins", "statusline",
                 "security-review", "pr-comments", "release-notes", "upgrade", "theme", "feedback", "btw", "effort", "loop", "schedule",
                 "sandbox", "stats", "insights", "copy", "diff", "exit", "quit", "branch", "fork", "color", "desktop", "mobile", "voice",
                 "focus", "goal", "batch", "simplify", "debug", "remote-env", "teleport", "install-github-app", "extra-usage"}


def num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else 0.0


def safe(x, default="(other)"):
    return x if isinstance(x, str) and SAFE.match(x) else default


def iso(s):
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def new_run(ts, mode):
    return {"keys": [], "tools": 0, "agents": 0, "interrupted": False, "start": ts, "end": ts, "mode": mode, "steer": 0, "active": 0.0, "last": ts}


def touch(run, ts, is_result=False):
    """A row that belongs to the run at time ts: moves its end forward (never back: a resumed file can carry rows out of order) and adds the gap
    since the previous row to its active time when the gap is short (or, for a tool result, up to TOOL_GAP_S: a long test run is work)."""
    if run is None or ts is None:
        return
    if run["end"] is None or ts > run["end"]:
        run["end"] = ts
    last = run["last"]
    if last is not None and 0 <= ts - last <= (TOOL_GAP_S if is_result else ACTIVE_GAP_S):
        run["active"] += ts - last
    run["last"] = ts if last is None else max(last, ts)


def prompt_tokens(u):
    """(prompt size, input_tokens-is-the-whole-prompt?, input, cache read, cache write) of one usage block.

    Anthropic's own convention: input_tokens counts only the uncached tail, so the prompt is input + cache read + cache write. A gateway
    in front of an OpenAI-style model may put the WHOLE prompt in input_tokens and still report the cache read next to it; then adding
    them would double count. A cache read that is not larger than input_tokens can only be the second kind."""
    inp, cr, cc = num(u.get("input_tokens")), num(u.get("cache_read_input_tokens")), num(u.get("cache_creation_input_tokens"))
    incl = cr > 0 and inp >= cr
    return (inp if incl else inp + cr + cc), incl, inp, cr, cc


def text_of(content):
    """The text of a user row that is a message (a string or a list of text blocks); None when it carries a tool result."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "tool_result":
                    return None
                if b.get("type") == "text" and isinstance(b.get("text"), str):
                    parts.append(b["text"])
            elif isinstance(b, str):
                parts.append(b)
        return "\n".join(parts)
    return ""


def classify(e, text):
    """(kind, label) of a user row that is not a tool result: prompt (you typed it), interrupt, slash, system (Claude Code fed it back
    to itself: a task notification, a hook...), compact (the summary row), meta."""
    if e.get("isCompactSummary"):
        return "compact", None
    if e.get("isMeta"):
        return "meta", None
    origin = e.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    tor = e.get("turnOrigin")
    if ((isinstance(kind, str) and kind not in HUMAN_KINDS) or e.get("promptSource") == "system"
            or (isinstance(tor, str) and any(w in tor for w in SYSTEM_WORDS))):
        return "system", safe(kind if isinstance(kind, str) else tor)
    s = text.lstrip()
    if s.startswith("[Request interrupted by user"):
        return "interrupt", None
    if s.startswith("<command-name>"):
        mm = re.match(r"<command-name>\s*/?([A-Za-z0-9_.:-]{1,60})\s*</command-name>", s)
        return "slash", mm.group(1) if mm else ""
    if s.startswith(SYSTEM_TEXT):
        return "system", "marker"
    return "prompt", None


def scan(path, is_sub, seen_uuids):
    """One transcript file -> a dict of totals and its runs. Bad lines are counted, never fatal. seen_uuids is shared between files:
    a resumed session may copy rows of an earlier file (same row uuid), and a copy must not be counted twice."""
    s = {"start": None, "end": None, "active_s": 0.0, "bad": 0, "rows": collections.Counter(), "versions": set(), "entry": set(),
         "runs": [], "prompts": 0, "interrupts": 0, "calls": {}, "sub_calls": {}, "agent_ids": set(), "tools": {}, "sub_tools": {},
         "mcp": collections.Counter(), "agent_launches": 0, "agent_types": collections.Counter(), "plan_exit": 0, "plan_enter": 0,
         "plan_attach": 0, "plan_prompts": 0, "modes": collections.Counter(), "mode_rows": collections.Counter(),
         "attach": collections.Counter(), "slash": collections.Counter(), "origins": collections.Counter(),
         "sources": collections.Counter(), "queue": collections.Counter(), "queue_delays": [], "steer": 0, "steer_waits": [], "queued_cmd": 0,
         "compactions": [], "cost": None,
         "api_errors": 0, "sys_sub": collections.Counter(), "is_sub": is_sub}
    last = None
    run = None
    tool_by_id = {}
    pending = []                    # (timestamp, content) of every enqueue that has not been dequeued or removed yet; the content is only compared, never kept
    post_pending = False            # the next main-thread call is the first one after a compaction

    def finish_run():
        nonlocal run
        if run is not None:
            s["runs"].append(run)
        run = None

    with open(path, "rb") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            if raw.startswith(b'{"type":"'):
                name = raw[9:48].split(b'"', 1)[0]
                if name.startswith(SKIP_ROWS):          # bulky copies of the request, or rows that hold your text: not needed, not parsed
                    s["rows"][safe(name.decode("ascii", "replace"))] += 1
                    continue
            if len(raw) > MAX_LINE:
                s["bad"] += 1
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                s["bad"] += 1
                continue
            if not isinstance(e, dict):
                s["bad"] += 1
                continue
            t = e.get("type")
            s["rows"][safe(t)] += 1
            ts = iso(e.get("timestamp"))
            if ts is not None:
                if last is not None and 0 <= ts - last <= ACTIVE_GAP_S:
                    s["active_s"] += ts - last
                last = ts
                s["start"] = ts if s["start"] is None else min(s["start"], ts)
                s["end"] = ts if s["end"] is None else max(s["end"], ts)
            if isinstance(e.get("version"), str):
                s["versions"].add(safe(e["version"]))
            if isinstance(e.get("entrypoint"), str):
                s["entry"].add(safe(e["entrypoint"]))
            side = e.get("isSidechain") is True
            if side and isinstance(e.get("agentId"), str):
                s["agent_ids"].add(e["agentId"])

            if t == "user":
                m = e.get("message")
                c = m.get("content") if isinstance(m, dict) else None
                has_result = False
                if isinstance(c, list):
                    for b in c:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            has_result = True
                            name = tool_by_id.get(str(b.get("tool_use_id")))
                            if name is not None:
                                (s["sub_tools"] if side else s["tools"]).setdefault(name, [0, 0])[1] += b.get("is_error") is True
                if has_result:
                    if not side:
                        touch(run, ts, True)
                    continue
                if side:                                # a subagent's own task text, not something you typed
                    continue
                text = text_of(c)
                kind, label = classify(e, text if text is not None else "")
                uid = e.get("uuid")
                if isinstance(uid, str):
                    if uid in seen_uuids:
                        continue
                    seen_uuids.add(uid)
                if kind == "prompt":
                    s["prompts"] += 1
                    pm = e.get("permissionMode")
                    mode = safe(pm) if isinstance(pm, str) else "-"
                    s["modes"][mode] += 1
                    src = e.get("promptSource")
                    s["sources"][safe(src) if isinstance(src, str) else "-"] += 1
                    s["plan_prompts"] += mode == "plan"
                    finish_run()
                    run = new_run(ts, mode)
                elif kind == "interrupt":
                    s["interrupts"] += 1
                    if run is not None:
                        run["interrupted"] = True
                elif kind == "slash":
                    s["slash"][label if label in BUILTIN_SLASH else "(custom)"] += 1
                elif kind == "system":
                    s["origins"][label] += 1

            elif t == "assistant":
                m = e.get("message")
                m = m if isinstance(m, dict) else {}
                model = m.get("model")
                if model == "<synthetic>":              # Claude Code's own placeholder rows (an API error, an interrupt)
                    s["api_errors"] += bool(e.get("isApiErrorMessage"))
                    continue
                u = m.get("usage") if isinstance(m.get("usage"), dict) else {}
                uid = e.get("uuid")
                if isinstance(uid, str):
                    if uid in seen_uuids:
                        continue                        # a copy of a row that another file already counted
                    seen_uuids.add(uid)
                # one API response is written as one row per content block, all with the same request id: they are ONE call
                key = e.get("requestId") or m.get("id") or uid
                key = key if isinstance(key, str) else None
                calls = s["sub_calls"] if side else s["calls"]
                rkey = key if key is not None else "row%d" % len(calls)
                rec = calls.get(rkey)
                new = rec is None
                if new:
                    rec = {"prompt": 0.0, "out": 0.0, "inp": 0.0, "cr": 0.0, "cc": 0.0, "incl": False, "ts": ts, "post": False,
                           "model": safe(model) if isinstance(model, str) else "-", "stop": "-"}
                    calls[rkey] = rec
                    if not side:
                        if run is None:
                            run = new_run(ts, "-")
                        run["keys"].append(rkey)
                        if post_pending:
                            rec["post"] = True
                            post_pending = False
                p, incl, inp, cr, cc = prompt_tokens(u)
                if p >= rec["prompt"]:
                    rec.update(prompt=p, incl=incl, inp=inp, cr=cr, cc=cc)
                rec["out"] = max(rec["out"], num(u.get("output_tokens")))
                if isinstance(m.get("stop_reason"), str):
                    rec["stop"] = safe(m["stop_reason"])
                c = m.get("content")
                if isinstance(c, list):
                    for b in c:
                        if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                            continue
                        tid = b.get("id") if isinstance(b.get("id"), str) else None
                        if tid is not None and tid in tool_by_id:
                            continue
                        name = safe(b.get("name"))
                        if tid is not None:
                            tool_by_id[tid] = name
                        (s["sub_tools"] if side else s["tools"]).setdefault(name, [0, 0])[0] += 1
                        if name.startswith("mcp__") and name.count("__") >= 2:
                            s["mcp"][safe(name.split("__")[1])] += 1
                        if side:
                            continue
                        if run is not None:
                            run["tools"] += 1
                        if name in SUBAGENT_TOOLS:
                            inp_ = b.get("input")
                            st = inp_.get("subagent_type") if isinstance(inp_, dict) else None
                            s["agent_launches"] += 1
                            s["agent_types"][safe(st) if isinstance(st, str) and st else "(default)"] += 1
                            if run is not None:
                                run["agents"] += 1
                        elif name == "ExitPlanMode":
                            s["plan_exit"] += 1
                        elif name == "EnterPlanMode":
                            s["plan_enter"] += 1
                if not side:
                    touch(run, ts)

            elif t == "system":
                sub = e.get("subtype")
                if sub == "compact_boundary":
                    uid = e.get("uuid")
                    if isinstance(uid, str):
                        if uid in seen_uuids:
                            continue
                        seen_uuids.add(uid)
                    cm = e.get("compactMetadata") if isinstance(e.get("compactMetadata"), dict) else {}
                    trig = cm.get("trigger")
                    s["compactions"].append((safe(trig, "?") if isinstance(trig, str) else "?", num(cm.get("preTokens"))))
                    post_pending = True
                elif isinstance(sub, str):
                    s["sys_sub"][safe(sub)] += 1
                    s["api_errors"] += sub in ("api_error", "error")

            elif t == "queue-operation":
                # Claude Code 2.1.x (checked on 2.1.346 with a message sent through the SDK stream while a run was going, which is how the desktop app
                # sends yours): a message typed while the model works is "enqueue"d and a queued_command notice is written at the next tool boundary;
                # when the running turn takes it Claude Code writes "remove". A message that starts its own turn is "dequeue"d. So remove = steering.
                op = safe(e.get("operation"))
                s["queue"][op] += 1
                cont = e.get("content")
                cont = cont if isinstance(cont, str) else None
                if op == "enqueue":
                    pending.append((ts, cont))
                elif op in ("dequeue", "remove"):
                    idx = 0
                    if op == "remove" and cont is not None:
                        idx = next((i for i, (_t0, c0) in enumerate(pending) if c0 == cont), 0)
                    if pending:
                        t0, c0 = pending.pop(idx)
                        note = isinstance(c0, str) and c0.lstrip().startswith("<")
                        wait = max(0.0, ts - t0) if (t0 is not None and ts is not None) else None
                        if not note and wait is not None:
                            (s["steer_waits"] if op == "remove" else s["queue_delays"]).append(wait)
                        if op == "remove" and not note:
                            s["steer"] += 1
                            if run is not None:
                                run["steer"] += 1
                elif op in ("popAll", "clear", "cancel"):
                    pending = []                        # the queue was emptied by you

            elif t == "attachment":
                if side:
                    continue
                a = e.get("attachment")
                typ = safe(a.get("type")) if isinstance(a, dict) else "(other)"
                s["attach"][typ] += 1
                if typ == "queued_command":
                    pr = a.get("prompt") if isinstance(a, dict) else None
                    s["queued_cmd"] += not (isinstance(pr, str) and pr.lstrip().startswith("<"))
                s["plan_attach"] += typ.startswith("plan_mode")

            elif t == "cost-state":
                s["cost"] = {"api_s": num(e.get("totalAPIDuration")) / 1000.0, "tool_s": num(e.get("totalToolDuration")) / 1000.0,
                             "wall_s": num(e.get("totalDuration")) / 1000.0, "lines": num(e.get("totalLinesAdded")) + num(e.get("totalLinesRemoved"))}

            elif t == "mode":
                s["mode_rows"][safe(e.get("mode"))] += 1
    finish_run()
    return s


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def tok(n):
    n = float(n)
    if n >= 1e6:
        return "%.2fM" % (n / 1e6)
    if n >= 1e3:
        return "%.1fk" % (n / 1e3)
    return "%d" % round(n)


def whole(v):
    return "%d" % round(v)


def dist(xs, f=tok):
    if not xs:
        return "(none)"
    return "min %s | p25 %s | median %s | p75 %s | p90 %s | max %s" % tuple(f(pct(xs, p)) for p in (0, 25, 50, 75, 90, 100))


def mins(x):
    return "%.1f" % (x / 60.0)


def top(counter, n=8):
    return ", ".join("%s %d" % (k[:40], v) for k, v in counter.most_common(n)) or "(none)"


def run_view(s, r):
    cs = [s["calls"][k] for k in r["keys"] if k in s["calls"]]
    return {"calls": len(cs), "out": sum(c["out"] for c in cs), "peak": max([c["prompt"] for c in cs] or [0.0]), "tools": r["tools"],
            "wall": max(0.0, r["end"] - r["start"]) if r["start"] is not None and r["end"] is not None else 0.0,
            "active": r["active"], "steer": r["steer"], "model": cs[0]["model"] if cs else "-", "calls_ge_big": sum(1 for c in cs if c["prompt"] >= BIG_PROMPT),
            "agents": r["agents"], "interrupted": r["interrupted"], "mode": r["mode"]}


def summarize(sessions, files, nbytes, skipped=0, left_out=0):
    out = []
    p = out.append
    main = [s for s in sessions if not s["is_sub"]]
    subs = [s for s in sessions if s["is_sub"]]
    live = [s for s in main if s["calls"]]
    day = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d")
    starts = [s["start"] for s in sessions if s["start"]]
    versions, entry = collections.Counter(), collections.Counter()
    for s in sessions:
        versions.update(s["versions"])
        entry.update(s["entry"])
    p("== Claude Code sessions: %d files (%.1f MB) = %d sessions with model calls + %d subagent transcripts; %s .. %s (UTC); %d unreadable lines%s%s =="
      % (files, nbytes / 1e6, len(live), len(subs), day(min(starts)) if starts else "-", day(max(starts)) if starts else "-",
         sum(s["bad"] for s in sessions), "; %d files could not be read" % skipped if skipped else "",
         "; %d files left out by --only / --since" % left_out if left_out else ""))
    p("   Claude Code versions (files): %s; entry points (files): %s" % (top(versions, 5), top(entry, 5)))
    if not live:
        p("nothing to summarise: no main-thread session has a model call")
        p("record types seen: " + top(sum((s["rows"] for s in sessions), collections.Counter()), 14))
        return "\n".join(out)
    views = [(s, run_view(s, r)) for s in live for r in s["runs"]]
    runs = [v for _, v in views if v["calls"] > 0]
    allcalls = [c for s in live for c in s["calls"].values()]
    subcalls = [c for s in sessions for c in s["sub_calls"].values()]

    p("")
    p("-- per session (%d sessions with model calls) --" % len(live))
    p("  prompts you typed         %s" % dist([s["prompts"] for s in live], whole))
    p("  model calls (main thread) %s" % dist([len(s["calls"]) for s in live], whole))
    p("  wall minutes              %s" % dist([(s["end"] - s["start"]) if s["start"] and s["end"] else 0 for s in live], mins))
    p("  active minutes (gaps <= %d min) %s" % (ACTIVE_GAP_S // 60, dist([s["active_s"] for s in live], mins)))
    peaks = [max(c["prompt"] for c in s["calls"].values()) for s in live]
    p("  peak prompt tokens        %s" % dist(peaks))
    p("  sessions whose peak prompt reached: " + ", ".join("%s: %d" % (tok(v), sum(x >= v for x in peaks)) for v in PEAK_STEPS))
    lines = [s["cost"]["lines"] for s in live if s["cost"]]
    if lines:
        p("  lines added + removed (Claude Code's own counter, %d sessions) %s" % (len(lines), dist(lines, whole)))

    p("")
    p("-- per run (one run = everything the model does for one message you typed; %d runs with model calls) --" % len(runs))
    p("  model calls               %s" % dist([v["calls"] for v in runs], whole))
    p("  output tokens             %s" % dist([v["out"] for v in runs]))
    p("  tool calls                %s" % dist([v["tools"] for v in runs], whole))
    p("  wall minutes              %s" % dist([v["wall"] for v in runs], mins))
    p("  active minutes (gaps <= %d min, tool results up to %d min) %s" % (ACTIVE_GAP_S // 60, TOOL_GAP_S // 60, dist([v["active"] for v in runs], mins)))
    for name, lim in (("pinew budget-guard SOFT", SOFT), ("pinew budget-guard HARD", HARD)):
        by_c = sum(1 for v in runs if v["calls"] >= lim["calls"])
        by_o = sum(1 for v in runs if v["out"] >= lim["output"])
        anyc = sum(1 for v in runs if v["calls"] >= lim["calls"] or v["out"] >= lim["output"])
        p("  %s (calls >= %d or output >= %s): %d runs (%.1f%%); by calls %d, by output %d"
          % (name, lim["calls"], tok(lim["output"]), anyc, 100.0 * anyc / len(runs), by_c, by_o))
    p("  runs of 10 minutes or more: %d (30 minutes or more: %d; 60 or more: %d); by active time: %d (%d; %d)"
      % (tuple(sum(1 for v in runs if v["wall"] >= m * 60) for m in (10, 30, 60)) + tuple(sum(1 for v in runs if v["active"] >= m * 60) for m in (10, 30, 60))))
    p("  runs that launched a subagent: %d; that you interrupted: %d; started in plan mode: %d; that you steered: %d"
      % (sum(1 for v in runs if v["agents"]), sum(1 for v in runs if v["interrupted"]), sum(1 for v in runs if v["mode"] == "plan"),
         sum(1 for v in runs if v["steer"])))
    longest = sorted(runs, key=lambda v: -v["calls"])[:5]
    p("  the 5 longest runs (calls / output / minutes / tool calls): " + "; ".join("%d / %s / %s / %d" % (v["calls"], tok(v["out"]), mins(v["wall"]), v["tools"]) for v in longest))
    p("  runs by size (model calls): share of runs; median output; median active minutes; share you steered / interrupted / that launched a subagent")
    for lo, hi, label in BUCKETS:
        b = [v for v in runs if lo <= v["calls"] <= hi]
        if b:
            p("    %-6s %4d runs (%4.1f%%); output %s; %s min; steered %.0f%%, interrupted %.0f%%, subagent %.0f%%"
              % (label, len(b), 100.0 * len(b) / len(runs), tok(pct([v["out"] for v in b], 50)), mins(pct([v["active"] for v in b], 50)),
                 100.0 * sum(1 for v in b if v["steer"]) / len(b), 100.0 * sum(1 for v in b if v["interrupted"]) / len(b),
                 100.0 * sum(1 for v in b if v["agents"]) / len(b)))

    p("")
    p("-- context size and compaction (main thread) --")
    p("  calls whose prompt was at least: " + ", ".join("%s: %d (%.1f%%)" % (tok(v), sum(c["prompt"] >= v for c in allcalls), 100.0 * sum(c["prompt"] >= v for c in allcalls) / len(allcalls))
                                                          for v in CTX_STEPS) + "  (of %d calls)" % len(allcalls))
    comp = [(s, c) for s in live for c in s["compactions"]]
    bytr = collections.Counter(tr for _, (tr, _pre) in comp)
    p("  compactions: %d events (%s) in %d sessions (%.1f%% of sessions)"
      % (len(comp), top(bytr, 4), sum(1 for s in live if s["compactions"]), 100.0 * sum(1 for s in live if s["compactions"]) / len(live)))
    if comp:
        p("    tokens before compaction %s" % dist([pre for _, (_tr, pre) in comp]))
        post = [c["prompt"] for c in allcalls if c["post"]]
        p("    prompt of the first call after it (what is left) %s" % (dist(post) if post else "(none)"))

    p("")
    p("-- steering, interrupts, plan mode, subagents --")
    delays = [d for s in live for d in s["queue_delays"]]
    waited = [d for d in delays if d >= QUEUE_WAIT_S]
    qc = sum((s["queue"] for s in live), collections.Counter())
    swaits = [d for s in live for d in s["steer_waits"]]
    nst = sum(s["steer"] for s in live)
    steered = [v for v in runs if v["steer"]]
    p("  steering (typed while the model was working and taken into the running turn: queue 'remove' + a queued_command notice): %d messages in %d runs (%.1f%% of runs); per such run %s; seconds until taken %s"
      % (nst, len(steered), 100.0 * len(steered) / len(runs), "median %s, max %s" % (whole(pct([v["steer"] for v in steered], 50)), whole(max(v["steer"] for v in steered))) if steered else "-",
         "median %.1f, p90 %.1f, max %.1f" % (pct(swaits, 50), pct(swaits, 90), max(swaits)) if swaits else "-"))
    p("  queued_command notices that are messages (cross-check): %d" % sum(s["queued_cmd"] for s in live))
    p("  follow-ups (waited >= %g s behind a busy run, then ran as their own prompt): %d of %d dequeued messages; median wait %s s, max %s s; queue operations: %s"
      % (QUEUE_WAIT_S, len(waited), len(delays), "%.1f" % pct(waited, 50) if waited else "-", "%.1f" % max(waited) if waited else "-", top(qc, 6)))
    ints = sum(s["interrupts"] for s in live)
    p("  interrupts (Esc): %d in %d sessions (%.1f%% of runs)" % (ints, sum(1 for s in live if s["interrupts"]), 100.0 * sum(1 for v in runs if v["interrupted"]) / len(runs)))
    p("  plan mode: %d of your prompts were sent in it; ExitPlanMode calls %d, EnterPlanMode calls %d, plan_mode notices %d; %d sessions used it"
      % (sum(s["plan_prompts"] for s in live), sum(s["plan_exit"] for s in live), sum(s["plan_enter"] for s in live),
         sum(s["plan_attach"] for s in live), sum(1 for s in live if s["plan_prompts"] or s["plan_exit"] or s["plan_enter"] or s["plan_attach"])))
    p("  permission modes of your prompts: %s; mode rows: %s" % (top(sum((s["modes"] for s in live), collections.Counter()), 6),
                                                                   top(sum((s["mode_rows"] for s in live), collections.Counter()), 6)))
    ag = sum((s["agent_types"] for s in live), collections.Counter())
    agent_ids = set()
    for s in sessions:
        agent_ids |= s["agent_ids"]
    p("  subagents: %d launches from the main thread (types: %s); %d distinct subagent runs found in transcripts; %d subagent calls = %.1f%% of all calls"
      % (sum(s["agent_launches"] for s in live), top(ag, 6), len(agent_ids), len(subcalls),
         100.0 * len(subcalls) / (len(subcalls) + len(allcalls)) if (subcalls or allcalls) else 0.0))
    if subcalls:
        p("    subagent prompt size %s" % dist([c["prompt"] for c in subcalls]))
    p("  slash commands: %s" % top(sum((s["slash"] for s in live), collections.Counter()), 12))
    p("  prompts Claude Code sent itself (notices, hooks...): %s; prompt sources of yours: %s"
      % (top(sum((s["origins"] for s in live), collections.Counter()), 5), top(sum((s["sources"] for s in live), collections.Counter()), 5)))

    p("")
    p("-- tools (main thread) --")
    tools = collections.defaultdict(lambda: [0, 0])
    for s in live:
        for k, (c, er) in s["tools"].items():
            tools[k][0] += c
            tools[k][1] += er
    allc = sum(c for c, _ in tools.values())
    for k, (c, er) in sorted(tools.items(), key=lambda kv: -kv[1][0])[:30]:
        p("  %-26s %6d calls (%4.1f%%), %5.1f%% came back as an error" % (k[:26], c, 100.0 * c / allc if allc else 0.0, 100.0 * er / c if c else 0.0))
    if len(tools) > 30:
        p("  (%d more tools)" % (len(tools) - 30))
    web = sum(tools[k][0] for k in ("WebSearch", "WebFetch") if k in tools)
    p("  web tools (WebSearch + WebFetch): %d calls; MCP servers (tool calls): %s" % (web, top(sum((s["mcp"] for s in sessions), collections.Counter()), 8)))

    p("")
    p("-- tokens and cache (main thread) --")
    inp = sum(c["inp"] for c in allcalls)
    cr = sum(c["cr"] for c in allcalls)
    cc = sum(c["cc"] for c in allcalls)
    prompt = sum(c["prompt"] for c in allcalls)
    outp = sum(c["out"] for c in allcalls)
    p("  prompt tokens %s of which cache read %s (%.1f%%); output %s; cache write %s"
      % (tok(prompt), tok(cr), 100.0 * cr / prompt if prompt else 0.0, tok(outp), tok(cc)))
    p("  calls where input_tokens looks like the whole prompt (the gateway counts cache reads inside it): %d of %d" % (sum(c["incl"] for c in allcalls), len(allcalls)))
    costs = [s["cost"] for s in live if s["cost"]]
    if costs:
        p("  Claude Code's own time counters (%d sessions): model %.1f h, tools %.1f h, sessions' wall clock %.1f h"
          % (len(costs), sum(c["api_s"] for c in costs) / 3600.0, sum(c["tool_s"] for c in costs) / 3600.0, sum(c["wall_s"] for c in costs) / 3600.0))

    p("")
    p("-- models, stop reasons, record types --")
    p("  models (calls): " + top(collections.Counter(c["model"] for c in allcalls), 6))
    for mname, n in collections.Counter(c["model"] for c in allcalls).most_common(8):
        mc = [c for c in allcalls if c["model"] == mname]
        mr = [v for v in runs if v["model"] == mname]
        p("    %-26s prompt median %s, p90 %s, max %s; calls >= %s: %.1f%%; output per call median %s%s"
          % (mname[:26], tok(pct([c["prompt"] for c in mc], 50)), tok(pct([c["prompt"] for c in mc], 90)), tok(max(c["prompt"] for c in mc)), tok(BIG_PROMPT),
             100.0 * sum(1 for c in mc if c["prompt"] >= BIG_PROMPT) / len(mc), tok(pct([c["out"] for c in mc], 50)),
             "; runs started on it %d (median %s calls, p90 %s; SOFT %d, HARD %d)" % (len(mr), whole(pct([v["calls"] for v in mr], 50)), whole(pct([v["calls"] for v in mr], 90)),
                                                                                      sum(1 for v in mr if v["calls"] >= SOFT["calls"] or v["out"] >= SOFT["output"]),
                                                                                      sum(1 for v in mr if v["calls"] >= HARD["calls"] or v["out"] >= HARD["output"])) if mr else ""))
    p("  stop reasons (calls): " + top(collections.Counter(c["stop"] for c in allcalls), 6) + "; API error rows %d" % sum(s["api_errors"] for s in live))
    p("  notices attached to prompts: " + top(sum((s["attach"] for s in live), collections.Counter()), 12))
    p("  record types: " + top(sum((s["rows"] for s in sessions), collections.Counter()), 16))
    prompts_n = sum(s["prompts"] for s in live)
    if prompts_n and not runs:
        p("  WARNING: %d prompts but no run has a model call: the record format may be one this tool does not know" % prompts_n)

    p("")
    p("-- by month (UTC, by the month a session started) --")
    months = collections.OrderedDict()
    for s in sorted(live, key=lambda s: s["start"] or 0):
        k = datetime.datetime.fromtimestamp(s["start"], datetime.timezone.utc).strftime("%Y-%m") if s["start"] else "?"
        m = months.setdefault(k, [0, 0, 0, 0, 0, 0, 0, 0])
        m[0] += 1
        m[1] += len([r for r in s["runs"] if r["keys"]])
        m[2] += s["prompts"]
        m[3] += s["steer"]
        m[4] += len(s["calls"])
        m[5] += sum(1 for c in s["calls"].values() if c["prompt"] >= BIG_PROMPT)
        m[6] += sum(1 for tr, _pre in s["compactions"] if tr == "auto")
        m[7] += sum(1 for tr, _pre in s["compactions"] if tr != "auto")
    for k, (n, r, pr, st, nc, nb, ca, cm) in months.items():
        p("  %s  %4d sessions, %5d runs, %5d prompts, %4d steering messages, %6d calls (%d with a prompt >= %s), compactions auto %d / manual %d"
          % (k, n, r, pr, st, nc, nb, tok(BIG_PROMPT), ca, cm))
    return "\n".join(out)


def default_roots():
    cand = []
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg:
        cand.append(os.path.join(os.path.expanduser(cfg), "projects"))
    cand.append(os.path.join(os.path.expanduser("~"), ".claude", "projects"))
    up = os.environ.get("USERPROFILE")
    if up:
        cand.append(os.path.join(up, ".claude", "projects"))
    cand.extend(sorted(glob.glob("/mnt/[a-z]/Users/*/.claude/projects")))
    seen, roots = set(), []
    for c in cand:
        try:
            real = os.path.realpath(c)
        except OSError:
            continue
        if real not in seen and os.path.isdir(real):
            seen.add(real)
            roots.append(real)
    return roots


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only summary of the Claude Code sessions on this machine (numbers only).")
    ap.add_argument("--dir", action="append", help="a Claude Code projects folder (repeatable; default: the usual places, see the top of this file)")
    ap.add_argument("--only", help="only project folders whose name contains this text (case-insensitive; never printed back)")
    ap.add_argument("--since", help="only sessions that started on or after this day, YYYY-MM-DD (UTC)")
    a = ap.parse_args(argv)
    roots = [os.path.realpath(os.path.expanduser(d)) for d in a.dir] if a.dir else default_roots()
    roots = [r for r in roots if os.path.isdir(r)]
    if not roots:
        print("cc-stats: no Claude Code projects folder found here; pass --dir PATH "
              "(Windows: C:/Users/<you>/.claude/projects, from WSL: /mnt/c/Users/<you>/.claude/projects)", file=sys.stderr)
        return 2
    since = None
    if a.since:
        try:
            since = datetime.datetime.strptime(a.since, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            print("cc-stats: --since wants YYYY-MM-DD", file=sys.stderr)
            return 2
    only = a.only.lower() if a.only else None
    sessions, files, nbytes, skipped, left_out = [], 0, 0, 0, 0
    seen_uuids = set()
    for root in roots:
        for dp, dns, fns in os.walk(root):
            dns.sort()
            for fn in sorted(fns):
                if not fn.endswith(".jsonl"):
                    continue
                path = os.path.join(dp, fn)
                parts = os.path.relpath(path, root).split(os.sep)
                if only is not None and (len(parts) < 2 or only not in parts[0].lower()):
                    left_out += 1
                    continue
                is_sub = "subagents" in parts[:-1] or fn.startswith("agent-")
                try:
                    s = scan(path, is_sub, seen_uuids)
                    size = os.path.getsize(path)
                except Exception:           # one odd file must not cost the whole summary
                    skipped += 1
                    continue
                if since is not None and (s["start"] is None or s["start"] < since):
                    left_out += 1
                    continue
                files += 1
                nbytes += size
                sessions.append(s)
    print(summarize(sessions, files, nbytes, skipped, left_out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
