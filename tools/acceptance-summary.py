#!/usr/bin/env python3
"""tools/acceptance-summary.py - read the arena's result rows of an acceptance run and say, in numbers and in plain words, whether pinew is
worse than plain pi.  Reads files only; no network, no model calls, nothing is written.

    python3 tools/acceptance-summary.py                              # every acc2-* label under bench/arena/runs (the interleaved run)
    python3 tools/acceptance-summary.py --label acc-base1 --label acc-pinew --label acc-base2     # chosen labels
    python3 tools/acceptance-summary.py --pack FILE.txt              # the .txt that `arena.py pack` wrote (its data sections hold the rows)
    python3 tools/acceptance-summary.py --rows A.jsonl.gz B.jsonl    # raw row files, e.g. docs/evidence/acceptance-20261202/

Why this exists (FACTS N1): the arena's own W/T/L board compares medians of 3 against a tie band of 15-20 %, but two identical arms of
the same real gateway differ by more than that (cost CV 43 %), and the first acceptance run put its three batches one after the other, so
a slow stretch of the gateway fell into one arm.  This tool instead reports, per metric,
  * the geometric-mean RATIO pinew / baseline over all tasks (every run divided by its own task's baseline median) with a 90 % bootstrap
    interval, and judges it against the arena's tie band (cost 15 %, wall 20 %, uncached tokens 20 %);
  * cache health (cliffs: a request that missed most of the prefix the previous request had just written; cold starts of repetition 2
    and 3, which should hit the cache of the repetition before);
  * with two or more baseline batches: whether pinew lies inside the range the baselines span (drift), per task.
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


def ratio_table(rows, tasks, rng, boot=4000):
    """metric -> (point, lo, hi, n_pinew, n_base): geometric-mean ratio pinew/base, runs normalised by their task's baseline median."""
    res = {}
    for key, _label, f, _band, _judged in METRICS:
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


def cache_health(rows):
    out = {}
    for arm in ("base", "pinew"):
        rs = [r for r in rows if r["arm"] == arm]
        if not rs:
            continue
        reqs = sum(len(r["series"]) for r in rs)
        cliffs = sum(len(r.get("cliffs") or []) for r in rs)
        late = [r for r in rs if r.get("rep", 1) >= 2]
        cold = [r for r in late if (r.get("first_req") or {}).get("hit_rate", 1) < 0.5]
        out[arm] = dict(runs=len(rs), requests=reqs, cliff_requests=cliffs, cliff_runs=sum(1 for r in rs if r.get("cliffs")),
                        lost=sum(r.get("lost_tokens") or 0 for r in rs), late=len(late), cold=len(cold),
                        hit=st.mean(r["cache_hit_rate"] for r in rs if r.get("cache_hit_rate") is not None),
                        lat=med([r["llm_s"] / max(1, len(r["series"])) for r in rs if r.get("llm_s") is not None]))
    return out


def fmt(x, spec="%.3g"):
    return "-" if x is None else spec % x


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
            sum(r["wall_s"] for r in rs), sum(len(r.get("cliffs") or []) for r in rs), med([r["llm_s"] / max(1, len(r["series"])) for r in rs if r.get("llm_s") is not None]) or 0))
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
    base_labels = [lb for lb in labels if [r for r in rows if r["label"] == lb][0]["arm"] == "base"]
    if len(base_labels) >= 2:
        add("")
        add("== drift check: is pinew outside the range the plain-pi batches span? (median per task: plain-pi batches | pinew | where pinew lies) ==")
        add("%-4s %-40s %-36s %-40s" % ("task", "cost $", "wall s", "uncached after 1st"))
        for t in tasks:
            cells = []
            for f, spec in ((lambda r: r["cost_usd"], "%.4f"), (lambda r: r["wall_s"], "%.0f"), (_rest_unc, "%.0f")):
                bm = [med([f(r) for r in rows if r["task"] == t and r["label"] == lb]) for lb in base_labels]
                pm = med([f(r) for r in rows if r["task"] == t and r["arm"] == "pinew"])
                bm = [x for x in bm if x is not None]
                if not bm or pm is None:
                    cells.append("-")
                    continue
                tag = "above both" if pm > max(bm) else ("below both" if pm < min(bm) else "inside")
                cells.append("%s | %s | %s" % (" / ".join(spec % x for x in bm), spec % pm, tag))
            add("%-4s %-40s %-36s %-40s" % (t, *cells))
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
    ap.add_argument("--pack", help="the .txt written by `arena.py pack`")
    ap.add_argument("--rows", nargs="+", help="raw result-row files (.jsonl or .jsonl.gz)")
    args = ap.parse_args()
    rows = []
    if args.pack:
        rows += rows_from_pack(args.pack)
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
