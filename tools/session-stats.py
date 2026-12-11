#!/usr/bin/env python3
"""session-stats.py: a read-only summary of the pi sessions on this machine.

  python3 tools/session-stats.py                      # ~/.pi/agent/sessions (or $PI_CODING_AGENT_DIR/sessions)
  python3 tools/session-stats.py --dir PATH           # another sessions folder
  python3 tools/session-stats.py --since 2026-12-01   # only sessions that started on or after this day (UTC)

Why: ROADMAP v4 (long tasks: compaction, hand-off) and the budget-guard thresholds should be judged on how pi is REALLY used,
not on the 8 benchmark tasks. This answers: how long are real sessions and runs, how big do prompts get, what does it cost, how
well does the cache hold, which tools run, how often does compaction happen, and how many real runs would have crossed the
budget-guard limits (soft 40k output tokens / 30 model calls / $1; hard 80k / 60 / $3 -- the numbers in extensions/budget-guard.ts).

Read-only: it opens the .jsonl files for reading, writes nothing, needs no network. It prints NUMBERS and names only: tool names,
model names, extension entry names, months. It never prints a message, a file path, a project name or a session id.

A "run" is what budget-guard calls one: everything pi does for one message you send (from a user message to the next one).
"""
import argparse
import collections
import datetime
import json
import math
import os
import sys
from pathlib import Path

ACTIVE_GAP_S = 300          # a gap between two entries longer than this is you being away, not pi working
SOFT = {"output": 40_000, "calls": 30, "usd": 1.0}      # extensions/budget-guard.ts LIMITS
HARD = {"output": 80_000, "calls": 60, "usd": 3.0}
PEAK_STEPS = (50_000, 100_000, 200_000, 500_000, 1_000_000)


def num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else 0.0


def iso(s):
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def new_run(ts):
    return {"calls": 0, "output": 0.0, "usd": 0.0, "tools": 0, "start": ts, "end": ts}


def scan(path):
    """One session file -> a dict of totals and its runs. Bad lines are counted, never fatal."""
    s = {"start": None, "end": None, "cwd": None, "forked": False, "bad": 0, "user": 0, "calls": 0, "input": 0.0, "output": 0.0,
         "cache_read": 0.0, "cache_write": 0.0, "usd": 0.0, "extra_usd": 0.0, "peak": 0.0, "compactions": [], "model_changes": 0,
         "models": collections.Counter(), "thinking": collections.Counter(), "stops": collections.Counter(), "tools": {}, "custom": collections.Counter(),
         "runs": [], "active_s": 0.0, "cache_calls": 0, "cache_low": 0, "shape_a": 0}
    last = None
    run = None
    started = False          # a model_change before the first user / assistant message is the model the session began with, not a switch
    with open(path, "rb") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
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
            ts = iso(e.get("timestamp"))
            if ts is not None:
                if last is not None and 0 <= ts - last <= ACTIVE_GAP_S:
                    s["active_s"] += ts - last
                last = ts
                s["start"] = ts if s["start"] is None else min(s["start"], ts)
                s["end"] = ts if s["end"] is None else max(s["end"], ts)
            if t == "session":
                s["cwd"] = e.get("cwd")
                s["forked"] = bool(e.get("parentSession"))
            elif t == "message":
                m = e.get("message")
                m = m if isinstance(m, dict) else {}
                role = m.get("role")
                started = started or role in ("user", "assistant")
                if role == "user":
                    s["user"] += 1
                    if run:
                        s["runs"].append(run)
                    run = new_run(ts)
                elif role == "assistant" and isinstance(m.get("usage"), dict):
                    u = m["usage"]
                    inp, out, cr, cw = num(u.get("input")), num(u.get("output")), num(u.get("cacheRead")), num(u.get("cacheWrite"))
                    usd = num((u.get("cost") or {}).get("total")) if isinstance(u.get("cost"), dict) else 0.0
                    prompt = inp + cr + cw
                    s["calls"] += 1
                    s["input"] += inp
                    s["output"] += out
                    s["cache_read"] += cr
                    s["cache_write"] += cw
                    s["usd"] += usd
                    s["peak"] = max(s["peak"], prompt)
                    if prompt > 0:
                        s["cache_calls"] += 1
                        s["cache_low"] += (cr / prompt) < 0.5
                    s["shape_a"] += (cr > 0 and int(cr) % 64 == 0)
                    s["models"][str(m.get("model"))] += 1
                    s["thinking"][str(m.get("thinkingLevel") or "-")] += 1
                    s["stops"][str(m.get("stopReason"))] += 1
                    if run is None:
                        run = new_run(ts)
                    run["calls"] += 1
                    run["output"] += out
                    run["usd"] += usd
                    run["end"] = ts if ts is not None else run["end"]
                elif role == "toolResult":
                    c = s["tools"].setdefault(str(m.get("toolName")), [0, 0])
                    c[0] += 1
                    c[1] += bool(m.get("isError"))
                    if isinstance(m.get("usage"), dict) and isinstance(m["usage"].get("cost"), dict):
                        s["extra_usd"] += num(m["usage"]["cost"].get("total"))     # nested model work, e.g. the delegate helper
                    if run:
                        run["tools"] += 1
                        run["end"] = ts if ts is not None else run["end"]
            elif t == "compaction":
                s["compactions"].append(num(e.get("tokensBefore")))
                if isinstance(e.get("usage"), dict) and isinstance(e["usage"].get("cost"), dict):
                    s["extra_usd"] += num(e["usage"]["cost"].get("total"))
            elif t in ("branch_summary", "usage"):
                if isinstance(e.get("usage"), dict) and isinstance(e["usage"].get("cost"), dict):
                    s["extra_usd"] += num(e["usage"]["cost"].get("total"))
            elif t == "model_change" and started:
                s["model_changes"] += 1
            elif t == "custom":
                s["custom"][str(e.get("customType"))] += 1
            elif t == "custom_message":
                s["custom"][str(e.get("customType")) + " (message)"] += 1
    if run:
        s["runs"].append(run)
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


def dist(xs, f=tok):
    if not xs:
        return "(none)"
    return "min %s | p25 %s | median %s | p75 %s | p90 %s | max %s" % tuple(f(pct(xs, p)) for p in (0, 25, 50, 75, 90, 100))


def mins(x):
    return "%.1f" % (x / 60.0)


def usd(x):
    return "$%.3f" % x if x < 10 else "$%.2f" % x


def summarize(sessions, files, nbytes, skipped=0):
    out = []
    p = out.append
    live = [s for s in sessions if s["calls"] > 0]
    starts = [s["start"] for s in sessions if s["start"]]
    day = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d")
    p("== pi sessions: %d files (%.1f MB), %d with at least one model call; %s .. %s (UTC); %d distinct projects; %d forks; %d unreadable lines%s =="
      % (files, nbytes / 1e6, len(live), day(min(starts)) if starts else "-", day(max(starts)) if starts else "-",
         len({s["cwd"] for s in sessions if s["cwd"]}), sum(s["forked"] for s in sessions), sum(s["bad"] for s in sessions),
         "; %d files skipped (could not be read)" % skipped if skipped else ""))
    if not live:
        p("nothing to summarise: no session has a model call")
        return "\n".join(out)
    runs = [r for s in live for r in s["runs"] if r["calls"] > 0]
    p("")
    p("-- per session (%d sessions with model calls) --" % len(live))
    p("  you sent (messages)      %s" % dist([s["user"] for s in live], lambda v: "%d" % round(v)))
    p("  model calls              %s" % dist([s["calls"] for s in live], lambda v: "%d" % round(v)))
    p("  wall minutes             %s" % dist([(s["end"] - s["start"]) if s["start"] and s["end"] else 0 for s in live], mins))
    p("  active minutes (gaps <= %d min) %s" % (ACTIVE_GAP_S // 60, dist([s["active_s"] for s in live], mins)))
    p("  peak prompt tokens       %s" % dist([s["peak"] for s in live]))
    p("  output tokens            %s" % dist([s["output"] for s in live]))
    p("  cost (incl. compaction/helper) %s" % dist([s["usd"] + s["extra_usd"] for s in live], usd))
    p("  sessions whose peak prompt reached: " + ", ".join("%s: %d" % (tok(v), sum(s["peak"] >= v for s in live)) for v in PEAK_STEPS))
    comp = [(s, c) for s in live for c in s["compactions"]]
    p("  compaction: %d events in %d sessions; tokens before compaction %s" % (len(comp), sum(1 for s in live if s["compactions"]),
                                                                              dist([c for _, c in comp]) if comp else "(none)"))
    p("")
    p("-- per run (one run = everything for one message you sent; %d runs with model calls) --" % len(runs))
    p("  model calls              %s" % dist([r["calls"] for r in runs], lambda v: "%d" % round(v)))
    p("  output tokens            %s" % dist([r["output"] for r in runs]))
    p("  cost                     %s" % dist([r["usd"] for r in runs], usd))
    p("  wall minutes             %s" % dist([(r["end"] - r["start"]) if r["start"] is not None and r["end"] is not None else 0 for r in runs], mins))
    for name, lim in (("budget-guard SOFT", SOFT), ("budget-guard HARD", HARD)):
        by = {k: sum(1 for r in runs if r[kk] >= lim[k]) for k, kk in (("output", "output"), ("calls", "calls"), ("usd", "usd"))}
        anyc = sum(1 for r in runs if r["output"] >= lim["output"] or r["calls"] >= lim["calls"] or r["usd"] >= lim["usd"])
        p("  %s (output >= %s, calls >= %d, cost >= $%g): %d runs (%.1f%%); by output %d, by calls %d, by cost %d"
          % (name, tok(lim["output"]), lim["calls"], lim["usd"], anyc, 100.0 * anyc / len(runs), by["output"], by["calls"], by["usd"]))
    long_ = [r for r in runs if r["start"] is not None and r["end"] is not None and r["end"] - r["start"] >= 600]
    p("  runs of 10 minutes or more: %d (with at most 5 model calls: %d; long waits on a tool or on you show up here)"
      % (len(long_), sum(1 for r in long_ if r["calls"] <= 5)))
    top = sorted(runs, key=lambda r: -r["usd"])[:5]
    p("  the 5 costliest runs: " + "; ".join("%s calls, %s output, %s" % (r["calls"], tok(r["output"]), usd(r["usd"])) for r in top))
    p("")
    p("-- tokens, cache, cost (all sessions) --")
    inp, outp = sum(s["input"] for s in live), sum(s["output"] for s in live)
    cr, cw = sum(s["cache_read"] for s in live), sum(s["cache_write"] for s in live)
    prompt = inp + cr + cw
    p("  input (uncached) %s, cache read %s, cache write %s, output %s; cache hit rate %.1f%% of prompt tokens"
      % (tok(inp), tok(cr), tok(cw), tok(outp), 100.0 * cr / prompt if prompt else 0.0))
    cc = sum(s["cache_calls"] for s in live)
    p("  calls with a cache hit under 50%%: %d of %d (%.1f%%); cache read a multiple of 64 tokens: %d of %d calls"
      % (sum(s["cache_low"] for s in live), cc, 100.0 * sum(s["cache_low"] for s in live) / cc if cc else 0.0,
         sum(s["shape_a"] for s in live), sum(s["calls"] for s in live)))
    tot = sum(s["usd"] for s in live)
    p("  cost: %s in model calls + %s in compaction / summaries / helpers" % (usd(tot), usd(sum(s["extra_usd"] for s in live))))
    p("")
    p("-- tools (results) --")
    tools = collections.defaultdict(lambda: [0, 0])
    for s in live:
        for k, (c, er) in s["tools"].items():
            tools[k][0] += c
            tools[k][1] += er
    allc = sum(c for c, _ in tools.values())
    for k, (c, er) in sorted(tools.items(), key=lambda kv: -kv[1][0])[:12]:
        p("  %-22s %6d calls (%4.1f%%), %5.1f%% came back as an error" % (k[:22], c, 100.0 * c / allc if allc else 0.0, 100.0 * er / c if c else 0.0))
    if len(tools) > 12:
        p("  (%d more tools)" % (len(tools) - 12))
    p("")
    p("-- models, thinking levels, stop reasons, extension entries --")
    models, think, custom, stops = collections.Counter(), collections.Counter(), collections.Counter(), collections.Counter()
    for s in live:
        models.update(s["models"])
        think.update(s["thinking"])
        stops.update(s["stops"])
    for s in sessions:
        custom.update(s["custom"])
    p("  models (calls): " + ", ".join("%s %d" % (k[:40], v) for k, v in models.most_common(6)) + "; model switches after the first message: %d" % sum(s["model_changes"] for s in live))
    p("  thinking levels (calls): " + ", ".join("%s %d" % (k, v) for k, v in think.most_common()))
    p("  stop reasons (calls): " + ", ".join("%s %d" % (k, v) for k, v in stops.most_common()) + "  (error / aborted / length are the ones to look at)")
    p("  extension entries: " + (", ".join("%s %d" % (k[:30], v) for k, v in custom.most_common(10)) or "(none)"))
    p("")
    p("-- by month (UTC, by the month a session started) --")
    months = collections.OrderedDict()
    for s in sorted(live, key=lambda s: s["start"] or 0):
        k = datetime.datetime.fromtimestamp(s["start"], datetime.timezone.utc).strftime("%Y-%m") if s["start"] else "?"
        m = months.setdefault(k, [0, 0, 0.0])
        m[0] += 1
        m[1] += len([r for r in s["runs"] if r["calls"] > 0])
        m[2] += s["usd"] + s["extra_usd"]
    for k, (n, r, c) in months.items():
        p("  %s  %4d sessions, %5d runs, %s" % (k, n, r, usd(c)))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only summary of the pi sessions on this machine (numbers only).")
    ap.add_argument("--dir", help="sessions folder (default: $PI_CODING_AGENT_DIR/sessions or ~/.pi/agent/sessions)")
    ap.add_argument("--since", help="only sessions that started on or after this day, YYYY-MM-DD (UTC)")
    a = ap.parse_args(argv)
    root = Path(a.dir).expanduser() if a.dir else Path(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent").expanduser() / "sessions"
    if not root.is_dir():
        print("session-stats: no sessions folder here (%s)" % ("the --dir you gave" if a.dir else "the default one"), file=sys.stderr)
        return 2
    since = None
    if a.since:
        try:
            since = datetime.datetime.strptime(a.since, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            print("session-stats: --since wants YYYY-MM-DD", file=sys.stderr)
            return 2
    sessions, files, nbytes, skipped = [], 0, 0, 0
    for dp, _dns, fns in os.walk(str(root)):
        for fn in sorted(fns):
            if not fn.endswith(".jsonl"):
                continue
            path = os.path.join(dp, fn)
            try:
                s = scan(path)
                size = os.path.getsize(path)
            except Exception:           # one odd file must not cost the whole summary
                skipped += 1
                continue
            if since is not None and (s["start"] is None or s["start"] < since):
                continue
            files += 1
            nbytes += size
            sessions.append(s)
    print(summarize(sessions, files, nbytes, skipped))
    return 0


if __name__ == "__main__":
    sys.exit(main())
