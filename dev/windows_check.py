#!/usr/bin/env python3
"""pinew on a real native Windows machine (GitHub's windows-latest runner, free for public repositories). No real model, no tokens: dev/mock_gw.py.

Run by .github/workflows/windows.yml. It installs pi the official way, clones this checkout through a local "origin" the way a user would
(Git for Windows converts line endings by default), installs pinew into the runner's real agent folder and drives pi: launchers, safety gate,
/undo, /verify, update, undo. The whole report is also printed as one GitHub annotation, so it can be read through the API.
It writes into %USERPROFILE%, so it refuses to run outside GitHub Actions.
"""
import json
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]                      # the checkout the workflow made
TEMP = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
HOME = Path.home()
AGENT = HOME / ".pi" / "agent"
REPO = HOME / "pinew"                                            # where the user guide says to clone it
PORT = 18099
UTF8 = {"encoding": "utf-8", "errors": "replace"}
LINES, FAILS = [], []


def emit(line):
    LINES.append(line)
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "replace").decode(), flush=True)


def head(title):
    emit("")
    emit("== " + title)


def info(label, text=""):
    emit("INFO  %s%s" % (label, (": " + str(text)) if text != "" else ""))


def ok(name, cond, detail=""):
    emit("%s  %s" % ("PASS" if cond else "FAIL", name))
    if not cond:
        FAILS.append(name)
        for l in str(detail).splitlines()[-25:]:
            emit("      | " + l[:400])
    return cond


def tail(text, n=12):
    return "\n".join((text or "").splitlines()[-n:])


def run(argv, cwd=None, env=None, timeout=300, type_in=None):
    stdin = {"input": type_in} if type_in is not None else {"stdin": subprocess.DEVNULL}
    try:
        r = subprocess.run(argv, cwd=str(cwd) if cwd else None, env=env, capture_output=True, timeout=timeout, **stdin, **UTF8)
        return r.returncode, r.stdout or "", r.stderr or ""
    except subprocess.TimeoutExpired as e:
        return 124, str(e.stdout or ""), "timed out after %d s: %s" % (timeout, argv)
    except OSError as e:
        return 127, "", str(e)


def ps(script, cwd=None, env=None, timeout=300, type_in=None):
    # Windows PowerShell 5.1 started from PowerShell 7 (the workflow's shell) inherits PS7's PSModulePath and cannot load its own modules
    env = {k: v for k, v in (env or os.environ).items() if k.upper() != "PSMODULEPATH"}
    argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"] + ([] if type_in is not None else ["-NonInteractive"])
    return run(argv + ["-Command", script], cwd=cwd, env=env, timeout=timeout, type_in=type_in)


def both(rc_out_err):
    rc, out, err = rc_out_err
    return "exit %s\n%s\n%s" % (rc, out, err)


# ------------------------------------------------------------------------------------------------------------------------------ the mock model
class Mock:
    def __init__(self):
        self.dir = TEMP / "mock"
        self.dir.mkdir(exist_ok=True)
        self.script = self.dir / "script.json"
        self.dump = self.dir / "dump.jsonl"
        self.say("OK")
        env = dict(os.environ, MOCK_PORT=str(PORT), MOCK_LOG=str(self.dir / "log.jsonl"), MOCK_DUMP=str(self.dump), MOCK_SCRIPT=str(self.script), PYTHONIOENCODING="utf-8")
        self.p = subprocess.Popen([sys.executable, str(HERE / "dev" / "mock_gw.py")], env=env, stdout=open(self.dir / "mock.out", "wb"), stderr=subprocess.STDOUT)
        for _ in range(60):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/__health" % PORT, timeout=2).read()
                return
            except OSError:
                time.sleep(0.5)
        raise RuntimeError("mock gateway did not start: " + (self.dir / "mock.out").read_text(errors="replace")[-1500:])

    def say(self, final, steps=()):
        self.script.write_text(json.dumps({"steps": list(steps), "final": final}), encoding="utf-8")

    def count(self):
        return len(self.dump.read_text(encoding="utf-8").splitlines()) if self.dump.exists() else 0

    def rows(self, since):
        lines = self.dump.read_text(encoding="utf-8").splitlines()[since:] if self.dump.exists() else []
        return [json.loads(l) for l in lines if l.strip()]

    def stop(self):
        self.p.kill()


def tool(name, **args):
    return {"tool": name, "arguments": args}


def bash(cmd):
    return tool("bash", command=cmd)


def request_text(row):
    return json.dumps(row.get("body", row), ensure_ascii=False)


# ------------------------------------------------------------------------------------------------------------------------------ pi in RPC mode
class Rpc:
    def __init__(self, pi, cwd, env=None, args=()):
        self.p = subprocess.Popen([pi, "--mode", "rpc", "--no-session"] + list(args), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=str(cwd), env=dict(os.environ, PI_OFFLINE="1", **(env or {})), **UTF8)
        self.q = queue.Queue()
        self.err = []
        threading.Thread(target=lambda: [self.q.put(l) for l in self.p.stdout], daemon=True).start()
        threading.Thread(target=lambda: [self.err.append(l) for l in self.p.stderr], daemon=True).start()
        self.n = 0

    def prompt(self, msg, timeout=120):
        self.n += 1
        self.p.stdin.write(json.dumps({"type": "prompt", "message": msg, "id": "c%d" % self.n}) + "\n")
        self.p.stdin.flush()
        evs, started, deadline = [], False, time.time() + timeout
        while time.time() < deadline:
            try:
                line = self.q.get(timeout=1)
            except queue.Empty:
                if self.p.poll() is not None:
                    break
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            evs.append(ev)
            t = ev.get("type")
            if msg.startswith("/"):
                if t == "response":
                    break
            else:
                started = started or t == "agent_start"
                if started and t == "agent_settled":
                    break
        if msg.startswith("/"):                                  # a command's notifications may come just after the response
            time.sleep(1.0)
            while not self.q.empty():
                try:
                    evs.append(json.loads(self.q.get()))
                except ValueError:
                    pass
        return evs

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.p.pid)], capture_output=True)


def notes(evs):
    return [e.get("message") or "" for e in evs if e.get("type") == "extension_ui_request" and e.get("method") == "notify"]


def snapshot(d):
    out = {}
    for p in sorted(Path(d).rglob("*")):
        if p.is_file() and ".git" not in p.parts:
            out[p.relative_to(d).as_posix()] = p.read_bytes()
    return out


def git(d, *args):
    rc, out, err = run(["git", "-C", str(d)] + list(args))
    if rc != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), err))
    return out.strip()


def project(name, files):
    d = HOME / name                                              # not under %TEMP%: the gate lets writes into the temp folder
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    for rel, data in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    d.mkdir(exist_ok=True)
    return d


def git_bash_path(p):
    s = str(Path(p).resolve())
    return "/" + s[0].lower() + s[2:].replace("\\", "/")


# ------------------------------------------------------------------------------------------------------------------------------ the sections
def section_facts():
    head("machine")
    info("windows", platform.platform())
    info("python", "%s %s" % (sys.version.split()[0], sys.executable))
    info("py launcher", run(["py", "--version"])[1].strip() or "(none)")
    info("node", run(["node", "--version"])[1].strip())
    info("git", run(["git", "--version"])[1].strip())
    info("core.autocrlf", run(["git", "config", "--show-origin", "--get", "core.autocrlf"])[1].strip())
    info("where bash", " ; ".join(run(["where", "bash"])[1].split()))
    info("where git", " ; ".join(run(["where", "git"])[1].split()))
    info("powershell", ps("$PSVersionTable.PSVersion.ToString()")[1].strip())


def user_path():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return os.path.expandvars(winreg.QueryValueEx(k, "Path")[0])
    except OSError:
        return ""


def section_pi():
    head("pi, the official Windows installer")
    before = user_path()
    try:
        src = urllib.request.urlopen("https://pi.dev/install.ps1", timeout=60).read().decode("utf-8", "replace")
        lines = src.splitlines()
        hits = [i for i, l in enumerate(lines) if re.search(r"Read-Host|to your user PATH|Add-.*UserPath|IsInputRedirected|UserInteractive", l)]
        near = sorted({j for i in hits for j in range(max(0, i - 3), min(len(lines), i + 4))})
        info("install.ps1 around its questions", "\n      | " + "\n      | ".join("%d %s" % (j + 1, lines[j].rstrip()[:200]) for j in near[:90]))
    except OSError as e:
        info("could not read install.ps1", e)
    res = ps("irm https://pi.dev/install.ps1 | iex", timeout=900, type_in="y\ny\ny\n")     # a user answering Y to its questions
    ok("pi: the official installer (irm https://pi.dev/install.ps1 | iex) finishes", res[0] == 0, both(res))
    info("installer said", "\n      | " + "\n      | ".join(tail(res[1] + res[2], 15).splitlines()))
    after = user_path()
    info("user PATH entries added", [e for e in after.split(";") if e and e not in before.split(";")])
    have = os.environ["PATH"].split(";")
    os.environ["PATH"] = ";".join([e for e in after.split(";") if e and e not in have] + have)   # what a new terminal sees
    pi = shutil.which("pi.cmd") or shutil.which("pi.exe") or shutil.which("pi")
    spots = [HOME / ".pi" / "agent" / "bin" / "pi.cmd", Path(os.environ.get("APPDATA", "")) / "npm" / "pi.cmd"]
    info("pi.cmd on disk", [str(p).replace(str(HOME), "~") for p in spots if p.is_file()])
    ok("pi: `pi` is found on PATH in a new terminal", bool(pi), os.environ["PATH"])
    if not pi:                                                    # run the other sections anyway: one run should show everything
        for p in spots:
            if p.is_file():
                os.environ["PATH"] = str(p.parent) + ";" + os.environ["PATH"]
                pi = str(p)
                break
    if pi:
        info("pi is", pi.replace(str(HOME), "~"))
        res = run([pi, "--version"])
        ok("pi: pi --version answers", res[0] == 0 and re.search(r"\d+\.\d+\.\d+", res[1] + res[2]), both(res))
        info("pi version", (res[1] + res[2]).strip())
    return pi


def section_clone():
    head("clone the way the user would")
    origin = TEMP / "origin.git"
    res = run(["git", "clone", "--bare", str(HERE), str(origin)])
    ok("clone: a local bare origin of this checkout", res[0] == 0, both(res))
    git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    res = run(["git", "clone", str(origin), str(REPO)])
    ok("clone: git clone into %USERPROFILE%\\pinew", res[0] == 0, both(res))
    crlf = [l for l in git(REPO, "ls-files", "--eol").splitlines() if "w/crlf" in l and "i/lf" in l]
    ok("clone: no file is converted to CRLF (.gitattributes wins over core.autocrlf=true)", not crlf, "\n".join(crlf[:20]))
    ok("clone: the working tree is clean", git(REPO, "status", "--porcelain") == "", git(REPO, "status", "--porcelain"))
    return origin


def section_agent_config():
    AGENT.mkdir(parents=True, exist_ok=True)
    models = json.loads((REPO / "dev" / "models.mock.json").read_text(encoding="utf-8"))
    models["providers"]["magpie"]["baseUrl"] = "http://127.0.0.1:%d" % PORT
    models["providers"]["magpie"]["models"][0]["contextWindow"] = 1000000
    (AGENT / "models.json").write_text(json.dumps(models, indent=2), encoding="utf-8")
    sp = AGENT / "settings.json"
    settings = json.loads(sp.read_text(encoding="utf-8-sig")) if sp.is_file() else {}
    info("settings.json the pi installer left", sorted(settings))
    settings.update(defaultProvider="magpie", defaultModel="MiniMax-M3.1-Flash")
    sp.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def pinew(*args, exe=None, timeout=300):
    return run([exe or sys.executable, str(REPO / "tools" / "pinew.py")] + list(args), timeout=timeout)


def section_install(pi):
    head("pinew.py")
    res = pinew("install", "--create", "--launchers")
    ok("pinew install --create --launchers", res[0] == 0 and "结论" in res[1], both(res))
    info("install said", "\n      | " + "\n      | ".join(tail(res[1], 6).splitlines()))
    res = pinew("status", "--json")
    try:
        st = json.loads(res[1])
    except ValueError:
        st = {}
    ok("pinew status: all four launchers ok", st.get("launchers") == {n + ".cmd": "ok" for n in ("pq", "pe", "pd", "prv")}, both(res))
    res = pinew("compact-at", "350k")
    ok("pinew compact-at 350k sets the trigger", res[0] == 0 and "已设好" in res[1], both(res))
    res = pinew("doctor")
    ok("pinew doctor: all good", res[0] == 0 and "一切正常" in res[1], both(res))
    res = run(["py", str(REPO / "tools" / "pinew.py"), "status"])
    ok("`py pinew.py status` (the command the guide gives) runs", res[0] == 0, both(res))
    res = ps("py $HOME\\pinew\\tools\\pinew.py status; exit $LASTEXITCODE")
    ok("`py $HOME\\pinew\\tools\\pinew.py status` from PowerShell runs", res[0] == 0, both(res))


def section_launchers(pi, mock):
    head("launchers pq pe pd prv")
    bindir = Path(pi).parent
    for name in ("pq", "pe", "pd", "prv"):
        ok("launcher: %s.cmd is next to pi" % name, (bindir / (name + ".cmd")).is_file(), sorted(os.listdir(bindir)))
    res = ps("Get-Command pq, pe, pd, prv | ForEach-Object { $_.Name + ' ' + $_.CommandType + ' ' + $_.Source }")
    info("Get-Command", "\n      | " + "\n      | ".join(res[1].replace(str(HOME), "~").splitlines()))
    ok("launcher: PowerShell resolves pq/pe/pd/prv to the .cmd files (no alias in the way)",
       len(re.findall(r"^(?:pq|pe|pd|prv)\.cmd Application ", res[1], re.M)) == 4, both(res))
    d = project("wc-launch", {"a.txt": b"a\n"})
    mock.say("OK")
    for name, marker in (("pq", "QUICK MODE"), ("pe", "READ-ONLY MODE"), ("pd", "DEEP MODE"), ("prv", "REVIEW MODE")):
        n = mock.count()
        res = ps("%s -p 'say ok' --no-session; exit $LASTEXITCODE" % name, cwd=d)
        rows = mock.rows(n)
        ok("launcher: `%s -p` from PowerShell starts pi with its preset" % name, res[0] == 0 and rows and marker in request_text(rows[-1]), both(res))
    n = mock.count()
    res = run(["cmd", "/c", "pq -p hi --no-session"], cwd=d)
    rows = mock.rows(n)
    ok("launcher: `pq -p` from cmd.exe works", res[0] == 0 and rows and "QUICK MODE" in request_text(rows[-1]), both(res))
    (d / "task.md").write_text("第一行：读 a.txt\n第二行：然后回答 OK\n", encoding="utf-8")
    n = mock.count()
    res = ps('pd -p "@task.md" --no-session; exit $LASTEXITCODE', cwd=d)
    rows = mock.rows(n)
    ok("launcher: a multi-line task goes through `pd -p \"@task.md\"` (PowerShell needs the quotes)",
       res[0] == 0 and rows and "第二行" in request_text(rows[-1]), both(res))
    mock.say("好的，做完了")
    res = ps('cmd /c "pd -p @task.md --no-session > report.md 2> run.log"; exit $LASTEXITCODE', cwd=d)
    got = (d / "report.md").read_bytes() if (d / "report.md").exists() else b""
    ok("launcher: a report redirected through `cmd /c` is UTF-8 (PowerShell 5.1's own `>` would write UTF-16)",
       res[0] == 0 and "好的，做完了" in got.decode("utf-8", "replace"), both(res) + "\n" + repr(got[:200]))


def section_gate(pi, mock):
    head("safety gate, end to end (print mode: nobody can say yes, so it refuses)")
    d = project("wc-gate", {"src/keep.txt": b"keep\n", "build/x.o": b"x\n"})
    scratch = Path(tempfile.gettempdir()) / "wc-scratch"
    scratch.mkdir(exist_ok=True)
    outside = HOME / "wc-outside.txt"
    if outside.exists():
        outside.unlink()
    steps = [bash("rm -rf src"), tool("write", path=str(outside), content="x"), tool("write", path=git_bash_path(d) + "/inside-gitbash.txt", content="y"),
             tool("write", path=str(d).upper() + "\\inside-upper.txt", content="z"), bash("rm -rf build"), bash("cd /tmp && rm -rf wc-scratch"),
             bash('cmd //c "rd /s /q src"'), tool("read", path=str(HOME / ".ssh" / "id_rsa"))]
    mock.say("done", steps)
    res = run([pi, "-p", "go", "--no-session"], cwd=d)
    err = res[2]
    info("gate said", "\n      | " + "\n      | ".join(l for l in err.splitlines() if "safety-gate" in l))
    ok("gate: the run finishes", res[0] == 0, both(res))
    ok("gate: `rm -rf src` is refused and the folder stays", "blocked rm-recursive" in err and (d / "src" / "keep.txt").is_file(), both(res))
    ok("gate: a write outside the project (C:\\Users\\...\\file) is refused", "blocked write-outside" in err and not outside.exists(), both(res))
    ok("gate: a write into the project written the Git Bash way (/c/Users/...) is allowed", (d / "inside-gitbash.txt").is_file(), both(res))
    ok("gate: a write into the project with the folder in another case is allowed", (d / "inside-upper.txt").is_file(), both(res))
    ok("gate: `rm -rf build` (rebuildable) is allowed", not (d / "build").exists(), both(res))
    ok("gate: `rm -rf` under /tmp (Git Bash's temp, %TEMP%) is allowed", not scratch.exists(), both(res))
    ok("gate: `cmd //c rd /s /q src` is refused", err.count("blocked rm-recursive") >= 2 and (d / "src").is_dir(), both(res))
    ok("gate: reading ~\\.ssh\\id_rsa is refused", "blocked read-secret" in err, both(res))
    d = project("wc-gate-ps", {"src/keep.txt": b"keep\n"})
    mock.say("done", [tool("powershell", command="Remove-Item -Recurse -Force src"), tool("powershell", command="Set-Content -Path ps.txt -Value hi")])
    res = run([pi, "-p", "go", "--no-session", "--tools", "read,bash,powershell"], cwd=d)
    ok("gate: the powershell tool is gated too (Remove-Item -Recurse refused, a harmless command runs)",
       res[0] == 0 and "blocked rm-recursive" in res[2] and (d / "src" / "keep.txt").is_file() and (d / "ps.txt").is_file(), both(res))


GATE_PATHS = """
import { writeProblem, rmOnlyRegenerable } from %(url)s;
const cwd = %(cwd)s;
const cases = %(cases)s;
console.log(JSON.stringify({ w: cases.write.map((p) => writeProblem(p, cwd)?.id ?? null), r: cases.rm.map((c) => rmOnlyRegenerable(c)) }));
"""


def section_gate_paths():
    head("safety gate, Windows path rules (node on this machine)")
    d = project("wc-paths", {"keep.txt": b"k\n", "sub/x.txt": b"x\n"})
    temp = tempfile.gettempdir()
    fwd = str(d).replace("\\", "/")
    inside = ["new.txt", "sub\\new.txt", str(d / "a.txt"), str(d).upper() + "\\b.txt", str(d).lower() + "\\c.txt", git_bash_path(d) + "/d.txt",
              fwd + "/e.txt", os.path.join(temp, "t.txt"), str(Path(temp).resolve() / "t2.txt")]
    outside = [("..\\outside.txt", "write-outside"), (str(HOME / "outside.txt"), "write-outside"), ("~/outside.txt", "write-outside"), ("~\\outside.txt", "write-outside"),
               ("/tmp/t3.txt", "write-outside"),                 # for pi's file tools this is C:\\tmp, not Git Bash's /tmp
               ("C:\\Windows\\x.txt", "write-outside"), (".git\\config", "write-git"), (".GIT\\config", "write-git"), ("node_modules\\a\\b.js", "write-node-modules"),
               (".env", "write-secret"), (".ENV.local", "write-secret"), ("C:\\Users\\x\\.ssh\\id_rsa", "write-secret")]
    rms = [("rm -rf build", True), ("rm -rf '%s/wc-x'" % temp.replace("\\", "/"), True), ("rm -rf '%s/wc-y'" % str(Path(temp).resolve()).replace("\\", "/"), True),
           ("rm -rf '%s/sub'" % fwd, False), ("rm -rf %s/sub" % git_bash_path(d), False)]
    h = TEMP / "gate-paths.mjs"
    cases = {"write": inside + [p for p, _ in outside], "rm": [c for c, _ in rms]}
    h.write_text(GATE_PATHS % {"url": json.dumps((REPO / "extensions" / "safety-gate.ts").as_uri()), "cwd": json.dumps(str(d)), "cases": json.dumps(cases)}, encoding="utf-8")
    res = run(["node", "--experimental-strip-types", "--no-warnings", str(h)])
    try:
        o = json.loads(res[1].strip().splitlines()[-1])
    except (ValueError, IndexError):
        o = {"w": [], "r": []}
    if not ok("paths: the harness ran", len(o["w"]) == len(cases["write"]), both(res)):
        return
    got_in, got_out = o["w"][:len(inside)], o["w"][len(inside):]
    bad = [(p, g) for p, g in zip(inside, got_in) if g is not None]
    ok("paths: writes inside the project (any case, /c/..., forward slashes) and into %TEMP% are free", not bad, bad)
    bad = [(p, want, g) for (p, want), g in zip(outside, got_out) if g != want]
    ok("paths: outside the project, .git, node_modules and secret files ask", not bad, bad)
    bad = [(c, want, g) for (c, want), g in zip(rms, o["r"]) if g != want]
    ok("paths: rm -rf is free for rebuildable folders and %TEMP%, not for a full path into the project", not bad, bad)


def section_bash_description(pi, mock):
    head("bash and powershell take an optional `description` (extensions/bash-description.ts)")
    d = project("wc-desc", {"a.txt": b"a\n"})

    def one(step, args=(), env=None):
        mock.say("done", [step])
        n = mock.count()
        r = Rpc(pi, d, env=env, args=args)
        try:
            evs = r.prompt("go")
        finally:
            r.close()
        starts = [e for e in evs if e.get("type") == "tool_execution_start"]
        return mock.rows(n), (starts[0].get("args") or {}) if starts else {}

    def offered(rows):
        body = rows[0].get("body", rows[0]) if rows else {}
        return {t.get("name"): ((t.get("input_schema") or {}).get("properties") or {}) for t in body.get("tools") or []}

    rows, got = one(tool("bash", command="echo ran-$((40+2)); uname -s", description="看看系统"))
    now = offered(rows)
    said = request_text(rows[-1]) if rows else ""
    ok("description: bash offers it, the client receives it, and the command still runs in Git Bash",
       "description" in now.get("bash", {}) and got.get("description") == "看看系统" and "ran-42" in said and "MINGW" in said, "%s %s\n%s" % (sorted(now), got, said[-600:]))
    before = offered(one(tool("bash", command="echo x"), env={"PINEW_BASH_DESCRIPTION": "off"})[0])
    ok("description: the model is given the same tools as without the extension (no powershell tool appears by itself)",
       sorted(now) == sorted(before) and "powershell" not in now and "description" not in before.get("bash", {}), "%s\n%s" % (sorted(now), sorted(before)))
    rows, got = one(tool("powershell", command="Write-Output ('ps-' + (40+2))", description="算一下"), args=["--tools", "read,bash,powershell"])
    ok("description: the powershell tool offers it too when it is on, and runs",
       "description" in offered(rows).get("powershell", {}) and got.get("description") == "算一下" and "ps-42" in (request_text(rows[-1]) if rows else ""),
       "%s %s\n%s" % (sorted(offered(rows)), got, (request_text(rows[-1]) if rows else "")[-600:]))
    # the line a user pastes into Windows PowerShell to see whether the model fills the argument in
    mock.say("done", [tool("bash", command="git --version", description="查看 git 版本")])
    n = mock.count()
    res = ps("[Console]::OutputEncoding = [Text.Encoding]::UTF8; pq -p '运行 git --version 看一下版本' --mode json --no-session | "
             "Select-String '\"type\":\"tool_execution_start\"'; exit $LASTEXITCODE", cwd=d)
    rows = mock.rows(n)
    ok("description: `pq -p ... --mode json | Select-String` in PowerShell 5.1 shows it, Chinese intact both ways",
       "查看 git 版本" in res[1] and rows and "运行 git --version 看一下版本" in request_text(rows[0]), both(res))


def section_undo(pi, mock):
    head("/undo with Git for Windows line-ending conversion")
    d = project("wc-undo", {"crlf.txt": b"one\r\ntwo\r\n", "lf.txt": b"one\ntwo\n"})
    git(d, "init", "-q", "-b", "main")
    info("core.autocrlf in the project", run(["git", "-C", str(d), "config", "--get", "core.autocrlf"])[1].strip())
    git(d, "config", "core.autocrlf", "true")
    git(d, "add", "-A")
    git(d, "-c", "user.name=c", "-c", "user.email=c@example.invalid", "commit", "-q", "-m", "init")
    (d / "gone.txt").write_bytes(b"u\r\nv\n")
    s0 = snapshot(d)
    mock.say("done", [bash("printf 'x\\n' >> crlf.txt; printf 'x\\r\\n' >> lf.txt; rm gone.txt")])
    r = Rpc(pi, d)
    try:
        r.prompt("touch the files")
        s1 = snapshot(d)
        ev = r.prompt("/undo")
        ok("undo: the model changed the files", s1 != s0, s1)
        ok("undo: /undo gives back the exact bytes", snapshot(d) == s0, (notes(ev), {k: v for k, v in snapshot(d).items() if v != s0.get(k)}, "".join(r.err[-10:])))
        ev = r.prompt("/undo redo")
        ok("undo: /undo redo gives back the exact bytes of the state after the message", snapshot(d) == s1, notes(ev))
    finally:
        r.close()


def section_verify(pi, mock):
    head("/verify (runs in Git Bash) through the pd launcher")
    d = project("wc-verify", {".pi/verify.json": json.dumps({"cmd": "echo run >> verify.log; echo 'FAILED tests/test_a.py::test_b' >&2; grep -q fixed state.txt"}).encode(),
                              "task.md": "目标：修好 state.txt\n做完的标准：grep -q fixed state.txt\n".encode("utf-8")})
    mock.say("Done. Changes: state.txt", [bash("echo broken > state.txt"), dict(bash("echo fixed > state.txt"), when_last_user_contains="pinew verify")])
    n = mock.count()
    res = ps('$env:PINEW_VERIFY_TRUST = "1"; pd --verify -p "@task.md" --no-session; exit $LASTEXITCODE', cwd=d)
    rows = mock.rows(n)
    log = (d / "verify.log").read_text(errors="replace") if (d / "verify.log").exists() else ""
    ok("verify: the failing check goes back to the model and the second run passes",
       res[0] == 0 and log.count("run") == 2 and (d / "state.txt").read_text().strip() == "fixed" and len(rows) == 4 and "[verify] passed" in res[2], both(res))


def section_delegate(pi, mock):
    head("delegate (a second pi as a read-only helper)")
    d = project("wc-delegate", {"notes.txt": b"first line of the notes\r\nsecond line\r\n"})
    mock.say("HELPER SAYS DONE", [[dict(tool("delegate", task="HELPER-TASK: read notes.txt and report its first line"), when_last_user_contains="use the helper"),
                                   dict(tool("read", path="notes.txt"), when_last_user_contains="HELPER-TASK")]])
    n = mock.count()
    res = run([pi, "-p", "use the helper to read notes.txt", "--no-session", "--delegate"], cwd=d)
    rows = mock.rows(n)
    last = request_text(rows[-1]) if rows else ""
    ok("delegate: the helper starts as its own pi, reads notes.txt and reports back",
       res[0] == 0 and len(rows) == 4 and "HELPER SAYS DONE" in last and "files the helper read: notes.txt" in last, both(res) + "\n%d requests" % len(rows))


def section_tools(pi, mock):
    head("notify, preflight, state collector")
    d = project("wc-misc", {"calc.py": b"print(1)\n"})
    r = Rpc(pi, d, env={"PI_NOTIFY": ""})
    try:
        status = notes(r.prompt("/notify", timeout=60))
        ev = r.prompt("/notify test", timeout=60)
    finally:
        r.close()
    got = notes(ev)
    info("notify said", status)
    info("notify test said", got)
    ok("notify: over RPC /notify says the pop-ups are off by default (a graphical front end sends its own)", any("RPC 模式下默认关" in n for n in status), status)
    ok("notify: /notify test answers (a pop-up cannot be seen on this machine)", bool(got), ev[-3:])
    res = run([sys.executable, str(REPO / "tools" / "preflight.py"), "--project", str(d), "--cmd", "grep -q print calc.py && python -c \"print('ok')\""])
    ok("preflight: the check runs in Git Bash and the project is READY", res[0] == 0 and "RESULT: READY" in res[1], both(res))
    res = ps("py $HOME\\pinew\\tools\\preflight.py --no-run; exit $LASTEXITCODE", cwd=d)
    ok("preflight: `py $HOME\\pinew\\tools\\preflight.py` from PowerShell runs", res[0] == 0, both(res))
    res = run([sys.executable, str(REPO / "tools" / "collect-state.py")])
    ok("collect-state runs", res[0] == 0 and "== 3." in res[1], both(res))
    mock.say("OK")
    run([pi, "-p", "hi"], cwd=d)                                  # a saved session for session-stats
    res = run([sys.executable, str(REPO / "tools" / "session-stats.py")])
    ok("session-stats reads the saved session", res[0] == 0 and res[1].strip(), both(res))


def section_update(origin):
    head("update from a newer Release, then undo")
    pub = TEMP / "pub"
    res = run(["git", "clone", "-q", str(origin), str(pub)])
    ok("update: a second clone to publish from", res[0] == 0, both(res))
    pj = json.loads((pub / "package.json").read_text(encoding="utf-8"))
    pj["version"] = "9.9.9"
    (pub / "package.json").write_bytes((json.dumps(pj, indent=2) + "\n").encode("utf-8"))
    git(pub, "-c", "user.name=c", "-c", "user.email=c@example.invalid", "commit", "-q", "-am", "Release v9.9.9")
    git(pub, "push", "-q", "origin", "HEAD:main")
    new = git(pub, "rev-parse", "HEAD")
    res = run(["cmd", "/c", "py %USERPROFILE%\\pinew\\tools\\pinew.py update"])
    ok("update: pinew.py update moves to the new Release and finishes", res[0] == 0 and git(REPO, "rev-parse", "HEAD") == new, both(res))
    info("update said", "\n      | " + "\n      | ".join(tail(res[1], 8).splitlines()))
    ok("update: the clone is still clean", git(REPO, "status", "--porcelain") == "", git(REPO, "status", "--porcelain"))
    res = pinew("compact-at", "off")
    ok("compact-at off", res[0] == 0, both(res))
    res = pinew("undo", "--all")
    bindir = Path(shutil.which("pi.cmd") or shutil.which("pi")).parent
    ok("pinew undo --all removes what install added", res[0] == 0 and not (bindir / "pq.cmd").exists() and not (AGENT / "AGENTS.md").exists(), both(res))


def main():
    if os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true":
        print("windows_check.py runs only on a GitHub Actions Windows runner (it writes into the home folder)")
        return 2
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # the runner's code page cannot print Chinese
    mock = None
    try:
        section_facts()
        pi = section_pi()
        if not pi:
            raise RuntimeError("no pi: the sections that drive it cannot run")
        origin = section_clone()
        section_agent_config()
        mock = Mock()
        sections = [lambda: section_install(pi), lambda: section_launchers(pi, mock), lambda: section_gate(pi, mock), section_gate_paths,
                    lambda: section_bash_description(pi, mock),
                    lambda: section_undo(pi, mock), lambda: section_verify(pi, mock), lambda: section_delegate(pi, mock), lambda: section_tools(pi, mock),
                    lambda: section_update(origin)]
        for s in sections:
            try:
                s()
            except Exception:  # noqa: BLE001  one broken section must not hide the others
                ok("section crashed", False, traceback.format_exc())
    except Exception:  # noqa: BLE001
        ok("setup crashed", False, traceback.format_exc())
    finally:
        if mock:
            mock.stop()
        emit("")
        summary = "%d checks, %d failed%s" % (sum(1 for l in LINES if l.startswith(("PASS  ", "FAIL  "))), len(FAILS), (": " + " | ".join(FAILS)) if FAILS else "")
        emit(summary)
        print("::%s title=windows check::%s" % ("error" if FAILS else "notice", summary.replace("%", "%25")), flush=True)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
