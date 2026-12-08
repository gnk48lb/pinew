"""arena_speed.py - the decode-speed probe: is the gateway serving plain pi and pinew at the same speed RIGHT NOW?

The p05 replication of 2026-12-06 (docs/FACTS.md N30) ran while the gateway served plain pi at a median of 45 output tokens per second and
pinew at 109, in 16 of 16 pairs, with the two runs of a pair only seconds apart: its control arm was abnormal and the round could not say
what it was meant to say.  Nothing told us until it had spent 4 h 38 min.  This probe asks the question first, in minutes: the SAME
generation request, alternately through plain pi and through pinew (the arena's --pi-config overlay), in an empty workspace, pair after
pair with the order alternating.  It measures output tokens per LLM second, the definition tools/acceptance-summary.py uses, and prints
the warning rule of docs/ACCEPTANCE.md, third supplement.  It also writes down what each arm sent: the size of the first request, the
system prompt's characters per section and the payload fingerprint (FACTS N31).

It only talks to the gateway through pi, exactly like a run does; nothing in it is graded.  Python >= 3.9, standard library only.
"""
import json
import os
import statistics as st

import arena_core as core
import arena_parse

PROMPT = ("Write the whole numbers from 1 to 1500 in order, separated by single spaces, all on one line. Do not use any tool and do not "
          "explain anything: your reply is only the numbers.")
SPEED_MIN_OUT = 2000       # output tokens; a shorter run is dominated by the wait for the first token, not by decoding
SPEED_WARN = 1.5           # the arms' median decode speeds differ by this factor or more -> warning (docs/ACCEPTANCE.md, third supplement)
ARMS = ("plain", "pinew")


def order(pair):
    """The arms in the order they run in pair number `pair` (1-based): plain pi goes first in odd pairs, pinew in even ones."""
    return ARMS if pair % 2 == 1 else ARMS[::-1]


def run(cfg_root, ws_root, out_dir, bins, pairs, overlay, payload_dirs, timeout, thinking, real_home=False, prompt=PROMPT,
        allow_net=False, progress=None, runs_dir=None, pi_version=None):
    """pairs x (plain pi, pinew) runs of `prompt`, in an empty workspace.  overlay: the pinew overlay folder (the arena's --pi-config).
    pi_version: what `pi --version` says NOW (not what setup recorded), kept in every row.
    Returns the rows (also written to <out_dir>/speed.jsonl, one folder per run next to it)."""
    if os.path.exists(out_dir):
        core.safe_rmtree(out_dir, runs_dir or os.path.dirname(out_dir))
    os.makedirs(out_dir)
    rows = []
    n = 0
    for pair in range(1, pairs + 1):
        for arm in order(pair):
            n += 1
            run_dir = os.path.join(out_dir, "%02d_%s_p%d" % (n, arm, pair))
            os.makedirs(run_dir)
            envd = core.fresh_env_dir(ws_root, "pi")
            env = core.pi_env(envd, cfg_root, allow_net, overlay if arm == "pinew" else None, real_home)
            ws = os.path.join(ws_root, "_speed")
            if os.path.exists(ws):
                core.safe_rmtree(ws, ws_root)
            os.makedirs(ws)
            parts = core.payload_parts(payload_dirs) if arm == "pinew" and payload_dirs else None
            started = core.now_iso()
            out = core.run_agent(core.agent_argv("pi", bins, prompt, {"pi_thinking": thinking}), env, ws, run_dir, timeout)
            raw = open(os.path.join(run_dir, "events.jsonl"), "rb").read().decode("utf-8", "replace")
            ts = [float(x) for x in open(os.path.join(run_dir, "events.ts")).read().split()]
            tr = arena_parse.parse("pi", raw, ts)
            calls = [c for c in tr["calls"] if not c["sub"]]
            first = calls[0] if calls else {}
            row = {"n": n, "pair": pair, "arm": arm, "first_in_pair": arm == order(pair)[0], "started_at": started,
                   "wall_s": out["wall_s"], "timed_out": out["timed_out"], "llm_s": tr["timing"].get("llm_s"),
                   "startup_s": tr["timing"].get("startup_s"), "output": tr["totals"]["output"], "calls": len(calls),
                   "tool_calls": len(tr["tool_calls"]), "first_prompt": first.get("prompt_total"), "first_cache_read": first.get("cache_read"),
                   "stop": calls[-1].get("stop") if calls else None, "error": tr["agent_error"],
                   "system_sections": tr["meta"].get("system_sections_chars"), "first_user_chars": tr["meta"].get("first_user_chars"),
                   "payload_sha": core.payload_sha(parts), "payload_parts": parts,
                   "model": tr["meta"].get("model"), "thinking": tr["meta"].get("thinking"), "pi_version": pi_version}
            rows.append(row)
            core.save_json(os.path.join(run_dir, "result.json"), row)
            core.retire_env_dir(envd, run_dir)
            if progress:
                progress(n, 2 * pairs, row)
    with open(os.path.join(out_dir, "speed.jsonl"), "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    return rows


# --------------------------------------------------------------------------------------------------------------- reading the rows
def speed(r):
    """Output tokens per LLM second of one run; None when the run is too short to say (see SPEED_MIN_OUT), failed or timed out."""
    if (r.get("output") or 0) >= SPEED_MIN_OUT and (r.get("llm_s") or 0) > 0 and not r.get("error") and not r.get("timed_out"):
        return r["output"] / r["llm_s"]
    return None


def verdict(rows):
    """(code, text): 'warning' when the arms' median decode speeds differ by SPEED_WARN or more, 'ok' when they do not, 'few' when one arm has
    no run long enough to say."""
    sp = {a: [s for s in (speed(r) for r in rows if r["arm"] == a) if s is not None] for a in ARMS}
    if not sp["plain"] or not sp["pinew"]:
        return "few", ("NO VERDICT: %s has no run of at least %d output tokens that finished cleanly, so there is no speed to compare "
                       "(see the table: errors, timeouts, or an answer that was not the list of numbers)." % (
                           " and ".join({"plain": "plain pi", "pinew": "pinew"}[a] for a in ARMS if not sp[a]), SPEED_MIN_OUT))
    mp, mn = st.median(sp["plain"]), st.median(sp["pinew"])
    gap = max(mp, mn) / min(mp, mn)
    faster = "pinew" if mn > mp else "plain pi"
    if gap >= SPEED_WARN:
        return "warning", ("WARNING: the arms are served at different speeds right now (%s decodes %.1fx faster).  A long round started now "
                           "would not be a fair comparison: by docs/ACCEPTANCE.md, third supplement, such a round is void, not \"not confirmed\".  "
                           "Wait and probe again, and tell me what this printed." % (faster, gap))
    return "ok", ("OK: both arms are served at about the same speed right now (the medians differ by %.2fx, below %.1fx).  This is %d pairs, "
                  "a quick look, not a guarantee for the next hours." % (gap, SPEED_WARN, min(len(sp["plain"]), len(sp["pinew"]))))


def _k(n):
    return "{:,}".format(int(n))


def report(rows, header=""):
    """The text of the probe: the table of pairs, the decode speeds, what each arm sent, the verdict."""
    by = {}
    for r in rows:
        by.setdefault(r["pair"], {})[r["arm"]] = r
    out = []
    if header:
        out.append(header)
    out.append("request: %r" % PROMPT)
    out.append("")
    out.append("%-5s %-6s | %-34s | %-34s | %s" % ("pair", "first", "plain pi: output   llm s   tok/s", "pinew:    output   llm s   tok/s", "faster"))

    def cell(r):
        if r is None:
            return "%-34s" % "-"
        s = speed(r)
        tail = "  [timeout]" if r.get("timed_out") else ("  [error]" if r.get("error") else ("  [short]" if s is None else ""))
        return "%-34s" % ("%7s  %7.1f  %6s%s" % (_k(r["output"]), r.get("llm_s") or 0, "-" if s is None else "%.0f" % s, tail))
    for p in sorted(by):
        a, b = by[p].get("plain"), by[p].get("pinew")
        sa, sb = (speed(a) if a else None), (speed(b) if b else None)
        fast = "" if sa is None or sb is None else ("pinew %.2fx" % (sb / sa) if sb >= sa else "plain pi %.2fx" % (sa / sb))
        out.append("%-5d %-6s | %s | %s | %s" % (p, order(p)[0], cell(a), cell(b), fast))
    out.append("")
    sp = {a: [s for s in (speed(r) for r in rows if r["arm"] == a) if s is not None] for a in ARMS}
    if sp["plain"] and sp["pinew"]:
        both = [(speed(by[p]["plain"]), speed(by[p]["pinew"])) for p in by if "plain" in by[p] and "pinew" in by[p]]
        both = [(x, y) for x, y in both if x is not None and y is not None]
        out.append("decode speed, output tokens per LLM second (runs of at least %d output tokens; median, range):   plain pi %.0f (n=%d, %.0f-%.0f) | pinew %.0f (n=%d, %.0f-%.0f)" % (
            SPEED_MIN_OUT, st.median(sp["plain"]), len(sp["plain"]), min(sp["plain"]), max(sp["plain"]),
            st.median(sp["pinew"]), len(sp["pinew"]), min(sp["pinew"]), max(sp["pinew"])))
        if both:
            out.append("pinew decoded faster in %d of %d pairs (the replication of 2026-12-06: plain pi 45, pinew 109, pinew faster in 16 of 16)" % (
                sum(1 for x, y in both if y > x), len(both)))
    for a, name in (("plain", "plain pi"), ("pinew", "pinew")):
        rs = [r for r in rows if r["arm"] == a]
        fp = sorted({(r.get("first_prompt"), r.get("first_cache_read")) for r in rs if r.get("first_prompt")})
        if fp:
            out.append("first request, %s: %s" % (name, " / ".join("%s prompt tokens (%s read from cache)" % (_k(x), _k(y or 0)) for x, y in fp)))
    lay = {}
    for r in rows:
        if r.get("system_sections"):
            lay.setdefault(r["arm"], set()).add(tuple(sorted(r["system_sections"].items())))
    for a, name in (("plain", "plain pi"), ("pinew", "pinew")):
        for sig in sorted(lay.get(a, ())):
            out.append("system prompt, %s (characters per section): %s" % (name, " / ".join("%s %s" % (k, _k(v)) for k, v in sig)))
    shas = sorted({(r.get("payload_sha"), tuple(sorted((r.get("payload_parts") or {}).items()))) for r in rows if r.get("payload_sha")})
    for sha, parts in shas:
        out.append("payload fingerprint of the pinew runs: %s (%s)" % (sha, ", ".join("%s %s" % kv for kv in parts)))
    used_tools = [r for r in rows if r.get("tool_calls")]
    if used_tools:
        out.append("note: %d run(s) used a tool although the request said not to (%s); their speed is over all their calls" % (
            len(used_tools), ", ".join("%s p%d" % (r["arm"], r["pair"]) for r in used_tools)))
    out.append("")
    out.append(verdict(rows)[1])
    return "\n".join(out)
