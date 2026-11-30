#!/usr/bin/env python3
"""tools/acceptance.py - the v2.0 acceptance run on YOUR gateway: the arena's dev tasks with pi, baseline x2 + pinew x1.

    python3 tools/acceptance.py --dry-run     # print the plan, change nothing
    python3 tools/acceptance.py               # run it (about 2-3 hours, no input needed); after an interruption just start it again

The question it answers (ROADMAP v2.0): is pinew NOT WORSE than plain pi on real coding tasks, beyond the noise between two identical
batches? Three batches of the arena's 8 dev tasks x 3 repetitions, in the order base1, pinew, base2 (so gateway drift hits both arms alike):

    acc-base1  plain pi, the arena's blank baseline config           (the noise reference)
    acc-pinew  pinew loaded BY PATH like on your machine, plus the 9 AGENTS.md rules   (tools/arena-candidate.py builds the overlay)
    acc-base2  plain pi again                                         (base1 vs base2 = how big the noise is)

Steps, each skipped when already done: `arena.py setup` (model read from your pi settings.json), `arena.py selftest` (free), the three
suites (a suite that stopped half way continues with --resume), `arena.py report`, `arena.py pack`. The arena keeps its state in
bench/arena/configs and bench/arena/runs; `pinew.py update` carries both over to the new folder, but do not update in the middle of it.
Needs: Claude Code on PATH (the arena's setup insists on it, pinew's runs never call it), pi, git, python3. Keep the terminal open and
Windows awake. Cost: 72 runs of a cheap model, an estimate of $0.4-1.5 on MiniMax-M3.1-Flash (not measured: the arena prints the real
numbers in its report).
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
LABELS = ["acc-base1", "acc-pinew", "acc-base2"]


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


def suite_args(i, label, with_pinew):
    a = ["suite", "--label", label, "--agents", "pi", "--pi-thinking", "low", "--no-pack"]
    if i > 0:
        a += ["--skip", "tasks"]                      # the task check only needs to run once
    if with_pinew:
        a += ["--pi-config", str(CAND)]
    if (ARENA / "runs" / label).exists():
        a.append("--resume")
    return a


def plan(provider, model):
    steps = ["arena.py setup --pi-provider %s --pi-model %s        (skipped when configs/setup.json already has this model)" % (provider, model),
             "arena.py selftest                                     (free, about 3 minutes; skipped once it has passed)",
             "build the pinew candidate overlay                     -> %s" % CAND]
    for i, lb in enumerate(LABELS):
        steps.append("arena.py " + " ".join(suite_args(i, lb, lb == "acc-pinew")).replace("--resume", "[--resume]"))
    steps += ["arena.py report --label " + " --label ".join(LABELS), "arena.py pack                                         (the one results file to send back)"]
    return steps


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print the plan and change nothing")
    ap.add_argument("--provider", help="pi provider (default: defaultProvider of your settings.json)")
    ap.add_argument("--model", help="pi model id (default: defaultModel of your settings.json)")
    args = ap.parse_args()
    provider, model = pi_choice(args)
    if not provider or not model:
        print("could not read defaultProvider/defaultModel from %s: pass --provider and --model" % (agent_dir() / "settings.json"))
        return 2
    print("v2.0 acceptance: 3 batches x 8 dev tasks x 3 repetitions = 72 pi runs, thinking low")
    print("model: %s / %s   (from %s)" % (provider, model, agent_dir() / "settings.json"))
    print("time: about 2-3 hours (the arena's own estimate is 1.5 minutes per run); cost: an estimate of $0.4-1.5 at MiniMax-M3.1-Flash prices")
    for n, step in enumerate(plan(provider, model), 1):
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
    for i, lb in enumerate(LABELS):
        for attempt in range(3):
            a = suite_args(i, lb, lb == "acc-pinew")
            rc, _ = arena(*a)
            if rc == 0:
                break
            print("batch %s did not finish (exit %s); trying to resume (%d/3)" % (lb, rc, attempt + 1), flush=True)
        else:
            print("\nNOT FINISHED: batch %s. Start this command again later (it continues), or send me the last 40 lines above." % lb)
            return 1
    arena("report", *sum([["--label", lb] for lb in LABELS], []))
    rc, out = arena("pack", capture=True)
    files = re.findall(r"(\S+arena-results[^\s]*\.(?:txt|tgz))", out)
    print("\n结论：评测跑完了，用了 %.0f 分钟。" % ((time.time() - t0) / 60))
    for f in files[:2]:
        w = shutil.which("wslpath") and subprocess.run(["wslpath", "-w", f], capture_output=True, text=True).stdout.strip()
        print("结果文件：%s%s" % (f, "   (Windows 里：%s)" % w if w else ""))
    print("请把上面那个 .txt 结果文件上传给我（它不含你的密钥）。")
    return 0 if rc == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
