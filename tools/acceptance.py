#!/usr/bin/env python3
"""tools/acceptance.py - the v2.0 acceptance run on YOUR gateway: the arena's dev tasks with pi, plain pi against pinew.

    python3 tools/acceptance.py --dry-run     # print the plan, change nothing
    python3 tools/acceptance.py               # run it (about 1-1.5 hours, no input needed); after an interruption just start it again
    python3 tools/acceptance.py --sequential  # the first design (3 batches, 72 runs, 2-3 hours); see below why it is no longer the default
    python3 tools/acceptance.py --tag acc3 --flip   # a second round: new labels, the opposite order on every task (docs/ACCEPTANCE.md section 5)
    python3 tools/acceptance.py --tag rep1 --tasks p05 --pairs 16   # the targeted replication (docs/ACCEPTANCE.md section 3, second supplement): see below
    python3 tools/acceptance.py --probe       # 5-10 minutes, about $0.02: is the gateway serving plain pi and pinew at the same speed right now? (run it BEFORE a long round)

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
                            4 more of them than plain pi ("confirmed"), or, after any run, when even the best case (every pinew run still to come
                            is a spiral, no plain pi run still to come is one) cannot reach "confirmed" any more ("not confirmed": the rest cannot
                            change the answer, it would only cost time).  The rule that reads the count was written down BEFORE the first run
                            (docs/ACCEPTANCE.md section 3, second supplement); the tool only applies it, and the second stop line only
                            shortens the run, it never changes the answer (second supplement, continued; tools/check.py enumerates every continuation).

    probe (--probe)         not a round: the SAME 3,000-token request through plain pi and through pinew, alternating, 4 pairs, and the decode speed of each arm
                            (docs/ACCEPTANCE.md, third supplement).  The replication of 2026-12-06 ran while one arm was served at less than half the speed of
                            the other and nobody knew until it had spent 4 h 38 min; this asks first.  It also records what each arm sent (FACTS N31).

pinew is loaded BY PATH like on your machine, plus its AGENTS.md rules (tools/arena-candidate.py builds the overlay).  Steps, each skipped
when already done: `arena.py setup` (model read from your pi settings.json), `arena.py selftest` (free), the batches (one that stopped half
way continues with --resume), `arena.py report`, tools/acceptance-summary.py (the verdict), `arena.py pack`.  The arena keeps its state in
bench/arena/configs and bench/arena/runs; `pinew.py update` carries both over to the new folder, but do not update in the middle of it.
Needs: Claude Code on PATH (the arena's setup insists on it, pinew's runs never call it), pi, git, python3.  Keep the terminal open and
Windows awake.  Cost: about $0.4 for 48 runs on MiniMax-M3.1-Flash (the first acceptance's 72 runs cost $0.60 at the arena's recomputed prices).
"""
import argparse
import hashlib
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
# what "the same pinew" means: the folders pi loads BY PATH from the repo (the overlay digest only covers settings.json and AGENTS.md).
# Their content fingerprint is stored in every pinew row (variant.payload_sha); tools/arena-candidate.py has the same list (tools/check.py compares them).
PAYLOAD_DIRS = ("extensions", "config", "prompts", "skills")


def arena_code_sha():
    """Short digest of the arena's own code.  The free selftest (about 3 minutes) must have passed on THIS code: a marker written for an older
    copy of the arena says nothing about the copy that is about to spend money, and a pull that changes bench/arena/*.py must not be taken on trust."""
    h = hashlib.sha256()
    for f in sorted(ARENA.glob("*.py")):
        h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def selftest_current(marker):
    """True when the marker file says the selftest passed on the arena code that is here now (the marker is 'DATE TIME DIGEST'; an old
    marker without a digest counts as stale, so the selftest runs once more)."""
    try:
        return marker.read_text().split()[-1] == arena_code_sha()
    except (OSError, IndexError):
        return False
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


def spiral_tally(bl):
    """Over ALL batches of bl that have a usable run, whole pairs or not: (runs of plain pi, spirals of plain pi, runs of pinew, spirals of pinew)."""
    n = {False: [0, 0], True: [0, 0]}
    for b in bl:
        rows = batch_rows(b["label"])
        if rows:
            n[b["pinew"]][0] += 1
            n[b["pinew"]][1] += any(is_spiral(r) for r in rows)
    return n[False][0], n[False][1], n[True][0], n[True][1]


def can_still_confirm(spirals_plain, spirals_pinew, pinew_left):
    """Can the rule still end with "confirmed"?  Its best case: every pinew run still to come is a spiral and no plain pi run still to come is one.
    When even that does not reach the final condition, the answer is "not confirmed" whatever the rest does (the early stop needs a lead of 4 and
    the final condition only 3, so it is out of reach too), and running the rest only costs time.  Exact: tools/check.py enumerates every continuation."""
    sp = spirals_pinew + pinew_left
    return sp - spirals_plain >= PAIR_FINAL and sp >= PAIR_MIN_PINEW


def replication_verdict(pairs, spirals_plain, spirals_pinew, pinew_runs_done, pinew_runs_planned, n_max):
    """The answer so far, from the whole pairs finished (as for pair_decision) and the tally of ALL finished runs, whole pairs or not:
    "confirmed" or "not confirmed" by pair_decision, or "not confirmed" because can_still_confirm says the rest cannot change the answer; None = go on."""
    verdict = pair_decision(pairs, n_max)[0]
    if verdict is None and not can_still_confirm(spirals_plain, spirals_pinew, pinew_runs_planned - pinew_runs_done):
        verdict = "not confirmed"
    return verdict


def replication_status(done, plan, n_max):
    """Where the replication stands, from the batches `done` (a prefix of `plan`): (verdict, spirals of plain pi, spirals of pinew, runs of plain pi, runs of pinew)."""
    rb, sb, rp, sp = spiral_tally(done)
    return replication_verdict(finished_pairs(done), sb, sp, rp, sum(1 for b in plan if b["pinew"]), n_max), sb, sp, rb, rp


def rule_odds(n_max, p_plain, p_pinew, futility=True):
    """What the rule does when plain pi spirals in a share p_plain of its runs and pinew in a share p_pinew, independently (exact, not simulated):
    (the chance it ends with "confirmed", the expected number of pairs that get started).  futility: also stop, "not confirmed", when the best case
    can no longer reach "confirmed" (looked at after every whole pair here; the tool looks after every run, so it can be a little shorter still).
    futility changes the second number only, never the first.  docs/ACCEPTANCE.md quotes these numbers; a check recomputes them."""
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
                    elif futility and not can_still_confirm(sb2, sp2, n_max - k):
                        pass                                            # decided "not confirmed": the rest is not run
                    else:
                        nxt[(sb2, sp2)] = nxt.get((sb2, sp2), 0.0) + w
        state = nxt
    confirmed += sum(w for (sb, sp), w in state.items() if sp - sb >= PAIR_FINAL and sp >= PAIR_MIN_PINEW)
    return confirmed, pairs_run


VERSION_RE = r"\d+\.\d+\.\d+(?:[-+.\w]*)?"      # the arena's own pattern (arena_core.tool_version)


def pi_version_of(binary):
    """What `binary --version` prints now (the first version-like token), or None when it does not run."""
    try:
        r = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(VERSION_RE, (r.stdout or "") + " " + (r.stderr or ""))
    return m.group(0) if r.returncode == 0 and m else None


def ensure_setup(provider, model):
    """`arena.py setup`, unless configs/setup.json already has this model AND the pi it recorded is the pi that runs now: after a pi upgrade
    the recorded version is stale, and the arena would warn at every batch (a free, quick step; it asks no model).  0 = ready, else the exit
    code main() returns."""
    setup_json = ARENA / "configs" / "setup.json"
    pi = {}
    if setup_json.is_file():
        try:
            pi = json.loads(setup_json.read_text(encoding="utf-8")).get("pi") or {}
        except ValueError:
            pass
    have = pi.get("model")
    redo = have is None or not (have == model or have.endswith("/" + model) or model.endswith("/" + str(have)))
    if not redo:
        now = pi_version_of(pi["bin"]) if pi.get("bin") else None
        if now is None or now != pi.get("version"):
            print("pi is %s now, the arena setup recorded %s: running arena.py setup again (free, a few seconds)." % (now or "not runnable", pi.get("version") or "no version"))
            redo = True
    if redo:
        rc, _ = arena("setup", "--pi-provider", provider, "--pi-model", model)
        if rc != 0:
            print("\nsetup failed (exit %s). Send me the last 30 lines of the output above." % rc)
            return 1
    return 0


def build_candidate():
    """Rebuild the pinew overlay folder; False (and a message) when that did not work."""
    r = subprocess.run([sys.executable, str(REPO / "tools" / "arena-candidate.py"), str(CAND)], capture_output=True, text=True)
    if r.returncode != 0:
        print("could not build the pinew overlay in %s: %s" % (CAND, (r.stderr or r.stdout or "").strip()[-400:]))
        return False
    print(r.stdout.strip().splitlines()[0] if r.stdout else "")
    return True


def probe_args(pairs):
    a = ["speedprobe", "--pi-config", str(CAND), "--pairs", str(pairs), "--pi-thinking", "low"]
    for d in PAYLOAD_DIRS:
        a += ["--payload-dir", str(REPO / d)]
    return a


def probe(args, provider, model):
    """--probe: the decode-speed probe (bench/arena/arena_speed.py) through the same overlay and setup a round uses."""
    n = args.probe_pairs
    print("decode-speed probe (docs/ACCEPTANCE.md, third supplement): %d pairs = %d pi runs of ONE request that needs about 3,000 output tokens, plain pi and pinew alternating, thinking low" % (n, 2 * n))
    print("time: about %d-%d minutes; cost: about $0.02 at MiniMax-M3.1-Flash prices.  It writes only the arena's own folders and %s." % (max(3, n), 2 * n + 2, CAND))
    print("model: %s / %s   (from %s)" % (provider, model, agent_dir() / "settings.json"))
    steps = ["arena.py setup --pi-provider %s --pi-model %s        (skipped when configs/setup.json already has this model and the pi that runs now)" % (provider, model),
             "build the pinew candidate overlay                     -> %s" % CAND,
             "arena.py " + " ".join(probe_args(n))]
    for k, step in enumerate(steps, 1):
        print("  %d. %s" % (k, step))
    if args.dry_run:
        print("\n(--dry-run: nothing was run or written)")
        return 0
    if not shutil.which("claude"):
        print("\nClaude Code (`claude`) is not on PATH. The arena's setup needs it even though these runs never call it. Fix PATH (nvm?) and start again.")
        return 2
    if not shutil.which("pi"):
        print("\npi is not on PATH")
        return 2
    rc = ensure_setup(provider, model)
    if rc:
        return rc
    if not build_candidate():
        return 1
    rc, _ = arena(*probe_args(n))
    if rc != 0:
        print("\nthe probe did not finish (exit %s). Send me the last 30 lines of the output above." % rc)
        return 1
    print("\nSend me the output above (or the file on its 'saved' line).  If it says WARNING, do not start a long round now.")
    return 0


def suite_args(i, b):
    a = ["suite", "--label", b["label"], "--tasks", b["tasks"], "--agents", "pi", "--pi-thinking", "low", "--no-pack"]
    if b.get("reps"):
        a += ["--reps", str(b["reps"])]
    if i > 0:
        a += ["--skip", "tasks"]                      # the task check only needs to run once
    if b["pinew"]:
        a += ["--pi-config", str(CAND)]
        for d in PAYLOAD_DIRS:
            a += ["--payload-dir", str(REPO / d)]
    if (ARENA / "runs" / b["label"]).exists():
        a.append("--resume")
    return a


def plan(provider, model, bl):
    steps = ["arena.py setup --pi-provider %s --pi-model %s        (skipped when configs/setup.json already has this model and the pi that runs now)" % (provider, model),
             "arena.py selftest                                     (free, about 3 minutes; skipped while it has passed on this arena code)",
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
    ap.add_argument("--probe", action="store_true", help="not a round: a few-minute check of the decode speed of both arms (docs/ACCEPTANCE.md, third supplement)")
    ap.add_argument("--probe-pairs", type=int, default=4, metavar="N", help="with --probe: pairs of runs (default 4)")
    ap.add_argument("--provider", help="pi provider (default: defaultProvider of your settings.json)")
    ap.add_argument("--model", help="pi model id (default: defaultModel of your settings.json)")
    args = ap.parse_args()
    provider, model = pi_choice(args)
    if not provider or not model:
        print("could not read defaultProvider/defaultModel from %s: pass --provider and --model" % (agent_dir() / "settings.json"))
        return 2
    if args.probe:
        if args.sequential or args.flip or args.tasks or args.pairs or args.tag != "acc2" or args.probe_pairs < 1:
            print("--probe is not a round: use it alone (or with --probe-pairs N, --dry-run)")
            return 2
        return probe(args, provider, model)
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
        print("  added later, same answer, less waiting (docs/ACCEPTANCE.md section 3, second supplement, continued): after any run, when even the best case (every pinew run still to come is a spiral,")
        print("  no plain pi run still to come is one) can no longer reach \"confirmed\", the answer is \"not confirmed\" whatever the rest does, and the rest is not run")
        print("time: it stops by itself, often within 20-90 minutes; at worst 32 runs x 15 minutes = 8 hours.  A spiral of pinew is cut by the budget guard after 6-14 minutes, but a spiral of plain pi runs to the")
        print("  15-minute timeout: the real run of 2026-12-06 had 11 of those in 16 runs and needed 4 h 38 min for all 32.  cost: about $0.03 per run, $0.1-0.9 in all ($0.87 then), at MiniMax-M3.1-Flash prices")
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
    rc = ensure_setup(provider, model)
    if rc:
        return rc
    marker = ARENA / "configs" / ".acceptance-selftest-ok"
    if not selftest_current(marker):
        rc, _ = arena("selftest")
        if rc != 0:
            print("\nselftest failed (exit %s): the arena or a tool is not healthy. Send me the last 40 lines of the output above." % rc)
            return 1
        marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + " " + arena_code_sha() + "\n")
    if not build_candidate():
        return 1
    ran = []
    n_max = args.pairs * len(wanted) if args.pairs else 0
    for i, b in enumerate(bl):
        if args.pairs:
            verdict, sb, sp, rb, rp = replication_status(bl[:i], bl, n_max)
            print("runs finished: plain pi %d (spirals %d), pinew %d (spirals %d)%s" % (rb, sb, rp, sp, "  -> the rule has decided (%s), the rest is not needed" % verdict if verdict else ""), flush=True)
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
        verdict, sb, sp, rb, rp = replication_status(ran, bl, n_max)
        prs = finished_pairs(ran)
        if verdict is None:
            verdict = "not decided (only %d of %d pairs have a usable run in both arms, a run hit a gateway problem: start the same command again)" % (len(prs), n_max)
        elif verdict == "not confirmed" and len(prs) < n_max:
            left = sum(1 for b in bl if b["pinew"]) - rp
            verdict += ("（还有 %d 个 pinew 运行没跑：就算它们全想个不停、普通 pi 剩下的一个都不想，也到不了“确认”，所以剩下的不必跑，结论和跑满一样）" % left if left else
                        "（pinew 的运行都跑完了，普通 pi 剩下的运行只会让差距更小，到不了“确认”，所以不必跑，结论和跑满一样）")
        print("\n结论：复测跑了 %d 个运行（普通 pi %d 个、pinew %d 个），用了 %.0f 分钟。想个不停（一次运行输出 ≥ %d 个 token 或超时）：pinew %d 次，普通 pi %d 次；按先写好的规则：%s。" % (
            rb + rp, rb, rp, (time.time() - t0) / 60, SPIRAL_OUTPUT, sp, sb, verdict))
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
