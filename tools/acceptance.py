#!/usr/bin/env python3
"""tools/acceptance.py - the v2.0 acceptance run on YOUR gateway: the arena's dev tasks with pi, plain pi against pinew.

    python3 tools/acceptance.py --dry-run     # print the plan, change nothing
    python3 tools/acceptance.py               # run it (about 1-1.5 hours, no input needed); after an interruption just start it again
    python3 tools/acceptance.py --sequential  # the first design (3 batches, 72 runs, 2-3 hours); see below why it is no longer the default
    python3 tools/acceptance.py --tag acc3 --flip   # a second round: new labels, the opposite order on every task (docs/ACCEPTANCE.md section 5)
    python3 tools/acceptance.py --tag rep1 --tasks p05 --pairs 16   # the targeted replication (docs/ACCEPTANCE.md section 3, second supplement): see below

The question it answers (ROADMAP v2.0): is pinew NOT WORSE than plain pi on real coding tasks, beyond the noise between two identical arms?
The gateway's speed and cache behaviour change from minute to minute (FACTS N1), so the two arms must run side by side in time:

    interleaved (default)   for each of the 8 dev tasks, one after the other: 3 repetitions of plain pi, then 3 of pinew (the order
                            flips on every second task, ABBA), 16 batches `acc2-<task>-base` / `acc2-<task>-pinew`, 48 runs.  A slow or
                            cache-hostile stretch of the gateway then hits both arms of a task alike.
    sequential              the first design: acc-base1 (plain pi), acc-pinew, acc-base2, each batch 8 tasks x 3 repetitions.  Its result
                            (2026-12-02, pi 1.5.0) could not tell: pinew's batch fell into a slow stretch (FACTS N1).

    replication (--pairs)   one task (p05), up to 16 PAIRS, each pair = one run of plain pi and one of pinew, side by side, the order flips on every
                            pair (ABBA), one repetition per batch (so every run keeps its event log).  It counts SPIRALS (a run with 40,000 or
                            more output tokens, or a timed-out one: the model keeps thinking and never converges) and stops early when pinew has
                            4 more of them than plain pi.  The rule that reads the count was written down BEFORE the first run
                            (docs/ACCEPTANCE.md section 3, second supplement); the tool only applies it.

pinew is loaded BY PATH like on your machine, plus its AGENTS.md rules (tools/arena-candidate.py builds the overlay).  Steps, each skipped
when already done: `arena.py setup` (model read from your pi settings.json), `arena.py selftest` (free), the batches (one that stopped half
way continues with --resume), `arena.py report`, tools/acceptance-summary.py (the verdict), `arena.py pack`.  The arena keeps its state in
bench/arena/configs and bench/arena/runs; `pinew.py update` carries both over to the new folder, but do not update in the middle of it.
Needs: Claude Code on PATH (the arena's setup insists on it, pinew's runs never call it), pi, git, python3.  Keep the terminal open and
Windows awake.  Cost: about $0.4 for 48 runs on MiniMax-M3.1-Flash (the first acceptance's 72 runs cost $0.60 at the arena's recomputed prices).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ARENA = REPO / "bench" / "arena"
CAND = Path.home() / ".cache" / "pinew" / "arena-candidate"
SEQ_LABELS = ["acc-base1", "acc-pinew", "acc-base2"]
# the replication rule (docs/ACCEPTANCE.md section 3, second supplement); the numbers are part of that text, change both or neither
SPIRAL_OUTPUT = 40000     # output tokens of one run from which it counts as a spiral (= the soft limit of extensions/budget-guard.ts; the largest normal p05 run had 14,000)
PAIR_EARLY = 4            # stop at once, "confirmed", when pinew has this many more spirals than plain pi (not before the last pair is the only way to say "not confirmed")
PAIR_FINAL = 3           # after the last pair: confirmed when pinew has at least this many more spirals ...
PAIR_MIN_PINEW = 4       # ... and at least this many spirals in all


def agent_dir():
    return Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent")


def pi_choice(args):
    provider, model = args.provider, args.model
    f = agent_dir() / "settings.json"
    if (not provider or not model) and f.is_file():
        try:
            s = json.loads(f.read_text(encoding="utf-8-sig"))
            provider, model = provider or s.get("defaultProvider"), model or s.get("defaultModel")
        except ValueError:
            pass
    return provider, model


def arena(*a, capture=False):
    cmd = [sys.executable, "arena.py"] + list(a)
    print("$ python3 arena.py " + " ".join(a), flush=True)
    if capture:
        r = subprocess.run(cmd, cwd=str(ARENA), capture_output=True, text=True)
        print(r.stdout + r.stderr, flush=True)
        return r.returncode, r.stdout + r.stderr
    return subprocess.run(cmd, cwd=str(ARENA)).returncode, ""


def dev_tasks():
    """The arena's dev tasks that this machine can run (the same list `--tasks dev` expands to)."""
    sys.path.insert(0, str(ARENA))
    import arena_core
    return arena_core.select_tasks(str(ARENA), "dev", say=lambda m: print(m))


def batches(sequential, tasks=None, flip=False):
    """The ordered batches: dicts with label, pinew (bool), tasks (a --tasks value).  flip: the opposite order for every task (a second round)."""
    if sequential:
        return [{"label": lb, "pinew": lb == "acc-pinew", "tasks": "dev"} for lb in SEQ_LABELS]
    out = []
    for i, t in enumerate(tasks or dev_tasks()):
        pair = [{"label": "acc2-%s-base" % t, "pinew": False, "tasks": t}, {"label": "acc2-%s-pinew" % t, "pinew": True, "tasks": t}]
        out += pair if (i % 2 == 0) != flip else pair[::-1]          # ABBA: neither arm always goes first
    return out


def pair_batches(tasks, n_pairs, tag):
    """The replication: for every pair index, for every task, one batch of plain pi and one of pinew with ONE repetition each; the order flips on every pair."""
    out = []
    for i in range(n_pairs):
        for t in tasks:
            pair = [{"label": "%s-%s-%02d-base" % (tag, t, i + 1), "pinew": False, "tasks": t, "reps": 1},
                    {"label": "%s-%s-%02d-pinew" % (tag, t, i + 1), "pinew": True, "tasks": t, "reps": 1}]
            out += pair if i % 2 == 0 else pair[::-1]
    return out


def batch_rows(label):
    """The usable result rows of one batch under bench/arena/runs: the newest attempt per run, without runs that never reached the model."""
    f = ARENA / "runs" / label / "results.jsonl"
    best = {}
    if f.is_file():
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            k = r.get("run_id")
            if k not in best or (r.get("attempt") or 1) > (best[k].get("attempt") or 1):
                best[k] = r
    return [r for r in best.values() if r.get("tokens") and r.get("series")]


def is_spiral(r):
    return bool(r.get("timed_out")) or ((r.get("tokens") or {}).get("output") or 0) >= SPIRAL_OUTPUT


def finished_pairs(bl):
    """[(plain pi spiral?, pinew spiral?)] for the pairs of batches in bl (two by two) of which BOTH arms have a usable run."""
    out = []
    for k in range(0, len(bl) - 1, 2):
        rows = {b["pinew"]: batch_rows(b["label"]) for b in bl[k:k + 2]}
        if rows[False] and rows[True]:
            out.append((any(is_spiral(r) for r in rows[False]), any(is_spiral(r) for r in rows[True])))
    return out


def pair_decision(pairs, n_max):
    """The pre-registered rule.  pairs: [(plain pi spiral?, pinew spiral?)] of the finished pairs in order, n_max: the number of pairs planned.
    Returns (verdict, spirals of plain pi, spirals of pinew); verdict: "confirmed", "not confirmed" (only after the last pair) or None (go on)."""
    sb = sp = 0
    for k, (b, p) in enumerate(pairs[:n_max], 1):
        sb += bool(b)
        sp += bool(p)
        if sp - sb >= PAIR_EARLY and k < n_max:
            return "confirmed", sb, sp
    if len(pairs) >= n_max:
        return ("confirmed" if sp - sb >= PAIR_FINAL and sp >= PAIR_MIN_PINEW else "not confirmed"), sb, sp
    return None, sb, sp


def rule_odds(n_max, p_plain, p_pinew):
    """What the rule does when plain pi spirals in a share p_plain of its runs and pinew in a share p_pinew, independently (exact, not simulated):
    (the chance it ends with "confirmed", the expected number of pairs that get run).  docs/ACCEPTANCE.md quotes these numbers; a check recomputes them."""
    state = {(0, 0): 1.0}
    confirmed = pairs_run = 0.0
    for k in range(1, n_max + 1):
        pairs_run += sum(state.values())
        nxt = {}
        for (sb, sp), pr in state.items():
            for xb, wb in ((1, p_plain), (0, 1 - p_plain)):
                for xp, wp in ((1, p_pinew), (0, 1 - p_pinew)):
                    sb2, sp2, w = sb + xb, sp + xp, pr * wb * wp
                    if sp2 - sb2 >= PAIR_EARLY and k < n_max:
                        confirmed += w                                  # stopped early
                    else:
                        nxt[(sb2, sp2)] = nxt.get((sb2, sp2), 0.0) + w
        state = nxt
    confirmed += sum(w for (sb, sp), w in state.items() if sp - sb >= PAIR_FINAL and sp >= PAIR_MIN_PINEW)
    return confirmed, pairs_run


def suite_args(i, b):
    a = ["suite", "--label", b["label"], "--tasks", b["tasks"], "--agents", "pi", "--pi-thinking", "low", "--no-pack"]
    if b.get("reps"):
        a += ["--reps", str(b["reps"])]
    if i > 0:
        a += ["--skip", "tasks"]                      # the task check only needs to run once
    if b["pinew"]:
        a += ["--pi-config", str(CAND)]
    if (ARENA / "runs" / b["label"]).exists():
        a.append("--resume")
    return a


def plan(provider, model, bl):
    steps = ["arena.py setup --pi-provider %s --pi-model %s        (skipped when configs/setup.json already has this model)" % (provider, model),
             "arena.py selftest                                     (free, about 3 minutes; skipped once it has passed)",
             "build the pinew candidate overlay                     -> %s" % CAND]
    for i, b in enumerate(bl):
        steps.append("arena.py " + " ".join(suite_args(i, b)).replace("--resume", "[--resume]"))
    labels = [b["label"] for b in bl]
    steps += ["arena.py report --label " + " --label ".join(labels),
              "python3 tools/acceptance-summary.py --label " + " --label ".join(labels) + "      (the verdict: ratios with intervals, cache health)",
              "arena.py pack --label " + " --label ".join(labels) + "          (the one results file to send back)"]
    return steps


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print the plan and change nothing")
    ap.add_argument("--sequential", action="store_true", help="the first design: acc-base1, acc-pinew, acc-base2 one after the other (72 runs)")
    ap.add_argument("--tag", default="acc2", help="label prefix of the interleaved batches (default acc2); a NEW experiment needs a new tag, or --resume finds everything done")
    ap.add_argument("--flip", action="store_true", help="the opposite order for every task (the ABBA pattern starts with pinew): for a second round (--tag acc3), so that over both rounds every task ran in both orders")
    ap.add_argument("--tasks", help="with --pairs: the dev task(s) to replicate, a comma list (the replication is p05: --tasks p05)")
    ap.add_argument("--pairs", type=int, metavar="N", help="the targeted replication: up to N pairs (one run of plain pi + one of pinew each, alternating run by run) of --tasks; stops early by the pre-registered rule")
    ap.add_argument("--provider", help="pi provider (default: defaultProvider of your settings.json)")
    ap.add_argument("--model", help="pi model id (default: defaultModel of your settings.json)")
    args = ap.parse_args()
    provider, model = pi_choice(args)
    if not provider or not model:
        print("could not read defaultProvider/defaultModel from %s: pass --provider and --model" % (agent_dir() / "settings.json"))
        return 2
    if args.flip and args.sequential:
        print("--flip belongs to the interleaved design; --sequential has a fixed order")
        return 2
    if bool(args.tasks) != bool(args.pairs):
        print("--tasks and --pairs belong together: the replication is  --tag rep1 --tasks p05 --pairs 16")
        return 2
    if args.pairs and (args.sequential or args.flip or args.pairs < 1):
        print("--pairs is its own design: it has no --sequential or --flip (the order flips on every pair by itself), and needs at least 1 pair")
        return 2
    tasks = None if args.sequential else dev_tasks()
    if args.pairs:
        wanted = [t.strip() for t in args.tasks.split(",") if t.strip()]
        unknown = [t for t in wanted if t not in tasks]
        if not wanted or unknown:
            print("not a dev task this machine can run: %s (available: %s)" % (", ".join(unknown) or args.tasks, ", ".join(tasks)))
            return 2
        tag = args.tag if args.tag != "acc2" else "rep1"             # a new experiment needs a new tag (see --tag)
        bl = pair_batches(wanted, args.pairs, tag)
    else:
        bl = batches(args.sequential, tasks, flip=args.flip)
        if args.tag != "acc2":
            for b in bl:
                b["label"] = b["label"].replace("acc2-", args.tag + "-", 1)
    if args.pairs:
        print("targeted replication (docs/ACCEPTANCE.md section 3, second supplement): %s, up to %d pairs (plain pi + pinew, alternating run by run) = up to %d pi runs, thinking low" % (
            ",".join(wanted), args.pairs, 2 * args.pairs * len(wanted)))
        print("rule, fixed before the first run: a SPIRAL = a run with %d or more output tokens, or a timed-out one.  Stop at once, \"confirmed\", when pinew has %d more spirals than plain pi;" % (SPIRAL_OUTPUT, PAIR_EARLY))
        print("  after the last pair: \"confirmed\" when pinew has at least %d more and at least %d in all, else \"not confirmed\"" % (PAIR_FINAL, PAIR_MIN_PINEW))
        print("time: about 45-90 minutes (it stops by itself; a spiral run is cut by the budget guard after about 9 minutes); cost: about $0.3-0.6 at MiniMax-M3.1-Flash prices")
    elif args.sequential:
        print("v2.0 acceptance, sequential design: 3 batches x 8 dev tasks x 3 repetitions = 72 pi runs, thinking low")
        print("time: about 2-3 hours; cost: about $0.6 at MiniMax-M3.1-Flash prices (measured by the first run)")
    else:
        print("v2.0 acceptance, interleaved design%s: %d dev tasks x (3 runs plain pi + 3 runs pinew) = %d pi runs, thinking low" % (
            ", flipped order (second round: pinew goes first on the first task)" if args.flip else "", len(tasks), 6 * len(tasks)))
        print("time: about 1-1.5 hours (the first acceptance needed 25 / 43 / 35 minutes per 24 runs); cost: about $0.4 at MiniMax-M3.1-Flash prices")
    print("model: %s / %s   (from %s)" % (provider, model, agent_dir() / "settings.json"))
    for n, step in enumerate(plan(provider, model, bl), 1):
        print("  %d. %s" % (n, step))
    if args.dry_run:
        print("\n(--dry-run: nothing was run or written)")
        return 0
    if not shutil.which("claude"):
        print("\nClaude Code (`claude`) is not on PATH. The arena's setup needs it even though these runs never call it. Fix PATH (nvm?) and start again.")
        return 2
    if not shutil.which("pi"):
        print("\npi is not on PATH")
        return 2
    t0 = time.time()
    setup_json = ARENA / "configs" / "setup.json"
    have = None
    if setup_json.is_file():
        try:
            have = (json.loads(setup_json.read_text(encoding="utf-8")).get("pi") or {}).get("model")
        except ValueError:
            pass
    if have is None or not (have == model or have.endswith("/" + model) or model.endswith("/" + str(have))):
        rc, _ = arena("setup", "--pi-provider", provider, "--pi-model", model)
        if rc != 0:
            print("\nsetup failed (exit %s). Send me the last 30 lines of the output above." % rc)
            return 1
    marker = ARENA / "configs" / ".acceptance-selftest-ok"
    if not marker.exists():
        rc, _ = arena("selftest")
        if rc != 0:
            print("\nselftest failed (exit %s): the arena or a tool is not healthy. Send me the last 40 lines of the output above." % rc)
            return 1
        marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
    r = subprocess.run([sys.executable, str(REPO / "tools" / "arena-candidate.py"), str(CAND)], capture_output=True, text=True)
    print(r.stdout.strip().splitlines()[0] if r.stdout else r.stderr)
    ran = []
    for i, b in enumerate(bl):
        if args.pairs and i % 2 == 0:
            verdict, sb, sp = pair_decision(finished_pairs(bl[:i]), args.pairs * len(wanted))
            print("pairs finished: %d, spirals: plain pi %d, pinew %d%s" % (i // 2, sb, sp, "  -> the rule has decided (%s), the rest is not needed" % verdict if verdict else ""), flush=True)
            if verdict:
                break
        for attempt in range(3):
            rc, _ = arena(*suite_args(i, b))
            if rc == 0:
                break
            print("batch %s did not finish (exit %s); trying to resume (%d/3)" % (b["label"], rc, attempt + 1), flush=True)
        else:
            print("\nNOT FINISHED: batch %s. Start this command again later (it continues), or send me the last 40 lines above." % b["label"])
            return 1
        ran.append(b)
    labels = [b["label"] for b in ran]
    lab_args = sum([["--label", lb] for lb in labels], [])
    arena("report", *lab_args)
    print("\n" + "=" * 100)
    srun = subprocess.run([sys.executable, str(REPO / "tools" / "acceptance-summary.py")] + lab_args, capture_output=True, text=True)
    if args.pairs:
        print("(the table below is for reading only; the replication is judged by the spiral count, see the line 结论 at the end)")
    print(srun.stdout + srun.stderr, flush=True)
    rc, out = arena("pack", *lab_args, capture=True)
    files = re.findall(r"(\S+arena-results[^\s]*\.(?:txt|tgz))", out)
    if args.pairs:
        prs = finished_pairs(ran)
        verdict, sb, sp = pair_decision(prs, args.pairs * len(wanted))
        verdict = verdict or "not decided (only %d of %d pairs have a usable run in both arms, a run hit a gateway problem: start the same command again)" % (len(prs), args.pairs * len(wanted))
        print("\n结论：复测跑了 %d 对，用了 %.0f 分钟。想个不停（一次运行输出 ≥ %d 个 token 或超时）：pinew %d 次，普通 pi %d 次；按先写好的规则：%s。" % (
            len(prs), (time.time() - t0) / 60, SPIRAL_OUTPUT, sp, sb, verdict))
    else:
        verdict = next((l for l in srun.stdout.splitlines() if l.startswith("综合：")), "")
        print("\n结论：评测跑完了，用了 %.0f 分钟。%s" % ((time.time() - t0) / 60, verdict))
    for f in files[:2]:
        w = shutil.which("wslpath") and subprocess.run(["wslpath", "-w", f], capture_output=True, text=True).stdout.strip()
        print("结果文件：%s%s" % (f, "   (Windows 里：%s)" % w if w else ""))
    print("请把上面那个 .txt 结果文件上传给我（它不含你的密钥）。")
    return 0 if rc == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
