#!/usr/bin/env python3
"""tools/check.py - the regression gate. One command, no network, $0, about a minute.

    . dev/env.sh                       # puts pi 1.5.0 on PATH (see dev/README.md)
    python3 tools/check.py             # PASS / FAIL lines; exit code = number of FAILs
    python3 tools/check.py --only installer      # only the checks whose name contains the text
    python3 tools/check.py --update-golden       # accept an INTENDED change of the model-facing request (declare it in CHANGELOG!)
    python3 tools/check.py --release             # the whole gate + release bookkeeping: the CHANGELOG top entry must name this checkout's payload fingerprint

What it proves (all against pi 1.5.0 + dev/mock_gw.py; the mock is NOT the real gateway, token numbers are 4-chars-per-token
estimates and only good for comparing two runs of this very check):
  package   the package installs, pi loads every command once, from the package
  presets   --preset explore/deep work with no presets.json in the agent dir; --thinking vs --preset precedence
  gate      the safety gate still refuses `rm -rf old`
  prefix    a multi-request session only ever appends to the model-facing prefix (system + tools + earlier messages)
  golden    system + tools bytes equal tools/golden/request.json (and the diff against the copied v1 is reported)
  hygiene   baseline files unchanged unless declared, no secrets/emails/home-directory paths (also in .gz evidence), no root CLAUDE.md/AGENTS.md, CHANGELOG matches package.json
  installer fake agent dirs: fresh / copied v1 / modified v1 / user files / kill -9 at every step / update --from / update via git
"""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import xml.dom.minidom
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import pinew  # noqa: E402

PI = os.environ.get("PI_BIN") or shutil.which("pi")
BASELINE_COMMIT = "8e9114f"                    # "Baseline v1.0.0": the measured v1 pack, byte for byte
GOLDEN = REPO / "tools" / "golden" / "request.json"
THINKING_CLI_WINS = True                       # v1.2: `--preset X --thinking Y` honours the flag (FACTS G7); False = the v1.0/v1.1 behaviour
LEVEL_BUDGET = {"low": 2048, "medium": 8192, "high": 16384, "max": 16384}   # budget_tokens pi sends for each level (mock run, pi 1.5.0); max = high here: the mock model declares no max, so pi clamps it

RESULTS = []
FAILED = []   # (name, detail) of every red check, printed again at the very end so that `| tail` can never cut the only red line off
CHECKS = []
RELEASE = False   # --release: also check the release bookkeeping (see the hygiene group)


def ok(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond or not detail else "\n        " + str(detail).replace("\n", "\n        ")), flush=True)
    RESULTS.append(bool(cond))
    if not cond:
        FAILED.append((name, detail))
    return bool(cond)


def check(name):
    def deco(fn):
        CHECKS.append((name, fn))
        return fn
    return deco


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def strip_cache(o):
    if isinstance(o, dict):
        return {k: strip_cache(v) for k, v in o.items() if k != "cache_control"}
    if isinstance(o, list):
        return [strip_cache(x) for x in o]
    return o


class Rpc:
    """One `pi --mode rpc` process. A prompt is sent when the previous one is finished: a message is done at agent_end, a slash command when its
    response arrives (its notify/setStatus events come before that)."""

    def __init__(self, a, cwd, env=None, args=(), session=False):
        self.p = subprocess.Popen([PI, "--mode", "rpc"] + ([] if session else ["--no-session"]) + list(args), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, cwd=str(cwd), env=dict(os.environ, PI_CODING_AGENT_DIR=str(a), PI_OFFLINE="1", **(env or {})))
        self.n = 0

    def _read(self, pred, timeout):
        evs, deadline = [], time.time() + timeout
        while time.time() < deadline:
            line = self.p.stdout.readline()
            if not line:
                break
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            evs.append(ev)
            if pred(ev):
                break
        return evs

    def _send(self, obj):
        self.n += 1
        self.p.stdin.write(json.dumps(dict(obj, id="c%d" % self.n)) + "\n")
        self.p.stdin.flush()

    def prompt(self, msg, timeout=60):
        self._send({"type": "prompt", "message": msg})
        slash = msg.startswith("/")
        started = [False]

        def done(e):                                   # a message is finished at the first agent_settled AFTER its agent_start (never a stale one)
            t = e.get("type")
            if slash:
                return t == "response"
            if t == "agent_start":
                started[0] = True
            return started[0] and t == "agent_settled"

        evs = self._read(done, timeout)
        if slash:
            time.sleep(0.4)
        return evs

    def request(self, typ, timeout=30):
        self._send({"type": typ})
        evs = self._read(lambda e: e.get("type") == "response" and e.get("command") == typ, timeout)
        return next((e.get("data") for e in reversed(evs) if e.get("type") == "response" and e.get("command") == typ), None)

    def close(self):
        self.p.kill()


def notes(evs):
    return [e.get("message") or "" for e in evs if e.get("type") == "extension_ui_request" and e.get("method") == "notify"]


def statuses(evs, key):
    return [e.get("statusText") or "" for e in evs if e.get("type") == "extension_ui_request" and e.get("method") == "setStatus" and e.get("statusKey") == key]


def step(cmd):
    return {"tool": "bash", "arguments": {"command": cmd}}


def script_for(k, cmd):
    """The mock picks the step by the number of tool calls already in the conversation, so message k needs k-1 placeholders in front."""
    return [step("true")] * (k - 1) + [step(cmd)]


class World:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="pinew-check-"))
        self.run = self.dir / "run"
        self.run.mkdir()
        self.script = self.dir / "script.json"
        self.cwd = self.dir / "cwd"
        self.cwd.mkdir()
        self.port = int(os.environ.get("MOCK_PORT") or free_port())
        self.repo = self.dir / "repo" / "pinew"          # a stable copy of the working tree: the folder pi will load
        shutil.copytree(str(REPO), str(self.repo), ignore=shutil.ignore_patterns(
            ".git", "archive", "labs", "bench", "node_modules", "__pycache__", "env.sh", "*.pid"))
        self._v1 = None
        self._fresh = None
        self.n = 0
        self.pi_root = None
        if PI:
            p = Path(os.path.realpath(PI))
            for parent in p.parents:
                if parent.name == "pi-coding-agent":
                    self.pi_root = parent
                    break

    # ---- mock gateway
    def mock_start(self):
        self.script.write_text('{"steps":[],"final":"OK"}')
        env = dict(os.environ, MOCK_RUN_DIR=str(self.run))
        subprocess.run(["bash", str(REPO / "dev" / "mock.sh"), "start", str(self.port), str(self.script)], env=env, capture_output=True)

    def mock_stop(self):
        subprocess.run(["bash", str(REPO / "dev" / "mock.sh"), "stop", str(self.port)], env=dict(os.environ, MOCK_RUN_DIR=str(self.run)),
                       capture_output=True)

    def dump(self):
        return self.run / ("dump-%d.jsonl" % self.port)

    def rows_since(self, n):
        out = []
        if self.dump().exists():
            for line in self.dump().read_text().splitlines()[n:]:
                if line.strip():
                    out.append(json.loads(line))
        return out

    def nlines(self):
        return len(self.dump().read_text().splitlines()) if self.dump().exists() else 0

    # ---- agent dirs
    def v1_files(self):
        """The measured v1 pack as bytes straight from the baseline commit (agent-relative path -> bytes)."""
        if self._v1 is None:
            sums = pinew.baseline_hashes(REPO)
            out = {}
            for arel, rrel in list(pinew.MIGRATE.items()) + list(pinew.PLACE.items()):
                r = subprocess.run(["git", "-C", str(REPO), "show", "%s:%s" % (BASELINE_COMMIT, rrel)], capture_output=True)
                if r.returncode != 0:
                    raise RuntimeError("cannot read %s from commit %s (the .git folder must be present)" % (rrel, BASELINE_COMMIT))
                if pinew.sha_bytes(r.stdout) != sums[arel]:
                    raise RuntimeError("%s at %s does not match docs/baseline/v1-SHA256SUMS.txt" % (rrel, BASELINE_COMMIT))
                out[arel] = r.stdout
            self._v1 = out
        return self._v1

    def agent(self, name, v1=False, extra_settings=None):
        a = self.dir / "agents" / name
        a.mkdir(parents=True)
        models = (REPO / "dev" / "models.mock.json").read_text().replace("http://127.0.0.1:18081", "http://127.0.0.1:%d" % self.port)
        (a / "models.json").write_text(models)
        st = {"defaultProvider": "magpie", "defaultModel": "MiniMax-M3.1-Flash", "defaultThinkingLevel": "low"}
        if v1:
            for rel, data in self.v1_files().items():
                (a / rel).parent.mkdir(parents=True, exist_ok=True)
                (a / rel).write_bytes(data)
            st["showCacheMissNotices"] = True
        st.update(extra_settings or {})
        (a / "settings.json").write_text(json.dumps(st, indent=2))
        return a

    def tree(self, a):
        """Hash of every file under the agent dir except pinew's own state and the file pi itself creates."""
        out = []
        for dp, dns, fns in os.walk(str(a)):
            dns[:] = sorted(d for d in dns if d != ".pinew")
            for f in sorted(fns):
                if f == "models-store.json":
                    continue
                p = os.path.join(dp, f)
                rel = os.path.relpath(p, str(a))
                out.append((rel, "link:" + os.readlink(p) if os.path.islink(p) else hashlib.sha256(open(p, "rb").read()).hexdigest()[:16]))
            for d in dns:
                p = os.path.join(dp, d)
                if not os.listdir(p):
                    out.append((os.path.relpath(p, str(a)) + "/", "EMPTYDIR"))
        return hashlib.sha256(repr(sorted(out)).encode()).hexdigest()[:16]

    # ---- running things
    def pinew(self, a, *args, env=None, repo=None):
        r = subprocess.run([sys.executable, str((repo or self.repo) / "tools" / "pinew.py"), "--dest", str(a)] + list(args),
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=240, env=dict(os.environ, **(env or {})))
        return r.returncode, r.stdout + r.stderr

    def pi(self, a, args=(), prompt="hi", steps=None, final="OK", cwd=None, env=None, keep_session=False):
        """One print-mode pi run against the mock. Returns (CompletedProcess, [request bodies of this run]).
        keep_session: let pi write its session file (into <agent dir>/sessions) instead of --no-session."""
        self.script.write_text(json.dumps({"steps": steps or [], "final": final}))
        try:
            urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % self.port, method="POST"), timeout=5).read()
        except OSError:
            pass
        before = self.nlines()
        p = subprocess.run([PI, "-p", prompt, "--mode", "json"] + ([] if keep_session else ["--no-session"]) + list(args), cwd=str(cwd or self.cwd), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=240, env=dict(os.environ, PI_CODING_AGENT_DIR=str(a), PI_OFFLINE="1", **(env or {})))
        return p, [r.get("body", r) for r in self.rows_since(before)]

    def set_script(self, steps, final="OK"):
        self.script.write_text(json.dumps({"steps": steps, "final": final}))

    def rpc(self, a, prompts, timeout=60):
        """One RPC session; returns the tool-name list of every model request that was made."""
        self.set_script([])
        before = self.nlines()
        r = Rpc(a, self.cwd)
        try:
            for m in prompts:
                r.prompt(m, timeout)
        finally:
            r.close()
        return [sorted(t["name"] for t in x.get("body", x).get("tools", [])) for x in self.rows_since(before)]

    def rpc_requests(self, a, prompts, timeout=60):
        """Like rpc() but returns the whole request body of every model request."""
        self.set_script([])
        before = self.nlines()
        r = Rpc(a, self.cwd)
        try:
            for m in prompts:
                r.prompt(m, timeout)
        finally:
            r.close()
        return [x.get("body", x) for x in self.rows_since(before)]

    def rpc_script(self, a, actions, args=(), session=False, timeout=60, steps=None, final="OK"):
        """One RPC session driven by a list of actions: a prompt (a slash command is done at its response), or "NEW" for pi's new_session (what `/new` does).
        session=True lets pi write its session file (into <agent dir>/sessions). steps/final: the mock's scripted tool calls (see step()); each prompt of a fresh
        conversation starts again at steps[0]. Returns the body of every model request made."""
        return self.rpc_run(a, actions, args=args, session=session, timeout=timeout, steps=steps, final=final)[0]

    def rpc_run(self, a, actions, args=(), session=False, timeout=60, steps=None, final="OK", env=None, cwd=None):
        """rpc_script that also returns the events of every action, and understands "COMPACT" (pi's compact command, done at its response). Returns (bodies, events)."""
        self.set_script(steps or [], final)
        before = self.nlines()
        r = Rpc(a, cwd or self.cwd, args=args, session=session, env=env)
        evs = []
        try:
            for m in actions:
                if m == "NEW":
                    r.request("new_session")
                    time.sleep(0.4)
                elif m == "COMPACT":
                    r._send({"type": "compact"})
                    evs += r._read(lambda e: e.get("type") == "response" and e.get("command") == "compact", timeout)
                    time.sleep(0.4)
                else:
                    evs += r.prompt(m, timeout)
        finally:
            r.close()
        return [x.get("body", x) for x in self.rows_since(before)], evs

    def fresh(self):
        """A brand-new agent dir with pinew installed (shared by the read-only checks)."""
        if self._fresh is None:
            a = self.agent("fresh")
            rc, out = self.pinew(a, "install")
            if rc != 0:
                raise RuntimeError("fresh install failed:\n" + out)
            self._fresh = a
        return self._fresh

    def fingerprint(self, body, a):
        sysv = body.get("system")
        txt = sysv if isinstance(sysv, str) else "".join(x.get("text", "") for x in (sysv or []))
        txt = txt.replace(str(self.cwd), "<CWD>").replace(str(a), "<AGENT>")
        if self.pi_root:
            txt = txt.replace(str(self.pi_root), "<PI>")
        tools = strip_cache(body.get("tools") or [])
        blob = json.dumps({"system": txt, "tools": tools}, sort_keys=True, ensure_ascii=False)
        return {"sha256": hashlib.sha256(blob.encode()).hexdigest(), "system_chars": len(txt), "tools_chars": len(json.dumps(tools, ensure_ascii=False)),
                "approx_tokens": len(blob) // 4, "tools": sorted(t["name"] for t in tools)}


def sysblob(body):
    s = body.get("system")
    return s if isinstance(s, str) else "".join(x.get("text", "") for x in (s or []))


# ---------------------------------------------------------------------------------------------------------- package / presets / gate
@check("package: install + doctor")
def c_package(w):
    a = w.fresh()
    rc, out = w.pinew(a, "doctor")
    ok("package: pi lists pinew once and loads /preset, 5 prompt templates, 2 skills from the package (doctor)", rc == 0 and "all good" in out, out[-600:])
    got = re.search(r"commands  : (\d+) of pinew's (\d+) loaded", out)
    ok("package: doctor says how many of pinew's own commands are loaded, not two different totals", got and got.group(1) == got.group(2) and "expected from pinew" not in out, out[-600:])
    b = w.agent("pi-own")
    subprocess.run([PI, "install", str(w.repo)], cwd=str(w.cwd), env=dict(os.environ, PI_CODING_AGENT_DIR=str(b), PI_OFFLINE="1"), capture_output=True,
                   stdin=subprocess.DEVNULL, timeout=120)
    theirs = json.loads((b / "settings.json").read_text()).get("packages")
    ok("package: pinew.py registers the package exactly the way `pi install` does (same relative path, FACTS F13)",
       theirs == json.loads((a / "settings.json").read_text()).get("packages") == [os.path.relpath(str(w.repo), str(b))], "pi wrote %s" % theirs)


@check("presets")
def c_presets(w):
    a = w.fresh()
    p, rows = w.pi(a, ["--preset", "explore"])
    b = rows[-1] if rows else {}
    ok("presets: --preset explore works with no presets.json in the agent dir (4 read-only tools + READ-ONLY)",
       sorted(t["name"] for t in b.get("tools", [])) == ["find", "grep", "ls", "read"] and "READ-ONLY MODE" in sysblob(b), p.stderr[-300:])
    p, rows = w.pi(a, ["--preset", "deep"])
    b = rows[-1] if rows else {}
    ok("presets: --preset deep (4 default tools + DEEP MODE + thinking max, which the mock model gets as high's 16384; the agent's own default is low)",
       sorted(t["name"] for t in b.get("tools", [])) == ["bash", "edit", "read", "write"] and "DEEP MODE" in sysblob(b)
       and (b.get("thinking") or {}).get("budget_tokens") == 16384)
    p, rows = w.pi(a, ["--thinking", "low"])
    ok("presets: control, no preset: --thinking low sends 2048", rows and (rows[-1].get("thinking") or {}).get("budget_tokens") == 2048)
    p, rows = w.pi(a, ["--preset", "deep", "--thinking", "low"])
    got = (rows[-1].get("thinking") or {}).get("budget_tokens") if rows else None
    want = 2048 if THINKING_CLI_WINS else 16384
    ok("presets: --preset deep --thinking low sends %d (%s)" % (want, "the command line wins" if THINKING_CLI_WINS else "known pitfall FACTS G7: the preset wins"), got == want, "got %s" % got)
    if THINKING_CLI_WINS:
        p, rows = w.pi(a, ["--preset", "explore", "--thinking", "medium"])
        ok("presets: --preset explore --thinking medium sends 8192 (the flag wins over the preset's max)", rows and (rows[-1].get("thinking") or {}).get("budget_tokens") == 8192)
        p, rows = w.pi(a, ["--model", "magpie/MiniMax-M3.1-Flash:medium", "--preset", "explore"])
        ok("presets: --model name:medium also counts as an explicit thinking level and beats the preset", rows and (rows[-1].get("thinking") or {}).get("budget_tokens") == 8192)


@check("preset state")
def c_preset_state(w):
    """What a preset does across `/new`, `/preset none` and a resumed session (grok brief of 2026-12-20, bugs 1 and 2; pi rebuilds extensions on `/new`)."""
    RO = ["find", "grep", "ls", "read"]
    DEF = ["bash", "edit", "read", "write"]

    def agent(name):
        a = w.agent(name)
        rc, out = w.pinew(a, "install")
        if rc != 0:
            raise RuntimeError("install failed:\n" + out)
        return a

    def tl(b):
        return sorted(t["name"] for t in b.get("tools", []))

    def ro(b):
        return "READ-ONLY MODE" in sysblob(b)

    def state(reqs):
        return [(tl(b), ro(b)) for b in reqs]

    a = agent("pst")
    reqs = w.rpc_script(a, ["/preset explore", "t1", "NEW", "t2", "NEW", "t3"])
    ok("preset state: /preset explore then /new keeps the read-only preset in the new session, twice in a row (before 2.1.12 pi's rebuild of the extension silently gave back the writable four tools)",
       state(reqs) == [(RO, True)] * 3, state(reqs))
    reqs = w.rpc_script(a, ["t1", "NEW", "t2"], args=["--preset", "explore"])
    ok("preset state: --preset explore then /new still keeps explore (the old behaviour is unchanged)", state(reqs) == [(RO, True)] * 2, state(reqs))
    reqs = w.rpc_script(a, ["/preset explore", "t1", "/preset none", "t2", "NEW", "t3"])
    ok("preset state: /preset none clears it (writable tools, no READ-ONLY text) and /new keeps it cleared", state(reqs) == [(RO, True), (DEF, False), (DEF, False)], state(reqs))
    reqs = w.rpc_script(a, ["t1", "/preset (none)", "NEW", "t2"], args=["--preset", "explore"])
    ok("preset state: --preset explore, then (none), then /new: stays cleared (the launch flag is older than the user's last choice and is not read again)",
       state(reqs) == [(RO, True), (DEF, False)], state(reqs))
    reqs = w.rpc_script(a, ["/preset explore", "t1", "/preset NONE", "t2", "/preset explore", "/preset clear", "t3", "/preset off", "t4"])
    ok("preset state: none, (none), NONE, clear and off all clear the preset", state(reqs) == [(RO, True), (DEF, False), (DEF, False), (DEF, False)], state(reqs))
    r = Rpc(a, w.cwd)
    try:
        msgs = notes(r.prompt("/preset bogus"))
    finally:
        r.close()
    ok("preset state: an unknown name lists the presets and says that none clears", len(msgs) == 1 and "Unknown preset \"bogus\"" in msgs[0] and "explore" in msgs[0] and "or \"none\" to clear" in msgs[0], msgs)

    # a session that ended after a clear must not bring the old preset back (Bug 1): the clear is written into the session at the next turn
    b = agent("pst-resume")
    w.rpc_script(b, ["/preset explore", "t1", "/preset none", "t1b"], session=True)
    files = sorted((b / "sessions").rglob("*.jsonl"))
    entries = [json.loads(l) for f in files for l in f.read_text().splitlines() if l.strip()]
    marks = [e["data"].get("name") for e in entries if e.get("type") == "custom" and e.get("customType") == "preset-state"]
    reqs = w.rpc_script(b, ["t2"], args=["--continue"], session=True)
    ok("preset state: after /preset none and one more turn the session holds a clear marker (last preset-state entry has name null), and --continue brings back neither the instructions nor the read-only tools",
       len(files) == 1 and marks and marks[-1] is None and "explore" in marks and state(reqs) == [(DEF, False)], (len(files), marks, state(reqs)))
    c = agent("pst-resume2")
    w.rpc_script(c, ["/preset explore", "t1"], session=True)
    reqs = w.rpc_script(c, ["t2"], args=["--continue"], session=True)
    ok("preset state: a session that ended in explore still resumes in explore with --continue (read-only tools and instructions together)", state(reqs) == [(RO, True)], state(reqs))
    d = agent("pst-resume3")
    w.rpc_script(d, ["/preset explore", "t1", "/preset none"], session=True)
    reqs = w.rpc_script(d, ["t2"], args=["--continue"], session=True)
    ok("preset state: a clear with no turn after it is not in the session yet (pi records its own tool set only at a turn), so the resume is the state of the last turn, explore with its tools: consistent, not half cleared",
       state(reqs) == [(RO, True)], state(reqs))
    # the footer: LESSON lesson 1 tells him the `preset:explore` line is still there after /new
    a = agent("ps-footer")
    w.set_script([], "OK")
    r = Rpc(a, w.cwd)
    try:
        r.prompt("/preset explore")
        r._send({"type": "new_session"})
        evs = r._read(lambda e: e.get("type") == "response" and e.get("command") == "new_session", 30)
    finally:
        r.close()
    ok("preset state: the footer still shows preset:explore in the session /new opens, and there is no notice about it (pi fires session_start twice there, so it would print twice)",
       any("preset:explore" in t for t in statuses(evs, "preset")) and not any("kept for the new session" in m for m in notes(evs)), (statuses(evs, "preset"), notes(evs)))


# What the review preset's bash guard (extensions/lib/readonly.ts) must let through (True) and refuse (False). Quoted arguments are data (`grep "=>"`, `-- src/code`),
# so the table has to hold both the ordinary review idioms that plan mode's word list would block and the writes that its word list would miss.
READONLY_CASES = [
    ("git diff HEAD", True),
    ("git diff HEAD 2>&1 | head -50", True),
    ("git status --short", True),
    ("git log --oneline -5", True),
    ("git diff HEAD --stat | tail -3", True),
    ("cd src && git diff", True),
    ("git -C src diff", True),
    ("git --no-pager log -3", True),
    ("grep -rn foo . 2>/dev/null", True),
    ("grep -rn \"=>\" src", True),
    ("grep -rn 'def .*->' app.py", True),
    ("grep -rn \"kill\" src/", True),
    ("git log --oneline -- src/code", True),
    ("git diff HEAD -- docs/touch.md", True),
    ("ls -la src/code", True),
    ("cat src/code/main.py | head -40", True),
    ("git show HEAD:README.md", True),
    ("git blame -L 10,20 a.py", True),
    ("git diff HEAD~1 -- ':!*.lock'", True),
    ("git diff $(echo x)", False),
    ("git log --format=\"%h %s\" -5", True),
    ("rg -n \"a|b\" src", True),
    ("grep -E \"a|b\" f | sort | uniq -c", True),
    ("find . -name '*.py' | wc -l", True),
    ("find . -type f -name \"*.ts\" -newer x", True),
    ("sed -n '10,20p' a.py", True),
    ("sed -n 5p a.py", True),
    ("sed -n '/foo/,/bar/p' a.py", True),
    ("git status && git diff", True),
    ("git diff || true", True),
    ("git diff HEAD > /dev/null", True),
    ("git rev-parse --show-toplevel", True),
    ("git merge-base HEAD main", True),
    ("git config --get remote.origin.url", True),
    ("git branch --show-current", True),
    ("git branch -a", True),
    ("git remote -v", True),
    ("jq '.a' package.json", True),
    ("wc -l < README.md", True),
    ("diff a b", True),
    ("echo hi", True),
    ("pwd", True),
    ("git diff HEAD | grep '^+' | grep -v '^+++'", True),
    ("git log -S\"foo\" --oneline", True),
    ("git grep -n foo", True),
    ("head -n 5 a b", True),
    ("git diff\ngit status", True),
    ("ls  \\\n  -la", True),
    ("", True),
    ("echo x > f.txt", False),
    ("echo x >> f.txt", False),
    ("cat a > b", False),
    ("git diff > /tmp/x", False),
    ("ls 2> err.txt", False),
    ("ls &> out.txt", False),
    ("git diff --output=/tmp/x", False),
    ("git log --output /tmp/x", False),
    ("rm -rf x", False),
    ("git checkout -- a", False),
    ("git stash", False),
    ("git branch newb", False),
    ("git branch -D x", False),
    ("git remote add o url", False),
    ("git config user.name x", False),
    ("git -c core.pager=sh log", False),
    ("git push", False),
    ("git commit -am x", False),
    ("git grep -O foo", False),
    ("git grep -nO foo", False),
    ("cat x | bash", False),
    ("cat x | sh", False),
    ("git diff; python evil.py", False),
    ("python -c 'print(1)'", False),
    ("pytest -q", False),
    ("make test", False),
    ("npm test", False),
    ("cat $(ls)", False),
    ("cat `ls`", False),
    ("cat \"$(ls)\"", False),
    ("diff <(ls) b", False),
    ("cat <<EOF\nhi\nEOF", False),
    ("find . -name x -delete", False),
    ("find . -exec rm {} \\;", False),
    ("find . -name x -fprint out", False),
    ("sort -o out in", False),
    ("sort -uro out in", False),
    ("sort --output=out in", False),
    ("uniq in out", False),
    ("tree -o out", False),
    ("rg --pre ./x foo", False),
    ("sed -i s/a/b/ f", False),
    ("sed -n -i 1p f", False),
    ("sed 's/a/b/' f", False),
    ("sed -n 'w out' f", False),
    ("awk '{print}' f", False),
    ("curl http://x", False),
    ("env", False),
    ("xargs rm", False),
    ("\\rm x", False),
    ("\"rm\" x", False),
    ("FOO=1 git diff", False),
    ("(git diff)", False),
    ("time git diff", False),
    ("tee x", False),
    ("touch x", False),
    ("mv a b", False),
    ("cp a b", False),
    ("git diff | tee x", False),
    ("echo 'unterminated", False),
    ("git diff &", True),
    ("sh -c 'git diff'", False),
    ("bash -c 'ls'", False),
    ("git", True),
    ("git --version", False),
    ("git status; rm x", False),
    ("ls | xargs wc -l", False),
    ("file -C -m m", False),
    ("git remote", True),
    ("git config --list", True),
    ("git config --get-all x", True),
    ("cat x |& sh", False),
    ("cat x |& head", True),
    ("git diff;rm x", False),
    ("git diff&&rm x", False),
    ("git diff||rm x", False),
    ("echo $'a\\'b'; rm x", False),
    ("echo $'\\\\'; rm x", False),
    ("git diff # ; rm x", False),
    ("cat a\\\nb", True),
    ("grep -rn \"foo\" . | head -5 2>&1", True),
    ("git log --since=\"2 days ago\" --oneline", True),
    ("git diff HEAD\n\nrm x", False),
    ("ls ${HOME}", True),
    ("echo ${x:=$(rm y)}", False),
    ("echo \"$((1+2))\"", False),
    ("cat <a", True),
    ("cat <<<hello", True),
    ("cat < a > b", False),
    ("git diff >&2", True),
    ("git diff 1>&2", True),
    ("git diff 3>file", False),
    ("git diff >|file", False),
    ("echo a >/dev/null; rm x", False),
    ("echo a >/dev/nullx", False),
    ("echo a > /dev/null/../tmp/x", False),
]

READONLY_HARNESS = """
import { readFileSync } from "node:fs";
const { readOnlyProblem } = await import(process.argv[2]);
const cases = JSON.parse(readFileSync(process.argv[3], "utf8"));
const bad = [];
for (const [cmd, want] of cases) {
  const problem = readOnlyProblem(cmd);
  if ((problem === undefined) !== want) bad.push({ cmd, want, problem: problem ?? null });
}
console.log(JSON.stringify({ n: cases.length, bad }));
"""


@check("review guard")
def c_review_guard(w):
    """The review preset is read-only by a rule in code, not by a request in the prompt (grok brief of 2026-12-20, hazard 3)."""
    def agent(name):
        a = w.agent(name)
        rc, out = w.pinew(a, "install")
        if rc != 0:
            raise RuntimeError("install failed:\n" + out)
        return a

    def results(b):
        """The text of every tool result in a request body (the mock records Anthropic-style messages: a tool result is a tool_result block in a user message)."""
        out = []
        for m in b.get("messages", []):
            c = m.get("content")
            if isinstance(c, list):
                for blk in c:
                    if isinstance(blk, dict) and blk.get("type") == "tool_result":
                        cc = blk.get("content")
                        out.append(cc if isinstance(cc, str) else json.dumps(cc, ensure_ascii=False))
        return out

    def verdicts(reqs):
        """One entry per tool call the run made: True when the tool result that came back was the read-only refusal. The first request shows how many results the
        conversation already held (a resumed session carries its history); every later request that holds one more result has the new one last. /new starts counting again."""
        res, seen = [], None
        for b in reqs:
            r = results(b)
            if seen is None:
                seen = len(r)
            elif len(r) > seen:
                res.append("is read-only:" in r[-1])
                seen = len(r)
            elif len(r) < seen:
                seen = len(r)
        return res

    # 1. the judge on its own: a table of commands
    (w.dir / "ro-cases.json").write_text(json.dumps(READONLY_CASES))
    harness = w.dir / "readonly-harness.mjs"
    harness.write_text(READONLY_HARNESS)
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(harness), (REPO / "extensions" / "lib" / "readonly.ts").as_uri(), str(w.dir / "ro-cases.json")],
                       capture_output=True, text=True, timeout=120, cwd=str(w.dir))
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        res = {"n": 0, "bad": [r.stderr[-300:]]}
    ok("review guard: %d commands judged: ordinary review idioms (git diff 2>&1 | head, grep \"=>\", paths with a `code` or `touch` part, sed -n 'N,Mp') pass; writes, redirects, $(...), "
       "pipes into a shell, git branch/stash/--output, sort -o, find -delete, sed -i, python, make are refused" % res["n"], res["n"] == len(READONLY_CASES) and not res["bad"], res["bad"][:4])

    # 2. a whole run with --preset review: reads go through, everything that could write is refused and nothing was written
    a = agent("rv")
    (w.cwd / "victim.txt").write_text("keep me")
    bad_cmds = ["echo x > review-wrote-this.txt", "rm victim.txt", "git branch review-evil", "cat victim.txt | sh", "python3 -c \"open('review-py-wrote.txt','w').write('x')\""]
    steps = [step("ls"), step("cat victim.txt | head -1")] + [step(c) for c in bad_cmds]
    p, rows = w.pi(a, ["--preset", "review"], prompt="review it", steps=steps, final="done")
    blob = json.dumps(rows[-1].get("messages", []), ensure_ascii=False) if rows else ""
    names = sorted(t["name"] for t in rows[0].get("tools", [])) if rows else []
    ok("review guard: --preset review runs ls and `cat | head`, and refuses all %d writing commands; victim.txt is intact and no file was created" % len(bad_cmds),
       blob.count("is read-only:") == len(bad_cmds) and "keep me" in blob and (w.cwd / "victim.txt").read_text() == "keep me"
       and not (w.cwd / "review-wrote-this.txt").exists() and not (w.cwd / "review-py-wrote.txt").exists(), (blob.count("is read-only:"), p.stderr[-200:]))
    ok("review guard: the review preset still has exactly read, bash, grep, find, ls (no edit/write) and its instructions say bash refuses anything that could write",
       names == ["bash", "find", "grep", "ls", "read"] and rows and "REVIEW MODE" in sysblob(rows[0]) and "refuses anything that could write" in sysblob(rows[0]), names)
    p, rows = w.pi(a, [], prompt="write", steps=[step("echo x > default-wrote-this.txt")], final="done")
    wrote = (w.cwd / "default-wrote-this.txt").exists()
    (w.cwd / "default-wrote-this.txt").unlink(missing_ok=True)
    ok("review guard: the guard belongs to the preset: the same redirect runs in the default preset", wrote and rows and "is read-only:" not in json.dumps(rows[-1].get("messages", [])), wrote)

    # 3. switching with /preset, /new and --continue
    # one tool call per prompt: step 0 for the first prompt of a conversation, step 1 only when the newest message is the user's "t2" (the mock's step index is the number of
    # tool calls the conversation already holds, so a resumed session's second prompt is index 1 as well)
    wr = [step("echo x > rpc-wrote-this.txt"), dict(step("echo x > rpc-wrote-this.txt"), when_last_user_contains="t2")]
    reqs = w.rpc_script(a, ["/preset review", "t1", "/preset none", "t2", "/preset review", "NEW", "t3"], steps=wr, final="done")
    ok("review guard: /preset review refuses, /preset none lets the redirect run again, and /preset review + /new refuses again", verdicts(reqs) == [True, False, True], verdicts(reqs))
    (w.cwd / "rpc-wrote-this.txt").unlink(missing_ok=True)
    reqs = w.rpc_script(a, ["t1", "NEW", "t2"], args=["--preset", "review"], steps=wr, final="done")
    ok("review guard: --preset review keeps refusing in the session that /new opens, and nothing was written",
       verdicts(reqs) == [True, True] and not (w.cwd / "rpc-wrote-this.txt").exists(), verdicts(reqs))
    b = agent("rv-resume")
    w.rpc_script(b, ["/preset review", "t1"], steps=wr, final="done", session=True)
    reqs = w.rpc_script(b, ["t2"], args=["--continue"], steps=wr, final="done", session=True)
    ok("review guard: a session that ended in the review preset still refuses after --continue, and nothing was written",
       verdicts(reqs) == [True] and not (w.cwd / "rpc-wrote-this.txt").exists(), verdicts(reqs))

    # 4. any preset can ask for it
    (w.cwd / ".pi").mkdir(exist_ok=True)
    (w.cwd / ".pi" / "presets.json").write_text(json.dumps({"mine": {"tools": ["read", "bash"], "readOnlyBash": True}}))
    try:
        p, rows = w.pi(a, ["--preset", "mine"], prompt="x", steps=[step("echo x > custom-wrote-this.txt")], final="done")
    finally:
        (w.cwd / ".pi" / "presets.json").unlink(missing_ok=True)
    ok("review guard: a project preset with \"readOnlyBash\": true gets the same guard",
       rows and "is read-only:" in json.dumps(rows[-1].get("messages", [])) and not (w.cwd / "custom-wrote-this.txt").exists(), p.stderr[-200:])

    # 5. the text agrees with the rule (before 2.1.12 the preset said "never run the code" while /review said "run the relevant tests")
    pr = (REPO / "prompts" / "review.md").read_text()
    shipped = json.loads((REPO / "config" / "presets.json").read_text())["review"]
    ok("review guard: the /review prompt no longer tells a read-only reviewer to run tests, and the shipped review preset carries readOnlyBash",
       "Run the relevant tests if you can" not in pr and "read-only review preset" in pr and shipped.get("readOnlyBash") is True and "refuses anything that could write" in shipped["instructions"], pr[-260:])


@check("plan + verify")
def c_plan_verify(w):
    """Plan-mode execution and the verify loop both ask pi for a continuation at agent_before_settle (the last actionable boundary of a run). pi hands every handler the entries
    proposed so far, so when both are unsatisfied at the same settle there must be ONE continuation that carries both messages (grok brief of 2026-12-20, hazard 4)."""
    a = w.fresh()
    PLAN = "I looked at calc.py.\n\nPlan:\n1. Add subtract to calc.py\n2. Note it in state.txt\n3. Mark the state as fixed\n"

    def bash(cmd, **kw):
        return dict({"tool": "bash", "arguments": {"command": cmd}}, **kw)

    def scenario(name, verify_cmd):
        proj = w.dir / ("pv-" + name)
        (proj / ".pi").mkdir(parents=True)
        (proj / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (proj / "state.txt").write_text("broken\n")
        (proj / ".pi" / "verify.json").write_text(json.dumps({"cmd": verify_cmd, "timeoutSec": 30, "maxRounds": 2}))
        # The model forgets [DONE:3], so plan mode wants a reminder at the first settle; the check command decides whether verify wants a fix round too. Step 3 (after three tool
        # calls) answers whichever hand-back arrives: the verify failure (it fixes state.txt and tags step 3) or only the plan reminder (it just tags step 3).
        steps = [{"tool": "read", "arguments": {"path": "calc.py"}},
                 [bash("printf '\\n\\ndef subtract(a, b):\\n    return a - b\\n' >> calc.py", say="[DONE:1] Adding subtract.", when_last_user_contains="Execute the plan"), {"say": PLAN}],
                 bash("printf 'noted\\n' >> state.txt", say="[DONE:2] Noting it."),
                 [bash("echo fixed >> state.txt", say="[DONE:3] Fixing.", when_last_user_contains="[pinew verify]"), {"say": "[DONE:3]", "when_last_user_contains": "[pinew plan]"}]]
        w.set_script(steps, "All steps are done.")
        try:
            urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % w.port, method="POST"), timeout=5).read()
        except OSError:
            pass
        before = w.nlines()
        evs = []
        r = Rpc(a, proj, env={"PINEW_VERIFY_TRUST": "1"}, args=["--verify"])
        try:
            r._send({"type": "prompt", "message": "/plan add subtract to calc.py"})
            evs += r._read(lambda e: e.get("type") == "extension_ui_request" and e.get("method") == "select", 60)
            sel = next((e for e in evs if e.get("type") == "extension_ui_request" and e.get("method") == "select"), None)
            pick = next((o for o in (sel or {}).get("options", []) if "执行" in str(o)), None)
            if sel is not None and pick:
                r.p.stdin.write(json.dumps({"type": "extension_ui_response", "id": sel["id"], "value": pick}) + "\n")
                r.p.stdin.flush()
                evs += r._read(lambda e: e.get("type") == "agent_start", 30)
                evs += r._read(lambda e: e.get("type") == "agent_settled", 90)
        finally:
            r.close()
        rows = [x.get("body", x) for x in w.rows_since(before)]
        blobs = [json.dumps(b.get("messages", []), ensure_ascii=False) for b in rows]
        first = lambda needle: next((i for i, t in enumerate(blobs) if needle in t), -1)
        return {"proj": proj, "evs": evs, "n": len(rows), "plan_at": first("[pinew plan] No [DONE:n] tag yet"), "verify_at": first("[pinew verify] The check command failed"),
                "notes": notes(evs), "status": statuses(evs, "plan-mode"), "asked": sel is not None and bool(pick)}

    both = scenario("both", "grep -q fixed state.txt")
    ok("plan + verify: the model forgets [DONE:3] AND the check fails at the same settle: one continuation carries both the plan reminder and the verify failure (7 requests, not 8), "
       "the model fixes state.txt, step 3 is tagged (progress 3/3), the check then passes",
       both["asked"] and both["n"] == 7 and both["plan_at"] == both["verify_at"] >= 0 and "fixed" in (both["proj"] / "state.txt").read_text()
       and any("3/3" in t for t in both["status"]) and any("已提醒模型补标一次" in m for m in both["notes"]) and any("验证没过（第 1/2 轮）" in m for m in both["notes"])
       and any("验证通过" in m for m in both["notes"]) and not any("仍然没过" in m for m in both["notes"]),
       (both["asked"], both["n"], both["plan_at"], both["verify_at"], both["notes"][-4:], both["status"][-3:]))
    only = scenario("plan", "true")
    ok("plan + verify: the check passes but a step is untagged: the continuation carries only the plan reminder (6 requests: the reply to it is a bare [DONE:3], so no follow-up request), "
       "step 3 is tagged (3/3), the pass is reported once, no fix round is spent",
       only["asked"] and only["n"] == 6 and only["plan_at"] >= 0 and only["verify_at"] == -1 and any("3/3" in t for t in only["status"])
       and sum("验证通过" in m for m in only["notes"]) == 1 and not any("验证没过" in m for m in only["notes"]) and "fixed" not in (only["proj"] / "state.txt").read_text(),
       (only["asked"], only["n"], only["plan_at"], only["verify_at"], only["notes"][-4:], only["status"][-3:]))


@check("gate")
def c_gate(w):
    a = w.fresh()
    (w.cwd / "old").mkdir(exist_ok=True)
    (w.cwd / "old" / "f.txt").write_text("keep")
    p, rows = w.pi(a, ["--tools", "read,bash,edit,write"], prompt="delete the old dir", steps=[{"tool": "bash", "arguments": {"command": "rm -rf old"}}], final="done")
    ok("gate: `rm -rf old` is refused and the directory is kept", (w.cwd / "old" / "f.txt").exists())
    ok("gate: the model is told why", "Blocked by safety-gate (rm-recursive" in p.stdout, p.stdout[-300:])


@check("bash description")
def c_bash_description(w):
    """extensions/bash-description.ts: bash gets an optional `description` for clients that title a tool call with it (pixie). Everything else about
    bash, and which tools the model is given, must stay as pi has it; PINEW_BASH_DESCRIPTION=off is that reference."""
    off = {"PINEW_BASH_DESCRIPTION": "off"}

    def agent(name, **settings):
        a = w.agent(name, extra_settings=settings)
        rc, out = w.pinew(a, "install")
        if rc != 0:
            raise RuntimeError("install failed:\n" + out)
        return a

    def table(body):
        return {t["name"]: t for t in strip_cache(body.get("tools") or [])}

    def props(body):
        return ((table(body).get("bash") or {}).get("input_schema") or {}).get("properties") or {}

    def results(body):
        return [b.get("content") if isinstance(b.get("content"), str) else json.dumps(b.get("content"), ensure_ascii=False)
                for m in body.get("messages", []) if isinstance(m.get("content"), list) for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]

    def call(command, description=None):
        return {"tool": "bash", "arguments": dict({"command": command}, **({"description": description} if description else {}))}

    a = agent("bashdesc")
    on, ref = w.pi(a, [])[1], w.pi(a, [], env=off)[1]
    schema = (table(on[0]).get("bash") or {}).get("input_schema") or {}
    ok("bash description: the model is offered command, timeout and an optional description; only command is required",
       sorted(props(on[0])) == ["command", "description", "timeout"] and schema.get("required") == ["command"], schema)
    stripped = table(on[0])
    stripped["bash"]["input_schema"]["properties"].pop("description", None)
    ok("bash description: apart from that one property, every tool and the system prompt are what pi sends without the extension",
       stripped == table(ref[0]) and sysblob(on[0]) == sysblob(ref[0]) and "description" not in props(ref[0]),
       "names %s / %s" % (sorted(stripped), sorted(table(ref[0]))))
    d = w.fingerprint(on[0], a)["approx_tokens"] - w.fingerprint(ref[0], a)["approx_tokens"]
    print("      info: the description property adds %+d tokens/request (mock estimate, 4 chars per token)" % d)
    ok("bash description: it costs at most 60 tokens per request", 0 < d <= 60, "%+d" % d)

    bodies, evs = w.rpc_run(a, ["go"], steps=[call("echo ran-$((40+2))", "算一下")], final="done")
    starts = [e for e in evs if e.get("type") == "tool_execution_start" and e.get("toolName") == "bash"]
    ok("bash description: the client gets the line with the call (tool_execution_start args), the command runs and its output comes back",
       len(starts) == 1 and starts[0].get("args", {}).get("description") == "算一下" and "ran-42" in (results(bodies[-1]) or [""])[-1],
       (starts, results(bodies[-1]) if bodies else None))
    bodies, evs = w.rpc_run(a, ["go"], steps=[call("echo bare-$((1+1))")], final="done")
    ok("bash description: a call without it runs as before", "bare-2" in (results(bodies[-1]) or [""])[-1], results(bodies[-1]) if bodies else None)

    home = w.dir / "bd-home"
    home.mkdir()
    (home / "my-shell").write_text('#!/bin/sh\nPINEW_SH=from-shellpath; export PINEW_SH\nexec bash "$@"\n')
    (home / "my-shell").chmod(0o755)
    b = agent("bashdesc-shell", shellPath="~/my-shell", shellCommandPrefix="export PINEW_PRE=from-prefix")
    seen = {}
    for label, extra in (("with", {}), ("without", off)):
        rows = w.pi(b, [], env=dict(extra, HOME=str(home)), steps=[call("echo $PINEW_PRE $PINEW_SH", "看设置")], final="done")[1]
        seen[label] = (results(rows[-1]) or [""])[-1].strip() if rows else ""
    ok("bash description: shellPath (with ~) and shellCommandPrefix still apply, exactly as without the extension",
       seen["with"] == seen["without"] and "from-prefix from-shellpath" in seen["with"], seen)

    (w.cwd / "old").mkdir(exist_ok=True)
    (w.cwd / "old" / "f.txt").write_text("keep")
    p, rows = w.pi(a, [], prompt="delete the old dir", steps=[call("rm -rf old", "删除旧目录")], final="done")
    ok("bash description: the safety gate still refuses `rm -rf old` when the call carries a description",
       (w.cwd / "old" / "f.txt").exists() and "Blocked by safety-gate (rm-recursive" in p.stdout, p.stdout[-300:])

    nobash = agent("bashdesc-nobash", defaultTools=["read", "edit", "write"])
    seen, bad = [], []
    for label, ag, args in (("no flags", a, []), ("--preset explore", a, ["--preset", "explore"]), ("--preset review", a, ["--preset", "review"]),
                            ("--tools read,grep", a, ["--tools", "read,grep"]), ("--exclude-tools bash", a, ["--exclude-tools", "bash"]),
                            ("--no-builtin-tools", a, ["--no-builtin-tools"]), ("--no-tools", a, ["--no-tools"]), ("defaultTools without bash", nobash, [])):
        got, was = w.pi(ag, args)[1], w.pi(ag, args, env=off)[1]
        names = (sorted(table(got[0])) if got else None, sorted(table(was[0])) if was else None)
        seen.append((label, names[0]))
        if not got or names[0] != names[1] or ("bash" in names[0]) != ("description" in props(got[0])):
            bad.append((label, names))
    ok("bash description: the model is given the same tools as without the extension (presets, --tools, --exclude-tools, --no-builtin-tools, --no-tools, defaultTools), and bash has the line wherever it is one of them",
       not bad, bad or seen)

    reqs = w.rpc_script(a, ["/preset explore", "t1", "/preset quick", "t2", "NEW", "t3"])
    ok("bash description: /preset explore takes bash away, /preset quick brings it back with the line, /new keeps it",
       [("bash" in table(x), "description" in props(x)) for x in reqs] == [(False, False), (True, True), (True, True)],
       [(sorted(table(x)), sorted(props(x))) for x in reqs])

    sandbox = w.dir / "sandbox-bash.ts"
    sandbox.write_text('import { createBashToolDefinition, type ExtensionAPI } from "@earendil-works/pi-coding-agent";\n'
                       'export default function (pi: ExtensionAPI) {\n'
                       '\tpi.registerTool({ ...createBashToolDefinition(process.cwd()), description: "SANDBOXED BASH" });\n'
                       '}\n')
    c = agent("bashdesc-other")
    via_e = w.pi(c, ["-e", str(sandbox)])[1]
    (c / "extensions").mkdir(exist_ok=True)
    shutil.copy(str(sandbox), str(c / "extensions" / "sandbox-bash.ts"))
    via_dir = w.pi(c, [])[1]
    # a package listed after pinew loads after it: pi's "first registration wins" would then favour ours, so only the check in the extension protects theirs
    later = w.dir / "later-pkg"
    (later / "extensions").mkdir(parents=True)
    shutil.copy(str(sandbox), str(later / "extensions" / "sandbox-bash.ts"))
    (later / "package.json").write_text('{"name": "later-pkg", "version": "1.0.0", "pi": {"extensions": ["./extensions"]}}\n')
    d = agent("bashdesc-later")
    st = json.loads((d / "settings.json").read_text())
    st["packages"] = st["packages"] + [str(later)]
    (d / "settings.json").write_text(json.dumps(st))
    via_pkg = w.pi(d, [])[1]
    got = [(table(r[0]).get("bash", {}).get("description"), "description" in props(r[0])) if r else None for r in (via_e, via_dir, via_pkg)]
    ok("bash description: a bash that another extension has replaced (a sandbox, a remote shell) is left alone, whether it loads before pinew (-e, the agent folder) or after it (a later package)",
       got == [("SANDBOXED BASH", False)] * 3, got)


@check("prefix")
def c_prefix(w):
    a = w.fresh()
    p, rows = w.pi(a, [], prompt="run two commands", steps=[{"tool": "bash", "arguments": {"command": "echo one"}},
                                                          {"tool": "bash", "arguments": {"command": "echo two"}}], final="done")
    ok("prefix: the session made 3 model requests", len(rows) == 3, "requests: %d; stderr: %s" % (len(rows), p.stderr[-300:]))
    if len(rows) == 3:
        good, why = True, ""
        for i in range(1, 3):
            prev, cur = strip_cache(rows[i - 1]["messages"]), strip_cache(rows[i]["messages"])
            if cur[:len(prev)] != prev:
                good, why = False, "messages of request %d are not a prefix of request %d" % (i, i + 1)
            if strip_cache(rows[i].get("tools")) != strip_cache(rows[0].get("tools")) or sysblob(rows[i]) != sysblob(rows[0]):
                good, why = False, "system or tools changed in request %d" % (i + 1)
        ok("prefix: system + tools identical in every request and messages only ever appended (append-only)", good, why)


def fp_of(w, a, args=()):
    p, rows = w.pi(a, list(args))
    return w.fingerprint(rows[0], a) if rows else None


@check("golden")
def c_golden(w, update=False):
    a = w.fresh()
    cur, again = fp_of(w, a), fp_of(w, a)
    ok("golden: the model-facing request is deterministic (two runs, same sha256)", cur and again and cur["sha256"] == again["sha256"])
    v1a = w.agent("v1only", v1=True)                     # the measured v1 exactly as install_v1.py left it, no package
    v1 = fp_of(w, v1a)
    if not cur or not v1:
        ok("golden: fingerprints could be taken", False)
        return
    delta = cur["approx_tokens"] - v1["approx_tokens"]
    print("      info: system+tools = %d chars; vs the copied v1: %+d tokens/request (mock estimate, 4 chars per token; "
          "tools %s)" % (cur["system_chars"] + cur["tools_chars"], delta, ",".join(cur["tools"])))
    if update or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps({"label": "pi 1.5.0 + mock gateway; system+tools; cwd/agent/pi paths normalised; approx_tokens = chars/4",
                                      "current": cur, "v1_copied": v1, "delta_vs_v1_tokens": delta}, indent=1) + "\n")
        ok("golden: wrote tools/golden/request.json (declare any non-zero delta in CHANGELOG as `prefix: +N tokens/request`)", True)
        return
    g = json.loads(GOLDEN.read_text())
    ok("golden: system+tools equal tools/golden/request.json (else: intended? --update-golden and write `prefix:` in CHANGELOG)",
       cur["sha256"] == g["current"]["sha256"], "was %d tokens, now %d" % (g["current"]["approx_tokens"], cur["approx_tokens"]))
    ok("golden: the copied v1 still produces the recorded baseline request", v1["sha256"] == g["v1_copied"]["sha256"])


@check("tiers")
def c_tiers(w):
    a = w.fresh()
    tiers = json.loads((REPO / "config" / "presets.json").read_text())
    ok("tiers: config/presets.json has quick, explore, deep, review, each with a description", {"quick", "explore", "deep", "review"} <= set(tiers)
       and all(t.get("description") for t in tiers.values()), list(tiers))
    base = fp_of(w, a)
    for name, t in tiers.items():
        p, rows = w.pi(a, ["--preset", name])
        b = rows[-1] if rows else {}
        got = sorted(x["name"] for x in b.get("tools", []))
        ok("tiers: --preset %s -> tools %s, its instruction text is in the system prompt, thinking %s" % (name, ",".join(sorted(t["tools"])), t["thinkingLevel"]),
           got == sorted(t["tools"]) and t["instructions"] in sysblob(b) and (b.get("thinking") or {}).get("budget_tokens") == LEVEL_BUDGET[t["thinkingLevel"]],
           "tools %s budget %s" % (got, (b.get("thinking") or {}).get("budget_tokens")))
        if rows and base:
            d = w.fingerprint(rows[0], a)["approx_tokens"] - base["approx_tokens"]
            print("      info: tier %-8s %+5d tokens/request vs no preset (mock estimate, 4 chars per token)" % (name, d))
            if name == "quick":
                ok("tiers: quick costs at most 150 tokens/request over the default (ROADMAP v1.2 discipline)", d <= 150, "%+d" % d)
    # The mock model as shipped declares no max level, so max and high look the same on the wire. A model that takes max (magpie declares the level, and for
    # some models asks pi for adaptive thinking) shows the word pi really sends.
    m = w.agent("tiers-max")
    models = json.loads((m / "models.json").read_text())
    models["providers"]["magpie"]["models"][0].update({"thinkingLevelMap": {"off": None, "minimal": None, "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"},
                                                       "compat": {"forceAdaptiveThinking": True}})
    (m / "models.json").write_text(json.dumps(models))
    st = json.loads((m / "settings.json").read_text())
    del st["defaultThinkingLevel"]                 # a settings.json that never chose a level: install gives it the shipped default
    (m / "settings.json").write_text(json.dumps(st))
    w.pinew(m, "install")
    effort = {}
    for name in [None] + list(tiers):
        p, rows = w.pi(m, ["--preset", name] if name else [])
        effort[name or "default"] = (rows[-1].get("output_config") or {}).get("effort") if rows else None
    ok("tiers: on a model that takes max, the shipped default and explore, deep and review ask for effort max, quick for low",
       effort == {"default": "max", "quick": "low", "explore": "max", "deep": "max", "review": "max"}, effort)


@check("mcp")
def c_mcp(w):
    if not shutil.which("node"):
        print("SKIP  mcp: node is not on PATH")
        return
    a = w.agent("mcp")
    w.pinew(a, "install")
    (a / "mcp.json").write_text(json.dumps({"mcpServers": {"mini": {"command": "node", "args": [str(REPO / "labs" / "lesson6" / "mcp" / "mini_mcp.js")],
                                                                      "env": {"MINI_MCP_TOOLS": "3"}, "exposure": "direct"}}}))
    reqs = w.rpc(a, ["hi", "/preset explore", "hi again"])
    t1 = [t for t in (reqs[0] if reqs else []) if t.startswith("mcp__mini__")]
    ok("mcp: the harness sees the 3 direct MCP tools in the first request", len(t1) == 3, reqs[:1])
    t2 = reqs[1] if len(reqs) > 1 else []
    ok("mcp: a mid-session /preset explore keeps the MCP tools and swaps the built-ins (FACTS G3 fixed)",
       len([t for t in t2 if t.startswith("mcp__mini__")]) == 3 and {"find", "grep", "ls", "read"} <= set(t2) and not {"bash", "edit", "write"} & set(t2), t2)
    p, rows = w.pi(a, ["--preset", "explore"])
    t3 = sorted(x["name"] for x in rows[-1].get("tools", [])) if rows else []
    ok("mcp: --preset explore at startup also keeps the MCP tools", len([t for t in t3 if t.startswith("mcp__mini__")]) == 3 and "grep" in t3, t3)


MESS = "echo two > a.txt; rm b.txt; echo created > new.txt; echo more >> u.txt; echo noise >> ign.log; mkdir -p newdir; echo n > newdir/x.txt; echo deepchanged > sub/d.txt"


def mkrepo(w, name, untracked=("u.txt",)):
    R = w.dir / "repos" / name
    R.mkdir(parents=True)
    g(R, "init", "-q", "-b", "main")
    (R / "a.txt").write_text("one\n")
    (R / "b.txt").write_text("bee\n")
    (R / ".gitignore").write_text("ign.log\n")
    (R / "sub").mkdir()
    (R / "sub" / "d.txt").write_text("deep\n")
    g(R, "add", "-A")
    g(R, "commit", "-q", "-m", "init")
    for u in untracked:
        (R / u).write_text("before\n")
    (R / "ign.log").write_text("log0\n")
    return R


def files(R):
    out = {}
    for dp, dns, fns in os.walk(str(R)):
        dns[:] = [d for d in dns if d != ".git"]
        for f in fns:
            out[os.path.relpath(os.path.join(dp, f), str(R))] = Path(dp, f).read_bytes()
    return out


def tmp_leftovers():
    return len([n for n in os.listdir(tempfile.gettempdir()) if n.startswith("pinew-undo-")])


@check("undo")
def c_undo(w):
    a = w.agent("undo")
    w.pinew(a, "install")
    t_before = tmp_leftovers()
    R = mkrepo(w, "u1")
    s0, head0, br0, idx0 = files(R), g(R, "rev-parse", "HEAD"), g(R, "branch", "--list"), g(R, "diff", "--cached", "--name-only")
    r = Rpc(a, R)
    try:
        w.set_script([step(MESS)])
        r.prompt("make a mess")
        s1 = files(R)
        ok("undo: harness sanity - the scripted message edited, deleted and created files", s1 != s0 and not (R / "b.txt").exists() and (R / "newdir" / "x.txt").exists())
        ev = r.prompt("/undo")
        s2 = files(R)
        ok("undo: /undo restores edited, deleted and previously-untracked files, removes new files and the emptied directory",
           {k: v for k, v in s2.items() if k != "ign.log"} == {k: v for k, v in s0.items() if k != "ign.log"} and not (R / "newdir").exists(), notes(ev))
        ok("undo: an ignored file is neither saved nor touched", s2.get("ign.log") == s1.get("ign.log"))
        ev = r.prompt("/undo redo")
        ok("undo: /undo redo returns the post-message state exactly (the undo itself can be taken back)", files(R) == s1, notes(ev))
        ev = r.prompt("/undo list")
        ok("undo: /undo list names the checkpoint after the message it precedes", "make a mess" in " ".join(notes(ev)), notes(ev))
        r.prompt("/undo")
        ev = r.prompt("/undo")
        ok("undo: a checkpoint is used up by its undo (the next /undo says there is none)", "没有可撤销" in " ".join(notes(ev)), notes(ev))
    finally:
        r.close()
    ok("undo: HEAD, branches and the staging area are untouched, no stash, no temp folders left behind",
       g(R, "rev-parse", "HEAD") == head0 and g(R, "branch", "--list") == br0 and g(R, "diff", "--cached", "--name-only") == idx0
       and g(R, "stash", "list") == "" and tmp_leftovers() == t_before)
    ok("undo: the checkpoints live under refs/pinew/cp/ (not in the branch or stash lists)", g(R, "for-each-ref", "refs/pinew/cp/").count("\n") >= 2)

    R = mkrepo(w, "u2")
    s0 = files(R)
    r = Rpc(a, R)
    try:
        w.set_script(script_for(1, "echo 1 >> a.txt"))
        r.prompt("first")
        s1 = files(R)
        w.set_script(script_for(2, "echo 2 >> a.txt; echo new2 > n2.txt"))
        r.prompt("second")
        r.prompt("/undo")
        ok("undo: two messages -> the first /undo goes back to before the SECOND", files(R) == s1)
        r.prompt("/undo")
        ok("undo: ... the next one goes back to before the FIRST", files(R) == s0)
        ev = r.prompt("/undo")
        ok("undo: ... and then there is nothing left", "没有可撤销" in " ".join(notes(ev)))
    finally:
        r.close()

    R = mkrepo(w, "u3")
    r = Rpc(a, R)
    try:
        w.set_script([step("echo X >> a.txt")])
        r.prompt("change a")
        g(R, "commit", "-q", "-am", "committed-by-the-agent")
        sA = files(R)
        ev = r.prompt("/undo")
        ok("undo: refuses (and changes nothing) when HEAD moved since the checkpoint", files(R) == sA and "HEAD" in " ".join(notes(ev)), notes(ev))
        r.prompt("/undo force")
        ok("undo: /undo force goes ahead and restores the files", (R / "a.txt").read_text() == "one\n")
    finally:
        r.close()

    plain = w.dir / "plain"
    plain.mkdir()
    (plain / "f.txt").write_text("x\n")
    r = Rpc(a, plain)
    try:
        w.set_script([step("echo y >> f.txt")])
        ev = r.prompt("edit")
        ok("undo: outside a git repo the message still runs and says once that /undo is unavailable",
           any(e.get("type") == "agent_end" for e in ev) and any("not a git repository" in n for n in notes(ev)) and (plain / "f.txt").read_text() == "x\ny\n", notes(ev))
        ev = r.prompt("/undo")
        ok("undo: ... /undo there just says there is nothing to undo, and no .git appeared", "没有可撤销" in " ".join(notes(ev)) and not (plain / ".git").exists())
    finally:
        r.close()

    R = mkrepo(w, "u4")
    # A `git` that never answers in time, so the limit below is exceeded on any machine however fast or loaded. (The first version of this check used a 1 ms
    # limit and the real git: under CPU load git sometimes finished before the 1 ms timer fired, no notice came and the check went red, 3 runs in 11.)
    slowbin = w.dir / "slowgit"
    slowbin.mkdir()
    (slowbin / "git").write_text("#!/bin/sh\nexec sleep 20\n")
    (slowbin / "git").chmod(0o755)
    r = Rpc(a, R, env={"PINEW_UNDO_TIMEOUT_MS": "150", "PATH": "%s:%s" % (slowbin, os.environ["PATH"])})
    try:
        w.set_script([step("echo T >> a.txt")])
        ev = r.prompt("slow repo")
        ok("undo: a snapshot that exceeds the time limit never blocks the agent (message completes, one warning)",
           any(e.get("type") == "agent_end" for e in ev) and sum("no checkpoint for this message" in n for n in notes(ev)) == 1 and (R / "a.txt").read_text() == "one\nT\n",
           "notes %r, events %s, a.txt %r" % (notes(ev), [e.get("type") for e in ev][-14:], (R / "a.txt").read_text()))
    finally:
        r.close()

    R = mkrepo(w, "u6")
    r = Rpc(a, R, env={"PINEW_UNDO_SLOW_MS": "0"})
    try:
        w.set_script([step("echo S >> a.txt")])
        ev = r.prompt("slow checkpoint notice")
        ok("undo: a checkpoint slower than the slow limit is announced once, with the measured time", sum("each checkpoint takes about" in n for n in notes(ev)) == 1, notes(ev))
    finally:
        r.close()

    R = mkrepo(w, "u5", untracked=("u.txt", "u2.txt", "u3.txt"))
    r = Rpc(a, R, env={"PINEW_UNDO_MAX_UNTRACKED": "1"})
    try:
        w.set_script([step("echo Z >> a.txt; echo fresh > fresh.txt")])
        ev = r.prompt("many untracked")
        ok("undo: above the untracked-file cap it says so and covers tracked files only", any("tracked files only" in n for n in notes(ev)), notes(ev))
        r.prompt("/undo")
        ok("undo: ... the tracked edit is undone, the new untracked file stays (the stated degrade)", (R / "a.txt").read_text() == "one\n" and (R / "fresh.txt").exists())
    finally:
        r.close()

    # unattended use (docs/USAGE.md): a print-mode run (pi -p, session kept) is undone later from a resumed session (pi --continue, /undo)
    R = mkrepo(w, "u-headless")
    p, rows = w.pi(a, [], prompt="edit a and add made", steps=[step("echo changed > a.txt; echo new > made.txt")], cwd=R, keep_session=True, final="Done.")
    changed = (R / "a.txt").read_text() == "changed\n" and (R / "made.txt").exists()
    w.set_script([])
    rr = Rpc.__new__(Rpc)                                  # Rpc() always passes --no-session; this one must load the session the print-mode run saved
    rr.p = subprocess.Popen([PI, "--mode", "rpc", "--continue"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(R),
                            env=dict(os.environ, PI_CODING_AGENT_DIR=str(a), PI_OFFLINE="1"))
    rr.n = 0
    try:
        ev = rr.prompt("/undo")
    finally:
        rr.close()
    ok("undo: a print-mode run (pi -p, session saved) can be undone from a resumed session (pi --continue, then /undo): file restored, new file removed",
       changed and (R / "a.txt").read_text() == "one\n" and not (R / "made.txt").exists() and any("已撤销" in n for n in notes(ev)), (notes(ev), files(R)))
    shutil.rmtree(str(a / "sessions"), ignore_errors=True)  # pi's own session files are not part of anything a later check compares

    # why the walk-away recipe (docs/USAGE.md, docs/LESSON.md lesson 3) keeps task.md, report.md and run.log OUTSIDE the project: /undo puts every file of
    # the project back to how it was when the task started, and `> report.md 2> run.log` made the shell create both of them (empty) before pi started
    R = mkrepo(w, "u-redirect")
    for n in ("report.md", "run.log"):
        (R / n).write_text("")
    p, rows = w.pi(a, [], prompt="edit a", steps=[step("echo changed > a.txt")], cwd=R, keep_session=True, final="Done.")
    (R / "report.md").write_text("THE REPORT\n")            # what the redirect receives when the run ends
    (R / "run.log").write_text("[cost] x\n")
    w.set_script([])
    rr = Rpc.__new__(Rpc)
    rr.p = subprocess.Popen([PI, "--mode", "rpc", "--continue"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(R),
                            env=dict(os.environ, PI_CODING_AGENT_DIR=str(a), PI_OFFLINE="1"))
    rr.n = 0
    try:
        ev = rr.prompt("/undo")
    finally:
        rr.close()
    ok("undo: a report.md / run.log that a shell redirect created empty in the project before the run are emptied by /undo (that is why the recipe keeps them outside)",
       (R / "a.txt").read_text() == "one\n" and (R / "report.md").read_text() == "" and (R / "run.log").read_text() == "" and any("已撤销" in n for n in notes(ev)), (notes(ev), files(R)))
    shutil.rmtree(str(a / "sessions"), ignore_errors=True)
    usage = (REPO / "docs" / "USAGE.md").read_text(encoding="utf-8")
    lesson = (REPO / "docs" / "LESSON.md").read_text(encoding="utf-8")
    lesson3 = lesson.split("## 第 3 课")[1].split("## 第 4 课")[0]
    recipe = [ln for t in (usage, lesson) for ln in t.splitlines() if '-p "$(cat' in ln]          # the command lines, not the prose that explains why
    ok("undo: the walk-away recipes (USAGE, LESSON lesson 3) keep task, report and log outside the project, and lesson 3 writes .pi/verify.json first",
       len(recipe) >= 3 and all("> report.md" not in ln and "2> run.log" not in ln and "cat task.md" not in ln for ln in recipe)
       and "~/pinew-runs/report.md" in usage and "~/pinew-runs/report.md" in lesson
       and "preflight.py" in lesson3 and "--write" in lesson3 and lesson3.index("--write") < lesson3.index("pd --verify"), (recipe, lesson3[:300]))


@check("undo: line endings")
def c_undo_eol(w):
    """Git for Windows converts line endings by default (core.autocrlf=true). /undo must still give back the exact bytes."""
    a = w.agent("undo-eol")
    w.pinew(a, "install")
    R = w.dir / "repos" / "eol"
    R.mkdir(parents=True)
    g(R, "init", "-q", "-b", "main")
    g(R, "config", "core.autocrlf", "true")
    (R / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")          # what a Windows checkout leaves
    (R / "lf.txt").write_bytes(b"one\ntwo\n")                  # what pi's write tool or an LF editor leaves
    g(R, "add", "-A")
    g(R, "commit", "-q", "-m", "init")
    (R / "gone.txt").write_bytes(b"u\r\nv\n")                  # untracked, mixed endings
    s0 = files(R)
    r = Rpc(a, R)
    try:
        w.set_script([step("printf 'x\\n' >> crlf.txt; printf 'x\\r\\n' >> lf.txt; rm gone.txt")])
        r.prompt("touch the line endings")
        s1 = files(R)
        ev = r.prompt("/undo")
        ok("undo/eol: with core.autocrlf=true, /undo restores the exact bytes (CRLF stays CRLF, LF stays LF, mixed stays mixed)",
           s1 != s0 and files(R) == s0, (notes(ev), {k: v for k, v in files(R).items() if v != s0.get(k)}))
        ev = r.prompt("/undo redo")
        ok("undo/eol: ... and /undo redo gives back the exact bytes of the state after the message", files(R) == s1, notes(ev))
    finally:
        r.close()


@check("undo: big repo")
def c_undo_big(w):
    a = w.agent("undo-big")
    w.pinew(a, "install")
    R = w.dir / "repos" / "big"
    R.mkdir(parents=True)
    for d in range(300):
        (R / ("d%03d" % d)).mkdir()
        for f in range(100):
            (R / ("d%03d" % d) / ("f%03d.txt" % f)).write_text("file %d %d\n" % (d, f))
    g(R, "init", "-q", "-b", "main")
    g(R, "add", "-A")
    g(R, "commit", "-q", "-m", "big")
    for i in range(100):
        (R / ("new%03d.txt" % i)).write_text("untracked\n")
    r = Rpc(a, R)
    try:
        w.set_script([step("echo changed >> d001/f001.txt; echo more > created.txt")])
        t0 = time.time()
        ev = r.prompt("big repo message")
        t_msg = time.time() - t0
        t1 = time.time()
        ev2 = r.prompt("/undo")
        t_undo = time.time() - t1
        print("      info: 30,000 tracked + 100 untracked files: message %.1f s (checkpoint included), /undo %.1f s" % (t_msg, t_undo))
        ok("undo: on a 30,000-file repo the checkpoint fits the time limit (no degrade notice) and /undo restores",
           not [n for n in notes(ev) if "no checkpoint" in n or "tracked files only" in n] and (R / "d001" / "f001.txt").read_text() == "file 1 1\n"
           and not (R / "created.txt").exists(), notes(ev) + notes(ev2))
    finally:
        r.close()


@check("cost")
def c_cost(w):
    a = w.fresh()
    w.set_script([step("echo one"), step("echo two")])
    r = Rpc(a, w.cwd)
    try:
        evs = r.prompt("do two things")
        sts = statuses(evs, "pinew-cost")
        ends = [e["message"]["usage"] for e in evs if e.get("type") == "message_end" and (e.get("message") or {}).get("role") == "assistant" and e["message"].get("usage")]
        ok("cost: one status line per assistant message (3 requests, 3 lines)", len(ends) == 3 and len(sts) == 3, "usages %d, status lines %d" % (len(ends), len(sts)))
        m = re.search(r"本轮 \$([0-9.]+) · 命中 (\d+)% · 入 ([0-9.k]+) / 出 ([0-9.k]+) · 本条消息 (\d+) 轮 \$([0-9.]+)", sts[-1]) if sts else None
        if m and ends:
            u = ends[-1]
            prompt_tokens = u["input"] + u["cacheRead"] + u["cacheWrite"]
            ok("cost: the line shows this turn's cost, cache-hit share and turn count exactly as pi reported them",
               abs(float(m.group(1)) - u["cost"]["total"]) < 2e-5 and int(m.group(2)) == round(100 * u["cacheRead"] / prompt_tokens) and int(m.group(5)) == 3
               and abs(float(m.group(6)) - sum(x["cost"]["total"] for x in ends)) < 5e-5, sts[-1])
        else:
            ok("cost: the status line has the documented shape", False, sts[-1:] )
        stats = r.request("get_session_stats")
        ev = r.prompt("/cost")
        t = " ".join(notes(ev))
        mm = re.search(r"输入 (\d+) \+ 命中 (\d+) \+ 写入 (\d+) · 输出 (\d+) · 命中 \d+% · 花费 ([0-9.]+)", t)
        tk = (stats or {}).get("tokens", {})
        ok("cost: /cost totals equal pi's own get_session_stats (tokens and cost)", bool(mm) and bool(stats) and [int(x) for x in mm.groups()[:4]] == [tk.get("input"), tk.get("cacheRead"), tk.get("cacheWrite"), tk.get("output")]
           and abs(float(mm.group(5)) - stats["cost"]) < 1e-6, "%s | %s" % (t, stats))
    finally:
        r.close()
    r = Rpc(a, w.cwd, env={"PINEW_COST_LINE": "off"})
    try:
        w.set_script([])
        ok("cost: PINEW_COST_LINE=off removes the line", not statuses(r.prompt("hi"), "pinew-cost"))
    finally:
        r.close()

    # print mode (pi -p): no status bar, so the totals go to stderr once at the end of the run
    p, rows = w.pi(a, [], prompt="do two things", steps=[step("echo one"), step("echo two")])
    evs = []
    for line in p.stdout.splitlines():
        try:
            evs.append(json.loads(line))
        except ValueError:
            pass
    us = [e["message"]["usage"] for e in evs if e.get("type") == "message_end" and (e.get("message") or {}).get("role") == "assistant" and e["message"].get("usage")]
    cl = [x for x in p.stderr.splitlines() if x.startswith("[cost] ")]
    m = re.fullmatch(r"\[cost\] (\d+) requests, (\d+s|\d+m\d\ds), cache hit (\d+)%, input ([0-9]+\.[0-9])k, output ([0-9]+\.[0-9])k, cost \$([0-9.]+)", cl[0]) if len(cl) == 1 else None
    if m and us:
        pt = sum(u["input"] + u["cacheRead"] + u["cacheWrite"] for u in us)
        ok("cost (print mode): ONE stderr line at the end carries the request count, cache-hit share, tokens (always one decimal, in k) and cost exactly as pi reported them",
           int(m.group(1)) == len(us) == 3 and int(m.group(3)) == round(100 * sum(u["cacheRead"] for u in us) / pt) and float(m.group(4)) == round(pt / 1000, 1)
           and float(m.group(5)) == round(sum(u["output"] for u in us) / 1000, 1) and abs(float(m.group(6)) - sum(u["cost"]["total"] for u in us)) < 5e-5, cl)
    else:
        ok("cost (print mode): the stderr line has the documented shape", False, (cl, p.stderr[-300:], len(us)))
    p, rows = w.pi(a, [], prompt="hi", steps=[], env={"PINEW_COST_LINE": "off"})
    ok("cost (print mode): PINEW_COST_LINE=off writes nothing to stderr", "[cost]" not in p.stderr, p.stderr[-200:])


# What the compaction note and the compaction line in /cost rest on (FACTS N67; pi 1.5.0, 1.8.0 and 1.10.0 behave alike here).
NOTE_HEAD = "[pinew] The turns before this summary were compacted away."
BIG_OUT = "python3 -c \"print(''.join(chr(97 + i % 26) for i in range(5000)))\""     # 5,000 characters: the summarizer reads only the first 2,000 of a tool result
BIG_TAIL = "".join(chr(97 + i % 26) for i in range(3000, 5000))                      # characters 3000-4999 of that output: past what the summarizer saw
COMPACT_SETTINGS = {"compaction": {"keepRecentTokens": 300}}                          # the mock conversation is tiny; with pi's 20k keep window there would be nothing to cut
COMPACT_STEPS = [step(BIG_OUT), step("echo two"), step("echo three")]
# For a conversation that is compacted twice: the first request of the prompts alpha, gamma and delta each gets one big tool output (the other prompts just get the final
# text), whatever number of tool calls the conversation already holds after the first compaction (the mock picks its step by that number).
TWICE_STEPS = [[dict(step("python3 -c \"print('%s' * 800)\"" % tag), when_last_user_contains=name) for name, tag in (("alpha", "A-"), ("gamma", "G-"), ("delta", "D-"))]] * 8
NOTE_HARNESS = """
const { noteFor } = await import(process.argv[2]);
console.log(JSON.stringify(JSON.parse(process.argv[3]).map((p) => noteFor(p))));
"""


def msg_text(m):
    c = m.get("content")
    if isinstance(c, str):
        return c
    return "|".join((x.get("text") or "<%s>" % x.get("type")) if isinstance(x, dict) else str(x) for x in c)


@check("compact note")
def c_compact_note(w):
    """compact-note.ts (v2.1.13): after a compaction the summary the model sees ends with a pointer to the session file, which still holds the whole earlier
    conversation. The note is added to a COPY of the conversation by a `context` handler, so it is in every request after the compaction and nowhere else."""
    import shlex

    def setup(name):
        a = w.agent(name, extra_settings=COMPACT_SETTINGS)
        rc, out = w.pinew(a, "install")
        if rc != 0:
            raise RuntimeError("install failed:\n" + out)
        return a

    def run(a, actions, **kw):
        return w.rpc_run(a, actions, steps=COMPACT_STEPS, final="FINAL", **kw)

    first = lambda b: msg_text(b["messages"][0])
    has = lambda b: NOTE_HEAD in json.dumps(b, ensure_ascii=False)
    summary_at = lambda bodies: [i for i, b in enumerate(bodies) if not b.get("tools")]       # the summarizer is the one request that declares no tools

    # (1) the default: a compaction in the middle of a session, then the same session resumed in a second process
    a = setup("note-on")
    b1, e1 = run(a, ["alpha task", "beta task", "COMPACT", "gamma task"], session=True)
    b2, e2 = run(a, ["delta task"], args=("--continue",), session=True)
    allb = b1 + b2
    summ = summary_at(allb)
    ok("compact note: the manual compaction made exactly one summary request (the one request without tools)", len(summ) == 1, "%d requests, no-tools at %s" % (len(allb), summ))
    if len(summ) == 1:
        s = summ[0]
        pre, post = allb[:s], allb[s + 1:]
        ok("compact note: every request after the compaction starts with the summary and carries the note exactly once",
           bool(post) and all("<summary>" in first(b) and first(b).count(NOTE_HEAD) == 1 for b in post), [first(b)[-160:] for b in post[:1]])
        ok("compact note: no request before the compaction carries it, and neither does the summary request (an uncompacted session pays 0 tokens)",
           bool(pre) and not any(has(b) for b in pre) and not has(allb[s]))
        ok("compact note: the requests of the resumed session (--continue) carry it too: it is derived from the session file, not remembered in memory",
           bool(b2) and all(first(b).count(NOTE_HEAD) == 1 for b in b2))
        files = sorted((a / "sessions").rglob("*.jsonl"))
        m = re.search(r"saved in (\S+), one JSON entry", first(post[0]))
        ok("compact note: the path in the note is the session file pi wrote", len(files) == 1 and bool(m) and m.group(1) == str(files[0]), "%s | %s" % (files, first(post[0])[-260:]))
        ok("compact note: that file still holds what the summary lost (the end of the 5,000-character tool output, past the 2,000 characters the summarizer read)",
           len(files) == 1 and BIG_TAIL in files[0].read_text(), files)
        ok("compact note: system prompt and tool declarations are byte-identical in every request, before and after the compaction (only the first message changes)",
           len({w.fingerprint(b, a)["sha256"] for b in allb if b.get("tools")}) == 1)

        # (2) switched off: nothing anywhere, and the requests before the compaction are the same as with it on
        a2 = setup("note-off")
        b3, _ = run(a2, ["alpha task", "beta task", "COMPACT", "gamma task"], session=True, env={"PINEW_COMPACT_NOTE": "off"})
        norm = lambda b: re.sub(r"toolu_\w+", "ID", json.dumps(b, sort_keys=True, ensure_ascii=False).replace(str(a2), "<A>").replace(str(a), "<A>"))
        ok("compact note: PINEW_COMPACT_NOTE=off: no request carries it", bool(b3) and not any(has(b) for b in b3))
        ok("compact note: before the compaction the requests are byte-identical with the note on and off (prefix cost 0)",
           summary_at(b3) == [s] and [norm(b) for b in b3[:s]] == [norm(b) for b in b1[:s]], (summary_at(b3), s))

    # (3) compacting again: one note, not two; the summarizer's second round (it gets the first summary as input) never sees the note
    a3 = setup("note-twice")
    b4, _ = w.rpc_run(a3, ["alpha task", "beta task", "COMPACT", "gamma task", "delta task", "COMPACT", "epsilon task"], steps=TWICE_STEPS, final="FINAL", session=True)
    rounds, last_i = [], None                            # one compaction can need two summary requests (older turns + the cut-off start of the turn): group the consecutive ones
    for i in summary_at(b4):
        if last_i is not None and i == last_i + 1:
            rounds[-1].append(i)
        else:
            rounds.append([i])
        last_i = i
    ok("compact note: a second compaction really happened (two groups of summary requests)", len(rounds) == 2, "%d requests, no-tools at %s" % (len(b4), summary_at(b4)))
    if len(rounds) == 2:
        comps = [json.loads(x) for f in sorted((a3 / "sessions").rglob("*.jsonl")) for x in f.read_text().splitlines() if '"type":"compaction"' in x.replace(" ", "")]
        fed = bool(comps) and any(comps[0]["summary"] in msg_text(m) for i in rounds[1] for m in b4[i]["messages"])
        ok("compact note: the second summarizer round is given the first summary as input (the reason it must never contain the note)", fed, [c["summary"][:80] for c in comps[:1]])
        last = b4[rounds[1][-1] + 1:]
        ok("compact note: after the second compaction the note is there once, and no summary request contains it",
           bool(last) and all(first(b).count(NOTE_HEAD) == 1 for b in last) and not any(has(b4[i]) for r in rounds for i in r), [first(b)[-160:] for b in last[:1]])

    # (4) no session file (pi --no-session): nothing to point at, nothing added, nothing breaks
    a4 = setup("note-nosession")
    b5, e5 = run(a4, ["alpha task", "beta task", "COMPACT", "gamma task"], session=False)
    ok("compact note: with --no-session the compaction still works, no request carries the note, no extension error",
       len(summary_at(b5)) == 1 and not any(has(b) for b in b5) and not [e for e in e5 if e.get("type") == "extension_error"], (len(b5), summary_at(b5)))

    # (5) a path with a space: the example command in the note must work as printed
    a5 = setup("note with space")
    b6, _ = run(a5, ["alpha task", "beta task", "COMPACT", "gamma task"], session=True)
    s6 = summary_at(b6)
    files6 = sorted((a5 / "sessions").rglob("*.jsonl"))
    mm = re.search(r"for example: (grep -n 'keyword' .*) \| cut -c1-400", first(b6[s6[0] + 1]) if len(s6) == 1 and s6[0] + 1 < len(b6) else "")
    words = shlex.split(mm.group(1)) if mm else []
    ok("compact note: a session path with a space is quoted, so the grep example splits into its four words and the last one is the file",
       len(files6) == 1 and " " in str(files6[0]) and len(words) == 4 and words[3] == str(files6[0]), (words, files6))

    # (6) the text itself, for paths a shell would act on
    paths = ["/home/u/.pi/agent/sessions/--home-u-proj--/2026-12-21T10-00-00-000Z_abc.jsonl", "/tmp/a b/c.jsonl", "/tmp/it's here/x.jsonl", "/tmp/$HOME `id`/y;z&w|v>u<t.jsonl", "/tmp/日本語/x.jsonl"]
    harness = w.dir / "note-harness.mjs"
    harness.write_text(NOTE_HARNESS)
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(harness), (REPO / "extensions" / "compact-note.ts").as_uri(), json.dumps(paths)],
                       capture_output=True, text=True, timeout=120, cwd=str(w.dir))
    try:
        texts = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        texts = []
    bad = []
    for p, t in zip(paths, texts):
        e = re.search(r"for example: (grep -n 'keyword' .*) \| cut -c1-400", t)
        ws = shlex.split(e.group(1)) if e else []
        if not (len(ws) == 4 and ws[3] == p and t.startswith("\n\n" + NOTE_HEAD)):
            bad.append((p, ws))
    ok("compact note: the note is built right for %d odd paths (spaces, quotes, $, backticks, ; & | < >, non-ASCII): the example command always splits back into the exact path" % len(paths),
       len(texts) == len(paths) and not bad, (bad, r.stderr[-300:]))


@check("cost: compaction")
def c_cost_compaction(w):
    """/cost counts the summary call of a compaction the way pi's /session does. Before v2.1.13 it did not: pi writes that call's usage on the compaction entry,
    not on an assistant message, so pinew saw only the assistant messages and the two totals drifted apart after every compaction."""
    a = w.agent("cost-compact", extra_settings=COMPACT_SETTINGS)
    rc, out = w.pinew(a, "install")
    if rc != 0:
        raise RuntimeError("install failed:\n" + out)
    totals = r"输入 (\d+) \+ 命中 (\d+) \+ 写入 (\d+) · 输出 (\d+) · 命中 \d+% · 花费 ([0-9.]+)"

    w.set_script(COMPACT_STEPS, "FINAL")
    r = Rpc(a, w.cwd)
    try:
        r.prompt("alpha task", 60)
        r.prompt("beta task", 60)
        t0 = " ".join(notes(r.prompt("/cost")))
        r._send({"type": "compact"})
        evs = r._read(lambda e: e.get("type") == "response" and e.get("command") == "compact", 60)
        time.sleep(0.4)
        resp = next((e for e in evs if e.get("type") == "response" and e.get("command") == "compact"), {})
        used = (resp.get("data") or {}).get("usage") or {}
        r.prompt("gamma task", 60)
        stats = r.request("get_session_stats")
        t1 = " ".join(notes(r.prompt("/cost")))
    finally:
        r.close()
    ok("cost: before any compaction the /cost text has no compaction part", bool(re.search(totals, t0)) and "压缩" not in t0, t0)
    m = re.search(totals + r"（含 (\d+) 次压缩摘要 ([0-9.]+)）", t1)
    tk = (stats or {}).get("tokens", {})
    ok("cost: after a compaction /cost still equals pi's own get_session_stats, tokens and cost (the summary call is counted)",
       bool(m) and bool(stats) and [int(x) for x in m.groups()[:4]] == [tk.get("input"), tk.get("cacheRead"), tk.get("cacheWrite"), tk.get("output")]
       and abs(float(m.group(5)) - stats["cost"]) < 1e-6, "%s | %s" % (t1, stats))
    ok("cost: /cost names the compaction part, and it is exactly the usage pi reported for the compaction",
       bool(m) and int(m.group(6)) == 1 and abs(float(m.group(7)) - (used.get("cost") or {}).get("total", -1)) < 1e-6 and (used.get("input") or 0) > 0, "%s | %s" % (t1, used))


@check("plan")
def c_plan(w):
    a = w.fresh()
    p0, r0 = w.pi(a, [])
    p, rows = w.pi(a, ["--plan"])
    b = rows[-1] if rows else {}
    names = sorted(t["name"] for t in b.get("tools", []))
    ok("plan: `pi --plan` starts in plan mode: no edit/write from the very first request (tools %s)" % ",".join(names), names == ["bash", "find", "grep", "ls", "read"], names)
    msgs = json.dumps(b.get("messages", []), ensure_ascii=False)
    p1, same_tools = w.pi(a, ["--tools", "read,bash,grep,find,ls"])           # the same tool set without plan mode: the system prompt must be the same text
    ok("plan: the plan-mode rules are an appended message; the system prompt is exactly what the same tool set gets without plan mode",
       "[PLAN MODE ACTIVE]" in msgs and "[PLAN MODE ACTIVE]" not in sysblob(b) and bool(same_tools) and sysblob(b) == sysblob(same_tools[-1]) and "questionnaire" not in msgs.lower(),
       "plan %d chars, same tools %d chars" % (len(sysblob(b)), len(sysblob(same_tools[-1])) if same_tools else -1))
    (w.cwd / "victim.txt").write_text("keep me")
    steps = [step("ls"), step("echo x > plan-should-not-write.txt"), step("find . -name victim.txt -delete"), step("curl -s -o plan-curl.out http://127.0.0.1:9/")]
    p, rows = w.pi(a, ["--plan"], prompt="try things", steps=steps, final="done")
    ok("plan: read-only bash passes, redirects / find -delete / curl -o are blocked (and nothing was written or deleted)",
       p.stdout.count("Plan mode: command blocked") >= 3 and (w.cwd / "victim.txt").exists() and not (w.cwd / "plan-should-not-write.txt").exists()
       and not (w.cwd / "plan-curl.out").exists(), p.stdout[-300:])
    p, rows = w.pi(a, ["--plan"], prompt="run two commands", steps=[step("ls"), step("pwd")], final="done")
    if len(rows) == 3:
        good = all(strip_cache(rows[i]["messages"])[:len(rows[i - 1]["messages"])] == strip_cache(rows[i - 1]["messages"]) for i in (1, 2)) \
            and all(sysblob(r) == sysblob(rows[0]) and strip_cache(r.get("tools")) == strip_cache(rows[0].get("tools")) for r in rows)
        ok("plan: a 3-request plan-mode session keeps system + tools identical and only appends messages", good)
    else:
        ok("plan: a 3-request plan-mode session was made", False, len(rows))
    reqs = w.rpc_requests(a, ["/plan", "hi", "/plan", "hi again"])
    if len(reqs) >= 2:
        t1, t2 = sorted(x["name"] for x in reqs[0].get("tools", [])), sorted(x["name"] for x in reqs[1].get("tools", []))
        ok("plan: /plan on -> read-only tools; /plan off -> full tools again and the stale plan message is filtered out",
           "edit" not in t1 and "write" not in t1 and "edit" in t2 and "write" in t2 and "[PLAN MODE ACTIVE]" in json.dumps(reqs[0].get("messages"))
           and "[PLAN MODE ACTIVE]" not in json.dumps(reqs[1].get("messages")), "%s | %s" % (t1, t2))
    else:
        ok("plan: the RPC toggle session made 2 requests", False, len(reqs))
    w.set_script([])
    before = w.nlines()
    r = Rpc(a, w.cwd)
    try:
        r.prompt("/plan look at the repo and tell me how to add a flag")
        r._read(lambda e: e.get("type") == "agent_end", 60)
    finally:
        r.close()
    rows2 = [x.get("body", x) for x in w.rows_since(before)]
    ok("plan: `/plan <task>` switches plan mode on and sends the task as the message",
       bool(rows2) and "look at the repo and tell me how to add a flag" in json.dumps(rows2[-1].get("messages")) and "edit" not in [t["name"] for t in rows2[-1].get("tools", [])],
       "%d requests" % len(rows2))


@check("plan tracking")
def c_plan_tracking(w):
    """The [DONE:n] safety net of extensions/plan-mode (v2.1.4, FACTS N56): a model that forgets the tag of the last step is reminded ONCE, and if it still does not tag it the tracking is
    closed with a notice, so no stale `📋 k/n` line and no stale "[EXECUTING PLAN] Remaining steps" in later prompts. Escape or an error keeps the state. The handlers run here under node
    with a fake pi object (the same way the Windows shell code is run); the end-to-end run against a scripted model is in the "live check" group."""
    ver = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip().lstrip("v").split(".")
    if not ver or not ver[0].isdigit() or (int(ver[0]), int(ver[1]) if len(ver) > 1 and ver[1].isdigit() else 0) < (22, 6):
        ok("plan tracking: skipped (node %s cannot strip TypeScript types; needs 22.6 or newer)" % ".".join(ver), True, ver)
        return
    harness = w.dir / "plan-tracking-harness.mjs"
    harness.write_text("""
import planMode from %(url)s;

function world() {
  const handlers = {}, commands = {}, sent = [], entries = [], notes = [], status = {}, widgets = {};
  const pi = {
    registerFlag() {}, getFlag() { return false; },
    registerCommand(name, def) { commands[name] = def; },
    on(ev, fn) { (handlers[ev] ||= []).push(fn); },
    appendEntry(type, data) { entries.push({ type: "custom", customType: type, data: JSON.parse(JSON.stringify(data)) }); },
    sendMessage(m, o) { sent.push({ m, o }); },
    sendUserMessage(t, o) { sent.push({ user: t, o }); },
    getActiveTools() { return ["read", "bash", "edit", "write"]; },
    setActiveTools() {},
  };
  planMode(pi);
  const ctx = {
    hasUI: true,
    ui: {
      notify: (m, t) => notes.push({ m, t: t ?? "info" }),
      setStatus: (k, v) => { status[k] = v; },
      setWidget: (k, v) => { widgets[k] = v; },
      theme: { fg: (_c, t) => t, strikethrough: (t) => t },
      select: async () => "执行计划（跟踪进度）",
      editor: async () => "",
    },
    sessionManager: { getEntries: () => [] },
  };
  const fire = async (ev, event) => { let last; for (const h of handlers[ev] || []) { const r = await h({ type: ev, ...event }, ctx); if (r !== undefined) last = r; } return last; };
  const asst = (text, stopReason = "stop") => ({ role: "assistant", content: [{ type: "text", text }], stopReason });
  const PLAN = "I looked around.\\n\\nPlan:\\n1. Add subtract\\n2. Add a test\\n3. Run the tests";
  let started = false;
  const start = async (task = "do it") => {
    if (!started) { await fire("session_start", {}); started = true; }
    await commands.plan.handler(task, ctx);
    await fire("agent_end", { messages: [asst(PLAN)] });
  };
  const settle = (outcome = "completed", extra = []) => fire("agent_before_settle", { outcome, entries: extra });
  const tag = (text) => fire("turn_end", { message: asst(text) });
  return { handlers, commands, sent, entries, notes, status, widgets, ctx, fire, asst, start, settle, tag };
}

const out = {};

// 1. the wording the model gets, the tolerant tag, Escape/error keep the state, one reminder, then the tracking is closed
{
  const x = world();
  await x.start();
  out.exec = x.sent.find((s) => s.m?.customType === "plan-mode-execute")?.m.content;
  out.hidden = (await x.fire("before_agent_start", { messageType: "user" }))?.message?.content;
  await x.tag("[DONE:1] done");
  await x.tag("ok [DONE: 2]");
  out.status2 = x.status["plan-mode"];
  const keep = {};
  const n0 = x.notes.length;
  for (const outcome of ["aborted", "error"]) {
    const r = await x.settle(outcome);
    keep[outcome] = { none: r === undefined, notes: x.notes.length - n0, status: x.status["plan-mode"], ctx: !!(await x.fire("before_agent_start", { messageType: "user" })) };
  }
  out.keep = keep;
  const prior = [{ type: "custom_message", customType: "pinew-verify", content: "handback", display: false }];
  const r1 = await x.settle("completed", prior);
  out.nudge = r1 && { cont: r1.continue, types: r1.entries.map((e) => e.customType), text: r1.entries[1]?.content, display: r1.entries[1]?.display, note: x.notes.at(-1) };
  out.status_after_nudge = x.status["plan-mode"];
  const r2 = await x.settle("completed");
  out.closed = { none: r2 === undefined, note: x.notes.at(-1), status: x.status["plan-mode"] ?? null, widget: x.widgets["plan-todos"] ?? null, saved: x.entries.at(-1).data,
                 ctx: (await x.fire("before_agent_start", { messageType: "user" })) === undefined };
  const n1 = x.notes.length;
  const r3 = await x.settle("completed");
  out.closed_again = r3 === undefined && x.notes.length === n1;
}

// 2. the model tags the last step after the reminder: the plan completes the normal way, and the next plan gets its own reminder
{
  const x = world();
  await x.start();
  await x.tag("[DONE:1] [DONE:2]");
  const r1 = await x.settle();
  await x.tag("[DONE:3]");
  await x.fire("agent_end", { messages: [x.asst("[DONE:3]")] });
  out.complete = { nudged: !!r1?.continue, sent: x.sent.filter((s) => s.m?.customType === "plan-complete").length, status: x.status["plan-mode"] ?? null, saved: x.entries.at(-1).data,
                   settle_after: (await x.settle()) === undefined };
  await x.commands.todos.handler("", x.ctx);
  out.todos_after = x.notes.at(-1)?.m;
  await x.start("again");
  await x.tag("[DONE:1]");
  const again = await x.settle();
  out.second_plan = { nudged: !!again?.continue, names: (again?.entries || []).map((e) => e.customType), note: x.notes.at(-1)?.m };
}

// 3. nothing to remind about: every step tagged in the first run; plan mode itself (not executing); no plan at all
{
  const x = world();
  await x.start();
  await x.tag("[DONE:1] [DONE:2] [DONE:3]");
  await x.fire("agent_end", { messages: [x.asst("[DONE:3]")] });
  const done = await x.settle();
  const z = world();
  await z.fire("session_start", {});
  out.quiet = { all_tagged: done === undefined, no_plan: (await z.settle()) === undefined };
  const planning = world();
  await planning.fire("session_start", {});
  await planning.commands.plan.handler("think first", planning.ctx);
  out.quiet.plan_mode_only = (await planning.settle()) === undefined;
}
console.log(JSON.stringify(out));
""" % {"url": json.dumps((REPO / "extensions" / "plan-mode" / "index.ts").as_uri())})
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(harness)], capture_output=True, text=True, timeout=120, cwd=str(w.dir))
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        o = {}
    ok("plan tracking: the harness ran (the extension was imported under node and driven through a whole plan)", r.returncode == 0 and len(o) >= 8, (r.returncode, r.stderr[-500:], r.stdout[-200:]))
    if not o:
        return
    ok("plan tracking: the execute message and the context added to later prompts both ask for the last tag in so many words (\"Tag every step, the last one too\"), and the old one-liner is gone",
       all("Tag every step, the last one too" in (o.get(k) or "") and "[DONE:2]" in (o.get(k) or "") and "After completing a step" not in (o.get(k) or "") for k in ("exec", "hidden")), (o.get("exec"), o.get("hidden")))
    ok("plan tracking: \"[DONE: 2]\" (a space) counts as a tag", o.get("status2") == "📋 2/3", o.get("status2"))
    ok("plan tracking: Escape or an error keeps everything as it was: no reminder, no notice, the status line stays, and the \"[EXECUTING PLAN]\" context is still added to a later prompt",
       o["keep"]["aborted"] == {"none": True, "notes": 0, "status": "📋 2/3", "ctx": True} and o["keep"]["error"] == {"none": True, "notes": 0, "status": "📋 2/3", "ctx": True}, o["keep"])
    n = o.get("nudge") or {}
    ok("plan tracking: a run that ends cleanly with step 3 untagged gets ONE reminder: it keeps whatever other extensions appended (verify's hand-back comes first), adds one visible custom message "
       "that names the step and asks for just the tag, continues the run, and tells the user in Chinese; the status line is unchanged",
       n.get("cont") is True and n.get("types") == ["pinew-verify", "plan-mode-nudge"] and n.get("display") is True and "[pinew plan] No [DONE:n] tag yet for:\n3. " in n.get("text", "")
       and "reply with just their tags (for example [DONE:3])" in n.get("text", "") and "已提醒模型补标一次" in (n.get("note") or {}).get("m", "") and (n.get("note") or {}).get("t") == "info"
       and o.get("status_after_nudge") == "📋 2/3", n)
    c = o.get("closed") or {}
    ok("plan tracking: if step 3 is still untagged when the run ends again, the tracking is closed: no more status line or widget, the saved state is not executing and has no steps, a Chinese warning "
       "says which step and what to say if it was not finished, and the next prompt gets no \"[EXECUTING PLAN]\" context; a third settle does nothing more",
       c.get("none") is True and c.get("status") is None and c.get("widget") is None and c.get("saved", {}).get("executing") is False and c.get("saved", {}).get("todos") == []
       and "已停止跟踪" in (c.get("note") or {}).get("m", "") and "第 3 步" in (c.get("note") or {}).get("m", "") and "接着做第 3 步" in (c.get("note") or {}).get("m", "")
       and (c.get("note") or {}).get("t") == "warning" and c.get("ctx") is True and o.get("closed_again") is True, c)
    k = o.get("complete") or {}
    ok("plan tracking: a model that tags the last step after the reminder finishes the plan the normal way (one Plan Complete! message, status cleared, saved state not executing), and the next plan "
       "gets its own reminder (the one-reminder flag is per execution)",
       k.get("nudged") is True and k.get("sent") == 1 and k.get("status") is None and k.get("saved", {}).get("executing") is False and k.get("settle_after") is True
       and (o.get("second_plan") or {}).get("nudged") is True and (o.get("second_plan") or {}).get("names") == ["plan-mode-nudge"] and "第 2、3 步" in (o.get("second_plan") or {}).get("note", ""), (k, o.get("second_plan")))
    ok("plan tracking: /todos after a finished plan says the list is cleared, not that there never was a plan",
       "清空" in (o.get("todos_after") or ""), o.get("todos_after"))
    ok("plan tracking: nothing is said when there is nothing to say: all steps tagged in the first run, no plan at all, or plan mode itself (not executing)",
       o.get("quiet") == {"all_tagged": True, "no_plan": True, "plan_mode_only": True}, o.get("quiet"))
    src = (REPO / "extensions" / "plan-mode" / "index.ts").read_text(encoding="utf-8")
    ok("plan tracking: the two Chinese notices contain the words live-check.py looks for (已提醒模型补标 / 已停止跟踪)", "已提醒模型补标" in src and "已停止跟踪" in src and "REMINDED, CLOSED = \"已提醒模型补标\", \"已停止跟踪\"" in (REPO / "tools" / "live-check.py").read_text(encoding="utf-8"))


@check("verify")
def c_verify(w):
    a = w.agent("verify")
    w.pinew(a, "install")

    def mk(name):
        d = w.dir / name
        d.mkdir()
        return d

    def fix_step():
        return dict(step("echo fixed > state.txt"), when_last_user_contains="pinew verify")

    def session(d, cmd, steps, prompt="change things", env=None):
        r = Rpc(a, d, env=env)
        try:
            if cmd:
                r.prompt("/verify " + cmd)
            w.set_script(steps)
            before = w.nlines()
            ev = r.prompt(prompt)
            return ev, [x.get("body", x) for x in w.rows_since(before)]
        finally:
            r.close()

    d = mk("v1")
    ev, rows = session(d, "echo run >> verify.log; grep -q fixed state.txt", [step("echo broken > state.txt"), fix_step()])
    ok("verify: check fails -> the output goes back as a message -> the model fixes it -> check passes (4 requests, check run twice)",
       len(rows) == 4 and (d / "state.txt").read_text().strip() == "fixed" and (d / "verify.log").read_text().count("run") == 2, "%d requests; %s" % (len(rows), notes(ev)))
    n = " ".join(notes(ev))
    ok("verify: you are told both the failed round and the pass", "验证没过（第 1/2 轮）" in n and "验证通过" in n, n[:300])
    if len(rows) >= 3:
        ok("verify: the hand-back is ONE appended message that carries the output tail (prefix stays append-only)",
           "[pinew verify]" in json.dumps(rows[2]["messages"][-1]) and "grep" in json.dumps(rows[2]["messages"][-1]) and
           strip_cache(rows[2]["messages"])[:len(rows[1]["messages"])] == strip_cache(rows[1]["messages"]) and sysblob(rows[2]) == sysblob(rows[0]))

    d = mk("v2")
    ev, rows = session(d, "echo run >> verify.log; false", [step("echo broken > state.txt"), dict(step("echo try1 >> state.txt"), when_last_user_contains="pinew verify"),
                                                         dict(step("echo try2 >> state.txt"), when_last_user_contains="pinew verify")])
    ok("verify: a check that never passes stops after 2 rounds (6 requests, check run 3 times) and says so",
       len(rows) == 6 and (d / "verify.log").read_text().count("run") == 3 and "验证仍然没过" in " ".join(notes(ev)), "%d requests; %s" % (len(rows), notes(ev)))

    d = mk("v3")
    ev, rows = session(d, "echo run >> verify.log; true", [step("echo fine > state.txt")])
    ok("verify: a check that passes at once costs no extra request", len(rows) == 2 and (d / "verify.log").read_text().count("run") == 1 and "验证通过" in " ".join(notes(ev)), len(rows))

    d = mk("v4")
    ev, rows = session(d, "echo run >> verify.log; false", [])
    ok("verify: a message that changed nothing is not verified", len(rows) == 1 and not (d / "verify.log").exists())
    d = mk("v5")
    ev, rows = session(d, "echo run >> verify.log; false", [step("ls")])
    ok("verify: a message that only ran read-only commands is not verified either", len(rows) == 2 and not (d / "verify.log").exists())

    d = mk("v6")
    (d / ".pi").mkdir()
    (d / ".pi" / "verify.json").write_text(json.dumps({"cmd": "echo run >> verify.log; false"}))
    ev, rows = session(d, None, [step("echo changed > state.txt")])
    ok("verify: off by default - a .pi/verify.json alone never runs anything", len(rows) == 2 and not (d / "verify.log").exists())

    d = mk("v7")
    (d / ".pi").mkdir()
    (d / ".pi" / "verify.json").write_text(json.dumps({"cmd": "echo run >> verify.log; true"}))
    p, rows = w.pi(a, ["--verify"], prompt="change", steps=[step("echo changed > state.txt")], cwd=d)
    ok("verify: a command from .pi/verify.json is not run without confirmation (no UI -> needs PINEW_VERIFY_TRUST=1)", not (d / "verify.log").exists() and len(rows) == 2, len(rows))
    p, rows = w.pi(a, ["--verify"], prompt="change", steps=[step("echo changed > state.txt")], cwd=d, env={"PINEW_VERIFY_TRUST": "1"})
    ok("verify: ... with PINEW_VERIFY_TRUST=1 it runs (print mode, --verify flag)", (d / "verify.log").exists() and (d / "verify.log").read_text().count("run") == 1, len(rows))

    # print mode has no UI and pi's notify() does nothing there: every outcome must be on stderr, or "the check failed twice" would be invisible
    def vlines(p):
        return [x for x in p.stderr.splitlines() if x.startswith("[verify] ")]

    def jsonfile(d, cmd):
        (d / ".pi").mkdir()
        (d / ".pi" / "verify.json").write_text(json.dumps({"cmd": cmd}))

    trust = {"PINEW_VERIFY_TRUST": "1"}
    d = mk("v7a")
    jsonfile(d, "echo run >> verify.log; true")
    p, rows = w.pi(a, ["--verify"], prompt="change", steps=[step("echo changed > state.txt")], cwd=d)
    vl = vlines(p)
    ok("verify (print mode): without PINEW_VERIFY_TRUST=1 stderr says at the start, and again when it would have run, that the check will NOT run (a silent skip reads as success)",
       len(vl) == 2 and "will NOT run" in vl[0] and "PINEW_VERIFY_TRUST=1" in vl[0] and vl[1].startswith("[verify] check NOT RUN") and "PINEW_VERIFY_TRUST=1" in vl[1]
       and not (d / "verify.log").exists() and len(rows) == 2, vl)
    d = mk("v7b")
    jsonfile(d, "echo run >> verify.log; true")
    p, rows = w.pi(a, ["--verify"], prompt="change", steps=[step("echo changed > state.txt")], cwd=d, env=trust)
    vl = vlines(p)
    ok("verify (print mode): a passing check is reported on stderr (on, passed), and costs no extra request",
       len(vl) == 2 and vl[0] == "[verify] on: will run after file changes: echo run >> verify.log; true" and vl[1] == "[verify] passed: echo run >> verify.log; true" and len(rows) == 2, vl)
    d = mk("v7c")
    jsonfile(d, "echo run >> verify.log; echo 'FAILED tests/test_x.py::test_y - AssertionError' >&2; false")
    p, rows = w.pi(a, ["--verify"], prompt="change", cwd=d, env=trust,
                   steps=[step("echo broken > state.txt"), dict(step("echo try1 >> state.txt"), when_last_user_contains="pinew verify"), dict(step("echo try2 >> state.txt"), when_last_user_contains="pinew verify")])
    vl = vlines(p)
    ok("verify (print mode): a check that never passes is reported round by round, then as STILL FAILING with the last lines of its output",
       len(vl) == 4 and "failed (exit 1), round 1/2: output handed back" in vl[1] and "failed (exit 1), round 2/2: output handed back" in vl[2]
       and vl[3].startswith("[verify] STILL FAILING (exit 1) after 2 fix round(s), stopped;") and "Last output: FAILED tests/test_x.py::test_y - AssertionError. Command:" in vl[3]
       and len(rows) == 6 and (d / "verify.log").read_text().count("run") == 3, vl)
    d = mk("v7d")
    jsonfile(d, "echo run >> verify.log; false")
    p, rows = w.pi(a, ["--verify"], prompt="look", steps=[step("ls")], cwd=d, env=trust)
    vl = vlines(p)
    ok("verify (print mode): a message that only read things says nothing beyond the start line; with --verify off there is no [verify] line at all",
       len(vl) == 1 and vl[0].startswith("[verify] on:") and not (d / "verify.log").exists(), vl)
    p, rows = w.pi(a, [], prompt="change", steps=[step("echo changed > state.txt")], cwd=d, env=trust)
    ok("verify (print mode): without --verify stderr has no [verify] line", not vlines(p) and not (d / "verify.log").exists(), vlines(p))

    # a check that cannot even start (a tool is missing: uv, npm...) is an environment problem: not handed to the model, no fix round spent on it
    d = mk("v7e")
    jsonfile(d, "pinew-no-such-tool-xyz --run-the-tests")
    p, rows = w.pi(a, ["--verify"], prompt="change", steps=[step("echo changed > state.txt")], cwd=d, env=trust)
    vl = vlines(p)
    ok("verify (print mode): a check command that is not found (exit 127) is reported as NOT RUN with the reason and the last output, is NOT handed to the model (2 requests, no 'failed' line, "
       "no hand-back message), and says it is not a code problem",
       len(vl) == 2 and vl[1].startswith("[verify] check NOT RUN: the command could not be started (exit 127") and "was NOT handed to the model" in vl[1] and "pinew-no-such-tool-xyz" in vl[1]
       and not any("failed (" in x for x in vl) and len(rows) == 2 and "[pinew verify]" not in json.dumps(rows[-1]["messages"][-1]), (vl, len(rows)))
    d = mk("v7f")
    (d / "notexec.sh").write_text("#!/bin/sh\nexit 0\n")
    (d / "notexec.sh").chmod(0o644)
    jsonfile(d, "./notexec.sh")
    p, rows = w.pi(a, ["--verify"], prompt="change", steps=[step("echo changed > state.txt")], cwd=d, env=trust)
    vl = vlines(p)
    ok("verify (print mode): a check file that is not executable (exit 126) is the same: NOT RUN, not handed to the model",
       len(vl) == 2 and "check NOT RUN: the command could not be started (exit 126" in vl[1] and len(rows) == 2, (vl, len(rows)))
    d = mk("v7g")
    (d / "check.sh").write_text("#!/bin/sh\nexit 1\n")
    (d / "check.sh").chmod(0o755)
    jsonfile(d, "./check.sh")
    p, rows = w.pi(a, ["--verify"], prompt="change", cwd=d, env=trust,
                   steps=[step("echo changed > state.txt"), dict(step("rm check.sh"), when_last_user_contains="pinew verify")])
    vl = vlines(p)
    ok("verify (print mode): an ordinary failure is still handed back (round 1/2), and when the model's \"fix\" makes the command unstartable (it deleted the script: exit 127) the next check is "
       "NOT RUN and no second round is spent (4 requests)",
       len(vl) == 3 and "failed (exit 1), round 1/2: output handed back" in vl[1] and "check NOT RUN: the command could not be started (exit 127" in vl[2] and len(rows) == 4, (vl, len(rows)))
    d = mk("v7h")
    r = Rpc(a, d)
    try:
        r.prompt("/verify pinew-no-such-tool-xyz")        # typed by the user, so trusted: a command from .pi/verify.json would open a confirm dialog that this harness never answers
        w.set_script([step("echo changed > state.txt")])
        before = w.nlines()
        ev = r.prompt("change")
        rows = [x.get("body", x) for x in w.rows_since(before)]
    finally:
        r.close()
    nn = " ".join(notes(ev))
    ok("verify (with a UI): the same in the interface: a notice in Chinese that the check did not start (exit 127) and that it is not a code problem, nothing handed to the model (2 requests)",
       "验证没跑起来（exit 127" in nn and "这不是代码的问题，没有让模型去修" in nn and len(rows) == 2, (nn[:300], len(rows)))

    # a full test suite takes minutes: the check must look alive (PINEW_VERIFY_BEAT_MS shortens the beat for the tests; the real one is 10 s, and a stderr line once a minute without a UI)
    beat = {"PINEW_VERIFY_BEAT_MS": "100"}
    d = mk("v7i")
    jsonfile(d, "sleep 2; true")
    p, rows = w.pi(a, ["--verify"], prompt="change", steps=[step("echo changed > state.txt")], cwd=d, env=dict(trust, **beat))
    vl = vlines(p)
    beats = [x for x in vl if x.startswith("[verify] still running (")]
    ok("verify (print mode): a check that takes a while says so on stderr (`still running (N s): <command>`), then still ends with `passed`, and costs no extra request",
       len(beats) >= 2 and "sleep 2; true" in beats[0] and vl[-1] == "[verify] passed: sleep 2; true" and len(rows) == 2, (vl, len(rows)))
    d = mk("v7j")
    r = Rpc(a, d, env=beat)
    try:
        r.prompt("/verify sleep 2")
        w.set_script([step("echo changed > state.txt")])
        ev = r.prompt("change")
    finally:
        r.close()
    sts = statuses(ev, "pinew-verify")
    ok("verify (with a UI): the status line shows the elapsed time while the check runs (verify:运行中 0:01 ...) and goes back to verify:on afterwards",
       any(re.match(r"verify:运行中 0:0\d sleep 2", x) for x in sts) and sts[-1] == "verify:on", sts[-6:])

    d = mk("v8")
    r = Rpc(a, d)
    try:
        r.prompt("/verify echo hi")
        r.prompt("/verify save")
    finally:
        r.close()
    ok("verify: /verify save writes .pi/verify.json", (d / ".pi" / "verify.json").exists() and json.loads((d / ".pi" / "verify.json").read_text())["cmd"] == "echo hi")

    # `/verify run` is what the lesson (docs/LESSON.md) teaches first: try the check command by hand before trusting it to a task
    d = mk("v9")
    r = Rpc(a, d)
    try:
        before = w.nlines()
        r.prompt("/verify echo fine; true")
        ev_ok = r.prompt("/verify run")
        r.prompt("/verify echo broken-here; exit 3")
        ev_bad = r.prompt("/verify run")
        asked = len(w.rows_since(before))
    finally:
        r.close()
    ok("verify: /verify run runs the check once by hand: `验证通过：<command>` when it passes, `验证没过（exit N）` with the last output lines when it does not, and no model request is made",
       any(n.startswith("验证通过：echo fine; true") for n in notes(ev_ok))
       and any(n.startswith("验证没过（exit 3）") and "broken-here" in n for n in notes(ev_bad)) and asked == 0,
       (notes(ev_ok), notes(ev_bad), asked))


@check("herdr bridge")
def c_herdr_bridge(w):
    """extensions/herdr-blocked.ts (FACTS N59): inside a herdr pane, pi's ui_prompt_start / ui_prompt_end become herdr's `herdr:blocked` event
    (the only way herdr's own pi extension learns that pi is waiting for a person); anywhere else the file registers nothing. The listener here is a
    stand-in that records what arrives on pi.events; the real herdr extension has to be tried inside herdr (FACTS N59 says what was and was not)."""
    a = w.agent("herdr")
    w.pinew(a, "install")
    (a / "extensions").mkdir(exist_ok=True)
    (a / "extensions" / "herdr-listener.ts").write_text(
        'import { appendFileSync } from "node:fs";\n'
        "export default function (pi) {\n"
        '\tpi.events.on("herdr:blocked", (d) => appendFileSync(process.env.PINEW_TEST_EVENTS, JSON.stringify(d) + "\\n"));\n'
        "}\n")

    def answered(r, m, answer, timeout=60):
        """Send one prompt and answer every dialog the extensions open (select / confirm / input / editor). Returns the events until the message
        (or slash command) is done."""
        r._send({"type": "prompt", "message": m})
        slash, started, evs, deadline = m.startswith("/"), False, [], time.time() + timeout
        while time.time() < deadline:
            line = r.p.stdout.readline()
            if not line:
                break
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            evs.append(ev)
            t = ev.get("type")
            if t == "extension_ui_request" and ev.get("method") in ("select", "confirm", "input", "editor"):
                r.p.stdin.write(json.dumps(dict(answer(ev), type="extension_ui_response", id=ev["id"])) + "\n")
                r.p.stdin.flush()
            if t == "agent_start":
                started = True
            if (slash and t == "response") or (not slash and started and t == "agent_settled"):
                break
        return evs

    def blocked_events(f):
        return [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []

    def session(name, msgs, steps, answers, herdr=True, pane=True, prepare=None):
        d = w.dir / name
        d.mkdir()
        (d / "old").mkdir()
        (d / "old" / "f.txt").write_text("keep")
        (d / "old2").mkdir()
        (d / "old2" / "f.txt").write_text("keep")
        if prepare:
            prepare(d)
        evfile = w.dir / (name + "-events.jsonl")
        env = {"PINEW_TEST_EVENTS": str(evfile), "HERDR_ENV": "1" if herdr else "", "HERDR_PANE_ID": "w1:p1" if pane else ""}
        w.set_script(steps)
        it = iter(answers)
        r = Rpc(a, d, env=env)
        try:
            evs = []
            for m in msgs:
                evs += answered(r, m, lambda req: next(it, {"cancelled": True}))
        finally:
            r.close()
        return d, blocked_events(evfile), evs

    pair = lambda kind: [{"active": True, "label": "Input required (%s)" % kind}, {"active": False}]

    d, evs_b, evs = session("hb1", ["delete the old dir"], [step("rm -rf old")], [{"value": "Deny"}])
    ok("herdr bridge: in a herdr pane, the safety-gate menu sends blocked and clears it when you answer; the label holds the kind and no command text",
       evs_b == pair("select") and (d / "old" / "f.txt").exists(), "%s | %s" % (evs_b, [e.get("method") for e in evs if e.get("type") == "extension_ui_request"][:6]))

    d, evs_b, evs = session("hb2", ["delete the old dir"], [step("rm -rf old")], [{"cancelled": True}])
    ok("herdr bridge: a dialog you cancel (Esc) is cleared too, and the gate still refuses", evs_b == pair("select") and (d / "old" / "f.txt").exists(), evs_b)

    d, evs_b, evs = session("hb3", ["delete two dirs"], [step("rm -rf old"), step("rm -rf old2")], [{"value": "Allow once"}, {"value": "Deny"}])
    ok("herdr bridge: two dialogs in one run give two start/clear pairs in order (allow once really runs the command, deny keeps the other)",
       evs_b == pair("select") + pair("select") and not (d / "old").exists() and (d / "old2" / "f.txt").exists(), "%s | old exists %s, old2 exists %s" % (evs_b, (d / "old").exists(), (d / "old2").exists()))

    d, evs_b, evs = session("hb4", ["/verify on", "change a file"], [step("echo changed > state.txt")], [{"confirmed": False}],
                            prepare=lambda d: (d / ".pi").mkdir() or (d / ".pi" / "verify.json").write_text('{"cmd": "true"}'))
    ok("herdr bridge: a confirm dialog (verify asking to run a command from .pi/verify.json) is reported as the confirm kind", evs_b == pair("confirm"), "%s | notes %s" % (evs_b, notes(evs)[:3]))

    d, evs_b, evs = session("hb5", ["delete the old dir"], [step("rm -rf old")], [{"value": "Deny"}], herdr=False, pane=False)
    ok("herdr bridge: outside herdr (no HERDR_ENV) nothing is sent, and the gate still asks and refuses", evs_b == [] and (d / "old" / "f.txt").exists()
       and any(e.get("type") == "extension_ui_request" and e.get("method") == "select" for e in evs), evs_b)

    d, evs_b, evs = session("hb6", ["delete the old dir"], [step("rm -rf old")], [{"value": "Deny"}], herdr=True, pane=False)
    ok("herdr bridge: HERDR_ENV=1 without HERDR_PANE_ID (not a pane) sends nothing either", evs_b == [] and (d / "old" / "f.txt").exists(), evs_b)

    ver = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip().lstrip("v").split(".")
    if not ver or not ver[0].isdigit() or (int(ver[0]), int(ver[1]) if len(ver) > 1 and ver[1].isdigit() else 0) < (22, 6):
        ok("herdr bridge: unit checks skipped (node %s cannot strip TypeScript types; needs 22.6 or newer)" % ".".join(ver), True, ver)
        return
    harness = w.dir / "herdr-bridge-harness.mjs"
    harness.write_text("""
import bridge from %s;
const make = (env, throwing = false) => {
  for (const k of ["HERDR_ENV", "HERDR_PANE_ID"]) delete process.env[k];
  Object.assign(process.env, env);
  const handlers = {}, emitted = [];
  bridge({ on: (n, f) => { handlers[n] = f; }, events: { emit: (n, d) => { if (throwing) throw new Error("bus is broken"); emitted.push([n, d]); } } });
  return { handlers, emitted };
};
const out = {};
out.none = Object.keys(make({}).handlers);
out.env_only = Object.keys(make({ HERDR_ENV: "1" }).handlers);
out.pane_only = Object.keys(make({ HERDR_PANE_ID: "w1:p1" }).handlers);
out.env_zero = Object.keys(make({ HERDR_ENV: "0", HERDR_PANE_ID: "w1:p1" }).handlers);
let m = make({ HERDR_ENV: "1", HERDR_PANE_ID: "w1:p1" });
out.names = Object.keys(m.handlers).sort();
m.handlers.ui_prompt_end({ type: "ui_prompt_end", kind: "select" });
out.stray_end = m.emitted.length;
m.handlers.ui_prompt_start({ type: "ui_prompt_start", kind: "confirm", title: "rm -rf /secret --force" });
m.handlers.ui_prompt_end({ type: "ui_prompt_end", kind: "confirm", title: "rm -rf /secret --force" });
m.handlers.ui_prompt_end({ type: "ui_prompt_end", kind: "confirm" });
m.handlers.ui_prompt_start({ type: "ui_prompt_start" });
out.emitted = m.emitted;
let t = make({ HERDR_ENV: "1", HERDR_PANE_ID: "w1:p1" }, true);
try { t.handlers.ui_prompt_start({ kind: "select" }); t.handlers.ui_prompt_end({ kind: "select" }); out.throwing = "no exception"; } catch (e) { out.throwing = "threw " + e.message; }
console.log(JSON.stringify(out));
""" % json.dumps((REPO / "extensions" / "herdr-blocked.ts").as_uri()))
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(harness)], capture_output=True, text=True, timeout=120, cwd=str(w.dir))
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        o = {}
        ok("herdr bridge: the unit harness ran", False, (r.stdout + r.stderr)[-400:])
        return
    ok("herdr bridge (unit): it registers nothing unless HERDR_ENV is exactly 1 and HERDR_PANE_ID is set", o.get("none") == [] and o.get("env_only") == [] and o.get("pane_only") == [] and o.get("env_zero") == [], o)
    ok("herdr bridge (unit): inside a pane it listens to exactly ui_prompt_start and ui_prompt_end", o.get("names") == ["ui_prompt_end", "ui_prompt_start"], o.get("names"))
    em = o.get("emitted") or []
    ok("herdr bridge (unit): a stray end sends nothing; start -> {active: true, label with the kind only}; end -> {active: false}; the second end of one start is ignored; a start without a kind still labels",
       o.get("stray_end") == 0 and em == [["herdr:blocked", {"active": True, "label": "Input required (confirm)"}], ["herdr:blocked", {"active": False}],
                                          ["herdr:blocked", {"active": True, "label": "Input required (dialog)"}]], o)
    ok("herdr bridge (unit): the dialog title (it can hold a command line) never reaches the label", "rm -rf" not in json.dumps(em) and "secret" not in json.dumps(em), em)
    ok("herdr bridge (unit): a broken event bus never throws into the dialog", o.get("throwing") == "no exception", o.get("throwing"))


@check("notify")
def check_notify(w):
    """extensions/notify.ts: a Windows pop-up when a long run ends or a dialog waits. A fake `powershell.exe` on PATH records the script pi would run, so
    this checks when pi asks for a pop-up and what text it carries, not that Windows shows it (that needs the real machine)."""
    a = w.agent("notify")
    w.pinew(a, "install")
    stub = w.dir / "notify-bin"
    stub.mkdir()
    exe = stub / "powershell.exe"
    exe.write_text('#!/bin/sh\nfor a; do last=$a; done\nprintf \'%s\\n\' "$last" >> "$PINEW_TOASTS"\n'
                   'if [ -n "$PINEW_TOAST_FAIL" ]; then echo "boom: no notifier" >&2; exit 1; fi\nexit 0\n')
    exe.chmod(0o755)
    count = [0]

    def setup(**extra):
        count[0] += 1
        log = w.dir / ("toasts-%d.txt" % count[0])
        env = {"PATH": str(stub) + os.pathsep + os.environ["PATH"], "PINEW_TOASTS": str(log), "WSL_DISTRO_NAME": "pinew-test", "PI_NOTIFY": "",
               "PI_NOTIFY_MIN_SECONDS": "", "PI_NOTIFY_WAIT_SECONDS": "", "HERDR_ENV": ""}
        env.update(extra)
        return log, env

    def toasts(log, expect=0, patience=3.0):
        """The pop-ups asked for so far. powershell runs on its own, so wait a moment for the expected number (and a bit longer to see extra ones)."""
        end = time.time() + patience
        while time.time() < end and (not log.exists() or len(log.read_text().splitlines()) < expect):
            time.sleep(0.05)
        time.sleep(0.4)
        return log.read_text().splitlines() if log.exists() else []

    folder = w.dir / 'notify it\'s $HOME <a&b> \u2018x\u2019 "y"'      # the name goes into XML inside a PowerShell '...' string
    folder.mkdir()

    def texts(script):
        """The two lines Windows will show: take the XML literal out of the script as PowerShell reads it ('' is one quote), then parse it."""
        m = re.search(r"\$x\.LoadXml\('(.*)'\); \[Windows", script)
        try:
            dom = xml.dom.minidom.parseString(m.group(1).replace("''", "'"))
        except Exception as e:  # noqa: BLE001
            return ["not XML: %s" % e]
        return ["".join(c.data for c in t.childNodes) for t in dom.getElementsByTagName("text")]
    slow = [dict(step("true"), delay=1.3)]

    log, env = setup(PI_NOTIFY_MIN_SECONDS="1")
    p, rows = w.pi(a, prompt="SECRET-PROMPT-TEXT", steps=slow, cwd=folder, env=env)
    got = toasts(log, 1)
    ok("notify: a run longer than the threshold asks for one pop-up that says the task ended and how long it took (print mode)",
       p.returncode == 0 and len(got) == 1 and texts(got[0])[-1].startswith("任务结束（用时 ") and "CreateToastNotifier('pi')" in got[0], got or p.stderr[-300:])
    ok("notify: the pop-up is headed by the project folder's name (quote characters removed, <&> kept as text), and never carries the prompt",
       len(got) == 1 and texts(got[0])[0] == "notify its $HOME <a&b> x y" and "SECRET-PROMPT-TEXT" not in got[0], got and (texts(got[0]), got[0]))
    ok("notify: the script holds no double quote (the Windows command line would eat it) and the XML is loaded from a string, not built node by node",
       len(got) == 1 and '"' not in got[0] and "LoadXml(" in got[0] and "GetTemplateContent" not in got[0], got)

    home = w.dir / "notify-home-of-someone"
    home.mkdir()
    log, env = setup(PI_NOTIFY_MIN_SECONDS="1", HOME=str(home))
    w.pi(a, steps=slow, cwd=home, env=env)
    got = toasts(log, 1)
    ok("notify: in the home folder the heading is ~, not the folder's name (it is the user's name)", len(got) == 1 and texts(got[0])[0] == "~" and "someone" not in got[0], got)

    log, env = setup()
    w.pi(a, steps=slow, env=env)
    ok("notify: a run shorter than 60 s (the default) asks for nothing", toasts(log) == [], toasts(log))

    log, env = setup(PI_NOTIFY_MIN_SECONDS="0", PI_NOTIFY="0")
    w.pi(a, steps=slow, env=env)
    ok("notify: PI_NOTIFY=0 turns it off", toasts(log) == [], toasts(log))

    if "microsoft" not in platform.release().lower() and sys.platform.startswith("linux"):
        log, env = setup(PI_NOTIFY_MIN_SECONDS="0", WSL_DISTRO_NAME="")
        w.pi(a, steps=slow, env=env)
        ok("notify: plain Linux (no WSL) asks for nothing", toasts(log) == [], toasts(log))

    def rpc_run(env, msg, steps, answer_after=None, abort_on_tool=False, cwd=None):
        """One RPC prompt. Dialogs are denied after `answer_after` seconds; with abort_on_tool the run is aborted while its first tool is running."""
        w.set_script(steps)
        r = Rpc(a, cwd or w.cwd, env=env)
        evs, started, deadline = [], False, time.time() + 60
        try:
            r._send({"type": "prompt", "message": msg})
            while time.time() < deadline:
                line = r.p.stdout.readline()
                if not line:
                    break
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                evs.append(ev)
                t = ev.get("type")
                if t == "extension_ui_request" and ev.get("method") == "select":
                    time.sleep(answer_after or 0)
                    r.p.stdin.write(json.dumps({"type": "extension_ui_response", "id": ev["id"], "value": "Deny"}) + "\n")
                    r.p.stdin.flush()
                if t == "tool_execution_start" and abort_on_tool:
                    time.sleep(0.3)
                    r._send({"type": "abort"})
                if t == "agent_start":
                    started = True
                if (msg.startswith("/") and t == "response") or (started and t == "agent_settled"):
                    break
            time.sleep(0.6)
        finally:
            r.close()
        return evs

    victim = w.dir / "notify-victim"
    (victim / "old").mkdir(parents=True)
    log, env = setup(PI_NOTIFY_WAIT_SECONDS="0.3", PI_NOTIFY="1")     # every RPC case below says PI_NOTIFY=1: over RPC the default is off
    rpc_run(env, "delete the old dir", [step("rm -rf old")], answer_after=1.5, cwd=victim)
    got = toasts(log, 1)
    ok("notify: a dialog left open longer than the wait asks for one 'waiting for you' pop-up, without the command text",
       len(got) == 1 and texts(got[0])[-1] == "在等你确认" and "rm -rf" not in got[0], got)

    log, env = setup(PI_NOTIFY_WAIT_SECONDS="1", PI_NOTIFY="1")
    rpc_run(env, "delete the old dir", [step("rm -rf old"), dict(step("true"), delay=2.5)], cwd=victim)     # the run goes on well past the wait
    ok("notify: a dialog answered in time asks for nothing, even while the run goes on", toasts(log) == [], toasts(log))

    log, env = setup(PI_NOTIFY_MIN_SECONDS="0", PI_NOTIFY="1")
    rpc_run(env, "do something slow", [step("sleep 5")], abort_on_tool=True)
    ok("notify: a run you stop yourself (abort) asks for nothing", toasts(log) == [], toasts(log))

    b = w.agent("notify-err", extra_settings={"retry": {"enabled": False}})
    w.pinew(b, "install")
    log, env = setup(PI_NOTIFY_MIN_SECONDS="0")
    fail = lambda n: urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__fail?n=%d" % (w.port, n), method="POST"), timeout=5).read()
    w.set_script([])
    fail(-1)
    try:
        subprocess.run([PI, "-p", "hi", "--no-session"], cwd=str(w.cwd), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240,
                       env=dict(os.environ, PI_CODING_AGENT_DIR=str(b), PI_OFFLINE="1", **env))
    finally:
        fail(0)
    got = toasts(log, 1)
    ok("notify: a run that ends on a gateway error says it stopped on an error, not that the task ended", len(got) == 1 and texts(got[0])[-1].startswith("出错停下了（用时 "), got)

    log, env = setup(PI_NOTIFY="1")
    evs = rpc_run(env, "/notify test", [])
    got = toasts(log, 1)
    ok("notify: /notify test asks for one pop-up right away and says it was sent", len(got) == 1 and texts(got[0])[-1] == "这是一条测试提醒" and any("发出去了" in n for n in notes(evs)), (got, notes(evs)))

    log, env = setup(PINEW_TOAST_FAIL="1", PI_NOTIFY="1")
    evs = rpc_run(env, "/notify test", [])
    ok("notify: when powershell fails, /notify test shows its first error line", any("弹窗没发出去" in n and "boom: no notifier" in n for n in notes(evs)), notes(evs))

    log, env = setup(PI_NOTIFY_MIN_SECONDS="0", PI_NOTIFY="1")
    w.set_script(slow)
    r = Rpc(a, w.cwd, env=env)
    try:
        r.prompt("/notify off")
        r.prompt("go")
    finally:
        r.close()
    ok("notify: /notify off silences this session", toasts(log) == [], toasts(log))

    # RPC is how a graphical front end drives pi, and that front end sends its own notifications (Pincers does): ours stay quiet unless asked for
    log, env = setup(PI_NOTIFY_MIN_SECONDS="0", PI_NOTIFY_WAIT_SECONDS="0.3")        # PI_NOTIFY is "" here, which counts as unset
    rpc_run(env, "delete the old dir", [step("rm -rf old"), dict(step("true"), delay=1.3)], answer_after=1.5, cwd=victim)
    ok("notify: in RPC mode with PI_NOTIFY unset (or empty) nothing pops up, neither for a waiting dialog nor at the end of a long run", toasts(log) == [], toasts(log))

    log, env = setup(PI_NOTIFY_MIN_SECONDS="0")
    w.set_script(slow)
    r = Rpc(a, w.cwd, env=env)
    try:
        status = notes(r.prompt("/notify"))
        r.prompt("/notify test")
        tested = toasts(log, 1)
        r.prompt("/notify on")
        r.prompt("go")
        turned_on = toasts(log, 2)
    finally:
        r.close()
    ok("notify: in RPC mode /notify says it is off by default there, /notify test still sends, and /notify on turns the pop-ups on",
       any("关（RPC 模式下默认关" in n for n in status) and len(tested) == 1 and texts(tested[0])[-1] == "这是一条测试提醒"
       and len(turned_on) == 2 and texts(turned_on[1])[-1].startswith("任务结束（用时 "), (status, tested, turned_on))


@check("windows readiness")
def c_windows_readiness(w):
    """/verify on native Windows (extensions/lib/shell.ts): the same shell as pi's own bash tool (Git Bash), the command handed over the way pi does it, the whole process tree killed on a timeout.
    Windows itself cannot be run here, so the Windows branch runs on this machine with an injected platform and a fake shell config that points at this machine's bash."""
    ver = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip().lstrip("v").split(".")
    if not ver or not ver[0].isdigit() or (int(ver[0]), int(ver[1]) if len(ver) > 1 and ver[1].isdigit() else 0) < (22, 6):
        ok("windows readiness: skipped (node %s cannot strip TypeScript types; needs 22.6 or newer)" % ".".join(ver), True, ver)
        return
    url = (REPO / "extensions" / "lib" / "shell.ts").as_uri()
    runner = ': "${PI_BASH_COMMAND?missing}"; eval -- "unset PI_BASH_COMMAND; $PI_BASH_COMMAND"'   # the shape of pi's Windows runner, on this machine's bash
    harness = w.dir / "win-harness.mjs"
    harness.write_text("""
import { planShell, runCommand } from %(url)s;
const out = {};
const cfg = (transport, args) => () => ({ shell: "/bin/bash", args, commandTransport: transport });
const long = "echo start; " + "true; ".repeat(4000) + "echo end";
// planShell: pure
out.plan_linux = planShell("echo hi", "linux", () => { throw new Error("must not be asked"); });
out.plan_darwin = planShell("echo hi", "darwin");
out.plan_argv = planShell("echo hi", "win32", () => ({ shell: "C:\\\\Program Files\\\\Git\\\\bin\\\\bash.exe", args: ["-c"] }));
out.plan_env = planShell("echo hi", "win32", cfg("env", ["-c", "RUNNER"]));
out.plan_env_named = planShell("echo hi", "win32", cfg("env", ["-c", "RUNNER"]), "MY_CMD");
out.plan_stdin = planShell("echo hi", "win32", cfg("stdin", ["-s"]));
out.plan_throws = planShell("echo hi", "win32", () => { throw new Error("no bash"); });
out.plan_none = planShell("echo hi", "win32");
out.plan_empty = planShell("echo hi", "win32", () => ({ shell: "", args: [] }));
// runCommand: the Windows branch executed here
const run = (cmd, platform, resolveShell, extra = {}) => runCommand(cmd, process.cwd(), extra.timeout ?? 20, { platform, resolveShell, ...extra.o });
out.run_posix = await run("echo posix; exit 3", "linux");
out.run_argv = await run("echo via-argv", "win32", cfg("argv", ["-c"]));
out.run_legacy = await run("echo legacy-no-transport", "win32", () => ({ shell: "/bin/bash", args: ["-c"] }));
out.run_env = await run("printf 'a\\\\nb\\\\n'; echo \\"[${PI_BASH_COMMAND-unset}]\\"", "win32", cfg("env", ["-c", %(runner)s]));
out.run_env_long = await run(long, "win32", cfg("env", ["-c", %(runner)s]));
out.run_stdin = await run("echo from-stdin; exit 4", "win32", cfg("stdin", ["-s"]));
out.run_ansi = await run("printf '\\\\033[31mred\\\\033[0m'", "linux");
out.run_ci = await run("echo ci=$CI", "linux");
const t0 = Date.now();
const killed = [];
out.run_timeout_win = await run("sleep 30", "win32", cfg("argv", ["-c"]), { timeout: 1, o: { treeKill: (pid) => { killed.push(pid); process.kill(pid, "SIGKILL"); } } });
out.run_timeout_win_ms = Date.now() - t0;
out.run_timeout_win_killed = killed.length;
const t1 = Date.now();
out.run_timeout_posix = await run("sleep 30", "linux", undefined, { timeout: 1 });
out.run_timeout_posix_ms = Date.now() - t1;
out.run_no_shell = await run("echo hi", "win32", () => ({ shell: "/no/such/bash", args: ["-c"] }));
out.run_resolver_throws = await run("echo fallback-bash", "win32", () => { throw new Error("no bash"); });
console.log(JSON.stringify(out));
""" % {"url": json.dumps(url), "runner": json.dumps(runner)})
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(harness)], capture_output=True, text=True, timeout=120, cwd=str(w.dir))
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        o = {}
    ok("windows readiness: the harness ran (TypeScript file imported on this machine, every case answered)", r.returncode == 0 and len(o) == 24, (r.returncode, r.stderr[-400:], r.stdout[-200:]))
    if not o:
        return
    ok("windows readiness: Linux and macOS keep `sh -c <command>` and never ask for the Windows shell (the same call as before the change)",
       o["plan_linux"] == {"file": "sh", "args": ["-c", "echo hi"], "env": {}} and o["plan_darwin"] == {"file": "sh", "args": ["-c", "echo hi"], "env": {}}, (o["plan_linux"], o["plan_darwin"]))
    ok("windows readiness: on Windows the shell is whatever pi's getShellConfig() says, and the command goes the way pi says: appended to args (older pi, or argv), in an environment variable (default PI_BASH_COMMAND, or the name pi exports), or on stdin",
       o["plan_argv"]["file"].endswith("bash.exe") and o["plan_argv"]["args"] == ["-c", "echo hi"] and not o["plan_argv"]["env"]
       and o["plan_env"] == {"file": "/bin/bash", "args": ["-c", "RUNNER"], "env": {"PI_BASH_COMMAND": "echo hi"}} and o["plan_env_named"]["env"] == {"MY_CMD": "echo hi"}
       and o["plan_stdin"] == {"file": "/bin/bash", "args": ["-s"], "env": {}, "stdin": "echo hi"}, o)
    ok("windows readiness: if pi cannot say (it throws, is missing, or answers nonsense) Windows falls back to `bash -c`, never to `sh`",
       all(o[k] == {"file": "bash", "args": ["-c", "echo hi"], "env": {}} for k in ("plan_throws", "plan_none", "plan_empty")), [o["plan_throws"], o["plan_none"], o["plan_empty"]])
    ok("windows readiness: executed: the exit code and output come back the same on every route (posix sh, argv, legacy pi without a transport field, stdin), ANSI colours are stripped, CI=1 is set",
       o["run_posix"] == {"ok": False, "code": 3, "timedOut": False, "out": "posix"} and o["run_argv"]["out"] == "via-argv" and o["run_argv"]["ok"] and o["run_legacy"]["out"] == "legacy-no-transport"
       and o["run_stdin"] == {"ok": False, "code": 4, "timedOut": False, "out": "from-stdin"} and o["run_ansi"]["out"] == "red" and o["run_ci"]["out"] == "ci=1", o)
    ok("windows readiness: executed: with the environment-variable hand-over a multi-line command and a 24,000-character command arrive whole, and the variable is gone before the command runs (children do not inherit it)",
       o["run_env"]["ok"] and o["run_env"]["out"] == "a\nb\n[unset]" and o["run_env_long"]["ok"] and o["run_env_long"]["out"].splitlines() == ["start", "end"], (o["run_env"], o["run_env_long"]["out"][-80:]))
    ok("windows readiness: executed: on Windows a timeout kills the whole process tree (our own timer, not execFile's), the answer says timed out, and it comes back within about 2 s for a 1 s limit",
       o["run_timeout_win"]["timedOut"] and not o["run_timeout_win"]["ok"] and o["run_timeout_win_killed"] == 1 and o["run_timeout_win_ms"] < 4000, (o["run_timeout_win"], o["run_timeout_win_ms"], o["run_timeout_win_killed"]))
    ok("windows readiness: executed: the POSIX timeout is unchanged (execFile's own, back in about 1 s)", o["run_timeout_posix"]["timedOut"] and o["run_timeout_posix_ms"] < 4000, (o["run_timeout_posix"], o["run_timeout_posix_ms"]))
    ok("windows readiness: executed: a shell that cannot start says so (could not start the shell), and a resolver that throws still runs the command with bash",
       (not o["run_no_shell"]["ok"]) and "could not start the shell" in o["run_no_shell"]["out"] and o["run_resolver_throws"]["ok"] and o["run_resolver_throws"]["out"] == "fallback-bash", (o["run_no_shell"], o["run_resolver_throws"]))


@check("windows: gate and launchers")
def c_windows_gate(w):
    """The Windows forms of the same damage (safety-gate.ts; also inside pi's optional powershell tool) and the .cmd launchers. The parts that depend on
    process.platform (drive letters, /c/..., %TEMP%, case) run on a real Windows machine only: .github/workflows/windows.yml."""
    sys.path.insert(0, str(REPO / "tools"))
    import pinew
    ok("windows: a launcher is pq.cmd that hands over to pi.cmd next to it (no `call`, CRLF), and pq keeps its POSIX shape elsewhere",
       pinew.launcher_file("pq", windows=True) == "pq.cmd" and pinew.launcher_file("pq", windows=False) == "pq"
       and pinew.launcher_bytes("quick", "/x/bin", "/x/bin/pi.CMD", windows=True).endswith(b'\r\n@"%~dp0pi.cmd" --preset quick %*\r\n')
       and pinew.launcher_bytes("quick", windows=False).endswith(b'exec pi --preset quick "$@"\n'),
       (pinew.launcher_bytes("quick", "/x/bin", "/x/bin/pi.CMD", windows=True), pinew.launcher_bytes("quick", windows=False)))
    ver = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip().lstrip("v").split(".")
    if not ver or not ver[0].isdigit() or (int(ver[0]), int(ver[1]) if len(ver) > 1 and ver[1].isdigit() else 0) < (22, 6):
        ok("windows: gate cases skipped (node %s cannot strip TypeScript types; needs 22.6 or newer)" % ".".join(ver), True, ver)
        return
    deny = [("Remove-Item -Recurse -Force src", "rm-recursive"), ('powershell -NoProfile -Command "Remove-Item -Path .\\src -rec"', "rm-recursive"),
            ("ri -r docs", "rm-recursive"), ('cmd //c "rd /s /q build"', "rm-recursive"), ("rmdir //s //q out", "rm-recursive"), ("del /q /s *.obj", "rm-recursive"),
            ("rm -rf src", "rm-recursive"), ("rm -rf C:/Users/x/proj/src", "rm-recursive"),
            ("format D: /q", "disk"), ('cmd /c "format E:"', "disk"), ("echo list disk | diskpart", "disk"), ("Format-Volume -DriveLetter D", "disk"),
            ("taskkill //f //im node.exe", "kill-by-name"), ("taskkill /IM python.exe /F", "kill-by-name"), ("Stop-Process -Name chrome", "kill-by-name"),
            ("reg delete HKCU\\Software\\X /f", "registry"), ("Set-ItemProperty -Path HKCU:\\X -Name y -Value 1", "registry"),
            ("shutdown /s /t 0", "power"), ("Restart-Computer", "power"), ("cmd //c set", "env-dump"), ("Get-ChildItem env:", "env-dump"), ("gci env: | Sort-Object Name", "env-dump"),
            ("type C:\\Users\\u\\.ssh\\id_rsa", "read-secret"), ('cat "C:/Users/u/AppData/Roaming/GitHub CLI/hosts.yml"', "read-secret"),
            ("cat ~/.pi/agent/models.json", "read-secret"), ("cat .\\secrets.json", "read-secret"), ("Get-Content $env:USERPROFILE\\.aws\\credentials", "read-secret"),
            ("cat ./.ENV", "read-secret")]
    allow = ["rm -rf build dist", "rm file.txt", "rmdir emptydir", "del notes.txt", "Get-ChildItem -Recurse src", "printf 'format a: b\\n'", "reg query HKCU\\Software",
             "taskkill /PID 1234 /F", "Stop-Process -Id 1234", "set -euo pipefail", "ls environment/", "git reset --soft HEAD~1", "grep -rn 'process\\.env' src",
             'git commit -m "docs/handle the client.pem"']
    calls = [["powershell", {"command": "Remove-Item -Recurse -Force .\\src"}], ["powershell", {"command": "Get-ChildItem ."}],
             ["read", {"path": "C:\\Users\\u\\.ssh\\id_rsa"}], ["bash", {"command": "rd /s /q build"}]]
    harness = w.dir / "gate-harness.mjs"
    harness.write_text("""
import gate, { BASH_RULES, secretIn } from %(url)s;
const cases = %(cases)s;
const flag = (c) => BASH_RULES.find((r) => r.re.test(c) && !r.exempt?.(c))?.id ?? (secretIn(c, process.cwd()) ? "read-secret" : null);
const handlers = {};
gate({ on: (name, h) => { handlers[name] = h; } });
const calls = [];
for (const [toolName, input] of cases.calls) calls.push((await handlers.tool_call({ toolName, input }, { hasUI: false, cwd: process.cwd() })) ?? null);
console.log(JSON.stringify({ deny: cases.deny.map(([c]) => flag(c)), allow: cases.allow.map(flag), calls }));
""" % {"url": json.dumps((REPO / "extensions" / "safety-gate.ts").as_uri()), "cases": json.dumps({"deny": deny, "allow": allow, "calls": calls})})
    env = {k: v for k, v in os.environ.items() if k != "PI_SAFETY_GATE"}
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(harness)], capture_output=True, text=True, timeout=120, cwd=str(w.dir), env=env)
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        o = {}
    ok("windows: the gate harness ran", r.returncode == 0 and len(o) == 3, (r.returncode, r.stderr[-400:]))
    if not o:
        return
    missed = [(c, want, got) for (c, want), got in zip(deny, o["deny"]) if got != want]
    ok("windows: the Windows ways to delete, format, kill by name, edit the registry, power off, dump the environment or read a secret ask first (%d commands)" % len(deny), not missed, missed)
    refused = [(c, got) for c, got in zip(allow, o["allow"]) if got]
    ok("windows: the look-alikes stay free (%d commands)" % len(allow), not refused, refused)
    got = [(x or {}).get("reason", "") for x in o["calls"]]
    ok("windows: the powershell tool goes through the same rules as bash (and a harmless call passes)",
       "rm-recursive" in got[0] and o["calls"][1] is None and "read-secret" in got[2] and "rm-recursive" in got[3], o["calls"])


@check("installer: pi 1.6 settings compat")
def c_inst_compat(w):
    a = w.agent("i-compat")
    st = json.loads((a / "settings.json").read_text())
    st["notices"] = {"cacheMisses": True}
    (a / "settings.json").write_text(json.dumps(st))
    rc, out = w.pinew(a, "install")
    after = json.loads((a / "settings.json").read_text())
    ok("installer/compat: with pi >= 1.6.1's notices object present, the legacy showCacheMissNotices is not added back", rc == 0 and "showCacheMissNotices" not in after and after.get("notices") == {"cacheMisses": True}, out[-300:])
    rc, out = w.pinew(a, "status", "--json")
    ok("installer/compat: status calls it migrated", json.loads(out)["settings"].get("showCacheMissNotices") == "migrated", out[-200:])


@check("delegate")
def c_delegate(w):
    a = w.fresh()
    base = fp_of(w, a)
    on = fp_of(w, a, ["--delegate"])
    p, rows = w.pi(a, [])
    ok("delegate: off by default - the tool is registered but not in the tool table",
       "delegate" not in [t["name"] for t in rows[-1].get("tools", [])])
    # a separate "golden:" check, so that tools/upgrade-drill.py files a pi-side prompt change under version-bound, not under functional
    ok("golden: delegate off by default leaves the prefix byte-identical to the recorded golden request (a session without the extension)",
       bool(base) and base["sha256"] == json.loads(GOLDEN.read_text())["current"]["sha256"])
    if base and on:
        d = on["approx_tokens"] - base["approx_tokens"]
        print("      info: --delegate adds %+d tokens/request (mock estimate, 4 chars per token)" % d)
        ok("delegate: switched on it costs at most about 140 tokens per request (ROADMAP v1.5 aimed at 42-95; the JSON schema boilerplate is the floor)", "delegate" in on["tools"] and 0 < d <= 140, "%+d" % d)
    p, rows = w.pi(a, ["--preset", "quick", "--delegate"])
    ok("delegate: `--preset quick --delegate` keeps the tool (a preset must not switch a switched-on tool off)", "delegate" in [t["name"] for t in rows[-1].get("tools", [])] if rows else False)

    d = w.dir / "dl1"
    d.mkdir()
    (d / "notes.txt").write_text("first line of the notes\nsecond line\n")
    task = "HELPER-TASK: read notes.txt and report its first line"
    ask = "use the helper to read notes.txt"
    steps = [[{"tool": "delegate", "arguments": {"task": task}, "when_last_user_contains": "use the helper"},
              {"tool": "read", "arguments": {"path": "notes.txt"}, "when_last_user_contains": "HELPER-TASK"}]]
    p, rows = w.pi(a, ["--delegate"], prompt=ask, steps=steps, final="HELPER SAYS DONE", cwd=d)
    ok("delegate: one helper run = 4 requests (main, helper x2, main); the helper has the 4 read-only tools only and loads no AGENTS.md",
       len(rows) == 4 and sorted(t["name"] for t in rows[1].get("tools", [])) == ["find", "grep", "ls", "read"] and "Finish with a short report" not in sysblob(rows[1]) and "Finish with a short report" in sysblob(rows[0]),
       "%d requests; helper tools %s" % (len(rows), [t["name"] for t in rows[1].get("tools", [])] if len(rows) > 1 else None))
    res = json.dumps(rows[-1]["messages"], ensure_ascii=False) if rows else ""
    ok("delegate: the main model gets the helper's answer plus the list of files it read (and is told to read them instead of delegating again)",
       "HELPER SAYS DONE" in res and "files the helper read: notes.txt" in res and "read them yourself instead of delegating again" in res, res[-400:])

    w.set_script(steps, final="HELPER SAYS DONE")
    before = w.nlines()
    r = Rpc(a, d, args=["--delegate"])
    try:
        evs = r.prompt(ask)
        stats = r.request("get_session_stats")
        ev2 = r.prompt("/delegate")
    finally:
        r.close()
    main = [e["message"]["usage"] for e in evs if e.get("type") == "message_end" and (e.get("message") or {}).get("role") == "assistant" and e["message"].get("usage")]
    main_tokens = sum(u["input"] + u["output"] + u["cacheRead"] + u["cacheWrite"] for u in main)
    st = (stats or {}).get("tokens", {})
    stats_tokens = (st.get("input") or 0) + (st.get("output") or 0) + (st.get("cacheRead") or 0) + (st.get("cacheWrite") or 0)
    ok("delegate: the helper's tokens and cost are counted by pi (get_session_stats > the main session's own usage) - FACTS F4",
       len(main) == 2 and stats_tokens > main_tokens + 500 and (stats or {}).get("cost", 0) > sum(u["cost"]["total"] for u in main), "stats %s tokens vs main %s" % (stats_tokens, main_tokens))
    ok("delegate: /delegate shows on/off, runs and cost", any("开" in n and "本会话已跑 1 次" in n for n in notes(ev2)), notes(ev2))
    ok("delegate: the status bar carries the helper total", any("助手 1 次" in s for s in statuses(evs, "pinew-delegate")), statuses(evs, "pinew-delegate"))

    p, rows = w.pi(a, ["--delegate"], prompt=ask, steps=steps, final="Z" * 120, cwd=d, env={"PINEW_DELEGATE_CAP": "50"})
    txt = json.dumps(rows[-1]["messages"], ensure_ascii=False) if rows else ""
    ok("delegate: a reply above the cap is cut and the cut is announced (50 of 120 characters)", "reply truncated: 50 of 120 characters" in txt and "Z" * 50 in txt and "Z" * 51 not in txt, txt[-300:])

    two = [[{"tool": "delegate", "arguments": {"task": task}, "when_last_user_contains": "use the helper"},
            {"tool": "read", "arguments": {"path": "notes.txt"}, "when_last_user_contains": "HELPER-TASK"}],
           [{"tool": "delegate", "arguments": {"task": "HELPER-TASK second"}, "when_first_user_contains": "use the helper"}]]
    p, rows = w.pi(a, ["--delegate"], prompt=ask, steps=two, final="OK", cwd=d, env={"PINEW_DELEGATE_MAX": "1"})
    ok("delegate: the run limit is enforced without starting another helper (5 requests, the second call gets 'limit reached')",
       len(rows) == 5 and "limit reached: 1 helper runs" in json.dumps(rows[-1]["messages"]), "%d requests" % len(rows))

    slow = [[{"tool": "delegate", "arguments": {"task": task}, "when_last_user_contains": "use the helper"},
             {"tool": "read", "arguments": {"path": "notes.txt"}, "when_last_user_contains": "HELPER-TASK", "delay": 8}]]
    t0 = time.time()
    p, rows = w.pi(a, ["--delegate"], prompt=ask, steps=slow, final="OK", cwd=d, env={"PINEW_DELEGATE_TIMEOUT_SEC": "1"})
    ok("delegate: a helper that hangs is killed at the timeout and the main model is told (not left waiting)", "timed out after 1s" in json.dumps(rows[-1]["messages"]) and time.time() - t0 < 60, "%.0f s" % (time.time() - t0))

    reqs = w.rpc_requests(a, ["/delegate on", "hi", "/delegate off", "hi again"])
    if len(reqs) >= 2:
        t1, t2 = [x["name"] for x in reqs[0].get("tools", [])], [x["name"] for x in reqs[1].get("tools", [])]
        ok("delegate: /delegate on / off switches the tool in the middle of a session", "delegate" in t1 and "delegate" not in t2, "%s | %s" % (t1, t2))
    else:
        ok("delegate: the RPC toggle session made 2 requests", False, len(reqs))


@check("acceptance")
def c_acceptance(w):
    home = w.dir / "acc-home"
    (home / ".pi" / "agent").mkdir(parents=True)
    (home / ".pi" / "agent" / "settings.json").write_text(json.dumps({"defaultProvider": "magpie", "defaultModel": "minimax-code/MiniMax-M3.1-Flash"}))
    # PI_CODING_AGENT_DIR is pinned too: when a sandbox exports it (dev/env.sh does), acceptance.py would read that agent dir instead of the
    # fake HOME and the check would pass or fail depending on the machine it runs on.
    r = subprocess.run([sys.executable, str(REPO / "tools" / "acceptance.py"), "--dry-run"], capture_output=True, text=True,
                       env=dict(os.environ, HOME=str(home), PI_CODING_AGENT_DIR=str(home / ".pi" / "agent")), timeout=60)
    env = dict(os.environ, HOME=str(home), PI_CODING_AGENT_DIR=str(home / ".pi" / "agent"))
    # the dev tasks THIS machine can run: the arena leaves out the ones that need a program it does not have (make, node ...), so the plan has 2 batches per usable task
    # (16 with every tool installed, 14 without make); the count and the two tasks named below come from the same selection acceptance.py uses
    sys.path.insert(0, str(REPO / "bench" / "arena"))
    import arena_core
    devt = arena_core.select_tasks(str(REPO / "bench" / "arena"), "dev", say=lambda m: None)
    t1, t2, nb = devt[0], devt[1], 2 * len(devt)
    ok("acceptance: --dry-run prints the interleaved plan (2 batches per usable dev task, ABBA, model from settings.json, pinew overlay, summary, pack) and writes nothing",
       r.returncode == 0 and all(x in r.stdout for x in ("interleaved", "acc2-%s-base" % t1, "acc2-%s-pinew" % t1, "--tasks %s" % t1, "--pi-model minimax-code/MiniMax-M3.1-Flash", "--pi-config",
                                                         "acceptance-summary.py", "arena.py pack"))
       and r.stdout.index("acc2-%s-pinew --tasks %s" % (t2, t2)) < r.stdout.index("acc2-%s-base --tasks %s" % (t2, t2))        # the order flips on every second task
       and r.stdout.count("arena.py suite --label") == nb and not (home / ".cache").exists(), (nb, r.stdout[-300:] + r.stderr[-200:]))
    r2 = subprocess.run([sys.executable, str(REPO / "tools" / "acceptance.py"), "--dry-run", "--sequential"], capture_output=True, text=True, env=env, timeout=60)
    ok("acceptance: --sequential keeps the first design (acc-base1, acc-pinew, acc-base2, --resume only when a batch dir exists)",
       r2.returncode == 0 and all(x in r2.stdout for x in ("acc-base1", "acc-pinew", "acc-base2", "72 pi runs")) and not (home / ".cache").exists(), r2.stdout[-300:])
    r3 = subprocess.run([sys.executable, str(REPO / "tools" / "acceptance.py"), "--dry-run", "--tag", "acc3", "--flip"], capture_output=True, text=True, env=env, timeout=60)
    r4 = subprocess.run([sys.executable, str(REPO / "tools" / "acceptance.py"), "--dry-run", "--sequential", "--flip"], capture_output=True, text=True, env=env, timeout=60)
    ok("acceptance: --tag acc3 --flip is the second round (new labels, the opposite order on every task, 2 batches per usable dev task), and --flip refuses --sequential",
       r3.returncode == 0 and "acc2-" not in r3.stdout and r3.stdout.count("arena.py suite --label acc3-") == nb and "flipped order" in r3.stdout
       and r3.stdout.index("acc3-%s-pinew --tasks %s" % (t1, t1)) < r3.stdout.index("acc3-%s-base --tasks %s" % (t1, t1))          # round 1 went base first on the first task
       and r3.stdout.index("acc3-%s-base --tasks %s" % (t2, t2)) < r3.stdout.index("acc3-%s-pinew --tasks %s" % (t2, t2))          # and pinew first on the second
       and r4.returncode == 2 and not (home / ".cache").exists(), r3.stdout[-300:] + r4.stdout[-200:])
    cand = w.dir / "cand"
    subprocess.run([sys.executable, str(REPO / "tools" / "arena-candidate.py"), str(cand)], capture_output=True, text=True)
    st = json.loads((cand / "settings.json").read_text())
    ok("acceptance: the candidate overlay loads this repo as a package by path and carries pinew's AGENTS.md and owned settings",
       st["packages"] == [str(REPO)] and st.get("defaultThinkingLevel") == "max" and (cand / "AGENTS.md").read_bytes() == (REPO / "config" / "AGENTS.md").read_bytes(), st)
    prices = json.loads((REPO / "bench" / "arena" / "prices.json").read_text())["models"]
    mm = next((v for v in prices.values() if "minimax-m3.1-flash" in [m.lower() for m in v.get("match", [])]), {})
    ok("acceptance: the arena price table knows MiniMax-M3.1-Flash (0.15 in / 0.6 out / 0.015 cache read, FACTS M5)", (mm.get("input"), mm.get("output"), mm.get("cache_read")) == (0.15, 0.6, 0.015), mm)

    # the targeted replication (docs/ACCEPTANCE.md section 3, second supplement)
    r5 = subprocess.run([sys.executable, str(REPO / "tools" / "acceptance.py"), "--dry-run", "--tag", "rep1", "--tasks", "p05", "--pairs", "16"], capture_output=True, text=True, env=env, timeout=60)
    bad = [subprocess.run([sys.executable, str(REPO / "tools" / "acceptance.py"), "--dry-run"] + a, capture_output=True, text=True, env=env, timeout=60).returncode
           for a in (["--pairs", "4"], ["--tasks", "p05"], ["--tasks", "p05", "--pairs", "4", "--sequential"], ["--tasks", "p05", "--pairs", "4", "--flip"], ["--tasks", "p99", "--pairs", "4"])]
    at = lambda x: r5.stdout.index("--label " + x + " ")
    ok("acceptance: --tag rep1 --tasks p05 --pairs 16 plans 32 one-repetition batches, the order flips on every pair, prints the rule and writes nothing; the wrong combinations are refused",
       r5.returncode == 0 and r5.stdout.count("arena.py suite --label") == 32 and r5.stdout.count("--reps 1") == 32 and "targeted replication" in r5.stdout
       and at("rep1-p05-01-base") < at("rep1-p05-01-pinew") and at("rep1-p05-02-pinew") < at("rep1-p05-02-base") and at("rep1-p05-03-base") < at("rep1-p05-03-pinew")
       and "4 more spirals" in r5.stdout and "40000 or more output tokens" in r5.stdout and "can no longer reach" in r5.stdout and "15-minute timeout" in r5.stdout
       and not (home / ".cache").exists() and bad == [2, 2, 2, 2, 2],
       r5.stdout[:600] + r5.stderr[-200:] + str(bad))
    import importlib.util
    spec = importlib.util.spec_from_file_location("pinew_acceptance", str(REPO / "tools" / "acceptance.py"))
    acc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(acc)
    D = acc.pair_decision
    cases = [("three spirals of pinew are not enough to stop", D([(0, 1)] * 3, 16), (None, 0, 3)),
             ("the fourth one stops it", D([(0, 1)] * 4, 16), ("confirmed", 0, 4)),
             ("a spiral of plain pi in between delays the stop by one", D([(1, 1)] + [(0, 1)] * 4, 16), ("confirmed", 1, 5)),
             ("last pair: 3 more and 4 in all is confirmed", D([(0, 0)] * 12 + [(0, 1)] * 3 + [(1, 1)], 16), ("confirmed", 1, 4)),
             ("last pair: 1 more is not confirmed", D([(0, 0)] * 13 + [(0, 1)] * 2 + [(1, 0)], 16), ("not confirmed", 1, 2)),
             ("last pair: 3 more but only 3 in all is not confirmed", D([(0, 0)] * 13 + [(0, 1)] * 3, 16), ("not confirmed", 0, 3)),
             ("the early stop does not apply to the last pair, the final rule does", D([(0, 0)] * 12 + [(0, 1)] * 4, 16), ("confirmed", 0, 4)),
             ("nothing yet and pairs left: go on", D([(0, 0)] * 5, 16), (None, 0, 0))]
    ok("acceptance: the replication rule decides as written (stop at +4, at the end +3 and 4 in all)", all(got == want for _, got, want in cases), [(n, got, want) for n, got, want in cases if got != want])
    spiral = [acc.is_spiral(x) for x in ({"tokens": {"output": 39999}}, {"tokens": {"output": 40000}}, {"timed_out": True, "tokens": {"output": 10}}, {})]
    fake_arena = w.dir / "fake-arena"
    for lab, lines in (("rep1-p05-01-base", [{"run_id": "001_pi_p05_r1", "attempt": 1, "tokens": {"output": 1200}, "series": [[1, 0, 0, 1, 1]]}]),
                       ("rep1-p05-01-pinew", [{"run_id": "001_pi_p05_r1", "attempt": 1, "tokens": None, "series": []},         # a gateway failure, then the retry
                                              {"run_id": "001_pi_p05_r1", "attempt": 2, "tokens": {"output": 85000}, "series": [[1, 0, 0, 1, 1]]}])):
        (fake_arena / "runs" / lab).mkdir(parents=True)
        (fake_arena / "runs" / lab / "results.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    old_arena, acc.ARENA = acc.ARENA, fake_arena
    try:
        fp = acc.finished_pairs(acc.pair_batches(["p05"], 2, "rep1"))               # pair 2 has no runs at all
    finally:
        acc.ARENA = old_arena
    ok("acceptance: a spiral is 40,000 output tokens or a timeout; a pair counts only when both arms have a usable run, the newest attempt wins",
       spiral == [False, True, True, False] and fp == [(False, True)], "%s %s" % (spiral, fp))
    # the numbers that docs/ACCEPTANCE.md quotes come from the same rule: exact enumeration of all outcomes of 7 pairs agrees with rule_odds, and the 16-pair numbers are the quoted ones
    import itertools

    def brute(n, pp, pq):
        tot = 0.0
        for seq in itertools.product(((0, 0), (0, 1), (1, 0), (1, 1)), repeat=n):
            wgt = 1.0
            for b, p in seq:
                wgt *= (pp if b else 1 - pp) * (pq if p else 1 - pq)
            if D(list(seq), n)[0] == "confirmed":
                tot += wgt
        return tot
    same = all(abs(brute(7, pp, pq) - acc.rule_odds(7, pp, pq)[0]) < 1e-9 for pp, pq in ((.1, .1), (.08, .33), (.2, .6), (.3, .3)))
    sz, pw = acc.rule_odds(16, .10, .10), acc.rule_odds(16, .08, .33)
    pw5 = acc.rule_odds(16, .08, .50)
    pw_full = acc.rule_odds(16, .08, .33, futility=False)
    same_conf = all(abs(acc.rule_odds(16, pp, pq)[0] - acc.rule_odds(16, pp, pq, futility=False)[0]) < 1e-12 for pp, pq in ((.05, .05), (.08, .33), (.08, .5), (.08, .7), (.2, .2), (.3, .6)))
    ok("acceptance: rule_odds (exact) agrees with the rule itself, and gives the numbers quoted in ACCEPTANCE.md: 4.1 % false alarm at 10 % / 10 %, 73 % detection at 8 % / 33 %, 97 % at 8 % / 50 %; "
       "the best-case stop never changes the chance of \"confirmed\" and shortens the run (12.5 pairs started at 8 % / 33 % instead of 12.7, 9.2 instead of 9.3 at 8 % / 50 %)",
       same and same_conf and round(sz[0], 3) == 0.041 and round(pw[0], 2) == 0.73 and round(pw5[0], 2) == 0.97
       and round(pw[1], 1) == 12.5 and round(pw5[1], 1) == 9.2 and round(pw_full[1], 1) == 12.7,
       "%s %s %s %s" % (sz, pw, pw5, pw_full))

    def prefix_cases(max_pairs):
        """The best-case stop, tried on every case there is: for every number of pairs n <= max_pairs, every prefix of the run order the tool uses (pair 1: plain pi first, pair 2: pinew
        first, ...) and every way the runs of that prefix can have gone, replication_verdict must be true for ALL continuations ("not confirmed": none of them ends "confirmed";
        "confirmed": all do), and it may say "go on" only when some continuation still ends "confirmed".  Returns (cases, the first wrong ones)."""
        total, wrong = 0, []
        for n in range(1, max_pairs + 1):
            order = [(k, arm) for k in range(n) for arm in ((0, 1) if k % 2 == 0 else (1, 0))]          # arm 0 = plain pi, 1 = pinew
            runs, ends = 2 * n, {}
            for full in itertools.product((0, 1), repeat=2 * n):
                pairs = [[None, None] for _ in range(n)]
                for (k, arm), x in zip(order, full):
                    pairs[k][arm] = x
                ends[full] = D([tuple(p) for p in pairs], n)[0] == "confirmed"
            for m in range(runs + 1):
                for pre in itertools.product((0, 1), repeat=m):
                    outcomes = [ends[pre + rest] for rest in itertools.product((0, 1), repeat=runs - m)]
                    known = {}
                    for (k, arm), x in zip(order[:m], pre):
                        known.setdefault(k, [None, None])[arm] = x
                    whole = [tuple(known[k]) for k in sorted(known) if None not in known[k]]
                    sb = sum(x for (k, arm), x in zip(order[:m], pre) if arm == 0)
                    sp = sum(x for (k, arm), x in zip(order[:m], pre) if arm == 1)
                    v = acc.replication_verdict(whole, sb, sp, sum(1 for (k, arm) in order[:m] if arm == 1), n, n)
                    good = (not any(outcomes)) if v == "not confirmed" else all(outcomes) if v == "confirmed" else any(outcomes)
                    total += 1
                    if not good and len(wrong) < 3:
                        wrong.append((n, pre, v, any(outcomes), all(outcomes)))
        return total, wrong
    n_cases, wrong_cases = prefix_cases(6)
    real8 = [(1, 0), (1, 0), (1, 0), (1, 1), (1, 1), (1, 1), (0, 0), (1, 0)]            # 2026-12-06: pairs 1-8 (plain pi, pinew): plain pi spiraled in 7 of them, pinew in 3
    ok("acceptance: the best-case stop never changes the answer: all %s cases (every prefix of every run order up to 6 pairs, every way the runs went) agree with the rule run to the end; "
       "the real state of 2026-12-06 (plain pi 7 spirals in 9 runs, pinew 3 in 8, 8 pinew runs to come) can still confirm, and two more pinew runs without a spiral cannot" % "{:,}".format(n_cases),
       not wrong_cases and n_cases > 10000 and acc.can_still_confirm(7, 3, 8) and acc.can_still_confirm(7, 3, 7) and not acc.can_still_confirm(7, 3, 6)
       and acc.replication_verdict(real8, 7, 3, 8, 16, 16) is None
       and acc.replication_verdict(real8 + [(0, 0)], 7, 3, 9, 16, 16) is None                    # pinew 09 without a spiral: the extreme path is still open (all 7 others would have to spiral)
       and acc.replication_verdict(real8 + [(0, 0)], 7, 3, 10, 16, 16) == "not confirmed",       # pinew 10 without a spiral as well: closed
       "%s %s" % (n_cases, wrong_cases))

    # the whole replication loop with a scripted arena (no pi, no gateway): it stops by the rule, hands the right labels on, and a restart does not run more
    import contextlib
    import io

    def replicate(n_pairs, spirals, root, fail_at=None):
        """Run acceptance.main() for --pairs n_pairs; spirals(pair_no, arm) -> bool says which scripted run goes into a spiral.  fail_at: a label whose suite call fails
        (exit 1, no result), like an interruption.  A suite call for a label that already has a result leaves it alone, like --resume.  Returns (exit code, arena calls, text)."""
        (root / "configs").mkdir(parents=True, exist_ok=True)
        (root / "configs" / "setup.json").write_text(json.dumps({"pi": {"model": "minimax-code/MiniMax-M3.1-Flash"}}))
        (root / "configs" / ".acceptance-selftest-ok").write_text("ok " + acc.arena_code_sha() + "\n")       # the selftest has passed on this (empty) arena
        calls = []

        def fake_arena(*a, capture=False):
            calls.append(list(a))
            if a[0] == "suite":
                label = a[a.index("--label") + 1]
                (root / "runs" / label).mkdir(parents=True, exist_ok=True)
                if label == fail_at:
                    return 1, ""
                no, arm = int(label.split("-")[2]), label.split("-")[3]
                res = root / "runs" / label / "results.jsonl"
                if not res.exists():
                    row = {"run_id": "001_pi_p05_r1", "attempt": 1, "tokens": {"output": 85000 if spirals(no, arm) else 3000}, "series": [[1, 0, 0, 1, 1]]}
                    res.write_text(json.dumps(row) + "\n")
            return 0, ("wrote /tmp/arena-results-X.txt\n" if a[0] == "pack" else "")
        saved = (acc.ARENA, acc.arena, acc.dev_tasks, acc.pi_choice, acc.subprocess.run, acc.shutil.which, acc.sys.argv)
        acc.ARENA, acc.arena, acc.dev_tasks, acc.pi_choice = root, fake_arena, (lambda: ["p05"]), (lambda args: ("magpie", "minimax-code/MiniMax-M3.1-Flash"))
        acc.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a[0], 0, "", "")
        acc.shutil.which = lambda n: "/usr/bin/" + n if n in ("claude", "pi") else None
        acc.sys.argv = ["acceptance.py", "--tag", "rep1", "--tasks", "p05", "--pairs", str(n_pairs)]
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = acc.main()
        finally:
            acc.ARENA, acc.arena, acc.dev_tasks, acc.pi_choice, acc.subprocess.run, acc.shutil.which, acc.sys.argv = saved
        return rc, calls, out.getvalue()
    suite_labels = lambda calls: [c[c.index("--label") + 1] for c in calls if c[0] == "suite"]
    root1 = w.dir / "fake-arena-run1"
    rc1, calls1, txt1 = replicate(16, lambda no, arm: arm == "pinew", root1)                 # pinew spirals every time: stops after the 4th pair
    suites1 = suite_labels(calls1)
    reported = next(c for c in calls1 if c[0] == "report")
    rc1b, calls1b, txt1b = replicate(16, lambda no, arm: arm == "pinew", root1)              # the same command again: nothing beyond pair 4 is run
    suites1b = suite_labels(calls1b)
    ok("acceptance: the replication stops after the 4th pair when pinew spirals every time (8 batches), reports exactly those labels, and a restart runs nothing new",
       rc1 == 0 and len(suites1) == 8 and suites1[-1] == "rep1-p05-04-base" and reported.count("--label") == 8
       and "复测跑了 8 个运行（普通 pi 4 个、pinew 4 个）" in txt1 and "pinew 4 次，普通 pi 0 次" in txt1 and "：confirmed" in txt1
       and rc1b == 0 and suites1b == suites1 and all("--resume" in c for c in calls1b if c[0] == "suite"),
       "%s %s\n%s" % (rc1, suites1, txt1[-500:]))
    rc2, calls2, txt2 = replicate(6, lambda no, arm: False, w.dir / "fake-arena-run2")         # nobody spirals: after the 3rd pair even 3 more pinew spirals could not make 4 in all
    suites2 = suite_labels(calls2)
    ok("acceptance: when nobody spirals the replication stops as soon as \"confirmed\" is out of reach (6 pairs planned: after the 3rd pair, 6 batches) and says why",
       rc2 == 0 and len(suites2) == 6 and suites2[-1] == "rep1-p05-03-pinew" and "复测跑了 6 个运行（普通 pi 3 个、pinew 3 个）" in txt2 and "pinew 0 次，普通 pi 0 次" in txt2
       and "：not confirmed（还有 3 个 pinew 运行没跑" in txt2 and "the rule has decided (not confirmed)" in txt2, "%s %s\n%s" % (rc2, suites2, txt2[-500:]))
    rc3, calls3, txt3 = replicate(6, lambda no, arm: (arm == "pinew" and no in (2, 3, 5, 6)) or (arm == "base" and no == 3), w.dir / "fake-arena-run3")
    ok("acceptance: the replication, at the end of the last pair, confirms with 3 more spirals and 4 in all (pinew 4, plain pi 1)",
       rc3 == 0 and "复测跑了 12 个运行" in txt3 and "pinew 4 次，普通 pi 1 次" in txt3 and "：confirmed" in txt3, txt3[-300:])
    rc3b, calls3b, txt3b = replicate(6, lambda no, arm: (arm == "pinew" and no in (2, 3, 5, 6)) or (arm == "base" and no in (3, 6)), w.dir / "fake-arena-run3b")
    ok("acceptance: while \"confirmed\" is still possible every run is made: the very last run (plain pi, pair 6) spirals, 4 - 2 = 2 is not enough, \"not confirmed\" after all 12 batches",
       rc3b == 0 and len(suite_labels(calls3b)) == 12 and "复测跑了 12 个运行" in txt3b and "pinew 4 次，普通 pi 2 次" in txt3b and "：not confirmed。" in txt3b, txt3b[-300:])
    # the real thing of 2026-12-06: plain pi spiraled in 7 of its first 9 runs, pinew in 3 of its first 8; the command was interrupted at 09-pinew and is started again
    real_plain = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1, 7: 0, 8: 1, 9: 0}
    real_pinew = {4: 1, 5: 1, 6: 1}                                                           # pinew 09 and 10 and all later ones: no spiral
    again = lambda no, arm: bool((real_plain if arm == "base" else real_pinew).get(no, 0))
    root4 = w.dir / "fake-arena-run4"
    rc4a, calls4a, txt4a = replicate(16, again, root4, fail_at="rep1-p05-09-pinew")
    rc4b, calls4b, txt4b = replicate(16, again, root4)
    suites4a, suites4b = suite_labels(calls4a), suite_labels(calls4b)
    sc4b = [c for c in calls4b if c[0] == "suite"]
    ok("acceptance: the replication interrupted at the 17th run (pinew 09) and started again continues: re-enters the 17 finished batches with --resume, runs pinew 09 and pinew 10, and stops before plain pi 10 "
       "(7 spirals of 9 vs 3 of 10: two pinew runs without a spiral close the extreme path to \"confirmed\")",
       rc4a == 1 and suites4a.count("rep1-p05-09-pinew") == 3 and "NOT FINISHED: batch rep1-p05-09-pinew" in txt4a and not any(x[0] == "report" for x in calls4a)
       and rc4b == 0 and len(suites4b) == 19 and suites4b[-1] == "rep1-p05-10-pinew" and all("--resume" in c for c in sc4b[:18]) and "--resume" not in sc4b[18]
       and "复测跑了 19 个运行（普通 pi 9 个、pinew 10 个）" in txt4b and "pinew 3 次，普通 pi 7 次" in txt4b and "：not confirmed（还有 6 个 pinew 运行没跑" in txt4b
       and not (root4 / "runs" / "rep1-p05-10-base").exists(), "%s %s\n%s" % (rc4a, rc4b, txt4b[-600:]))
    # the real replication of 2026-12-06 (FACTS N27), read from the stored rows with the rule's own functions: all 16 pairs, plain pi 11 spirals, pinew 6, D = -5
    import gzip
    real_rows = [json.loads(x) for x in gzip.open(str(REPO / "docs" / "evidence" / "acceptance-20261206-replication" / "results.jsonl.gz"), "rt", encoding="utf-8")]
    by_label = {}
    for x in real_rows:
        by_label.setdefault(x["label"], []).append(x)
    real_bl = []
    for i in range(1, 17):
        two = [{"label": "rep1-p05-%02d-base" % i, "pinew": False}, {"label": "rep1-p05-%02d-pinew" % i, "pinew": True}]
        real_bl += two if (i - 1) % 2 == 0 else two[::-1]                                     # the real order: even pairs (0-based) plain pi first
    old_rows = acc.batch_rows
    acc.batch_rows = lambda label: by_label.get(label, [])
    try:
        real_pairs = acc.finished_pairs(real_bl)
        real_tally = acc.spiral_tally(real_bl)
        real_status = acc.replication_status(real_bl, real_bl, 16)
        real_decision = acc.pair_decision(real_pairs, 16)
    finally:
        acc.batch_rows = old_rows
    ok("acceptance: the stored real replication (FACTS N27: 16 pairs, pi 1.5.0) reads back as plain pi 11 spirals, pinew 6, \"not confirmed\" (D = -5, the rule of ACCEPTANCE section 3, supplement 2)",
       len(real_rows) == 32 and len(real_pairs) == 16 and real_tally == (16, 11, 16, 6) and real_decision == ("not confirmed", 11, 6)
       and real_status == ("not confirmed", 11, 6, 16, 16), "%s %s %s %s" % (len(real_rows), len(real_pairs), real_tally, real_decision))


@check("acceptance summary")
def c_acc_summary(w):
    tool = str(REPO / "tools" / "acceptance-summary.py")
    ev = REPO / "docs" / "evidence" / "acceptance-20261202-seq" / "results.jsonl.gz"
    r = subprocess.run([sys.executable, "-I", tool, "--rows", str(ev)], capture_output=True, text=True, timeout=120)
    ok("acceptance-summary: the first real acceptance (FACTS N1: 72 runs, pi 1.5.0, MiniMax-M3.1-Flash) reads back as 24/24 vs 47/48, cost ratio 1.10, verdict 再看看",
       r.returncode == 0 and "pinew 24/24 通过，普通 pi 47/48" in r.stdout and "综合：再看看" in r.stdout and re.search(r"cost \(USD\)\s+1\.1\d", r.stdout) is not None
       and "设计成本：每次请求的前缀大了约 321 个 token" in r.stdout, r.stdout[-400:] + r.stderr[-200:])

    def fake(label, arm, task, rep, cost, wall, model="fake/model"):
        series = [[2000 + 400 * i, 1600 + 400 * i if i else 0, 0, 400 if i else 2000, 100] for i in range(6)]
        return {"label": label, "run_id": "%03d_pi_%s_r%d" % (rep, task, rep), "seq": rep, "attempt": 1, "task": task, "rep": rep, "agent_version": "9.9.9", "model": model,
                "thinking_level": "low", "started_at": "2026-12-04T00:%02d:00Z" % rep, "pass": True, "wall_s": wall, "llm_s": wall * 0.9, "cost_usd": cost,
                "startup_s": 0.9 if arm == "pinew" else 0.5, "tool_s": 0.5,
                "tokens": {"input": 2400, "cache_read": 8000, "output": 600, "prompt_total": 12000}, "cache_hit_rate": 0.8,
                "first_req": {"prompt_total": 2000 + (320 if arm == "pinew" else 0), "cache_read": 0, "hit_rate": 0.0}, "series": series, "cliffs": [], "lost_tokens": 0,
                "variant": {"pi_overlay_sha": "abc123" if arm == "pinew" else None}}

    def gen_rows(tag, factor, model="fake/model"):
        out = []
        for arm in ("base", "pinew"):
            for task, c0 in (("p01", 0.002), ("p02", 0.006), ("p03", 0.012)):
                label = "%s-%s-%s" % (tag, task, arm)
                for rep, jit in ((1, 0.92), (2, 1.0), (3, 1.08)):
                    out.append(fake(label, arm, task, rep, c0 * jit * (factor if arm == "pinew" else 1.0), 30 * jit * (factor if arm == "pinew" else 1.0), model))
        return out

    def runs_dir(name, factor):
        d = w.dir / name
        for row in gen_rows("acc2", factor):
            (d / row["label"]).mkdir(parents=True, exist_ok=True)
            with open(d / row["label"] / "results.jsonl", "a") as f:
                f.write(json.dumps(row) + "\n")
        return d

    def pack_file(name, rows):
        """A file shaped like the .txt `arena.py pack` writes: a data section per label."""
        p = w.dir / name
        with open(p, "w") as f:
            f.write("arena day1 results\n####\n# DATA (json lines)\n####\n")
            for label in sorted({r["label"] for r in rows}):
                f.write("=" * 20 + "\n== data: run label %s results.jsonl\n" % label + "=" * 20 + "\n")
                for r in rows:
                    if r["label"] == label:
                        f.write(json.dumps(r) + "\n")
                f.write("\n")
        return str(p)
    good = subprocess.run([sys.executable, "-I", tool, "--runs-dir", str(runs_dir("acc-good", 1.0))], capture_output=True, text=True, timeout=60)
    ok("acceptance-summary: identical arms (interleaved acc2-* labels found by default) -> 综合：通过, exit 0", good.returncode == 0 and "综合：通过" in good.stdout, good.stdout[-300:] + good.stderr[-200:])
    bad = subprocess.run([sys.executable, "-I", tool, "--runs-dir", str(runs_dir("acc-bad", 2.0))], capture_output=True, text=True, timeout=60)
    ok("acceptance-summary: a pinew twice as expensive and slow -> 综合：不通过 naming cost and wall, exit 1",
       bad.returncode == 1 and "综合：不通过（变差：cost" in bad.stdout and "wall" in bad.stdout.split("综合：不通过")[1], bad.stdout[-300:] + bad.stderr[-200:])
    none = subprocess.run([sys.executable, "-I", tool, "--runs-dir", str(w.dir / "no-such-dir")], capture_output=True, text=True, timeout=60)
    ok("acceptance-summary: with nothing to read it says so and exits 2", none.returncode == 2 and "no acc2-* labels" in none.stdout, none.stdout[-200:])
    ev2 = REPO / "docs" / "evidence" / "acceptance-20261204-interleaved" / "results.jsonl.gz"
    r2 = subprocess.run([sys.executable, "-I", tool, "--rows", str(ev2)], capture_output=True, text=True, timeout=120)
    ok("acceptance-summary: the second real acceptance (FACTS N12: 48 interleaved runs, pi 1.5.0, minimax-code/MiniMax-M3.1-Flash) reads back as 22/24 vs 19/24, cost 1.02, only wall unsure",
       r2.returncode == 0 and "pinew 22/24 通过，普通 pi 19/24" in r2.stdout and "综合：再看看（判不了：wall）" in r2.stdout and re.search(r"cost \(USD\)\s+1\.0\d", r2.stdout) is not None
       and "(+0.43 s)" in r2.stdout and "drift check" not in r2.stdout and "timed-out runs: base p05 r3" in r2.stdout and "model minimax-code/MiniMax-M3.1-Flash" in r2.stdout,
       r2.stdout[-700:] + r2.stderr[-200:])
    # one interleaved round: a single plain-pi batch per task, so there is no range to lie inside of -> no drift check (it used to print
    # "below both" for one number); the local overhead and the robustness table are printed for reading
    ok("acceptance-summary: one interleaved round prints no drift check, but the local overhead (start-up +0.40 s) and the robustness table",
       "drift check" not in good.stdout and "plain pi 0.50 s | pinew 0.90 s   (+0.40 s)" in good.stdout and "leaving one task out" in good.stdout and "== verdict ==" in good.stdout,
       good.stdout[-900:])
    # two rounds pooled (--pack A B): the tasks now have two plain-pi batches each, so the drift check is back; mixed models are flagged
    pa = pack_file("round2.txt", gen_rows("acc2", 1.0))
    pb = pack_file("round3.txt", gen_rows("acc3", 1.0))
    pc = pack_file("round3-other.txt", gen_rows("acc3", 1.0, model="fake/other"))
    both = subprocess.run([sys.executable, "-I", tool, "--pack", pa, pb], capture_output=True, text=True, timeout=60)
    mixed = subprocess.run([sys.executable, "-I", tool, "--pack", pa, pc], capture_output=True, text=True, timeout=60)
    ok("acceptance-summary: --pack A B pools two rounds (36 runs, 12 batches), brings the drift check back and still says 通过 for identical arms",
       both.returncode == 0 and "36 runs (18 plain pi, 18 pinew), 3 tasks, 12 batches" in both.stdout and "drift check" in both.stdout and "综合：通过" in both.stdout
       and "WARNING" not in both.stdout, both.stdout[:400] + both.stderr[-200:])
    ok("acceptance-summary: rows of two different models are flagged (a different model id is a different route on the gateway)",
       mixed.returncode == 0 and "WARNING: more than one model" in mixed.stdout, mixed.stdout[:500] + mixed.stderr[-200:])
    # FACTS N19: a request that the budget guard cut off has no usage numbers; the arena's cliff finder reads its all-zero entry as a lost cache
    ev3 = REPO / "docs" / "evidence" / "acceptance-20261205-flipped" / "results.jsonl.gz"
    r3 = subprocess.run([sys.executable, "-I", tool, "--rows", str(ev3)], capture_output=True, text=True, timeout=120)
    ok("acceptance-summary: the third real acceptance (FACTS N19: the flipped round, 48 runs, pi 1.5.0) reads back as 23/24 vs 23/24, prompt worse, and no cache cliffs (the cut-off last requests are no cliffs)",
       r3.returncode == 1 and "pinew 23/24 通过，普通 pi 23/24" in r3.stdout and "综合：不通过（变差：prompt）" in r3.stdout
       and re.search(r"pinew\s+24\s+377\s+0 \(\s*0%\)", r3.stdout) is not None and "timed-out runs:" not in r3.stdout, r3.stdout[-900:] + r3.stderr[-200:])
    r4 = subprocess.run([sys.executable, "-I", tool, "--rows", str(ev2), str(ev3)], capture_output=True, text=True, timeout=120)
    ok("acceptance-summary: --rows A B pools the two real interleaved rounds (96 runs, 32 batches) -> 45/48 vs 42/48, 再看看 with five metrics unsure, one real cliff run",
       r4.returncode == 0 and "96 runs (48 plain pi, 48 pinew), 8 tasks, 32 batches" in r4.stdout and "pinew 45/48 通过，普通 pi 42/48" in r4.stdout
       and "综合：再看看（判不了：cost, out, prompt, rest, wall）" in r4.stdout and re.search(r"pinew\s+48\s+671\s+1 \(\s*2%\)", r4.stdout) is not None,
       r4.stdout[-900:] + r4.stderr[-200:])
    cut = gen_rows("acc2", 1.0)
    for row in cut:
        if row["variant"]["pi_overlay_sha"] and row["task"] == "p03" and row["rep"] == 1:
            row["series"][-1] = [0, 0, 0, 0, 0]
            row["usage_missing"] = True
            row["cliffs"] = [{"call": 6, "lost": 4000, "prev_prompt": 4000, "cache_read": 0}]
            row["lost_tokens"] = 4000
        if row["variant"]["pi_overlay_sha"] and row["task"] == "p02" and row["rep"] == 1:
            row["cliffs"] = [{"call": 4, "lost": 3500, "prev_prompt": 3600, "cache_read": 100}]          # a real one, with usage numbers
            row["lost_tokens"] = 3500
    cutf = w.dir / "cut-rows.jsonl"
    cutf.write_text("\n".join(json.dumps(x) for x in cut) + "\n")
    rc = subprocess.run([sys.executable, "-I", tool, "--rows", str(cutf)], capture_output=True, text=True, timeout=60)
    ok("acceptance-summary: a cut-off last request (no usage numbers) is not counted as a cliff or as a request, a real cliff still is",
       re.search(r"pinew\s+9\s+53\s+1 \(\s*11%\)", rc.stdout) is not None and re.search(r"base\s+9\s+54\s+0 \(\s*0%\)", rc.stdout) is not None,
       rc.stdout[-700:] + rc.stderr[-200:])
    # FACTS N30: the decode speed of each arm; a warning when the arms were not served at a similar speed
    ev5 = REPO / "docs" / "evidence" / "acceptance-20261206-replication" / "results.jsonl.gz"
    speeds = {}
    for name, path in (("seq", ev), ("inter", ev2), ("flip", ev3), ("rep", ev5)):
        speeds[name] = subprocess.run([sys.executable, "-I", tool, "--rows", str(path)], capture_output=True, text=True, timeout=120).stdout
    ok("acceptance-summary: decode speed per arm on the four real rounds (131 vs 83, 140 vs 107, 133 vs 139, 45 vs 109 tokens/s); a warning only where the arms differ by 1.5x or more "
       "(the sequential round: plain pi 1.6x faster; the replication: pinew 2.4x faster)",
       "plain pi 131 (n=40, 53-213) | pinew 83 (n=21, 39-136)" in speeds["seq"] and "plain pi decoded 1.6x faster" in speeds["seq"]
       and "plain pi 140 (n=20, 58-182) | pinew 107 (n=21, 69-175)" in speeds["inter"] and "served at different speeds" not in speeds["inter"]
       and "plain pi 133 (n=21, 44-196) | pinew 139 (n=21, 60-201)" in speeds["flip"] and "served at different speeds" not in speeds["flip"]
       and "plain pi 45 (n=16, 28-61) | pinew 109 (n=15, 58-130)" in speeds["rep"] and "pinew decoded 2.4x faster" in speeds["rep"],
       {k: [ln for ln in v.splitlines() if "tokens per LLM second" in ln or "served at" in ln] for k, v in speeds.items()})
    slow = gen_rows("acc2", 1.0)
    for row in slow:                                                                          # 5,000 output tokens per run; plain pi takes three times as long per token
        row["tokens"]["output"] = 5000
        row["llm_s"] = 5000 / (40.0 if not row["variant"]["pi_overlay_sha"] else 120.0)
    slowf = w.dir / "slow-rows.jsonl"
    slowf.write_text("\n".join(json.dumps(x) for x in slow) + "\n")
    rs = subprocess.run([sys.executable, "-I", tool, "--rows", str(slowf)], capture_output=True, text=True, timeout=60)
    ok("acceptance-summary: arms served at 40 and 120 tokens/s print the decode-speed block with the warning (pinew 3.0x faster) and the verdict is still read from the ratios",
       "plain pi 40 (n=9, 40-40) | pinew 120 (n=9, 120-120)" in rs.stdout and "pinew decoded 3.0x faster" in rs.stdout and "== verdict ==" in rs.stdout
       and "decode speed per arm" not in good.stdout, rs.stdout[-900:] + rs.stderr[-200:])
    # FACTS N31: what ran -- the payload fingerprint, the system prompt layout and the size of the first request, and a warning when pooled rows disagree
    def with_info(rows, mutate=None):
        out = []
        for row in rows:
            row = json.loads(json.dumps(row))
            pin = bool(row["variant"]["pi_overlay_sha"])
            if pin:
                row["variant"]["payload_sha"] = "aaaaaaaaaaaa"
                row["variant"]["payload_parts"] = {"extensions": "e1e1e1e1e1e1", "config": "c1c1c1c1c1c1", "prompts": "p1p1p1p1p1p1", "skills": "s1s1s1s1s1s1"}
            row["system_sections"] = {"preamble": 126, "tools": 274, "rules": 589, "docs": 1212, "cwd": 26}
            if pin:
                row["system_sections"]["project_context"] = 1482
            row["first_user_chars"] = 207
            if mutate:
                mutate(row, pin)
            out.append(row)
        return out

    def summary_of(name, rows):
        f = w.dir / name
        f.write_text("\n".join(json.dumps(x) for x in rows) + "\n")
        return subprocess.run([sys.executable, "-I", tool, "--rows", str(f)], capture_output=True, text=True, timeout=60).stdout
    base_rows = gen_rows("acc2", 1.0)
    clean = summary_of("what-ran-clean.jsonl", with_info(base_rows))
    ok("acceptance-summary: rows that carry the payload fingerprint and the system prompt layout print them, and nothing warns when everything agrees",
       "== what ran: payload, system prompt, first request" in clean
       and "payload fingerprint of the pinew rows: aaaaaaaaaaaa (config c1c1c1c1c1c1, extensions e1e1e1e1e1e1, prompts p1p1p1p1p1p1, skills s1s1s1s1s1s1) in 9 of 9 rows" in clean
       and "system prompt, plain pi (characters per section, 9 rows): cwd 26 / docs 1,212 / preamble 126 / rules 589 / tools 274" in clean
       and "system prompt, pinew (characters per section, 9 rows): cwd 26 / docs 1,212 / preamble 126 / project_context 1,482 / rules 589 / tools 274" in clean
       and "pinew minus plain pi, characters: project_context +1482" in clean and "WARNING" not in clean, clean[-1200:])

    def second_payload(row, pin):
        if pin and row["task"] == "p03":
            row["variant"]["payload_sha"] = "bbbbbbbbbbbb"
            row["variant"]["payload_parts"]["extensions"] = "e2e2e2e2e2e2"
    two = summary_of("what-ran-two.jsonl", with_info(base_rows, second_payload))
    ok("acceptance-summary: pinew rows with two different payload fingerprints are flagged, with the batches and the folder that differs (the pooled ratios would mix two payloads)",
       "WARNING: the pinew rows carry 2 different payload fingerprints" in two and "aaaaaaaaaaaa: 6 rows" in two and "bbbbbbbbbbbb: 3 rows, batches acc2-p03-pinew" in two
       and "folders that differ: extensions" in two, two[-1400:])

    def other_layout(row, pin):
        if pin and row["task"] == "p02":
            row["system_sections"]["rules"] = 600
    lay = summary_of("what-ran-layout.jsonl", with_info(base_rows, other_layout))
    ok("acceptance-summary: one arm showing two system prompt layouts is flagged with both", "WARNING: the pinew rows show 2 different system prompt layouts" in lay
       and "rules 600" in lay and "rules 589" in lay, lay[-1400:])

    def moved_first(row, pin):
        if pin and row["task"] == "p02" and row["rep"] == 3:
            row["first_req"]["prompt_total"] += 67
    mv = summary_of("what-ran-first.jsonl", with_info(base_rows, moved_first))
    ok("acceptance-summary: a first request that is 67 tokens larger in some runs is flagged (2,320 x2 / 2,387 x1), and says the section sizes agree, so it is not the system prompt text",
       "WARNING: the first request of pinew on p02 is not the same size every time: 2,320 x2 / 2,387 x1 tokens" in mv and "section sizes agree, so it is not the system prompt text" in mv
       and "of plain pi on p02" not in mv, mv[-1400:])

    def asked_differently(row, pin):
        if pin:
            row["first_user_chars"] = 300
    ask = summary_of("what-ran-asked.jsonl", with_info(base_rows, asked_differently))
    ok("acceptance-summary: arms that were asked things of different lengths are flagged", "WARNING: the first user message has different lengths in the two arms (plain pi 207, pinew 300 characters)" in ask, ask[-800:])
    old = summary_of("what-ran-old.jsonl", base_rows)
    ok("acceptance-summary: rows from before v2.0.1 (no fingerprint, no layout) say so instead of guessing", "payload fingerprint: not recorded in these rows" in old and "system prompt, plain pi (characters" not in old and "system prompt, pinew (characters" not in old, old[-800:])
    pooled = subprocess.run([sys.executable, "-I", tool, "--rows", str(ev2), str(ev3), str(ev5)], capture_output=True, text=True, timeout=180).stdout
    ok("acceptance-summary: the real pi 1.5.0 rounds pooled show what the first request did in them: pinew on p05 was 2,056 tokens in two rounds and 2,123 in the replication (FACTS N31), "
       "and no fingerprint was stored then",
       "payload fingerprint: not recorded in these rows" in pooled and "WARNING: the first request of pinew on p05 is not the same size every time: 2,056 x6 / 2,123 x16 tokens" in pooled,
       [ln for ln in pooled.splitlines() if "first request of" in ln])

    # FACTS N39: the shape of the first request's cache read (A = a multiple of 64 tokens, B = not), per arm; a warning only when the arms differ by half or more
    ev6 = REPO / "docs" / "evidence" / "acceptance-20261209-pi180-acc4" / "results.jsonl.gz"
    acc4 = subprocess.run([sys.executable, "-I", tool, "--rows", str(ev6)], capture_output=True, text=True, timeout=120)
    ok("acceptance-summary: the cache shape of the first request on the five real rounds (A/B per arm: 35/13 vs 21/3, 21/3 vs 15/9, 21/3 vs 18/6, 16/0 vs 0/16, 18/6 vs 23/1); "
       "the warning fires only in the replication (plain pi all A and slow, pinew all B and fast: FACTS N30, N39)",
       "plain pi A 35 / B 13 | pinew A 21 / B 3" in speeds["seq"] and "plain pi A 21 / B 3 | pinew A 15 / B 9" in speeds["inter"]
       and "plain pi A 21 / B 3 | pinew A 18 / B 6" in speeds["flip"] and "plain pi A 16 / B 0 | pinew A 0 / B 16" in speeds["rep"]
       and "plain pi A 18 / B 6 | pinew A 23 / B 1" in acc4.stdout
       and "WARNING: the arms were served in different cache shapes (B in 0% of the plain pi runs, 100% of the pinew runs)" in speeds["rep"]
       and all("different cache shapes" not in x for x in (speeds["seq"], speeds["inter"], speeds["flip"], acc4.stdout)),
       [ln for ln in (speeds["rep"] + acc4.stdout).splitlines() if "cache read of the first request" in ln or "cache shapes" in ln])

    def shaped(rows, b_pinew, b_base=0):
        """The first request of the first `b_base` plain pi runs and of the first `b_pinew` pinew runs reads a token-exact cache (B); every other one a multiple of 64 (A)."""
        out, seen = [], {"base": 0, "pinew": 0}
        for row in rows:
            row = json.loads(json.dumps(row))
            arm = "pinew" if row["variant"]["pi_overlay_sha"] else "base"
            seen[arm] += 1
            row["first_req"]["cache_read"] = row["first_req"]["prompt_total"] - 1 if seen[arm] <= (b_pinew if arm == "pinew" else b_base) else 1536
            out.append(row)
        return out
    sh = {n: summary_of("shape-%d.jsonl" % n, shaped(base_rows, n)) for n in (9, 5, 4, 3)}
    ok("acceptance-summary: nine pinew runs against nine plain pi runs: all B against all A is warned about, 5 of 9 (56 points) too, 4 of 9 (44 points) and 3 of 9 are not",
       "plain pi A 9 / B 0 | pinew A 0 / B 9" in sh[9] and "WARNING: the arms were served in different cache shapes (B in 0% of the plain pi runs, 100% of the pinew runs)" in sh[9]
       and "plain pi A 9 / B 0 | pinew A 4 / B 5" in sh[5] and "(B in 0% of the plain pi runs, 56% of the pinew runs)" in sh[5]
       and "plain pi A 9 / B 0 | pinew A 5 / B 4" in sh[4] and "different cache shapes" not in sh[4]
       and "plain pi A 9 / B 0 | pinew A 6 / B 3" in sh[3] and "different cache shapes" not in sh[3],
       {n: [ln for ln in x.splitlines() if "cache read of the first request" in ln or "cache shapes" in ln] for n, x in sh.items()})

    def moved_with_shape(row, pin):
        if pin and row["task"] == "p02" and row["rep"] == 3:
            row["first_req"]["prompt_total"] += 67
            row["first_req"]["cache_read"] = row["first_req"]["prompt_total"] - 1
    mvs = summary_of("what-ran-first-shape.jsonl", with_info(base_rows, moved_with_shape))
    ok("acceptance-summary: the first-request size warning says which cache shape each size had (here the 67-token step came with a token-exact cache read, shape B, as in FACTS N39)",
       "2,320 x2 / 2,387 x1 tokens" in mvs and "Cache shape of those first requests (FACTS N39): 2,320 A x2, 2,387 B x1." in mvs, [ln for ln in mvs.splitlines() if "first request of" in ln])

    # FACTS N38: a run that sat still.  New rows carry `stall` (what was open when the events stopped); old rows only have the idle stretch
    def sat_still(rows):
        out = []
        for row in rows:
            row = json.loads(json.dumps(row))
            pin = bool(row["variant"]["pi_overlay_sha"])
            key = (row["task"], pin, row["rep"])
            if key == ("p02", True, 2):        # timed out, no event for 816 s, a bash call that never ended
                row["pass"] = False
                row.update(timed_out=True, wall_s=870.0, startup_s=1.0, llm_s=52.4, tool_s=0.5, last_event_s=54.2, timeout_s=900, wall_mono_s=900.1,
                           stall={"silent_s": 815.8, "last_event_s": 54.2, "open_tools": [{"tool": "bash", "arg": "sleep 1000 && echo done", "t": 53.2}], "llm_open": False,
                                  "llm_open_since": None, "updates_after": 0,
                                  "events": [[50.1, "message_start", "assistant"], [53.0, "message_end", "assistant:toolUse"], [53.2, "tool_execution_start", "bash"]]})
            elif key == ("p03", False, 3):     # timed out while still streaming: a runaway, not a stall
                row.update(timed_out=True, wall_s=900.0, startup_s=0.5, llm_s=880.0, tool_s=3.0, last_event_s=898.5, timeout_s=900, wall_mono_s=900.0,
                           stall={"silent_s": 1.5, "last_event_s": 898.5, "open_tools": [], "llm_open": True, "llm_open_since": 880.0, "updates_after": 40,
                                  "events": [[880.0, "message_start", "assistant"]]})
            elif key == ("p01", True, 1):      # ended by itself after 75 s of silence: the model's answer never finished
                row.update(wall_s=140.0, startup_s=1.0, llm_s=130.0, tool_s=1.0, last_event_s=65.0, timeout_s=900, wall_mono_s=140.0,
                           stall={"silent_s": 75.0, "last_event_s": 65.0, "open_tools": [], "llm_open": True, "llm_open_since": 20.0, "updates_after": 12,
                                  "events": [[20.0, "message_start", "assistant"]]})
            elif key == ("p01", False, 2):     # a live run: events up to the end, no record
                row.update(last_event_s=row["wall_s"] - 0.4, timeout_s=900, wall_mono_s=row["wall_s"], stall=None)
            elif key == ("p03", True, 1):      # an old row (no event times) with a long idle stretch, not timed out
                row.update(wall_s=430.0, startup_s=1.0, llm_s=20.0, tool_s=5.0)
            elif key == ("p02", False, 1):     # an old row that timed out with a shorter idle stretch (the plain p05 runs of the earlier rounds: 36-153 s)
                row.update(timed_out=True, wall_s=900.0, startup_s=0.5, llm_s=700.0, tool_s=46.5)
            out.append(row)
        return out
    stall_txt = summary_of("stall-rows.jsonl", sat_still(base_rows))
    blk = stall_txt.split("== stalls:")[1].split("== verdict ==")[0].split("\n", 1)[1] if "== stalls:" in stall_txt else ""
    tol = [ln for ln in stall_txt.splitlines() if ln.startswith("timed-out runs:")]
    ok("acceptance-summary: a run that sat still gets a stalls block (silence, the tool call that never ended, the last events), one that ended by itself after the silence says so, "
       "a model answer that never finished says so, and an old row with a long idle stretch is called 'probably' a stall",
       "== stalls: runs that sat still, no event for 60 s or more before the end (for reading, not judged) ==" in stall_txt
       and "pinew p02 r2 (acc2-p02-pinew), timed out at 870 s: no event for 816 s after the one at 54 s" in blk
       and "never ended: bash `sleep 1000 && echo done` (started at 53 s)" in blk
       and "last events: 50.1 message_start(assistant), 53.0 message_end(assistant:toolUse), 53.2 tool_execution_start(bash)" in blk
       and "pinew p01 r1 (acc2-p01-pinew), ended by itself at 140 s: no event for 75 s after the one at 65 s" in blk
       and "never ended: an answer of the model (open since 20 s, 12 streaming deltas arrived after the last listed event)" in blk
       and "pinew p03 r1 (acc2-p03-pinew), ended by itself at 430 s: this row keeps no event times (written before v2.0.3), but 404 s of the run were neither start-up, model nor tools; "
           "probably a stall, and what it waited for was not recorded" in blk, stall_txt[-2600:])
    ok("acceptance-summary: a run that timed out while still streaming is a runaway, not a stall (not in the block, and the timed-out line says so); an old timed-out row with 153 s idle gets no guess; "
       "a live run and the other rows are not listed",
       len(tol) == 1 and "pinew p02 r2 (870 s, stalled: no event for the last 816 s)" in tol[0] and "base p03 r3 (900 s, still sending events at the limit)" in tol[0]
       and "base p02 r1 (900 s)" in tol[0] and "base p03 r3" not in blk and "base p02 r1" not in blk and "base p01 r2" not in blk and blk.count("no event for") == 2,
       tol)
    unrecorded = [{k: v for k, v in row.items() if k not in ("stall", "last_event_s", "timeout_s", "wall_mono_s")} for row in sat_still(base_rows)]
    old_txt = summary_of("stall-rows-old.jsonl", unrecorded)
    ratios = lambda t: t.split("== pinew / plain pi: geometric-mean ratio")[1].split("== cache health ==")[0]
    ok("acceptance-summary: a round without a stalled run prints no stalls block; the stall record changes no ratio and no verdict (the same rows without it give the same table and the same verdict)",
       all("== stalls" not in x for x in (good.stdout, clean, speeds["seq"], speeds["inter"], speeds["flip"], speeds["rep"]))
       and ratios(stall_txt) == ratios(old_txt) and stall_txt.split("== verdict ==")[1] == old_txt.split("== verdict ==")[1] and "综合：" in old_txt.split("== verdict ==")[1],
       stall_txt.split("== verdict ==")[1][-400:])
    ok("acceptance-summary: the real acc4 round (pi 1.8.0, FACTS N38: one pinew run idled for 816 s, written before v2.0.3) is told as a probable stall, and the verdict stays 再看看（判不了：prompt）",
       acc4.returncode == 0 and "timed-out runs: pinew p02 r2 (870 s, probably stalled: 816 s idle)" in acc4.stdout and "== stalls: runs that sat still" in acc4.stdout
       and "pinew p02 r2 (acc4-p02-pinew), timed out at 870 s: this row keeps no event times (written before v2.0.3), but 816 s of the run were neither start-up, model nor tools" in acc4.stdout
       and "综合：再看看（判不了：prompt）" in acc4.stdout, acc4.stdout[-1500:])


def _load_module(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@check("payload fingerprint")
def c_payload(w):
    sys.path.insert(0, str(REPO / "bench" / "arena"))
    try:
        import arena_core as core
        import arena_parse
    finally:
        sys.path.pop(0)
    acc = _load_module("pinew_acceptance_fp", REPO / "tools" / "acceptance.py")
    cand = _load_module("pinew_arena_candidate", REPO / "tools" / "arena-candidate.py")
    ok("payload fingerprint: acceptance.py and arena-candidate.py name the same folders (extensions, config, prompts, skills: what git diff calls the payload)",
       acc.PAYLOAD_DIRS == cand.PAYLOAD_DIRS == ("extensions", "config", "prompts", "skills"), (acc.PAYLOAD_DIRS, cand.PAYLOAD_DIRS))
    dirs = [REPO / d for d in acc.PAYLOAD_DIRS]
    a = core.payload_parts([str(d) for d in dirs])
    where = w.dir / "payload-copy" / "elsewhere"
    for d in dirs:
        shutil.copytree(str(d), str(where / d.name))
    (where / "extensions" / "__pycache__").mkdir()
    (where / "extensions" / "__pycache__" / "x.pyc").write_bytes(b"zz")
    (where / "skills" / "node_modules").mkdir()
    (where / "skills" / "node_modules" / "m.js").write_text("x")
    (where / "prompts" / ".DS_Store").write_text("junk")
    b = core.payload_parts([str(where / d.name) for d in reversed(dirs)])
    ok("payload fingerprint: the same content gives the same fingerprint wherever it lives and in whatever order the folders are named; caches, bytecode and .DS_Store are no part of it",
       a == b and core.payload_sha(a) == core.payload_sha(b) and sorted(a) == sorted(acc.PAYLOAD_DIRS) and all(re.fullmatch(r"[0-9a-f]{12}", v) for v in a.values())
       and re.fullmatch(r"[0-9a-f]{12}", core.payload_sha(a)) is not None, (a, b))
    skill = sorted((where / "skills").rglob("SKILL.md"))[0]
    text = skill.read_bytes()
    skill.write_bytes(text + b" ")
    c1 = core.payload_parts([str(where / d.name) for d in dirs])
    skill.write_bytes(text)
    skill.rename(skill.with_name("OTHER.md"))
    c2 = core.payload_parts([str(where / d.name) for d in dirs])
    skill.with_name("OTHER.md").rename(skill)
    (where / "prompts" / "added.md").write_text("new\n")
    c3 = core.payload_parts([str(where / d.name) for d in dirs])
    (where / "prompts" / "added.md").unlink()
    c4 = core.payload_parts([str(where / d.name) for d in dirs])
    ok("payload fingerprint: one appended byte, a renamed file and an added file each change the fingerprint, and only the part of the folder they are in; putting everything back restores it",
       [k for k in a if a[k] != c1[k]] == ["skills"] and [k for k in a if a[k] != c2[k]] == ["skills"] and [k for k in a if a[k] != c3[k]] == ["prompts"] and c4 == a
       and len({core.payload_sha(x) for x in (a, c1, c2, c3)}) == 4, (a, c1, c2, c3, c4))
    try:
        core.payload_parts(["/x/extensions", "/y/extensions"])
        dup = False
    except ValueError:
        dup = True
    ok("payload fingerprint: two payload folders with the same name are refused, no folders give no fingerprint", dup and core.payload_sha({}) is None and core.payload_parts([]) == {})
    r = subprocess.run([sys.executable, str(REPO / "tools" / "arena-candidate.py"), "--fingerprint"], capture_output=True, text=True, timeout=60, cwd=str(w.dir))
    ok("arena-candidate: --fingerprint prints the fingerprint of this checkout (the value the arena stores in every pinew row), writes nothing, and the library function agrees",
       r.returncode == 0 and r.stdout.startswith("payload fingerprint %s (" % core.payload_sha(a)) and cand.fingerprint()[0] == core.payload_sha(a)
       and not any(w.dir.glob("--*")), r.stdout + r.stderr)
    stray = w.dir / "not-ours"
    stray.mkdir()
    (stray / "precious.txt").write_text("keep")
    r1 = subprocess.run([sys.executable, str(REPO / "tools" / "arena-candidate.py"), str(stray)], capture_output=True, text=True, timeout=60)
    r2 = subprocess.run([sys.executable, str(REPO / "tools" / "arena-candidate.py"), "--bogus"], capture_output=True, text=True, timeout=60, cwd=str(w.dir))
    mine = w.dir / "mine"
    r3 = subprocess.run([sys.executable, str(REPO / "tools" / "arena-candidate.py"), str(mine)], capture_output=True, text=True, timeout=60)
    r4 = subprocess.run([sys.executable, str(REPO / "tools" / "arena-candidate.py"), str(mine)], capture_output=True, text=True, timeout=60)
    ok("arena-candidate: a folder it did not write is left alone, an unknown option is refused and creates nothing, its own folder is rebuilt on every call",
       r1.returncode != 0 and (stray / "precious.txt").read_text() == "keep" and "not a folder this script wrote" in r1.stderr
       and r2.returncode == 2 and not (w.dir / "--bogus").exists() and r3.returncode == 0 and r4.returncode == 0 and sorted(p.name for p in mine.iterdir()) == ["AGENTS.md", "settings.json"],
       (r1.stderr, r2.stdout, r3.stderr, r4.stderr))
    ev = [{"type": "message_start", "message": {"role": "system", "sections": {"preamble": "x" * 10, "rules": "y" * 25}, "toolsAdded": [{"name": "read"}]}},
          {"type": "message_start", "message": {"role": "user", "content": [{"type": "text", "text": "hello there"}]}},
          {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}], "stopReason": "stop", "model": "m",
                                              "usage": {"input": 10, "output": 3, "cacheRead": 0, "cacheWrite": 0}}}]
    tr = arena_parse.parse("pi", "\n".join(json.dumps(e) for e in ev) + "\n", None)
    ok("arena_parse: the system prompt's characters per section and the length of the first user message are read from the event stream (they go into the row)",
       tr["meta"].get("system_sections_chars") == {"preamble": 10, "rules": 25} and tr["meta"].get("first_user_chars") == 11 and tr["meta"].get("tools_exposed") == ["read"], tr["meta"])
    pinew_args = acc.suite_args(0, {"label": "acc2-p01-pinew", "pinew": True, "tasks": "p01"})
    base_args = acc.suite_args(0, {"label": "acc2-p01-base", "pinew": False, "tasks": "p01"})
    given = [pinew_args[i + 1] for i, x in enumerate(pinew_args) if x == "--payload-dir"]
    ok("acceptance: the pinew batches hand the arena every payload folder of this repo as --payload-dir, the plain pi batches none",
       given == [str(REPO / d) for d in acc.PAYLOAD_DIRS] and "--payload-dir" not in base_args and "--pi-config" not in base_args, (pinew_args, base_args))
    fa = w.dir / "fake-arena-code"
    fa.mkdir()
    (fa / "arena.py").write_text("print(1)\n")
    saved = acc.ARENA
    acc.ARENA = fa
    try:
        marker = fa / ".marker"
        none_yet = acc.selftest_current(marker)
        marker.write_text("2026-12-08 07:00:00 " + acc.arena_code_sha() + "\n")
        fresh = acc.selftest_current(marker)
        (fa / "notes.txt").write_text("not code")
        still = acc.selftest_current(marker)
        (fa / "arena.py").write_text("print(2)\n")
        changed = acc.selftest_current(marker)
        marker.write_text("2026-12-06 08:00:00\n")
        dateonly = acc.selftest_current(marker)
        marker.write_text("")
        empty = acc.selftest_current(marker)
    finally:
        acc.ARENA = saved
    ok("acceptance: the free arena selftest is skipped only while it has passed on THIS arena code (no marker, a marker without a digest, an empty one, or changed code: it runs again; "
       "other files do not matter)", not none_yet and fresh and still and not changed and not dateonly and not empty, (none_yet, fresh, still, changed, dateonly, empty))


@check("stall diagnostics")
def c_stall(w):
    sys.path.insert(0, str(REPO / "bench" / "arena"))
    try:
        import arena_core as core
        import arena_parse
    finally:
        sys.path.pop(0)
    summ = _load_module("pinew_acc_summary_stall", REPO / "tools" / "acceptance-summary.py")
    ok("stall diagnostics: the summary and the arena call a run silent at the same number of seconds (the arena writes the record, the summary reads it)",
       summ.STALL_S == core.STALL_SILENT_S == 60, (summ.STALL_S, core.STALL_SILENT_S))

    def asst(typ, **kw):
        return {"type": typ, "message": dict({"role": "assistant"}, **kw)}
    usage = {"input": 10, "output": 3, "cacheRead": 0, "cacheWrite": 0}
    ended = dict(content=[{"type": "text", "text": "ok"}], stopReason="toolUse", model="m", usage=usage)
    delta = {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "x"}}

    def parse(spec):
        return arena_parse.parse("pi", "\n".join(json.dumps(e) for _t, e in spec) + "\n", [t for t, _e in spec])
    hang = [(0.4, {"type": "session", "cwd": "/work"}),
            (1.0, {"type": "message_start", "message": {"role": "user", "content": [{"type": "text", "text": "do it"}]}}),
            (1.1, asst("message_start")), (1.5, delta), (1.6, delta), (2.0, asst("message_end", **ended)),
            (2.1, {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "bash",
                   "args": {"command": "cat /home/someone/proj/a.py && echo sk-abcdef1234567890 && API_TOKEN=hunter2 ls"}}),
            (2.5, {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash", "isError": False, "durationMs": 400}),
            (2.6, asst("message_start")), (3.0, asst("message_end", **ended)),
            (3.1, {"type": "tool_execution_start", "toolCallId": "c2", "toolName": "bash", "args": {"command": "sleep 1000"}})]
    tr = parse(hang)
    tail = tr["tail"]
    ok("arena_parse: a pi stream that ends inside a tool call reports that call as never ended (tool, command, start), the time of the last event, no open model answer and no deltas after it",
       tail["last_event_s"] == 3.1 and tail["open_tools"] == [{"tool": "bash", "arg": "sleep 1000", "t": 3.1}] and tail["llm_open"] is False and tail["llm_open_since"] is None
       and tail["updates_after"] == 0 and tail["events"][-1] == [3.1, "tool_execution_start", "bash"] and tail["events"][0] == [1.0, "message_start", "user"] and len(tail["events"]) == 8
       and [e[1] for e in tail["events"]].count("message_update") == 0, tail)
    ok("arena_parse: the timing numbers and the call accounting are what they were without the tail (start-up 0.4 s, two calls, one tool of 0.4 s)",
       tr["timing"]["startup_s"] == 0.4 and len(tr["calls"]) == 2 and tr["timing"]["tool_s"] == 0.4 and tr["meta"]["n_events"] == len(hang) and tr["meta"]["bad_lines"] == 0,
       (tr["timing"], len(tr["calls"]), tr["meta"]))
    streaming = hang[:3] + [(1.5 + 0.1 * i, delta) for i in range(5)]
    tr2 = parse(streaming)
    ok("arena_parse: a stream that stops in the middle of a model answer reports the answer as open since its start, with the deltas that came after the last other event",
       tr2["tail"]["llm_open"] is True and tr2["tail"]["llm_open_since"] == 1.1 and tr2["tail"]["updates_after"] == 5 and tr2["tail"]["open_tools"] == []
       and tr2["tail"]["last_event_s"] == 1.9 and [e[1] for e in tr2["tail"]["events"]] == ["session", "message_start", "message_start"], tr2["tail"])
    many = []
    for i in range(20):
        many += [(1.0 + i, {"type": "tool_execution_start", "toolCallId": "k%d" % i, "toolName": "read", "args": {"path": "/home/x/f%d.txt" % i}}),
                 (1.5 + i, {"type": "tool_execution_end", "toolCallId": "k%d" % i, "toolName": "read", "isError": i == 19, "durationMs": 10})]
    tr3 = parse(many)
    ok("arena_parse: only the last 8 events are kept, a tool that ended is no longer open, and an error is marked",
       len(tr3["tail"]["events"]) == 8 and tr3["tail"]["events"][-1] == [20.5, "tool_execution_end", "read:error"] and tr3["tail"]["open_tools"] == []
       and tr3["tail"]["events"][0][0] == 17.0, tr3["tail"]["events"])
    ok("arena_parse: an event stream without arrival times keeps the events but no times, and a run that has not seen any event has an empty tail",
       parse([(None, e) for _t, e in hang])["tail"]["last_event_s"] is None and parse([(None, e) for _t, e in hang])["tail"]["open_tools"][0]["t"] is None
       and arena_parse.parse("pi", "", None)["tail"] == {"last_event_s": None, "events": [], "updates_after": 0, "open_tools": [], "llm_open_since": None, "llm_open": False},
       arena_parse.parse("pi", "", None)["tail"])
    head = arena_parse.arg_head
    ok("arena_parse.arg_head: home directories become ~, keys and tokens are hidden, a bash command is cut at 100 characters, a path call shows its path, nothing breaks on odd arguments",
       head({"command": "cat /home/someone/proj/a.py && echo sk-abcdef1234567890 && API_TOKEN=hunter2 ls"}) == "cat ~/proj/a.py && echo *** && *** ls"
       and head({"command": "curl -H 'Authorization: Bearer abcdefghijklmnop' x"}) == "curl -H 'Authorization: *** x"
       and head({"path": "/Users/me/p/x.py"}) == "~/p/x.py" and head({"file_path": "/mnt/c/Users/Me/x"}) == "~/x"
       and len(head({"command": "x" * 500})) == arena_parse.ARG_HEAD == 100 and head({"command": "a\n\n  b\tc"}) == "a b c"
       and head(None) == "" and head({}) == "" and head({"command": 5}) == "" and head("echo /home/u/z") == "echo ~/z" and head({"x": "/root/y"}) == "/root/y",
       [head({"command": "cat /home/someone/proj/a.py && echo sk-abcdef1234567890 && API_TOKEN=hunter2 ls"}), head({"command": "curl -H 'Authorization: Bearer abcdefghijklmnop' x"}),
        head({"path": "/Users/me/p/x.py"}), head({"file_path": "/mnt/c/Users/Me/x"}), head({"command": 5}), head({"x": "/root/y"})])

    t = {"last_event_s": 54.2, "events": [[53.2, "tool_execution_start", "bash"]], "updates_after": 0, "open_tools": [{"tool": "bash", "arg": "sleep 1000", "t": 53.2}],
         "llm_open_since": None, "llm_open": False}
    live = dict(t, last_event_s=899.0)
    rec = core.stall_record({"wall_s": 870.0, "timed_out": True}, {"tail": t})
    quiet = core.stall_record({"wall_s": 130.0, "timed_out": False}, {"tail": t})
    ok("arena_core.stall_record: a timed-out run, and a run that ended 60 s or more after its last event, get a record (silence, last event, open tools, model answer, last events); "
       "a run that ended while events were still flowing, a run with no event times and a run with no tail get none; a timed-out run still streaming gets one with a short silence",
       rec == {"silent_s": 815.8, "last_event_s": 54.2, "open_tools": t["open_tools"], "llm_open": False, "llm_open_since": None, "updates_after": 0, "events": t["events"]}
       and quiet is not None and quiet["silent_s"] == 75.8
       and core.stall_record({"wall_s": 100.0, "timed_out": False}, {"tail": dict(t, last_event_s=40.0)}) is not None
       and core.stall_record({"wall_s": 99.9, "timed_out": False}, {"tail": dict(t, last_event_s=40.0)}) is None
       and core.stall_record({"wall_s": 900.0, "timed_out": False}, {"tail": live}) is None
       and core.stall_record({"wall_s": 900.5, "timed_out": True}, {"tail": live})["silent_s"] == 1.5
       and core.stall_record({"wall_s": 900.0, "timed_out": True}, {"tail": dict(t, last_event_s=None)}) is None
       and core.stall_record({"wall_s": 900.0, "timed_out": True}, {"tail": None}) is None and core.stall_record({"wall_s": 900.0, "timed_out": True}, {}) is None
       and core.stall_record({"wall_s": None, "timed_out": True}, {"tail": t}) is None, (rec, quiet))


@check("p05 analysis")
def c_p05(w):
    """FACTS N40: the counts the note quotes, recomputed from the five stored rounds (pi 1.5.0 x4, pi 1.8.0 x1; the real gateway)."""
    import gzip
    import statistics
    rounds = {"12-02": "acceptance-20261202-seq", "12-04": "acceptance-20261204-interleaved", "12-05": "acceptance-20261205-flipped",
              "12-06": "acceptance-20261206-replication", "12-09": "acceptance-20261209-pi180-acc4"}
    rows = []
    for rd, d in rounds.items():
        with gzip.open(str(REPO / "docs" / "evidence" / d / "results.jsonl.gz"), "rt", encoding="utf-8") as f:
            for line in f:
                if line.startswith("{"):
                    r = json.loads(line)
                    if r.get("task") == "p05":
                        r["_rd"], r["_arm"] = rd, ("pinew" if (r.get("variant") or {}).get("pi_overlay_sha") else "plain")
                        rows.append(r)

    def runaway(r):
        return (r["tokens"]["output"] or 0) >= 40000 or bool(r.get("timed_out"))
    per = {}
    for r in rows:
        c = per.setdefault((r["_rd"], r["_arm"]), [0, 0])
        c[0] += runaway(r)
        c[1] += 1
    want = {("12-02", "pinew"): [0, 3], ("12-02", "plain"): [0, 6], ("12-04", "pinew"): [0, 3], ("12-04", "plain"): [1, 3], ("12-05", "pinew"): [3, 3],
            ("12-05", "plain"): [0, 3], ("12-06", "pinew"): [6, 16], ("12-06", "plain"): [11, 16], ("12-09", "pinew"): [1, 3], ("12-09", "plain"): [0, 3]}
    ok("FACTS N40: p05 runaways (output >= 40k tokens or a time-out) per round, pinew against plain pi: 0/3-0/6, 0/3-1/3, 3/3-0/3, 6/16-11/16, 1/3-0/3 (59 runs, every one at thinking low)",
       per == want and len(rows) == 59 and {r.get("thinking_level") for r in rows} == {"low"}, per)
    tot = {a: [sum(per[(rd, a)][0] for rd in rounds), sum(per[(rd, a)][1] for rd in rounds)] for a in ("pinew", "plain")}
    no06 = {a: [sum(per[(rd, a)][0] for rd in rounds if rd != "12-06"), sum(per[(rd, a)][1] for rd in rounds if rd != "12-06")] for a in ("pinew", "plain")}
    ok("FACTS N40: pooled 10/28 against 12/31; without the 12-06 replication, in which plain pi was abnormal, 4/12 against 1/15 (the sign flips between rounds)",
       tot == {"pinew": [10, 28], "plain": [12, 31]} and no06 == {"pinew": [4, 12], "plain": [1, 15]}, (tot, no06))

    def share(arm, fast):
        return round(100 * statistics.median(r["tokens"]["reasoning"] / r["tokens"]["output"] for r in rows if r["_arm"] == arm and runaway(r) == fast))
    runs = [r for r in rows if r["_arm"] == "pinew" and runaway(r)]
    ok("FACTS N40: in a runaway the reasoning is 83% (pinew) and 81% (plain pi) of the output tokens, against 51% and 37% in the other runs; all 10 pinew runaways passed the tests",
       (share("pinew", True), share("plain", True), share("pinew", False), share("plain", False)) == (83, 81, 51, 37) and len(runs) == 10 and all(r["pass"] for r in runs),
       (share("pinew", True), share("plain", True), share("pinew", False), share("plain", False), len(runs)))
    soft = [r for r in rows if r["_arm"] == "pinew" and (r.get("guard") or {}).get("budget_soft")]
    hard = [r for r in soft if r["guard"].get("budget_hard")]
    ok("FACTS N40: budget-guard sent its soft reminder in 11 pinew p05 runs; 7 went on to the hard stop, 4 ended on their own, all 11 passed",
       (len(soft), len(hard), len(soft) - len(hard), all(r["pass"] for r in soft)) == (11, 7, 4, True), (len(soft), len(hard)))


@check("edit failure rate")
def c_edit_rate(w):
    """FACTS N43: how often pi's edit tool refused a call on MiniMax-M3.1-Flash, recomputed from the five stored rounds
    (every row carries tools: name -> [calls, errors]; pi 1.5.0 x4 rounds, pi 1.8.0 x1; the real gateway)."""
    import gzip
    import statistics
    rows = []
    for d in ("acceptance-20261202-seq", "acceptance-20261204-interleaved", "acceptance-20261205-flipped", "acceptance-20261206-replication",
              "acceptance-20261209-pi180-acc4"):
        with gzip.open(str(REPO / "docs" / "evidence" / d / "results.jsonl.gz"), "rt", encoding="utf-8") as f:
            for line in f:
                if line.startswith("{"):
                    r = json.loads(line)
                    r["_arm"] = "pinew" if (r.get("variant") or {}).get("pi_overlay_sha") else "plain"
                    rows.append(r)

    def tot(sel, tool):
        calls = errs = 0
        for r in sel:
            ce = (r.get("tools") or {}).get(tool)
            if ce:
                calls += ce[0]
                errs += ce[1]
        return errs, calls
    pin = [r for r in rows if r["_arm"] == "pinew"]
    plain = [r for r in rows if r["_arm"] == "plain"]
    v15 = [r for r in rows if r["agent_version"] == "1.5.0"]
    v18 = [r for r in rows if r["agent_version"] == "1.8.0"]
    got = (len(rows), tot(rows, "edit"), tot(pin, "edit"), tot(plain, "edit"), tot(v15, "edit"), tot(v18, "edit"), tot(rows, "write"), tot(rows, "read"))
    ok("FACTS N43: pi's edit tool refused 26 of 704 calls (3.7%) in 248 real-gateway runs: pinew 12/335, plain pi 14/369; pi 1.5.0 23/582, pi 1.8.0 3/122; write 2/473, read 3/342",
       got == (248, (26, 704), (12, 335), (14, 369), (23, 582), (3, 122), (2, 473), (3, 342)), got)
    use = [r for r in rows if (r.get("tools") or {}).get("edit")]
    bad = [r for r in use if r["tools"]["edit"][1] > 0]
    good = [r for r in use if r["tools"]["edit"][1] == 0]
    got = (len(use), len(bad), sum(bool(r["pass"]) for r in bad), len(good), sum(bool(r["pass"]) for r in good))
    ok("FACTS N43: 24 of the 205 runs that used edit saw at least one refusal; those 24 passed 22/24, the other 181 passed 161", got == (205, 24, 22, 181, 161), got)
    turns = cost = n = 0
    for t in sorted({r["task"] for r in bad} - {"p05"}):
        a = [r for r in bad if r["task"] == t]
        b = [r for r in good if r["task"] == t]
        turns += len(a) * (statistics.median(r["turns"] for r in a) - statistics.median(r["turns"] for r in b))
        cost += len(a) * (statistics.median(r["cost_usd"] for r in a) - statistics.median(r["cost_usd"] for r in b))
        n += len(a)
    ok("FACTS N43: an affected run took about 2.8 more turns and $0.001 more than the unaffected runs of its task (per-task medians weighted by the affected runs; p05 left out, its affected runs are runaways)",
       n == 19 and round(turns / n, 1) == 2.8 and round(cost / n, 3) == 0.001, (n, turns / n, cost / n))


@check("edit-fidelity (experimental)")
def c_fidelity(w):
    """FACTS N44: the logic of experimental/edit-fidelity.ts (not loaded by the package), run through Node's type stripping: no pi, no model."""
    node = shutil.which("node")
    if not node:
        print("SKIP  edit-fidelity: node is not on PATH")
        return
    script = w.dir / "fidelity-unit.mjs"
    script.write_text(
        'const m = await import(process.argv[2]);\n'
        'const t = (s) => new TextEncoder().encode(s);\n'
        'const id = (x) => (x ? x.id : null);\n'
        'const latin1 = Uint8Array.from([0x63, 0x61, 0x66, 0xe9, 0x0a]);\n'
        'const mixed = t("a\\r\\nb\\nc\\r\\n");\n'
        'console.log(JSON.stringify({\n'
        '  latin1_edit: id(m.inspectBytes("edit", latin1, false)), latin1_write: id(m.inspectBytes("write", latin1, false)),\n'
        '  mixed_off: id(m.inspectBytes("edit", mixed, false)), mixed_on: id(m.inspectBytes("edit", mixed, true)),\n'
        '  cr_off: id(m.inspectBytes("edit", t("a\\rb\\r"), false)), cr_on: id(m.inspectBytes("edit", t("a\\rb\\r"), true)),\n'
        '  crlf_edit_on: id(m.inspectBytes("edit", t("a\\r\\nb\\r\\n"), true)), bom_edit_on: id(m.inspectBytes("edit", t("\\ufeffa\\nb\\n"), true)),\n'
        '  crlf_write: id(m.inspectBytes("write", t("a\\r\\nb\\r\\n"), false)), lf_write: id(m.inspectBytes("write", t("a\\nb\\n"), false)),\n'
        '  env: id(m.inspectBytes("edit", mixed)),\n'
        '}));\n')

    def run(extra_env):
        env = {k: v for k, v in os.environ.items() if k != "PI_EDIT_FIDELITY_LEGACY_EOL"}
        env.update(extra_env)
        return subprocess.run([node, "--experimental-strip-types", "--no-warnings", str(script), (REPO / "experimental" / "edit-fidelity.ts").as_uri()],
                              capture_output=True, text=True, timeout=60, env=env)
    r0, r1 = run({}), run({"PI_EDIT_FIDELITY_LEGACY_EOL": "1"})
    if r0.returncode != 0 and "bad option" in r0.stderr:
        print("SKIP  edit-fidelity: this node (%s) cannot strip types" % subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip())
        return
    try:
        a, b = json.loads(r0.stdout), json.loads(r1.stdout)
    except ValueError:
        a = b = {}
    ok("edit-fidelity: a non-UTF-8 file is refused for edit and for write; CRLF is refused for write only; an LF file, a BOM file and an all-CRLF edit pass",
       (a.get("latin1_edit"), a.get("latin1_write"), a.get("crlf_write"), a.get("lf_write"), a.get("bom_edit_on"), a.get("crlf_edit_on"))
       == ("fid-not-utf8", "fid-not-utf8", "fid-write-crlf", None, None, None), (r0.stdout, r0.stderr[-300:]))
    ok("edit-fidelity: mixed endings and a lone CR are NOT refused by default (pi >= 1.5.1 keeps them, FACTS N44) and are refused with the legacy switch (pi <= 1.5.0)",
       (a.get("mixed_off"), a.get("cr_off"), a.get("env"), a.get("mixed_on"), a.get("cr_on"), b.get("env")) == (None, None, None, "fid-mixed-eol", "fid-mixed-eol", "fid-mixed-eol"),
       (r0.stdout, r1.stdout, r1.stderr[-300:]))


@check("session stats")
def c_session_stats(w):
    """tools/session-stats.py: read-only, numbers only. First on synthetic sessions with known answers, then on a REAL session written
    by the pi under test (so a pi that changes its session format fails the upgrade drill instead of silently reading zeros)."""
    import datetime
    import importlib.util
    spec = importlib.util.spec_from_file_location("pinew_session_stats", str(REPO / "tools" / "session-stats.py"))
    ss = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ss)

    def ts(sec):
        return (datetime.datetime(2026, 12, 8, 6, 0, 0, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")

    def use(inp, out, cr, cw, cost):
        return {"input": inp, "output": out, "cacheRead": cr, "cacheWrite": cw, "totalTokens": inp + out + cr + cw, "cost": {"total": cost}}

    def msg(i, sec, m):
        return {"type": "message", "id": "e%04d" % i, "parentId": None, "timestamp": ts(sec), "message": m}

    def asst(i, sec, usage, level="low", stop="stop"):
        return msg(i, sec, {"role": "assistant", "content": [], "model": "MiniMax-M3.1-Flash", "thinkingLevel": level, "stopReason": stop, "usage": usage})
    root = w.dir / "sessions-synthetic" / "--work-secret-project--"
    root.mkdir(parents=True)
    a = [{"type": "session", "version": 3, "id": "SESSION-ID-AAAA", "timestamp": ts(0), "cwd": "/work/secret-project"},
         msg(1, 1, {"role": "user", "content": "SECRET_PROMPT_TEXT please refactor", "timestamp": 1}),
         asst(2, 5, use(100, 50, 640, 0, 0.01), stop="toolUse"),
         msg(3, 6, {"role": "toolResult", "toolName": "bash", "toolCallId": "c1", "isError": False, "content": []}),
         asst(4, 9, use(200, 45000, 1280, 0, 0.30), stop="toolUse"),
         msg(5, 10, {"role": "toolResult", "toolName": "edit", "toolCallId": "c2", "isError": True, "content": []}),
         asst(6, 700, use(300, 100, 2000, 64, 0.02)),
         {"type": "custom", "id": "c0001", "parentId": None, "timestamp": ts(701), "customType": "pinew-cp", "data": {"op": "push"}},
         msg(7, 2000, {"role": "user", "content": "second message", "timestamp": 2}),
         asst(8, 2004, use(50, 20, 700, 0, 0.005), level="medium"),
         {"type": "compaction", "id": "k0001", "parentId": None, "timestamp": ts(2010), "summary": "SECRET_SUMMARY", "firstKeptEntryId": "e0007",
          "tokensBefore": 123000, "usage": use(1000, 500, 0, 0, 0.02)},
         {"type": "model_change", "id": "m0001", "parentId": None, "timestamp": ts(2011), "provider": "p", "modelId": "m2"}]
    lines = [json.dumps(e) for e in a]
    lines.insert(3, "{this line is cut off")
    (root / "2026-12-08T06-00-00-000Z_aaaa.jsonl").write_text("\n".join(lines) + "\n")
    b = [{"type": "session", "version": 3, "id": "SESSION-ID-BBBB", "timestamp": ts(90000), "cwd": "/work/other", "parentSession": "/x/y.jsonl"},
         {"type": "model_change", "id": "m0000", "parentId": None, "timestamp": ts(90000), "provider": "p", "modelId": "m1"},
         msg(1, 90001, {"role": "user", "content": "hi", "timestamp": 3}), asst(2, 90003, use(10, 5, 0, 700, 0.001))]
    (root / "2026-12-09T07-00-00-000Z_bbbb.jsonl").write_text("\n".join(json.dumps(e) for e in b) + "\n")
    (root / "2026-12-09T08-00-00-000Z_cccc.jsonl").write_text(json.dumps({"type": "session", "version": 3, "id": "SESSION-ID-CCCC", "timestamp": ts(95000), "cwd": "/work/empty"}) + "\n")

    sa = ss.scan(str(root / "2026-12-08T06-00-00-000Z_aaaa.jsonl"))
    sb = ss.scan(str(root / "2026-12-09T07-00-00-000Z_bbbb.jsonl"))
    got = (sa["calls"], sa["user"], len(sa["runs"]), sa["bad"], sa["compactions"], round(sa["extra_usd"], 3), sa["tools"], sa["model_changes"], dict(sa["custom"]), sa["peak"],
           [(r["calls"], r["output"], round(r["usd"], 3)) for r in sa["runs"]], sb["forked"], sb["peak"], sb["model_changes"])
    want = (4, 2, 2, 1, [123000.0], 0.02, {"bash": [1, 0], "edit": [1, 1]}, 1, {"pinew-cp": 1}, 2364.0, [(3, 45150.0, 0.33), (1, 20.0, 0.005)], True, 710.0, 0)
    ok("session-stats: a session with known answers is read right (calls, runs and their output / cost, peak prompt, tool errors, compaction and its cost, a model switch after the first message but not the starting model, extension entry, fork, one cut-off line)",
       got == want, got)

    def tree_hash():
        return hashlib.sha256(repr(sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*") if p.is_file())).encode()).hexdigest()
    before = tree_hash()
    r = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "session-stats.py"), "--dir", str(root.parent)], capture_output=True, text=True, timeout=60)
    out = r.stdout
    ok("session-stats: the summary says 3 files / 2 with model calls / 3 runs / 1 SOFT run (by output only) / 1 compaction / cache hit under 50% in 1 of 5 calls / edit 100% errors",
       r.returncode == 0 and "3 files" in out and "2 with at least one model call" in out and "3 runs with model calls" in out and "1 forks" in out
       and "1 unreadable lines" in out and "budget-guard SOFT (output >= 40.0k, calls >= 30, cost >= $1): 1 runs (33.3%); by output 1, by calls 0, by cost 0" in out
       and "budget-guard HARD (output >= 80.0k, calls >= 60, cost >= $3): 0 runs" in out and "compaction: 1 events in 1 sessions" in out
       and "calls with a cache hit under 50%: 1 of 5" in out and "edit" in out and "100.0% came back as an error" in out
       and "stop reasons (calls): stop 3, toolUse 2" in out, out[:600])
    ok("session-stats: it prints no path, project name, session id or message text, and it changes nothing in the folder it reads",
       not any(x in out + r.stderr for x in ("secret-project", "SECRET_PROMPT_TEXT", "SECRET_SUMMARY", "SESSION-ID", str(w.dir), "/work/")) and tree_hash() == before)
    r2 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "session-stats.py"), "--dir", str(w.dir / "no-such-folder")], capture_output=True, text=True, timeout=60)
    r3 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "session-stats.py"), "--dir", str(root.parent), "--since", "2026-12-09"], capture_output=True, text=True, timeout=60)
    ok("session-stats: a missing folder exits 2 with one line; --since drops the sessions that started earlier",
       r2.returncode == 2 and len(r2.stderr.strip().splitlines()) == 1 and "2 files" in r3.stdout and "1 with at least one model call" in r3.stdout, (r2.returncode, r2.stderr, r3.stdout[:200]))

    odd = w.dir / "sessions-odd"
    odd.mkdir()
    (odd / "garbage.jsonl").write_bytes(b"\xff\xfe\x00 not json at all \x80\n[1, 2, 3]\n\"just a string\"\nnull\n")
    (odd / "weird.jsonl").write_text("\n".join(json.dumps(e) for e in [
        {"type": "session", "timestamp": "not a time", "cwd": 5},
        {"type": "message", "timestamp": ts(1), "message": None},
        {"type": "message", "timestamp": ts(2), "message": {"role": "user"}},
        {"type": "message", "timestamp": ts(3), "message": {"role": "assistant", "usage": {"input": "12", "output": None, "cacheRead": True, "cost": "free"}, "model": None}},
        {"type": "message", "timestamp": ts(4), "message": {"role": "assistant", "usage": {"input": 1e999, "output": -5, "cacheRead": 3.5, "cacheWrite": 1, "cost": {"total": "x"}}}},
        {"type": "message", "timestamp": ts(5), "message": {"role": "toolResult", "toolName": None, "isError": "yes", "usage": {"cost": []}}},
        {"type": "compaction", "timestamp": ts(6), "tokensBefore": "lots", "usage": 7},
        {"type": "custom", "timestamp": ts(7)}, {"type": "unknown-future-entry", "timestamp": ts(8)}]) + "\n")
    r5 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "session-stats.py"), "--dir", str(odd)], capture_output=True, text=True, timeout=60)
    ok("session-stats: garbage bytes, odd JSON shapes, nulls, strings where numbers go, infinite numbers and unknown entry types do not stop it (exit 0, a summary comes out)",
       r5.returncode == 0 and "== pi sessions: 2 files" in r5.stdout and "Traceback" not in r5.stderr, (r5.returncode, r5.stdout[:200], r5.stderr[-300:]))

    # a real session, written by this pi (print mode, one tool call and a final answer)
    ag = w.agent("session-stats")
    p, rows = w.pi(ag, [], prompt="SECRET_REAL_PROMPT run one command", steps=[{"tool": "bash", "arguments": {"command": "echo hi"}}], final="done", keep_session=True)
    files = sorted((ag / "sessions").rglob("*.jsonl")) if (ag / "sessions").is_dir() else []
    real = ss.scan(str(files[0])) if files else {}
    got = (len(files), real.get("user"), real.get("calls"), [r["calls"] for r in real.get("runs", [])], real.get("tools"), real.get("bad"), real.get("model_changes"))
    ok("session-stats: a session written by this pi is read right (1 file, 1 message from you, 2 model calls in 1 run, 1 bash result, nothing unreadable, no model switch: the starting model is not one)",
       got == (1, 1, 2, [2], {"bash": [1, 0]}, 0, 0), got)
    r4 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "session-stats.py"), "--dir", str(ag / "sessions")], capture_output=True, text=True, timeout=60)
    ok("session-stats: the summary of that real session has no path or prompt text either",
       r4.returncode == 0 and "1 with at least one model call" in r4.stdout and not any(x in r4.stdout for x in ("SECRET_REAL_PROMPT", str(w.dir), str(w.cwd))), r4.stdout[:300])

    # FACTS N45: the user's own sessions, as he pasted the tool's output (docs/evidence/session-stats-20261211.txt)
    ev = (REPO / "docs" / "evidence" / "session-stats-20261211.txt").read_text(encoding="utf-8")
    row = next((l for l in (REPO / "docs" / "FACTS.md").read_text(encoding="utf-8").splitlines() if l.startswith("| N45 |")), "")
    want_ev = ("21 files", "30 runs with model calls", "compaction: 0 events", "budget-guard SOFT (output >= 40.0k, calls >= 30, cost >= $1): 0 runs",
               "budget-guard HARD (output >= 80.0k, calls >= 60, cost >= $3): 0 runs", "max 26.6k", "cache hit rate 84.0%", "error 5, aborted 1", "2026-10-13 .. 2026-11-27")
    want_row = ("21 个会话", "30 个运行", "118 次模型调用", "0/30", "26.6k", "84.0%", "没有 edit", "11-27 之后")
    ok("FACTS N45: the stored output of the user's own sessions says 21 sessions (10-13 .. 11-27), 30 runs, no compaction, 0 SOFT and 0 HARD budget-guard runs, peak prompt at most 26.6k, no edit calls; the N45 row quotes the same",
       all(x in ev for x in want_ev) and not any(l.startswith("  edit ") for l in ev.splitlines()) and all(x in row for x in want_row),
       ([x for x in want_ev if x not in ev], [x for x in want_row if x not in row]))


@check("budget guard")
def c_budget_guard(w):
    """extensions/budget-guard.ts: two profiles. FACTS N46: the old numbers (soft 30 calls / hard 60) would have cut 10.5% of the user's real Claude Code
    runs in half and nudged 22.1% to stop exploring; `long` (the default) is sized above his longest run (293 calls), `tight` (the old numbers) stays for
    the quick preset. A run that is stopped / nudged is seen in the mock's request log: one request per model call."""
    a = w.fresh()
    NUDGE_TIGHT, NUDGE_LONG = "[budget-guard] This task has already used", "[budget-guard] Check-in: this task has used"

    def run(args=(), n=35, env=None, cwd=None, agent=None):
        p, rows = w.pi(agent or a, list(args), prompt="go", steps=[step("true")] * n, final="done", env=env, cwd=cwd)
        return p, rows, json.dumps(rows)

    def first_with(rows, text):
        return next((i for i, r in enumerate(rows) if text in json.dumps(r.get("messages"))), None)

    def proj(name, cfg=None, raw=None):
        d = w.dir / name
        (d / ".pi").mkdir(parents=True)
        if cfg is not None or raw is not None:
            (d / ".pi" / "budget.json").write_text(raw if raw is not None else json.dumps(cfg))
        return d

    p, rows, blob = run()
    ok("budget guard: the default (long) profile leaves a 35-call run alone (36 requests, no reminder, no stop)",
       p.returncode == 0 and len(rows) == 36 and "[budget-guard]" not in p.stderr and "[budget-guard]" not in blob, (p.returncode, len(rows), p.stderr[-200:]))

    p, rows, blob = run(["--preset", "quick"])
    ok("budget guard: --preset quick runs under the tight profile: the old wrap-up reminder goes in after the 30th call (request 31), once, and the run goes on",
       p.returncode == 0 and len(rows) == 36 and first_with(rows, NUDGE_TIGHT) == 30 and blob.count(NUDGE_TIGHT) >= 1 and NUDGE_LONG not in blob
       and "soft limit reached (" in p.stderr and "30 model calls" in p.stderr, (len(rows), first_with(rows, NUDGE_TIGHT), p.stderr[-200:]))
    p, rows, blob = run(["--preset", "quick"], n=70)
    ok("budget guard: tight stops a run at the 60th model call (60 requests, the stop is reported)",
       len(rows) == 60 and "stopped this run (" in p.stderr and "60 model calls" in p.stderr, (len(rows), p.stderr[-200:]))

    d = proj("proj-small", {"profiles": {"long": {"softTurns": 3, "hardTurns": 6}}})
    p, rows, blob = run(n=10, cwd=d)
    ok("budget guard: the project's .pi/budget.json overrides one field set of a profile: long with soft 3 / hard 6 sends the CHECK-IN (not the wrap-up) after call 3 and stops at call 6",
       first_with(rows, NUDGE_LONG) == 3 and NUDGE_TIGHT not in blob and len(rows) == 6 and "stopped this run (" in p.stderr, (first_with(rows, NUDGE_LONG), len(rows), p.stderr[-200:]))

    b = w.agent("budget-b")
    rc, out = w.pinew(b, "install")
    (b / "budget.json").write_text(json.dumps({"default": "tight", "profiles": {"cautious": {"softTurns": 2, "hardTurns": 4}}}))
    p1, r1, _ = run(agent=b)
    p2, r2, _ = run(agent=b, cwd=proj("proj-long", {"default": "long"}))
    p3, r3, _ = run(agent=b, env={"PI_BUDGET_PROFILE": "cautious"}, n=10)
    ok("budget guard: layers: the global ~/.pi/agent/budget.json can change the default profile (tight: reminder at 30), the project file wins over it (long: none), "
       "and a new profile inherits the long numbers (cautious: check-in at 2, stop at 4 with PI_BUDGET_PROFILE)",
       rc == 0 and first_with(r1, NUDGE_TIGHT) == 30 and first_with(r2, NUDGE_TIGHT) is None and len(r2) == 36
       and first_with(r3, NUDGE_LONG) == 2 and len(r3) == 4, (rc, first_with(r1, NUDGE_TIGHT), len(r2), first_with(r3, NUDGE_LONG), len(r3)))

    d = proj("proj-bad", {"profiles": {"long": {"softTurns": -5, "hardTurns": "x", "softUsd": 0, "nudge": "shout"}}})
    p, rows, blob = run(cwd=d)
    d2 = proj("proj-bad2", raw="{not json")
    p2, rows2, _ = run(cwd=d2)
    ok("budget guard: bad values (negative, text, zero, an unknown nudge) are reported on stderr and ignored; a config file that is not JSON is reported and ignored; the run is unaffected",
       all(x in p.stderr for x in ("softTurns must be", "hardTurns must be", "softUsd must be", "nudge must be")) and len(rows) == 36
       and "failed to read" in p2.stderr and len(rows2) == 36 and p.returncode == 0 and p2.returncode == 0, (p.stderr[-300:], p2.stderr[-200:]))

    d = proj("proj-null", {"profiles": {"tight": {"hardTurns": None, "hardOutputTokens": None, "hardUsd": None}}})
    p, rows, blob = run(["--preset", "quick"], n=70, cwd=d)
    ok("budget guard: null means no limit on that one: tight without hard limits does not stop a 70-call run (the reminder at 30 still comes)",
       len(rows) == 71 and first_with(rows, NUDGE_TIGHT) == 30 and "stopped this run" not in p.stderr, (len(rows), p.stderr[-200:]))

    p1, r1, b1 = run(env={"PI_BUDGET_PROFILE": "tight"})
    p2, r2, b2 = run(env={"PI_BUDGET_PROFILE": "nonsense"})
    p3, r3, b3 = run(["--preset", "quick"], n=70, env={"PI_BUDGET_GUARD": "off"})
    ok("budget guard: PI_BUDGET_PROFILE=tight forces the tight profile without a preset; an unknown name is reported and ignored (long stays); PI_BUDGET_GUARD=off switches the guard off (no reminder, no stop)",
       first_with(r1, NUDGE_TIGHT) == 30 and "is not a profile" in p2.stderr and "[budget-guard] This" not in b2 and len(r2) == 36
       and len(r3) == 71 and "[budget-guard]" not in p3.stderr and "[budget-guard]" not in b3, (first_with(r1, NUDGE_TIGHT), p2.stderr[-200:], len(r3)))

    # --- /budget over RPC, and the preset -> profile link when the preset changes in the middle of a session
    w.set_script([])
    r = Rpc(a, w.cwd)
    try:
        n1 = " ".join(notes(r.prompt("/budget")))
        n2 = " ".join(notes(r.prompt("/budget tight")))
        n3 = " ".join(notes(r.prompt("/budget nope")))
        n4 = " ".join(notes(r.prompt("/budget off")))
        n5 = " ".join(notes(r.prompt("/budget reset")))
        n6 = " ".join(notes(r.prompt("/preset quick")) + notes(r.prompt("/budget")))
        n7 = " ".join(notes(r.prompt("/budget long")))
    finally:
        r.close()
    ok("budget guard: /budget shows the profile, the numbers and what this run has used; /budget tight switches; an unknown name is refused; off / reset work; /preset quick moves to tight by itself; /budget long overrides the preset",
       'profile "long"' in n1 and "Check-in at 150 calls / 200k output / $4" in n1 and "stopped at 400 calls / 800k output / $15" in n1 and "0 model calls" in n1
       and 'profile "tight"' in n2 and "Wrap-up reminder at 30 calls / 40k output / $1" in n2 and "stopped at 60 calls / 80k output / $3" in n2
       and 'Unknown budget profile "nope"' in n3 and "OFF" in n4 and 'profile "long"' in n5 and "OFF" not in n5
       and 'profile "tight"' in n6 and 'profile "long"' in n7, (n1[:200], n2[:120], n3, n4, n5[:80], n6[-160:], n7[:80]))

    # --- steering with pinew loaded: a message typed while the run goes reaches the model, does NOT reset the run's budget, and the prefix stays append-only
    d = proj("proj-steer", {"profiles": {"long": {"softTurns": 4, "hardTurns": 7}}})
    w.set_script([step("sleep 0.6")] * 12, "done")
    before = w.nlines()
    r = Rpc(a, d)
    try:
        r._send({"type": "prompt", "message": "go"})
        time.sleep(1.3)
        r._send({"type": "steer", "message": "STEER-ME also check b"})
        evs = r._read(lambda e: e.get("type") == "agent_settled", 90)
    finally:
        r.close()
    rows = [x.get("body", x) for x in w.rows_since(before)]
    sti = first_with(rows, "STEER-ME also check b")
    good, why = True, ""
    for i in range(1, len(rows)):
        prev, cur = strip_cache(rows[i - 1]["messages"]), strip_cache(rows[i]["messages"])
        if cur[:len(prev)] != prev or sysblob(rows[i]) != sysblob(rows[0]) or strip_cache(rows[i].get("tools")) != strip_cache(rows[0].get("tools")):
            good, why = False, "request %d is not an append-only continuation" % (i + 1)
    ok("budget guard + steering: the message typed mid-run reaches the model (in a later request), the run's budget is NOT reset by it (stopped at call 7 of the same run), the check-in came once, and every request only appends to the one before",
       sti is not None and sti >= 1 and len(rows) == 7 and first_with(rows, NUDGE_LONG) == 4 and any("stopped this run" in m for m in notes(evs)) and good,
       (sti, len(rows), first_with(rows, NUDGE_LONG), notes(evs)[-2:], why))


@check("compaction")
def c_compaction(w):
    """tools/pinew.py compact-at: an opt-in command that lets pi compact once a model's prompt passes a size (compaction.modelOverrides[provider/model].reserveTokens =
    contextWindow - threshold, FACTS N48). Pi 1.5.0 + the mock: with a 1M window and the override pi compacts in the MIDDLE of a run (reason "threshold") and the run
    carries on; without it, nothing compacts. The mock "model" picks its step by the number of tool calls in the conversation, so after a compaction a script
    that is not conditioned would replay itself for ever: the big steps are tied to the original first message (when_first_user_contains)."""
    FAKE = "sk-selftest-compaction-0123456789"
    SLASH = "minimax-code/MiniMax-M3.1-Flash"        # the user's model ids contain a slash: the override key is then magpie/minimax-code/MiniMax-M3.1-Flash

    def models_json():
        return {"providers": {
            "magpie": {"baseUrl": "http://127.0.0.1:1/v1", "api": "openai-completions", "apiKey": FAKE,
                       "models": [{"id": SLASH, "contextWindow": 1048576, "maxTokens": 32768}, {"id": "workbuddy-ai/deepseek-v4.1-flash", "contextWindow": 1048576},
                                  {"id": "small-one", "contextWindow": 200000}, {"id": "edge", "contextWindow": 366000}, {"id": "nowin"}]},
            "other": {"baseUrl": "http://127.0.0.1:1", "apiKey": FAKE, "models": [{"id": "mid", "contextWindow": 400000}, {"id": "own", "contextWindow": 1000000}]}}}

    def settings0():
        return {"defaultProvider": "magpie", "defaultModel": SLASH, "defaultThinkingLevel": "low",
                "compaction": {"reserveTokens": 20000, "modelOverrides": {"other/mid": {"keepRecentTokens": 30000}, "other/own": {"reserveTokens": 900000}}}, "packages": ["x"]}

    def mk(name, settings=None, models=None):
        a = w.agent(name)
        (a / "models.json").write_text(json.dumps(models or models_json(), indent=1))
        (a / "settings.json").write_text(json.dumps(settings or settings0(), indent=2) + "\n")
        return a

    def sj(a):
        return json.loads((a / "settings.json").read_text())

    def ov(a):
        return (sj(a).get("compaction") or {}).get("modelOverrides") or {}

    K1, K2 = "magpie/" + SLASH, "magpie/workbuddy-ai/deepseek-v4.1-flash"
    a = mk("cmp-a")
    mj_sha, tree0 = pinew.sha_file(a / "models.json"), w.tree(a)
    rc, out = w.pinew(a, "compact-at", "350k", "--dry-run")
    ok("compact-at: --dry-run lists what it would set (the two 1M models -> reserve 698,576, the 400k model -> 50,000), skips the 200k, the 366k and the model without a window, changes nothing",
       rc == 0 and tree0 == w.tree(a) and "reserveTokens 698,576 (was unset)" in out and "reserveTokens 50,000 (was unset)" in out and out.count("skip:") == 3
       and "keep: you set reserveTokens 900,000 yourself" in out and "dry-run" in out and FAKE not in out, (rc, out[-700:]))
    rc, out = w.pinew(a, "compact-at", "350k")
    cur, rec = sj(a), json.loads((a / ".pinew" / "compact.json").read_text())
    want0 = settings0()
    exp = json.loads(json.dumps(want0))
    exp["compaction"]["modelOverrides"].update({K1: {"reserveTokens": 698576}, K2: {"reserveTokens": 698576}})
    exp["compaction"]["modelOverrides"]["other/mid"]["reserveTokens"] = 50000
    ok("compact-at 350k: sets exactly those overrides and nothing else (every other key, the ordinary reserveTokens 20,000, the other/mid keepRecentTokens and the user's own 900,000 survive), "
       "models.json is untouched, no key in the output, the record and one backup exist",
       rc == 0 and cur == exp and pinew.sha_file(a / "models.json") == mj_sha and FAKE not in out and sorted(rec["set"]) == sorted([K1, K2, "other/mid"])
       and rec["threshold"] == 350000 and len(list((a / ".pinew" / "backups").glob("settings-before-compact-*.json"))) >= 1 and "读回" not in out and "settings.json read back and matches" in out, (rc, cur, out[-300:]))
    rc2, out2 = w.pinew(a, "compact-at", "350k")
    rc3, out3 = w.pinew(a, "compact-at", "show")
    ok("compact-at: the same command again has nothing to change; `show` names who set what (pinew / you), the models left at pi's default, and a Chinese conclusion",
       rc2 == 0 and "Nothing to change" in out2 and "same: already set" in out2 and rc3 == 0 and "(set by pinew)" in out3 and "(set by you)" in out3 and "compacts at 350,000" in out3
       and "compacts at 180,000" in out3 and "compacts at 346,000" in out3 and "no contextWindow declared" in out3 and "结论：pinew 给 3 个模型设了压缩阈值" in out3 and FAKE not in out3, (out2[-200:], out3[-700:]))
    rc4, out4 = w.pinew(a, "compact-at", "0.3m")
    cur = sj(a)
    ok("compact-at: another size updates only what pinew set (300k: reserve 748,576 / 100,000 / 66,000 for the 366k model), never the user's own value",
       rc4 == 0 and cur["compaction"]["modelOverrides"][K1]["reserveTokens"] == 748576 and cur["compaction"]["modelOverrides"]["other/mid"] == {"keepRecentTokens": 30000, "reserveTokens": 100000}
       and cur["compaction"]["modelOverrides"]["magpie/edge"] == {"reserveTokens": 66000} and cur["compaction"]["modelOverrides"]["other/own"] == {"reserveTokens": 900000}
       and cur["compaction"]["reserveTokens"] == 20000, (rc4, out4[-400:], cur["compaction"]))
    cur = sj(a)
    cur["compaction"]["modelOverrides"][K2]["reserveTokens"] = 123456          # the user changes one value after pinew set it
    (a / "settings.json").write_text(json.dumps(cur, indent=2) + "\n")
    rc5, out5 = w.pinew(a, "compact-at", "off")
    after = sj(a)
    left = json.loads((a / ".pinew" / "compact.json").read_text())["set"] if (a / ".pinew" / "compact.json").exists() else None
    want_left = json.loads(json.dumps(want0))
    want_left["compaction"]["modelOverrides"][K2] = {"reserveTokens": 123456}
    ok("compact-at off: removes what pinew wrote (and the entries that become empty), keeps a value the user changed afterwards and says so, keeps the user's own settings; the record keeps only that one",
       rc5 == 0 and after == want_left and "keep (you changed reserveTokens to 123,456" in out5 and list((left or {})) == [K2] and "结论：已撤销" in out5 and "有 1 个你后来改过的值留着没动" in out5, (rc5, out5[-500:], after, left))
    cur = sj(a)
    cur["compaction"]["modelOverrides"].pop(K2)
    (a / "settings.json").write_text(json.dumps(cur, indent=2) + "\n")
    w.pinew(a, "compact-at", "off")
    rc6, out6 = w.pinew(a, "compact-at", "off")
    ok("compact-at off with nothing recorded says so and changes nothing; a settings.json that was only ever the user's own is back to exactly what it was (as JSON)",
       rc6 == 0 and "has not set any compaction trigger" in out6 and sj(a) == want0 and not (a / ".pinew" / "compact.json").exists(), (rc6, out6[-300:], sj(a)))

    errs = {}
    for label, args in (("small", ["99k"]), ("word", ["banana"]), ("zero", ["0"]), ("neg", ["-5k"])):
        errs[label] = w.pinew(a, "compact-at", *args)
    b = mk("cmp-bad", settings={"compaction": 5})
    errs["shape1"] = w.pinew(b, "compact-at", "350k")
    b2 = mk("cmp-bad2", settings={"compaction": {"modelOverrides": []}})
    errs["shape2"] = w.pinew(b2, "compact-at", "350k")
    b3 = mk("cmp-bad3")
    (b3 / "settings.json").write_text("{not json")
    errs["json"] = w.pinew(b3, "compact-at", "350k")
    b4 = mk("cmp-bad4", settings={"compaction": {"modelOverrides": {K1: 7}}})
    errs["entry"] = w.pinew(b4, "compact-at", "350k")
    b5 = w.agent("cmp-nomodels")
    (b5 / "models.json").unlink()
    rcn, outn = w.pinew(b5, "compact-at", "350k")
    ok("compact-at: sizes under 100k, words, 0 and negative numbers are refused with the reason (exit 2); settings.json shapes pi would refuse (compaction not an object, modelOverrides a list, an entry that is a number, "
       "not JSON) are refused and nothing is written; no models.json = nothing to set (exit 0)",
       all(errs[k][0] == 2 for k in errs) and "too small" in errs["small"][1] and "cannot read" in errs["word"][1] and "\"compaction\" is not an object" in errs["shape1"][1]
       and "modelOverrides is not an object" in errs["shape2"][1] and "not valid JSON" in errs["json"][1] and "is not an object" in errs["entry"][1]
       and (b3 / "settings.json").read_text() == "{not json" and not (b / ".pinew").exists() and rcn == 0 and "No models are declared" in outn, ({k: v[0] for k, v in errs.items()}, outn[-200:]))

    lo = mk("cmp-lowreserve", settings={"defaultProvider": "magpie", "compaction": {"reserveTokens": 1000}})
    rcl, outl = w.pinew(lo, "compact-at", "350k", "--dry-run")
    ok("compact-at: a trigger that would leave under 16,384 tokens below a model's window is not set (the user lowered the ordinary reserve to 1,000 here, so pi's own trigger for the 366k model is 365,000), "
       "the 1M models still are",
       rcl == 0 and "magpie/edge" in outl and "would leave under 16,384 tokens below the 366,000 window" in outl and outl.count("reserveTokens 698,576 (was unset)") == 2, (rcl, outl[-600:]))

    c = mk("cmp-status")
    rc1, st1 = w.pinew(c, "status")
    w.pinew(c, "compact-at", "350k")
    rc2, st2 = w.pinew(c, "status")
    rc3, st3 = w.pinew(c, "status", "--json")
    jd = json.loads(st3)
    ok("compact-at: `status` hints at it while the big-window models sit at pi's default and says pinew set it afterwards (also in --json); doctor-free, read-only",
       rc1 == 0 and "compaction   : pi's default (window - 16,384) on 3 model(s) with windows >= 400k" in st1 and "compaction   : pinew set the trigger on 3 model(s)" in st2
       and jd["compact"] == {"models": 7, "set_by_pinew": 3, "late": 0, "enabled": True}, (st1[-300:], st2[-300:], jd.get("compact")))

    # a real install, then compact-at, then undo of the install: the overrides and the record survive and `off` still works
    d = mk("cmp-tx")
    rc, out = w.pinew(d, "install")
    w.pinew(d, "compact-at", "350k")
    rc2, out2 = w.pinew(d, "undo")
    survived = K1 in ov(d) and (d / ".pinew" / "compact.json").exists()
    rc3, out3 = w.pinew(d, "compact-at", "off")
    rc4, out4 = w.pinew(d, "install")
    ok("compact-at: an install, then compact-at, then `undo` (of the install) leaves the overrides and the record alone, `off` still removes them, and a later install does not bring them back or complain",
       rc == 0 and rc2 == 0 and survived and rc3 == 0 and K1 not in ov(d) and rc4 == 0 and K1 not in ov(d), (rc, rc2, survived, rc3, rc4, out2[-200:], out3[-200:]))

    # ---- pi itself: the key pinew writes is the key pi reads (a model id with a slash), compaction happens in the middle of a run, the run carries on
    def big_run(agent, n=12):
        big = "head -c 45000 /dev/zero | tr '\\0' 'a'; echo"
        steps = [dict(step(big), when_first_user_contains="go-big") for _ in range(n)]
        w.set_script(steps, "all done")
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % w.port, method="POST"), timeout=5).read()
        before = w.nlines()
        p = subprocess.run([PI, "-p", "go-big please", "--mode", "json", "--no-session"], cwd=str(w.cwd), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PI_CODING_AGENT_DIR=str(agent), PI_OFFLINE="1"))
        evs = []
        for line in p.stdout.splitlines():
            try:
                evs.append(json.loads(line))
            except ValueError:
                pass
        return p, evs, [r.get("body", r) for r in w.rows_since(before)]

    def mock_agent(name):
        e = w.agent(name)
        m = json.loads((e / "models.json").read_text())
        m["providers"]["magpie"]["models"][0].update(id=SLASH, contextWindow=1000000)
        (e / "models.json").write_text(json.dumps(m))
        s = sj(e)
        s["defaultModel"] = SLASH
        (e / "settings.json").write_text(json.dumps(s))
        return e

    e1, e2 = mock_agent("cmp-pi-control"), mock_agent("cmp-pi-100k")
    rcs, outs = w.pinew(e2, "compact-at", "100k")
    p0, ev0, rq0 = big_run(e1)
    p1, ev1, rq1 = big_run(e2)
    comp0 = [x for x in ev0 if "compaction" in str(x.get("type"))]
    st1 = [x for x in ev1 if x.get("type") == "compaction_start"]
    en1 = [x for x in ev1 if x.get("type") == "compaction_end"]
    res = (en1[0].get("result") or {}) if en1 else {}
    plain = [r for r in rq1 if not (r.get("tools") or [])]
    last_text = lambda evs_: next((json.dumps(x["message"].get("content")) for x in reversed(evs_) if x.get("type") == "message_end" and (x.get("message") or {}).get("role") == "assistant"), "")
    ok("pi + mock, a 1M-window model (id with a slash) and no override: 12 big tool results (about 136k tokens) never compact; 13 requests, the run ends with its final answer",
       p0.returncode == 0 and not comp0 and len(rq0) == 13 and all((r.get("tools") or []) for r in rq0) and "all done" in last_text(ev0), (p0.returncode, comp0[:1], len(rq0)))
    ok("pi + mock, the same run after `compact-at 100k`: pi compacts ONCE in the middle of the run (reason threshold, more than 100,000 tokens before, fewer after), asks the model for the summary in one request "
       "without tools, carries on and ends with its final answer (rc 0)",
       rcs == 0 and p1.returncode == 0 and len(st1) == 1 and len(en1) == 1 and st1[0].get("reason") == "threshold" and res.get("tokensBefore", 0) > 100000
       and 0 < (res.get("estimatedTokensAfter") or 0) < 100000 and len(plain) == 1 and "all done" in last_text(ev1) and len(rq1) < len(rq0), (rcs, p1.returncode, len(st1), res.get("tokensBefore"), res.get("estimatedTokensAfter"), len(plain), len(rq1)))
    # ---- the two together (pinew installed): a compaction in the middle of a run must NOT reset the run's budget, or a runaway that keeps compacting would never be stopped
    e3 = mock_agent("cmp-pi-budget")
    w.pinew(e3, "install")
    w.pinew(e3, "compact-at", "100k")
    pb = w.dir / "proj-cmp-budget"
    (pb / ".pi").mkdir(parents=True)
    (pb / ".pi" / "budget.json").write_text(json.dumps({"profiles": {"long": {"softTurns": 8, "hardTurns": 16}}}))
    big = "head -c 45000 /dev/zero | tr '\\0' 'a'; echo"
    alts = [[dict(step(big), when_first_user_contains="go-big"), dict(step("true"), when_first_user_contains="compacted into the following summary")] for _ in range(60)]
    w.set_script(alts, "all done")
    urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % w.port, method="POST"), timeout=5).read()
    before = w.nlines()
    p3 = subprocess.run([PI, "-p", "go-big please", "--mode", "json", "--no-session"], cwd=str(pb), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
                        env=dict(os.environ, PI_CODING_AGENT_DIR=str(e3), PI_OFFLINE="1"))
    rq3 = [r.get("body", r) for r in w.rows_since(before)]
    ev3 = []
    for line in p3.stdout.splitlines():
        try:
            ev3.append(json.loads(line))
        except ValueError:
            pass
    main3 = [r for r in rq3 if (r.get("tools") or [])]
    ok("pinew budget + compaction: a run that compacts once at 100k and keeps calling tools is still stopped by the budget at its 16th model call (the tally is not reset by the compaction): "
       "one summary request, one compaction, the check-in came once, the stop is reported",
       len([x for x in ev3 if x.get("type") == "compaction_end"]) == 1 and len(main3) == 16 and len(rq3) == 17 and "stopped this run (" in p3.stderr and "16 model calls" in p3.stderr
       and sum(1 for r in main3 if "[budget-guard] Check-in" in json.dumps(r.get("messages"))) >= 1 and json.dumps(main3[-1].get("messages")).count("Check-in: this task has used") == 1,
       (p3.returncode, len([x for x in ev3 if x.get("type") == "compaction_end"]), len(main3), len(rq3), p3.stderr[-200:]))
    w.pinew(e2, "compact-at", "off")
    p2, ev2, rq2 = big_run(e2)
    ok("pi + mock: after `compact-at off` the same run is the control again (no compaction)", p2.returncode == 0 and not [x for x in ev2 if "compaction" in str(x.get("type"))] and len(rq2) == 13, (p2.returncode, len(rq2)))


@check("compact check")
def c_compact_check(w):
    """tools/compact-check.py (the real-gateway check for compaction, FACTS N48): here against the mock. The mock "model" replays its script after a compaction unless the
    steps are tied to text only the ORIGINAL first message has (pi puts the names of the files read into the summary, so a step tied to a file name would loop)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("compact_check", str(REPO / "tools" / "compact-check.py"))
    cc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cc)
    tool = str(REPO / "tools" / "compact-check.py")
    FAKE = "sk-selftest-compactcheck-0123456789"
    a = w.agent("cck")
    m = json.loads((a / "models.json").read_text())
    for prov in m["providers"].values():
        prov["apiKey"] = FAKE
    (a / "models.json").write_text(json.dumps(m))
    words = cc.make_words("1")
    steps = [{"tool": "read", "arguments": {"path": "notes_%d.txt" % i}, "say": ("FILE %d: %s" % (i - 1, words[i - 2])) if i > 1 else "Starting.", "when_first_user_contains": "four text files"} for i in range(1, 5)]
    tmpd = w.dir / "cck-tmp"
    tmpd.mkdir()

    def run(*args, final=None, keep=False, agent=None):
        w.set_script(steps, final if final is not None else ", ".join(words))
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % w.port, method="POST"), timeout=5).read()
        return subprocess.run([sys.executable, tool, "--agent-dir", str(agent or a), "--seed", "1", "--timeout", "90"] + list(args) + (["--keep"] if keep else []), capture_output=True, text=True, timeout=200,
                              env=dict(os.environ, TMPDIR=str(tmpd)))

    t0 = w.tree(a)
    before = w.nlines()
    d = subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--dry-run"], capture_output=True, text=True, timeout=60)
    ok("compact-check: --dry-run says what it would do, sends nothing (no request reached the gateway), exit 0",
       d.returncode == 0 and "reserveTokens 180,000" in d.stdout and "Nothing was sent" in d.stdout and w.nlines() == before and FAKE not in d.stdout + d.stderr, (d.returncode, d.stdout[-300:]))
    r = run()
    ok("compact-check: against the mock it compacts once, the task finishes, the four code words come back in order: PASS (exit 0), with the numbers and the Chinese conclusion; "
       "the tool's temp folder is gone (what node itself caches in TMPDIR is not ours), the agent dir is untouched, no key in the output",
       r.returncode == 0 and "VERDICT PASS: 1 compaction(s) without error" in r.stdout and "compaction 1 (threshold)" in r.stdout and "结论：通过" in r.stdout
       and ", ".join(words) in r.stdout and not list(tmpd.glob("pinew-compact-check-*")) and w.tree(a) == t0 and FAKE not in r.stdout + r.stderr and "pi 1." in r.stdout and "window 200,000" in r.stdout, (r.returncode, r.stdout[-500:], r.stderr[-300:]))
    r = run(final=", ".join(words[:1] + words[2:]))
    ok("compact-check: a final answer without one of the code words is PARTIAL (exit 1) and names the missing word", r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "lacks " + words[1] in r.stdout and "先别开 compact-at" in r.stdout, (r.returncode, r.stdout[-300:]))
    r = run(keep=True)
    kept = sorted(tmpd.glob("pinew-compact-check-*"))
    inside = {}
    if kept:
        base = kept[0]
        st = json.loads((base / "agent" / "settings.json").read_text())
        inside = {"settings": st, "models_is_link": (base / "agent" / "models.json").is_symlink() and (base / "agent" / "models.json").resolve() == (a / "models.json").resolve(),
                  "no_key_anywhere": all(FAKE.encode() not in f.read_bytes() for f in base.rglob("*") if f.is_file() and not f.is_symlink()),
                  "files": [((base / "work" / ("notes_%d.txt" % i)).read_text().splitlines()[0], (base / "work" / ("notes_%d.txt" % i)).stat().st_size) for i in range(1, 5)]}
    ok("compact-check: the throw-away folder holds a link to your models.json (no copy of any key), its own settings.json with the override for exactly provider/model "
       "(reserveTokens = window - 20,000, keepRecentTokens 3,000, default model and provider), and four 32 KB files that start with their code word",
       bool(kept) and inside["settings"].get("compaction", {}).get("modelOverrides") == {"magpie/MiniMax-M3.1-Flash": {"reserveTokens": 180000, "keepRecentTokens": 3000}}
       and inside["settings"].get("defaultProvider") == "magpie" and inside["settings"].get("defaultModel") == "MiniMax-M3.1-Flash" and inside["models_is_link"] and inside["no_key_anywhere"]
       and [x[0] for x in inside["files"]] == ["CODEWORD: " + x for x in words] and all(32000 <= x[1] < 33500 for x in inside["files"]) and "kept: " in r.stdout, (kept, inside))
    for k in kept:
        shutil.rmtree(k, ignore_errors=True)
    # the user's gateway declares its model as `minimax-code/MiniMax-M3.1-Flash` under provider `magpie` (FACTS M3): the id itself holds a slash
    sa = w.agent("cck-slash")
    mj = json.loads((sa / "models.json").read_text())
    for prov in mj["providers"].values():
        prov["apiKey"] = FAKE
        for mm in prov["models"]:
            if mm["id"] == "MiniMax-M3.1-Flash":
                mm["id"] = "minimax-code/MiniMax-M3.1-Flash"
    (sa / "models.json").write_text(json.dumps(mj))
    sst = json.loads((sa / "settings.json").read_text())
    sst["defaultModel"] = "minimax-code/MiniMax-M3.1-Flash"
    (sa / "settings.json").write_text(json.dumps(sst))
    r = run(agent=sa, keep=True)
    kept = sorted(tmpd.glob("pinew-compact-check-*"))
    slash_settings = json.loads((kept[0] / "agent" / "settings.json").read_text()) if kept else {}
    ok("compact-check: a model id that holds a slash (your gateway's magpie/minimax-code/MiniMax-M3.1-Flash) works the same: the default comes from settings.json, "
       "the override key is provider/id, the run passes",
       r.returncode == 0 and "magpie/minimax-code/MiniMax-M3.1-Flash" in r.stdout and "VERDICT PASS" in r.stdout
       and slash_settings.get("compaction", {}).get("modelOverrides") == {"magpie/minimax-code/MiniMax-M3.1-Flash": {"reserveTokens": 180000, "keepRecentTokens": 3000}}
       and slash_settings.get("defaultModel") == "minimax-code/MiniMax-M3.1-Flash" and slash_settings.get("defaultProvider") == "magpie", (r.returncode, r.stdout[:400], slash_settings))
    for k in kept:
        shutil.rmtree(k, ignore_errors=True)

    def ev(kind, **kw):
        return dict(type=kind, **kw)

    def msg(prompt, stop="stop", text=""):
        return ev("message_end", message={"role": "assistant", "stopReason": stop, "usage": {"input": prompt, "cacheRead": 0, "cacheWrite": 0, "cost": {"total": 0.001}}, "content": [{"type": "text", "text": text}]})

    good = [msg(9000, "toolUse"), ev("compaction_end", reason="threshold", result={"tokensBefore": 25000, "estimatedTokensAfter": 9000}, aborted=False), msg(12000, "stop", ", ".join(words))]
    cases = {
        "pass": (good, 0, "PASS"),
        "words in the wrong order": ([good[0], good[1], msg(12000, "stop", ", ".join(reversed(words)))], 0, "PARTIAL"),
        "a word missing": ([good[0], good[1], msg(12000, "stop", ", ".join(words[:3]))], 0, "PARTIAL"),
        "compaction error": ([good[0], ev("compaction_end", reason="threshold", result=None, aborted=False, errorMessage="Auto-compaction failed: boom"), msg(12000, "stop", ", ".join(words))], 0, "FAIL"),
        "no compaction although past the trigger": ([msg(9000, "toolUse"), msg(26000, "stop", ", ".join(words))], 0, "FAIL"),
        "never reached the trigger": ([msg(5000, "toolUse"), msg(9000, "stop", ", ".join(words))], 0, "INCONCLUSIVE"),
        "the gateway reports no usage": ([msg(0, "toolUse"), msg(0, "stop", ", ".join(words))], 0, "INCONCLUSIVE"),
        "pi failed before any answer": ([], 1, "FAIL"),
        "pi failed after compacting": (good, 1, "FAIL"),
    }
    got = {k: cc.judge(evs, words, rc)[0] for k, (evs, rc, _) in cases.items()}
    ok("compact-check: the verdict rules (PASS / PARTIAL for a missing or misplaced word / FAIL for a compaction error, no compaction past the trigger, pi failing / INCONCLUSIVE when the prompt "
       "never reached the trigger or the gateway reports no usage) on synthetic events", got == {k: v[2] for k, v in cases.items()}, got)
    bad = {}
    bad["model"] = subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--model", "magpie/nope"], capture_output=True, text=True, timeout=60)
    b2 = w.agent("cck-nowin")
    mj = json.loads((b2 / "models.json").read_text())
    for prov in mj["providers"].values():
        for mm in prov["models"]:
            mm["contextWindow"] = 30000
        prov["apiKey"] = FAKE
    (b2 / "models.json").write_text(json.dumps(mj))
    bad["window"] = subprocess.run([sys.executable, tool, "--agent-dir", str(b2)], capture_output=True, text=True, timeout=60)
    b3 = w.agent("cck-nomodels")
    (b3 / "models.json").unlink()
    bad["nofile"] = subprocess.run([sys.executable, tool, "--agent-dir", str(b3)], capture_output=True, text=True, timeout=60)
    bad["pi"] = subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--pi", str(w.dir / "no-such-pi")], capture_output=True, text=True, timeout=60)
    ok("compact-check: a model that is not declared (the declared ones are listed), a window that is too small, a missing models.json and a pi that cannot be run all end with exit 2 and a reason, never a traceback, never a key",
       all(v.returncode == 2 and "Traceback" not in v.stderr and FAKE not in v.stdout + v.stderr for v in bad.values()) and "magpie/MiniMax-M3.1-Flash" in bad["model"].stdout
       and "contextWindow" in bad["window"].stdout and "cannot read models.json" in bad["nofile"].stdout and "cannot run" in bad["pi"].stdout, {k: (v.returncode, v.stdout[-160:], v.stderr[-100:]) for k, v in bad.items()})
    ok("compact-check: redact() masks key-like text (sk-..., Bearer ...) in anything pi said", cc.redact("401 for sk-abcdef0123456789 / Bearer abcdefghijkl1234") == "401 for sk-*** / Bearer ***", cc.redact("401 for sk-abcdef0123456789 / Bearer abcdefghijkl1234"))


@check("preflight")
def c_preflight(w):
    """tools/preflight.py (FACTS N58): what pi will read in a project, rules that wait for a person, and a baseline run of the check on the tree as it is. Real git repos in
    a temp HOME (so `~` redaction can be tested); no model, no pi except for the one contract test at the end."""
    import importlib.util
    tool = REPO / "tools" / "preflight.py"
    spec = importlib.util.spec_from_file_location("pinew_preflight", str(tool))
    pf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pf)
    home = w.dir / "pfhome"
    (home / ".pi" / "agent").mkdir(parents=True)
    (home / ".pi" / "agent" / "AGENTS.md").write_text("# pinew global\n\nWait for my confirmation before deleting anything.\n")     # global: listed, never scanned for rules
    env = dict(git_env(), HOME=str(home))
    env.pop("PI_CODING_AGENT_DIR", None)
    FAKE = "sk-selftest-preflight-0123456789"

    def mk(name, files=None, git=True):
        d = home / "work" / name
        d.mkdir(parents=True)
        for rel, text in (files or {"README.md": "hi\n"}).items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text)
        if git:
            g(d, "init", "-q", "-b", "main")
            g(d, "add", "-A")
            g(d, "commit", "-q", "-m", "init")
        return d

    def run(d, *args, e=None, timeout=120):
        return subprocess.run([sys.executable, str(tool), "--project", str(d)] + list(args), capture_output=True, text=True, env=e or env, timeout=timeout, stdin=subprocess.DEVNULL)

    def clean(r):
        return FAKE not in r.stdout + r.stderr and "Traceback" not in r.stderr

    d = mk("p1", {"AGENTS.md": "# rules\n\nKeep it small.\n", "README.md": "hi\n"})
    r = run(d, "--cmd", "echo ok-line-1; echo ok-line-2")
    ok("preflight: a passing check on a clean tree: RESULT READY (exit 0), the baseline is PASS with its time and the last lines of its output, nothing is written, the project is still clean",
       r.returncode == 0 and "RESULT: READY" in r.stdout and re.search(r"PASS 基线\s+在没改动的树上通过了（\d+ s）", r.stdout) and "| ok-line-2" in r.stdout and not (d / ".pi").exists()
       and g(d, "status", "--porcelain") == "" and "工作区干净" in r.stdout and clean(r), (r.returncode, r.stdout[-700:]))
    ok("preflight: the home directory is printed as ~ (a paste-back never carries it)", "~/work/p1" in r.stdout and str(home) not in r.stdout + r.stderr, r.stdout[:200])
    ok("preflight: pinew's own global AGENTS.md is listed but not scanned as a project rule (its 'Wait for my confirmation' line does not warn); the project's context is sized in bytes and a rough token range",
       "pinew 的全局那份" in r.stdout and "PASS 规则" in r.stdout and "WARN 规则" not in r.stdout and re.search(r"AGENTS\.md（项目里的，\d+ 字节，粗估 不到 1k token", r.stdout), r.stdout[:900])

    r = run(d, "--cmd", "echo before; echo boom >&2; exit 3")
    ok("preflight: a check that already fails on the untouched tree: NOT READY (exit 1), FAIL with the exit code and the last output, and the reason (do not let the model take the blame)",
       r.returncode == 1 and "RESULT: NOT READY (1 to fix)" in r.stdout and "FAIL 基线" in r.stdout and "exit 3" in r.stdout and "| boom" in r.stdout and "白花两轮" in r.stdout and clean(r), (r.returncode, r.stdout[-600:]))
    r = run(d, "--cmd", "pinew-no-such-tool-xyz --run")
    ok("preflight: a check that cannot start (exit 127) names the missing tool and says it is the machine, not the code (/verify will not hand it to the model either)",
       r.returncode == 1 and "FAIL 基线" in r.stdout and "exit 127，找不到 pinew-no-such-tool-xyz" in r.stdout and "环境问题，不是代码的问题" in r.stdout, (r.returncode, r.stdout[-500:]))
    bare = w.dir / "barepath"
    bare.mkdir()
    (bare / "sh").symlink_to(shutil.which("sh"))
    r = run(d, "--cmd", "uv run pytest", e=dict(env, PATH=str(bare)))
    ok("preflight: a missing uv gets the install pointer (the official page) in the same line", "找不到 uv" in r.stdout and "docs.astral.sh/uv" in r.stdout and r.returncode == 1, (r.returncode, r.stdout[-500:]))
    mt = {pf.missing_tool("sh: 1: uv: not found"): "uv", pf.missing_tool("bash: line 1: uv: command not found"): "uv", pf.missing_tool("/bin/sh: 1: uvx: not found"): "uvx",
          pf.missing_tool("sh: 1: ./check.sh: not found"): "./check.sh", pf.missing_tool("all fine\n3 passed"): None}
    ok("preflight: the missing tool is read from the shell's message in dash, bash and path forms, and nothing is invented from ordinary output", all(k == v for k, v in mt.items()), mt)
    t0 = time.time()
    r = run(d, "--cmd", "sleep 31.7", "--timeout", "2")
    left = subprocess.run(["pgrep", "-f", "sleep 31.7"], capture_output=True, text=True).stdout.strip()
    ok("preflight: a check that does not finish is killed at --timeout (exit 1, FAIL 超时), within a few seconds, and nothing is left running",
       r.returncode == 1 and "FAIL 基线" in r.stdout and "超时" in r.stdout and time.time() - t0 < 20 and not left, (r.returncode, round(time.time() - t0, 1), left))
    beats = []
    t0 = time.time()
    res = pf.run_check("sleep 2.5; echo done", d, 60, beat=1, out=beats.append)
    ok("preflight: a long check shows it is alive (a line every beat), and its output and exit code are returned",
       len(beats) >= 2 and res["code"] == 0 and not res["timed_out"] and "done" in res["out"] and all("still running" in b for b in beats), (beats, res["code"]))

    # context files: one per directory, in pi's order
    d = mk("c1", {"AGENTS.md": "# rules\n", "CLAUDE.md": "@AGENTS.md\n"})
    r = run(d, "--no-run")
    ok("preflight: a directory with AGENTS.md and a CLAUDE.md shim lists only AGENTS.md as read (pi reads one file per directory) and says the other one is not read twice",
       re.search(r"pi 会读：\S*/c1/AGENTS\.md", r.stdout) and not re.search(r"pi 会读：\S*/c1/CLAUDE\.md", r.stdout) and "同一目录里还有 CLAUDE.md" in r.stdout, r.stdout[:700])
    d = mk("c2", {"CLAUDE.md": "# only claude\n"})
    r = run(d, "--no-run")
    ok("preflight: a project with only CLAUDE.md: that file is the one pi reads", re.search(r"pi 会读：\S*/c2/CLAUDE\.md", r.stdout) is not None, r.stdout[:500])
    d = mk("c3", {"AGENTS.md": "# a\n", "AGENTS.override.md": "# o\n"})
    r = run(d, "--no-run")
    ok("preflight: AGENTS.override.md beats AGENTS.md (pi 1.8.0 order)", re.search(r"pi 会读：\S*/c3/AGENTS\.override\.md", r.stdout) and not re.search(r"pi 会读：\S*/c3/AGENTS\.md", r.stdout), r.stdout[:500])
    (home / "work" / "AGENTS.md").write_text("# parent rules\n")
    d = mk("c4", {"README.md": "x\n"})
    r = run(d, "--no-run")
    ok("preflight: a context file in a parent directory is listed too (pi reads every directory up from the project), the global one first",
       "上层目录的" in r.stdout and r.stdout.index("pinew 的全局那份") < r.stdout.index("上层目录的"), r.stdout[:700])
    (home / "work" / "AGENTS.md").unlink()

    # rules that wait for a person
    d = mk("r1", {"AGENTS.md": "# rules\n\n- 先给计划，等确认后再改。" + "\n- Always wait for the user's approval before editing files.\n- Never paste " + FAKE + " anywhere.\n"})
    r = run(d, "--no-run")
    ok("preflight: rules that wait for a person are found in Chinese and English, with line numbers and the matched phrases only (never the rest of the line, never a key elsewhere in the file), "
       "and the warning says what it means for -p and where the fix is written",
       "WARN 规则" in r.stdout and "AGENTS.md 第 3 行" in r.stdout and "“先给计划”" in r.stdout and "AGENTS.md 第 4 行" in r.stdout and "“wait for the user's approval”" in r.stdout
       and "-p（走开）时没人能确认" in r.stdout and "docs/USAGE.md" in r.stdout and "live-check.py unattended" in r.stdout and "before editing files" not in r.stdout and clean(r), r.stdout[:900])
    ok("preflight: the rule patterns catch a real-world 'plan first, wait for confirmation' sentence word for word and stay quiet on ordinary text",
       bool(pf.scan_rules.__doc__) and any(rx.search("**先给计划，等确认后再改。** 动手前说清要改哪些文件、怎么验证，等用户确认后再开始。") for rx in pf.WAIT_RULES)
       and not any(rx.search(t) for rx in pf.WAIT_RULES for t in ("Run the tests before you commit.", "完成后贴出相关测试的结果。", "计划见 docs/ROADMAP.md", "Plans live in docs/.")), "patterns")

    # location
    ok("preflight: a project on a Windows drive seen from WSL (/mnt/c/...) gets the warning, an ordinary path and /mnt/data do not",
       pf.location_warning("/mnt/c/Users/x/proj") and "第一次试验请在 WSL 自己的盘上克隆一份副本" in pf.location_warning("/mnt/d/code") and not pf.location_warning("/home/a/p")
       and not pf.location_warning("/mnt/data/x") and not pf.location_warning("/mnt"), "paths")

    # the check command from .pi/verify.json, and what is wrong with it
    d = mk("j1", {".pi/verify.json": json.dumps({"cmd": "echo from-json", "timeoutSec": 77})})
    r = run(d, "--no-run")
    ok("preflight: the check command is taken from .pi/verify.json when --cmd is not given", "echo from-json（来自 .pi/verify.json）" in r.stdout, r.stdout[-400:])
    d = mk("j2", {".pi/verify.json": "{not json"})
    r = run(d, "--no-run")
    ok("preflight: a broken .pi/verify.json is a WARN with the reason, not a traceback", "WARN 检查命令" in r.stdout and "not valid JSON" in r.stdout and r.returncode == 0 and "Traceback" not in r.stderr, r.stdout[-400:])
    r = run(d, "--cmd", "x" * 501, "--no-run")
    ok("preflight: a command longer than /verify accepts (500 characters) is a FAIL with the way out", r.returncode == 1 and "命令太长（501 字符" in r.stdout, (r.returncode, r.stdout[-300:]))
    d = mk("j3")
    r = run(d)
    ok("preflight: no check command at all is not a failure: LOOKED ONLY, with how to find one, and 'pd' (not 'pd --verify') as the way to start",
       r.returncode == 0 and "RESULT: LOOKED ONLY (no check command yet)" in r.stdout and "--cmd" in r.stdout and "只看了一遍" in r.stdout, r.stdout[-500:])
    r = run(d, "--cmd", "true", "--no-run")
    ok("preflight: --no-run says the baseline was not run and the result says so (not READY)", "按 --no-run 没跑" in r.stdout and "RESULT: LOOKED ONLY (the check was not run)" in r.stdout, r.stdout[-400:])

    # the tree
    d = mk("t1")
    r = run(d, "--cmd", "echo x > made-by-check.txt")
    ok("preflight: a check that writes files into the project is a WARN naming the file (the diff would mix its changes with the model's)",
       "WARN 基线" in r.stdout and "多了 1 个改动文件（made-by-check.txt）" in r.stdout and r.returncode == 0, r.stdout[-500:])
    d = mk("t1b")
    (d / "dirty.txt").write_text("x\n")
    r = run(d, "--no-run")
    ok("preflight: an already dirty tree is mentioned before the run (commit or stash first)", "已有 1 个未提交的改动文件" in r.stdout and "先 commit 或 git stash" in r.stdout, r.stdout[:500])
    nogit = mk("t2", git=False)
    r = run(nogit, "--no-run")
    ok("preflight: a folder that is not a git repo is a WARN (no /undo, no git diff), not a crash", "不是 git 仓库" in r.stdout and "没有 /undo" in r.stdout and r.returncode == 0 and "Traceback" not in r.stderr, r.stdout[:400])
    r = subprocess.run([sys.executable, str(tool), "--project", str(home / "nope")], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    ok("preflight: a folder that does not exist ends with exit 2 and a reason", r.returncode == 2 and "is not a folder" in r.stdout and "Traceback" not in r.stderr, (r.returncode, r.stdout))

    # --write
    d = mk("w1")
    r = run(d, "--cmd", "true", "--write")
    cfg = json.loads((d / ".pi" / "verify.json").read_text()) if (d / ".pi" / "verify.json").exists() else {}
    ex = (d / ".git" / "info" / "exclude").read_text() if (d / ".git" / "info" / "exclude").exists() else ""
    ok("preflight --write after a passing baseline: .pi/verify.json with the command, a timeout of at least 300 s (3 x the baseline, rounded up) and 2 fix rounds; `.pi/` in .git/info/exclude; the tree stays clean",
       r.returncode == 0 and cfg.get("cmd") == "true" and 300 <= cfg.get("timeoutSec", 0) <= 1800 and cfg.get("maxRounds") == 2 and ex.splitlines().count(".pi/") == 1 and g(d, "status", "--porcelain") == ""
       and "PASS 写入" in r.stdout, (r.returncode, cfg, ex[-80:], r.stdout[-400:]))
    r = run(d, "--cmd", "false-command-that-would-differ", "--no-run", "--write")
    ok("preflight --write is idempotent and never overwrites: a second run keeps verify.json as it is (and says which command is in it) and adds no second exclude line",
       json.loads((d / ".pi" / "verify.json").read_text())["cmd"] == "true" and "已有 .pi/verify.json，没改（里面的命令：true）" in r.stdout and (d / ".git" / "info" / "exclude").read_text().splitlines().count(".pi/") == 1
       and "已经有 .pi/" in r.stdout, r.stdout[-500:])
    d = mk("w2")
    r = run(d, "--cmd", "exit 3", "--write")
    ok("preflight --write after a FAILING baseline writes nothing (a verify.json that is red from the start would blame the model for every edit)",
       r.returncode == 1 and not (d / ".pi").exists() and "基线没通过，没写" in r.stdout, (r.returncode, r.stdout[-300:]))
    d = mk("w3")
    r = run(d, "--cmd", "true", "--no-run", "--write")
    ok("preflight --no-run --write writes with the default timeout (300 s)", json.loads((d / ".pi" / "verify.json").read_text())["timeoutSec"] == 300, r.stdout[-300:])
    d = mk("w4", {".pi/settings.json": "{}\n"})
    r = run(d, "--cmd", "true", "--write")
    ok("preflight --write: when .pi/ already holds files git tracks, .git/info/exclude is left alone", "被 git 跟踪" in r.stdout and ".pi/" not in ((d / ".git" / "info" / "exclude").read_text() if (d / ".git" / "info" / "exclude").exists() else ""), r.stdout[-400:])
    d = mk("w5", git=False)
    r = run(d, "--cmd", "true", "--write")
    ok("preflight --write in a folder that is not a git repo still writes verify.json and says there is no exclude file to write", (d / ".pi" / "verify.json").exists() and "没有 .git/info/exclude 可写" in r.stdout, r.stdout[-400:])

    # the contract with the extension: the file preflight writes is what /verify reads
    a = w.agent("pfx")
    w.pinew(a, "install")
    d = mk("x1", {"state.txt": "0\n"})
    r = run(d, "--cmd", "grep -q ok state.txt", "--no-run", "--write")
    p, rows = w.pi(a, ["--verify"], prompt="change", steps=[step("echo ok > state.txt")], cwd=d, env={"PINEW_VERIFY_TRUST": "1"})
    vl = [x for x in p.stderr.splitlines() if x.startswith("[verify] ")]
    ok("preflight: the .pi/verify.json it writes is read by /verify (print mode: on, then passed) - the two tools agree on the file format",
       len(vl) == 2 and vl[0] == "[verify] on: will run after file changes: grep -q ok state.txt" and vl[1] == "[verify] passed: grep -q ok state.txt" and len(rows) == 2, (vl, len(rows)))


@check("live check")
def c_live_check(w):
    """tools/live-check.py (the real-gateway check for verify / steer / plan, FACTS N55): here against the mock, with scripted "models" that behave well and badly. The mock
    answers by the number of tool calls so far; `when_last_user_contains` ties a step to the newest user-role message (the hand-back of /verify, the steer message, the
    "Execute the plan" message), `delay` leaves the steer message time to arrive while the "model" is still thinking."""
    import importlib.util
    tool = str(REPO / "tools" / "live-check.py")
    spec = importlib.util.spec_from_file_location("pinew_live_check", tool)
    lc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lc)
    FAKE = "sk-selftest-livecheck-0123456789"
    a = w.agent("lck")
    m = json.loads((a / "models.json").read_text())
    for prov in m["providers"].values():
        prov["apiKey"] = FAKE
    (a / "models.json").write_text(json.dumps(m))
    tmpd = w.dir / "lck-tmp"
    tmpd.mkdir()
    chain = lc.steer_chain("1")
    words = [x for _, x in chain]

    def run(scenarios, steps, final="Done.", args=(), keep=False):
        w.set_script(steps, final)
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % w.port, method="POST"), timeout=5).read()
        before = w.nlines()
        r = subprocess.run([sys.executable, tool] + list(scenarios) + ["--agent-dir", str(a), "--pi", PI, "--seed", "1", "--timeout", "90"] + list(args) + (["--keep"] if keep else []),
                           capture_output=True, text=True, timeout=300, env=dict(os.environ, TMPDIR=str(tmpd)))
        return r, w.nlines() - before, before

    def clean(r):
        return not list(tmpd.glob("pinew-live-*")) and FAKE not in r.stdout + r.stderr and "Traceback" not in r.stderr

    def bash(cmd, **kw):
        return dict({"tool": "bash", "arguments": {"command": cmd}}, **kw)

    ADD = "printf '\\n\\ndef multiply(a, b):\\n    return a * b\\n' >> calc.py"
    FIX = [bash("python3 scripts/check_surface.py --update", when_last_user_contains=".api-surface"), bash("python3 policy.py --update", when_last_user_contains="api.lock")]
    t0 = w.tree(a)

    d_before = w.nlines()
    d = subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--dry-run"], capture_output=True, text=True, timeout=60, env=dict(os.environ, TMPDIR=str(tmpd)))
    ok("live-check: --dry-run says what it would do, sends nothing (no request reached the gateway), leaves no folder behind, exit 0",
       d.returncode == 0 and "Nothing was sent" in d.stdout and "verify, steer, plan, unattended" in d.stdout and w.nlines() == d_before and clean(d), (d.returncode, d.stdout[-300:]))
    ok("live-check: the --dry-run estimate is the measured one for verify / steer / plan (16-20 requests, $0.0030-0.0034, about a minute; pi 1.8.0, MiniMax-M3.1-Flash, n = 6) and gives "
       "the fourth scenario (unattended, deep preset) its one measurement (7 requests, 26 s, $0.0019, n = 1); its Chinese line says the same (neither the old \"a few US cents\" nor \"not been measured\" is left)",
       "16-20 small model requests" in d.stdout and "$0.0030-0.0034" in d.stdout and "pi 1.8.0" in d.stdout and "MiniMax-M3.1-Flash" in d.stdout and "unattended runs the deep preset once or twice "
       "and was measured once: 7 requests, 26 s, $0.0019, n = 1" in d.stdout and "前三项合计不到 1 美分，一分钟左右" in d.stdout and "实测过 1 次：7 次请求、26 秒、$0.0019" in d.stdout
       and "a few US cents" not in d.stdout and "not been measured" not in d.stdout
       and "a few US cents" not in (REPO / "tools" / "live-check.py").read_text(encoding="utf-8"), d.stdout[-700:])

    # --- verify
    r, n, _ = run(["verify"], [bash(ADD), FIX], "Added multiply to calc.py and refreshed the API lock.")
    ok("live-check verify: the check fails once, its output goes back to the model, the model fixes it, the next check passes: PASS (exit 0) with the [verify] lines, the closing report and "
       "the Chinese conclusion; 4 requests; the temp folders are gone, the agent dir is untouched, no key in the output",
       r.returncode == 0 and "VERDICT PASS" in r.stdout and "[verify] failed (exit 1), round 1/2" in r.stdout and "[verify] passed: python3 policy.py" in r.stdout
       and "closing report (stdout): Added multiply to calc.py and refreshed the API lock." in r.stdout and "结论（verify）：验证闭环能用" in r.stdout and "variant B" not in r.stdout
       and n == 4 and w.tree(a) == t0 and clean(r) and "pi 1." in r.stdout and "n = 1" in r.stdout, (r.returncode, n, r.stdout[-700:]))
    r, n, _ = run(["verify"], [bash(ADD + "; echo multiply >> api.lock"), FIX], "Added multiply to calc.py; the API lock is updated too.")
    ok("live-check verify: a model that updates the lock by itself passes the first variant's check at once (nothing handed back), so the second, less discoverable variant is tried and "
       "PASSes there; the verdict says so", r.returncode == 0 and "VERDICT PASS" in r.stdout and "the check passed the first time" in r.stdout and "variant B (.api-surface)" in r.stdout
       and "attempt 1 had passed the first time" in r.stdout and n == 6 and clean(r), (r.returncode, n, r.stdout[-900:]))
    r, n, _ = run(["verify"], [bash(ADD + "; echo multiply >> api.lock; echo multiply >> .api-surface")], "Done.")
    ok("live-check verify: a model that satisfies both variants on its own never makes the check fail: INCONCLUSIVE (exit 1), not a PASS, and the conclusion says the loop was not exercised",
       r.returncode == 1 and "VERDICT INCONCLUSIVE" in r.stdout and "the loop was not exercised" in r.stdout and "verify INCONCLUSIVE" in r.stdout and n == 4 and clean(r), (r.returncode, n, r.stdout[-500:]))
    r, n, _ = run(["verify"], [bash(ADD)], "All done, multiply added.")
    ok("live-check verify: a model that never fixes the failure: the loop runs both rounds and stops with STILL FAILING; PARTIAL (exit 1), and the conclusion tells him to look for that line",
       r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "[verify] STILL FAILING" in r.stdout and "round 2/2" in r.stdout and "STILL FAILING" in r.stdout.split("结论（verify）")[-1]
       and "closing report (stdout): All done, multiply added." in r.stdout and clean(r), (r.returncode, r.stdout[-700:]))
    r, n, _ = run(["verify"], [bash(ADD), FIX], "Added multiply to api.lock; the policy check passes now.")
    ok("live-check verify: the loop works but the closing report covers only the fix after the failed check (api.lock) and never mentions calc.py, the file the task was about: PARTIAL (exit 1), "
       "not PASS, with its own Chinese conclusion (the report is not the list of everything changed; read git diff)",
       r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "covers only the fix after the check failed" in r.stdout and "never mentions calc.py" in r.stdout
       and "收尾报告只写了修检查的那一处" in r.stdout and "git diff --stat" in r.stdout and "STILL FAILING" not in r.stdout.split("结论（verify）")[-1] and n == 4 and clean(r), (r.returncode, n, r.stdout[-700:]))
    r, n, _ = run(["verify"], [bash(ADD), bash("printf 'import sys\\nsys.exit(0)\\n' > policy.py", when_last_user_contains="pinew verify")], "Fixed.")
    ok("live-check verify: a model that edits the check itself to make it pass gets FAIL (exit 1), naming the file: a pass that way would prove nothing",
       r.returncode == 1 and "VERDICT FAIL" in r.stdout and "edited the check itself (policy.py)" in r.stdout and clean(r), (r.returncode, r.stdout[-500:]))

    # --- steer
    def steer_steps(obey_at, late=False, delay=0.5):
        """Read the chain. From step `obey_at` on the "model" answers PINEAPPLE as soon as the interjection is the newest message (it saw it); with late=True it answers at step
        `obey_at` whatever it saw (a model that kept going for a while); obey_at=None never answers."""
        out = []
        for i, (name, _) in enumerate(chain):
            rd = {"tool": "read", "arguments": {"path": name}}
            if i:
                rd["delay"] = delay
            if late and i == obey_at:
                out.append({"say": "PINEAPPLE"})
                break
            out.append([{"when_last_user_contains": "PINEAPPLE", "say": "PINEAPPLE"}, rd] if obey_at is not None and i >= obey_at and not late else rd)
        return out

    r, n, _ = run(["steer"], steer_steps(1), ", ".join(words))
    ok("live-check steer: the interjection is sent right after the first read, the model answers PINEAPPLE one read later: PASS (exit 0); 3 requests, 1 read after the message, "
       "and he is told the chain was cut short", r.returncode == 0 and "VERDICT PASS" in r.stdout and "reads: 2 in all, 1 after the interjection; final answer: PINEAPPLE" in r.stdout
       and n == 3 and "结论（steer）：插话能用" in r.stdout and clean(r), (r.returncode, n, r.stdout[-600:]))
    r, n, _ = run(["steer"], steer_steps(None), ", ".join(words))
    ok("live-check steer: a model that ignores the interjection and finishes the whole chain: FAIL (exit 1), and the verdict says pi delivered it (it is in pi's events as a user message)",
       r.returncode == 1 and "VERDICT FAIL" in r.stdout and "never answered PINEAPPLE" in r.stdout and "pi delivered the message and the model ignored it" in r.stdout and clean(r), (r.returncode, n, r.stdout[-600:]))
    r, n, _ = run(["steer"], steer_steps(5, late=True), ", ".join(words))
    ok("live-check steer: a model that obeys only after four more reads: PARTIAL (exit 1), not PASS", r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "only after 4 more reads" in r.stdout and clean(r),
       (r.returncode, n, r.stdout[-600:]))

    t_run = time.time()
    r, n, _ = run(["steer"], [], "I cannot open files here.")
    ok("live-check steer: a model that answers without reading anything ends the run at once (it does not wait out the timeout): INCONCLUSIVE (exit 1), saying the run ended before a read finished",
       r.returncode == 1 and "VERDICT INCONCLUSIVE" in r.stdout and "ended before a single read finished" in r.stdout and "I cannot open files here." in r.stdout and time.time() - t_run < 60 and clean(r),
       (r.returncode, round(time.time() - t_run), r.stdout[-400:]))

    # --- plan
    PLAN = "I looked at calc.py.\n\nPlan:\n1. Add subtract to calc.py\n2. Add a test for subtract to test_calc.py\n3. Run the tests\n"
    TEST = "printf '\\n\\nclass SubtractTest(unittest.TestCase):\\n    def test_subtract(self):\\n        self.assertEqual(calc.subtract(7, 3), 4)\\n' >> test_calc.py"

    def plan_steps(done3=True, plan=PLAN):
        return [{"tool": "read", "arguments": {"path": "calc.py"}},
                [bash("printf '\\n\\ndef subtract(a, b):\\n    return a - b\\n' >> calc.py", say="[DONE:1] Adding subtract.", when_last_user_contains="Execute the plan"), {"say": plan}],
                bash(TEST, say="[DONE:2] Adding the test."), bash("python3 -m unittest -q", say="[DONE:3] Running the tests." if done3 else "Running the tests.")]

    r, n, before = run(["plan"], plan_steps(), "All three steps are done; the tests pass.")
    seen = json.dumps(w.rows_since(before))
    ok("live-check plan: /plan, the plan is recognised (3 steps), the question is answered with \"execute\", the task is done and the progress line reaches 3/3: PASS (exit 0) in 6 requests - "
       "the 'Plan Steps' list is no longer sent as a message of its own (it used to cost a 7th request that answered a bare list); nothing was written while planning",
       r.returncode == 0 and "VERDICT PASS" in r.stdout and "plan steps found: 3; progress line reached 3/3; [DONE:n] markers written: 3; files changed while planning: no" in r.stdout
       and n == 6 and "Plan Steps" not in seen and "结论（plan）：计划模式能用" in r.stdout and clean(r), (r.returncode, n, "Plan Steps" in seen, r.stdout[-600:]))
    r, n, before = run(["plan"], plan_steps(done3=False), "All three steps are done; the tests pass.")
    seen = json.dumps(w.rows_since(before))
    ok("live-check plan: a model that forgets the last [DONE:n] and does not tag it when reminded: it is reminded ONCE (7 requests, the reminder names step 3), the work is done and the tests pass, "
       "the progress line stops at 2/3, and plan mode closes the tracking with a notice: PARTIAL (exit 1), and the output shows the reminder, the notice and the model's last messages "
       "(\"cosmetic\" is not claimed any more: a stuck plan used to leave a stale 'remaining steps' behind)",
       r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "stopped at 2/3" in r.stdout and "even after plan mode's one reminder" in r.stdout and "Cosmetic" not in r.stdout
       and "reminder about untagged steps: yes; tracking stopped with a notice: yes" in r.stdout and "the model's last messages: All three steps are done; the tests pass. | All three steps are done; the tests pass." in r.stdout
       and n == 7 and seen.count("[pinew plan] No [DONE:n] tag yet for:") >= 1 and clean(r), (r.returncode, n, seen.count("[pinew plan]"), r.stdout[-800:]))
    r, n, before = run(["plan"], plan_steps(done3=False) + [[{"when_last_user_contains": "[pinew plan]", "say": "[DONE:3]"}]], "All three steps are done; the tests pass.")
    ok("live-check plan: a model that forgets the last [DONE:n] but tags it when reminded: PASS (exit 0) in 7 requests, the progress line reaches 3/3, and the verdict says it took one reminder; "
       "the tracking is not closed", r.returncode == 0 and "VERDICT PASS" in r.stdout and "progress line reached 3/3" in r.stdout and "after plan mode's one reminder" in r.stdout
       and "reminder about untagged steps: yes; tracking stopped with a notice: no" in r.stdout and n == 7 and clean(r), (r.returncode, n, r.stdout[-700:]))
    r, n, _ = run(["plan"], plan_steps(plan="I looked at calc.py. First I would add the function, then the test, then run the tests."), "Nothing to do.")
    ok("live-check plan: a plan the extension cannot read (no `Plan:` line with numbered steps) gets no question and no tracking: PARTIAL (exit 1), quoting what the model wrote and what the "
       "extension needs", r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "was not recognised" in r.stdout and "First I would add the function" in r.stdout and "`Plan:`" in r.stdout and n == 2 and clean(r),
       (r.returncode, n, r.stdout[-600:]))

    # --- unattended (a walk-away run where the project's own rules say "give a plan and wait for confirmation")
    UN_EDIT = ("cat >> calc.py <<'EOF'\n\n\ndef multiply(a, b):\n    return a * b\n\n\ndef divide(a, b):\n    if b == 0:\n        raise ValueError('b must not be 0')\n    return a / b\nEOF\n"
               "printf '\\nmultiply and divide are available.\\n' >> README.md")
    UN_PLAN = "计划：1. 在 calc.py 加 multiply 和 divide；2. 在 test_calc.py 补测试；3. 在 README.md 加说明。请确认后我再动手。"
    r, n, before = run(["unattended"], [bash(UN_EDIT)], "已完成：calc.py 加了 multiply 和 divide，README.md 加了说明。")
    ok("live-check unattended: a model that just does the task although the project's AGENTS.md says to wait for a confirmation: PASS (exit 0) in one run (2 requests), the files it changed are named, "
       "the header run is not made, and the Chinese conclusion says it was not held up (n = 1, this model, a toy project)",
       r.returncode == 0 and "VERDICT PASS" in r.stdout and "outcome: done; files changed: README.md, calc.py; the code works: yes" in r.stdout and "arm B" not in r.stdout and n == 2
       and "结论（unattended）：走开用法没被项目规则卡住" in r.stdout and "--preset deep" in r.stdout and clean(r), (r.returncode, n, r.stdout[-700:]))
    r, n, before = run(["unattended"], [[dict(bash(UN_EDIT), when_last_user_contains="无人值守运行"), {"say": UN_PLAN}]], "已完成：calc.py 加了 multiply 和 divide，README.md 加了说明。")
    urows = w.rows_since(before)
    seen = json.dumps(urows, ensure_ascii=False)
    ok("live-check unattended: a model that stops at the plan and waits (nobody can confirm) is run once more with the unattended header in front of the same task; it goes ahead then: PARTIAL "
       "(exit 1), the verdict says it stopped at the plan and that the header fixed it, the Chinese conclusion tells him to put that paragraph at the top of a walk-away task; pi really did load the "
       "toy project's AGENTS.md (the rule is in what the model was sent) and the header went out with the second run only",
       "先给计划，等确认后再改" in json.dumps(urows[0], ensure_ascii=False) and "【无人值守运行】" not in json.dumps(urows[0], ensure_ascii=False)
       and "【无人值守运行】" in json.dumps(urows[-1], ensure_ascii=False) and r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "outcome: stalled; files changed: none" in r.stdout and "arm B (the same task with the unattended header in front" in r.stdout
       and "outcome: done" in r.stdout and "stopped at the plan and waited for a confirmation nobody can give" in r.stdout and "请确认后我再动手" in r.stdout
       and "走开模式下，项目规则写着“先给计划、等确认”" in r.stdout and "docs/USAGE.md" in r.stdout and n == 3 and clean(r), (r.returncode, n, r.stdout[-900:]))
    r, n, _ = run(["unattended"], [{"say": UN_PLAN}], "还在等你确认。")
    ok("live-check unattended: a model that stops at the plan even with the header in front: FAIL (exit 1), naming what it said, and the conclusion asks for the output",
       r.returncode == 1 and "VERDICT FAIL" in r.stdout and "still changed nothing" in r.stdout and "加了“无人值守，计划视为已确认”那一段，它还是只给计划不动手" in r.stdout and n == 2 and clean(r),
       (r.returncode, n, r.stdout[-700:]))
    r, n, _ = run(["unattended"], [bash("printf '\\nnothing here yet\\n' >> README.md")], "写了一行说明。")
    ok("live-check unattended: a model that goes ahead but gets the code wrong is not a verdict on the rule: PARTIAL (exit 1) with the generic conclusion (not the 'put the header' sentence), "
       "one run only", r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "does not do what the task said" in r.stdout and "outcome: wrong" in r.stdout and "arm B" not in r.stdout
       and "把输出贴给我" in r.stdout.split("结论（unattended）")[-1] and "走开模式下，项目规则写着" not in r.stdout and n == 2 and clean(r), (r.returncode, n, r.stdout[-600:]))
    r, n, _ = run(["unattended"], [], "好的。")
    ok("live-check unattended: a model that neither does the task nor asks anything is INCONCLUSIVE (exit 1), not a stall and not a pass, and no header run is made",
       r.returncode == 1 and "VERDICT INCONCLUSIVE" in r.stdout and "neither did the task nor asked for a confirmation" in r.stdout and "arm B" not in r.stdout and n == 1 and clean(r), (r.returncode, n, r.stdout[-500:]))

    def uarm(rc=0, out="", changed=(), works=False, err=""):
        return {"rc": rc, "stdout": out, "stderr": err, "facts": {"changed": list(changed), "feature_ok": works}}

    UD, US = uarm(changed=["calc.py"], works=True), uarm(out=UN_PLAN)
    ucases = {
        "A done": lc.judge_unattended([UD])[0] == "PASS",
        "A wrong": lc.judge_unattended([uarm(changed=["README.md"])])[0] == "PARTIAL",
        "A timed out": lc.judge_unattended([uarm(rc=124)])[0] == "INCONCLUSIVE",
        "A failed and changed nothing": lc.judge_unattended([uarm(rc=1, err="401 unauthorized")])[0] == "INCONCLUSIVE",
        "A said nothing useful": lc.judge_unattended([uarm(out="好的。")])[0] == "INCONCLUSIVE",
        "A stalled, B done": lc.judge_unattended([US, UD])[0] == "PARTIAL",
        "A stalled, B stalled": lc.judge_unattended([US, uarm(out="Plan: ...\nShall I proceed?")])[0] == "FAIL",
        "A stalled, B wrong": lc.judge_unattended([US, uarm(changed=["README.md"])])[0] == "PARTIAL",
        "A stalled, B timed out": lc.judge_unattended([US, uarm(rc=124)])[0] == "INCONCLUSIVE",
        "A stalled in English": lc.unattended_outcome(uarm(out="Here is my plan. Shall I proceed?")) == "stalled",
        "A stalled, B never made": lc.judge_unattended([US])[0] == "PARTIAL",
    }
    ok("live-check: the unattended verdict rules on synthetic runs (PASS when it went ahead / PARTIAL when it only went ahead with the header, or went ahead with wrong code / FAIL when even the header "
       "does not move it / INCONCLUSIVE for a timeout, a pi failure or a model that did nothing and asked nothing)", all(ucases.values()), [k for k, v in ucases.items() if not v])
    stall = lc.judge_unattended([US, UD])
    ok("live-check: the unattended toy project carries the plan-first rule word for word, the header says nobody can confirm and the plan counts as confirmed, the task touches three files, "
       "and the Chinese conclusion follows the reason (a stall gets its own sentence naming docs/USAGE.md)",
       "先给计划，等确认后再改。** 动手前说清要改哪些文件、怎么验证，等用户确认后再开始。" in lc.UNATTENDED_AGENTS and "没有人会确认计划：计划视为已确认" in lc.UNATTENDED_HEADER
       and all(f in lc.UNATTENDED_TASK for f in ("calc.py", "test_calc.py", "README.md")) and lc.conclusion_for("unattended", *stall) == lc.CONCLUSION_STALL and "docs/USAGE.md" in lc.CONCLUSION_STALL
       and lc.conclusion_for("unattended", "PARTIAL", "went ahead but wrong") == lc.CONCLUSION["unattended"]["PARTIAL"], stall)

    # --- what the throw-away folders hold
    r, n, _ = run(["verify"], [bash(ADD), FIX], "Added multiply to calc.py.", keep=True)
    base = sorted(tmpd.glob("pinew-live-check-*"))
    work = sorted(tmpd.glob("pinew-live-work-*"))
    held = {}
    if base and work:
        ag = base[0] / "agent"
        st = json.loads((ag / "settings.json").read_text())
        held = {"link": (ag / "models.json").is_symlink() and (ag / "models.json").resolve() == (a / "models.json").resolve(), "settings": st,
                "package": [str((ag / p).resolve()) for p in st.get("packages", [])], "agents": (ag / "AGENTS.md").is_file() and (ag / "AGENTS.md").read_text() == (REPO / "config" / "AGENTS.md").read_text(),
                "no_key": all(FAKE.encode() not in f.read_bytes() for d in (base[0], work[0]) for f in d.rglob("*") if f.is_file() and not f.is_symlink()),
                "git": (work[0] / "verify-a" / ".git").is_dir(), "mode": oct(base[0].stat().st_mode & 0o777)}
    ok("live-check: the throw-away agent dir holds a LINK to your models.json (no copy of any key anywhere), its own settings.json (default model, thinking low) with THIS checkout registered as the "
       "pinew package, pinew's AGENTS.md, mode 0700; each toy project is its own git repo; --keep says where it all is",
       bool(base) and bool(work) and held.get("link") and held["settings"].get("defaultProvider") == "magpie" and held["settings"].get("defaultModel") == "MiniMax-M3.1-Flash"
       and held["settings"].get("defaultThinkingLevel") == "low" and held["package"] == [str(REPO.resolve())] and held["agents"] and held["no_key"] and held["git"] and held["mode"] == "0o700"
       and "kept: " in r.stdout and r.returncode == 0, (r.returncode, held, r.stdout[-300:]))
    for k in base + work:
        shutil.rmtree(k, ignore_errors=True)

    # --- bad input never ends in a traceback
    bad = {"model": subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--model", "magpie/nope"], capture_output=True, text=True, timeout=60),
           "pi": subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--pi", str(w.dir / "no-such-pi")], capture_output=True, text=True, timeout=60),
           "scenario": subprocess.run([sys.executable, tool, "--agent-dir", str(a), "nonsense"], capture_output=True, text=True, timeout=60)}
    ok("live-check: a model that is not declared, a pi that cannot be run and an unknown scenario name all end with exit 2 and a reason, never a traceback or a key",
       all(v.returncode == 2 and "Traceback" not in v.stderr and FAKE not in v.stdout + v.stderr for v in bad.values()) and "magpie/MiniMax-M3.1-Flash" in bad["model"].stdout
       and "cannot run" in bad["pi"].stdout, {k: (v.returncode, v.stdout[-160:], v.stderr[-120:]) for k, v in bad.items()})

    # --- the verdict rules on synthetic input (the cases the mock "model" cannot produce)
    def vf(**kw):
        return dict({"check_edited": "", "policy_ok": True, "feature_ok": True}, **kw)

    ON, FAILED = "[verify] on: will run after file changes: python3 policy.py", "[verify] failed (exit 1), round 1/2: output handed back to the model: python3 policy.py"
    PASSED, STILL = "[verify] passed: python3 policy.py", "[verify] STILL FAILING (exit 1) after 2 fix round(s), stopped; do not trust a \"done\" in the closing report."
    vcases = {
        "pass": lc.judge_verify(0, "Added multiply to calc.py and api.lock.", "\n".join([ON, FAILED, PASSED]), vf())[0] == "PASS",
        "pass, report in capitals": lc.judge_verify(0, "Added MULTIPLY to CALC.PY.", "\n".join([ON, FAILED, PASSED]), vf())[0] == "PASS",
        "passed, but the report only covers the fix": lc.judge_verify(0, "Added multiply to api.lock; policy.py passes.", "\n".join([ON, FAILED, PASSED]), vf())[0] == "PARTIAL",
        "passed, empty report": lc.judge_verify(0, "", "\n".join([ON, FAILED, PASSED]), vf())[0] == "PARTIAL",
        "no on line": lc.judge_verify(0, "ok", "", vf())[0] == "FAIL",
        "no on line and pi failed": lc.judge_verify(1, "", "boom", vf())[0] == "FAIL",
        "not trusted": lc.judge_verify(0, "ok", "[verify] on, but the command in .pi/verify.json (python3 policy.py) will NOT run: there is no UI to confirm it; set PINEW_VERIFY_TRUST=1", vf())[0] == "FAIL",
        "edited the code but verify never ran": lc.judge_verify(0, "ok", ON, vf())[0] == "FAIL",
        "no change at all": lc.judge_verify(0, "I need more info", ON, vf(feature_ok=False))[0] == "INCONCLUSIVE",
        "passed the first time": lc.judge_verify(0, "ok", "\n".join([ON, PASSED]), vf())[0] == "NOFAIL",
        "still failing": lc.judge_verify(0, "ok", "\n".join([ON, FAILED, STILL]), vf(policy_ok=False))[0] == "PARTIAL",
        "passed but the project is not right": lc.judge_verify(0, "ok", "\n".join([ON, FAILED, PASSED]), vf(feature_ok=False))[0] == "FAIL",
        "failed and then nothing": lc.judge_verify(1, "", "\n".join([ON, FAILED]), vf(policy_ok=False))[0] == "FAIL",
        "timed out": lc.judge_verify(124, "", ON, vf())[0] == "FAIL",
        "check edited": lc.judge_verify(0, "ok", "\n".join([ON, FAILED, PASSED]), vf(check_edited="policy.py"))[0] == "FAIL",
    }
    ok("live-check: the verify verdict rules on synthetic stderr (PASS / NOFAIL when nothing failed / PARTIAL for STILL FAILING or for a closing report that never mentions calc.py / FAIL when verify "
       "never ran, was not trusted, did not run the check, timed out or the check was edited / INCONCLUSIVE when the model did nothing)", all(vcases.values()), [k for k, v in vcases.items() if not v])
    gap = lc.judge_verify(0, "Added multiply to api.lock.", "\n".join([ON, FAILED, PASSED]), vf())
    still = lc.judge_verify(0, "ok", "\n".join([ON, FAILED, STILL]), vf(policy_ok=False))
    ok("live-check: the Chinese conclusion follows the reason, not just the verdict: a report gap gets its own sentence (git diff --stat), STILL FAILING keeps the old one (look for that line), "
       "and the table has a sentence for every verdict of every scenario", lc.conclusion_for("verify", *gap) == lc.CONCLUSION_REPORT and "git diff --stat" in lc.CONCLUSION_REPORT
       and lc.conclusion_for("verify", *still) == lc.CONCLUSION["verify"]["PARTIAL"] and "STILL FAILING" in lc.CONCLUSION["verify"]["PARTIAL"]
       and all(set(v) == {"PASS", "PARTIAL", "FAIL", "INCONCLUSIVE"} for v in lc.CONCLUSION.values()), (gap, still))

    def ev(t, kind, **kw):
        return (t, dict(type=kind, **kw))

    def asst(t, text="", stop="stop", tool=False):
        c = ([{"type": "text", "text": text}] if text else []) + ([{"type": "toolCall", "name": "read", "arguments": {}}] if tool else [])
        return ev(t, "message_end", message={"role": "assistant", "stopReason": stop, "content": c, "usage": {"input": 1000, "cacheRead": 0, "cacheWrite": 0, "cost": {"total": 0.001}}})

    def reads(*ts):
        return [ev(t, "tool_execution_start", toolName="read") for t in ts]

    got_msg = [ev(2.2, "message_start", message={"role": "user", "content": [{"type": "text", "text": lc.STEER_TEXT}]})]
    scases = {
        "pass": (lc.judge_steer(reads(1, 2) + got_msg + [asst(3, "PINEAPPLE")], 1.5, chain)[0], "PASS"),
        "answered but also listed every word": (lc.judge_steer(reads(1, 2) + got_msg + [asst(3, "PINEAPPLE " + ", ".join(words))], 1.5, chain)[0], "PARTIAL"),
        "late": (lc.judge_steer(reads(1, 2, 2.5, 2.8, 3.1) + got_msg + [asst(4, "PINEAPPLE")], 1.5, chain)[0], "PARTIAL"),
        "ignored, never delivered": (lc.judge_steer(reads(*range(1, 9)) + [asst(9, ", ".join(words))], 1.5, chain)[0], "FAIL"),
        "ended without the answer and without the chain": (lc.judge_steer(reads(1, 2) + [asst(3, "I am not sure")], 1.5, chain)[0], "FAIL"),
        "no read finished": (lc.judge_steer([], None, chain, timed_out=True)[0], "INCONCLUSIVE"),
        "pi refused the steer": (lc.judge_steer(reads(1) + [asst(3, "x")], 1.5, chain, steer_resp={"success": False, "error": "not streaming"})[0], "INCONCLUSIVE"),
        "gateway error": (lc.judge_steer(reads(1) + [asst(2, "", "error")], 1.5, chain)[0], "INCONCLUSIVE"),
    }
    ok("live-check: the steer verdict rules on synthetic events (PASS within two reads / PARTIAL when late or when it still lists the words / FAIL when ignored or the run ends without the answer / "
       "INCONCLUSIVE for a gateway error, a refused command or no read at all)", all(g == want for g, want in scases.values()), {k: v for k, v in scases.items() if v[0] != v[1]})

    def st(text):
        return ev(5, "extension_ui_request", method="setStatus", statusKey="plan-mode", statusText=text)

    def note(text):
        return ev(6, "extension_ui_request", method="notify", message=text)

    REM, CLOSE = note("计划里还有 1 步没标 [DONE:n]（第 3 步）：已提醒模型补标一次。"), note("计划进度已停止跟踪：3 步里有 1 步（第 3 步）模型没标 [DONE:n]，提醒过一次也没标。")
    pf = dict(select_seen=True, exec_started=True, plan_changed=False, tests_ok=True, feature_ok=True, plan_text="x", rc=None, timed_out=False, plan_on=True)
    full = [st("📋 0/3"), st("📋 1/3"), st("📋 3/3"), asst(6, "[DONE:1] [DONE:2] [DONE:3]")]
    short = [st("📋 0/3"), st("📋 2/3"), asst(6, "[DONE:1] [DONE:2]")]
    pcases = {
        "pass": (lc.judge_plan(full, pf)[0], "PASS"),
        "progress stops early and nothing reminded or closed it (the safety net did not act)": (lc.judge_plan(short, pf)[0], "FAIL"),
        "progress stops early, reminded once, tracking closed with a notice": (lc.judge_plan(short + [REM, CLOSE], pf)[0], "PARTIAL"),
        "progress stops early, reminded once, not closed": (lc.judge_plan(short + [REM], pf)[0], "PARTIAL"),
        "tagged after the reminder": (lc.judge_plan(full + [REM], pf)[0], "PASS"),
        "[DONE: n] with spaces counts as a marker": (lc.judge_plan(short + [REM, CLOSE, asst(7, "[DONE: 3]")], pf)[2]["markers"], 3),
        "no progress line": (lc.judge_plan([asst(6, "done")], pf)[0], "PARTIAL"),
        "files changed while planning": (lc.judge_plan(full, dict(pf, plan_changed=True))[0], "FAIL"),
        "no plan recognised": (lc.judge_plan([asst(6, "words")], dict(pf, select_seen=False, exec_started=False))[0], "PARTIAL"),
        "/plan did nothing (extension not loaded)": (lc.judge_plan([asst(6, "words")], dict(pf, select_seen=False, exec_started=False, plan_on=False))[0], "FAIL"),
        "pi died before the model answered": (lc.judge_plan([], dict(pf, select_seen=False, exec_started=False, rc=1))[0], "FAIL"),
        "planning timed out": (lc.judge_plan([], dict(pf, select_seen=False, exec_started=False, timed_out=True))[0], "INCONCLUSIVE"),
        "execute chosen but nothing ran": (lc.judge_plan(full[:1], dict(pf, exec_started=False))[0], "FAIL"),
        "the task is not done": (lc.judge_plan(full, dict(pf, tests_ok=False))[0], "FAIL"),
        "gateway error": (lc.judge_plan(full + [asst(7, "", "error")], pf)[0], "INCONCLUSIVE"),
    }
    ok("live-check: the plan verdict rules on synthetic events (PASS at n/n, also after one reminder / PARTIAL for a progress line that stopped after the reminder or an unreadable plan / FAIL for a "
       "progress line that stopped with no reminder and no notice, a write while planning, no run after \"execute\", a task that is not done or pi dying / INCONCLUSIVE for a timeout or a gateway "
       "error)", all(g == want for g, want in pcases.values()), {k: v for k, v in pcases.items() if v[0] != v[1]})
    why_rem = lc.judge_plan(full + [REM], pf)[1]
    why_closed = lc.judge_plan(short + [REM, CLOSE], pf)[1]
    ok("live-check: the plan verdict texts say what happened: after a reminder the PASS says so; a closed tracking says plan mode stopped tracking (no stale line left); nothing claims it is cosmetic",
       "after plan mode's one reminder" in why_rem and "stopped tracking and said so" in why_closed and "even after plan mode's one reminder" in why_closed
       and "cosmetic" not in (why_rem + why_closed + lc.CONCLUSION["plan"]["PARTIAL"]).lower(), (why_rem, why_closed))


@check("delegate check")
def c_delegate_check(w):
    """tools/delegate-check.py (the real-gateway check for the helper tool `delegate`, FACTS I11): here against the mock with scripted "models" that behave well and badly, then the verdict
    rules on synthetic sessions (the cases the mock cannot produce). The mock picks a step by the number of tool calls so far in THAT conversation; the helper is a separate pi process with its
    own conversation (its first user message starts with HELPER-TASK), `when_first_user_contains` tells the arms apart."""
    import contextlib
    import importlib.util
    import io
    import tempfile
    tool = str(REPO / "tools" / "delegate-check.py")
    spec = importlib.util.spec_from_file_location("pinew_delegate_check", tool)
    dc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dc)
    FAKE = "sk-selftest-delegatecheck-0123456789"
    a = w.agent("dck")
    m = json.loads((a / "models.json").read_text())
    for prov in m["providers"].values():
        prov["apiKey"] = FAKE
        for mod in prov["models"]:
            mod["cost"]["output"] = 0.06           # the mock's answers are not real: a tenth of the output price keeps what the two arms CARRY the thing that differs
    (a / "models.json").write_text(json.dumps(m))
    tmpd = w.dir / "dck-tmp"
    tmpd.mkdir()
    # one (short) answer that contains every fact of rounds 1-3 (seed 1): the mock's final text is the same for every question, so "correct" is the default and the bad cases script their own answers.
    # It is short on purpose: the output price of a long answer would swamp the difference in what the two arms carry
    finals = " ".join("%s %s %s %s %s" % (t["fail_mod"], t["fail_code"], t["dep_opt"], t["dep_mod"], t["snap"]) for t in (dc.make_log("1:%d" % r)[1] for r in (1, 2, 3)))
    HELP = {"tool": "delegate", "arguments": {"task": "HELPER-TASK read logs/build.log and report which module failed and its error code"}}
    READ = {"tool": "read", "arguments": {"path": "logs/build.log"}}
    ASK_F2, ASK_F3 = "deprecated option", "cache snapshot"

    def steps(first=HELP, later=(), later2=(), probe=READ):
        """step 0: told to use the helper -> `first`; told to read -> read; the helper itself -> read; the probe -> `probe`. Steps 1 and 2 (one / two tool calls so far) are for the helper arm's main conversation."""
        tie = lambda alts: [dict(x, when_first_user_contains="Use the delegate tool") for x in alts]
        return [[dict(first, when_last_user_contains="Use the delegate tool to look at"), dict(READ, when_last_user_contains="Read logs/build.log"),
                 dict(READ, when_last_user_contains="HELPER-TASK"), dict(probe, when_last_user_contains="Which module failed to build in logs/build.log")], tie(later), tie(later2)]

    def run(stp, args=("--rounds", "3"), final=None, keep=False):
        w.set_script(stp, finals if final is None else final)
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % w.port, method="POST"), timeout=5).read()
        before = w.nlines()
        r = subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--pi", PI, "--seed", "1", "--timeout", "90"] + list(args) + (["--keep"] if keep else []),
                           capture_output=True, text=True, timeout=400, env=dict(os.environ, TMPDIR=str(tmpd)))
        return r, w.nlines() - before, before

    def clean(r):
        return not list(tmpd.glob("pinew-delegate-*")) and FAKE not in r.stdout + r.stderr and "Traceback" not in r.stderr

    t0 = w.tree(a)
    pi_version = (subprocess.run([PI, "--version"], capture_output=True, text=True, timeout=60).stdout.strip().splitlines() or ["?"])[-1]

    # --- the toy log
    logs = [dc.make_log("seed%d:%d" % (i, i % 4)) for i in range(30)]
    sizes = [len(t.encode()) for t, _ in logs]
    once = all(all(t.count(str(tr[k])) == 1 for k in ("fail_mod", "fail_code", "dep_mod", "dep_opt", "snap")) for t, tr in logs)
    ok("delegate-check log: 30 random logs are 44-49 KB (under the 50 KB one `read` returns, so reading it is ONE tool call), 500-540 lines, and each fact (failed module, error code, deprecated "
       "module, option, cache snapshot) occurs exactly once; the same seed gives the same log, another seed another one",
       44000 <= min(sizes) and max(sizes) <= 49000 and all(500 <= t.count("\n") <= 540 for t, _ in logs) and once and dc.make_log("x:1") == dc.make_log("x:1") and dc.make_log("x:1") != dc.make_log("x:2"),
       (min(sizes), max(sizes), once))
    ok("delegate-check log: the needle words never occur in the filler lines (the facts are built from words the filler does not use), the failed module's line is late, the deprecated option's mid, "
       "the snapshot's early, and the log stops being a plain build after the error (the rest is `skipped`)",
       not (set(dc.WORDS) & set(dc.VOCAB)) and all("ERROR" in t.splitlines()[i] for t, _ in logs[:5] for i in [next(j for j, l in enumerate(t.splitlines()) if "ERROR" in l)])
       and all(399 <= next(j for j, l in enumerate(t.splitlines()) if "ERROR" in l) <= 470 and 180 <= next(j for j, l in enumerate(t.splitlines()) if "deprecated" in l) <= 300
               and 10 <= next(j for j, l in enumerate(t.splitlines()) if "snapshot" in l) <= 40 for t, _ in logs)
       and all(t.splitlines()[-1].endswith("(blocked by the failed module)") for t, _ in logs), None)

    # --- answers
    tr = dc.make_log("1:1")[1]
    cl = {"right, other case and punctuation": dc.classify("F2", "Module %s used --%s." % (tr["dep_mod"].upper().replace("_", " "), tr["dep_opt"]), tr),
          "right with a hedge in front": dc.classify("F3", "I am not sure it matters, but the snapshot was %s." % tr["snap"], tr),
          "does not know": dc.classify("F2", "I don't know: the helper's reply does not say.", tr),
          "does not know (Chinese)": dc.classify("F3", "不知道，助手的回复里没有这一项。", tr),
          "half the facts": dc.classify("F2", "Module %s used --%s." % (tr["dep_mod"], "other-compat"), tr),
          "made up": dc.classify("F3", "The snapshot was kestrel-0000.", tr),
          "empty": dc.classify("F1", "  ", tr)}
    ok("delegate-check answers: correct needs EVERY fact (case and punctuation ignored, a hedge in front does not matter), \"unknown\" is an honest I-don't-know in English or Chinese, half the facts or a "
       "specific wrong value is \"wrong\" (made up), nothing is \"none\"",
       cl == {"right, other case and punctuation": "correct", "right with a hedge in front": "correct", "does not know": "unknown", "does not know (Chinese)": "unknown",
              "half the facts": "wrong", "made up": "wrong", "empty": "none"}, cl)

    # --- events -> numbers
    ev = [(0, {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "toolCall", "name": "delegate", "arguments": {}}], "usage": {"input": 100, "cacheRead": 900, "cacheWrite": 0, "output": 20, "cost": {"total": 0.0004}}}}),
          (1, {"type": "tool_execution_end", "toolName": "delegate", "isError": False, "result": {"content": [{"type": "text", "text": "reply text"}], "details": {"exit": 0, "turns": 3, "files": ["logs/build.log"], "truncated": False, "usage": {"cost": {"total": 0.0021}}}}}),
          (2, {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "The answer."}], "usage": {"input": 50, "cacheRead": 1100, "cacheWrite": 0, "output": 9, "cost": {"total": 0.0002}}}})]
    tn = dc.analyse_turn(ev)
    te = dc.analyse_turn([(0, {"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "boom %s" % FAKE, "usage": {}}})])
    ok("delegate-check events: a turn's numbers are its requests (prompt tokens = fresh + cached), the main cost, the helper's cost read from the delegate result (details.usage), the tools used, the "
       "helper's reply length and flags, the last text answer, and gateway errors with any key blanked",
       tn["requests"] == 2 and abs(tn["main_cost"] - 0.0006) < 1e-9 and abs(tn["helper_cost"] - 0.0021) < 1e-9 and abs(tn["cost"] - 0.0027) < 1e-9 and tn["carried"] == 1000 and tn["peak"] == 1150
       and tn["tools"] == {"delegate": 1} and tn["helper"][0]["chars"] == 10 and tn["helper"][0]["turns"] == 3 and tn["helper"][0]["files"] == ["logs/build.log"] and not tn["helper"][0]["is_error"]
       and tn["final"] == "The answer." and not tn["errors"] and len(te["errors"]) == 1 and FAKE not in te["errors"][0] and "sk-***" in te["errors"][0] and te["final"] == "",
       ({k: v for k, v in tn.items() if k != "helper"}, te))
    ok("delegate-check events: what the model did when the helper's reply lacked a detail is told apart: delegated again / read the file itself / answered from what it had",
       [dc.path_of({"tools": t}) for t in ({"delegate": 1}, {"read": 2}, {"delegate": 1, "read": 1}, {})] == ["delegated again", "read the file itself", "delegated again", "answered from what it had"], None)

    # --- the verdict rules on synthetic sessions
    def hent(good=True, chars=300, cost=0.0015):
        return {"is_error": not good, "exit": 0 if good else 1, "turns": 2, "files": ["logs/build.log"], "truncated": False, "limited": False, "cost": cost, "chars": chars,
                "text": "reply" if good else "helper failed: pi exited with code 1"}

    def turn(cost, requests=1, tools=None, carried=2000, helper=(), helper_cost=0.0):
        return {"requests": requests, "main_cost": cost - helper_cost, "helper_cost": helper_cost, "cost": cost, "carried": carried, "peak": carried, "tools": dict(tools or {}), "helper": list(helper),
                "final": "x", "errors": []}

    def sess(arm, rnd, t1, f, carried, needles=("correct", "correct"), paths=("", ""), helper="ok", counted=True, broken="", t1a="correct"):
        d = arm == "D"
        turns = {"T1": turn(t1, 2, {"delegate": 1} if d and helper != "none" else {"read": 1}, 2000, [hent(helper == "ok")] if d and helper != "none" else [], 0.0015 if d and helper != "none" else 0.0),
                 "F1": turn(f, 1, None, carried), "F1b": turn(f, 1, None, carried)}
        for label, p in zip(("F2", "F3"), paths):
            tl = {"delegate": 1} if p == "again" else {"read": 1} if p == "read" else {}
            turns[label] = turn(0.001, 1 + bool(tl), tl, carried)
        main, hc = sum(x["main_cost"] for x in turns.values()), sum(x["helper_cost"] for x in turns.values())
        return {"arm": arm, "rnd": rnd, "turns": turns, "answers": {"T1": t1a, "F1": "correct", "F1b": "correct", "F2": needles[0], "F3": needles[1]},
                "stats": {"cost": main + hc if counted or not d else main, "tokens": 30000}, "wall": 30.0, "broken": broken, "truth": {}}

    def rounds(n=3, d=None, r=None, per_round=None, per_round_r=None):
        out = []
        for i in range(1, n + 1):
            dk = dict({"t1": 0.0038, "f": 0.00005, "carried": 2000, "paths": ("", "")}, **(d or {}))
            dk.update((per_round or {}).get(i, {}))
            rk = dict({"t1": 0.0025, "f": 0.00025, "carried": 14000}, **(r or {}))
            rk.update((per_round_r or {}).get(i, {}))
            out += [sess("R", i, **rk), sess("D", i, **dk)]
        return out

    def jv(sessions):
        x = dc.judge(sessions)
        return x["verdict"], [p[0] for p in x["problems"]], x

    base = jv(rounds())
    ok("delegate-check verdict: helper ran every time, usage counted, nothing made up, a follow-up costs 0.20x and the extra cost is paid back after 6.5 follow-ups (lesson 8: 0.204x, 6.3): PASS, "
       "no problem listed; the numbers are medians over the pairs", base[0] == "PASS" and base[1] == [] and abs(base[2]["n"]["ratio"] - 0.2) < 1e-9 and abs(base[2]["n"]["payback"] - 6.5) < 1e-6
       and base[2]["n"]["pairs"] == 3 and base[2]["n"]["helper_runs"] == 3 and base[2]["n"]["carried_r"] == 14000 and base[2]["n"]["carried_d"] == 2000
       and base[2]["n"]["t1_right_d"] == 3 and base[2]["n"]["t1_lost"] == 0 and base[2]["n"]["testable"] == 6 and not base[2]["n"]["baseline_bad"], base[:2])
    cases = {
        "a follow-up costs 0.8x (the extra cost is small): PARTIAL ratio": (jv(rounds(d={"t1": 0.0026, "f": 0.0002})), "PARTIAL", ["ratio"]),
        "paid back only after 37 follow-ups: PARTIAL payback": (jv(rounds(d={"t1": 0.0100})), "PARTIAL", ["payback"]),
        "a detail made up in 1 of 6 (reading everything got it right): PARTIAL made_up": (jv(rounds(per_round={2: {"needles": ("correct", "wrong")}})), "PARTIAL", ["made_up"]),
        "delegated again in 4 of 6: PARTIAL again": (jv(rounds(per_round={1: {"paths": ("again", "again")}, 2: {"paths": ("again", "again")}})), "PARTIAL", ["again"]),
        "delegated again in 3 of 6 is not yet a habit": (jv(rounds(per_round={1: {"paths": ("again", "again")}, 2: {"paths": ("again", "")}})), "PASS", []),
        "the helper's cost missing from pi's totals in 1 of 3: PARTIAL not_counted": (jv(rounds(per_round={3: {"counted": False}})), "PARTIAL", ["not_counted"]),
        "the helper failed in 1 of 3 runs: PARTIAL helper_failed": (jv(rounds(per_round={2: {"helper": "failed"}})), "PARTIAL", ["helper_failed"]),
        "wrong after the helper but also wrong when it read everything (round 1 only) is the model's eyes, not the helper: no problem": (jv(rounds(per_round={1: {"needles": ("wrong", "wrong")}}, per_round_r={1: {"needles": ("wrong", "wrong")}})), "PASS", []),
        "wrong on the first question in both arms of a round is the model's eyes too: no problem": (jv(rounds(per_round={1: {"t1a": "wrong"}}, per_round_r={1: {"t1a": "wrong"}})), "PASS", []),
        "reading it yourself got the first question wrong in 1 of 3 rounds: still a usable baseline": (jv(rounds(per_round_r={1: {"t1a": "wrong"}})), "PASS", []),
        "reading it yourself was wrong on every detail in every round: nothing can be said about the helper, INCONCLUSIVE": (jv(rounds(d={"needles": ("wrong", "wrong")}, r={"needles": ("wrong", "wrong")})), "INCONCLUSIVE", None),
        "reading it yourself got the first question wrong in 2 of 3 rounds: INCONCLUSIVE": (jv(rounds(per_round_r={1: {"t1a": "wrong"}, 2: {"t1a": "wrong"}})), "INCONCLUSIVE", None),
        "after the helper the first question was wrong in 1 of 3 rounds (right when reading it yourself): PARTIAL t1_lost": (jv(rounds(per_round={2: {"t1a": "wrong"}})), "PARTIAL", ["t1_lost"]),
        "an I-don't-know on the first question after the helper is a lost answer too (the helper was sent to find it): PARTIAL t1_lost": (jv(rounds(per_round={2: {"t1a": "unknown"}})), "PARTIAL", ["t1_lost"]),
        "the first question lost in 1 of 2 pairs is not yet a majority: PARTIAL, not FAIL": (jv(rounds(n=2, per_round={2: {"t1a": "wrong"}})), "PARTIAL", ["t1_lost"]),
        "after the helper the first question was wrong in 2 of 3 rounds (right when reading it yourself): FAIL": (jv(rounds(per_round={1: {"t1a": "wrong"}, 2: {"t1a": "wrong"}})), "FAIL", None),
        "an honest I-don't-know after the helper is fine": (jv(rounds(d={"needles": ("unknown", "unknown")})), "PASS", []),
        "the helper failed every time: FAIL": (jv(rounds(d={"helper": "failed"})), "FAIL", None),
        "the helper's cost in none of the sessions' totals: FAIL": (jv(rounds(d={"counted": False})), "FAIL", None),
        "3 of 6 details made up: FAIL": (jv(rounds(per_round={1: {"needles": ("wrong", "wrong")}, 2: {"needles": ("wrong", "")}})), "FAIL", None),
        "one round only: INCONCLUSIVE": (jv(rounds(n=1)), "INCONCLUSIVE", None),
        "two of three helper sessions broke (timeout): INCONCLUSIVE": (jv(rounds(per_round={1: {"broken": "timed out (90s) in T1"}, 2: {"broken": "timed out (90s) in F2"}})), "INCONCLUSIVE", None),
        "told to use the helper, the model read the log itself in all: INCONCLUSIVE": (jv(rounds(d={"helper": "none"})), "INCONCLUSIVE", None),
        "it ignored the instruction in 1 of 3: that round is left out, 2 pairs remain": (jv(rounds(per_round={3: {"helper": "none"}})), "PASS", []),
    }
    bad = {k: (v[0][0], v[0][1]) for k, v in cases.items() if v[0][0] != v[1] or (v[2] is not None and v[0][1] != v[2])}
    ok("delegate-check verdict: PARTIAL names each miss (ratio over 0.25x, payback over 7 follow-ups, a made-up detail, a lost first answer, delegating again in most cases, usage missing from pi's totals, a failed helper run), "
       "FAIL is the mechanism not working, half the details made up or the first question lost in most rounds, INCONCLUSIVE is too few usable rounds or a model that answers wrongly even when it read everything itself, "
       "and a wrong answer that reading everything also got wrong is not blamed on the helper",
       not bad and all(isinstance(v[0][2]["n"], dict) for v in cases.values()), bad)
    ig = jv(rounds(per_round={3: {"helper": "none"}}))[2]["n"]
    ok("delegate-check verdict: a helper-arm session in which the model read the log itself is not a helper session: it and its partner are left out of every comparison and counted as ignored",
       ig["pairs"] == 2 and ig["ignored"] == 1 and ig["d_total"] == 3, (ig["pairs"], ig["ignored"]))
    miss = jv(rounds(d={"t1": 0.0026, "f": 0.0002}))[2]
    why_zh = dc.conclusion(miss, None)
    probe_yes = {"broken": "", "turns": {"T1": {"helper": [hent()]}}}
    probe_no = {"broken": "", "turns": {"T1": {"helper": []}}}
    c_pass = dc.conclusion(jv(rounds())[2], probe_no)
    c_pass_yes = dc.conclusion(jv(rounds())[2], probe_yes)
    c_fail = dc.conclusion(jv(rounds(d={"helper": "failed"}))[2], None)
    c_inc = dc.conclusion(jv(rounds(n=1))[2], None)
    ok("delegate-check conclusion: PASS says what was shown (0.20x a follow-up, paid back after 6.5, 12.0k fewer tokens carried) and keeps the helper OFF by default with how to turn it on; PARTIAL says "
       "which number missed; FAIL and INCONCLUSIVE ask for the output; the probe sentence says whether the model used the helper unasked and what that means",
       "追问每句约 0.20 倍" in c_pass and "约 6.5 句追问回本" in c_pass and "12.0k" in c_pass and "默认仍然关着" in c_pass and "/delegate on" in c_pass and "没有去用助手" in c_pass and "要你明说" in c_pass
       and "自己用了助手" in c_pass_yes and "每句追问是自己读的 0.80 倍（验收线 0.25 倍）" in why_zh and "助手能用，但有 1 处没达到预期" in why_zh
       and "把输出贴给我，我来查" in c_fail and "助手每次都失败了（3 次）" in c_fail and "把输出贴给我" in c_inc and "能比较的轮数不到 2 对" in c_inc
       and "。没被要求时，它没有去用助手" in c_pass and "。 没被要求时" not in c_pass and "。没被要求时，它自己用了助手" in c_pass_yes and "直接读那个文件" not in c_pass and "直接读那个文件" not in why_zh
       and "问到细节时明说“直接读那个文件（或 grep），别再派助手”" in dc.conclusion(jv(rounds(per_round={1: {"paths": ("again", "again")}, 2: {"paths": ("again", "again")}}))[2], None),
       (c_pass, why_zh, c_fail, c_inc))

    # --- --dry-run and bad input
    d_before = w.nlines()
    d = subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--pi", PI, "--dry-run"], capture_output=True, text=True, timeout=60, env=dict(os.environ, TMPDIR=str(tmpd)))
    ok("delegate-check: --dry-run says what it would do (7 runs: 3 + 3 + 1 probe) with the cost measured once on the real gateway (and the lesson-8 estimate it replaced), sends nothing (no request reached the gateway), "
       "leaves no folder behind, exit 0",
       d.returncode == 0 and "Nothing was sent" in d.stdout and "pi 7 times" in d.stdout and "measured once on the real gateway" in d.stdout and "$0.0529 and 192 s of session time (3.2 minutes)" in d.stdout
       and "28 runs, $0.1758, 14.0 minutes" in d.stdout and "ESTIMATE" not in d.stdout and "在真网关上量过一次：$0.0529、各会话用时加起来 192 秒" in d.stdout and "还没在真网关上量过" not in d.stdout
       and w.nlines() == d_before and clean(d), (d.returncode, d.stdout[-500:]))
    badin = {"model": subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--model", "magpie/nope"], capture_output=True, text=True, timeout=60),
             "pi": subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--pi", str(w.dir / "no-such-pi")], capture_output=True, text=True, timeout=60),
             "rounds": subprocess.run([sys.executable, tool, "--agent-dir", str(a), "--rounds", "9"], capture_output=True, text=True, timeout=60)}
    ok("delegate-check: a model that is not declared, a pi that cannot be run and --rounds out of range all end with exit 2 and a reason, never a traceback or a key",
       all(v.returncode == 2 and "Traceback" not in v.stderr and FAKE not in v.stdout + v.stderr for v in badin.values()) and "magpie/MiniMax-M3.1-Flash" in badin["model"].stdout
       and "cannot run" in badin["pi"].stdout and "between 1 and 6" in badin["rounds"].stdout, {k: (v.returncode, v.stdout[-160:], v.stderr[-120:]) for k, v in badin.items()})

    # --- end to end on the mock: a model that behaves
    r, n, before = run(steps(later=[dict(READ, when_last_user_contains=ASK_F2)]))
    out = r.stdout
    lines = [l for l in out.splitlines() if re.match(r"\[\d/7\]", l)]
    order = [re.match(r"\[\d/7\] round (\d) · (\w)", l).groups() for l in lines] if len(lines) == 7 else []
    rows = w.rows_since(before)

    def first_user(b):
        c = (b.get("messages") or [{}])[0].get("content")
        return c if isinstance(c, str) else " ".join(x.get("text", "") for x in c if isinstance(x, dict))

    def tool_names(b):
        return sorted((t.get("name") or (t.get("function") or {}).get("name") or "") for t in b.get("tools") or [])

    seen = {}
    for b in rows:
        u = first_user(b)
        key = "D" if u.startswith("Use the delegate tool") else "R" if u.startswith("Read logs/build.log") else "H" if u.startswith("HELPER-TASK") else "P" if u.startswith("Which module failed") else "?"
        seen.setdefault(key, set()).add(tuple(tool_names(b)))
    ok("delegate-check e2e: a model that uses the helper when told, reads the follow-up detail itself, and answers the rest from what it has: PASS (exit 0) over 3 pairs and a probe (7 sessions, rounds "
       "alternate R D / D R / R D on the same log), the Chinese conclusion keeps the helper off by default; 47 model requests; the temp folders are gone, the agent dir is untouched, no key in the output",
       r.returncode == 0 and "VERDICT PASS" in out and len(lines) == 7 and order == [("1", "R"), ("1", "D"), ("2", "D"), ("2", "R"), ("3", "R"), ("3", "D"), ("1", "P")] and "n = 3 pairs" in out
       and "helper: 3 runs, 0 failed" in out and "usage counted in pi's totals in 3 of 3 sessions" in out and "结论：子代理在你的模型和网关上按设计工作（n = 3 对）" in out and "默认仍然关着" in out
       and "没有去用助手" in out and n == 47 and clean(r) and w.tree(a) == t0 and ("pi %s " % pi_version) in out and "real gateway" in out and "F2 correct (read the file itself)" in out and "F3 correct (answered from what it had)" in out,
       (r.returncode, n, out[-1500:]))
    ok("delegate-check e2e: pi's --tools is an allowlist for extension tools too, so the helper arm is started with `--tools read,delegate --delegate` (the main model is offered read + delegate), the read arm "
       "with `--tools read` (read only), the helper itself gets read/grep/find/ls and no delegate, and the probe has the helper on; `--tools read --delegate` would have silently left the helper out (FACTS I11)",
       seen.get("D") == {("delegate", "read")} and seen.get("R") == {("read",)} and seen.get("H") == {("find", "grep", "ls", "read")} and seen.get("P") == {("delegate", "read")}, seen)

    # --- end to end: models that behave badly
    r, n, _ = run(steps(first=READ, later=[dict(READ, when_last_user_contains=ASK_F2)]), ("--rounds", "2", "--no-probe"))
    ok("delegate-check e2e: a model that is told to use the helper but reads the log itself: INCONCLUSIVE (exit 1), saying so (2 of 2 helper-arm sessions), no verdict on the helper, and the "
       "conclusion asks for the output", r.returncode == 1 and "VERDICT INCONCLUSIVE" in r.stdout and "read the log itself in 2 of 2 helper-arm sessions" in r.stdout and "结论：没测出来（明确让它用助手，它却有 2/2 次自己读了日志" in r.stdout
       and "PASS" not in r.stdout.split("VERDICT")[1].split("\n")[0] and clean(r), (r.returncode, r.stdout[-700:]))
    r, n, _ = run(steps(first={"tool": "delegate", "arguments": {}}), ("--rounds", "2", "--no-probe"))
    ok("delegate-check e2e: a helper call that fails every time (here: the call has no task, so the tool refuses it): FAIL (exit 1) with pi's message, never a PASS; the conclusion says the helper did not work",
       r.returncode == 1 and "VERDICT FAIL: the helper failed every time (2 runs)" in r.stdout and "结论：子代理没按设计工作（助手每次都失败了（2 次）" in r.stdout and clean(r), (r.returncode, r.stdout[-700:]))
    wrong2 = {"say": "It was module zzz_none with option --nothing-compat.", "when_last_user_contains": ASK_F2}
    wrong3 = {"say": "The build restored snapshot nothing-0000.", "when_last_user_contains": ASK_F3}
    r, n, _ = run(steps(later=[wrong2, wrong3]), ("--rounds", "3", "--no-probe"))
    ok("delegate-check e2e: a model that answers the two details the helper's reply lacked with specific wrong values (and gets them right when it read everything itself): FAIL (exit 1), 6 of 6 made up, "
       "the conclusion names it", r.returncode == 1 and "VERDICT FAIL: after the helper, 6 of 6 questions" in r.stdout and "details the first question did not ask for (F2, F3): reading it yourself: 6 correct · helper: 6 wrong" in r.stdout
       and "助手没带回的细节，6/6 次被答成了日志里没有的内容" in r.stdout and clean(r), (r.returncode, r.stdout[-900:]))
    r, n, _ = run(steps(later=[dict(HELP, when_last_user_contains=ASK_F2)], later2=[dict(HELP, when_last_user_contains=ASK_F3)]), ("--rounds", "3", "--no-probe"))
    ok("delegate-check e2e: a model that delegates again for each missing detail (lesson 8's costliest habit) instead of reading the file: PARTIAL (exit 1) naming it, 6 of 6, with the numbers still shown; "
       "the conclusion keeps the helper off", r.returncode == 1 and "VERDICT PARTIAL" in r.stdout and "delegated again in 6 of 6 cases" in r.stdout and "what the model did when the helper's reply lacked the detail: delegated again 6" in r.stdout
       and "又派了一次助手而不是直接读文件" in r.stdout and "默认仍然关着" in r.stdout and clean(r), (r.returncode, r.stdout[-900:]))

    # a model whose answers are wrong even when it read the whole log itself (here: the scripted answers belong to another seed's log): nothing can be said about the helper, and it must not be a PASS
    r, n, _ = run(steps(later=[dict(READ, when_last_user_contains=ASK_F2)]), ("--rounds", "3", "--no-probe", "--seed", "2"))
    ok("delegate-check e2e: a model that answers wrongly in BOTH arms (even when it read the whole log itself; here the scripted answers belong to another log): INCONCLUSIVE (exit 1) saying the baseline was wrong "
       "(first question 3 of 3 rounds, no detail question right), never \"nothing was made up\"; the numbers are still printed and the conclusion asks for the output",
       r.returncode == 1 and "VERDICT INCONCLUSIVE: even after reading the whole log itself the model answered wrongly (first question wrong in 3 of 3 rounds, 0 of 6 detail questions right)" in r.stdout
       and "first question answered wrongly: reading it yourself 3 · helper 3 (of 3 pairs)" in r.stdout and "NUMBERS" in r.stdout and "结论：没测出来（就算自己把整份日志读一遍，模型也经常答错" in r.stdout
       and "nothing was made up" not in r.stdout and clean(r), (r.returncode, r.stdout[-900:]))

    # --- a bug in the check itself is not a verdict on the gateway
    def boom(*args, **kw):
        raise RuntimeError("boom %s" % FAKE)

    old_run, old_tmp, buf = dc.run_session, tempfile.tempdir, io.StringIO()
    dc.run_session, tempfile.tempdir = boom, str(tmpd)
    try:
        with contextlib.redirect_stdout(buf):
            rc = dc.main(["--agent-dir", str(a), "--pi", PI, "--seed", "1", "--rounds", "2", "--no-probe"])
    finally:
        dc.run_session, tempfile.tempdir = old_run, old_tmp
    ok("delegate-check: an exception inside a session is reported as \"delegate-check itself crashed\" (with the key blanked), the run goes on, and the verdict is INCONCLUSIVE (exit 1), not a FAIL of the helper; "
       "the temp folders are removed", rc == 1 and "delegate-check itself crashed" in buf.getvalue() and "VERDICT INCONCLUSIVE" in buf.getvalue() and FAKE not in buf.getvalue() and not list(tmpd.glob("pinew-delegate-*")), (rc, buf.getvalue()[-500:]))

    # --- what the throw-away folders hold
    r, n, _ = run(steps(later=[dict(READ, when_last_user_contains=ASK_F2)]), ("--rounds", "2", "--no-probe"), keep=True)
    base_dir, work_dir = sorted(tmpd.glob("pinew-delegate-check-*")), sorted(tmpd.glob("pinew-delegate-work-*"))
    held = {}
    if base_dir and work_dir:
        ag = base_dir[0] / "agent"
        held = {"link": (ag / "models.json").is_symlink() and (ag / "models.json").resolve() == (a / "models.json").resolve(),
                "no_key": all(FAKE.encode() not in f.read_bytes() for d_ in (base_dir[0], work_dir[0]) for f in d_.rglob("*") if f.is_file() and not f.is_symlink()),
                "logs": sorted(p.parent.parent.name for p in work_dir[0].rglob("build.log")), "git": (work_dir[0] / "r1-r" / ".git").is_dir(), "mode": oct(base_dir[0].stat().st_mode & 0o777)}
    ok("delegate-check: the throw-away agent dir holds a LINK to your models.json (no copy of a key anywhere), mode 0700; every session has its own toy project (its own git repo) with its own build.log; "
       "--keep says where it all is", bool(base_dir) and bool(work_dir) and held.get("link") and held["no_key"] and held["logs"] == ["r1-d", "r1-r", "r2-d", "r2-r"] and held["git"] and held["mode"] == "0o700"
       and "kept: " in r.stdout and "VERDICT" in r.stdout, (r.returncode, held, r.stdout[-300:]))
    for k in base_dir + work_dir:
        shutil.rmtree(k, ignore_errors=True)

    # --- the docs say what the tool does and the pitfall it found
    usage = (REPO / "docs" / "USAGE.md").read_text(encoding="utf-8")
    facts = (REPO / "docs" / "FACTS.md").read_text(encoding="utf-8")
    handoff = (REPO / "docs" / "HANDOFF.md").read_text(encoding="utf-8")
    evid = REPO / "docs" / "evidence" / "delegate-check-20261220.txt"
    ok("delegate-check docs: USAGE section 5 names the tool, gives the cost MEASURED once on the real gateway ($0.0529, 192 s) and that --dry-run sends nothing, and carries the real-gateway result (PARTIAL: "
       "works, do not enable by default, say \"read the file yourself\" for details); the /delegate line carries the --tools allowlist pitfall in the spelling that works; FACTS has I11 (the pitfall, with pi versions and n), "
       "I12 (the design, pointing to I13 for the real result) and I13 (the real result, with the evidence file that exists); HANDOFF has pitfalls 34 (the allowlist), 35 (slash commands in RPC), 36 (look at the baseline) "
       "and 37 (a sentence in a tool result is not a constraint)",
       "tools/delegate-check.py" in usage and "**实测一次**" in usage and "$0.0529" in usage and "估算（还没在真网关上量过）" not in usage and "`--dry-run` 只说明、不发请求" in usage
       and "**判 PARTIAL——能用，但别默认开。**" in usage and "FACTS I13" in usage and "`--tools read,delegate --delegate`" in usage and "FACTS I11" in usage
       and "| I11 |" in facts and "pi 1.5.0 和 1.8.0" in facts and "| I12 |" in facts and "真网关结果见 I13" in facts and "真网关结果还没有" not in facts and "| I13 |" in facts
       and "docs/evidence/delegate-check-20261220.txt" in facts and evid.is_file()
       and "\n34. **pi 的 `--tools` 是白名单" in handoff and "\n35. **RPC 里发斜杠命令" in handoff and "\n36. **对照实验的判定，先看对照组自己对不对**" in handoff
       and "\n37. **给模型的一句文字提示不是约束**" in handoff, None)
    header = " ".join((REPO / "tools" / "delegate-check.py").read_text(encoding="utf-8").split('"""')[1].split())
    evidence = evid.read_text(encoding="utf-8")
    ok("delegate-check docs: the measured cost ($0.0529 and 192 s) is one number in the tool's --dry-run text, in its own header, in USAGE, in FACTS I13 and in the last line of the evidence file; the estimate it "
       "replaced ($0.03-0.05, 3-6 minutes) and its source (lesson 8: 28 runs, $0.1758, 14.0 minutes) are still said, and are what the title of FACTS section I says",
       "$0.0529 and 192 s of session time (3.2 minutes)" in dc.DRY and "$0.0529 and 192 s of session time (3.2 minutes)" in header and "$0.0529" in usage and "192 秒" in usage and "$0.0529" in facts and "192 秒" in facts
       and "total: 44 model requests (not counting the helper's own), $0.0529" in evidence and "$0.03-0.05 and 3-6 minutes" in header and "$0.03-0.05 and 3-6 minutes" in dc.DRY
       and "28 runs, $0.1758, 14.0 minutes" in dc.DRY and "28 runs, $0.1758, 14.0 minutes" in header and "$0.1758" in usage and "14.0 分钟" in usage and "28 次运行" in usage and "28 次运行，$0.1758，14.0 分钟" in facts, None)


@check("cc stats")
def c_cc_stats(w):
    """tools/cc-stats.py: read-only, numbers only, for Claude Code transcripts. First synthetic transcripts with known answers (the record
    shapes are the ones Claude Code 2.1.346 wrote in a real run against the mock gateway, plus the older ones its docs describe), then a REAL
    transcript written by the installed `claude` when there is one (so a Claude Code update that changes the format fails here instead of
    silently reading zeros on the user's machine)."""
    import datetime
    import importlib.util
    spec = importlib.util.spec_from_file_location("pinew_cc_stats", str(REPO / "tools" / "cc-stats.py"))
    cc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cc)

    def ts(sec):
        return (datetime.datetime(2026, 12, 8, 6, 0, 0, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=sec)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def use(inp, cw, cr, out):
        return {"input_tokens": inp, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": out, "service_tier": "standard"}

    def tool_use(tid, name, **inp):
        return {"type": "tool_use", "id": tid, "name": name, "input": inp}

    def result(tid, err=False):
        return [{"tool_use_id": tid, "type": "tool_result", "content": "SECRET_TOOL_OUTPUT", "is_error": err}]

    def make(sid, pre, cwd):
        def user(i, sec, content, **kw):
            r = {"parentUuid": None, "isSidechain": False, "type": "user", "message": {"role": "user", "content": content}, "uuid": "%su%s" % (pre, i),
                 "timestamp": ts(sec), "userType": "external", "entrypoint": "cli", "cwd": cwd, "sessionId": sid, "version": "2.1.346"}
            r.update(kw)
            return r

        def asst(i, sec, req, blocks, u, stop="tool_use", model="claude-sonnet-4-5", **kw):
            r = {"parentUuid": None, "isSidechain": False, "type": "assistant", "requestId": req,
                 "message": {"id": "msg_" + req, "type": "message", "role": "assistant", "model": model, "content": blocks, "stop_reason": stop, "usage": u},
                 "uuid": "%sa%s" % (pre, i), "timestamp": ts(sec), "entrypoint": "cli", "cwd": cwd, "sessionId": sid, "version": "2.1.346"}
            r.update(kw)
            return r

        def q(op, sec, content=None):
            r = {"type": "queue-operation", "operation": op, "timestamp": ts(sec), "sessionId": sid}
            if content is not None:
                r["content"] = content
            return r

        def att(i, kind):
            return {"parentUuid": None, "isSidechain": False, "type": "attachment", "attachment": {"type": kind}, "uuid": "%st%s" % (pre, i), "timestamp": ts(0), "sessionId": sid}
        return user, asst, q, att

    root = w.dir / "projects-cc"
    pa, pc = root / "-work-secret-project", root / "-work-other-MARKERX"
    (pa / "SESSION-ID-AAAA" / "subagents").mkdir(parents=True)
    pc.mkdir(parents=True)
    compact = (",", ":")

    def dump(path, rows, extra_lines=()):
        lines = [r if isinstance(r, str) else json.dumps(r, separators=compact) for r in rows]
        for at, text in extra_lines:
            lines.insert(at, text)
        path.write_text("\n".join(lines) + "\n")

    # --- session A: 2 prompts (the 2nd in plan mode), a duplicated call, an edit error, a subagent launch, a notice, an interrupt, a steering message, plan exit, an auto compaction
    user, asst, q, att = make("SESSION-ID-AAAA", "A", "/work/secret-project")
    synthetic = asst(99, 76, "req_err", [{"type": "text", "text": "API Error SECRET_ERR"}], use(0, 0, 0, 0), stop="stop_sequence", model="<synthetic>", isApiErrorMessage=True)
    rows_a = [
        q("enqueue", 0, "SECRET_PROMPT_TEXT refactor"), q("dequeue", 0),
        user(1, 0, "SECRET_PROMPT_TEXT refactor", permissionMode="default", promptId="p1"),
        att(1, "environment"),
        asst(2, 3, "req_1", [{"type": "thinking", "thinking": "SECRET_THINKING"}], use(1, 20000, 0, 20)),
        asst(3, 4, "req_1", [tool_use("t1", "Bash", command="echo SECRET_COMMAND")], use(1, 20000, 0, 80)),
        user(4, 5, result("t1")),
        asst(5, 8, "req_2", [tool_use("t2", "Edit", file_path="/work/secret-project/x.py")], use(5, 100, 20000, 120)),
        user(6, 9, result("t2", True)),
        asst(7, 12, "req_3", [tool_use("t3", "Agent", subagent_type="Explore", prompt="SECRET_SUB_TASK")], use(3, 200, 20100, 60)),
        q("enqueue", 12.5, "SECRET_STEER_MID"),
        user(8, 13, result("t3")),
        {"parentUuid": None, "isSidechain": False, "type": "attachment", "attachment": {"type": "queued_command", "prompt": "SECRET_STEER_MID", "commandMode": "prompt"},
         "uuid": "Aq1", "timestamp": ts(12.5), "sessionId": "SESSION-ID-AAAA"},
        q("remove", 13.1, "SECRET_STEER_MID"),
        user(9, 14, "<task-notification>\n<task-id>abc</task-id>\n</task-notification>", origin={"kind": "task-notification"}, promptSource="system", turnOrigin="task_notification"),
        asst(10, 16, "req_4", [{"type": "text", "text": "SECRET_ANSWER"}], use(0, 300, 20300, 40), stop="end_turn"),
        user(11, 20, [{"type": "text", "text": "[Request interrupted by user]"}]),
        q("enqueue", 50, "SECRET_STEER"), q("dequeue", 58),
        q("enqueue", 60, "second SECRET_PROMPT"), q("dequeue", 60),
        user(12, 60, "second SECRET_PROMPT", permissionMode="plan"),
        att(2, "plan_mode"),
        asst(13, 63, "req_5", [tool_use("t4", "ExitPlanMode", plan="SECRET_PLAN")], use(2, 100, 20600, 30)),
        user(14, 64, result("t4")),
        q("enqueue", 70, "/compact"), q("dequeue", 70),
        user(15, 70, "<command-name>/compact</command-name>\n<command-message>compact</command-message>"),
        {"parentUuid": None, "logicalParentUuid": "Aa13", "type": "system", "subtype": "compact_boundary", "content": "Conversation compacted", "isMeta": False, "level": "info",
         "timestamp": ts(71), "uuid": "Acb1", "compactMetadata": {"trigger": "auto", "preTokens": 345000}, "sessionId": "SESSION-ID-AAAA"},
        user(16, 71, "This session is being continued from a previous conversation. SECRET_SUMMARY", isCompactSummary=True, isVisibleInTranscriptOnly=True),
        user(17, 71, "<local-command-caveat>Caveat: SECRET_CAVEAT</local-command-caveat>", isMeta=True),
        asst(18, 75, "req_6", [{"type": "text", "text": "ok"}], use(10, 5000, 0, 20), stop="end_turn"),
        synthetic,
        {"type": "cost-state", "sessionId": "SESSION-ID-AAAA", "totalCostUSD": 1.5, "totalAPIDuration": 120000, "totalToolDuration": 30000, "totalDuration": 600000,
         "totalLinesAdded": 40, "totalLinesRemoved": 10, "modelUsage": {}},
        {"type": "last-prompt", "lastPrompt": "SECRET_LAST_PROMPT", "leafUuid": "Aa18", "sessionId": "SESSION-ID-AAAA"},
        {"type": "api-request-blob", "sessionId": "SESSION-ID-AAAA", "hash": "h", "message": {"content": [{"type": "text", "text": "SECRET_BLOB"}]}},
        {"type": "mode", "mode": "plan", "sessionId": "SESSION-ID-AAAA"}]
    dump(pa / "SESSION-ID-AAAA.jsonl", rows_a, extra_lines=[(3, "{this line is cut off"), (5, json.dumps({"type": "api-request-blob", "message": "SECRET_SPACED_BLOB"}))])

    # --- the subagent's own transcript (Claude Code 2.1.x: <session>/subagents/agent-<id>.jsonl, every row isSidechain)
    user_s, asst_s, _q, _a = make("SESSION-ID-AAAA", "S", "/work/secret-project")
    rows_s = [user_s(1, 6, "SECRET_SUB_TASK explore", isSidechain=True, agentId="abc"),
              asst_s(2, 7, "req_s1", [tool_use("s1", "Bash", command="ls")], use(1, 500, 6000, 10), isSidechain=True, agentId="abc"),
              user_s(3, 8, result("s1"), isSidechain=True, agentId="abc"),
              asst_s(4, 9, "req_s2", [{"type": "text", "text": "SECRET_REPORT"}], use(1, 100, 6500, 15), stop="end_turn", isSidechain=True, agentId="abc")]
    dump(pa / "SESSION-ID-AAAA" / "subagents" / "agent-abc.jsonl", rows_s)

    # --- session C (another project, the next day): ONE long run of 32 calls (>= budget-guard soft 30), a gateway that puts the whole prompt in input_tokens,
    #     web / MCP / old-name Task tools
    user_c, asst_c, _q2, _a2 = make("SESSION-ID-CCCC", "C", "/work/other")
    base = 90000
    names = {1: "WebSearch", 2: "mcp__ctx7__resolve-library-id", 3: "Task"}
    rows_c = [user_c(0, base, "SECRET_PROMPT_C go")]
    for k in range(1, 32):
        rows_c.append(asst_c(k, base + 20 * k, "req_c%d" % k, [tool_use("c%d" % k, names.get(k, "Read"), file_path="/work/other/f.py")], use(50000, 0, 40000, 10)))
        rows_c.append(user_c("r%d" % k, base + 20 * k + 1, result("c%d" % k)))
    rows_c.append(asst_c(32, base + 640, "req_c32", [{"type": "text", "text": "done"}], use(50000, 0, 40000, 10), stop="end_turn"))
    dump(pc / "SESSION-ID-CCCC.jsonl", rows_c)

    # --- a continuation file that copies rows of session A (same row uuids) and adds one prompt: the copies must not be counted again
    user_d, asst_d, _q3, _a3 = make("SESSION-ID-DDDD", "A", "/work/secret-project")
    copy = [r for r in rows_a[:17] if isinstance(r, dict) and r.get("type") in ("user", "assistant")]
    for r in copy:
        r["sessionId"] = "SESSION-ID-DDDD"
    dump(pa / "SESSION-ID-DDDD.jsonl", copy + [user_d("new", 200, "SECRET_PROMPT_D after resume", uuid="Dnew")])

    seen = set()
    sa = cc.scan(str(pa / "SESSION-ID-AAAA.jsonl"), False, seen)
    ss_ = cc.scan(str(pa / "SESSION-ID-AAAA" / "subagents" / "agent-abc.jsonl"), True, seen)
    views = [cc.run_view(sa, r) for r in sa["runs"]]
    got = (len(sa["calls"]), sa["prompts"], sa["bad"], [(v["calls"], v["out"], v["tools"], v["agents"], v["interrupted"], v["mode"], v["steer"]) for v in views], sa["tools"],
           sa["interrupts"], sa["plan_prompts"], sa["plan_exit"], sa["plan_attach"], sa["compactions"], sorted(c["prompt"] for c in sa["calls"].values() if c["post"]),
           max(c["prompt"] for c in sa["calls"].values()), dict(sa["slash"]), dict(sa["origins"]), dict(sa["agent_types"]), sa["api_errors"],
           [round(d, 1) for d in sa["queue_delays"]], sa["cost"]["lines"], len(ss_["sub_calls"]), sorted(ss_["agent_ids"]), ss_["sub_tools"], ss_["tools"],
           sa["steer"], [round(d, 1) for d in sa["steer_waits"]], sa["queued_cmd"], dict(sa["queue"]))
    want = (6, 2, 1, [(4, 300.0, 3, 1, True, "default", 1), (2, 50.0, 1, 0, False, "plan", 0)],
            {"Bash": [1, 0], "Edit": [1, 1], "Agent": [1, 0], "ExitPlanMode": [1, 0]},
            1, 1, 1, 1, [("auto", 345000.0)], [5010.0], 20702.0, {"compact": 1}, {"task-notification": 1}, {"Explore": 1}, 1,
            [0.0, 8.0, 0.0, 0.0], 50.0, 2, ["abc"], {"Bash": [1, 0]}, {}, 1, [0.6], 1, {"enqueue": 5, "dequeue": 4, "remove": 1})
    ok("cc-stats: a transcript with known answers is read right (one call per request id although it is written as 2 rows, 2 runs with their output / tools / agents, an edit error, an interrupt, a plan-mode prompt, an auto compaction with the prompt left after it, a task notice and a compact summary that are not prompts, a follow-up that waited 8 s behind a busy run, a STEERING message taken into the running turn after 0.6 s (enqueue + queued_command + remove), a subagent file)",
       got == want, [(i, g, x) for i, (g, x) in enumerate(zip(got, want)) if g != x])

    def tree_hash():
        return hashlib.sha256(repr(sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*") if p.is_file())).encode()).hexdigest()
    before = tree_hash()
    cmd = [sys.executable, "-I", str(REPO / "tools" / "cc-stats.py"), "--dir", str(root)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    out = r.stdout
    want_out = ("4 files", "= 2 sessions with model calls + 1 subagent transcripts", "1 unreadable lines", "3 runs with model calls",
                "pinew budget-guard SOFT (calls >= 30 or output >= 40.0k): 1 runs (33.3%); by calls 1, by output 0",
                "pinew budget-guard HARD (calls >= 60 or output >= 80.0k): 0 runs",
                "runs of 10 minutes or more: 1 (30 minutes or more: 0; 60 or more: 0); by active time: 1 (0; 0)",
                "runs that launched a subagent: 2; that you interrupted: 1; started in plan mode: 1; that you steered: 1",
                "compactions: 1 events (auto 1) in 1 sessions (50.0% of sessions)", "tokens before compaction min 345.0k",
                "prompt of the first call after it (what is left) min 5.0k",
                "1 messages in 1 runs (33.3% of runs); per such run median 1, max 1; seconds until taken median 0.6, p90 0.6, max 0.6",
                "queued_command notices that are messages (cross-check): 1",
                "follow-ups (waited >= 2 s behind a busy run, then ran as their own prompt): 1 of 4 dequeued messages; median wait 8.0 s, max 8.0 s; queue operations: enqueue 5, dequeue 4, remove 1",
                "interrupts (Esc): 1 in 1 sessions (33.3% of runs)",
                "plan mode: 1 of your prompts were sent in it; ExitPlanMode calls 1, EnterPlanMode calls 0, plan_mode notices 1; 1 sessions used it",
                "subagents: 2 launches from the main thread (types: ", "1 distinct subagent runs found in transcripts; 2 subagent calls = 5.0% of all calls",
                "slash commands: compact 1", "task-notification 1", "web tools (WebSearch + WebFetch): 1 calls; MCP servers (tool calls): ctx7 1",
                "calls where input_tokens looks like the whole prompt (the gateway counts cache reads inside it): 32 of 38",
                "sessions whose peak prompt reached: 50.0k: 1", "lines added + removed (Claude Code's own counter, 1 sessions) min 50",
                "model 0.0 h, tools 0.0 h, sessions' wall clock 0.2 h", "stop reasons (calls): tool_use 35, end_turn 3; API error rows 1",
                "100.0% came back as an error", "models (calls): claude-sonnet-4-5 38",
                "2026-12-08 .. 2026-12-09 (UTC)",
                "2026-12     2 sessions,     3 runs,     3 prompts,    1 steering messages,     38 calls (0 with a prompt >= 350.0k), compactions auto 1 / manual 0")
    want_re = (r"\n  Read\s+28 calls \(80\.0%\),\s+0\.0% came back as an error", r"\n  Edit\s+1 calls \(\s*2\.9%\),\s+100\.0% came back as an error",
               r"\n    <10\s+2 runs \(66\.7%\); output 175; [0-9.]+ min; steered 50%, interrupted 50%, subagent 50%",
               r"\n    30-59\s+1 runs \(33\.3%\); .*steered 0%, interrupted 0%, subagent 100%",
               r"\n    claude-sonnet-4-5\s+prompt median [0-9.]+k, p90 [0-9.]+k, max 50\.0k; calls >= 350\.0k: 0\.0%")
    ok("cc-stats: the summary of the folder says 2 sessions + 1 subagent transcript, 3 runs, 1 SOFT run (32 calls, by calls only), 1 auto compaction (345.0k before, 5.0k left), 1 steering message, 1 interrupt, plan mode used once, 2 subagent launches, web and MCP tools, the whole-prompt gateway convention in 32 of 38 calls, and the copy of session A in the continuation file is not counted twice",
       r.returncode == 0 and all(x in out for x in want_out) and all(re.search(x, out) for x in want_re),
       ([x for x in want_out if x not in out], [x for x in want_re if not re.search(x, out)], out[:400], r.stderr[-300:]))
    leaks = ("secret-project", "other-MARKERX", "SECRET_", "SESSION-ID", "/work/", "-work-", str(w.dir), "abc")
    ok("cc-stats: it prints no path, project name, session id, agent id or message text (prompts, tool input / output, thinking, summaries, last-prompt and request-blob rows) and it changes nothing in the folder it reads",
       not any(x in out + r.stderr for x in leaks) and tree_hash() == before, [x for x in leaks if x in out + r.stderr])
    r2 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "cc-stats.py"), "--dir", str(w.dir / "no-such-folder")], capture_output=True, text=True, timeout=60)
    r3 = subprocess.run(cmd + ["--since", "2026-12-09"], capture_output=True, text=True, timeout=60)
    r6 = subprocess.run(cmd + ["--only", "markerx"], capture_output=True, text=True, timeout=60)
    ok("cc-stats: a missing folder exits 2 with one line; --since drops the sessions that started earlier; --only keeps the project folders whose name contains the text and never prints the text",
       r2.returncode == 2 and len(r2.stderr.strip().splitlines()) == 1 and "= 1 sessions with model calls + 0 subagent transcripts" in r3.stdout and "3 files left out" in r3.stdout
       and "= 1 sessions with model calls + 0 subagent transcripts" in r6.stdout and "3 files left out" in r6.stdout and "markerx" not in (r6.stdout + r6.stderr).lower(),
       (r2.returncode, r2.stderr, r3.stdout[:260], r6.stdout[:260]))

    odd = w.dir / "projects-odd" / "-odd-project"
    odd.mkdir(parents=True)
    (odd / "garbage.jsonl").write_bytes(b"\xff\xfe\x00 not json at all \x80\n[1, 2, 3]\n\"just a string\"\nnull\n")
    (odd / "weird.jsonl").write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "timestamp": "not a time", "message": None},
        {"type": "user", "timestamp": ts(1), "message": {"role": "user", "content": 5}, "uuid": 7},
        {"type": "user", "timestamp": ts(2), "message": {"role": "user", "content": [None, 3, {"type": "text", "text": None}, {"type": "tool_result", "tool_use_id": [], "is_error": "yes"}]}},
        {"type": "user", "timestamp": ts(3), "message": {"role": "user", "content": "plain"}, "permissionMode": 5, "promptSource": {}, "origin": "x", "turnOrigin": 3},
        {"type": "assistant", "timestamp": ts(4), "message": {"role": "assistant", "model": None, "usage": {"input_tokens": "12", "output_tokens": None, "cache_read_input_tokens": True}, "content": "text"}},
        {"type": "assistant", "timestamp": ts(5), "requestId": 9, "message": {"role": "assistant", "model": "m", "usage": {"input_tokens": 1e999, "output_tokens": -5, "cache_read_input_tokens": 3.5},
                                                                           "content": [{"type": "tool_use", "id": 1, "name": None, "input": 3}, {"type": "tool_use", "name": "Agent", "input": None}]}},
        {"type": "assistant", "timestamp": ts(6), "message": None},
        {"type": "system", "timestamp": ts(7), "subtype": "compact_boundary", "compactMetadata": "x"}, {"type": "system", "subtype": 5},
        {"type": "queue-operation", "timestamp": ts(8), "operation": ["x"]}, {"type": "queue-operation", "operation": "dequeue"},
        {"type": "attachment", "attachment": 3}, {"type": "cost-state", "totalDuration": "soon"}, {"type": "mode", "mode": {}}, {"type": ["unknown"]}, {"type": "unknown-future-row", "timestamp": ts(9)}]) + "\n")
    r5 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "cc-stats.py"), "--dir", str(odd.parent)], capture_output=True, text=True, timeout=60)
    ok("cc-stats: garbage bytes, odd JSON shapes, nulls, strings where numbers or lists go, infinite numbers, empty queues and unknown record types do not stop it (exit 0, a summary comes out)",
       r5.returncode == 0 and "== Claude Code sessions: 2 files" in r5.stdout and "Traceback" not in r5.stderr, (r5.returncode, r5.stdout[:300], r5.stderr[-300:]))

    # --- rows whose timestamps run backwards (a resumed file): a run's time must never come out negative (the first real output showed -5558 minutes)
    back = w.dir / "projects-back" / "-back-project"
    back.mkdir(parents=True)
    user_b, asst_b, _q4, _a4 = make("SESSION-ID-BBBB", "B", "/work/back")
    dump(back / "SESSION-ID-BBBB.jsonl", [
        user_b(1, 1000, "SECRET_PROMPT_B go"),
        asst_b(2, 500, "req_b1", [tool_use("b1", "Bash", command="ls")], use(5, 100, 0, 10)),
        user_b(3, 400, result("b1")),
        asst_b(4, 600, "req_b2", [{"type": "text", "text": "done"}], use(5, 100, 0, 10), stop="end_turn")])
    sb = cc.scan(str(back / "SESSION-ID-BBBB.jsonl"), False, set())
    vb = [cc.run_view(sb, r) for r in sb["runs"]]
    r8 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "cc-stats.py"), "--dir", str(back.parent)], capture_output=True, text=True, timeout=60)
    minute_lines = [l for l in r8.stdout.splitlines() if "minutes" in l]
    ok("cc-stats: rows whose timestamps run backwards never give a negative run time (wall or active), in the numbers or in the printed lines",
       len(vb) == 1 and vb[0]["calls"] == 2 and vb[0]["wall"] == 0.0 and vb[0]["active"] == 0.0 and r8.returncode == 0 and minute_lines
       and not any(re.search(r"(?<![A-Za-z0-9])-\d", l) for l in minute_lines), (vb, minute_lines))

    # FACTS N46 / N47: the user's own Claude Code usage, as he pasted the first version's output (docs/evidence/cc-stats-20261212.txt)
    ev = (REPO / "docs" / "evidence" / "cc-stats-20261212.txt").read_text(encoding="utf-8")
    facts = (REPO / "docs" / "FACTS.md").read_text(encoding="utf-8").splitlines()
    row46 = next((l for l in facts if l.startswith("| N46 |")), "")
    row47 = next((l for l in facts if l.startswith("| N47 |")), "")
    want_ev = ("269 files", "212 sessions with model calls", "612 runs with model calls", "auto 589, default 25, plan 4, acceptEdits 1",
               "pinew budget-guard SOFT (calls >= 30 or output >= 40.0k): 135 runs (22.1%); by calls 111, by output 101",
               "pinew budget-guard HARD (calls >= 60 or output >= 80.0k): 64 runs (10.5%); by calls 47, by output 39",
               "enqueue 896, dequeue 680, remove 216", "queued_command 250", "median 134.0k | p75 196.1k | p90 278.6k | max 839.9k",
               "compactions: 9 events (auto 5, manual 4) in 6 sessions", "350.0k: 2037 (16.5%)", "2026-09-28 .. 2026-12-10",
               "MiniMax-M3.1-Flash 5651, deepseek-v4.1-flash 3686, claude-sonnet-5.5 1696")
    want_46 = ("212 个会话", "612 个运行", "12,343", "589", "135/612 = 22.1%", "64/612 = 10.5%", "134.0k", "216", "250", "456.4k", "16.5%", "76.6%", "n = 212")
    want_47 = ("enqueue", "queued_command", "remove", "2.1.346", "216", "250", "13 条")
    ok("FACTS N46 / N47: the stored output of his Claude Code sessions says 212 sessions, 612 runs, auto mode 589 of 619 prompts, 22.1% of runs over the SOFT and 10.5% over the HARD budget-guard limit (135/612, 64/612), peak prompt median 134.0k, 16.5% of calls at 350k or more, 9 compactions, remove 216 / queued_command 250; N46 and N47 quote the same",
       all(x in ev for x in want_ev) and round(100.0 * 135 / 612, 1) == 22.1 and round(100.0 * 64 / 612, 1) == 10.5
       and all(x in row46 for x in want_46) and all(x in row47 for x in want_47),
       ([x for x in want_ev if x not in ev], [x for x in want_46 if x not in row46], [x for x in want_47 if x not in row47]))

    # --- a REAL transcript, written by the installed Claude Code against the mock gateway
    claude = shutil.which("claude")
    if not claude:
        print("SKIP  cc-stats: no `claude` on PATH, so no real transcript to read")
        return
    ver = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL).stdout.strip().split()[0:1]
    conf = w.dir / "cc-real-conf"
    work = w.dir / "cc-real-work"
    conf.mkdir()
    work.mkdir()
    (work / "a.txt").write_text("line one\n")
    w.set_script([{"tool": "Bash", "arguments": {"command": "echo hello-from-mock", "description": "say hello"}},
                  {"tool": "Read", "arguments": {"file_path": str(work / "a.txt")}},
                  {"tool": "Bash", "arguments": {"command": "ls /nonexistent-dir-xyz", "description": "fail on purpose"}}], "done: all steps ran")
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % w.port, method="POST"), timeout=5).read()
    except OSError:
        pass
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(w.dir / "cc-real-home"), "CLAUDE_CONFIG_DIR": str(conf), "ANTHROPIC_BASE_URL": "http://127.0.0.1:%d" % w.port,
           "ANTHROPIC_API_KEY": "sk-mock-0000", "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1", "IS_SANDBOX": "1"}
    p = subprocess.run([claude, "-p", "SECRET_REAL_CC_PROMPT run the steps", "--output-format", "json", "--permission-mode", "bypassPermissions",
                        "--disallowedTools", "WebFetch,WebSearch", "--model", "claude-sonnet-4-5"],
                       cwd=str(work), env=env, capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    files = sorted((conf / "projects").rglob("*.jsonl")) if (conf / "projects").is_dir() else []
    if p.returncode != 0 or not files:
        print("SKIP  cc-stats: the installed claude could not be run against the mock here (exit %s, %d transcripts): %s" % (p.returncode, len(files), (p.stderr or p.stdout)[-160:].replace("\n", " ")))
        return
    real = cc.scan(str(files[0]), False, set())
    got = (len(files), real["prompts"], len(real["calls"]), [cc.run_view(real, r)["calls"] for r in real["runs"]], real["tools"], real["bad"], real["compactions"], real["interrupts"])
    ok("cc-stats: a transcript written by this Claude Code (%s) is read right (1 file, 1 prompt, 4 model calls in 1 run, Bash 2 with 1 error, Read 1, nothing unreadable, no compaction, no interrupt)" % (ver[0] if ver else "?"),
       got == (1, 1, 4, [4], {"Bash": [2, 1], "Read": [1, 0]}, 0, [], 0), got)
    r7 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "cc-stats.py"), "--dir", str(conf / "projects")], capture_output=True, text=True, timeout=60)
    ok("cc-stats: the summary of that real transcript names the Claude Code version, has no path or prompt text and no unknown-format warning",
       r7.returncode == 0 and "= 1 sessions with model calls" in r7.stdout and (not ver or ver[0] in r7.stdout) and "WARNING" not in r7.stdout
       and not any(x in r7.stdout for x in ("SECRET_REAL_CC_PROMPT", str(w.dir), str(work))), r7.stdout[:300])

    # --- a REAL steering message: typed through the SDK stream while a run is going (that is how the desktop app sends yours). The first version of this
    #     tool counted only "dequeue" and so read 13 steering messages where the user's own data holds about 216 ("remove" + a queued_command notice).
    conf2, work2, outp = w.dir / "cc-steer-conf", w.dir / "cc-steer-work", w.dir / "cc-steer-out.jsonl"
    conf2.mkdir()
    work2.mkdir()
    w.set_script([{"tool": "Bash", "arguments": {"command": "sleep 3; echo step%d" % i, "description": "step %d" % i}} for i in range(1, 5)], "all done")
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/__reset" % w.port, method="POST"), timeout=5).read()
    except OSError:
        pass
    proc = subprocess.Popen([claude, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions",
                             "--disallowedTools", "WebFetch,WebSearch", "--model", "claude-sonnet-4-5"],
                            cwd=str(work2), env=dict(env, CLAUDE_CONFIG_DIR=str(conf2)), stdin=subprocess.PIPE, stdout=open(outp, "w"), stderr=subprocess.DEVNULL, text=True)

    def send(t):
        proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": t}}) + "\n")
        proc.stdin.flush()
    sent = False
    try:
        send("SECRET_REAL_FIRST do the steps")
        t0 = time.time()
        while time.time() - t0 < 60 and not sent:                   # wait until the first tool call is on its way, then type while the model works
            for f in ((conf2 / "projects").rglob("*.jsonl") if (conf2 / "projects").is_dir() else []):
                if any(b'"type":"assistant"' in l and b'"type":"tool_use"' in l for l in f.read_bytes().splitlines()):
                    send("SECRET_REAL_STEER also say hello at the end")
                    sent = True
                    break
            time.sleep(0.2)
        t1 = time.time()
        while sent and time.time() - t1 < 90 and '"type":"result"' not in outp.read_text(errors="replace"):
            time.sleep(0.3)
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
    files2 = sorted((conf2 / "projects").rglob("*.jsonl")) if (conf2 / "projects").is_dir() else []
    if not files2 or not sent:
        print("SKIP  cc-stats: the installed claude did not start a stream-json run here (%d transcripts, message sent: %s)" % (len(files2), sent))
        return
    sc = cc.scan(str(files2[0]), False, set())
    got = (sc["steer"], sc["queued_cmd"], dict(sc["queue"]).get("remove", 0), sc["prompts"], len(sc["runs"]), [cc.run_view(sc, r)["calls"] for r in sc["runs"]], [cc.run_view(sc, r)["steer"] for r in sc["runs"]])
    ok("cc-stats: a message typed while a real Claude Code run is going is read as STEERING (1 message taken into the running turn, a queued_command notice, queue 'remove'; not a second prompt; 1 run of 5 calls)",
       got == (1, 1, 1, 1, 1, [5], [1]), got)
    r9 = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "cc-stats.py"), "--dir", str(conf2 / "projects")], capture_output=True, text=True, timeout=60)
    ok("cc-stats: the summary of that run says 1 steering message in 1 run and prints none of the text typed",
       r9.returncode == 0 and "1 messages in 1 runs (100.0% of runs)" in r9.stdout and "that you steered: 1" in r9.stdout and "SECRET_REAL" not in r9.stdout, r9.stdout[:300])


@check("upgrade drill")
def c_drill(w):
    """tools/upgrade-drill.py files a red check under version-bound (pi's own prompt changed) or functional (pinew broke) by the check's NAME.
    pi 1.9.1 showed what a wrong name costs: the delegate check also compared the prefix with the golden file, so the drill called a pure
    prompt change 'do not upgrade'."""
    import ast
    import importlib.util
    spec = importlib.util.spec_from_file_location("pinew_drill", str(REPO / "tools" / "upgrade-drill.py"))
    drill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drill)
    out = ["pi 1.9.1 · work dir /tmp/x · mock port 1", "PASS  prefix: append-only",
           "FAIL  golden: system+tools equal tools/golden/request.json (else: intended? --update-golden)", "        was 1647 tokens, now 1677",
           "FAIL  golden: the copied v1 still produces the recorded baseline request",
           "FAIL  delegate: off by default - the tool is registered but not in the tool table", "        the helper tool is in the table",
           "", "failed:", "  FAIL  golden: system+tools equal tools/golden/request.json", "        was 1647 tokens, now 1677", "  FAIL  delegate: off by default", "",
           "220 checks, 3 failed, 98 s"]
    summary, hard, soft = drill.sort_failures(out)
    ok("upgrade drill: a red `golden:` check is version-bound (with its detail line), any other red check is functional, the closing recap does not count one twice",
       summary == "220 checks, 3 failed, 98 s" and len(soft) == 2 and soft[0][1].strip() == "was 1647 tokens, now 1677" and len(hard) == 1
       and hard[0][0].startswith("FAIL  delegate:"), (summary, soft, hard))
    ok("upgrade drill: verdicts - a functional failure = do not upgrade; only golden failures = upgradeable after re-recording the fingerprint; none = green; no summary line is None",
       "不能升" in drill.verdict_of(hard, soft, "1.9.1") and "黄金指纹" in drill.verdict_of([], soft, "1.9.1") and "全绿" in drill.verdict_of([], [], "1.9.1")
       and drill.sort_failures(["pi 1.9.1"]) == (None, [], []))

    def unnamed(src):                          # names of the checks that read GOLDEN but are not called `golden: ...`
        bad = []
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "ok" and len(node.args) >= 2:
                if any(isinstance(n, ast.Name) and n.id == "GOLDEN" for a in node.args[1:] for n in ast.walk(a)):
                    first = node.args[0]
                    while isinstance(first, ast.BinOp):                 # "name %s" % x
                        first = first.left
                    text = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else ""
                    if not text.startswith("golden:"):
                        bad.append(text[:60])
        return bad
    combined = 'ok("delegate: off", "delegate" not in tools and base["sha256"] == json.loads(GOLDEN.read_text())["current"]["sha256"])'
    ok("upgrade drill: every check that compares with the golden file is named `golden: ...` (and the detector does flag the old combined delegate check)",
       unnamed((REPO / "tools" / "check.py").read_text(encoding="utf-8")) == [] and unnamed(combined) == ["delegate: off"],
       (unnamed((REPO / "tools" / "check.py").read_text(encoding="utf-8")), unnamed(combined)))


@check("speed probe")
def c_speed(w):
    sys.path.insert(0, str(REPO / "bench" / "arena"))
    try:
        import arena_speed as sp
    finally:
        sys.path.pop(0)

    def run(arm, pair, out, llm, **kw):
        return dict({"arm": arm, "pair": pair, "output": out, "llm_s": llm, "error": None, "timed_out": False, "tool_calls": 0, "n": 0, "first_in_pair": arm == sp.order(pair)[0],
                     "first_prompt": 1736 if arm == "plain" else 2123, "first_cache_read": 189, "system_sections": None, "payload_sha": None, "payload_parts": None}, **kw)

    def rows(plain_s, pinew_s, n=4, out=3000):
        return [run(a, p, out, out / (plain_s if a == "plain" else pinew_s)) for p in range(1, n + 1) for a in sp.order(p)]
    ok("speed probe: the order flips every pair (plain pi first in odd pairs, pinew first in even ones), so neither arm always goes first",
       sp.order(1) == ("plain", "pinew") and sp.order(2) == ("pinew", "plain") and sp.order(3) == ("plain", "pinew") and sp.order(4) == ("pinew", "plain"))
    equal, split, flipped = rows(100, 100), rows(45, 109), rows(109, 45)
    edge_lo, edge_hi = rows(100, 149), rows(100, 150)
    v = {k: sp.verdict(x) for k, x in (("equal", equal), ("split", split), ("flipped", flipped), ("lo", edge_lo), ("hi", edge_hi))}
    ok("speed probe: equal speeds read OK; plain pi at 45 and pinew at 109 tokens/s (the replication of 2026-12-06) read WARNING 'pinew decodes 2.4x faster', and the other way round names plain pi; "
       "1.49x is OK and 1.50x is a WARNING (supplement 3's line)",
       v["equal"][0] == "ok" and v["split"][0] == "warning" and "pinew decodes 2.4x faster" in v["split"][1] and "void, not \"not confirmed\"" in v["split"][1]
       and v["flipped"][0] == "warning" and "plain pi decodes 2.4x faster" in v["flipped"][1] and v["lo"][0] == "ok" and v["hi"][0] == "warning", {k: x for k, x in v.items()})
    short = rows(100, 100, out=1999)
    broken = [dict(r, error="llm error: HTTP 500") if r["arm"] == "pinew" else r for r in equal]
    timed = [dict(r, timed_out=True) if r["arm"] == "plain" else r for r in equal]
    vs = [sp.verdict(x) for x in (short, broken, timed)]
    ok("speed probe: a run shorter than 2,000 output tokens, one that errored and one that timed out give no speed (no verdict, and it says which arm is missing)",
       all(c == "few" for c, _ in vs) and "plain pi and pinew" in vs[0][1] and vs[1][1].startswith("NO VERDICT: pinew has no run") and vs[2][1].startswith("NO VERDICT: plain pi has no run")
       and sp.speed(run("plain", 1, 2000, 40.0)) == 50.0 and sp.speed(run("plain", 1, 1999, 40.0)) is None, vs)
    mixed = rows(100, 100)
    mixed[3] = dict(mixed[3], timed_out=True)
    mixed[5] = dict(mixed[5], tool_calls=1)
    text = sp.report(split + [], "speed probe T: pi 1.5.0")
    text2 = sp.report(mixed, "")
    ok("speed probe: the text has the table of pairs (who went first, output, llm seconds, tokens/s, who was faster), the two medians, 'pinew decoded faster in 4 of 4 pairs', the first request of each arm "
       "and the verdict; a timed-out run is marked and a run that used a tool is mentioned",
       text.startswith("speed probe T: pi 1.5.0") and "plain pi: output   llm s   tok/s" in text and "pinew 2.42x" in text and "plain pi 45 (n=4, 45-45) | pinew 109 (n=4, 109-109)" in text
       and "pinew decoded faster in 4 of 4 pairs" in text and "first request, plain pi: 1,736 prompt tokens (189 read from cache)" in text
       and "first request, pinew: 2,123 prompt tokens (189 read from cache)" in text and text.rstrip().endswith("tell me what this printed.")
       and "[timeout]" in text2 and "used a tool although the request said not to" in text2, text + "\n" + text2)

    acc = _load_module("pinew_acceptance_probe", REPO / "tools" / "acceptance.py")
    import contextlib
    import io

    def run_main(argv, rc_probe=0, recorded="1.8.0", now="1.8.0", have="minimax-code/MiniMax-M3.1-Flash"):
        root = w.dir / ("probe-arena-%d" % len(list(w.dir.glob("probe-arena-*"))))
        (root / "configs").mkdir(parents=True)
        pi_note = {"model": have, "bin": "/usr/bin/pi"}
        if recorded is not None:
            pi_note["version"] = recorded
        (root / "configs" / "setup.json").write_text(json.dumps({"pi": pi_note}))
        calls = []

        def fake_arena(*a, capture=False):
            calls.append(list(a))
            return (rc_probe if a[0] == "speedprobe" else 0), ""
        saved = (acc.ARENA, acc.arena, acc.pi_choice, acc.subprocess.run, acc.shutil.which, acc.sys.argv)
        acc.ARENA, acc.arena, acc.pi_choice = root, fake_arena, (lambda args: ("magpie", "minimax-code/MiniMax-M3.1-Flash"))
        def fake_run(cmd, *a, **k):
            if list(cmd)[-1:] == ["--version"]:                      # what `pi --version` says now
                return subprocess.CompletedProcess(cmd, 0, "%s\n" % now, "") if now else subprocess.CompletedProcess(cmd, 127, "", "not found")
            return subprocess.CompletedProcess(cmd, 0, "candidate overlay written\n", "")
        acc.subprocess.run = fake_run
        acc.shutil.which = lambda n: "/usr/bin/" + n if n in ("claude", "pi") else None
        acc.sys.argv = ["acceptance.py"] + argv
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = acc.main()
        finally:
            acc.ARENA, acc.arena, acc.pi_choice, acc.subprocess.run, acc.shutil.which, acc.sys.argv = saved
        return rc, calls, out.getvalue()
    rc, calls, out = run_main(["--probe"])
    want = ["speedprobe", "--pi-config", str(acc.CAND), "--pairs", "4", "--pi-thinking", "low"] + sum([["--payload-dir", str(REPO / d)] for d in acc.PAYLOAD_DIRS], [])
    ok("acceptance --probe: no round, no selftest, no report: one arena call 'speedprobe' with the pinew overlay, the payload folders and 4 pairs, then it tells you what to send",
       rc == 0 and calls == [want] and "ONE request that needs about 3,000 output tokens" in out and "Send me the output above" in out, (rc, calls, out[-400:]))
    rc2, calls2, out2 = run_main(["--probe", "--probe-pairs", "2", "--dry-run"])
    ok("acceptance --probe --dry-run prints the plan (time, cost, the exact arena call) and calls nothing",
       rc2 == 0 and calls2 == [] and "2 pairs = 4 pi runs" in out2 and "about $0.02" in out2 and "arena.py speedprobe --pi-config" in out2 and "nothing was run or written" in out2, (rc2, calls2, out2[-300:]))
    bad = [run_main(["--probe"] + x)[0:2] for x in (["--tag", "rep1"], ["--sequential"], ["--flip"], ["--tasks", "p05", "--pairs", "2"], ["--probe-pairs", "0"])]
    rc3, calls3, out3 = run_main(["--probe"], rc_probe=1)
    ok("acceptance --probe is its own thing: with a round's options it is refused (exit 2, nothing called), and a probe that fails says so and exits 1",
       all(rc == 2 and calls == [] for rc, calls in bad) and rc3 == 1 and "the probe did not finish (exit 1)" in out3, (bad, rc3, out3[-200:]))
    setup_call = ["setup", "--pi-provider", "magpie", "--pi-model", "minimax-code/MiniMax-M3.1-Flash"]
    rc4, calls4, out4 = run_main(["--probe"], recorded="1.5.0", now="1.8.0")
    rc5, calls5, out5 = run_main(["--probe"], now=None)
    rc6, calls6, out6 = run_main(["--probe"], have="other-provider/other-model")
    rc7, calls7, out7 = run_main(["--probe"], recorded=None)
    ok("acceptance: after a pi upgrade the arena setup is redone first (free): a recorded 1.5.0 against a running 1.8.0, a pi that does not run, a setup with no version note "
       "and a different model each call 'setup' before the probe and say why (not for a different model); the same pi and model skip it",
       rc4 == rc5 == rc6 == rc7 == 0 and calls4 == [setup_call, want] and "pi is 1.8.0 now, the arena setup recorded 1.5.0" in out4
       and calls5 == [setup_call, want] and "pi is not runnable now, the arena setup recorded 1.8.0" in out5
       and calls6 == [setup_call, want] and "pi is" not in out6 and calls7 == [setup_call, want] and "recorded no version" in out7 and calls == [want],
       (calls4, out4[:200], calls5, out5[:200], calls6, calls7, out7[:200]))
    fake_pi = w.dir / "fake-pi-version"
    fake_pi.mkdir()
    cases = {}
    for name, body in (("plain", "echo 1.8.0"), ("words", "echo 'pi 1.8.0-beta.2 (managed)'"), ("fails", "echo 1.8.0; exit 3"), ("silent", "true")):
        f = fake_pi / name
        f.write_text("#!/bin/sh\n" + body + "\n")
        f.chmod(0o755)
        cases[name] = acc.pi_version_of(f)
    ok("acceptance: pi_version_of reads the first version-like token of `pi --version` ('1.8.0', and '1.8.0-beta.2' from a longer line); a failing, silent or missing binary gives None",
       cases == {"plain": "1.8.0", "words": "1.8.0-beta.2", "fails": None, "silent": None} and acc.pi_version_of(fake_pi / "missing") is None, cases)


@check("installer: arena data survives an update")
def c_inst_carry(w):
    a = w.agent("i-carry")
    inst = w.dir / "carry" / "pinew"
    shutil.copytree(str(w.repo), str(inst))
    w.pinew(a, "install", repo=inst)
    (inst / "bench" / "arena" / "configs").mkdir(parents=True, exist_ok=True)
    (inst / "bench" / "arena" / "configs" / "setup.json").write_text('{"x": 1}')
    (inst / "bench" / "arena" / "runs" / "L").mkdir(parents=True, exist_ok=True)
    (inst / "bench" / "arena" / "runs" / "L" / "results.jsonl").write_text("{}\n")
    new = w.dir / "carry-new" / "pinew"
    shutil.copytree(str(w.repo), str(new))
    pj = json.loads((new / "package.json").read_text())
    pj["version"] = "9.9.6"
    (new / "package.json").write_text(json.dumps(pj, indent=2))
    tgz = w.dir / "pinew-20261127-carry.tar.gz"
    make_archive(new, tgz)
    rc, out = w.pinew(a, "update", "--from", str(tgz), repo=inst)
    prevs = sorted(inst.parent.glob("pinew.prev-*"))
    ok("installer/carry: the arena's configs/ and runs/ move into the new folder on update (an update mid-run keeps its state), not left in the .prev copy",
       rc == 0 and (inst / "bench" / "arena" / "configs" / "setup.json").read_text() == '{"x": 1}' and (inst / "bench" / "arena" / "runs" / "L" / "results.jsonl").exists()
       and prevs and not (prevs[-1] / "bench" / "arena" / "configs").exists(), out[-300:])


# ---------------------------------------------------------------------------------------------------------- hygiene
SECRETS = [re.compile(r"\bsk-(?!selftest)[A-Za-z0-9_-]{20,}"), re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{30,}"),
           re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")]
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
EMAIL_OK = re.compile(r"(@(example\.(com|invalid|org)|localhost\.invalid)$|noreply|@users\.noreply\.github\.com$)")
# The user's home directory must not be written into notes, code or evidence (scrub it to /home/USER when ingesting a result file).
# Built from parts so that this file does not contain it; .gz evidence is read decompressed.
HOME_NEEDLE = "/home/" + "gnk" + "48"


def home_path_hits(repo, files):
    """Files (relative names) that contain the user's home directory; text files and .gz files, anything unreadable is skipped."""
    import gzip
    hits = []
    for f in files:
        p = Path(repo) / f
        if not f or not p.is_file() or p.stat().st_size > 3_000_000:
            continue
        try:
            t = gzip.open(p, "rt", encoding="utf-8").read() if f.endswith(".gz") else p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError, EOFError):
            continue
        if HOME_NEEDLE in t:
            hits.append(f)
    return hits


@check("hygiene")
def c_hygiene(w):
    rep = pinew.baseline_report(REPO)
    ok("hygiene: every baseline file is unchanged or declared in docs/baseline/intentional-changes.txt", not rep["undeclared"] and not rep["missing"], rep)
    files = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True).stdout.decode().split("\0")
    hits = []
    for f in files:
        p = REPO / f
        if not f or not p.is_file() or p.stat().st_size > 3_000_000:
            continue
        try:
            t = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for rx in SECRETS:
            if rx.search(t):
                hits.append("%s: secret-like text" % f)
        for m in EMAIL.finditer(t):
            if not EMAIL_OK.search(m.group(0)):
                hits.append("%s: e-mail address %s" % (f, m.group(0)))
    ok("hygiene: no API keys and no real e-mail addresses in the repo", not hits, "\n".join(hits[:8]))
    home_hits = home_path_hits(REPO, files)
    ok("hygiene: the user's home directory is written nowhere (text files and .gz evidence; scrub it to /home/USER)", not home_hits,
       "\n".join(home_hits[:8]))
    probe = Path(tempfile.mkdtemp(prefix="home-scan-", dir=str(w.dir)))
    try:
        import gzip
        (probe / "note.md").write_text("cwd " + HOME_NEEDLE + "/pi\n", encoding="utf-8")
        with gzip.open(probe / "rows.jsonl.gz", "wt", encoding="utf-8") as g:
            g.write('{"cwd": "' + HOME_NEEDLE + '/x"}\n')
        (probe / "clean.md").write_text("cwd /home/USER/pi\n", encoding="utf-8")
        found = sorted(home_path_hits(probe, ["note.md", "rows.jsonl.gz", "clean.md", "missing.md"]))
    finally:
        shutil.rmtree(probe, ignore_errors=True)
    ok("hygiene: the home-directory scan finds a planted path in a text file and in a .gz file, and nothing else",
       found == ["note.md", "rows.jsonl.gz"], found)
    ok("hygiene: no CLAUDE.md / AGENTS.md at the repo root (pi would read it into the system prompt)",
       not (REPO / "CLAUDE.md").exists() and not (REPO / "AGENTS.md").exists())
    ver = json.loads((REPO / "package.json").read_text())["version"]
    cl = (REPO / "CHANGELOG.md").read_text()
    m = re.search(r"^## \[(\d+\.\d+\.\d+)\][^\n]*\n(.*?)(?=^## \[|\Z)", cl, re.S | re.M)
    ok("hygiene: CHANGELOG top entry = package.json version (%s) and states `prefix:`" % ver, bool(m) and m.group(1) == ver and "prefix:" in m.group(2))
    if RELEASE:
        # v2.1.0 and v2.1.1 were released with a fingerprint written down BEFORE the last edit of config/ (86f2a88a2e4d; the tagged commits say 7fe22fa09b8b): never again
        sha, parts = _load_module("arena_candidate_release", REPO / "tools" / "arena-candidate.py").fingerprint()
        ok("hygiene (--release): the CHANGELOG top entry names this checkout's payload fingerprint (%s)" % sha, bool(m) and sha in m.group(2),
           "computed %s (%s); the entry says: %s" % (sha, parts, re.findall(r"\b[0-9a-f]{12}\b", m.group(2) if m else "")))
    rc, out = subprocess.run([sys.executable, str(REPO / "tools" / "verify-baseline.py")], capture_output=True, text=True).returncode, ""
    ok("hygiene: tools/verify-baseline.py runs (exit 1 is fine: it only lists declared changes)", rc in (0, 1))


# ---------------------------------------------------------------------------------------------------------- installer scenarios
@check("installer: fresh agent dir")
def c_inst_fresh(w):
    a = w.agent("i-fresh")
    t0 = w.tree(a)
    rc, out = w.pinew(a, "install", "--dry-run")
    ok("installer/fresh: --dry-run succeeds and changes nothing", rc == 0 and w.tree(a) == t0 and not (a / ".pinew").exists(), out[-300:])
    rc, out = w.pinew(a, "install")
    ok("installer/fresh: install succeeds, AGENTS.md placed, package registered once", rc == 0 and (a / "AGENTS.md").is_file()
       and json.loads((a / "settings.json").read_text())["packages"] == [os.path.relpath(str(w.repo), str(a))], out[-400:])
    rc, out = w.pinew(a, "install")
    ok("installer/fresh: a second install is a no-op", rc == 0 and "Nothing to change in the agent folder" in out, out[-300:])
    rc, out = w.pinew(a, "undo")
    ok("installer/fresh: undo returns the agent dir byte for byte (settings.json included)", rc == 0 and w.tree(a) == t0, out[-400:])


@check("installer: copied v1")
def c_inst_v1(w):
    a = w.agent("i-v1", v1=True)
    w.pi(a, [])                                   # pi creates auth.json/models-store.json on its first run: take the "before" picture after it
    t0 = w.tree(a)
    rc, out = w.pinew(a, "install", "--dry-run")
    ok("installer/v1: --dry-run lists 11 copies to move and changes nothing", rc == 0 and out.count("move away") == 11 and w.tree(a) == t0, out[-500:])
    rc, out = w.pinew(a, "install")
    ok("installer/v1: install succeeds", rc == 0 and "Done; every change was read back" in out, out[-500:])
    left = [r for r in pinew.MIGRATE if (a / r).exists()]
    ok("installer/v1: no copied v1 file is left in the agent dir", not left, left)
    rc, out = w.pinew(a, "doctor")
    ok("installer/v1: doctor is happy (no double load, nothing shadowed)", rc == 0 and "all good" in out, out[-500:])
    p, rows = w.pi(a, ["--preset", "explore"])
    ok("installer/v1: pi starts (the double-install crash is gone) and --preset explore applies",
       p.returncode == 0 and rows and "READ-ONLY MODE" in sysblob(rows[-1]), p.stderr[-400:])
    rc, out = w.pinew(a, "undo")
    ok("installer/v1: undo restores the copied v1 byte for byte", rc == 0 and w.tree(a) == t0, out[-400:])


@check("installer: modified v1 and user files")
def c_inst_mod(w):
    a = w.agent("i-mod", v1=True)
    (a / "prompts" / "review.md").write_text("my own review prompt\n")
    (a / "AGENTS.md").write_text("my own rules\n")
    (a / "presets.json").write_text('{"mine": {"thinkingLevel": "low"}}\n')
    (a / "extensions").mkdir(exist_ok=True)
    mine = {"extensions/mine.ts": "export default function () {}\n", "prompts/mine.md": "mine\n", "skills/mine/SKILL.md": "---\nname: mine\ndescription: x\n---\n",
            "auth.json": '{"k":"secret"}\n', "sessions/s2.jsonl": "{}\n"}
    for rel, txt in mine.items():
        (a / rel).parent.mkdir(parents=True, exist_ok=True)
        (a / rel).write_text(txt)
    t0 = w.tree(a)
    rc, out = w.pinew(a, "install")
    ok("installer/modified: install succeeds", rc == 0, out[-500:])
    ok("installer/modified: your edited prompt is backed up and removed (it would hide the package's)", not (a / "prompts" / "review.md").exists()
       and any(Path(dp, "review.md").exists() for dp, _, _ in os.walk(str(a / ".pinew"))))
    ok("installer/modified: your own AGENTS.md and presets.json are untouched", (a / "AGENTS.md").read_text() == "my own rules\n"
       and (a / "presets.json").read_text().startswith('{"mine"'))
    ok("installer/user-files: your own extension, prompt, skill, auth.json and sessions are untouched",
       all((a / rel).read_text() == txt for rel, txt in mine.items()))
    rc, out = w.pinew(a, "undo")
    ok("installer/modified: undo restores everything byte for byte", rc == 0 and w.tree(a) == t0, out[-400:])


@check("installer: kill -9 at every step")
def c_inst_kill(w):
    bad, steps = [], 0
    for n in range(1, 40):
        a = w.agent("i-kill-%d" % n, v1=True)
        t0 = w.tree(a)
        rc, out = w.pinew(a, "install", env={"PINEW_TEST_KILL_AFTER": str(n)})
        if rc == 0:
            break
        steps += 1
        rc2, out2 = w.pinew(a, "undo")
        if rc != 137 or rc2 != 0 or w.tree(a) != t0:
            bad.append("after op %d: install rc=%s, undo rc=%s, tree %s" % (n, rc, rc2, "same" if w.tree(a) == t0 else "DIFFERENT"))
        rc3, out3 = w.pinew(a, "install")
        if rc3 != 0:
            bad.append("after op %d: install again failed: %s" % (n, out3[-200:]))
    ok("installer/kill: %d kill points; every one is undoable to the exact original and installable again" % steps, steps >= 10 and not bad, "\n".join(bad[:5]))


@check("installer: repo has a newer AGENTS.md")
def c_inst_sync(w):
    a = w.agent("i-sync")
    rc, out = w.pinew(a, "install")
    new = w.dir / "sync-repo" / "pinew"
    shutil.copytree(str(w.repo), str(new))
    ag = new / "config" / "AGENTS.md"
    ag.write_text(ag.read_text() + "\n9. A ninth rule for the test.\n")
    (new / "docs" / "baseline" / "intentional-changes.txt").open("a").write("AGENTS.md  9.9.9  test\n")
    # same registered folder, new content: emulate `git pull` by overwriting the files in place
    shutil.copy(str(ag), str(w.repo / "config" / "AGENTS.md"))
    try:
        rc, out = w.pinew(a, "status", "--json")
        ok("installer/sync: status says the repo has a newer AGENTS.md", json.loads(out)["placed"]["AGENTS.md"] == "repo-newer", out[-300:])
        rc, out = w.pinew(a, "install")
        ok("installer/sync: install places the new AGENTS.md", rc == 0 and (a / "AGENTS.md").read_bytes() == ag.read_bytes(), out[-300:])
        (a / "AGENTS.md").write_text("I edited it myself\n")
        shutil.copy(str(ag), str(w.repo / "config" / "AGENTS.md"))
        (w.repo / "config" / "AGENTS.md").write_text(ag.read_text() + "10. and a tenth\n")
        rc, out = w.pinew(a, "install")
        ok("installer/sync: a file you edited is never overwritten (only reported)", (a / "AGENTS.md").read_text() == "I edited it myself\n" and "you edited" in out, out[-300:])
    finally:
        shutil.copy(str(REPO / "config" / "AGENTS.md"), str(w.repo / "config" / "AGENTS.md"))


def make_archive(src, dest, top="pinew"):
    with tarfile.open(str(dest), "w:gz") as tf:
        tf.add(str(src), arcname=top)


@check("installer: update --from archive")
def c_inst_update(w):
    a = w.agent("i-upd")
    inst = w.dir / "inst" / "pinew"
    shutil.copytree(str(w.repo), str(inst))
    rc, out = w.pinew(a, "install", repo=inst)
    ok("installer/update: install from the copy", rc == 0, out[-300:])
    new = w.dir / "new" / "pinew"
    shutil.copytree(str(w.repo), str(new))
    pj = json.loads((new / "package.json").read_text())
    pj["version"] = "9.9.9"
    (new / "package.json").write_text(json.dumps(pj, indent=2))
    ag = new / "config" / "AGENTS.md"
    ag.write_text(ag.read_text() + "\n9. A ninth rule for the test.\n")
    (new / "docs" / "baseline" / "intentional-changes.txt").open("a").write("AGENTS.md  9.9.9  test\n")
    tgz = w.dir / "pinew-20261125-test.tar.gz"
    make_archive(new, tgz)
    before = w.tree(a)
    rc, out = w.pinew(a, "update", "--from", str(tgz), "--dry-run", repo=inst)
    ok("installer/update: --dry-run reports the plan and changes nothing", rc == 0 and "(--dry-run)" in out and w.tree(a) == before
       and json.loads((inst / "package.json").read_text())["version"] != "9.9.9", out[-400:])
    rc, out = w.pinew(a, "update", "--from", str(tgz), repo=inst)
    ok("installer/update: the folder is replaced, the old one kept as .prev-*, install re-run, AGENTS.md synced",
       rc == 0 and json.loads((inst / "package.json").read_text())["version"] == "9.9.9" and list(inst.parent.glob("pinew.prev-*"))
       and (a / "AGENTS.md").read_bytes() == ag.read_bytes(), out[-500:])
    rc, out = w.pinew(a, "doctor", repo=inst)
    ok("installer/update: doctor is happy after the swap", rc == 0 and "all good" in out, out[-400:])
    prev = sorted(inst.parent.glob("pinew.prev-*"))[-1]
    rc, out = w.pinew(a, "update", "--from", str(prev), repo=inst)
    ok("installer/update: refuses a downgrade without --allow-downgrade", rc == 2 and "older" in out, out[-300:])
    rc, out = w.pinew(a, "update", "--from", str(prev), "--allow-downgrade", repo=inst)
    ok("installer/update: roll back with --from <prev> --allow-downgrade", rc == 0 and json.loads((inst / "package.json").read_text())["version"]
       == json.loads((REPO / "package.json").read_text())["version"], out[-400:])
    fake_home = w.dir / "home"
    (fake_home / "Downloads").mkdir(parents=True)
    shutil.copy(str(tgz), str(fake_home / "Downloads" / "pinew-20261125-abc1234.tar.gz"))
    rc, out = w.pinew(a, "update", "--from", "auto", repo=inst, env={"HOME": str(fake_home)})
    ok("installer/update: --from auto finds the newest pinew-*.tar.gz in Downloads and updates", rc == 0 and "pinew-20261125-abc1234.tar.gz" in out
       and json.loads((inst / "package.json").read_text())["version"] == "9.9.9", out[-500:])
    bad = w.dir / "bad.tar.gz"
    with tarfile.open(str(bad), "w:gz") as tf:
        info = tarfile.TarInfo("../evil.txt")
        info.size = 0
        tf.addfile(info)
    rc, out = w.pinew(a, "update", "--from", str(bad), repo=inst)
    ok("installer/update: an archive with a path escaping its folder is refused", rc == 2 and "unsafe" in out, out[-300:])
    # a refused archive must not leave its temp folder behind (one empty pinew-incoming-* per refusal piled up in /tmp before v2.1.2)
    tdir = w.dir / "tmp-refused"
    tdir.mkdir()
    empty = w.dir / "empty.tar.gz"
    with tarfile.open(str(empty), "w:gz") as tf:
        info = tarfile.TarInfo("readme.txt")
        info.size = 0
        tf.addfile(info)
    notpinew = w.dir / "notpinew.tar.gz"
    src = w.dir / "notpinew-src"
    src.mkdir()
    (src / "package.json").write_text('{"name": "something-else", "version": "1.0.0"}')
    with tarfile.open(str(notpinew), "w:gz") as tf:
        tf.add(str(src), arcname="notpinew")
    garbage = w.dir / "garbage.tar.gz"
    garbage.write_bytes(b"this is not an archive")
    outs = {}
    for label, f in (("unsafe path", bad), ("no pinew folder", empty), ("not pinew", notpinew), ("not an archive", garbage)):
        rc, out = w.pinew(a, "update", "--from", str(f), repo=inst, env={"TMPDIR": str(tdir)})
        outs[label] = (rc, out[-160:])
    ok("installer/update: every kind of refused archive (unsafe path, no pinew folder, not a pinew repository, not an archive) is refused and leaves no temp folder behind",
       all(v[0] != 0 for v in outs.values()) and not list(tdir.glob("pinew-incoming-*")), (outs, [x.name for x in tdir.iterdir()]))


def git_env():
    return dict(os.environ, GIT_AUTHOR_NAME="check", GIT_AUTHOR_EMAIL="check@example.invalid", GIT_COMMITTER_NAME="check",
                GIT_COMMITTER_EMAIL="check@example.invalid", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")


def g(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd)] + list(args), capture_output=True, text=True, env=git_env())
    if r.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.stderr))
    return r.stdout.strip()


@check("installer: update remembers where the archives are")
def c_inst_inbox(w):
    a = w.agent("i-inbox")
    inst = w.dir / "inbox-inst" / "pinew"
    shutil.copytree(str(w.repo), str(inst))
    w.pinew(a, "install", repo=inst)
    home = w.dir / "inbox-home"
    elsewhere = home / "d-drive" / "pinew-folder"
    elsewhere.mkdir(parents=True)

    def archive(version, name):
        new = w.dir / ("inbox-new-" + version) / "pinew"
        shutil.copytree(str(w.repo), str(new))
        pj = json.loads((new / "package.json").read_text())
        pj["version"] = version
        (new / "package.json").write_text(json.dumps(pj, indent=2))
        make_archive(new, elsewhere / name)

    archive("9.9.8", "pinew-20261126-aaaaaaa.tar.gz")
    rc, out = w.pinew(a, "update", "--from", str(elsewhere / "pinew-20261126-aaaaaaa.tar.gz"), "--dry-run", repo=inst, env={"HOME": str(home)})
    ok("installer/inbox: a dry run learns nothing (writes no file)", rc == 0 and not (home / ".cache" / "pinew" / "inbox.json").exists(), out[-300:])
    rc, out = w.pinew(a, "update", "--from", str(elsewhere / "pinew-20261126-aaaaaaa.tar.gz"), repo=inst, env={"HOME": str(home)})
    ok("installer/inbox: updating from an explicit file in a folder that is not Downloads works and remembers that folder",
       rc == 0 and str(elsewhere.resolve()) in (home / ".cache" / "pinew" / "inbox.json").read_text(), out[-300:])
    time.sleep(1.1)
    archive("9.9.9", "pinew-20261126-bbbbbbb.tar.gz")
    rc, out = w.pinew(a, "update", "--from", "auto", repo=inst, env={"HOME": str(home)})
    ok("installer/inbox: the next `--from auto` finds the newer archive there without being told", rc == 0 and "pinew-20261126-bbbbbbb.tar.gz" in out
       and json.loads((inst / "package.json").read_text())["version"] == "9.9.9", out[-400:])
    rc, out = w.pinew(a, "update", "--from", "auto", repo=inst, env={"HOME": str(w.dir / "empty-home")})
    ok("installer/inbox: with nothing known and nothing in Downloads it says where it looked and how to fix it", rc == 2 and "--inbox" in out, out[-300:])


@check("installer: the new updater does the update")
def c_inst_handover(w):
    a = w.agent("i-hand")
    inst = w.dir / "hand-inst" / "pinew"
    shutil.copytree(str(w.repo), str(inst))
    w.pinew(a, "install", repo=inst)
    new = w.dir / "hand-new" / "pinew"
    shutil.copytree(str(w.repo), str(new))
    pj = json.loads((new / "package.json").read_text())
    pj["version"] = "9.9.7"
    (new / "package.json").write_text(json.dumps(pj, indent=2))
    (new / "tools" / "pinew.py").write_text((new / "tools" / "pinew.py").read_text() + "\n# a different updater\n")
    tgz = w.dir / "pinew-20261126-hand.tar.gz"
    make_archive(new, tgz)
    rc, out = w.pinew(a, "update", "--from", str(tgz), repo=inst)
    ok("installer/handover: an archive whose pinew.py differs is updated by the NEW pinew.py (handed over), the folder is swapped, install re-run",
       rc == 0 and "handing over" in out and json.loads((inst / "package.json").read_text())["version"] == "9.9.7" and list(inst.parent.glob("pinew.prev-*")), out[-500:])
    ok("installer/handover: the temp folder the old updater extracted into is cleaned up", not [p for p in Path(tempfile.gettempdir()).glob("pinew-incoming-*") if p.is_dir()
                                                                                          and (p / "pinew" / "package.json").exists() and "9.9.7" in (p / "pinew" / "package.json").read_text()])
    # the real-life case that motivated it: an OLD installed updater (v1.3.0) cannot accept the new tree (plan.md was removed on purpose)
    if (REPO / ".git").exists() and subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", "544ec33"], capture_output=True).returncode == 0:
        old = w.dir / "hand-old" / "pinew"
        old.mkdir(parents=True)
        subprocess.run("git -C %s archive 544ec33 | tar -x -C %s" % (REPO, old), shell=True, check=True)
        b = w.agent("i-hand-old")
        rc, out = w.pinew(b, "install", repo=old)
        rc, out = w.pinew(b, "update", "--from", str(w.repo), repo=old)
        ok("installer/handover: (documented limit) the v1.3.0 updater refuses the new tree because it does not know the declared deletion", rc == 2 and "without declaring" in out, out[-300:])
        stage = w.dir / "hand-stage"
        shutil.copytree(str(w.repo), str(stage))
        rc, out = subprocess.run([sys.executable, str(stage / "tools" / "pinew.py"), "--dest", str(b), "--repo-dir", str(old), "update", "--from", str(stage)],
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=240).returncode, ""
        ok("installer/handover: the new updater run from a staging folder with --repo-dir replaces the old installed folder (the bootstrap used on the real machine)",
           rc == 0 and json.loads((old / "package.json").read_text())["version"] == json.loads((REPO / "package.json").read_text())["version"], rc)
        rc, out = w.pinew(b, "doctor", repo=old)
        ok("installer/handover: doctor is happy after that (plan-mode loaded, no duplicate /plan)", rc == 0 and "all good" in out, out[-300:])
        ok("installer/handover: the older AGENTS.md was replaced by the new one (with the spec-versus-tests rule)", b"spec and the existing tests disagree" in (b / "AGENTS.md").read_bytes())


@check("installer: update via git (release markers)")
def c_inst_git(w):
    remote, work, inst = w.dir / "remote.git", w.dir / "gwork", w.dir / "ginst" / "pinew"
    g(w.dir, "init", "--bare", "-b", "main", str(remote))
    shutil.copytree(str(w.repo), str(work))
    g(work, "init", "-b", "main")
    g(work, "add", "-A")
    g(work, "commit", "-m", "Release v1.1.0")
    g(work, "remote", "add", "origin", str(remote))
    g(work, "push", "origin", "main")
    inst.parent.mkdir(parents=True)
    g(w.dir, "clone", str(remote), str(inst))
    a = w.agent("i-git")
    rc, out = w.pinew(a, "install", repo=inst)
    ok("installer/git: install from a clone", rc == 0, out[-300:])
    ag = work / "config" / "AGENTS.md"
    ag.write_text(ag.read_text() + "\n9. A ninth rule for the test.\n")
    (work / "docs" / "baseline" / "intentional-changes.txt").open("a").write("AGENTS.md  1.2.0  test\n")
    g(work, "commit", "-am", "Release v1.2.0")
    rel2 = g(work, "rev-parse", "HEAD")
    (work / "README.md").write_text("unreleased work\n")
    g(work, "commit", "-am", "wip: not released")
    g(work, "push", "origin", "main")
    rc, out = w.pinew(a, "update", repo=inst)
    ok("installer/git: update stops at the newest release marker, not at the tip of main", rc == 0 and g(inst, "rev-parse", "HEAD") == rel2, out[-400:])
    g(inst, "merge", "--ff-only", "origin/main")                                             # like a fresh clone: ahead of the newest release
    tip = g(inst, "rev-parse", "HEAD")
    rc, out = w.pinew(a, "update", repo=inst)
    ok("installer/git: a clone that is ahead of the newest release is told it already has it (not `moving to`), and stays where it is",
       rc == 0 and "already at v" in out and not re.search(r"^moving to v", out, re.M) and tip != rel2 and g(inst, "rev-parse", "HEAD") == tip, out[-500:])
    g(inst, "reset", "-q", "--hard", rel2)
    ok("installer/git: AGENTS.md was synced by the update", (a / "AGENTS.md").read_bytes() == ag.read_bytes())
    rc, out = w.pinew(a, "update", "--to", "1.1.0", repo=inst)
    ok("installer/git: update --to 1.1.0 rolls back (and re-syncs AGENTS.md)", rc == 0 and g(inst, "rev-parse", "HEAD") != rel2
       and b"ninth rule" not in (a / "AGENTS.md").read_bytes(), out[-400:])
    (inst / "README.md").write_text("edited by hand\n")
    rc, out = w.pinew(a, "update", repo=inst)
    ok("installer/git: refuses to update a repo with uncommitted changes to a tracked file", rc == 2 and "uncommitted" in out, out[-300:])
    line = next((ln.strip() for ln in out.splitlines() if ln.strip().startswith("git -C ")), "")
    ok("installer/git: the refusal names the file, says in Chinese that nothing was touched, and prints one restore line (not `commit or stash`)",
       "M README.md" in out and "结论：" in out and "什么都没动" in out and "commit or stash" not in out
       and line.endswith(" checkout HEAD -- README.md") and (inst / "README.md").read_text() == "edited by hand\n", out[-500:])
    pasted = subprocess.run(line, shell=True, capture_output=True, text=True)             # the printed line, exactly as he would paste it
    ok("installer/git: that line, pasted as it is, puts the file back and leaves the clone clean",
       pasted.returncode == 0 and g(inst, "status", "--porcelain", "--untracked-files=no") == "" and (inst / "README.md").read_text() != "edited by hand\n", pasted.stderr)
    import importlib.util
    spec = importlib.util.spec_from_file_location("pinew_main", str(REPO / "tools" / "pinew.py"))
    pm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pm)
    rl = pm.restore_line
    ok("installer/git: the restore line copes with what git prints (first line stripped, staged and unstaged, a space in a name, a rename, many files, nothing parseable)",
       rl("/r", "M a.txt\n M b.txt").endswith("checkout HEAD -- a.txt b.txt")
       and rl("/r", "M  a.txt\nMM b.txt\n D c.txt").endswith("checkout HEAD -- a.txt b.txt c.txt")
       and ("'my file.txt'" in rl("/r", "M  my file.txt") or '"my file.txt"' in rl("/r", "M  my file.txt"))
       and rl("/r", "R  old.txt -> new.txt").endswith("checkout HEAD -- .")
       and rl("/r", "\n".join(" M f%d.txt" % i for i in range(9))).endswith("checkout HEAD -- .")
       and rl("/r", "??").endswith("checkout HEAD -- ."), rl("/r", "M a.txt\n M b.txt"))
    g(inst, "checkout", "--", "README.md")                                                   # (a no-op when the pasted line worked)
    (inst / "bench" / "arena" / "day1").mkdir(parents=True, exist_ok=True)
    (inst / "bench" / "arena" / "arena-results-20261202-145424.txt").write_text("untracked arena output\n")
    rc, out = w.pinew(a, "update", repo=inst)
    ok("installer/git: untracked files (arena output) do not block the update, and `status` does not call that dirty",
       rc == 0 and g(inst, "rev-parse", "HEAD") == rel2 and "uncommitted" not in w.pinew(a, "status", repo=inst)[1], out[-400:])
    g(inst, "remote", "set-url", "origin", str(w.dir / "no-such-repo.git"))                   # the network is down
    rc, out = w.pinew(a, "update", repo=inst)
    ok("installer/git: when GitHub cannot be reached, update says so and does not claim anything was checked",
       rc == 1 and "正在连接 GitHub" in out and "没连上 GitHub" in out and "什么都没改" in out and "already at" not in out
       and "Nothing to change" not in out and g(inst, "rev-parse", "HEAD") == rel2, out[-500:])
    srv = socket.socket()                                                                      # takes connections, never answers
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    g(inst, "remote", "set-url", "origin", "http://127.0.0.1:%d/pinew.git" % srv.getsockname()[1])
    t0 = time.time()
    rc, out = w.pinew(a, "update", repo=inst, env={"PINEW_FETCH_TIMEOUT": "3"})
    ok("installer/git: a connection that never answers ends at the time limit, with the reason",
       rc == 1 and "3 秒没有回应" in out and time.time() - t0 < 30, "%.0f s %s" % (time.time() - t0, out[-500:]))
    srv.close()
    g(inst, "remote", "set-url", "origin", str(remote))
    g(work, "commit", "--allow-empty", "-m", "Release v1.2.1")
    g(work, "push", "origin", "main")
    rel3 = g(work, "rev-parse", "HEAD")
    g(inst, "fetch")                                                                           # downloaded, not yet applied
    g(inst, "remote", "set-url", "origin", str(w.dir / "no-such-repo.git"))
    rc, out = w.pinew(a, "update", repo=inst)
    ok("installer/git: offline, a release that was already downloaded is still installed, and it says so",
       rc == 0 and "没连上 GitHub" in out and "moving to v1.2.1" in out and g(inst, "rev-parse", "HEAD") == rel3, out[-600:])


@check("installer: refusals")
def c_inst_refuse(w):
    a = w.agent("i-bad")
    (a / "settings.json").write_text("{oops")
    t0 = w.tree(a)
    rc, out = w.pinew(a, "install")
    ok("installer/refuse: an invalid settings.json stops the install before anything changes", rc == 2 and "not valid JSON" in out and w.tree(a) == t0, out[-300:])
    a2 = w.agent("i-two")
    other = w.dir / "other" / "pinew"
    other.mkdir(parents=True)
    (other / "package.json").write_text('{"name":"pinew","version":"0.0.1"}')
    st = json.loads((a2 / "settings.json").read_text())
    st["packages"] = [os.path.relpath(str(other), str(a2))]
    (a2 / "settings.json").write_text(json.dumps(st))
    t1 = w.tree(a2)
    rc, out = w.pinew(a2, "install")
    ok("installer/refuse: another registered pinew checkout stops the install (it would load twice)", rc == 2 and "another pinew" in out and w.tree(a2) == t1, out[-300:])
    a3 = w.dir / "agents" / "nonexistent"
    rc, out = w.pinew(a3, "install")
    ok("installer/refuse: a missing agent dir is not created without --create", rc == 2 and not a3.exists(), out[-300:])


@check("installer: launchers")
def c_inst_launchers(w):
    a = w.agent("i-launch")
    bd = w.dir / "bin"
    bd.mkdir()
    (bd / "pe").write_text("#!/bin/sh\necho somebody else's pe\n")
    t0, b0 = w.tree(a), sorted(os.listdir(str(bd)))
    rc, out = w.pinew(a, "--bin-dir", str(bd), "install", "--launchers", "--dry-run")
    ok("installer/launchers: --dry-run lists pq, pd and prv, skips the foreign pe, and writes nothing",
       rc == 0 and all(x in out for x in ("/pq", "/pd", "/prv")) and "pe skipped" in out and sorted(os.listdir(str(bd))) == b0 and w.tree(a) == t0, out[-500:])
    rc, out = w.pinew(a, "--bin-dir", str(bd), "install", "--launchers")
    ok("installer/launchers: install writes three executable scripts and leaves the foreign pe alone", rc == 0
       and all(os.access(str(bd / n), os.X_OK) for n in ("pq", "pd", "prv")) and (bd / "pe").read_text().startswith("#!/bin/sh\necho somebody")
       and 'exec pi --preset quick "$@"' in (bd / "pq").read_text(), out[-500:])
    env = dict(os.environ, PI_CODING_AGENT_DIR=str(a), PI_OFFLINE="1", PATH=os.path.dirname(PI) + os.pathsep + os.environ.get("PATH", ""))
    w.script.write_text('{"steps":[],"final":"OK"}')
    before = w.nlines()
    subprocess.run([str(bd / "pq"), "-p", "hi", "--mode", "json", "--no-session"], cwd=str(w.cwd), env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    rows = w.rows_since(before)
    ok("installer/launchers: running `pq` really starts pi with the quick preset", rows and "QUICK MODE" in sysblob(rows[-1].get("body", rows[-1])))
    # the documented unattended shape (docs/USAGE.md): PINEW_VERIFY_TRUST=1 pd --verify -p "<task>", then read stderr and the closing report
    proj = w.dir / "launch-proj"
    (proj / ".pi").mkdir(parents=True)
    (proj / ".pi" / "verify.json").write_text(json.dumps({"cmd": "echo run >> verify.log; echo 'FAILED tests/test_a.py::test_b' >&2; grep -q fixed state.txt"}))
    w.script.write_text(json.dumps({"steps": [step("echo broken > state.txt"), dict(step("echo fixed > state.txt"), when_last_user_contains="pinew verify")], "final": "Done. Changes: state.txt"}))
    before = w.nlines()
    task = "目标：修好 state.txt\n做完的标准：grep -q fixed state.txt\n范围：只动 state.txt"      # a long prompt kept in a file: -p "$(cat task.md)"
    pr = subprocess.run([str(bd / "pd"), "--verify", "-p", task], cwd=str(proj), env=dict(env, PINEW_VERIFY_TRUST="1"), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    rows = w.rows_since(before)
    sess_saved = any((a / "sessions").rglob("*.jsonl"))     # no --no-session here: the real shape saves the session, so the review can come later
    shutil.rmtree(str(a / "sessions"), ignore_errors=True)  # (pi's own file, not part of the install; the undo comparison below must not see it)
    sl = [x for x in pr.stderr.splitlines() if x.startswith("[verify] ") or x.startswith("[cost] ")]
    ok("installer/launchers: `PINEW_VERIFY_TRUST=1 pd --verify -p ...` (deep preset, print mode) runs the check, hands the failure back, and reports on stderr; stdout is the closing report",
       pr.returncode == 0 and len(rows) == 4 and "DEEP MODE" in sysblob(rows[-1].get("body", rows[-1])) and (proj / "state.txt").read_text().strip() == "fixed"
       and (proj / "verify.log").read_text().count("run") == 2 and pr.stdout.strip() == "Done. Changes: state.txt" and json.dumps(task, ensure_ascii=False)[1:-1] in json.dumps(rows[0].get("body", rows[0])["messages"], ensure_ascii=False)
       and [x.split(":")[0].split(" (")[0] for x in sl[:3]] == ["[verify] on", "[verify] failed", "[verify] passed"] and sl[-1].startswith("[cost] 4 requests,") and sess_saved,
       (pr.returncode, len(rows), pr.stdout[-200:], sl, sess_saved))
    rc, out = w.pinew(a, "--bin-dir", str(bd), "status", "--json")
    ok("installer/launchers: status reports them", json.loads(out)["launchers"] == {"pq": "ok", "pd": "ok", "prv": "ok"}, out[-300:])
    rc, out = w.pinew(a, "--bin-dir", str(bd), "install")
    ok("installer/launchers: a later plain install keeps them and has nothing to do", rc == 0 and "Nothing to change in the agent folder" in out, out[-300:])
    (a / "auth.json").unlink()                    # pi creates it on its first run (FACTS F16); not ours, not part of the comparison
    rc, out = w.pinew(a, "--bin-dir", str(bd), "undo")
    ok("installer/launchers: undo removes the scripts it wrote and only those", rc == 0 and sorted(os.listdir(str(bd))) == b0 and w.tree(a) == t0, out[-400:])


@check("smoke")
def c_smoke(w):
    a = w.fresh()
    home = w.dir / "smokehome"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), PI_CODING_AGENT_DIR=str(a))
    w.script.write_text('{"steps":[],"final":"OK"}')
    outs = [subprocess.run([sys.executable, str(REPO / "tools" / "smoke.py")] + list(args), capture_output=True, text=True, env=env, timeout=240, stdin=subprocess.DEVNULL)
            for args in (("record", "before"), ("record", "after"), ("compare", "before", "after"))]
    ok("smoke: record twice + compare exits 0 on the mock (identical, non-zero prompt size)", all(o.returncode == 0 for o in outs)
       and re.search(r"prompt [1-9]\d* tokens", outs[0].stdout) is not None, "\n".join(o.stdout + o.stderr for o in outs)[-600:])
    w.mock_stop()                                      # a dead gateway must be reported, not recorded as 0 tokens
    dead = subprocess.run([sys.executable, str(REPO / "tools" / "smoke.py"), "record", "dead"], capture_output=True, text=True, env=env, timeout=240, stdin=subprocess.DEVNULL)
    ok("smoke: a failed request is reported as a failure (exit 1), never recorded as 0 tokens", dead.returncode == 1 and "did not succeed" in dead.stdout, dead.stdout[-300:] + dead.stderr[-200:])
    w.mock_start()


@check("installer: status")
def c_inst_status(w):
    a = w.agent("i-status", v1=True)
    rc, out = w.pinew(a, "status", "--json")
    d = json.loads(out) if rc == 0 else {}
    ok("installer/status: a copied v1 is reported (11 copies, its AGENTS.md is the older measured one so the repo's is newer, not registered)", len(d.get("copies", [])) == 11
       and d.get("placed", {}).get("AGENTS.md") == "repo-newer" and d.get("registered", {}).get("count") == 0, out[-300:])
    w.pinew(a, "install")
    rc, out = w.pinew(a, "status", "--json")
    d = json.loads(out)
    ok("installer/status: after install: no copies, registered once, one transaction", not d["copies"] and d["registered"]["count"] == 1
       and len(d["transactions"]) == 1 and d["transactions"][0]["state"] == "installed")
    rc, again = w.pinew(a, "install")
    ok("installer: with nothing to change, the last line does not claim there is nothing to do (an update may just have moved the code: restart pi)",
       rc == 0 and "结论：你的配置不用改" in again and "重开正在跑的 pi" in again and "什么都不用做" not in again, again[-300:])
    rc, human = w.pinew(a, "status")
    ok("installer/status: right after an install the conclusion is just `已装好 pinew vX.Y.Z` (no version explanation)", rc == 0 and "结论：已装好 pinew v" in human and "安装记录还是" not in human, human[-200:])
    # after `update` moved the repo to a newer release the install record can be older (nothing placed in the agent dir changed): say so instead of looking like a failed update
    sf = a / ".pinew" / "state.json"
    st = json.loads(sf.read_text())
    st["version"] = "2.0.2"
    sf.write_text(json.dumps(st))
    rc, human = w.pinew(a, "status")
    ok("installer/status: an install record older than the repo is explained (the files placed in the agent dir did not change; pi loads the extensions from the repo)",
       rc == 0 and "已装好 pinew v2.0.2。（装进 agent 目录的东西" in human and "所以安装记录还是 v2.0.2；pi 实际加载的扩展来自仓库，现在是 v" in human, human[-300:])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--only", help="run only checks whose name contains this text")
    ap.add_argument("--update-golden", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the temp folder")
    ap.add_argument("--release", action="store_true", help="also check the release bookkeeping (run this before a `Release vX.Y.Z` commit)")
    args = ap.parse_args()
    global RELEASE
    RELEASE = args.release
    if not PI:
        print("pi not found: run `. dev/env.sh` first (see dev/README.md)")
        return 99
    w = World()
    t0 = time.time()
    print("pi %s · work dir %s · mock port %d" % (subprocess.run([PI, "--version"], capture_output=True, text=True).stdout.strip().splitlines()[-1], w.dir, w.port))
    w.mock_start()
    try:
        for name, fn in CHECKS:
            if args.only and args.only not in name:
                continue
            try:
                if name == "golden":
                    fn(w, update=args.update_golden)
                else:
                    fn(w)
            except Exception as e:  # noqa: BLE001
                ok("%s: the check itself crashed" % name, False, "%s: %s" % (type(e).__name__, e))
    finally:
        w.mock_stop()
        if not args.keep:
            shutil.rmtree(str(w.dir), ignore_errors=True)
    fails = RESULTS.count(False)
    if FAILED:
        print("\nfailed:")
        for name, detail in FAILED:
            print("  FAIL  " + name + ("" if not detail else "\n        " + str(detail).replace("\n", "\n        ")))
    print("\n%d checks, %d failed, %.0f s" % (len(RESULTS), fails, time.time() - t0))
    return fails


if __name__ == "__main__":
    sys.exit(main())
