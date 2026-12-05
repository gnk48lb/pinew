#!/usr/bin/env python3
"""tools/acceptance.py - the v2.0 acceptance run on YOUR gateway: the arena's dev tasks with pi, plain pi against pinew.

    python3 tools/acceptance.py --dry-run     # print the plan, change nothing
    python3 tools/acceptance.py               # run it (about 1-1.5 hours, no input needed); after an interruption just start it again
    python3 tools/acceptance.py --sequential  # the first design (3 batches, 72 runs, 2-3 hours); see below why it is no longer the default
    python3 tools/acceptance.py --tag acc3 --flip   # a second round: new labels, the opposite order on every task (docs/ACCEPTANCE.md section 5)

The question it answers (ROADMAP v2.0): is pinew NOT WORSE than plain pi on real coding tasks, beyond the noise between two identical arms?
The gateway's speed and cache behaviour change from minute to minute (FACTS N1), so the two arms must run side by side in time:

    interleaved (default)   for each of the 8 dev tasks, one after the other: 3 repetitions of plain pi, then 3 of pinew (the order
                            flips on every second task, ABBA), 16 batches `acc2-<task>-base` / `acc2-<task>-pinew`, 48 runs.  A slow or
                            cache-hostile stretch of the gateway then hits both arms of a task alike.
    sequential              the first design: acc-base1 (plain pi), acc-pinew, acc-base2, each batch 8 tasks x 3 repetitions.  Its result
                            (2026-12-02, pi 1.5.0) could not tell: pinew's batch fell into a slow stretch (FACTS N1).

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


def suite_args(i, b):
    a = ["suite", "--label", b["label"], "--tasks", b["tasks"], "--agents", "pi", "--pi-thinking", "low", "--no-pack"]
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
    tasks = None if args.sequential else dev_tasks()
    bl = batches(args.sequential, tasks, flip=args.flip)
    if args.tag != "acc2":
        for b in bl:
            b["label"] = b["label"].replace("acc2-", args.tag + "-", 1)
    if args.sequential:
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
    for i, b in enumerate(bl):
        for attempt in range(3):
            rc, _ = arena(*suite_args(i, b))
            if rc == 0:
                break
            print("batch %s did not finish (exit %s); trying to resume (%d/3)" % (b["label"], rc, attempt + 1), flush=True)
        else:
            print("\nNOT FINISHED: batch %s. Start this command again later (it continues), or send me the last 40 lines above." % b["label"])
            return 1
    labels = [b["label"] for b in bl]
    lab_args = sum([["--label", lb] for lb in labels], [])
    arena("report", *lab_args)
    print("\n" + "=" * 100)
    srun = subprocess.run([sys.executable, str(REPO / "tools" / "acceptance-summary.py")] + lab_args, capture_output=True, text=True)
    print(srun.stdout + srun.stderr, flush=True)
    rc, out = arena("pack", *lab_args, capture=True)
    files = re.findall(r"(\S+arena-results[^\s]*\.(?:txt|tgz))", out)
    verdict = next((l for l in srun.stdout.splitlines() if l.startswith("综合：")), "")
    print("\n结论：评测跑完了，用了 %.0f 分钟。%s" % ((time.time() - t0) / 60, verdict))
    for f in files[:2]:
        w = shutil.which("wslpath") and subprocess.run(["wslpath", "-w", f], capture_output=True, text=True).stdout.strip()
        print("结果文件：%s%s" % (f, "   (Windows 里：%s)" % w if w else ""))
    print("请把上面那个 .txt 结果文件上传给我（它不含你的密钥）。")
    return 0 if rc == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
