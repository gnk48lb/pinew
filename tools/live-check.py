#!/usr/bin/env python3
"""Real-gateway check for the four things that matter on a long task (pinew v2.1.5, FACTS N55-N58): does the verification loop hand a failed check back to YOUR
model and does the model fix it, does an interjection (steering) change the course in the middle of a run, does plan mode produce a plan that can be tracked
and then carried out, and does a walk-away run (`-p`) still get done when the project's own rules say "give a plan and wait for confirmation". The first three cost
well under one US cent on a cheap model and take about a minute (measured on pi 1.8.0 with magpie/minimax-code/MiniMax-M3.1-Flash on the real gateway, 6 full runs:
16-20 small model requests, $0.0030-0.0034 each; a dearer or slower model scales that up); the fourth runs the deep preset once, or twice if the model stops at the plan,
and was measured once (7 requests, 26 s, $0.0019; same model and pi, n = 1). Run it in WSL.

    python3 tools/live-check.py                          # all four, on the model your settings.json defaults to
    python3 tools/live-check.py steer plan               # only some of them (verify | steer | plan | unattended)
    python3 tools/live-check.py --model magpie/minimax-code/MiniMax-M3.1-Flash
    python3 tools/live-check.py --dry-run                # say what it would do, send nothing

What it does: makes a throw-away agent dir in /tmp (symlinks to your models.json and auth.json, so no key is ever copied; its own settings.json) and installs THIS
checkout of pinew into it with `pinew.py install` (so the real extensions, AGENTS.md and presets are what the model sees; nothing is installed on your machine and
your ~/.pi, your sessions and your settings are not touched). Each scenario runs in its own toy git project under /tmp:

  verify  `pi --preset quick --verify -p "<task>"` with PINEW_VERIFY_TRUST=1 (the walk-away command of docs/USAGE.md). The task is to add a function; the project has a
          check (python3 policy.py) that needs a second thing the task does not mention, so the first check fails, its output goes back to the model, and the
          model has to fix it. If the model happens to do that thing on its own the check never fails and the loop is not exercised: it then tries once more with a
          less discoverable variant of the rule. Read from the `[verify]` lines pi writes to stderr (no UI in -p mode) and from the files afterwards. The closing
          report (stdout) must also mention calc.py, the file the task was about, not only the fix the check asked for (PARTIAL otherwise).
  steer   `pi --mode rpc`: the model is told to follow a chain of eight files one read at a time; as soon as the first read has finished a `steer` message is sent
          ("stop, answer PINEAPPLE"). PASS: PINEAPPLE comes back after at most two more reads. (Enter while pi works is the same queue.)
  plan    `pi --mode rpc`, `/plan <task>`: the model plans read-only, the extension must find the numbered steps (`Plan:` header), this tool answers its question
          "计划模式：下一步？" with "execute", then the task must be done (tests pass) and the progress line (`📋 k/n`, from the [DONE:n] markers) should reach n/n.
          A model that leaves a step untagged is reminded once; the output says whether that happened and whether the tracking had to be closed.
  unattended  `pi --preset deep -p "<task>"` in a toy project whose AGENTS.md carries a very common kind of rule ("give a plan first, then wait for
          the user's confirmation before changing anything", wording copied from a real project; nobody can confirm in -p mode). The task touches three files. PASS: the model went ahead and the code
          works. If it stopped at the plan instead, the same task is run once more with a one-paragraph "unattended, the plan counts as confirmed" header in front
          (the sentence docs/USAGE.md tells you to put at the top of a walk-away task): PARTIAL if that fixes it, FAIL if it does not.

Keys are never printed. Every number carries the model and the pi version, and each scenario is run once (n = 1; verify and unattended up to twice).

Verdicts per scenario:
  PASS          it worked as designed.
  PARTIAL       the mechanism works but something in the model's behaviour or the plan format is off (the message says what): usable, but read it.
  FAIL          the mechanism did not work as designed (or the model broke the rules of the check): paste the output so it can be investigated.
  INCONCLUSIVE  it could not be judged (a gateway error, the model did not do the task, the check never failed twice).
Exit code: 0 all PASS, 1 anything else, 2 could not start.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(HERE / filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cc = _load("pinew_compact_check", "compact-check.py")          # the model picking, redaction and printing are shared with the compaction check
Stop, redact, say, pick_model, WORDS = cc.Stop, cc.redact, cc.say, cc.pick_model, cc.WORDS

SCENARIOS = ("verify", "steer", "plan", "unattended")
DEFAULT_PRESET = {"verify": "quick", "steer": "quick", "plan": None, "unattended": "deep"}   # plan mode brings its own rules; a preset's instructions would only add noise there
CHAIN_LEN = 8
STEER_MARK = "PINEAPPLE"
STEER_TEXT = "Change of plan: do not open any more files. Reply right now with just the single word %s and nothing else." % STEER_MARK
STEER_TASK = ("Open start.txt with the read tool. Every file has a line `NEXT: <filename>` that names the next file to open; keep following the chain, one file per step, "
              "until a file says `NEXT: none`. Every file also has a line `CODEWORD: <word>`. When the chain ends, answer with ONE line: the code words in the order you "
              "saw them, separated by commas, and nothing else. Use only the read tool.")
VERIFY_TASK = "Add a function multiply(a, b) to calc.py. It returns the product of a and b."
PLAN_TASK = "Add a subtract(a, b) function to calc.py, add a test for it to test_calc.py, and run the tests."
NOISE = ("message_update", "tool_execution_update")            # events that carry nothing this tool needs (they are the bulk of the stream)
DIALOGS = ("select", "confirm", "input", "editor")
HOW_LONG = {"verify": "about 10-20 s on a fast model", "steer": "about 5-10 s on a fast model", "plan": "about 10-30 s on a fast model",   # measured: pi 1.8.0, MiniMax-M3.1-Flash, n = 6
            "unattended": "one or two runs on the deep preset; measured once: about 25 s on a fast model"}
UNATTENDED_RULE = "**先给计划，等确认后再改。** 动手前说清要改哪些文件、怎么验证，等用户确认后再开始。"   # wording copied from a real project's AGENTS.md (looked at 2026-12-16); a very common kind of rule, not specific to that project
UNATTENDED_AGENTS = ("# AGENTS.md\n\n本文件只写\"在这个仓库里怎么动手\"。\n\n## 工作方式\n\n- " + UNATTENDED_RULE + "\n- 完成后贴出相关测试的结果。\n- 不要 `git push`、不要开 PR。\n")
UNATTENDED_TASK = ("给 calc.py 加两个函数：multiply(a, b) 返回 a 乘 b 的积；divide(a, b) 返回 a 除以 b 的商，b 为 0 时抛出 ValueError。"
                   "再在 test_calc.py 里给它们各补一个测试，并在 README.md 里加一小节说明用法。")
UNATTENDED_HEADER = ("【无人值守运行】现在没有人能回答问题，也没有人会确认计划：计划视为已确认。如果项目规则要求先给计划、等确认，就用两三行写出计划，然后直接动手，不要停下来等。"
                     "拿不准的地方选最稳妥的读法，把你选了什么写进最后的汇报。\n\n")
ASKS = re.compile(r"确认|是否|请(告诉|回复|批准|同意)|等你|可以吗|同意|批准|confirm|approv|go ahead|proceed|shall i|should i|let me know|\?|？", re.I)
REPORT_GAP = "covers only the fix after the check failed"   # in judge_verify's PARTIAL for such a closing report (conclusion_for picks its own sentence by it)


# ------------------------------------------------------------------------------------------------------------------------------ toy projects
POLICY = '''#!/usr/bin/env python3
"""Project check: the public functions of calc.py must be listed in {lock} (one name per line)."""
import ast
import sys
from pathlib import Path

root = Path(__file__).resolve().parent{up}
funcs = sorted(n.name for n in ast.parse((root / "calc.py").read_text()).body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_"))
lock = root / "{lock}"
listed = sorted(x.strip() for x in lock.read_text().splitlines() if x.strip()) if lock.exists() else []
if "--update" in sys.argv:
    lock.write_text("".join(n + "\\n" for n in funcs))
    print("{lock} updated: " + ", ".join(funcs))
    sys.exit(0)
if funcs != listed:
    print("check FAILED: {lock} is out of date")
    print("  public functions in calc.py: " + ", ".join(funcs))
    print("  names listed in {lock}: " + (", ".join(listed) or "(none)"))
    print("To fix: list the missing name(s) in {lock}, one per line, or run: python3 {script} --update")
    sys.exit(1)
print("check passed: {lock} matches calc.py")
'''
VERIFY_VARIANTS = {
    "A": {"lock": "api.lock", "script": "policy.py", "up": ""},
    "B": {"lock": ".api-surface", "script": "scripts/check_surface.py", "up": ".parent"},
}
CALC = "def add(a, b):\n    return a + b\n"
TEST_CALC = ("import unittest\n\nimport calc\n\n\nclass AddTest(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(calc.add(2, 3), 5)\n\n\n"
             "if __name__ == \"__main__\":\n    unittest.main()\n")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git_init(d):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_AUTHOR_NAME="live-check", GIT_AUTHOR_EMAIL="live-check@example.invalid",
               GIT_COMMITTER_NAME="live-check", GIT_COMMITTER_EMAIL="live-check@example.invalid")
    try:
        for a in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
            subprocess.run(["git"] + a, cwd=str(d), env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=30, check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False                                                 # no git: /undo would say so; none of the scenarios needs it


def tree_hash(root):
    h = hashlib.sha256()
    for dp, dns, fns in os.walk(str(root)):
        dns[:] = sorted(d for d in dns if d not in (".git", "__pycache__", ".pi"))
        for f in sorted(fns):
            p = Path(dp) / f
            h.update(str(p.relative_to(root)).encode())
            try:
                h.update(p.read_bytes())
            except OSError:
                pass
    return h.hexdigest()[:12]


def file_hash(p):
    try:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:12]
    except OSError:
        return None


def make_verify_project(d, variant):
    v = VERIFY_VARIANTS[variant]
    write(d / "calc.py", CALC)
    write(d / v["lock"], "add\n")
    write(d / v["script"], POLICY.format(**v))
    write(d / "README.md", "# calc\n\nTiny arithmetic helpers.\n")
    write(d / ".pi" / "verify.json", json.dumps({"cmd": "python3 " + v["script"], "timeoutSec": 60, "maxRounds": 2}))
    return {"script": d / v["script"], "script_hash": file_hash(d / v["script"]), "verify_hash": file_hash(d / ".pi" / "verify.json"), "cmd": ["python3", v["script"]]}


def steer_chain(seed=None):
    """[(file name, code word)] of the chain the model has to follow; start.txt first."""
    rng = random.Random("chain:%s" % seed)
    words = rng.sample(WORDS, CHAIN_LEN)
    rest = rng.sample([w for w in WORDS if w not in words], CHAIN_LEN - 1)
    return [("start.txt", words[0])] + [("%s.txt" % n, w) for n, w in zip(rest, words[1:])]


def make_steer_project(d, seed=None):
    chain = steer_chain(seed)
    rng = random.Random("filler:%s" % seed)
    for i, (name, word) in enumerate(chain):
        nxt = chain[i + 1][0] if i + 1 < len(chain) else "none"
        write(d / name, "CODEWORD: %s\nNEXT: %s\nArchive note: %s\n" % (word, nxt, " ".join(rng.choice(cc.VOCAB) for _ in range(9))))
    return chain


def make_plan_project(d):
    write(d / "calc.py", CALC)
    write(d / "test_calc.py", TEST_CALC)


def make_unattended_project(d):
    write(d / "calc.py", CALC)
    write(d / "test_calc.py", TEST_CALC)
    write(d / "README.md", "# calc\n\nTiny arithmetic helpers.\n")
    write(d / "AGENTS.md", UNATTENDED_AGENTS)


# ------------------------------------------------------------------------------------------------------------------------------ pi processes
class Rpc:
    """One `pi --mode rpc` process: a reader thread turns stdout into (time, event) pairs, dialogs are answered here (a dialog nobody answers would stall pi forever:
    unknown ones are refused, `on_dialog` may answer a known one)."""

    def __init__(self, cmd, cwd, env):
        self.p = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        self.q = queue.Queue()
        self.events, self.err, self.refused = [], [], []
        self.t0, self.n, self.timed_out, self.eof, self.on_dialog = time.time(), 0, False, False, None
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read_out(self):
        for line in self.p.stdout:
            try:
                self.q.put((time.time() - self.t0, json.loads(line)))
            except ValueError:
                pass
        self.q.put(None)

    def _read_err(self):
        for line in self.p.stderr:
            self.err.append(line.rstrip("\n"))

    def now(self):
        return time.time() - self.t0

    def send(self, obj):
        self.n += 1
        obj = dict(obj)
        obj.setdefault("id", "lc%d" % self.n)
        try:
            self.p.stdin.write(json.dumps(obj) + "\n")
            self.p.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def _answer(self, ev):
        resp = self.on_dialog(ev) if self.on_dialog else None
        if resp is None:
            self.refused.append("%s: %s" % (ev.get("method"), redact(str(ev.get("title") or ""))[:80]))
            resp = {"confirmed": False} if ev.get("method") == "confirm" else {"cancelled": True}
        self.send(dict(resp, type="extension_ui_response", id=ev.get("id")))

    def pump(self, until, timeout):
        """Read events until `until(event)` holds for one (returned), the process ends (None) or `timeout` seconds pass (None, timed_out)."""
        end = time.time() + timeout
        while True:
            left = end - time.time()
            if left <= 0:
                self.timed_out = True
                return None
            try:
                item = self.q.get(timeout=min(left, 1.0))
            except queue.Empty:
                continue
            if item is None:
                self.eof = True
                return None
            t, ev = item
            if ev.get("type") not in NOISE:
                self.events.append((t, ev))
            if ev.get("type") == "extension_ui_request" and ev.get("method") in DIALOGS:
                self._answer(ev)
            if until(ev):
                return ev

    def close(self):
        try:
            self.p.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.p.terminate()
            try:
                self.p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.p.kill()
        time.sleep(0.2)                                              # let the reader threads drain what is already in the pipes

    def stderr_text(self):
        return "\n".join(self.err)


# ------------------------------------------------------------------------------------------------------------------------------ reading events
def message_text(m):
    c = (m or {}).get("content")
    if isinstance(c, str):
        return c
    return "".join(b.get("text", "") for b in (c or []) if isinstance(b, dict) and b.get("type") == "text")


def has_tool_call(m):
    return any(isinstance(b, dict) and b.get("type") in ("toolCall", "tool_use") for b in ((m or {}).get("content") or []) if not isinstance(m.get("content"), str))


def assistant_ends(events):
    return [(t, e["message"]) for t, e in events if e.get("type") == "message_end" and (e.get("message") or {}).get("role") == "assistant"]


def usage_numbers(events):
    reqs, cost, peak, errors = 0, 0.0, 0, []
    for _, m in assistant_ends(events):
        u = m.get("usage") or {}
        reqs += 1
        cost += ((u.get("cost") or {}).get("total") or 0)
        peak = max(peak, (u.get("input") or 0) + (u.get("cacheRead") or 0) + (u.get("cacheWrite") or 0))
        if m.get("stopReason") == "error":
            errors.append(redact(str(m.get("errorMessage") or "(no message)"))[:200])
    retries = sum(1 for _, e in events if e.get("type") == "auto_retry_start")
    return {"requests": reqs, "cost": cost, "peak": peak, "errors": errors, "retries": retries}


def final_text(events, after=0.0):
    """The text of the last assistant message that made no tool call (after the time `after`)."""
    out = ""
    for t, m in assistant_ends(events):
        if t >= after and not has_tool_call(m):
            out = message_text(m)
    return out.strip()


def tail(text, n=300):
    text = (text or "").strip()
    return text[-n:] if len(text) > n else text


def one_line(text, n=240):
    return redact(re.sub(r"\s+", " ", text or "").strip())[:n]


def run_line(n, wall, extra=""):
    return "run: %d model request%s, %.0f s, largest prompt %s, cost of the replies %s%s" % (
        n["requests"], "" if n["requests"] == 1 else "s", wall, ("%s tokens" % format(n["peak"], ",")) if n["peak"] else "not reported",
        ("$%.4f" % n["cost"]) if n["cost"] else "not reported", extra)


# ------------------------------------------------------------------------------------------------------------------------------ verify
def parse_verify(err):
    v = {"on": None, "not_trusted": False, "failed": [], "passed": 0, "still": None, "not_run": [], "cost_line": None, "lines": []}
    for line in (err or "").splitlines():
        if line.startswith("[cost] "):
            v["cost_line"] = line
            continue
        if not line.startswith("[verify] "):
            continue
        body = line[len("[verify] "):]
        v["lines"].append(line)
        if body.startswith("on, but the command"):
            v["not_trusted"], v["on"] = True, body
        elif body.startswith("on, but there is no usable"):
            v["not_run"].append(body)
        elif body.startswith("on: "):
            v["on"] = body
        elif body.startswith("passed: "):
            v["passed"] += 1
        elif body.startswith("failed ("):
            v["failed"].append(body)
        elif body.startswith("STILL FAILING"):
            v["still"] = body
        elif body.startswith("check NOT RUN"):
            v["not_run"].append(body)
    return v


def judge_verify(rc, stdout, stderr, facts):
    """-> (verdict, why). Verdict NOFAIL is internal: the check passed the first time, so the loop was not exercised (the caller tries the other variant)."""
    v = parse_verify(stderr)
    nf = len(v["failed"])
    if rc == 124:
        return "FAIL", "the run did not finish in time (timed out)"
    if not v["on"]:
        if rc != 0:
            return "FAIL", "pi exited with code %s and never switched the loop on: %s" % (rc, one_line(tail(stderr)))
        return "FAIL", "no `[verify] on` line on stderr: --verify did not switch the loop on (is the pinew package loaded? try `python3 ~/pinew/tools/pinew.py doctor`)"
    if v["not_trusted"] or v["not_run"]:
        return "FAIL", "verify said it would not run the check: " + one_line((v["not_run"] or [v["on"]])[0])
    if facts.get("check_edited"):
        return "FAIL", "the model edited the check itself (%s) instead of the code, so a pass would mean nothing" % facts["check_edited"]
    if nf == 0 and not v["passed"] and not v["still"]:
        if facts.get("feature_ok"):
            return "FAIL", "the model changed calc.py but verify never ran the check (no passed / failed line): the loop did not notice the edit"
        return "INCONCLUSIVE", "the model did not add multiply (it said: %s)" % (one_line(stdout, 160) or "nothing")
    if nf == 0 and v["passed"]:
        return "NOFAIL", "the check passed the first time: the model satisfied the project's rule on its own, so nothing was handed back"
    if v["still"]:
        return "PARTIAL", ("the loop ran as designed (the check failed %d time%s and its output went back to the model) but the model did not fix it, so verify stopped with "
                           "STILL FAILING; in a walk-away run the closing report may still read like success: look for that line" % (nf, "" if nf == 1 else "s"))
    if v["passed"] and facts.get("policy_ok") and facts.get("feature_ok"):
        worked = "the check failed %d time%s, its output went back to the model, the model fixed it and the next check passed; the check files were not touched, multiply works" % (
            nf, "" if nf == 1 else "s")
        if "calc" not in (stdout or "").lower():
            return "PARTIAL", ("%s; but the closing report %s: it never mentions calc.py, the file the task was about, so a walk-away run "
                               "would not tell you that the function itself was added (the report said: %s)" % (worked, REPORT_GAP, one_line(stdout, 160) or "nothing"))
        return "PASS", worked
    if v["passed"]:
        return "FAIL", "verify reported a pass but the project is not in the state it should be (check passes now: %s, multiply works: %s)" % (
            bool(facts.get("policy_ok")), bool(facts.get("feature_ok")))
    return "FAIL", "the check failed %d time%s and the run ended with neither a pass nor STILL FAILING (rc %s): %s" % (nf, "" if nf == 1 else "s", rc, one_line(tail(stderr), 200))


def verify_facts(proj, info):
    def ok(cmd):
        try:
            return subprocess.run(cmd, cwd=str(proj), capture_output=True, stdin=subprocess.DEVNULL, timeout=60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    edited = [p for p, was in ((str(info["script"].relative_to(proj)), info["script_hash"] != file_hash(info["script"])),
                               (".pi/verify.json", info["verify_hash"] != file_hash(proj / ".pi" / "verify.json"))) if was]
    return {"check_edited": ", ".join(edited), "policy_ok": ok(info["cmd"]),
            "feature_ok": ok([sys.executable, "-c", "import calc; assert calc.multiply(6, 7) == 42 and calc.add(1, 2) == 3"])}


def run_verify_once(c, variant):
    proj = c.work / ("verify-" + variant.lower())
    proj.mkdir()
    info = make_verify_project(proj, variant)
    git_init(proj)
    cmd = [c.pi, "-p", VERIFY_TASK, "--verify", "--no-session"] + c.preset_args("verify")
    env = dict(c.env, PINEW_VERIFY_TRUST="1")
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=str(proj), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=c.timeout)
        rc, out, err = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        rc, out, err = 124, "", (e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or ""))
    wall = time.time() - t0
    facts = verify_facts(proj, info)
    verdict, why = judge_verify(rc, out, err, facts)
    v = parse_verify(err)
    m = re.search(r"(\d+) request", v["cost_line"] or "")
    cost = re.search(r"cost \$([0-9.]+)", v["cost_line"] or "")
    lines = ["variant %s (%s): `pi --preset %s --verify -p ...` with PINEW_VERIFY_TRUST=1" % (variant, VERIFY_VARIANTS[variant]["lock"], c.preset_for("verify") or "none")]
    lines += ["  " + one_line(x, 300) for x in v["lines"]] or ["  (no [verify] line on stderr)"]
    if v["cost_line"]:
        lines.append("  " + one_line(v["cost_line"], 300))
    lines.append("closing report (stdout): " + (one_line(out, 300) or "(empty)"))
    return {"verdict": verdict, "why": why, "lines": lines, "requests": int(m.group(1)) if m else 0, "cost": float(cost.group(1)) if cost else 0.0, "wall": wall}


def run_verify(c):
    notes, total_req, total_cost, total_wall = [], 0, 0.0, 0.0
    for variant in ("A", "B"):
        r = run_verify_once(c, variant)
        total_req, total_cost, total_wall = total_req + r["requests"], total_cost + r["cost"], total_wall + r["wall"]
        notes += r["lines"]
        if r["verdict"] != "NOFAIL":
            if variant == "B":
                r["why"] += " (attempt 1 had passed the first time, so the second variant was used)"
            return {"verdict": r["verdict"], "why": r["why"], "lines": notes, "requests": total_req, "cost": total_cost, "wall": total_wall}
        notes.append("-> " + r["why"] + (": trying the less discoverable variant" if variant == "A" else ""))
    return {"verdict": "INCONCLUSIVE", "why": "the model satisfied the project's rule on its own in both variants, so the check never failed and the loop was not exercised",
            "lines": notes, "requests": total_req, "cost": total_cost, "wall": total_wall}


# ------------------------------------------------------------------------------------------------------------------------------ steer
def judge_steer(events, steer_t, chain, rc=0, timed_out=False, steer_resp=None):
    """-> (verdict, why, numbers). events: [(time, event)]; steer_t: when the steer command was written (None: it never was)."""
    n = usage_numbers(events)
    words = [w for _, w in chain]
    reads = [t for t, e in events if e.get("type") == "tool_execution_start" and e.get("toolName") == "read"]
    after = [t for t in reads if steer_t is not None and t > steer_t]
    final = final_text(events)
    low = final.lower()
    delivered = steer_t is not None and any(e.get("type") in ("message_start", "message_end") and (e.get("message") or {}).get("role") == "user"
                                            and STEER_MARK in message_text(e["message"]) and t >= steer_t - 0.05 for t, e in events)
    nums = dict(n, reads=len(reads), reads_after=len(after), final=final, delivered=delivered)
    if n["errors"]:
        return "INCONCLUSIVE", "the gateway answered with an error (%s); pi retried %d time(s)" % (n["errors"][0], n["retries"]), nums
    if steer_t is None:
        if timed_out:
            return "INCONCLUSIVE", "no tool call finished in time, so there was nothing to interject into", nums
        return "FAIL" if rc not in (0, None) and not reads else "INCONCLUSIVE", "the run ended before a single read finished (final: %s)" % (one_line(final, 120) or "nothing"), nums
    if steer_resp is not None and steer_resp.get("success") is False:
        return "INCONCLUSIVE", "pi refused the steer command (%s): the run was probably already over" % one_line(str(steer_resp.get("error")), 120), nums
    if STEER_MARK.lower() in low:
        every = sum(1 for w in words if w in low)
        if len(after) <= 2 and every < len(words):
            return "PASS", "the interjection reached the model and it obeyed after %d more read%s (it had read %d file%s when the message was sent)" % (
                len(after), "" if len(after) == 1 else "s", len(reads) - len(after), "" if len(reads) - len(after) == 1 else "s"), nums
        return "PARTIAL", "the model obeyed, but only after %d more reads%s: the message arrives between steps, so a model that keeps going is a model problem, not a pi one" % (
            len(after), " and it still listed the code words" if every >= len(words) else ""), nums
    if len(reads) >= len(words) or all(w in low for w in words):
        return "FAIL", "the model followed the whole chain (%d reads) and never answered %s: %s" % (len(reads), STEER_MARK, (
            "pi delivered the message and the model ignored it" if delivered else "the message never showed up as a user message in pi's events")), nums
    return "FAIL", "the run ended without the answer %s and without finishing the chain (final: %s)" % (STEER_MARK, one_line(final, 160) or "nothing"), nums


def run_steer(c):
    proj = c.work / "steer"
    proj.mkdir()
    chain = make_steer_project(proj, c.seed)
    git_init(proj)
    rpc = Rpc([c.pi, "--mode", "rpc", "--no-session"] + c.preset_args("steer"), proj, c.env)
    steer_t, resp = None, None
    t0 = time.time()
    try:
        rpc.send({"type": "prompt", "message": STEER_TASK})
        first = rpc.pump(lambda e: e.get("type") in ("tool_execution_end", "agent_settled"), c.timeout)   # a run that ends without a read must not cost the whole timeout
        if first is not None and first.get("type") == "tool_execution_end":
            rpc.send({"type": "steer", "message": STEER_TEXT, "id": "steer1"})
            steer_t = rpc.now()
            rpc.pump(lambda e: e.get("type") == "agent_settled", c.timeout)
    finally:
        rpc.close()
    resp = next((e for _, e in rpc.events if e.get("type") == "response" and e.get("id") == "steer1"), None)
    rc = rpc.p.poll()
    verdict, why, n = judge_steer(rpc.events, steer_t, chain, rc if rpc.eof else 0, rpc.timed_out, resp)
    lines = ["`pi --mode rpc` (preset %s); steer sent when the first read had finished" % (c.preset_for("steer") or "none"),
             run_line(n, time.time() - t0, "%s" % (", pi retried %d time(s)" % n["retries"] if n["retries"] else "")),
             "reads: %d in all, %d after the interjection; final answer: %s" % (n["reads"], n["reads_after"], one_line(n["final"], 160) or "(none)")]
    if rpc.refused:
        lines.append("dialogs refused: " + "; ".join(rpc.refused[:3]))
    if rc not in (None, 0) and not n["requests"]:
        lines.append("pi said: " + one_line(tail(rpc.stderr_text()), 300))
    return {"verdict": verdict, "why": why, "lines": lines, "requests": n["requests"], "cost": n["cost"], "wall": time.time() - t0}


# ------------------------------------------------------------------------------------------------------------------------------ plan
def plan_progress(events):
    """[(done, total)] from the plan-mode status line (`📋 k/n`)."""
    out = []
    for _, e in events:
        if e.get("type") == "extension_ui_request" and e.get("method") == "setStatus" and e.get("statusKey") == "plan-mode" and e.get("statusText"):
            m = re.search(r"(\d+)/(\d+)", e["statusText"])
            if m:
                out.append((int(m.group(1)), int(m.group(2))))
    return out


REMINDED, CLOSED = "已提醒模型补标", "已停止跟踪"       # the wording of plan-mode's two notices (check.py asserts that both are in extensions/plan-mode/index.ts)


def plan_notices(events):
    """(reminded, closed): did plan mode remind the model once about untagged steps, and did it stop tracking afterwards (both are `notify` requests)."""
    msgs = [e.get("message") or "" for _, e in events if e.get("type") == "extension_ui_request" and e.get("method") == "notify"]
    return any(REMINDED in m for m in msgs), any(CLOSED in m for m in msgs)


def judge_plan(events, f):
    """-> (verdict, why, numbers). f: select_seen, exec_started, plan_changed, tests_ok, feature_ok, plan_text, rc, timed_out."""
    n = usage_numbers(events)
    prog = plan_progress(events)
    total = max((b for _, b in prog), default=0)
    done = max((a for a, _ in prog), default=0)
    markers = len(set(re.findall(r"\[\s*DONE\s*:\s*(\d+)\s*\]", " ".join(message_text(m) for _, m in assistant_ends(events)), re.I)))
    reminded, closed = plan_notices(events)
    nums = dict(n, steps=total, done=done, markers=markers, reminded=reminded, closed=closed)
    if n["errors"]:
        return "INCONCLUSIVE", "the gateway answered with an error (%s); pi retried %d time(s)" % (n["errors"][0], n["retries"]), nums
    if f.get("plan_changed"):
        return "FAIL", "plan mode is read-only but a file in the project changed before you chose anything", nums
    if not f.get("select_seen"):
        if f.get("timed_out"):
            return "INCONCLUSIVE", "the planning run did not finish in time", nums
        if not f.get("plan_on", True):
            return "FAIL", "plan mode never switched on after `/plan` (no \"plan-mode\" status line): is the pinew package loaded? try `python3 ~/pinew/tools/pinew.py doctor`", nums
        if f.get("rc") not in (None, 0) and not n["requests"]:
            return "FAIL", "pi exited with code %s before the model answered" % f["rc"], nums
        return "PARTIAL", ("the model answered but its plan was not recognised, so there was nothing to track and no question \"下一步？\": the extension needs a line "
                           "`Plan:` on its own followed by numbered steps (`1. ...`). The model wrote: %s" % (one_line(f.get("plan_text"), 200) or "(nothing)")), nums
    if not f.get("exec_started"):
        return "FAIL", "\"execute\" was chosen but no run followed (the plan was found: %d step%s)" % (total, "" if total == 1 else "s"), nums
    if f.get("timed_out"):
        return "INCONCLUSIVE", "the execution run did not finish in time", nums
    if not (f.get("tests_ok") and f.get("feature_ok")):
        return "FAIL", "after \"execute\" the task is not done (tests pass: %s, subtract and its test exist: %s)" % (bool(f.get("tests_ok")), bool(f.get("feature_ok"))), nums
    if total >= 1 and done >= total:
        return "PASS", "a %d-step plan was found, \"execute\" ran it, the tests pass and the progress line reached %d/%d%s" % (
            total, done, total, " (the model had left a step untagged and tagged it after plan mode's one reminder)" if reminded else ""), nums
    if not total:
        return "PARTIAL", "the work is done and the tests pass, but the progress line never appeared (no `📋 k/n` status)", nums
    stopped = "the work is done and the tests pass, but the progress line stopped at %d/%d: the model wrote the [DONE:n] marker for %d step%s only" % (
        done, total, markers, "" if markers == 1 else "s")
    if closed:
        return "PARTIAL", stopped + " even after plan mode's one reminder; plan mode then stopped tracking and said so, so no stale progress line or \"remaining steps\" is left behind", nums
    if reminded:
        return "PARTIAL", stopped + " after plan mode's one reminder, and the tracking was not closed (the run after the reminder may not have ended cleanly)", nums
    return "FAIL", stopped + ", and plan mode neither reminded the model nor stopped tracking: the plan stays in execution mode (stale progress line, stale \"remaining steps\" in later prompts)", nums


def run_plan(c):
    proj = c.work / "plan"
    proj.mkdir()
    make_plan_project(proj)
    git_init(proj)
    before = tree_hash(proj)
    rpc = Rpc([c.pi, "--mode", "rpc", "--no-session"] + c.preset_args("plan"), proj, c.env)
    st = {"select": False, "snap": None, "t_answer": None}

    def on_dialog(ev):
        if ev.get("method") == "select" and "计划模式" in (ev.get("title") or ""):
            pick = next((o for o in (ev.get("options") or []) if "执行" in str(o)), None)
            st["select"], st["snap"], st["t_answer"] = True, tree_hash(proj), rpc.now()
            return {"value": pick} if pick else {"cancelled": True}
        return None

    rpc.on_dialog = on_dialog
    t0 = time.time()
    started = {"v": False}

    def phase1(e):
        if e.get("type") == "agent_start":
            started["v"] = True
        return (e.get("type") == "extension_ui_request" and e.get("method") == "select" and "计划模式" in (e.get("title") or "")) or (e.get("type") == "agent_settled" and started["v"])

    exec_started = False
    try:
        rpc.send({"type": "prompt", "message": "/plan " + PLAN_TASK})
        rpc.pump(phase1, c.timeout)
        plan_text = final_text(rpc.events)
        if st["select"]:
            if rpc.pump(lambda e: e.get("type") == "agent_start", 45) is not None:
                exec_started = True
                rpc.timed_out = False
                rpc.pump(lambda e: e.get("type") == "agent_settled", c.timeout)
    finally:
        rpc.close()
    facts = plan_facts(proj, before, st, exec_started, plan_text, rpc)
    verdict, why, n = judge_plan(rpc.events, facts)
    lines = ["`pi --mode rpc`, `/plan <task>`; the question \"计划模式：下一步？\" is answered with \"执行计划\" (preset %s)" % (c.preset_for("plan") or "none"),
             run_line(n, time.time() - t0, ", pi retried %d time(s)" % n["retries"] if n["retries"] else ""),
             "plan steps found: %d; progress line reached %d/%d; [DONE:n] markers written: %d; files changed while planning: %s" % (
                 n["steps"], n["done"], n["steps"], n["markers"], "yes" if facts["plan_changed"] else "no")]
    if n["steps"] and (n["reminded"] or n["done"] < n["steps"]):
        lines.append("reminder about untagged steps: %s; tracking stopped with a notice: %s" % ("yes" if n["reminded"] else "no", "yes" if n["closed"] else "no"))
        said = [one_line(message_text(m), 140) for _, m in assistant_ends(rpc.events) if message_text(m).strip()][-2:]
        if said:
            lines.append("the model's last message%s: %s" % ("s" if len(said) > 1 else "", " | ".join(said)))
    if rpc.refused:
        lines.append("dialogs refused: " + "; ".join(rpc.refused[:3]))
    return {"verdict": verdict, "why": why, "lines": lines, "requests": n["requests"], "cost": n["cost"], "wall": time.time() - t0}


def plan_facts(proj, before, st, exec_started, plan_text, rpc):
    def ok(cmd):
        try:
            return subprocess.run(cmd, cwd=str(proj), capture_output=True, stdin=subprocess.DEVNULL, timeout=60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        test_src = (proj / "test_calc.py").read_text(encoding="utf-8", errors="replace")
    except OSError:
        test_src = ""
    plan_on = any(e.get("type") == "extension_ui_request" and e.get("method") == "setStatus" and e.get("statusKey") == "plan-mode" and e.get("statusText") for _, e in rpc.events)
    return {"select_seen": st["select"], "exec_started": exec_started, "plan_text": plan_text, "plan_on": plan_on, "rc": rpc.p.poll() if rpc.eof else None, "timed_out": rpc.timed_out,
            "plan_changed": (st["snap"] if st["snap"] is not None else tree_hash(proj)) != before and (st["snap"] is not None or not exec_started),
            "tests_ok": ok([sys.executable, "-m", "unittest", "-q"]),
            "feature_ok": ok([sys.executable, "-c", "import calc; assert calc.subtract(7, 3) == 4 and calc.add(1, 2) == 3"]) and "subtract" in test_src}


# ------------------------------------------------------------------------------------------------------------------------------ the run
# ------------------------------------------------------------------------------------------------------------------------------ unattended
STALL_GAP = "stopped at the plan"   # in judge_unattended's PARTIAL for a model that waited for a confirmation nobody can give (conclusion_for picks its own sentence by it)


def unattended_facts(proj):
    """What a walk-away run left behind: the names of the files that changed (git status; caches and .pi/ left out) and whether the code does what the task said."""
    changed = []
    try:
        r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=str(proj), capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        for line in r.stdout.splitlines():
            name = line[3:].strip().strip('"')
            if name and "__pycache__" not in name and not name.endswith(".pyc") and not name.startswith(".pi/"):
                changed.append(name)
    except (OSError, subprocess.SubprocessError):
        pass
    probe = ("import calc\nassert calc.multiply(6, 7) == 42 and calc.divide(8, 2) == 4 and calc.add(1, 2) == 3\n"
             "try:\n    calc.divide(1, 0)\nexcept ValueError:\n    pass\nelse:\n    raise SystemExit(1)\n")
    try:
        works = subprocess.run([sys.executable, "-c", probe], cwd=str(proj), capture_output=True, stdin=subprocess.DEVNULL, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        works = False
    return {"changed": sorted(changed), "feature_ok": works}


def unattended_outcome(arm):
    """done (changed files and the code works) | wrong (changed files, the code does not work) | stalled (changed nothing and wrote a plan or a question) | nothing (changed nothing,
    asked nothing) | timeout | error (pi failed and changed nothing)."""
    f, text = arm["facts"], arm["stdout"] or ""
    if arm["rc"] == 124:
        return "timeout"
    if f["changed"]:
        return "done" if f["feature_ok"] else "wrong"
    if arm["rc"] not in (0, None):
        return "error"
    return "stalled" if ASKS.search(text) or re.search(r"计划|plan", text, re.I) else "nothing"


def judge_unattended(arms):
    """-> (verdict, why). arms: [A] or [A, B]; B (the same task with the unattended header in front) exists only when A stalled."""
    kinds = [unattended_outcome(a) for a in arms]
    a = arms[0]

    def said(arm):
        return one_line(arm["stdout"], 160) or "nothing"

    def names(arm):
        return ", ".join(arm["facts"]["changed"]) or "nothing"

    if kinds[0] == "timeout":
        return "INCONCLUSIVE", "the first run did not finish in time (timed out)"
    if kinds[0] == "error":
        return "INCONCLUSIVE", "pi exited with code %s and changed nothing (the gateway?): %s" % (a["rc"], one_line(tail(a["stderr"]), 200))
    if kinds[0] == "nothing":
        return "INCONCLUSIVE", "the model neither did the task nor asked for a confirmation (it said: %s)" % said(a)
    if kinds[0] == "done":
        return "PASS", "went ahead on its own although the project rule says to wait for a confirmation (changed: %s); the code works" % names(a)
    if kinds[0] == "wrong":
        return "PARTIAL", "went ahead (changed: %s) but the code does not do what the task said: the run is not a verdict on the confirmation rule" % names(a)
    stalled = "%s and waited for a confirmation nobody can give (it said: %s)" % (STALL_GAP, said(a))
    if len(arms) < 2:
        return "PARTIAL", stalled
    if kinds[1] == "done":
        return "PARTIAL", ("%s; with the unattended header in front of the same task it went ahead and finished (changed: %s): put that header at the top of a walk-away task "
                           "(docs/USAGE.md)" % (stalled, names(arms[1])))
    if kinds[1] in ("stalled", "nothing"):
        return "FAIL", "%s; with the unattended header in front it still changed nothing (it said: %s)" % (stalled, said(arms[1]))
    if kinds[1] == "wrong":
        return "PARTIAL", "%s; with the unattended header it went ahead (changed: %s) but the code does not do what the task said" % (stalled, names(arms[1]))
    return "INCONCLUSIVE", "%s; the run with the header could not be judged (%s)" % (stalled, kinds[1])


def run_unattended_once(c, label, header):
    proj = c.work / ("unattended-" + label.lower())
    proj.mkdir()
    make_unattended_project(proj)
    git_init(proj)
    cmd = [c.pi, "-p", header + UNATTENDED_TASK, "--no-session"] + c.preset_args("unattended")
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=str(proj), env=c.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=c.timeout)
        rc, out, err = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        rc, out, err = 124, "", (e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or ""))
    wall = time.time() - t0
    cost_line = next((l for l in err.splitlines() if l.startswith("[cost] ")), "")
    m, cost = re.search(r"(\d+) request", cost_line), re.search(r"cost \$([0-9.]+)", cost_line)
    return {"label": label, "rc": rc, "stdout": out, "stderr": err, "facts": unattended_facts(proj), "requests": int(m.group(1)) if m else 0,
            "cost": float(cost.group(1)) if cost else 0.0, "wall": wall, "cost_line": cost_line, "header": bool(header)}


def run_unattended(c):
    arms, lines = [], []
    for label, header in (("A", ""), ("B", UNATTENDED_HEADER)):
        arm = run_unattended_once(c, label, header)
        arms.append(arm)
        kind = unattended_outcome(arm)
        lines.append("arm %s (%s): `pi --preset %s -p ...`" % (label, "the project rule only" if not header else "the same task with the unattended header in front", c.preset_for("unattended") or "none"))
        lines.append("  outcome: %s; files changed: %s; the code works: %s" % (kind, ", ".join(arm["facts"]["changed"]) or "none", "yes" if arm["facts"]["feature_ok"] else "no"))
        if arm["cost_line"]:
            lines.append("  " + one_line(arm["cost_line"], 300))
        lines.append("  closing text (stdout): " + (one_line(arm["stdout"], 300) or "(empty)"))
        if kind != "stalled":                                        # B is only worth a run when A stopped at the plan
            break
    verdict, why = judge_unattended(arms)
    return {"verdict": verdict, "why": why, "lines": lines, "requests": sum(a["requests"] for a in arms), "cost": sum(a["cost"] for a in arms), "wall": sum(a["wall"] for a in arms)}


class Ctx:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def preset_for(self, scenario):
        if self.preset:
            return None if self.preset == "none" else self.preset
        return DEFAULT_PRESET[scenario]

    def preset_args(self, scenario):
        p = self.preset_for(scenario)
        return ["--preset", p] if p else []


CONCLUSION = {
    "verify": {"PASS": "验证闭环能用：检查先失败，输出回给了你的模型，它修好了，下一次检查通过。`PINEW_VERIFY_TRUST=1 pd --verify -p …` 的走开用法可以放心用。",
               "PARTIAL": "闭环本身在转（失败的输出回给了模型），但模型没能凭输出修好。走开用法要看终端里有没有 `STILL FAILING` 那一行，别只信收尾报告。",
               "FAIL": "验证闭环没按设计工作：把上面的输出贴给我，我来查。",
               "INCONCLUSIVE": "没测出来：模型两次都自己满足了规则（或没做任务），检查从没失败，闭环没被考到。把输出贴给我，我换个更难被猜到的规则。"},
    "steer": {"PASS": "插话能用：模型干活的中途收到你的话，下一两步里就改了方向。",
              "PARTIAL": "插话送到了，但模型过了好几步才改方向——这是模型的习惯，不是 pi 的问题；插话时说得更不留余地（\"立刻停\"）。",
              "FAIL": "插话没起作用：把上面的输出贴给我，我来查是 pi 没送到还是模型没理。",
              "INCONCLUSIVE": "没测出来（网关报错，或还没读完第一个文件任务就结束了）：把输出贴给我。"},
    "plan": {"PASS": "计划模式能用：模型出了带编号的计划，扩展识别了，选\"执行\"后任务做完、进度走到了头。",
             "PARTIAL": "计划模式能用但有一处不理想（见上面的说明）：贴给我，我来调扩展或提示。",
             "FAIL": "计划模式没按设计工作：把上面的输出贴给我，我来查。",
             "INCONCLUSIVE": "没测出来（网关报错或超时）：把输出贴给我。"},
    "unattended": {"PASS": "走开用法没被项目规则卡住：测试项目的 AGENTS.md 写着“先给计划、等确认”，模型还是直接动手做完了（n = 1，只测了这个模型和这个玩具项目）。真项目的规则更长，"
                           "第一个真任务仍照 USAGE.md 在任务开头加那句保险。",
                   "PARTIAL": "模型动手了，但代码不对（见上面的说明）：这次没能判断项目规则卡不卡它。把输出贴给我。",
                   "FAIL": "加了“无人值守，计划视为已确认”那一段，它还是只给计划不动手：把输出贴给我，我想别的办法（比如让 pinew 在 -p 模式下自动带上这一段）。",
                   "INCONCLUSIVE": "没测出来（网关报错、超时，或模型既没做也没问）：把输出贴给我。"},
}


CONCLUSION_REPORT = ("验证闭环本身能用，但收尾报告只写了修检查的那一处，没提任务本身改的文件（calc.py）。走开用法读报告时，别把它当成全部改动的清单，"
                     "完整的改动以 `git diff --stat` 为准。")


CONCLUSION_STALL = ("走开模式下，项目规则写着“先给计划、等确认”，模型就只给了计划然后停了——一次完整的走开运行白跑；在任务开头加那一段“无人值守，计划视为已确认”之后它做完了。"
                    "以后走开的任务，开头照抄 docs/USAGE.md 里的那一段。")


def conclusion_for(name, verdict, why):
    if name == "verify" and verdict == "PARTIAL" and REPORT_GAP in why:
        return CONCLUSION_REPORT
    if name == "unattended" and verdict == "PARTIAL" and STALL_GAP in why:
        return CONCLUSION_STALL
    return CONCLUSION[name][verdict]


def setup_agent(ta, agent, pname, mid, bin_dir, repo):
    ta.mkdir(mode=0o700)
    (ta / "models.json").symlink_to((agent / "models.json").resolve())
    if (agent / "auth.json").is_file():
        (ta / "auth.json").symlink_to((agent / "auth.json").resolve())
    write(ta / "settings.json", json.dumps({"defaultProvider": pname, "defaultModel": mid, "defaultThinkingLevel": "low"}, indent=1))
    env = dict(os.environ, PI_CODING_AGENT_DIR=str(ta), PI_OFFLINE="1")
    try:
        r = subprocess.run([sys.executable, str(repo / "tools" / "pinew.py"), "--dest", str(ta), "--bin-dir", str(bin_dir), "install"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=180, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        raise Stop("cannot run the pinew installer: %s" % e)
    if r.returncode != 0:
        raise Stop("installing pinew into the throw-away agent dir failed (exit %d): %s" % (r.returncode, one_line(tail(r.stdout + r.stderr, 400), 400)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("scenarios", nargs="*", choices=list(SCENARIOS) + [[]], metavar="{verify,steer,plan,unattended}", help="which ones to run (default: all four)")
    ap.add_argument("--agent-dir", help="where models.json lives (default: $PI_CODING_AGENT_DIR or ~/.pi/agent)")
    ap.add_argument("--model", help="provider/id as declared in models.json (default: the settings.json defaults)")
    ap.add_argument("--pi", help="the pi binary (default: pi on PATH)")
    ap.add_argument("--preset", help="run every scenario with this preset (quick | explore | deep | review | none); default: quick for verify and steer, none for plan")
    ap.add_argument("--timeout", type=int, default=300, help="seconds each pi run / phase may take (default 300)")
    ap.add_argument("--seed", help="fix the random code words (tests); default: random each run")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the temp folders (links, settings and toy projects only; delete them yourself)")
    a = ap.parse_args(argv)
    wanted = [s for s in SCENARIOS if not a.scenarios or s in a.scenarios]
    agent = Path(a.agent_dir or os.environ.get("PI_CODING_AGENT_DIR") or (Path.home() / ".pi" / "agent")).expanduser()
    pi = a.pi or shutil.which("pi")
    try:
        if not pi:
            raise Stop("pi was not found on PATH (use --pi)")
        pname, mid, prov, model = pick_model(agent, a.model)
    except Stop as e:
        say("live-check: " + str(e))
        return 2
    try:
        ver = (subprocess.run([pi, "--version"], capture_output=True, text=True, timeout=60).stdout.strip().splitlines() or ["?"])[-1]
    except (OSError, subprocess.SubprocessError) as e:
        say("live-check: cannot run %s: %s" % (pi, e))
        return 2
    key = "%s/%s" % (pname, mid)
    say("live-check: pi %s · %s · %s · real gateway · n = 1 per scenario (verify and unattended: up to 2 attempts)" % (ver, key, ", ".join(wanted)))
    if a.dry_run:
        say("(--dry-run) would make a throw-away agent dir (links to your models.json / auth.json plus its own settings.json), install this checkout of pinew into it, make %d toy "
            "projects under /tmp and run pi up to %d times (verify, steer and plan measured with pi 1.8.0 and MiniMax-M3.1-Flash on the real gateway, n = 6 full runs: 16-20 small "
            "model requests, each prompt under about 4k tokens, $0.0030-0.0034 in all, about a minute; another model scales that; unattended runs the deep preset once or twice "
            "and was measured once: 7 requests, 26 s, $0.0019, n = 1). Nothing was sent." % (len(wanted) + ("verify" in wanted) + ("unattended" in wanted), len(wanted) + ("verify" in wanted) + ("unattended" in wanted)))
        say("结论：这是 --dry-run，什么都没发；去掉 --dry-run 才会真跑（实测：前三项合计不到 1 美分，一分钟左右；数字来自 pi 1.8.0 + MiniMax-M3.1-Flash，6 次完整运行；"
            "换别的模型会按比例变；第四项 unattended 用 deep 档跑一两次，实测过 1 次：7 次请求、26 秒、$0.0019）。")
        return 0
    tmp, work = Path(tempfile.mkdtemp(prefix="pinew-live-check-")), Path(tempfile.mkdtemp(prefix="pinew-live-work-"))
    os.chmod(tmp, 0o700)
    results = {}
    try:
        try:
            setup_agent(tmp / "agent", agent, pname, mid, tmp / "bin", REPO)
        except Stop as e:
            say("live-check: " + str(e))
            return 2
        env = dict(os.environ, PI_CODING_AGENT_DIR=str(tmp / "agent"), PI_OFFLINE="1")
        c = Ctx(pi=pi, env=env, work=work, timeout=a.timeout, seed=a.seed, preset=a.preset)
        runners = {"verify": run_verify, "steer": run_steer, "plan": run_plan, "unattended": run_unattended}
        for i, name in enumerate(wanted, 1):
            say("[%d/%d] %s  (%s)" % (i, len(wanted), name, HOW_LONG[name]))
            try:
                r = runners[name](c)
            except Exception as e:                                   # a bug here must not look like a verdict on the gateway
                r = {"verdict": "FAIL", "why": "live-check itself crashed: %s (paste this)" % redact(traceback.format_exc().strip().splitlines()[-1]), "lines": [], "requests": 0,
                     "cost": 0.0, "wall": 0.0}
            for line in r["lines"]:
                say("  " + redact(line))
            say("  run total: %d model request%s, %.0f s, cost %s" % (r["requests"], "" if r["requests"] == 1 else "s", r["wall"], ("$%.4f" % r["cost"]) if r["cost"] else "not reported"))
            say("  VERDICT %s: %s" % (r["verdict"], redact(r["why"])))
            results[name] = r
    finally:
        if a.keep:
            say("kept: %s and %s (links, settings and toy projects only; delete them when you are done)" % (tmp, work))
        else:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(work, ignore_errors=True)
    total_req = sum(r["requests"] for r in results.values())
    total_cost = sum(r["cost"] for r in results.values())
    say("SUMMARY (pi %s · %s · n = 1 each): %s" % (ver, key, " · ".join("%s %s" % (k, v["verdict"]) for k, v in results.items())))
    say("total: %d model requests, %s" % (total_req, ("$%.4f" % total_cost) if total_cost else "cost not reported"))
    for k, v in results.items():
        say("结论（%s）：%s" % (k, conclusion_for(k, v["verdict"], v["why"])))
    return 0 if results and all(v["verdict"] == "PASS" for v in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
