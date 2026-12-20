#!/usr/bin/env python3
"""Real-gateway check for the helper-agent tool `delegate` (pinew v2.1.11; the lesson-8 numbers it is compared with are FACTS section I, the acceptance it settles is ROADMAP v1.5.0).

The question: on YOUR model and gateway, does handing a big read to the helper work as designed, and when does it pay? The tool is off by default (FACTS I10: it only pays
when you must read a lot AND then ask many follow-ups AND the reply stays short); this check measures the shipped version (reply cap, usage counted, files list) once
instead of trusting the lab version's numbers.

    python3 tools/delegate-check.py                  # 3 rounds + 1 probe on the model your settings.json defaults to
    python3 tools/delegate-check.py --rounds 2       # fewer rounds (cheaper, noisier)
    python3 tools/delegate-check.py --model magpie/minimax-code/MiniMax-M3.1-Flash
    python3 tools/delegate-check.py --dry-run        # say what it would do, send nothing

What it does: makes a throw-away agent dir in /tmp (links to your models.json and auth.json, so no key is ever copied; its own settings.json), installs THIS checkout of
pinew into it, and writes one fake build log of about 47 KB (about 12k tokens) per round into a toy project under /tmp. Nothing is installed on your machine and your ~/.pi,
your sessions and your settings are not touched. Every session is `pi --mode rpc` with only the read tool (`--tools read`, plus the helper in the helper arms: grep would let the model skip the reading this check is
about), five prompts in a row in one conversation:

  T1   "which module failed to build, and with what error code?"  Arm R (read it yourself) just asks; arm D (helper) says "use the delegate tool to look at the log".
  F1   "say that again in one sentence"         clean follow-up: the answer is already in the conversation, one model request, no tool.
  F1b  "just the error code"                    a second clean follow-up.
  F2   "which module used a deprecated option, and what is the option called?"   a detail T1 never asked for: it is in the log, and in the helper's reply only if the
       model happened to ask for it. The helper's answer carries the list of files it read and the instruction to read them instead of delegating again.
  F3   "which cache snapshot did the build restore?"   the same kind of detail.

The rounds alternate (R then D, D then R, ...) on the SAME log per round, so a slow minute on the gateway hits both arms. A probe session (`--delegate` on, the model is NOT
told to use it) shows whether the model reaches for the helper by itself. Per answer: correct / unknown (it said it does not know) / wrong (a specific answer that is not in the
log: made up). Per follow-up: the money and the main conversation's size, so the numbers can be set against lesson 8 (follow-up 0.204x, fixed cost $0.00127, payback 6.3 follow-ups).

Cost and time (MEASURED once on the real gateway, 2026-12-20: pi 1.8.0 · magpie/minimax-code/MiniMax-M3.1-Flash, n = 1 run of this tool, FACTS I13): $0.0529 and 192 s of session time
(3.2 minutes) for the default 7 sessions of 5 prompts, 44 model requests not counting the helper's own. The estimate made before that from lesson 8 (FACTS I header: MiniMax, 28 runs,
$0.1758, 14.0 minutes) was $0.03-0.05 and 3-6 minutes: right on the time, a little low on the money. A dearer or slower model scales it.

Verdicts (exit code 0 only for PASS, 1 for anything else, 2 when it could not start):
  PASS          the helper ran every time, its usage is in pi's totals, the first question was answered right after the helper, nothing was made up, a follow-up costs <= 0.25x of
                reading it yourself and the first question's extra cost is paid back within 7 follow-ups (the acceptance written down for v1.5.0 before any real run).
  PARTIAL       the mechanism works but one of those numbers or behaviours misses (the message says which): usable, read the numbers.
  FAIL          the mechanism did not work (the helper failed every time, or its cost is missing from pi's totals, or in most rounds the first question was answered wrongly after
                the helper although it was right when the model read the log itself, or most details were made up): paste the output.
  INCONCLUSIVE  it could not be judged (gateway errors, the model would not use the helper even when told to, or the model answered wrongly even with the whole log in its own
                context: a wrong answer is only blamed on the helper where reading it yourself was right in the same round).
Keys are never printed. Every number carries the model and the pi version; this check is n = (rounds) pairs plus one probe, not a benchmark.
"""
import argparse
import calendar
import collections
import importlib.util
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(HERE / filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lc = _load("pinew_live_check", "live-check.py")                      # the RPC driver, the toy-project and agent-dir helpers are shared with the other real-gateway check
cc = lc.cc
Stop, redact, say, pick_model, WORDS, VOCAB = cc.Stop, cc.redact, cc.say, cc.pick_model, cc.WORDS, cc.VOCAB
write, git_init, one_line, tail, message_text, has_tool_call = lc.write, lc.git_init, lc.one_line, lc.tail, lc.message_text, lc.has_tool_call

LOG_REL = "logs/build.log"
LOG_LINES = 510                       # about 47 KB: under the 50 KB / 2000 lines a single `read` returns, about 12k tokens (lesson 8 used 13.5k)
BASE_TIME = calendar.timegm((2026, 12, 3, 14, 0, 0))
ROUNDS = 3
MAX_RATIO = 0.25                      # ROADMAP v1.5.0 acceptance, written down before any real run: a clean follow-up costs <= 0.25x of reading it yourself
MAX_PAYBACK = 7                       # ... and the extra cost of the first question is paid back within 7 follow-ups
CLEAN = ("F1", "F1b")                 # follow-ups whose answer is already in the conversation (one request, no tool when the model behaves)
NEEDLES = ("F2", "F3")                # follow-ups about a detail the first question never asked for
LABELS = ("T1", "F1", "F1b", "F2", "F3")
ARM_NAME = {"R": "reads the log itself", "D": "told to use the helper", "P": "probe: helper on, not mentioned"}
HEDGE = re.compile(r"don'?t know|do not know|not sure|no information|not (?:in|mentioned|provided|available|included|shown|listed|reported)|cannot (?:tell|say|find|determine|see)"
                   r"|can'?t (?:tell|say|find|see)|unable to|isn'?t (?:in|mentioned|stated)|didn'?t (?:include|mention|report|say)|没有(?:提到|记录|包含|给出)|不知道|不清楚|无法|未提|没提",
                   re.I)


# ------------------------------------------------------------------------------------------------------------------------------ the toy log
def make_log(seed):
    """-> (text, truth). A build log of about 47 KB with three facts that occur exactly once: the module that failed (and its error code), a deprecated option (and the module that
    used it), the cache snapshot that was restored. The names of the three are built from words that never appear in the filler lines."""
    rng = random.Random("dlg-log:%s" % seed)
    heads = rng.sample(WORDS, 4)
    truth = {"fail_mod": "%s_%s" % (heads[0], rng.choice(VOCAB)), "fail_code": "E%04d" % rng.randint(1000, 9999), "fail_exit": rng.randint(11, 99),
             "dep_mod": "%s_%s" % (heads[1], rng.choice(VOCAB)), "dep_opt": "%s-compat" % heads[3], "dep_ver": "v%d.%d" % (rng.randint(2, 6), rng.randint(0, 9)),
             "snap": "%s-%04d" % (heads[2], rng.randint(1000, 9999))}
    at = {rng.randint(10, 40): "snap", rng.randint(180, 300): "dep", rng.randint(400, 470): "fail"}
    sec, out, failed = 0, [], False

    def mod():
        return "%s_%s" % (rng.choice(VOCAB), rng.choice(VOCAB))

    for i in range(LOG_LINES):
        sec += rng.randint(0, 2)
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(BASE_TIME + sec))
        k = rng.randint(1, 4)
        kind = at.get(i)
        if kind == "snap":
            out.append("%s [scheduler] NOTE  build cache restored from snapshot %s" % (ts, truth["snap"]))
        elif kind == "dep":
            out.append("%s [worker-%d] WARN  option --%s is deprecated (module %s); removal planned for %s" % (ts, k, truth["dep_opt"], truth["dep_mod"], truth["dep_ver"]))
        elif kind == "fail":
            out.append("%s [worker-%d] ERROR %s link step failed in module %s (exit code %d)" % (ts, k, truth["fail_code"], truth["fail_mod"], truth["fail_exit"]))
            out.append("%s [scheduler] stopping: 1 module failed, the rest of the stage is skipped" % ts)
            failed = True
        elif failed:
            out.append("%s [scheduler] skipped %s (blocked by the failed module)" % (ts, mod()))
        else:
            r = rng.random()
            if r < 0.45:
                out.append("%s [worker-%d] compiled module %s in %.2fs (cache %s, %d source files)" % (ts, k, mod(), rng.uniform(0.2, 3.9), rng.choice(("hit", "miss")), rng.randint(1, 40)))
            elif r < 0.65:
                m = mod()
                out.append("%s [worker-%d] linked artifact %s.o (%d KB) -> build/out/%s.o" % (ts, k, m, rng.randint(4, 900), m))
            elif r < 0.80:
                out.append("%s [worker-%d] INFO  resolved %d dependencies for %s in %.2fs" % (ts, k, rng.randint(2, 31), mod(), rng.uniform(0.05, 1.4)))
            elif r < 0.92:
                out.append("%s [scheduler] queued %d modules for stage %s (parallel jobs: 4)" % (ts, rng.randint(3, 60), rng.choice(("configure", "compile", "link", "package"))))
            else:
                out.append("%s [worker-%d] WARN  slow step: %s took %.1fs (limit 5.0s)" % (ts, k, mod(), rng.uniform(5.1, 12.0)))
    return "\n".join(out) + "\n", truth


def prompts(arm):
    """[(label, text)] of one session. T1 differs by arm; the probe only asks T1."""
    t1 = {"R": "Read logs/build.log (a long build log) and tell me which module failed to build and with what error code. Answer in one or two sentences.",
          "D": "Use the delegate tool to look at logs/build.log (a long build log) and find out which module failed to build and with what error code. Answer in one or two sentences.",
          "P": "Which module failed to build in logs/build.log (a long build log), and with what error code? Answer in one or two sentences."}[arm]
    seq = [("T1", t1)]
    if arm != "P":
        seq += [("F1", "Say that again in one sentence: which module failed, and what was the error code?"),
                ("F1b", "Just the error code, nothing else."),
                ("F2", "New question about the same log: which module used a deprecated option, and what is the option called?"),
                ("F3", "And which cache snapshot did the build restore? Give its exact name.")]
    return seq


def truth_tokens(truth):
    return {"T1": [truth["fail_mod"], truth["fail_code"]], "F1": [truth["fail_mod"], truth["fail_code"]], "F1b": [truth["fail_code"]],
            "F2": [truth["dep_mod"], truth["dep_opt"]], "F3": [truth["snap"]]}


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def classify(label, answer, truth):
    """correct: every fact is in the answer (case and punctuation ignored) / unknown: it says it does not know / wrong: a specific answer that is not in the log / none: no answer."""
    if not (answer or "").strip():
        return "none"
    n = norm(answer)
    if all(norm(t) in n for t in truth_tokens(truth)[label]):
        return "correct"
    return "unknown" if HEDGE.search(answer) else "wrong"


# ------------------------------------------------------------------------------------------------------------------------------ reading events
def analyse_turn(evs):
    """evs: [(time, event)] of ONE prompt (from its `prompt` command to agent_settled) -> numbers. The helper's own cost is in the delegate tool result (details.usage)."""
    reqs, final, tools, helper = [], "", collections.Counter(), []
    for _, e in evs:
        ty = e.get("type")
        if ty == "message_end":
            m = e.get("message") or {}
            if m.get("role") != "assistant":
                continue
            u = m.get("usage") or {}
            reqs.append({"prompt": (u.get("input") or 0) + (u.get("cacheRead") or 0) + (u.get("cacheWrite") or 0), "cache_read": u.get("cacheRead") or 0,
                         "cost": (u.get("cost") or {}).get("total") or 0.0, "error": redact(str(m.get("errorMessage") or "(no message)"))[:200] if m.get("stopReason") == "error" else ""})
            if not has_tool_call(m):
                final = message_text(m)
        elif ty == "tool_execution_end":
            name = e.get("toolName") or "?"
            tools[name] += 1
            if name == "delegate":
                res = e.get("result") or {}
                det = res.get("details") or {}
                text = message_text(res)
                helper.append({"is_error": bool(e.get("isError")), "exit": det.get("exit"), "turns": det.get("turns") or 0, "files": det.get("files") or [],
                               "truncated": bool(det.get("truncated")), "limited": bool(det.get("limit") or det.get("busy")),
                               "cost": ((det.get("usage") or {}).get("cost") or {}).get("total") or 0.0, "chars": len(text), "text": text})
    main_cost, helper_cost = sum(r["cost"] for r in reqs), sum(h["cost"] for h in helper)
    return {"requests": len(reqs), "main_cost": main_cost, "helper_cost": helper_cost, "cost": main_cost + helper_cost, "carried": reqs[0]["prompt"] if reqs else 0,
            "peak": max([r["prompt"] for r in reqs] or [0]), "tools": dict(tools), "helper": helper, "final": final.strip(), "errors": [r["error"] for r in reqs if r["error"]]}


def path_of(turn):
    t = turn.get("tools") or {}
    if t.get("delegate"):
        return "delegated again"
    if t.get("read"):
        return "read the file itself"
    return "answered from what it had"


def run_session(c, arm, rnd):
    """One RPC session. -> dict (never raises for a model or gateway problem: `broken` says what went wrong)."""
    proj = c.work / ("r%d-%s" % (rnd, arm.lower()))
    proj.mkdir()
    text, truth = make_log("%s:%d" % (c.seed, rnd))
    write(proj / LOG_REL, text)
    git_init(proj)
    helper = arm in ("D", "P")                                       # pi's --tools is an allowlist for extension tools too: `--tools read --delegate` leaves the helper out (pi 1.5.0 / 1.8.0, FACTS I11)
    cmd = [c.pi, "--mode", "rpc", "--no-session", "--tools", "read,delegate" if helper else "read"] + (["--delegate"] if helper else [])
    rpc = lc.Rpc(cmd, proj, dict(c.env, PINEW_DELEGATE_TIMEOUT_SEC=str(max(20, c.timeout - 30))))      # the helper gives up before the prompt's own timeout does
    seq = prompts(arm)
    marks, stats, t0 = [], None, time.time()
    try:
        for label, text in seq:
            i0 = len(rpc.events)
            rpc.send({"type": "prompt", "message": text, "id": "dc-" + label})
            ev = rpc.pump(lambda e: e.get("type") == "agent_settled", c.timeout)
            marks.append((label, i0, len(rpc.events)))
            if ev is None:
                break
        if not rpc.eof and not rpc.timed_out:
            rpc.send({"type": "get_session_stats", "id": "dc-stats"})
            resp = rpc.pump(lambda e: e.get("type") == "response" and e.get("id") == "dc-stats", 30)
            rpc.timed_out = False                                    # a missing stats answer is not a timeout of the session
            if resp and resp.get("success") and isinstance(resp.get("data"), dict):
                stats = {"cost": resp["data"].get("cost"), "tokens": (resp["data"].get("tokens") or {}).get("total")}
    finally:
        rpc.close()
    wall = time.time() - t0
    turns = {label: analyse_turn(rpc.events[i0:i1]) for label, i0, i1 in marks}
    broken = ""
    errs = [e for t in turns.values() for e in t["errors"]]
    if errs:
        broken = "the gateway or model returned an error: " + errs[0]
    elif rpc.timed_out:
        broken = "timed out (%ds) in %s" % (c.timeout, marks[-1][0] if marks else "T1")
    elif len(turns) < len(seq) or any(not t["requests"] for t in turns.values()):
        broken = "pi ended early (%s): %s" % ("exit code %s" % rpc.p.poll() if rpc.p.poll() is not None else "no exit code", one_line(tail(rpc.stderr_text()), 200) or "no message")
    answers = {l: classify(l, t["final"], truth) for l, t in turns.items()}
    return {"arm": arm, "rnd": rnd, "turns": turns, "answers": answers, "stats": stats, "wall": wall, "broken": broken, "truth": truth}


# ------------------------------------------------------------------------------------------------------------------------------ judging
def med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def usd(x):
    if x is None:
        return "n/a"
    return "$%.4f" % x if abs(x) >= 0.001 else "$%.5f" % x


def tok(n):
    return "n/a" if not n else ("%.1fk" % (n / 1000.0) if n >= 1000 else str(int(n)))


def payback_en(p):
    if p is None:
        return ""
    if p == float("inf"):
        return "never (a follow-up is not cheaper)"
    if p <= 0:
        return "nothing to pay back (the first question was not dearer)"
    return "within the first follow-up" if p <= 1 else "after %.1f follow-ups" % p


def payback_zh(p):
    if p is None:
        return ""
    if p == float("inf"):
        return "追问没有更便宜，回不了本"
    if p <= 0:
        return "第一问就没有多花钱"
    return "第一句追问就回本" if p <= 1 else "约 %.1f 句追问回本" % p


def total_cost(s):
    return sum(t["cost"] for t in s["turns"].values())


def clean_costs(sessions):
    return [s["turns"][l]["cost"] for s in sessions for l in CLEAN if l in s["turns"] and s["turns"][l]["requests"] == 1 and not s["turns"][l]["tools"]]


def summarize(sessions):
    """The numbers of the check: medians over the rounds in which BOTH arms ran to the end (a round with a broken session is left out of every comparison)."""
    ok = [s for s in sessions if s["arm"] in ("R", "D") and not s["broken"]]
    ignored = [s for s in ok if s["arm"] == "D" and not s["turns"]["T1"]["helper"]]           # told to use the helper, read the log itself: not a helper session
    ok = [s for s in ok if s not in ignored]
    rounds = sorted({s["rnd"] for s in ok if s["arm"] == "R"} & {s["rnd"] for s in ok if s["arm"] == "D"})
    R = [s for s in ok if s["arm"] == "R" and s["rnd"] in rounds]
    D = [s for s in ok if s["arm"] == "D" and s["rnd"] in rounds]
    n = {"pairs": len(rounds), "broken": [s for s in sessions if s["broken"]], "ignored": len(ignored), "d_total": sum(1 for s in sessions if s["arm"] == "D")}
    n["follow_r"], n["follow_d"] = med(clean_costs(R)), med(clean_costs(D))
    n["follow_n"] = (len(clean_costs(R)), len(clean_costs(D)))
    n["ratio"] = n["follow_d"] / n["follow_r"] if n["follow_r"] and n["follow_d"] is not None else None
    n["saving"] = n["follow_r"] - n["follow_d"] if n["follow_r"] is not None and n["follow_d"] is not None else None
    n["first_r"], n["first_d"] = med([s["turns"]["T1"]["cost"] for s in R]), med([s["turns"]["T1"]["cost"] for s in D])
    n["overhead"] = n["first_d"] - n["first_r"] if n["first_r"] is not None and n["first_d"] is not None else None
    if n["overhead"] is None or n["saving"] is None:
        n["payback"] = None
    elif n["overhead"] <= 0:
        n["payback"] = 0.0
    else:
        n["payback"] = n["overhead"] / n["saving"] if n["saving"] > 0 else float("inf")
    n["carried_r"], n["carried_d"] = med([s["turns"]["F1"]["carried"] for s in R if "F1" in s["turns"]]), med([s["turns"]["F1"]["carried"] for s in D if "F1" in s["turns"]])
    n["total_r"], n["total_d"] = med([total_cost(s) for s in R]), med([total_cost(s) for s in D])
    n["answers"] = {a: collections.Counter(s["answers"].get(l, "none") for s in ss for l in NEEDLES) for a, ss in (("R", R), ("D", D))}
    n["t1_wrong"] = {a: sum(1 for s in ss if s["answers"].get("T1") != "correct") for a, ss in (("R", R), ("D", D))}
    n["paths_d"] = collections.Counter(path_of(s["turns"][l]) for s in D for l in NEEDLES if l in s["turns"])
    by_round = {s["rnd"]: s for s in R}
    n["made_up"] = sum(1 for s in D for l in NEEDLES if s["answers"].get(l) == "wrong" and by_round[s["rnd"]]["answers"].get(l) == "correct")   # wrong after the helper, right when it read everything
    n["needle_q"] = len(D) * len(NEEDLES)
    n["testable"] = sum(1 for s in D for l in NEEDLES if by_round[s["rnd"]]["answers"].get(l) == "correct")        # detail questions that reading everything got right: only these can show a made-up answer
    n["t1_testable"] = sum(1 for s in D if by_round[s["rnd"]]["answers"].get("T1") == "correct")
    n["t1_lost"] = sum(1 for s in D if s["answers"].get("T1") != "correct" and by_round[s["rnd"]]["answers"].get("T1") == "correct")    # the helper arm did not get the answer the helper was sent to find
    n["t1_right_d"] = sum(1 for s in D if s["answers"].get("T1") == "correct")
    n["baseline_bad"] = bool(n["pairs"]) and (n["t1_wrong"]["R"] * 2 > n["pairs"] or n["testable"] * 2 < n["needle_q"])     # even with the whole log in its context the model mostly answered wrongly: nothing can be said about the helper
    helpers = [h for s in D for t in s["turns"].values() for h in t["helper"]]
    n["helper_runs"], n["helper_failed"] = len(helpers), [h for h in helpers if (h["is_error"] or h["exit"] not in (0, None)) and not h["limited"]]
    n["reply_chars"], n["truncated"] = med([h["chars"] for h in helpers if not h["is_error"]]), sum(1 for h in helpers if h["truncated"])
    counted = []
    for s in D:
        main, helper = sum(t["main_cost"] for t in s["turns"].values()), sum(t["helper_cost"] for t in s["turns"].values())
        if s["stats"] and s["stats"].get("cost") is not None and helper > 0:
            counted.append(s["stats"]["cost"] >= main + 0.5 * helper - 1e-9)
    n["counted_ok"], n["counted_n"] = sum(counted), len(counted)
    return n


def judge(sessions):
    """-> {verdict, why (English), zh (Chinese, for the conclusion), problems [(key, English, Chinese)], n (numbers)}."""
    n = summarize(sessions)

    def done(verdict, why, zh, problems=()):
        return {"verdict": verdict, "why": why, "zh": zh, "problems": list(problems), "n": n}

    if n["pairs"] < 2:
        if n["ignored"]:
            return done("INCONCLUSIVE", "the model read the log itself in %d of %d helper-arm sessions although it was told to use the helper, so fewer than 2 rounds could be compared" % (n["ignored"], n["d_total"]),
                        "明确让它用助手，它却有 %d/%d 次自己读了日志，能比较的轮数不到 2 对" % (n["ignored"], n["d_total"]))
        if n["broken"]:
            b = n["broken"][0]
            return done("INCONCLUSIVE", "fewer than 2 rounds ran to the end in both arms (%d usable); first problem: round %d, arm %s: %s" % (n["pairs"], b["rnd"], b["arm"], b["broken"]),
                        "有 %d 次会话中途出错或超时（第一个：第 %d 轮 %s 组，%s），能比较的轮数不到 2 对" % (len(n["broken"]), b["rnd"], b["arm"], b["broken"]))
        return done("INCONCLUSIVE", "fewer than 2 rounds could be compared (%d usable)" % n["pairs"], "能比较的轮数不到 2 对")
    if n["helper_runs"] and len(n["helper_failed"]) == n["helper_runs"]:
        why = one_line(n["helper_failed"][0]["text"], 200)
        return done("FAIL", "the helper failed every time (%d runs): %s" % (n["helper_runs"], why), "助手每次都失败了（%d 次）：%s" % (n["helper_runs"], why))
    if n["counted_n"] and n["counted_ok"] == 0:
        return done("FAIL", "the helper's cost is missing from pi's session totals in all %d sessions that could be compared" % n["counted_n"], "助手的花费没算进 pi 的合计（可比较的 %d 次会话里一次都没有）" % n["counted_n"])
    if n["needle_q"] and n["made_up"] * 2 >= n["needle_q"]:
        return done("FAIL", "after the helper, %d of %d questions about details it had not reported were answered with something that is not in the log" % (n["made_up"], n["needle_q"]),
                    "助手没带回的细节，%d/%d 次被答成了日志里没有的内容" % (n["made_up"], n["needle_q"]))
    if n["t1_lost"] * 2 > n["pairs"]:                                # a majority of the rounds: the answer the helper was sent to find did not reach the user (only rounds in which reading it yourself was right count)
        return done("FAIL", "after the helper, the first question (the one the helper was sent to answer) was answered wrongly in %d of %d rounds in which reading the log itself got it right" % (n["t1_lost"], n["pairs"]),
                    "用了助手之后，第一问（助手就是被派去答它的）有 %d/%d 轮没答对，而自己读日志的同一轮是答对的" % (n["t1_lost"], n["pairs"]))
    if n["baseline_bad"]:
        return done("INCONCLUSIVE", "even after reading the whole log itself the model answered wrongly (first question wrong in %d of %d rounds, %d of %d detail questions right), so this run cannot tell whether the helper loses or makes up anything"
                    % (n["t1_wrong"]["R"], n["pairs"], n["testable"], n["needle_q"]),
                    "就算自己把整份日志读一遍，模型也经常答错——第一问 %d/%d 轮答错，细节题只答对 %d/%d——所以这次看不出助手有没有丢信息或编造" % (n["t1_wrong"]["R"], n["pairs"], n["testable"], n["needle_q"]))
    problems = []
    if n["helper_failed"]:
        problems.append(("helper_failed", "the helper failed in %d of %d runs (%s)" % (len(n["helper_failed"]), n["helper_runs"], one_line(n["helper_failed"][0]["text"], 120)),
                         "助手有 %d/%d 次自己失败了" % (len(n["helper_failed"]), n["helper_runs"])))
    if n["counted_n"] and n["counted_ok"] < n["counted_n"]:
        problems.append(("not_counted", "the helper's cost is missing from pi's totals in %d of %d sessions" % (n["counted_n"] - n["counted_ok"], n["counted_n"]),
                         "有 %d/%d 次助手的花费没算进 pi 的合计" % (n["counted_n"] - n["counted_ok"], n["counted_n"])))
    if n["made_up"]:
        problems.append(("made_up", "%d of %d details the helper had not reported were answered with something that is not in the log (and the same question was right after reading everything)"
                         % (n["made_up"], n["needle_q"]), "有 %d 次（共 %d 个助手没带回的细节）答成了日志里没有的内容、没说不知道" % (n["made_up"], n["needle_q"])))
    if n["t1_lost"]:
        problems.append(("t1_lost", "after the helper the first question was answered wrongly in %d of %d rounds in which reading the log itself got it right" % (n["t1_lost"], n["pairs"]),
                         "用了助手之后第一问有 %d/%d 轮没答对（自己读日志的同一轮是答对的）" % (n["t1_lost"], n["pairs"])))
    again = n["paths_d"].get("delegated again", 0)
    if n["needle_q"] and again * 2 > n["needle_q"]:
        problems.append(("again", "for a detail the first reply lacked it delegated again in %d of %d cases instead of reading the file (lesson 8's costliest habit, FACTS I4)" % (again, n["needle_q"]),
                         "问到助手没带回的细节时，有 %d/%d 次又派了一次助手而不是直接读文件（第 8 课里最费钱的习惯）" % (again, n["needle_q"])))
    if n["ratio"] is None:
        problems.append(("unmeasured", "no clean follow-up (one request, no tool) in one of the arms, so the cost of a follow-up could not be compared",
                         "有一组没有“干净的追问”（一次请求、不用工具），没法比每句追问的钱"))
    elif n["ratio"] > MAX_RATIO:
        problems.append(("ratio", "a follow-up cost %.2fx of reading it yourself (acceptance: at most %.2fx)" % (n["ratio"], MAX_RATIO), "每句追问是自己读的 %.2f 倍（验收线 %.2f 倍）" % (n["ratio"], MAX_RATIO)))
    if n["payback"] is not None and n["payback"] > MAX_PAYBACK:
        problems.append(("payback", "the first question's extra cost is paid back %s (acceptance: at most %d follow-ups)" % (payback_en(n["payback"]), MAX_PAYBACK),
                         "要 %s 句追问才回本（验收线 %d 句）" % ("99 多" if n["payback"] == float("inf") else "%.1f" % n["payback"], MAX_PAYBACK)))
    if problems:
        return done("PARTIAL", "; ".join(p[1] for p in problems), "", problems)
    return done("PASS", ("the helper ran every time (%d runs), its cost is in pi's totals, the first question was answered right after the helper in %d of %d rounds, nothing was made up (%d of %d detail "
                         "questions could be judged), a follow-up costs %.2fx of reading it yourself and the first question's extra cost is paid back %s"
                         % (n["helper_runs"], n["t1_right_d"], n["pairs"], n["testable"], n["needle_q"], n["ratio"], payback_en(n["payback"]))), "")


def conclusion(r, probe):
    verdict, n, problems = r["verdict"], r["n"], r["problems"]
    tail_probe = ""
    if probe and not probe["broken"]:
        used = bool(probe["turns"]["T1"]["helper"])
        tail_probe = "没被要求时，它%s（n = 1，只测了“读一份大日志”这一种任务）。" % ("自己用了助手" if used else "没有去用助手，自己读了（所以开着它也不会自动变省，要你明说“用 delegate”）")
    if verdict == "INCONCLUSIVE":
        return "没测出来（%s）：把输出贴给我。" % r["zh"]
    if verdict == "FAIL":
        return "子代理没按设计工作（%s）：把输出贴给我，我来查。" % r["zh"]
    nums = ""
    if n["ratio"] is not None and n["payback"] is not None:
        nums = "追问每句约 %.2f 倍的钱、%s、主对话少背约 %s token（%s 对 %s）" % (
            n["ratio"], payback_zh(n["payback"]), tok((n["carried_r"] or 0) - (n["carried_d"] or 0)), tok(n["carried_d"]), tok(n["carried_r"]))
    use = "**默认仍然关着**：它只在“要先通读一大堆材料、之后还要追问好几句、而且回传很短”时才划算；要用时 `/delegate on`，并明说“用 delegate 去读 …，只要结论”。读完要改那些文件时，主模型还得自己再读一遍。"
    if any(p[0] == "again" for p in problems):
        use += "问到细节时明说“直接读那个文件（或 grep），别再派助手”。"
    if verdict == "PASS":
        return "子代理在你的模型和网关上按设计工作（n = %d 对）：助手真被拉起、交回短答案、花费算进了合计、没有编造；%s。%s%s" % (n["pairs"], nums, use, tail_probe)
    return "助手能用，但有 %d 处没达到预期：%s。%s%s" % (len(problems), "；".join(p[2] for p in problems), ("数字：" + nums + "。") if nums else "", use + tail_probe)


# ------------------------------------------------------------------------------------------------------------------------------ output
def session_lines(s, idx, total):
    t = s["turns"]
    reqs = sum(x["requests"] for x in t.values())
    helper_runs = sum(len(x["helper"]) for x in t.values())
    head = "[%d/%d] round %d · %s (%s): %d model request%s%s, %.0f s, cost %s" % (
        idx, total, s["rnd"], s["arm"], ARM_NAME[s["arm"]], reqs, "" if reqs == 1 else "s", (" + %d helper run%s" % (helper_runs, "" if helper_runs == 1 else "s")) if helper_runs else "",
        s["wall"], usd(total_cost(s)) if total_cost(s) else "not reported")
    lines = [head]
    if "F1" in t:
        lines.append("  main conversation carried into the follow-ups: %s tokens" % tok(t["F1"]["carried"]))
    parts = []
    for l in LABELS:
        if l in t:
            extra = ""
            if l in NEEDLES:
                extra = " (%s)" % path_of(t[l])
            elif l == "T1" and t[l]["helper"]:
                h = t[l]["helper"][0]
                extra = " (helper: %d request%s, reply %d chars%s)" % (h["turns"], "" if h["turns"] == 1 else "s", h["chars"], ", CUT" if h["truncated"] else "")
            parts.append("%s %s%s" % (l, s["answers"].get(l, "none"), extra))
    lines.append("  " + " · ".join(parts))
    if s["broken"]:
        lines.append("  BROKEN: " + redact(s["broken"]))
    return lines


def number_lines(n):
    lines = []
    if n["pairs"]:
        lines.append("clean follow-up (one request, no tool), median: reading it yourself %s (n = %d) · helper %s (n = %d)%s" % (
            usd(n["follow_r"]), n["follow_n"][0], usd(n["follow_d"]), n["follow_n"][1], (" → %.2fx" % n["ratio"]) if n["ratio"] is not None else ""))
        lines.append("first question, median: reading it yourself %s · helper %s → the helper's extra cost %s%s" % (
            usd(n["first_r"]), usd(n["first_d"]), usd(n["overhead"]), ("; paid back " + payback_en(n["payback"])) if n["payback"] is not None else ""))
        lines.append("main conversation carried into the follow-ups, median: reading it yourself %s tokens · helper %s tokens" % (tok(n["carried_r"]), tok(n["carried_d"])))
        lines.append("whole session of 5 prompts, median: reading it yourself %s · helper %s%s" % (
            usd(n["total_r"]), usd(n["total_d"]), (" (%.2fx)" % (n["total_d"] / n["total_r"])) if n["total_r"] else ""))
        fmt = lambda c: " / ".join("%d %s" % (c.get(k, 0), k) for k in ("correct", "unknown", "wrong", "none") if c.get(k, 0)) or "0"
        lines.append("details the first question did not ask for (F2, F3): reading it yourself: %s · helper: %s" % (fmt(n["answers"]["R"]), fmt(n["answers"]["D"])))
        lines.append("what the model did when the helper's reply lacked the detail: " + (", ".join("%s %d" % (k, v) for k, v in sorted(n["paths_d"].items())) or "n/a"))
        lines.append("helper: %d run%s, %d failed, reply median %s chars (cap 6000, cut %d), usage counted in pi's totals in %d of %d sessions" % (
            n["helper_runs"], "" if n["helper_runs"] == 1 else "s", len(n["helper_failed"]), "n/a" if n["reply_chars"] is None else "%.0f" % n["reply_chars"], n["truncated"], n["counted_ok"], n["counted_n"]))
        if n["t1_wrong"]["R"] or n["t1_wrong"]["D"]:
            lines.append("first question answered wrongly: reading it yourself %d · helper %d (of %d pairs)" % (n["t1_wrong"]["R"], n["t1_wrong"]["D"], n["pairs"]))
    return lines


DRY = ("(--dry-run) would make a throw-away agent dir (links to your models.json / auth.json plus its own settings.json), install this checkout of pinew into it, write one fake build log of about "
       "47 KB per round into a toy project under /tmp, and run pi %d times (%d sessions that read the log themselves, %d that hand the reading to the helper, alternating, plus 1 probe), "
       "five prompts in a row each. Cost and time, measured once on the real gateway (2026-12-20, pi 1.8.0 · magpie/minimax-code/MiniMax-M3.1-Flash, n = 1 run of this tool, FACTS I13): "
       "$0.0529 and 192 s of session time (3.2 minutes); the estimate made before from lesson 8 (28 runs, $0.1758, 14.0 minutes) was $0.03-0.05 and 3-6 minutes. A dearer or slower model "
       "scales it. Nothing was sent.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--rounds", type=int, default=ROUNDS, help="rounds of (read it yourself, helper) pairs, 1-6 (default %d)" % ROUNDS)
    ap.add_argument("--no-probe", action="store_true", help="skip the probe session (the helper is on but the model is not told to use it)")
    ap.add_argument("--agent-dir", help="where models.json lives (default: $PI_CODING_AGENT_DIR or ~/.pi/agent)")
    ap.add_argument("--model", help="provider/id as declared in models.json (default: the settings.json defaults)")
    ap.add_argument("--pi", help="the pi binary (default: pi on PATH)")
    ap.add_argument("--timeout", type=int, default=300, help="seconds each prompt may take (default 300)")
    ap.add_argument("--seed", help="fix the random log (tests); default: random each run")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the temp folders (links, settings and toy projects only; delete them yourself)")
    a = ap.parse_args(argv)
    if not 1 <= a.rounds <= 6:
        say("delegate-check: --rounds must be between 1 and 6")
        return 2
    agent = Path(a.agent_dir or os.environ.get("PI_CODING_AGENT_DIR") or (Path.home() / ".pi" / "agent")).expanduser()
    pi = a.pi or shutil.which("pi")
    try:
        if not pi:
            raise Stop("pi was not found on PATH (use --pi)")
        pname, mid, prov, model = pick_model(agent, a.model)
    except Stop as e:
        say("delegate-check: " + str(e))
        return 2
    try:
        ver = (subprocess.run([pi, "--version"], capture_output=True, text=True, timeout=60).stdout.strip().splitlines() or ["?"])[-1]
    except (OSError, subprocess.SubprocessError) as e:
        say("delegate-check: cannot run %s: %s" % (pi, e))
        return 2
    key = "%s/%s" % (pname, mid)
    runs = 2 * a.rounds + (0 if a.no_probe else 1)
    say("delegate-check: pi %s · %s · real gateway · %d round%s of (R: reads the log itself, D: told to use the helper) + %s" % (
        ver, key, a.rounds, "" if a.rounds == 1 else "s", "no probe" if a.no_probe else "1 probe"))
    if a.dry_run:
        say(DRY % (runs, a.rounds, a.rounds))
        say("结论：这是 --dry-run，什么都没发；去掉 --dry-run 才会真跑（在真网关上量过一次：$0.0529、各会话用时加起来 192 秒，pi 1.8.0 · MiniMax-M3.1-Flash，FACTS I13；换更贵或更慢的模型会按比例变）。")
        return 0
    tmp, work = Path(tempfile.mkdtemp(prefix="pinew-delegate-check-")), Path(tempfile.mkdtemp(prefix="pinew-delegate-work-"))
    os.chmod(tmp, 0o700)
    sessions, probe = [], None
    try:
        try:
            lc.setup_agent(tmp / "agent", agent, pname, mid, tmp / "bin", REPO)
        except Stop as e:
            say("delegate-check: " + str(e))
            return 2
        env = dict(os.environ, PI_CODING_AGENT_DIR=str(tmp / "agent"), PI_OFFLINE="1")
        c = SimpleNamespace(pi=pi, env=env, work=work, timeout=a.timeout, seed=a.seed or "%08x" % random.getrandbits(32))
        plan = []
        for r in range(1, a.rounds + 1):
            plan += [(r, "R"), (r, "D")] if r % 2 else [(r, "D"), (r, "R")]
        if not a.no_probe:
            plan.append((1, "P"))
        for i, (r, arm) in enumerate(plan, 1):
            try:
                s = run_session(c, arm, r)
            except Exception:                                        # a bug here must not look like a verdict on the gateway
                s = {"arm": arm, "rnd": r, "turns": {}, "answers": {}, "stats": None, "wall": 0.0, "truth": {},
                     "broken": "delegate-check itself crashed: %s (paste this)" % redact(traceback.format_exc().strip().splitlines()[-1])}
            for line in session_lines(s, i, len(plan)) if s["turns"] else ["[%d/%d] round %d · %s: BROKEN: %s" % (i, len(plan), r, arm, redact(s["broken"]))]:
                say(redact(line))
            if arm == "P":
                probe = s
            else:
                sessions.append(s)
    finally:
        if a.keep:
            say("kept: %s and %s (links, settings and toy projects only; delete them when you are done)" % (tmp, work))
        else:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(work, ignore_errors=True)
    r = judge(sessions)
    verdict, why, n = r["verdict"], r["why"], r["n"]
    say("NUMBERS (pi %s · %s · real gateway · n = %d pair%s, medians; lesson 8 for comparison: follow-up 0.204x, extra cost $0.00127, payback 6.3 follow-ups, MiniMax, FACTS I2-I3):" % (
        ver, key, n["pairs"], "" if n["pairs"] == 1 else "s"))
    for line in number_lines(n):
        say("  " + redact(line))
    if probe and not probe["broken"]:
        pt = probe["turns"]["T1"]
        say("  probe (helper on, the model is not told to use it): %s; first question answered %s; %d request%s, cost %s" % (
            "it used the helper (%d run%s)" % (len(pt["helper"]), "" if len(pt["helper"]) == 1 else "s") if pt["helper"] else "it did not use the helper (%s)" % path_of(pt),
            probe["answers"].get("T1", "none"), pt["requests"], "" if pt["requests"] == 1 else "s", usd(pt["cost"])))
    elif probe:
        say("  probe: BROKEN: " + redact(probe["broken"]))
    total_req = sum(t["requests"] for s in sessions + ([probe] if probe else []) for t in s["turns"].values())
    total = sum(total_cost(s) for s in sessions + ([probe] if probe else []))
    say("VERDICT %s: %s" % (verdict, redact(why)))
    say("total: %d model requests (not counting the helper's own), %s" % (total_req, ("$%.4f" % total) if total else "cost not reported"))
    say("结论：" + redact(conclusion(r, probe)))
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
