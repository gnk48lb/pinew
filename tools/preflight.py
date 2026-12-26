#!/usr/bin/env python3
"""Project preflight (pinew v2.1.5, FACTS N58): look at a project BEFORE the first real task. No model, no tokens, $0.

    python3 tools/preflight.py                        # the project in the current directory
    python3 tools/preflight.py --cmd 'uv run pytest'  # say which command is the project's check (default: the "cmd" in .pi/verify.json)
    python3 tools/preflight.py --no-run               # only look; do not run the check
    python3 tools/preflight.py --write --cmd '...'    # after a passing baseline: write .pi/verify.json and keep .pi/ out of git (.git/info/exclude, this clone only)

Native Windows: `py` instead of `python3`; the check runs in Git Bash, found the way pi 1.11.0 finds the shell of its bash tool, so it is the shell /verify uses.

What it looks at (every line says PASS / WARN / FAIL / INFO):
  location   a project under /mnt/<drive>/ is a Windows folder seen from WSL: slow, and uv / node would build a Linux environment inside it that fights the Windows one.
  context    the AGENTS.md / CLAUDE.md files pi will read for this project and how big they are (they ride along on every request). pi picks ONE file per directory
             (AGENTS.override.md, AGENTS.md, AGENTS.MD, CLAUDE.md, CLAUDE.MD, first found; pi 1.8.0), from the agent dir and from every directory up from the project.
  rules      rules in the project's own context files that wait for a person ("give a plan first, wait for my confirmation"). With -p (walk away) nobody can answer, so
             the model may stop at the plan: the task has to say so (docs/USAGE.md).
  check      the project's check command, and a baseline run of it on the tree as it is now. A check that already fails (or cannot start: uv missing) before the model
             touched anything would otherwise be blamed on the model; the baseline also tells you how long /verify will take after every edit.
  write      only with --write, and only when the baseline passed (or --no-run): .pi/verify.json (kept if it exists) and a `.pi/` line in .git/info/exclude.

The baseline RUNS the project's check command: that executes the project's own code (its tests), the way /verify would. Nothing else is run, nothing is sent anywhere, and
the files of the project are only read (the check itself may write its usual caches). Home directory paths are printed as ~, and nothing from a context file is printed
except the line number and the matched phrase of a rule. Exit code: 0 nothing to fix, 1 the baseline failed / timed out / could not start, 2 could not start the tool.
"""
import argparse
import json
import math
import ntpath
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CONTEXT_NAMES = ("AGENTS.override.md", "AGENTS.md", "AGENTS.MD", "CLAUDE.md", "CLAUDE.MD")   # pi 1.8.0 loadContextFileFromDir: the first one that is a file wins, one per directory
WAIT_RULES = tuple(re.compile(x, re.I) for x in (
    r"等(待)?(用户|你|我)?(的)?(确认|批准|同意|点头)",
    r"(确认|批准|同意)(之)?后再(改|做|动手|开始|执行|修改)",
    r"先(给|写|列|说明|出)(出)?(一个|个)?(计划|方案)",
    r"\bwait(s|ing)? (for|until) (the |my |your )?(user|me|you|human)?('s )?(confirm\w*|approv\w*|go-ahead|ok\b)",
    r"\b(ask|check with|confirm with) (me|the user|the human) (first|before)",
    r"\b(propose|present|show|give|write) (a|the|your) plan\b.{0,40}\b(before|first)",
    r"\b(get|obtain) (my|the user's|user) (approval|confirmation|sign-off)",
))
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
MAX_CMD = 500                       # /verify refuses a longer command (extensions/verify.ts)
UV_HELP = "https://docs.astral.sh/uv/getting-started/installation/"
GIT_URL = "https://git-scm.com/download/win"
WINDOWS = os.name == "nt"
UTF8 = {"encoding": "utf-8", "errors": "replace"}      # git and test output is UTF-8; Windows would otherwise use the system code page


def py_name():
    """How the user runs Python here (Windows: the `py` launcher; python3 there is often only the Microsoft Store stub)."""
    if not WINDOWS:
        return "python3"
    return "py" if shutil.which("py") else "python"


def pinew_command(*args):
    """A pinew.py command line the user can paste. PowerShell 5.1 does not expand `~` for programs, so Windows gets $HOME."""
    return " ".join([py_name(), "$HOME\\pinew\\tools\\pinew.py" if WINDOWS else "~/pinew/tools/pinew.py"] + list(args))


def find_bash(agent_dir, env=None, exists=os.path.isfile, which=shutil.which, run=subprocess.run):
    """Windows: Git Bash in pi 1.11.0's order (settings.json shellPath, Program Files, the git on PATH, bash on PATH).
    One difference: the WSL launcher (System32, WindowsApps) is not used, because it would run a Windows project inside Linux."""
    env = os.environ if env is None else env
    try:
        custom = json.loads((Path(agent_dir) / "settings.json").read_text(encoding="utf-8-sig")).get("shellPath")
    except (OSError, ValueError, AttributeError):
        custom = None
    if isinstance(custom, str) and custom:
        return custom if exists(custom) else None
    for var in ("ProgramFiles", "ProgramFiles(x86)"):
        if env.get(var):
            p = ntpath.join(env[var], "Git", "bin", "bash.exe")
            if exists(p):
                return p
    git = which("git")
    if git:
        try:
            r = run([git, "var", "GIT_SHELL_PATH"], capture_output=True, text=True, timeout=10, **UTF8)
            sh = ntpath.normpath((r.stdout or "").strip()) if r.returncode == 0 else ""
            if sh.lower().endswith("\\usr\\bin\\sh.exe"):
                p = sh[:-len("usr\\bin\\sh.exe")] + "bin\\bash.exe"
                if exists(p):
                    return p
        except (OSError, subprocess.SubprocessError):
            pass
    p = which("bash")
    if p and not re.search(r"\\(system32|sysnative|windowsapps)\\", p, re.I):
        return p
    return None


def say(text=""):
    print(text, flush=True)


def home_short(text):
    home = str(Path.home())
    return text.replace(home, "~") if home and home != "/" else text


def line(tag, label, text):
    say("  %-4s %-8s %s" % (tag, label, home_short(text)))


def more(text):
    say("       %-8s %s" % ("", home_short(text)))


# ------------------------------------------------------------------------------------------------------------------------------ git
def git(project, *args, timeout=30):
    try:
        r = subprocess.run(["git"] + list(args), cwd=str(project), capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout, **UTF8)
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def dirty_set(project):
    """Names of the files git sees as changed or new (empty set when there is no git)."""
    rc, out = git(project, "status", "--porcelain", "--untracked-files=all")
    return {l[3:].strip().strip('"') for l in out.splitlines() if len(l) > 3} if rc == 0 else set()


# ------------------------------------------------------------------------------------------------------------------------------ context files
def context_file_in(d):
    for name in CONTEXT_NAMES:
        p = d / name
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def context_files(project, agent_dir):
    """[(path, kind)] in the order pi reads them: the agent dir's own file (global), then the directory chain from the root down to the project (parent, project)."""
    out, seen = [], set()
    g = context_file_in(agent_dir)
    if g:
        out.append((g, "global"))
        seen.add(g)
    chain, d, here = [], project.resolve(), project.resolve()
    while True:
        f = context_file_in(d)
        if f and f not in seen:
            chain.append((f, "project" if d == here else "parent"))
            seen.add(f)
        if d.parent == d:
            break
        d = d.parent
    return out + list(reversed(chain))


def token_range(nbytes):
    """A rough token count for mixed Chinese / English text, as text: 2 to 3.5 bytes per token (not measured with a real tokenizer)."""
    lo, hi = nbytes / 3.5, nbytes / 2
    if hi < 1000:
        return "不到 1k"
    return "%d–%dk" % (max(1, int(round(lo / 1000.0))), int(math.ceil(hi / 1000.0)))


def scan_rules(path):
    """[(line number, [matched phrases])]: the lines of a context file that hold a rule waiting for a person (only the matched phrases are returned, never the line)."""
    hits = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return hits
    for n, l in enumerate(text.splitlines(), 1):
        phrases = []
        for rx in WAIT_RULES:
            m = rx.search(l)
            if m and m.group(0)[:40] not in phrases:
                phrases.append(m.group(0)[:40])
        if phrases:
            hits.append((n, phrases))
    return hits


def location_warning(path):
    """A sentence when the project is on the other side of the WSL boundary (/mnt/c/... seen from WSL, \\\\wsl.localhost\\... seen from Windows), else None."""
    if str(path).replace("/", "\\").lower().startswith(("\\\\wsl$\\", "\\\\wsl.localhost\\")):
        return ("在 WSL 的盘上（\\\\wsl…）：从 Windows 这边读写很慢，git 还可能拒绝（dubious ownership）。"
                "在 Windows 自己的盘上另克隆一份再用（例如 C:\\Users\\你的用户名\\项目名）。")
    parts = Path(os.path.abspath(str(path))).parts
    if len(parts) >= 3 and parts[1] == "mnt" and re.fullmatch(r"[a-zA-Z]", parts[2]):
        return ("在 Windows 盘上（/mnt/%s/…）：WSL 里读写这种目录很慢，而且 uv / node 会在项目里建一份 Linux 版的环境，和你在 Windows 上用的那份打架。"
                "第一次试验请在 WSL 自己的盘上克隆一份副本（例如 ~/项目名），不要碰 Windows 上的工作副本。" % parts[2].lower())
    return None


# ------------------------------------------------------------------------------------------------------------------------------ the check
def load_verify_json(project):
    """-> (cmd, timeoutSec, error). Missing file: (None, None, None)."""
    p = project / ".pi" / "verify.json"
    if not p.is_file():
        return None, None, None
    try:
        j = json.loads(p.read_text(encoding="utf-8"))
        cmd = j.get("cmd") if isinstance(j, dict) else None
        if not isinstance(cmd, str) or not cmd.strip():
            return None, None, ".pi/verify.json has no \"cmd\" string"
        t = j.get("timeoutSec")
        return cmd.strip(), (int(t) if isinstance(t, (int, float)) else None), None
    except (OSError, ValueError) as e:
        return None, None, ".pi/verify.json is not valid JSON (%s)" % e


def kill_tree(p):
    """End the check and everything it started."""
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        else:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            return
    except (OSError, ProcessLookupError):
        pass
    p.kill()


def run_check(cmd, cwd, timeout, beat=30, out=say, shell="sh"):
    """Run `sh -c cmd` (Windows: Git Bash, passed as `shell`) the way /verify does (CI=1, no stdin) -> {code, timed_out, seconds, out}.
    A line every `beat` seconds says it is still running (a full suite takes minutes)."""
    t0 = time.time()
    nxt = t0 + beat
    timed_out = False
    with tempfile.TemporaryFile() as f:
        p = subprocess.Popen([shell, "-c", cmd], cwd=str(cwd), env=dict(os.environ, CI="1"), stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        while True:
            try:
                p.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                now = time.time()
                if now - t0 > timeout:
                    timed_out = True
                    kill_tree(p)
                    p.wait()
                    break
                if now >= nxt:
                    out("       …still running (%d s)" % (now - t0))
                    nxt += beat
        f.seek(0)
        text = f.read().decode("utf-8", "replace")
    text = ANSI.sub("", text).replace("\r", "\n")
    return {"code": p.returncode, "timed_out": timed_out, "seconds": time.time() - t0, "out": text}


def tail_lines(text, n, width=160):
    return [l.strip()[:width] for l in (text or "").splitlines() if l.strip()][-n:]


def missing_tool(text):
    """The name of the command a shell could not find ("sh: 1: uv: not found", "bash: uv: command not found"), or None."""
    m = re.search(r"(?:^|\n)(?:[\w./-]+: )?(?:line \d+: )?(?:\d+: )?([^\s:]+): (?:command )?not found", text or "")
    return m.group(1) if m else None


def fmt_seconds(s):
    s = int(round(s))
    return "%d s" % s if s < 60 else "%d 分 %d 秒" % (s // 60, s % 60)


def round_up(x, step):
    return int(math.ceil(x / float(step)) * step)


# ------------------------------------------------------------------------------------------------------------------------------ write
def exclude_path(project):
    rc, out = git(project, "rev-parse", "--git-path", "info/exclude")
    if rc != 0 or not out.strip():
        return None
    p = Path(out.strip())
    return p if p.is_absolute() else (project / p)


def write_setup(project, cmd, verify_timeout):
    """-> [(tag, text)]: .pi/verify.json (never overwritten) and the `.pi/` line in .git/info/exclude (this clone only; skipped when .pi is tracked)."""
    notes = []
    vj = project / ".pi" / "verify.json"
    if vj.exists():
        old, _, err = load_verify_json(project)
        notes.append(("INFO", "已有 .pi/verify.json，没改（里面的命令：%s）" % (old or err or "?")))
    else:
        vj.parent.mkdir(parents=True, exist_ok=True)
        vj.write_text(json.dumps({"cmd": cmd, "timeoutSec": verify_timeout, "maxRounds": 2}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        notes.append(("PASS", "已写 .pi/verify.json（超时 %d 秒，最多让模型修 2 轮）" % verify_timeout))
    rc, tracked = git(project, "ls-files", ".pi")
    ex = exclude_path(project)
    if rc != 0 or ex is None:
        notes.append(("INFO", "不是 git 仓库：没有 .git/info/exclude 可写；/undo 和 git diff 在这里都用不了"))
    elif tracked.strip():
        notes.append(("INFO", ".pi/ 里已有被 git 跟踪的文件，没动 .git/info/exclude"))
    else:
        have = ex.read_text(encoding="utf-8").splitlines() if ex.exists() else []
        if any(l.strip() in (".pi", ".pi/", "/.pi", "/.pi/") for l in have):
            notes.append(("INFO", ".git/info/exclude 里已经有 .pi/"))
        else:
            ex.parent.mkdir(parents=True, exist_ok=True)
            with ex.open("a", encoding="utf-8") as f:
                f.write(("" if not have or have[-1] == "" else "\n") + ".pi/\n")
            notes.append(("PASS", "已把 .pi/ 写进 .git/info/exclude（只在这份克隆里生效，不会被 commit，模型 git add -A 也不会带上）"))
    return notes


# ------------------------------------------------------------------------------------------------------------------------------ main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--project", help="the project folder (default: the current directory)")
    ap.add_argument("--cmd", help="the project's check command (default: the \"cmd\" in .pi/verify.json)")
    ap.add_argument("--timeout", type=int, help="seconds the baseline run may take (default: timeoutSec of .pi/verify.json, else 1200)")
    ap.add_argument("--no-run", action="store_true", help="do not run the check, only look")
    ap.add_argument("--write", action="store_true", help="write .pi/verify.json and the .git/info/exclude line (needs a check command; after a passing baseline or with --no-run)")
    ap.add_argument("--agent-dir", help="where pi's own AGENTS.md lives (default: $PI_CODING_AGENT_DIR or ~/.pi/agent)")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")   # piped on Windows, Python would use the code page; pi reads UTF-8
    project = Path(a.project or os.getcwd()).expanduser()
    if not project.is_dir():
        say("preflight: %s is not a folder" % home_short(str(project)))
        return 2
    project = project.resolve()
    agent_dir = Path(a.agent_dir or os.environ.get("PI_CODING_AGENT_DIR") or (Path.home() / ".pi" / "agent")).expanduser()

    rc, top = git(project, "rev-parse", "--show-toplevel")
    is_git = rc == 0 and bool(top.strip())
    if is_git:
        _, branch = git(project, "rev-parse", "--abbrev-ref", "HEAD")
        _, sha = git(project, "rev-parse", "--short", "HEAD")
        before = dirty_set(project)
        head = "git %s %s · %s" % (branch.strip() or "?", sha.strip() or "(no commit yet)", "工作区干净" if not before else "已有 %d 个未提交的改动文件" % len(before))
    else:
        before, head = set(), "不是 git 仓库"
    say("preflight: %s · %s" % (home_short(str(project)), head))
    fails = 0

    # location
    w = location_warning(project)
    line("WARN" if w else "PASS", "位置", w or ("在 Windows 自己的盘上" if WINDOWS else "在 WSL / Linux 自己的盘上"))
    if not is_git:
        line("WARN", "git", "pinew 的 /undo 靠 git 做检查点；不是 git 仓库就没有 /undo，`git diff` 也看不了模型改了什么")
    elif before:
        line("INFO", "git", "开跑前工作区最好是干净的（先 commit 或 git stash），跑完 `git diff` 看到的才全是模型改的")

    # context files
    files = context_files(project, agent_dir)
    proj_files = [(p, k) for p, k in files if k != "global"]
    if not files:
        line("INFO", "上下文", "pi 读不到任何 AGENTS.md / CLAUDE.md（pinew 的全局那份也没找到：先 `%s`）" % pinew_command("doctor"))
    for p, kind in files:
        size = p.stat().st_size
        what = {"global": "pinew 的全局那份", "parent": "上层目录的", "project": "项目里的"}[kind]
        line("INFO" if kind == "global" else "PASS", "上下文", "pi 会读：%s（%s，%s 字节%s）" % (p, what, format(size, ","), "" if kind == "global" else "，粗估 %s token，每次请求都带，命中缓存后便宜得多；没用真分词器量" % token_range(size)))
    for p, kind in proj_files:
        others = [n for n in CONTEXT_NAMES if n != p.name and (p.parent / n).is_file()]
        if others:
            line("INFO", "上下文", "同一目录里还有 %s：pi 每个目录只读一个文件（%s 优先），不会重复读" % (" / ".join(others), p.name))

    # rules that wait for a person
    hits = [(p, h) for p, _ in proj_files for h in scan_rules(p)]
    if hits:
        shown = "；".join("%s 第 %d 行（%s）" % (p.name, n, "".join("“%s”" % x for x in ph[:3])) for p, (n, ph) in hits[:4])
        line("WARN", "规则", "项目自己的规则里有要等人回答的：%s%s" % (shown, "" if len(hits) <= 4 else "（还有 %d 处）" % (len(hits) - 4)))
        more("-p（走开）时没人能确认，模型可能只给个计划就停；任务开头要写明“计划视为已确认”（docs/USAGE.md“不盯着”一节）。")
        more("`python3 tools/live-check.py unattended` 能在你的网关上量：你的模型会不会停。")
    elif proj_files:
        line("PASS", "规则", "项目的规则里没看到“先给计划、等确认”这类要等人回答的")

    # the check command
    jcmd, jtimeout, jerr = load_verify_json(project)
    cmd = (a.cmd or jcmd or "").strip()
    src = "--cmd" if a.cmd else ".pi/verify.json"
    if jerr:
        line("WARN", "检查命令", jerr)
    baseline = None
    if not cmd:
        line("INFO", "检查命令", "还没有：用 --cmd '…' 指定项目的检查命令（项目自己的 AGENTS.md / README / CI 文件里找），或先写好 .pi/verify.json；没有它 /verify 不工作")
    elif len(cmd) > MAX_CMD:
        line("FAIL", "检查命令", "命令太长（%d 字符，/verify 最多 %d）：写成项目里的一个脚本再调用它" % (len(cmd), MAX_CMD))
        fails += 1
    else:
        line("INFO", "检查命令", "%s（来自 %s）" % (cmd, src))
        shell = None
        if a.no_run:
            line("INFO", "基线", "按 --no-run 没跑")
        else:
            shell = find_bash(agent_dir) if WINDOWS else "sh"
            if not shell:
                line("FAIL", "基线", "找不到 Git Bash（pi 的 bash 工具和 /verify 都靠它）：装 Git for Windows（%s），装完重开终端" % GIT_URL)
                fails += 1
        if shell:
            timeout = a.timeout or jtimeout or 1200
            say("  ……在没改动的树上跑一遍检查（最长 %d 秒；第一次可能要下载依赖，会比平时久）" % timeout)
            res = run_check(cmd, project, timeout, shell=shell)
            baseline = res
            took = fmt_seconds(res["seconds"])
            shown = tail_lines(res["out"], 12 if res["code"] else 5)
            if res["timed_out"]:
                line("FAIL", "基线", "超时：%d 秒内没跑完（已强行结束）。/verify 默认 300 秒会超时；要么换一条更快的检查命令，要么在 .pi/verify.json 里把 timeoutSec 调大（最大 1800）" % timeout)
                fails += 1
            elif res["code"] in (126, 127):
                tool = missing_tool(res["out"])
                hint = ("装 uv：%s（装完重开一个终端再来）" % UV_HELP) if tool in ("uv", "uvx") else ("装好 %s，或者换一条这台机器上跑得起来的检查命令" % tool if tool else "检查命令里的某个程序找不到或不能执行")
                if WINDOWS and tool == "python3":
                    hint = "Windows 上一般没有 python3：检查命令里改用 python 或 py"
                line("FAIL", "基线", "检查命令根本起不来（exit %d%s）：%s。这是这台机器的环境问题，不是代码的问题；/verify 遇到这种情况也不会让模型去修" % (res["code"], "，找不到 " + tool if tool else "", hint))
                fails += 1
            elif res["code"] != 0:
                stub = WINDOWS and "Python was not found" in res["out"]
                line("FAIL", "基线", "在没改动的树上就失败了（exit %s，%s）：%s" % (res["code"], took,
                     "Windows 的 python3 只是应用商店的占位程序，检查命令里改用 python 或 py" if stub else "先弄清是环境还是项目本来就红，不然模型会白花两轮去修不是它弄坏的东西"))
                fails += 1
            else:
                line("PASS", "基线", "在没改动的树上通过了（%s）；以后每次模型改完文件，/verify 要等这么久" % took)
            for l in shown:
                say("       | " + home_short(l))
            if is_git:
                new = sorted(dirty_set(project) - before)
                if new:
                    line("WARN", "基线", "检查跑完后工作区多了 %d 个改动文件（%s）：检查最好不改文件，否则 git diff 里会混进它造成的改动" % (len(new), "、".join(new[:3]) + ("…" if len(new) > 3 else "")))

    # write
    if a.write:
        if not cmd:
            line("FAIL", "写入", "没有检查命令可写：加 --cmd '…'")
            fails += 1
        elif len(cmd) > MAX_CMD:
            pass
        elif not a.no_run and (baseline is None or baseline["code"] != 0 or baseline["timed_out"]):
            line("INFO", "写入", "基线没通过，没写；先把上面的问题处理掉再 --write")
        else:
            t = min(1800, max(300, round_up(baseline["seconds"] * 3, 60))) if baseline is not None else min(1800, max(5, a.timeout or jtimeout or 300))
            for tag, text in write_setup(project, cmd, t):
                line(tag, "写入", text)

    # the verdict
    say()
    if fails:
        say("RESULT: NOT READY (%d to fix)" % fails)
        say("结论：上面标 FAIL 的先处理；处理完再跑一遍这条命令。模型这边什么都还没动。")
        return 1
    start = ("第一个真任务建议“留在旁边”：在这个目录里敲 `pd --verify`，把任务贴进去（项目规则要先给计划的话，计划出来你回一句“确认”）；"
             "走开用法（`-p`）见 docs/USAGE.md“不盯着”一节。")
    if baseline is not None:
        say("RESULT: READY")
        say("结论：可以开始。" + start)
    elif not cmd:
        say("RESULT: LOOKED ONLY (no check command yet)")
        say("结论：只看了一遍，没有检查命令，/verify 用不了。找到项目的检查命令后加 --cmd '…' 再跑一遍（想一并写好 .pi/verify.json 就再加 --write）。没有它也能开始：" + start.replace("`pd --verify`", "`pd`"))
    else:
        say("RESULT: LOOKED ONLY (the check was not run)")
        say("结论：只看了一遍，检查没跑，不知道它在没改动的树上过不过。去掉 --no-run 再跑一遍。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
