#!/usr/bin/env python3
"""tools/acceptance-summary.py - read the arena's result rows of an acceptance run and say, in numbers and in plain words, whether pinew is
worse than plain pi.  Reads files only; no network, no model calls, nothing is written.

    python3 tools/acceptance-summary.py                              # every acc2-* label under bench/arena/runs (the interleaved run)
    python3 tools/acceptance-summary.py --label acc-base1 --label acc-pinew --label acc-base2     # chosen labels
    python3 tools/acceptance-summary.py --pack FILE.txt              # the .txt that `arena.py pack` wrote (its data sections hold the rows)
    python3 tools/acceptance-summary.py --pack A.txt B.txt           # two rounds pooled (only when model, route and pi version are the same)
    python3 tools/acceptance-summary.py --rows A.jsonl.gz B.jsonl    # raw row files, e.g. docs/evidence/acceptance-20261202-seq/

Why this exists (FACTS N1): the arena's own W/T/L board compares medians of 3 against a tie band of 15-20 %, but two identical arms of
the same real gateway differ by more than that (cost CV 43 %), and the first acceptance run put its three batches one after the other, so
a slow stretch of the gateway fell into one arm.  This tool instead reports, per metric,
  * the geometric-mean RATIO pinew / baseline over all tasks (every run divided by its own task's baseline median) with a 90 % bootstrap
    interval, and judges it against the arena's tie band (cost 15 %, wall 20 %, uncached tokens 20 %);
  * cache health (cliffs: a request that missed most of the prefix the previous request had just written; cold starts of repetition 2
    and 3, which should hit the cache of the repetition before);
  * with two or more baseline batches of the same task: whether pinew lies inside the range the baselines span (drift), per task.
Blocks printed for reading only, which never change the verdict (FACTS N12-N14, N30, N31, N38, N39): the local overhead of pinew (start-up
and the time outside the model and the tools), the decode speed of each arm (output tokens per LLM second; a warning when the two arms were
not served at a similar speed, because then the wall-clock ratios and the time-outs are partly about the gateway), what ran (the payload
fingerprint of the pinew rows, the layout of the system prompt, the size of the first request and the shape of its cache read; a warning
when pooled rows disagree, or when one arm was served in another cache shape than the other, because then the ratios mix different things),
a robustness table (how far each ratio moves when one task, or the timed-out runs, are left out) and, only when a run sat still, a stalls
block (what the agent was waiting for; a stall, no event for a minute, is told apart from a runaway, which keeps streaming until the limit).
Verdict rules (docs/ACCEPTANCE.md): OK = the interval's upper end is within 1 + 2 x band; WORSE = its lower end is above 1 + band;
otherwise UNSURE (too noisy to tell).  Overall: 通过 = pass rate fine, nothing WORSE and nothing UNSURE; 再看看 = nothing WORSE but
something UNSURE; 不通过 = something WORSE.
"""
import argparse
import glob
import gzip
import json
import math
import os
import random
import re
import statistics as st
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNS = REPO / "bench" / "arena" / "runs"

# metric key -> (label, extractor, band, judged?)   band = the arena's default tie band (bench/arena/arena_report.py METRICS)
def _rest_unc(r):
    s = r.get("series") or []
    return sum(x[3] for x in s[1:]) + 1          # +1: a run whose later requests were all cache hits must not divide by zero


METRICS = [
    ("cost", "cost (USD)", lambda r: r.get("cost_usd"), 0.15, True),
    ("wall", "wall seconds", lambda r: r.get("wall_s"), 0.20, True),
    ("rest", "uncached input tokens after the 1st request", _rest_unc, 0.20, True),
    ("calls", "LLM calls", lambda r: len(r.get("series") or []) or None, 0.15, True),
    ("prompt", "total prompt tokens", lambda r: (r.get("tokens") or {}).get("prompt_total"), 0.15, True),
    ("out", "output tokens", lambda r: (r.get("tokens") or {}).get("output"), 0.20, True),
    ("first", "first-request prompt tokens (the AGENTS.md rules, by design)", lambda r: (r.get("first_req") or {}).get("prompt_total"), 0.05, False),
]


STALL_S = 60               # seconds; a run whose last event came this long before its end sat still (bench/arena/arena_core.py STALL_SILENT_S writes the record)
STALL_OLD_IDLE_S = 300     # rows from before v2.0.3 keep no event times; only an idle stretch (wall minus start-up, model, tools) this long is called a probable stall


# ------------------------------------------------------------------------------------------------------------- reading
def _opener(path):
    return gzip.open(path, "rt", encoding="utf-8") if str(path).endswith(".gz") else open(path, encoding="utf-8", errors="replace")


def rows_from_pack(path):
    out, cur = [], None
    with _opener(path) as f:
        for ln in f:
            ln = ln.rstrip("\n")
            m = re.match(r"^== data: run label (\S+) results\.jsonl", ln)
            if m:
                cur = m.group(1)
            elif ln.startswith("####"):
                cur = None
            elif cur and ln.startswith("{"):
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    pass
    return out


def rows_from_jsonl(path):
    out = []
    with _opener(path) as f:
        for ln in f:
            ln = ln.strip()
            if ln.startswith("{"):
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    pass
    return out


def rows_from_label(runs_dir, label):
    f = Path(runs_dir) / label / "results.jsonl"
    if f.is_file():
        return rows_from_jsonl(f)
    out = []
    for p in sorted(glob.glob(os.path.join(str(runs_dir), label, "*", "result.json"))):
        try:
            out.append(json.loads(Path(p).read_text(encoding="utf-8")))
        except ValueError:
            pass
    return out


def clean(rows):
    """Newest attempt per (label, run id); an arm: pinew when a pinew overlay was loaded, else base."""
    best = {}
    for r in rows:
        k = (r.get("label"), r.get("run_id"))
        if k not in best or r.get("attempt", 1) > best[k].get("attempt", 1):
            best[k] = r
    out = []
    for r in best.values():
        if not r.get("series") or not r.get("tokens"):
            continue                                   # an infra failure that never reached the model: nothing to compare
        r = dict(r)
        r["arm"] = "pinew" if (r.get("variant") or {}).get("pi_overlay_sha") else "base"
        out.append(r)
    return sorted(out, key=lambda r: (r.get("started_at") or "", r.get("seq") or 0))


# ------------------------------------------------------------------------------------------------------------- numbers
def med(xs):
    xs = [x for x in xs if x is not None]
    return st.median(xs) if xs else None


def _logs(rows, tasks, f):
    """(pinew, base): the log of every run's value divided by its own task's baseline median."""
    lp, lb = [], []
    for t in tasks:
        base = [f(r) for r in rows if r["task"] == t and r["arm"] == "base"]
        base = [x for x in base if x is not None]
        if not base:
            continue
        m = st.median(base)
        if not m or m <= 0:
            continue
        for r in rows:
            if r["task"] != t:
                continue
            v = f(r)
            if v is None or v <= 0:
                continue
            (lp if r["arm"] == "pinew" else lb).append(math.log(v / m))
    return lp, lb


def point_ratio(rows, tasks, f):
    """The geometric-mean ratio pinew/base without an interval (for the robustness table); None when an arm has fewer than 2 runs."""
    lp, lb = _logs(rows, tasks, f)
    if len(lp) < 2 or len(lb) < 2:
        return None
    return math.exp(st.mean(lp) - st.mean(lb))


def ratio_table(rows, tasks, rng, boot=4000):
    """metric -> (point, lo, hi, n_pinew, n_base): geometric-mean ratio pinew/base, runs normalised by their task's baseline median."""
    res = {}
    for key, _label, f, _band, _judged in METRICS:
        lp, lb = _logs(rows, tasks, f)
        if len(lp) < 2 or len(lb) < 2:
            continue
        est = math.exp(st.mean(lp) - st.mean(lb))
        bs = sorted(math.exp(st.mean([rng.choice(lp) for _ in lp]) - st.mean([rng.choice(lb) for _ in lb])) for _ in range(boot))
        res[key] = (est, bs[int(0.05 * boot)], bs[int(0.95 * boot) - 1], len(lp), len(lb))
    return res


def judge(point, lo, hi, band):
    if lo > 1 + band:
        return "WORSE"
    if hi <= 1 + 2 * band:
        return "OK"
    return "UNSURE"


def real_cliffs(r):
    """The cache cliffs of a row without the artefact of a cut-off last request (FACTS N19): when the budget guard or a timeout aborts a
    request before the gateway reports its usage, the series ends with an all-zero entry (prompt 0, cache_read 0) and the arena's cliff
    finder reads that as a full loss of the cache.  Nothing was measured there, so it is no cliff."""
    series = r.get("series") or []
    keep = []
    for c in r.get("cliffs") or []:
        i = (c.get("call") or 0) - 1
        if 0 <= i < len(series) and not series[i][0]:
            continue
        keep.append(c)
    return keep


def measured_requests(r):
    """The requests of a row that came back with usage numbers (a cut-off last request has none)."""
    return sum(1 for e in r["series"] if e[0])


def cache_health(rows):
    out = {}
    for arm in ("base", "pinew"):
        rs = [r for r in rows if r["arm"] == arm]
        if not rs:
            continue
        reqs = sum(measured_requests(r) for r in rs)
        cliffs = sum(len(real_cliffs(r)) for r in rs)
        late = [r for r in rs if r.get("rep", 1) >= 2]
        cold = [r for r in late if (r.get("first_req") or {}).get("hit_rate", 1) < 0.5]
        artefact = lambda r: sum(c.get("lost") or 0 for c in (r.get("cliffs") or []) if c not in real_cliffs(r))
        out[arm] = dict(runs=len(rs), requests=reqs, cliff_requests=cliffs, cliff_runs=sum(1 for r in rs if real_cliffs(r)),
                        lost=sum(max(0, (r.get("lost_tokens") or 0) - artefact(r)) for r in rs), late=len(late), cold=len(cold),
                        hit=st.mean(r["cache_hit_rate"] for r in rs if r.get("cache_hit_rate") is not None),
                        lat=med([r["llm_s"] / max(1, len(r["series"])) for r in rs if r.get("llm_s") is not None]))
    return out


def fmt(x, spec="%.3g"):
    return "-" if x is None else spec % x


def idle_s(r):
    """The seconds of a run that were neither start-up, model nor tools (the arena's own split of the wall time); None when a number is missing."""
    if r.get("wall_s") is None or r.get("llm_s") is None:
        return None
    return r["wall_s"] - (r.get("startup_s") or 0) - (r.get("llm_s") or 0) - (r.get("tool_s") or 0)


def overhead_lines(arms):
    """The local, systematic part of the wall time (FACTS N12): start-up and whatever is neither start-up, model nor tools."""
    out = []
    su = {a: med([r.get("startup_s") for r in arms[a]]) for a in arms}
    if su["base"] is not None and su["pinew"] is not None:
        out.append("start-up per run (median):    plain pi %.2f s | pinew %.2f s   (%+.2f s)" % (su["base"], su["pinew"], su["pinew"] - su["base"]))
    oth = {a: med([idle_s(r) for r in arms[a]]) for a in arms}
    if oth["base"] is not None and oth["pinew"] is not None:
        out.append("time outside start-up, model and tools per run (median):   plain pi %.2f s | pinew %.2f s" % (oth["base"], oth["pinew"]))
    return out


SPEED_MIN_OUT = 2000      # output tokens; a shorter run is dominated by the wait for the first token, not by decoding
SPEED_WARN = 1.5          # the arms' median decode speeds differ by this factor or more -> warn


def speed_lines(arms):
    """Decode speed = output tokens per LLM second over the runs with at least SPEED_MIN_OUT output tokens (for reading, not judged).  The two
    arms should be served at about the same speed.  When they are not, the wall-clock ratio and the time-outs of the run say more about the
    gateway than about pinew: in the p05 replication plain pi decoded at a median of 45 tokens/s and pinew at 109 (FACTS N30), and no
    earlier round had a gap like that, so nothing in the summary showed it."""
    sp = {}
    for a in ("base", "pinew"):
        sp[a] = [(r["tokens"]["output"]) / r["llm_s"] for r in arms[a]
                 if ((r.get("tokens") or {}).get("output") or 0) >= SPEED_MIN_OUT and (r.get("llm_s") or 0) > 0]
    if not sp["base"] or not sp["pinew"]:
        return []
    mb, mp = st.median(sp["base"]), st.median(sp["pinew"])
    out = ["output tokens per LLM second (runs with >= %d output tokens; median, range):   plain pi %.0f (n=%d, %.0f-%.0f) | pinew %.0f (n=%d, %.0f-%.0f)" % (
        SPEED_MIN_OUT, mb, len(sp["base"]), min(sp["base"]), max(sp["base"]), mp, len(sp["pinew"]), min(sp["pinew"]), max(sp["pinew"]))]
    gap = max(mb, mp) / min(mb, mp)
    if gap >= SPEED_WARN:
        out.append("WARNING: the two arms were served at different speeds (%s decoded %.1fx faster). The wall-clock ratio and the time-outs of these rows "
                   "are then partly about the gateway, not about pinew; read them with that in mind (FACTS N30)." % ("pinew" if mp > mb else "plain pi", gap))
    return out


FIRST_REQ_SPREAD = 8       # tokens; the first request of one arm and task should be the same number every time (plain pi moved by 1 in the p05 rounds)
SHAPE_GAP = 0.5            # the arms' shares of runs in cache shape B differ by this much or more -> warn (12-06: 0 % against 100 %; every other round: under 0.3)


def cache_shape(first_req):
    """The shape of a run's first request in the cache (FACTS N39): 'A' = the cache read is a multiple of 64 tokens (0 included), 'B' = it is not
    (token-exact, or a cold start of about 186-189 tokens); None = the row does not record it."""
    cr = (first_req or {}).get("cache_read")
    if not isinstance(cr, (int, float)):
        return None
    return "A" if int(cr) % 64 == 0 else "B"


def _shape_note(vals):
    """'2,056 A x6, 2,123 B x16' for the size groups of one arm and task ({size: [(label, shape)]}); '' when no row records its cache read."""
    parts = []
    for n, v in sorted(vals.items()):
        cnt = {}
        for _lb, sh in v:
            if sh:
                cnt[sh] = cnt.get(sh, 0) + 1
        parts += ["%s %s x%d" % (_k(n), sh, c) for sh, c in sorted(cnt.items())]
    return ", ".join(parts)


def _k(n):
    return "{:,}".format(int(n))


def _sections(d):
    return " / ".join("%s %s" % (k, _k(v)) for k, v in sorted(d.items()))


def what_ran_lines(rows, arms):
    """What the rows say about WHAT ran, for reading (FACTS N31): which pinew payload (content fingerprint of the folders pi loads by path; the
    overlay digest only covers settings.json and AGENTS.md), how the system prompt is laid out (characters per section) and how big the first
    request is.  Pooled rows that disagree on any of it were not the same thing, whatever the ratios say.  Rows from before v2.0.1 carry
    no fingerprint and no section sizes; that is said, not guessed."""
    out = []
    pin = arms["pinew"]
    shas = {}
    for r in pin:
        v = r.get("variant") or {}
        if v.get("payload_sha"):
            shas.setdefault(v["payload_sha"], []).append(r)
    if not shas:
        out.append("payload fingerprint: not recorded in these rows (rounds before v2.0.1 did not store it, and the overlay digest does not cover "
                   "the extensions, prompts and skills pi loads by path: 'same digest' is not 'same payload', FACTS N31)")
    else:
        n_have = sum(len(v) for v in shas.values())
        if len(shas) == 1:
            sha, rs = next(iter(shas.items()))
            parts = (rs[0].get("variant") or {}).get("payload_parts") or {}
            out.append("payload fingerprint of the pinew rows: %s (%s) in %d of %d rows%s" % (
                sha, ", ".join("%s %s" % kv for kv in sorted(parts.items())), n_have, len(pin),
                "" if n_have == len(pin) else "; the other %d carry none (older rounds)" % (len(pin) - n_have)))
        else:
            out.append("WARNING: the pinew rows carry %d different payload fingerprints, so they did not all run the same pinew; pooled ratios mix payloads (FACTS N31):" % len(shas))
            allparts = [((rs[0].get("variant") or {}).get("payload_parts") or {}) for rs in shas.values()]
            for sha, rs in sorted(shas.items(), key=lambda kv: -len(kv[1])):
                labels = sorted({r["label"] for r in rs})
                out.append("    %s: %d rows, batches %s%s" % (sha, len(rs), ", ".join(labels[:3]), " ..." if len(labels) > 3 else ""))
            names = sorted({k for p in allparts for k in p})
            differ = [k for k in names if len({p.get(k) for p in allparts}) > 1]
            if differ:
                out.append("    folders that differ: %s" % ", ".join(differ))
    layouts = {}
    for a in ("base", "pinew"):
        sig = {}
        for r in arms[a]:
            if r.get("system_sections"):
                sig.setdefault(tuple(sorted(r["system_sections"].items())), []).append(r)
        layouts[a] = sig
    name = {"base": "plain pi", "pinew": "pinew"}
    for a in ("base", "pinew"):
        sig = layouts[a]
        if not sig:
            continue
        if len(sig) == 1:
            (k, rs), = sig.items()
            out.append("system prompt, %s (characters per section, %d rows): %s" % (name[a], len(rs), _sections(dict(k))))
        else:
            out.append("WARNING: the %s rows show %d different system prompt layouts (FACTS N31):" % (name[a], len(sig)))
            for k, rs in sorted(sig.items(), key=lambda kv: -len(kv[1])):
                out.append("    %d rows, batches %s: %s" % (len(rs), ", ".join(sorted({r["label"] for r in rs})[:3]), _sections(dict(k))))
    if len(layouts["base"]) == 1 and len(layouts["pinew"]) == 1:
        b, p = dict(next(iter(layouts["base"]))), dict(next(iter(layouts["pinew"])))
        diff = ["%s %+d" % (k, p.get(k, 0) - b.get(k, 0)) for k in sorted(set(b) | set(p)) if p.get(k, 0) != b.get(k, 0)]
        out.append("pinew minus plain pi, characters: %s" % (", ".join(diff) if diff else "no difference"))
    ub = {r.get("first_user_chars") for r in arms["base"] if r.get("first_user_chars") is not None}
    up = {r.get("first_user_chars") for r in arms["pinew"] if r.get("first_user_chars") is not None}
    if ub and up and ub != up:
        out.append("WARNING: the first user message has different lengths in the two arms (plain pi %s, pinew %s characters): they were not asked the same thing."
                   % (", ".join(_k(x) for x in sorted(ub)), ", ".join(_k(x) for x in sorted(up))))
    shape = {a: {"A": 0, "B": 0} for a in ("base", "pinew")}
    for a in shape:
        for r in arms[a]:
            sh = cache_shape(r.get("first_req"))
            if sh:
                shape[a][sh] += 1
    if all(sum(shape[a].values()) for a in shape):
        out.append("cache read of the first request, by shape (A = a multiple of 64 tokens, B = not: token-exact or a cold start; FACTS N39): "
                   "plain pi A %d / B %d | pinew A %d / B %d" % (shape["base"]["A"], shape["base"]["B"], shape["pinew"]["A"], shape["pinew"]["B"]))
        share = {a: shape[a]["B"] / float(sum(shape[a].values())) for a in shape}
        if abs(share["base"] - share["pinew"]) >= SHAPE_GAP:
            out.append("WARNING: the arms were served in different cache shapes (B in %.0f%% of the plain pi runs, %.0f%% of the pinew runs). In the 12-06 "
                       "round one arm was all A and slow, the other all B and fast, so the wall-clock ratios and the time-outs of these rows may be about "
                       "the route, not about pinew (FACTS N30, N39)." % (100 * share["base"], 100 * share["pinew"]))
    for a in ("base", "pinew"):
        for t in sorted({r["task"] for r in arms[a]}):
            vals = {}
            for r in arms[a]:
                n = (r.get("first_req") or {}).get("prompt_total")
                if r["task"] == t and n:
                    vals.setdefault(n, []).append((r["label"], cache_shape(r.get("first_req"))))
            if vals and max(vals) - min(vals) > FIRST_REQ_SPREAD:
                note = _shape_note(vals)
                out.append("WARNING: the first request of %s on %s is not the same size every time: %s tokens (%s); something in what is sent changed "
                           "between batches, or the gateway counts differently (FACTS N31).%s" % (
                               name[a], t, " / ".join("%s x%d" % (_k(n), len(v)) for n, v in sorted(vals.items())),
                               "section sizes agree, so it is not the system prompt text" if len(layouts[a]) == 1 else
                               "no section sizes in these rows" if not layouts[a] else "the section sizes differ too",
                               (" Cache shape of those first requests (FACTS N39): %s." % note) if note else ""))
    return out


def stall_of(r):
    """What a row says about a run that sat still, or None (FACTS N38).  Rows from v2.0.3 on carry `stall`, a record the arena writes when pi sent
    no event for STALL_S seconds before the run ended or the run timed out: kind 'stall' = silent for STALL_S or more, 'active' = it timed out
    while events were still flowing (a runaway, not a stall).  A row with no event times (written before v2.0.3) can only say 'probable', when
    an idle stretch of STALL_OLD_IDLE_S seconds or more is left after start-up, model and tools: the other 247 runs of five rounds never idled
    for more than 153 s, the one that idled for 816 s timed out."""
    s = r.get("stall")
    if s:
        return dict(s, kind="stall" if (s.get("silent_s") or 0) >= STALL_S else "active")
    if r.get("last_event_s") is None:
        idle = idle_s(r)
        if idle is not None and idle >= STALL_OLD_IDLE_S:
            return {"kind": "probable", "idle_s": round(idle, 1)}
    return None


def timeout_note(r):
    """A few words for the 'timed-out runs' line: did the run sit still or keep going until the limit?"""
    s = stall_of(r)
    if not s:
        return ""
    if s["kind"] == "stall":
        return ", stalled: no event for the last %.0f s" % s["silent_s"]
    if s["kind"] == "active":
        return ", still sending events at the limit"
    return ", probably stalled: %.0f s idle" % s["idle_s"]


def stall_lines(rows):
    """One entry per run that sat still (FACTS N38): when the events stopped, which tool call never ended, whether the model was still answering,
    and the last events.  Empty when no run did.  A runaway (timed out with events still flowing) is no stall and is not listed here."""
    out = []
    for r in rows:
        s = stall_of(r)
        if not s or s["kind"] == "active":
            continue
        who = "%s %s r%s (%s)" % (r["arm"], r["task"], r.get("rep"), r.get("label"))
        end = ("timed out at %.0f s" % (r.get("wall_s") or 0)) if r.get("timed_out") else ("ended by itself at %.0f s" % (r.get("wall_s") or 0))
        if s["kind"] == "probable":
            out.append("%s, %s: this row keeps no event times (written before v2.0.3), but %.0f s of the run were neither start-up, model nor tools; "
                       "probably a stall, and what it waited for was not recorded" % (who, end, s["idle_s"]))
            continue
        out.append("%s, %s: no event for %.0f s after the one at %.0f s" % (who, end, s["silent_s"], s["last_event_s"]))
        ot = s.get("open_tools") or []
        waits = ["%s `%s` (started at %s s)" % (o.get("tool"), o.get("arg") or "", "?" if o.get("t") is None else "%.0f" % o["t"]) for o in ot]
        if s.get("llm_open"):
            since = s.get("llm_open_since")
            waits.append("an answer of the model (open since %s s%s)" % ("?" if since is None else "%.0f" % since,
                                                                       ", %d streaming deltas arrived after the last listed event" % s["updates_after"] if s.get("updates_after") else ""))
        out.append("    never ended: %s" % ("; ".join(waits) if waits else "nothing: no tool call and no model answer was open"))
        evs = s.get("events") or []
        out.append("    last events: %s" % (", ".join("%s %s%s" % ("?" if e[0] is None else "%.1f" % e[0], e[1], "(%s)" % e[2] if e[2] else "") for e in evs) or "-"))
    return out


def robustness_lines(rows, tasks):
    """Look, do not judge: how far each judged ratio moves when one task, or the timed-out runs, are left out (FACTS N13)."""
    timed = [r for r in rows if r.get("timed_out")]
    out = ["%-6s %6s   %-44s %s" % ("metric", "all", "leaving one task out: lowest .. highest", "without timed-out runs" if timed else "")]
    for key, _label, f, _band, judged in METRICS:
        if not judged:
            continue
        allr = point_ratio(rows, tasks, f)
        if allr is None:
            continue
        outs = []
        for t in tasks:
            v = point_ratio([r for r in rows if r["task"] != t], [x for x in tasks if x != t], f)
            if v is not None:
                outs.append((v, t))
        if not outs:
            continue
        lo, hi = min(outs), max(outs)
        wo = point_ratio([r for r in rows if not r.get("timed_out")], tasks, f) if timed else None
        out.append("%-6s %6.2f   %.2f (without %-4s) .. %.2f (without %-4s)   %s" % (key, allr, lo[0], lo[1], hi[0], hi[1], "" if wo is None else "%.2f" % wo))
    if timed:
        out.append("timed-out runs: " + ", ".join("%s %s r%s (%.0f s%s)" % (r["arm"], r["task"], r.get("rep"), r.get("wall_s") or 0, timeout_note(r)) for r in timed)
                   + "   (real results; but one runaway run moves a ratio by about 10 %)")
    return out


# ------------------------------------------------------------------------------------------------------------- report
def report(rows):
    L = []
    add = L.append
    tasks = sorted({r["task"] for r in rows})
    labels = []
    for r in rows:
        if r["label"] not in labels:
            labels.append(r["label"])
    arms = {a: [r for r in rows if r["arm"] == a] for a in ("base", "pinew")}
    vers = sorted({str(r.get("agent_version")) for r in rows})
    models = sorted({str(r.get("model")) for r in rows})
    add("pinew acceptance summary: %d runs (%d plain pi, %d pinew), %d tasks, %d batches (labels)" % (len(rows), len(arms["base"]), len(arms["pinew"]), len(tasks), len(labels)))
    add("pi %s, model %s, thinking %s; real gateway; cost recomputed by the arena from tokens" % (", ".join(vers), ", ".join(models), ", ".join(sorted({str(r.get('thinking_level')) for r in rows}))))
    if len(vers) > 1 or len(models) > 1:
        add("WARNING: more than one model or pi version in these rows. A different model id is a different route on the gateway (cache, speed); "
            "rows of different routes must not be pooled into one verdict.")
    if not arms["base"] or not arms["pinew"]:
        add("need runs of both arms to compare (found plain pi: %d, pinew: %d)" % (len(arms["base"]), len(arms["pinew"])))
        return "\n".join(L), None
    add("")
    add("== batches in time order ==")
    add("%-22s %-5s %4s %9s %5s %8s %8s %7s %9s" % ("label", "arm", "runs", "start UTC", "pass", "cost $", "wall s", "cliffs", "s/request"))
    for lb in labels:
        rs = [r for r in rows if r["label"] == lb]
        add("%-22s %-5s %4d %9s %2d/%-2d %8.4f %8.0f %7d %9.1f" % (
            lb, rs[0]["arm"], len(rs), (rs[0].get("started_at") or "")[11:16], sum(1 for r in rs if r["pass"]), len(rs), sum(r["cost_usd"] for r in rs),
            sum(r["wall_s"] for r in rs), sum(len(real_cliffs(r)) for r in rs), med([r["llm_s"] / max(1, len(r["series"])) for r in rs if r.get("llm_s") is not None]) or 0))
    add("")
    add("== per task: median over the runs of each arm (base | pinew) ==")
    add("%-4s %7s %-19s %-19s %-17s %-15s" % ("task", "pass", "cost $", "wall s", "uncached after 1st", "LLM calls"))
    for t in tasks:
        b = [r for r in rows if r["task"] == t and r["arm"] == "base"]
        p = [r for r in rows if r["task"] == t and r["arm"] == "pinew"]
        if not b or not p:
            continue
        def pair(f, spec):
            return ("%s | %s" % (fmt(med([f(r) for r in b]), spec), fmt(med([f(r) for r in p]), spec)))
        add("%-4s %3d/%-3d %-19s %-19s %-17s %-15s" % (
            t, sum(1 for r in p if r["pass"]), len(p), pair(lambda r: r["cost_usd"], "%.5f"), pair(lambda r: r["wall_s"], "%.0f"),
            pair(_rest_unc, "%.0f"), pair(lambda r: len(r["series"]), "%.0f")))
    add("")
    rng = random.Random(7)
    rt = ratio_table(rows, tasks, rng)
    add("== pinew / plain pi: geometric-mean ratio over all runs, 90% bootstrap interval (1.00 = no difference) ==")
    add("%-52s %6s %17s %6s  %s" % ("metric", "ratio", "interval", "band", "judgement"))
    verdicts = {}
    for key, label, _f, band, judged in METRICS:
        if key not in rt:
            continue
        est, lo, hi, _np, _nb = rt[key]
        j = judge(est, lo, hi, band) if judged else "design"
        verdicts[key] = j
        add("%-52s %6.2f %7.2f .. %-6.2f %5.0f%%  %s" % (label[:52], est, lo, hi, 100 * band, j))
    add("")
    ch = cache_health(rows)
    add("== cache health ==")
    add("%-6s %5s %9s %13s %11s %15s %8s %10s" % ("arm", "runs", "requests", "cliff runs", "cliffs/100", "cold rep>=2", "hit %", "s/request"))
    for arm in ("base", "pinew"):
        c = ch[arm]
        add("%-6s %5d %9d %6d (%3.0f%%) %11.1f %6d of %-4d %7.0f%% %10.1f" % (
            arm, c["runs"], c["requests"], c["cliff_runs"], 100.0 * c["cliff_runs"] / c["runs"], 100.0 * c["cliff_requests"] / c["requests"],
            c["cold"], c["late"], 100 * c["hit"], c["lat"] or 0))
    add("(a cliff = a request that missed most of the prefix the previous one had just written; 'cold rep>=2' = repetition 2 or 3 whose first request"
        " did not hit the cache the repetition before wrote)")
    # drift check: only for tasks that have two or more plain-pi batches (the sequential design, or two interleaved rounds pooled); in one
    # interleaved round every task has a single plain-pi batch, so there is no range to lie inside of
    base_of = {t: [lb for lb in labels if any(r["label"] == lb and r["task"] == t and r["arm"] == "base" for r in rows)] for t in tasks}
    if any(len(v) >= 2 for v in base_of.values()):
        add("")
        add("== drift check: is pinew outside the range the plain-pi batches span? (median per task: plain-pi batches | pinew | where pinew lies) ==")
        add("%-4s %-40s %-36s %-40s" % ("task", "cost $", "wall s", "uncached after 1st"))
        for t in tasks:
            cells = []
            for f, spec in ((lambda r: r["cost_usd"], "%.4f"), (lambda r: r["wall_s"], "%.0f"), (_rest_unc, "%.0f")):
                bm = [med([f(r) for r in rows if r["task"] == t and r["label"] == lb]) for lb in base_of[t]]
                pm = med([f(r) for r in rows if r["task"] == t and r["arm"] == "pinew"])
                bm = [x for x in bm if x is not None]
                if len(bm) < 2 or pm is None:
                    cells.append("-")
                    continue
                tag = "above both" if pm > max(bm) else ("below both" if pm < min(bm) else "inside")
                cells.append("%s | %s | %s" % (" / ".join(spec % x for x in bm), spec % pm, tag))
            add("%-4s %-40s %-36s %-40s" % (t, *cells))
    add("")
    add("== local overhead of pinew (for reading, not judged) ==")
    for ln in overhead_lines(arms):
        add(ln)
    sl = speed_lines(arms)
    if sl:
        add("")
        add("== decode speed per arm (for reading, not judged) ==")
        for ln in sl:
            add(ln)
    wl = what_ran_lines(rows, arms)
    if wl:
        add("")
        add("== what ran: payload, system prompt, first request (for reading, not judged) ==")
        for ln in wl:
            add(ln)
    add("")
    add("== robustness: how far each ratio moves when one task, or the timed-out runs, are left out (for reading, not judged) ==")
    for ln in robustness_lines(rows, tasks):
        add(ln)
    sl2 = stall_lines(rows)
    if sl2:
        add("")
        add("== stalls: runs that sat still, no event for %d s or more before the end (for reading, not judged) ==" % STALL_S)
        for ln in sl2:
            add(ln)
    add("")
    # verdict
    bp = sum(1 for r in arms["base"] if r["pass"]) / len(arms["base"])
    pp = sum(1 for r in arms["pinew"] if r["pass"])
    allowed = round((1 - bp) * len(arms["pinew"])) + 1
    pass_ok = len(arms["pinew"]) - pp <= allowed
    judged = {k: v for k, v in verdicts.items() if v != "design"}
    worse = sorted(k for k, v in judged.items() if v == "WORSE")
    unsure = sorted(k for k, v in judged.items() if v == "UNSURE")
    add("== verdict ==")
    add("结果对不对：pinew %d/%d 通过，普通 pi %d/%d；%s" % (pp, len(arms["pinew"]), sum(1 for r in arms["base"] if r["pass"]), len(arms["base"]),
                                              "没有变差" if pass_ok else "pinew 多失败了，要看失败原因"))
    if "first" in rt:
        diffs = []
        for t in tasks:
            a = med([(r.get("first_req") or {}).get("prompt_total") for r in rows if r["task"] == t and r["arm"] == "pinew"])
            b = med([(r.get("first_req") or {}).get("prompt_total") for r in rows if r["task"] == t and r["arm"] == "base"])
            if a is not None and b is not None:
                diffs.append(a - b)
        add("设计成本：每次请求的前缀大了约 %d 个 token（首个请求 +%.0f%%），就是 AGENTS.md 那几条规则；缓存命中后按 1/10 价钱计。" % (
            round(st.median(diffs)), 100 * (rt["first"][0] - 1)))
    for key, label, _f, band, judged_flag in METRICS:
        if key in judged:
            add("  %-6s %s" % (key, {"OK": "没看出变差（区间上端不超过带宽的两倍）", "WORSE": "变差：区间下端已超出带宽", "UNSURE": "噪声太大，判不了"}[judged[key]]))
    if not pass_ok or worse:
        overall = "不通过"
    elif unsure:
        overall = "再看看"
    else:
        overall = "通过"
    add("综合：%s%s" % (overall, ("（变差：%s）" % ", ".join(worse)) if worse else (("（判不了：%s）" % ", ".join(unsure)) if unsure else "")))
    return "\n".join(L), overall


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--label", action="append", help="a run label under bench/arena/runs (default: every acc2-* label)")
    ap.add_argument("--runs-dir", default=str(RUNS))
    ap.add_argument("--pack", nargs="+", help="the .txt written by `arena.py pack` (several: the rounds are pooled)")
    ap.add_argument("--rows", nargs="+", help="raw result-row files (.jsonl or .jsonl.gz)")
    args = ap.parse_args()
    rows = []
    for p in args.pack or []:
        rows += rows_from_pack(p)
    for f in args.rows or []:
        rows += rows_from_jsonl(f)
    if not args.pack and not args.rows:
        labels = args.label or sorted(os.path.basename(p) for p in glob.glob(os.path.join(args.runs_dir, "acc2-*")))
        if not labels:
            print("no acc2-* labels under %s; name the labels with --label, or use --pack / --rows" % args.runs_dir)
            return 2
        for lb in labels:
            rows += rows_from_label(args.runs_dir, lb)
    elif args.label:
        rows = [r for r in rows if r.get("label") in set(args.label)]
    rows = clean(rows)
    if not rows:
        print("no usable result rows found")
        return 2
    text, overall = report(rows)
    print(text)
    return 0 if overall in ("通过", "再看看", None) else 1


if __name__ == "__main__":
    sys.exit(main())
