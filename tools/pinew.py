#!/usr/bin/env python3
"""pinew.py - install, migrate, update, undo and check the pinew pack for pi. Python standard library only.

  python3 tools/pinew.py status [--json]        read-only: what is installed, what differs from the repo
  python3 tools/pinew.py install [--dry-run]    migrate a copied v1, register the package, place AGENTS.md, merge settings
  python3 tools/pinew.py update [--from auto|FILE.tar.gz|DIR] [--to X.Y.Z] [--dry-run]
  python3 tools/pinew.py undo [--all] [--dry-run]    revert the latest transaction (only what pinew itself did)
  python3 tools/pinew.py doctor                 read-only: `pi list` + the commands pi really loads (no model request)
  python3 tools/pinew.py compact-at 350k|off|show   opt-in: let pi compact the conversation once the prompt passes this size (per model, see below)

Native Windows: the same commands with `py` (or `python`) instead of `python3`; pi needs Git for Windows for its bash tool.
`install --launchers` writes pq.cmd pe.cmd pd.cmd prv.cmd next to pi.cmd, so they run from PowerShell and cmd.

Rules inherited from tools/legacy/install_v1.py (rehearsed there with 95 fake-home scenarios + 201 kill points):
plan first (--dry-run is read-only), journal before acting, atomic writes, read-back verification, never touch
models.json / auth.json / sessions/ / files that are not ours, never delete a directory in the agent dir
(it is also the root of pi's managed install), back up everything that is removed or replaced.

`compact-at` is the one command that writes outside the install transactions: it merges `compaction.modelOverrides["provider/model"].reserveTokens`
into settings.json for the models declared in models.json (reading only their id and contextWindow; keys and URLs are never read out), records what
it wrote in .pinew/compact.json, and `compact-at off` removes exactly that and nothing else.

What lives where: pi loads extensions/ prompts/ skills/ straight from the package (registered by path in
settings.json "packages"), so those need no copy. AGENTS.md and settings.json are not package resources: they are
placed/merged by this tool with a hash record, and a file you edited is reported, never overwritten.
"""
import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

SELF = Path(__file__).resolve()
SELF_REPO = SELF.parents[1]

BASELINE = "docs/baseline/v1-SHA256SUMS.txt"
# agent-relative path -> repo-relative path of the same file inside the package.
# A copy of one of these in ~/.pi/agent/ is a duplicate (extensions: pi refuses to start) or shadows the package (prompts, skills).
MIGRATE = {
    "extensions/safety-gate.ts": "extensions/safety-gate.ts",
    "extensions/budget-guard.ts": "extensions/budget-guard.ts",
    "extensions/preset.ts": "extensions/preset.ts",
    "prompts/init.md": "prompts/init.md",
    "prompts/plan.md": "prompts/plan.md",
    "prompts/review.md": "prompts/review.md",
    "prompts/commit.md": "prompts/commit.md",
    "prompts/explain.md": "prompts/explain.md",
    "skills/debug/SKILL.md": "skills/debug/SKILL.md",
    "skills/refactor/SKILL.md": "skills/refactor/SKILL.md",
    "presets.json": "config/presets.json",
}
PLACE = {"AGENTS.md": "config/AGENTS.md"}      # placed with a hash record; never overwritten when the user edited it
SETTINGS_SRC = "config/settings.json"          # the keys pinew owns in ~/.pi/agent/settings.json
# optional launcher scripts (`install --launchers`): name -> preset. `pr` (coreutils) and `pv` (pipe viewer) are deliberately not used;
# a name that already resolves to some other command is skipped, never shadowed.
LAUNCHERS = {"pq": "quick", "pe": "explore", "pd": "deep", "prv": "review"}
STATE_DIR = ".pinew"
CARRY = ("bench/arena/configs", "bench/arena/runs")   # local data that lives inside the repo folder and must survive a folder swap
TMP_PREFIX = ".pinewtmp-"
MANIFEST = "MANIFEST.json"
UNDONE = "UNDONE"
COMPACT_FILE = "compact.json"       # what `compact-at` wrote (kept next to the install state, outside its transactions)
COMPACT_MIN = 100_000                # below this the prompt right after a compaction (about 45k) is too close to the trigger: it would compact again and again
PI_RESERVE = 16384                   # pi's own default for compaction.reserveTokens (it compacts at contextWindow - reserve)


class Stop(Exception):
    """A failure that has already been explained; printed without a traceback, exit code 2."""


def say(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------------------------------------ platform (Linux / WSL / macOS and native Windows)
WINDOWS = os.name == "nt"
# text from git and pi is UTF-8; without this, Windows would decode it with the system code page (cp950 / cp936)
UTF8 = {"encoding": "utf-8", "errors": "replace"}


def py_cmd():
    """How the user runs Python, for the lines this tool prints for him to paste."""
    if not WINDOWS:
        return "python3"
    return "py" if shutil.which("py") else "python"


def cmdline(argv):
    """argv as one line the user can paste into his shell (PowerShell / cmd on Windows, sh elsewhere)."""
    return subprocess.list2cmdline(argv) if WINDOWS else " ".join(shlex.quote(a) for a in argv)


def self_cmd(*rest):
    return cmdline([py_cmd(), str(SELF)] + list(rest))


def same_path(a, b):
    """Windows paths are case-insensitive; elsewhere normcase is the identity."""
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


def run_again(argv, env=None):
    """Continue in another Python (the new tools/pinew.py). POSIX replaces this process; Windows cannot (os.exec* starts a second
    process and hands the prompt back at once), so it waits for that process and passes on its exit code."""
    sys.stdout.flush()
    if WINDOWS:
        sys.exit(subprocess.call(argv, env=env))
    os.execve(argv[0], argv, dict(os.environ) if env is None else env)


def rmtree_force(path):
    """shutil.rmtree that also removes read-only files (git marks its objects read-only; Windows refuses to delete those)."""
    def retry(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass
    shutil.rmtree(str(path), **({"onexc": retry} if sys.version_info >= (3, 12) else {"onerror": retry}))


def restore_line(repo, status_out):
    """The one line that puts a modified clone back to the version it is on. The user does not type git, so the exact line is
    printed (never just "commit or stash"). Names the files when there are few and they are plain; otherwise the whole tree."""
    paths = []
    for ln in status_out.splitlines():
        m = re.match(r"^\s*[A-Z?]{1,2}\s+(.+)$", ln)         # git() strips its output: the first line may have lost its leading space
        if m:
            paths.append(m.group(1))
    plain = 0 < len(paths) <= 8 and all(not p.startswith('"') and " -> " not in p for p in paths)
    argv = ["git", "-C", str(repo), "checkout", "HEAD", "--"] + (paths if plain else ["."])
    return cmdline(argv)


def dirty_clone_stop(repo, status_out):
    """update never discards anything by itself: it stops, names the files, and prints the line he can paste if he does not want them."""
    lines = [ln for ln in status_out.splitlines() if ln.strip()]
    return Stop("the repo has uncommitted changes to tracked files, so update leaves it alone (nothing was changed):\n" + "\n".join(lines) + "\n"
                "结论：%s 里有 %d 个文件被改过（就是上面这几行），update 先停下了，什么都没动。\n"
                "  这些改动你不想留（比如在这个文件夹里开着能写文件的 pi、让它改过东西）：运行下面这一行，把它们还原成现在这个版本的样子，再重跑 update：\n"
                "    %s\n"
                "  想留着它们：先别运行，告诉我。" % (repo, len(lines), restore_line(repo, status_out)))


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha_file(p):
    with open(str(p), "rb") as f:
        return sha_bytes(f.read())


def write_atomic(path, data, like=None):
    path = str(path)
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if like and os.path.exists(str(like)):
            shutil.copymode(str(like), tmp)
        else:
            os.chmod(tmp, 0o644)
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if not WINDOWS or attempt == 9:      # Windows refuses while another program (pi, an editor) has the file open
                    raise
                time.sleep(0.2)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def copy_atomic(src, dst):
    with open(str(src), "rb") as f:
        data = f.read()
    write_atomic(dst, data, like=src)
    try:
        shutil.copystat(str(src), str(dst))
    except OSError:
        pass


def parse_json_file(path, what="file"):
    """Strict JSON like pi itself (only a BOM is tolerated); an empty file counts as {}."""
    with open(str(path), "rb") as f:
        text = f.read().decode("utf-8-sig")
    if not text.strip():
        return {}
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise Stop("%s is not valid JSON (%s): %s. pi cannot read it either; fix it first." % (what, e, path))
    if not isinstance(obj, dict):
        raise Stop("%s does not contain a JSON object: %s" % (what, path))
    return obj


def launcher_file(name, windows=None):
    """The file a launcher is written to: `pq`, or `pq.cmd` on Windows (cmd and PowerShell find it on PATH by the bare name)."""
    return name + ".cmd" if (WINDOWS if windows is None else windows) else name


def windows_pi_call(bin_dir, pi):
    """How a .cmd launcher names pi. Next to itself when it can (cmd.exe otherwise looks in the current folder first, so a project
    that holds a pi.cmd would be run instead); else by full path, written with %USERPROFILE% and friends so that a non-ASCII user
    name never has to be stored in the file."""
    if not pi:
        return "pi"
    pi = os.path.abspath(pi)
    base, ext = os.path.splitext(os.path.basename(pi))
    if bin_dir and same_path(os.path.dirname(pi), os.path.abspath(str(bin_dir))):
        return '"%~dp0' + base + ext.lower() + '"'
    for var in ("LOCALAPPDATA", "APPDATA", "USERPROFILE"):
        root = os.environ.get(var)
        if root and os.path.normcase(pi).startswith(os.path.normcase(root.rstrip("\\/")) + os.sep):
            return '"%' + var + "%" + pi[len(root.rstrip("\\/")):].replace("%", "%%") + '"'
    return '"' + pi.replace("%", "%%") + '"'


def launcher_bytes(tier, bin_dir=None, pi=None, windows=None):
    note = "pinew launcher (installed by pinew.py install --launchers; `pinew.py undo` removes it): pi with the '%s' preset." % tier
    if not (WINDOWS if windows is None else windows):
        return ('#!/bin/sh\n# %s\nexec pi --preset %s "$@"\n' % (note, tier)).encode("utf-8")
    # no `call`: cmd hands over to pi.cmd, so pi's exit code is this script's and Ctrl+C asks no extra question
    text = "@rem %s\r\n@%s --preset %s %%*\r\n" % (note, windows_pi_call(bin_dir, pi), tier)
    try:
        return text.encode("ascii")
    except UnicodeEncodeError:
        try:
            return text.encode("oem")                 # the code page cmd.exe reads batch files with
        except (LookupError, UnicodeEncodeError):
            return text.encode("utf-8")


def settings_bytes(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


# ------------------------------------------------------------------------------------------------ context / repo info
class Ctx:
    def __init__(self, repo, agent, reg_path=None):
        self.repo = Path(os.path.realpath(str(repo)))               # where the files are read from
        self.reg = Path(os.path.realpath(str(reg_path or repo)))    # the folder pi loads (differs only in `update --from --dry-run`)
        self.agent = Path(os.path.abspath(os.path.expanduser(str(agent))))
        self.state_dir = self.agent / STATE_DIR
        self.state_file = self.state_dir / "state.json"
        self.settings = self.agent / "settings.json"
        self.pi = find_pi()
        self.bin_dir = Path(os.environ.get("PINEW_BIN_DIR") or default_bin_dir(self.pi)).expanduser()

    def launcher(self, tier):
        return launcher_bytes(tier, self.bin_dir, self.pi)


def default_bin_dir(pi, windows=None):
    """Where launchers go. POSIX: ~/.local/bin. Windows has no such folder on PATH, but the folder pi itself is in is on PATH."""
    if (WINDOWS if windows is None else windows) and pi:
        return os.path.dirname(os.path.abspath(pi))
    return os.path.join("~", ".local", "bin")


def resolve_agent(args):
    raw = getattr(args, "dest", None) or os.environ.get("PI_CODING_AGENT_DIR") or os.path.join("~", ".pi", "agent")
    return os.path.abspath(os.path.expanduser(raw))


def git(root, *a, timeout=30):
    try:
        r = subprocess.run(["git", "-C", str(root)] + list(a), capture_output=True, text=True, timeout=timeout, **UTF8)
        return r.returncode, (r.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def fetch_releases(repo):
    """`git fetch` for `update`, saying first that it may take a while. None when it worked, otherwise why it did not (one line).

    The wait used to be silent, and a failure was followed by the usual "nothing to change" ending, as if the check had been made."""
    try:
        limit = float(os.environ.get("PINEW_FETCH_TIMEOUT") or 60)           # the env var is for the tests and very slow links
    except ValueError:
        limit = 60.0
    say("正在连接 GitHub 查有没有新版本（最多等 %g 秒；不想等可以按 Ctrl+C）…" % limit)
    try:
        r = subprocess.run(["git", "-C", str(repo), "fetch", "--tags", "--quiet"], capture_output=True, text=True, timeout=limit,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT="0"), **UTF8)   # never stop to ask for a password
    except subprocess.TimeoutExpired:
        return "%g 秒没有回应" % limit
    except OSError as e:
        return str(e)
    if r.returncode == 0:
        return None
    lines = [ln.strip() for ln in (r.stderr or "").splitlines() if ln.strip()]
    why = next((ln for ln in lines if ln.startswith(("fatal:", "error:"))), lines[0] if lines else "git exit %d" % r.returncode)
    return re.sub(r"//[^/@\s]+@", "//***@", why)                              # an address can carry a password or token


def package_json(root):
    p = Path(root) / "package.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def is_pinew_repo(root):
    return package_json(root).get("name") == "pinew"


def release_markers(root):
    """Versions = tags `vX.Y.Z` plus commits whose title starts with `Release vX.Y.Z` (the GitHub proxy of a cloud
    session refuses tag pushes, HANDOFF 5.17). Returns [(version tuple, 'X.Y.Z', commit sha)] oldest -> newest."""
    seen = {}
    rc, out = git(root, "log", "--all", "--format=%H%x09%s", "--grep=^Release v")
    for line in out.splitlines() if rc == 0 else []:
        m = re.match(r"([0-9a-f]{40})\tRelease v(\d+\.\d+\.\d+)\b", line)
        if m:
            seen[m.group(2)] = m.group(1)
    rc, out = git(root, "tag", "-l", "v*")
    for t in out.splitlines() if rc == 0 else []:
        m = re.match(r"v(\d+\.\d+\.\d+)$", t.strip())
        if m:
            rc2, sha = git(root, "rev-list", "-n", "1", t.strip())
            if rc2 == 0 and sha:
                seen.setdefault(m.group(1), sha)
    return sorted((tuple(int(x) for x in v.split(".")), v, sha) for v, sha in seen.items())


def describe_repo(root):
    info = {"path": str(root), "version": package_json(root).get("version"), "commit": None, "dirty": None, "markers": []}
    if (Path(root) / ".git").exists():
        rc, sha = git(root, "rev-parse", "--short", "HEAD")
        info["commit"] = sha if rc == 0 else None
        rc, out = git(root, "status", "--porcelain", "--untracked-files=no")      # tracked files only: the arena leaves untracked output in the repo
        info["dirty"] = bool(out.strip()) if rc == 0 else None
        info["markers"] = [m[1] for m in release_markers(root)]
    return info


def baseline_hashes(root):
    out = {}
    p = Path(root) / BASELINE
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            h, _, rel = line.partition("  ")
            rel = rel.strip()
            rel = rel[2:] if rel.startswith("./") else rel
            if h.strip() and rel:
                out[rel] = h.strip()
    return out


BASELINE_WHERE = {"AGENTS.md": "config/AGENTS.md", "settings.json": "config/settings.json", "presets.json": "config/presets.json",
                  "install.sh": "tools/legacy/install.sh", "README.md": "docs/baseline/v1-README.md"}


def baseline_report(root):
    """Which baseline files differ from v1.0.0, and which of those are declared in docs/baseline/intentional-changes.txt."""
    root = Path(root)
    declared = set()
    ic = root / "docs" / "baseline" / "intentional-changes.txt"
    if ic.is_file():
        for line in ic.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                declared.add(line.split()[0])
    changed, undeclared, missing = [], [], []
    for rel, want in baseline_hashes(root).items():
        p = root / BASELINE_WHERE.get(rel, rel)
        if not p.is_file():
            if rel in declared:
                changed.append(rel)                       # removed on purpose (declared)
            else:
                missing.append(rel)
        elif sha_file(p) != want:
            changed.append(rel)
            if rel not in declared:
                undeclared.append(rel)
    return {"changed": changed, "undeclared": undeclared, "missing": missing}


# ------------------------------------------------------------------------------------------------ settings / state
def package_entries(settings, agent):
    """[(raw entry, resolved local path or None)] for settings.json "packages" (strings or {"source": ...} objects)."""
    out = []
    for e in settings.get("packages") or []:
        src = e if isinstance(e, str) else (e.get("source") if isinstance(e, dict) else None)
        resolved = None
        if isinstance(src, str) and not re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", src):     # `npm:`, `git:` ...; `D:\\...` is a folder
            resolved = os.path.realpath(os.path.normpath(os.path.join(str(agent), os.path.expanduser(src))))   # lexical first, like Node
        out.append((e, resolved))
    return out


def load_state(ctx):
    if ctx.state_file.is_file():
        try:
            return json.loads(ctx.state_file.read_text(encoding="utf-8"))
        except ValueError:
            return {}
    return {}


def save_state(ctx, st):
    if st:
        write_atomic(ctx.state_file, settings_bytes(st))
    elif ctx.state_file.exists():
        ctx.state_file.unlink()


def transactions(ctx):
    root = ctx.state_dir / "tx"
    out = []
    if root.is_dir():
        for n in sorted(os.listdir(str(root))):
            m = root / n / MANIFEST
            if m.is_file():
                try:
                    man = json.loads(m.read_text(encoding="utf-8"))
                except ValueError:
                    continue
                out.append({"name": n, "dir": root / n, "man": man, "undone": (root / n / UNDONE).exists()})
    return out


# ------------------------------------------------------------------------------------------------ classification
def classify_copies(ctx, base):
    out = []
    for arel, rrel in MIGRATE.items():
        p = ctx.agent / arel
        if not (p.exists() or p.is_symlink()):
            continue
        rf = ctx.repo / rrel
        repo_sha = sha_file(rf) if rf.is_file() else None
        item = {"rel": arel, "repo_rel": rrel}
        if p.is_symlink():
            item["link"] = os.readlink(str(p))
            item["kind"] = "link-to-repo" if repo_sha and os.path.realpath(str(p)) == os.path.realpath(str(rf)) else "link-other"
        elif p.is_dir():
            item["kind"] = "dir"
        else:
            h = sha_file(p)
            item["sha"] = h
            item["kind"] = "v1-copy" if h == base.get(arel) else ("repo-copy" if h == repo_sha else "modified")
        out.append(item)
    return out


def classify_placed(ctx, st, base):
    res = {}
    for arel, rrel in PLACE.items():
        src, dst = ctx.repo / rrel, ctx.agent / arel
        want = sha_file(src)
        rec = (st.get("placed") or {}).get(arel)
        if dst.is_symlink() or dst.is_dir():
            res[arel] = {"state": "user-owned", "want": want}
        elif not dst.exists():
            res[arel] = {"state": "missing" if rec else "unplaced", "want": want}
        else:
            cur = sha_file(dst)
            if cur == want:
                s = "same"
            elif rec and cur == rec.get("sha"):
                s = "repo-newer"
            elif not rec and cur == base.get(arel):
                s = "repo-newer"            # an untouched copy of the measured v1 while the repo has moved on
            else:
                s = "user-edited" if rec else "user-owned"
            res[arel] = {"state": s, "cur": cur, "want": want, "rec": rec.get("sha") if rec else None}
    return res


def classify_settings(ctx, st):
    want = parse_json_file(ctx.repo / SETTINGS_SRC, "config/settings.json")
    cur = parse_json_file(ctx.settings, "settings.json") if ctx.settings.is_file() else {}
    rec = st.get("settings") or {}
    res = {}
    for k, v in want.items():
        if k not in cur:
            if k == "showCacheMissNotices" and isinstance(cur.get("notices"), dict):
                res[k] = {"state": "migrated", "want": v}      # pi >= 1.6.1 replaced this key by notices.* (it migrates an old value itself)
                continue
            res[k] = {"state": "unset", "want": v}
        elif cur[k] == v:
            res[k] = {"state": "same", "want": v, "cur": cur[k]}
        elif k in rec and cur[k] == rec[k]:
            res[k] = {"state": "repo-newer", "want": v, "cur": cur[k]}
        else:
            res[k] = {"state": "user-set", "want": v, "cur": cur[k]}
    return cur, res


def package_entry(reg, agent):
    """What goes into settings.json "packages": relative to the agent dir, except across Windows drives (there is no relative path)."""
    try:
        return os.path.relpath(str(reg), str(agent))
    except ValueError:
        return str(reg)


def classify_registration(ctx, cur_settings):
    here, others = [], []
    for raw, resolved in package_entries(cur_settings, ctx.agent):
        if resolved is None:
            continue
        if same_path(resolved, ctx.reg):
            here.append(raw)
        elif is_pinew_repo(resolved):
            others.append(resolved)
    return here, others


# ------------------------------------------------------------------------------------------------ plan
def make_plan(ctx, create=False, launchers=False):
    """Read-only. Returns {"ops", "notes", "problems", "state_after", ...}; nothing is written."""
    plan = {"ops": [], "notes": [], "problems": [], "info": []}
    if not is_pinew_repo(ctx.repo):
        plan["problems"].append("%s is not a pinew repository (package.json name must be 'pinew')" % ctx.repo)
        return plan
    if ctx.agent.exists() and not ctx.agent.is_dir():
        plan["problems"].append("%s exists but is not a directory" % ctx.agent)
        return plan
    if not ctx.agent.exists() and not create:
        plan["problems"].append("pi's config directory %s does not exist. If pi keeps its config somewhere else set "
                                "PI_CODING_AGENT_DIR or use --dest; on a brand-new machine add --create." % ctx.agent)
        return plan
    if ctx.agent.exists() and not os.access(str(ctx.agent), os.W_OK):
        plan["problems"].append("no permission to write %s" % ctx.agent)
    try:
        if os.path.commonpath([str(ctx.agent), str(ctx.repo)]) in (str(ctx.agent), str(ctx.repo)):
            plan["problems"].append("the repo and the agent dir must not contain each other (%s, %s)" % (ctx.repo, ctx.agent))
    except ValueError:
        pass
    if str(ctx.repo).startswith("/mnt/"):
        plan["notes"].append("the repo is on a Windows drive (%s): pi loads it slowly from there; ~/pinew is better" % ctx.repo)
    if ctx.settings.is_symlink():
        plan["problems"].append("%s is a symlink; pinew does not touch links, handle it first" % ctx.settings)
    if plan["problems"]:
        return plan
    st = load_state(ctx)
    base = baseline_hashes(ctx.repo)
    cur_settings, sclass = classify_settings(ctx, st)      # stops here if settings.json is not valid JSON

    # 1. copied v1 files that would load twice / shadow the package
    for it in classify_copies(ctx, base):
        k, rel = it["kind"], it["rel"]
        if k in ("v1-copy", "repo-copy"):
            plan["ops"].append({"op": "remove", "rel": rel, "sha": it["sha"], "why": k})
        elif k == "link-to-repo":
            plan["ops"].append({"op": "remove", "rel": rel, "sha": None, "why": k, "link": it["link"]})
        elif k == "modified":
            if rel == "presets.json":
                plan["notes"].append("your presets.json differs from the shipped one: kept as your override layer (it hides "
                                     "same-named presets of the package; delete it by hand to use the shipped ones)")
            else:
                plan["ops"].append({"op": "remove", "rel": rel, "sha": it["sha"], "why": "modified"})
                plan["notes"].append("%s differs from the v1 pack: it is moved into the backup (undo restores it) because "
                                     "a copy %s" % (rel, "makes pi refuse to start" if rel.startswith("extensions/") else "hides the package's own file"))
        elif k == "link-other":
            msg = "%s is a symlink to %s" % (rel, it["link"])
            if rel.startswith("extensions/"):
                plan["problems"].append(msg + ": pi would load that extension twice. Move the link away first.")
            else:
                plan["notes"].append(msg + ": left alone (it hides the package's file of the same name)")
        else:
            plan["problems"].append("%s is a directory, expected a file" % rel)

    # 2. AGENTS.md
    placed = classify_placed(ctx, st, base)
    for arel, c in placed.items():
        s = c["state"]
        if s == "unplaced":
            plan["ops"].append({"op": "place", "rel": arel, "src": PLACE[arel], "sha": c["want"], "mode": "add"})
        elif s == "repo-newer":
            plan["ops"].append({"op": "place", "rel": arel, "src": PLACE[arel], "sha": c["want"], "mode": "replace", "old_sha": c["cur"]})
        elif s == "same":
            if not c.get("rec") or c["rec"] != c["cur"]:
                plan["ops"].append({"op": "adopt", "rel": arel, "sha": c["cur"]})
        elif s == "user-owned":
            plan["notes"].append("you have your own %s: left untouched (pinew's 8 rules are in %s if you want to merge them)" % (arel, PLACE[arel]))
        elif s == "user-edited":
            plan["notes"].append("you edited %s after pinew placed it: left untouched (the repo's version is in %s)" % (arel, PLACE[arel]))
        elif s == "missing":
            plan["notes"].append("%s was placed earlier but is gone: not recreated (delete .pinew/state.json's entry or copy %s back by hand)" % (arel, PLACE[arel]))

    # 3. settings.json: owned keys + package registration, one atomic write
    here, others = classify_registration(ctx, cur_settings)
    for o in others:
        plan["problems"].append("another pinew checkout is registered in settings.json: %s (two copies would load; "
                                "`pi remove` it first)" % o)
    keys, adopt = {}, {}
    for k, c in sclass.items():
        if c["state"] in ("unset", "repo-newer"):
            keys[k] = {"had": c["state"] == "repo-newer", "old": c.get("cur"), "new": c["want"]}
        elif c["state"] == "same":
            if (st.get("settings") or {}).get(k) != c["want"]:
                adopt[k] = c["want"]
        elif c["state"] == "migrated":
            pass
        else:
            plan["notes"].append("settings.json %s = %s (pinew suggests %s): left as you have it" % (k, json.dumps(c["cur"]), json.dumps(c["want"])))
    register = not here
    if len(here) > 1:
        plan["notes"].append("pinew is registered %d times in settings.json; remove the extra entries with `pi remove`" % len(here))
    if keys or adopt or register:
        entry = package_entry(ctx.reg, ctx.agent)
        plan["ops"].append({"op": "settings", "keys": keys, "adopt": adopt, "register": register, "entry": entry,
                            "existed": ctx.settings.is_file(), "had_packages": "packages" in cur_settings})
    # 4. optional launcher scripts (kept in sync once they were installed)
    if launchers or st.get("launchers"):
        tiers = parse_json_file(ctx.repo / "config" / "presets.json", "config/presets.json")
        bd = ctx.bin_dir
        if not bd.is_dir():
            plan["notes"].append("launchers skipped: %s does not exist" % bd)
        else:
            for command, tier in LAUNCHERS.items():
                if tier not in tiers:
                    continue
                name = launcher_file(command)                          # the file name, which is also how the record is keyed
                want, dst = sha_bytes(ctx.launcher(tier)), bd / name
                rec = (st.get("launchers") or {}).get(name)
                if dst.is_symlink() or dst.is_dir():
                    plan["notes"].append("launcher %s skipped: %s is a link or folder" % (name, dst))
                elif not dst.exists():
                    other = shutil.which(command)
                    if other:
                        plan["notes"].append("launcher %s skipped: a command of that name already exists (%s)" % (command, other))
                    elif not rec or launchers:
                        plan["ops"].append({"op": "launcher", "name": name, "tier": tier, "path": str(dst), "sha": want, "mode": "add"})
                    else:
                        plan["notes"].append("launcher %s was installed earlier but is gone: not recreated" % name)
                else:
                    cur = sha_file(dst)
                    if cur == want:
                        if rec != want:
                            plan["ops"].append({"op": "adopt_launcher", "name": name, "sha": want})
                    elif rec and cur == rec:
                        plan["ops"].append({"op": "launcher", "name": name, "tier": tier, "path": str(dst), "sha": want, "mode": "replace", "old_sha": cur})
                    else:
                        plan["notes"].append("launcher %s skipped: %s exists and is not pinew's" % (name, dst))
    # state after
    after = json.loads(json.dumps(st))
    after["schema"] = 1
    after["repo"] = str(ctx.repo)
    after["version"] = package_json(ctx.repo).get("version")
    for op in plan["ops"]:
        if op["op"] in ("place", "adopt"):
            after.setdefault("placed", {})[op["rel"]] = {"sha": op["sha"], "adopted": op["op"] == "adopt"}
        elif op["op"] == "settings":
            after.setdefault("settings", {}).update({k: v["new"] for k, v in op["keys"].items()})
            after["settings"].update(op["adopt"])
        elif op["op"] in ("launcher", "adopt_launcher"):
            after.setdefault("launchers", {})[op["name"]] = op["sha"]
    plan["state_after"] = after
    return plan


def zh_plan_summary(plan):
    n_rm = sum(1 for o in plan["ops"] if o["op"] == "remove")
    st = next((o for o in plan["ops"] if o["op"] == "settings"), None)
    parts = []
    if n_rm:
        parts.append("移走 %d 个旧的复制文件（先全部备份，undo 能原样放回）" % n_rm)
    if st and st["register"]:
        parts.append("把 pinew 包登记进 settings.json")
    if st and st["keys"]:
        parts.append("设置 %d 个 settings 键" % len(st["keys"]))
    if any(o["op"] == "place" for o in plan["ops"]):
        parts.append("放置/更新 AGENTS.md")
    n_l = sum(1 for o in plan["ops"] if o["op"] == "launcher")
    if n_l:
        parts.append("写 %d 个启动脚本（%s）" % (n_l, " ".join(os.path.splitext(o["name"])[0] for o in plan["ops"] if o["op"] == "launcher")))
    if not parts:
        parts.append("没有要改的文件，只记账")
    extra = "；另有 %d 条提醒（上面 note: 开头的行）" % len(plan["notes"]) if plan["notes"] else ""
    return "摘要：" + "；".join(parts) + extra + "。不动 models.json、auth.json、sessions/ 和你自己的文件。"


LABELS = {"remove": "move away", "place": "place", "adopt": "record", "settings": "settings"}


def show_plan(ctx, plan, dry):
    say("")
    say("Plan%s:" % ("  (--dry-run: nothing is changed)" if dry else ""))
    for op in plan["ops"]:
        k = op["op"]
        if k == "remove":
            why = {"v1-copy": "an unmodified copy of the measured v1 (the package ships the same file)",
                   "repo-copy": "a copy of the package's own file", "modified": "a modified copy",
                   "link-to-repo": "a symlink to the package's file"}[op["why"]]
            say("  %-9s %s  -> backup   [%s]" % (LABELS[k], op["rel"], why))
        elif k == "place":
            say("  %-9s %s  (%s)" % (LABELS[k], op["rel"], "new file" if op["mode"] == "add" else "replace the older pinew version; old one is backed up"))
        elif k == "adopt":
            say("  %-9s %s is already identical to the repo's; remembered as pinew's" % (LABELS[k], op["rel"]))
        elif k == "launcher":
            say("  %-9s %s  ->  pi --preset %s" % ("launcher", op["path"], op["tier"]))
        elif k == "adopt_launcher":
            say("  %-9s launcher %s is already pinew's; remembered" % ("record", op["name"]))
        elif k == "settings":
            parts = []
            if op["register"]:
                parts.append("register package %s" % op["entry"])
            parts += ["%s: %s%s" % (key, json.dumps(v["new"]), " (was %s)" % json.dumps(v["old"]) if v["had"] else "") for key, v in op["keys"].items()]
            parts += ["%s already %s" % (key, json.dumps(v)) for key, v in op["adopt"].items()]
            say("  %-9s settings.json: %s" % (LABELS[k], "; ".join(parts)))
    if not plan["ops"]:
        say("  (nothing to do)")
    say("  untouched: models.json, auth.json, sessions/, and every file that is not listed above (your own extensions, prompts, skills)")
    for n in plan["notes"]:
        say("note: " + n)


# ------------------------------------------------------------------------------------------------ apply / verify
def new_tx(ctx):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    d = ctx.state_dir / "tx" / stamp
    k = 1
    while d.exists():
        k += 1
        d = ctx.state_dir / "tx" / ("%s-%d" % (stamp, k))
    (d / "files").mkdir(parents=True)
    return d


def sweep_leftovers(ctx):
    """Delete temp files left by a killed run (only our own prefix, only files)."""
    n = 0
    for d in {ctx.agent, ctx.agent / "extensions", ctx.agent / "prompts", ctx.state_dir} | {(ctx.agent / r).parent for r in MIGRATE}:
        if d.is_dir():
            for name in os.listdir(str(d)):
                p = d / name
                if name.startswith(TMP_PREFIX) and p.is_file() and not p.is_symlink():
                    try:
                        p.unlink()
                        n += 1
                    except OSError:
                        pass
    return n


def apply_plan(ctx, plan):
    ctx.agent.mkdir(parents=True, exist_ok=True)
    sweep_leftovers(ctx)
    tx = new_tx(ctx)
    man_path = tx / MANIFEST
    man = {"schema": 1, "state": "in-progress", "time": tx.name, "pinew": package_json(ctx.repo).get("version"),
           "repo": str(ctx.repo), "agent": str(ctx.agent), "ops": [dict(op, done=False) for op in plan["ops"]],
           "state_before": load_state(ctx), "state_after": plan["state_after"], "settings_sha_after": None}

    def save():
        write_atomic(man_path, (json.dumps(man, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))

    save()                                                                     # journal first: any kill point can be undone
    kill_after = int(os.environ.get("PINEW_TEST_KILL_AFTER", "0") or 0)        # test hook: simulate kill -9 after N ops
    for i, op in enumerate(man["ops"], 1):
        k = op["op"]
        if k == "remove":
            p = ctx.agent / op["rel"]
            if op.get("link"):
                p.unlink()
            else:
                copy_atomic(p, tx / "files" / op["rel"])
                if sha_file(tx / "files" / op["rel"]) != op["sha"]:
                    raise Stop("backup of %s does not match; nothing was deleted" % op["rel"])
                p.unlink()
                if op["rel"].startswith("skills/"):
                    try:
                        p.parent.rmdir()                                       # only succeeds when empty
                    except OSError:
                        pass
        elif k == "place":
            dst = ctx.agent / op["rel"]
            if op["mode"] == "replace":
                copy_atomic(dst, tx / "files" / op["rel"])
            write_atomic(dst, (ctx.repo / op["src"]).read_bytes(), like=dst)
        elif k == "launcher":
            dst = Path(op["path"])
            if op["mode"] == "replace":
                copy_atomic(dst, tx / "files" / ("launcher-" + op["name"]))
            write_atomic(dst, ctx.launcher(op["tier"]))
            os.chmod(str(dst), 0o755)
        elif k == "settings":
            if op["existed"]:
                copy_atomic(ctx.settings, tx / "files" / "settings.json")
            obj = parse_json_file(ctx.settings, "settings.json") if op["existed"] else {}
            for key, v in op["keys"].items():
                obj[key] = v["new"]
            if op["register"]:
                obj.setdefault("packages", [])
                obj["packages"] = list(obj["packages"]) + [op["entry"]]
            if op["keys"] or op["register"]:
                data = settings_bytes(obj)
                man["settings_sha_after"] = sha_bytes(data)                    # journal the hash first, then write
                save()
                write_atomic(ctx.settings, data, like=ctx.settings)
        op["done"] = True
        save()
        if kill_after and i >= kill_after:
            os._exit(137)
    save_state(ctx, plan["state_after"])
    man["state"] = "installed"
    save()
    return tx, verify_plan(ctx, plan)


def verify_plan(ctx, plan):
    bad = []
    for op in plan["ops"]:
        k = op["op"]
        if k == "remove" and (ctx.agent / op["rel"]).exists():
            bad.append("%s is still there" % op["rel"])
        elif k in ("place", "adopt"):
            p = ctx.agent / op["rel"]
            if not p.is_file() or sha_file(p) != op["sha"]:
                bad.append("%s does not read back as expected" % op["rel"])
        elif k == "launcher":
            p = Path(op["path"])
            if not p.is_file() or sha_file(p) != op["sha"] or not os.access(str(p), os.X_OK):
                bad.append("launcher %s does not read back as expected" % op["name"])
        elif k == "settings":
            try:
                obj = parse_json_file(ctx.settings, "settings.json")
            except Stop as e:
                bad.append(str(e))
                continue
            for key, v in op["keys"].items():
                if obj.get(key) != v["new"]:
                    bad.append("settings.json %s is wrong" % key)
            if op["register"] and not classify_registration(ctx, obj)[0]:
                bad.append("the package is not registered in settings.json")
    return bad


# ------------------------------------------------------------------------------------------------ undo
def restore_file(backup, target):
    write_atomic(target, Path(backup).read_bytes(), like=backup)
    try:
        st = os.stat(str(backup))
        os.utime(str(target), ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        pass


def undo_tx(ctx, tx, dry):
    man, d = tx["man"], tx["dir"]
    say("Undo %s (%s, pinew %s)%s" % (tx["name"], man.get("state"), man.get("pinew"), "  (--dry-run)" if dry else ""))
    for op in reversed(man["ops"]):
        k, rel = op["op"], op.get("rel")
        if k == "remove":
            target, bk = ctx.agent / rel, d / "files" / rel
            if op.get("link"):
                if not (target.exists() or target.is_symlink()):
                    say("  restore link  %s" % rel)
                    if not dry:
                        os.makedirs(str(target.parent), exist_ok=True)
                        os.symlink(op["link"], str(target))
            elif bk.is_file():
                if not target.exists():
                    say("  restore       %s" % rel)
                    if not dry:
                        restore_file(bk, target)
                elif sha_file(target) != op["sha"]:
                    say("  keep          %s: a different file is there now; your backup stays at %s" % (rel, bk))
        elif k == "place":
            target, bk = ctx.agent / rel, d / "files" / rel
            if target.is_file() and sha_file(target) == op["sha"]:
                if op["mode"] == "replace" and bk.is_file():
                    say("  restore       %s (the version before pinew replaced it)" % rel)
                    if not dry:
                        restore_file(bk, target)
                elif op["mode"] == "add":
                    say("  remove        %s (placed by pinew)" % rel)
                    if not dry:
                        target.unlink()
            elif target.exists():
                say("  keep          %s: you changed it after pinew placed it" % rel)
        elif k == "launcher":
            target = Path(op["path"])
            if target.is_file() and sha_file(target) == op["sha"]:
                bk = d / "files" / ("launcher-" + op["name"])
                if op["mode"] == "replace" and bk.is_file():
                    say("  restore       launcher %s" % op["name"])
                    if not dry:
                        restore_file(bk, target)
                elif op["mode"] == "add":
                    say("  remove        launcher %s" % op["name"])
                    if not dry:
                        target.unlink()
            elif target.exists():
                say("  keep          launcher %s: you changed it after pinew wrote it" % op["name"])
        elif k == "settings" and (op["keys"] or op["register"]):
            undo_settings(ctx, man, op, d, dry)
    if not dry:
        save_state(ctx, man.get("state_before") or {})
        write_atomic(d / UNDONE, b"undone " + time.strftime("%Y%m%d-%H%M%S").encode() + b"\n")
    say("  done." if not dry else "  (nothing changed)")


def undo_settings(ctx, man, op, d, dry):
    bk = d / "files" / "settings.json"
    cur_sha = sha_file(ctx.settings) if ctx.settings.is_file() else None
    if man.get("settings_sha_after") and cur_sha == man["settings_sha_after"]:
        if op["existed"] and bk.is_file():
            say("  restore       settings.json (byte for byte)")
            if not dry:
                restore_file(bk, ctx.settings)
        elif not op["existed"]:
            say("  remove        settings.json (created by pinew)")
            if not dry:
                ctx.settings.unlink()
        return
    if cur_sha is None:
        return
    obj = parse_json_file(ctx.settings, "settings.json")
    changed = []
    for key, v in op["keys"].items():
        if obj.get(key) == v["new"]:
            if v["had"]:
                obj[key] = v["old"]
            else:
                obj.pop(key, None)
            changed.append(key)
    if op["register"]:
        keep = [e for e in obj.get("packages") or [] if not same_path(package_entries({"packages": [e]}, ctx.agent)[0][1], ctx.reg)]
        if len(keep) != len(obj.get("packages") or []):
            changed.append("packages entry")
            if keep or op["had_packages"]:
                obj["packages"] = keep
            else:
                obj.pop("packages", None)
    if changed:
        say("  settings.json: reverted %s (the file changed since the install, so only those parts)" % ", ".join(changed))
        if not dry:
            write_atomic(ctx.settings, settings_bytes(obj), like=ctx.settings)


# ------------------------------------------------------------------------------------------------ pi helpers
def find_pi():
    if WINDOWS:                                   # npm also puts an extensionless sh script named `pi` next to pi.cmd
        found = shutil.which("pi.cmd") or shutil.which("pi.exe")
        if found:
            return found
    return shutil.which("pi") or os.environ.get("PI_BIN") or None


def pi_env(ctx):
    env = dict(os.environ)
    env["PI_CODING_AGENT_DIR"] = str(ctx.agent)
    env["PI_OFFLINE"] = "1"
    return env


def pi_version(pi, ctx=None):
    if not pi:
        return None
    try:
        r = subprocess.run([pi, "--version"], capture_output=True, text=True, timeout=30, env=pi_env(ctx) if ctx else None,
                           stdin=subprocess.DEVNULL, **UTF8)
        m = re.findall(r"\d+\.\d+\.\d+", (r.stdout or "") + (r.stderr or ""))
        return m[-1] if m else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def stop_rpc(p):
    """End a `pi --mode rpc` child. It exits when its input closes; on Windows that matters, because `pi` is pi.cmd and killing
    the cmd.exe around it would leave node running (and still holding the pipes and the temp folder)."""
    try:
        p.stdin.close()
    except OSError:
        pass
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.kill()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


def rpc_commands(pi, ctx, timeout=60):
    """`pi --mode rpc` + one get_commands request: free, no model request. Returns the command list or raises Stop."""
    cwd = tempfile.mkdtemp(prefix="pinew-doctor-")
    try:
        p = subprocess.Popen([pi, "--mode", "rpc", "--no-session", "--no-mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, cwd=cwd, env=pi_env(ctx), **UTF8)
        p.stdin.write(json.dumps({"id": "c1", "type": "get_commands"}) + "\n")
        p.stdin.flush()
        deadline = time.time() + timeout
        out = None
        while time.time() < deadline:
            line = p.stdout.readline()
            if not line:
                break
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "response" and ev.get("command") == "get_commands":
                out = ev
                break
        stop_rpc(p)
        if out is None:
            raise Stop("pi gave no get_commands answer. pi said: %s" % (p.stderr.read()[-800:].strip() or "(nothing)"))
        return out["data"]["commands"]
    finally:
        shutil.rmtree(cwd, ignore_errors=True)


def doctor(ctx):
    """Read-only checks that need no model: pi list shows the package once; every command pi loads comes from the package."""
    pi = find_pi()
    problems = []
    if not pi:
        raise Stop("pi was not found on PATH")
    say("pi        : %s (%s)" % (pi_version(pi, ctx) or "?", pi))
    r = subprocess.run([pi, "list"], capture_output=True, text=True, timeout=60, env=pi_env(ctx), stdin=subprocess.DEVNULL, **UTF8)
    n = sum(1 for line in (r.stdout or "").splitlines() if os.path.isabs(line.strip()) and same_path(os.path.realpath(line.strip()), ctx.reg))
    say("pi list   : pinew registered %d time(s) (expected 1)" % n)
    if n != 1:
        problems.append("`pi list` shows the package %d times" % n)
    try:
        cmds = rpc_commands(pi, ctx)
    except Stop as e:
        say("startup   : FAILED. %s" % e)
        say("            if this says a flag conflicts, an old copy of v1 is still in %s/extensions: run `install`." % ctx.agent)
        return ["pi did not start"] + problems
    want = {}
    for f in sorted(list((ctx.repo / "extensions").glob("*.ts")) + list((ctx.repo / "extensions").glob("*/index.ts"))):
        for name in re.findall(r'registerCommand\(\s*"([^"]+)"', f.read_text(encoding="utf-8")):
            want[name] = "extensions/" + f.name
    for f in sorted((ctx.repo / "prompts").glob("*.md")):
        want[f.stem] = "prompts/" + f.name
    for f in sorted((ctx.repo / "skills").glob("*/SKILL.md")):
        want["skill:" + f.parent.name] = "skills/%s/SKILL.md" % f.parent.name
    by = {}
    for c in cmds:
        by.setdefault(c["name"], []).append(os.path.realpath(str((c.get("sourceInfo") or {}).get("path", ""))))
    for name, rel in want.items():
        paths = by.get(name, [])
        if len(paths) != 1:
            problems.append("/%s is loaded %d times (expected once)" % (name, len(paths)))
        elif not os.path.normcase(paths[0]).startswith(os.path.normcase(str(ctx.repo)) + os.sep):
            problems.append("/%s comes from %s, not from the package (a copy shadows it)" % (name, paths[0]))
    dup = [n for n, p in by.items() if len(p) > 1]
    if dup:
        problems.append("duplicate commands: %s" % ", ".join(sorted(dup)))
    mine = sum(1 for name in want if len(by.get(name, [])) == 1)
    say("commands  : %d of pinew's %d loaded%s" % (mine, len(want), ", plus %d from pi or your own files" % (len(cmds) - mine) if len(cmds) > mine else ""))
    for pr in problems:
        say("PROBLEM   : " + pr)
    return problems


# ------------------------------------------------------------------------------------------------ status
def gather_status(ctx):
    st = load_state(ctx)
    base = baseline_hashes(ctx.repo)
    d = {"repo": describe_repo(ctx.repo), "agent": str(ctx.agent), "agent_exists": ctx.agent.is_dir(), "problems": []}
    pi = find_pi()
    d["pi"] = {"path": pi, "version": pi_version(pi, ctx)}
    try:
        cur_settings, sclass = classify_settings(ctx, st)
        d["settings"] = {k: v["state"] for k, v in sclass.items()}
        here, others = classify_registration(ctx, cur_settings)
        d["registered"] = {"count": len(here), "entries": here, "other_pinew": others}
    except Stop as e:
        d["problems"].append(str(e))
        d["settings"], d["registered"] = {}, {"count": 0, "entries": [], "other_pinew": []}
    d["copies"] = [{"rel": c["rel"], "kind": c["kind"]} for c in classify_copies(ctx, base)]
    d["placed"] = {k: v["state"] for k, v in classify_placed(ctx, st, base).items()}
    d["transactions"] = [{"time": t["name"], "state": t["man"].get("state"), "undone": t["undone"], "pinew": t["man"].get("pinew"),
                          "ops": len(t["man"].get("ops", []))} for t in transactions(ctx)]
    d["installed_version"] = st.get("version")
    d["compact"] = compact_summary(ctx)
    d["launchers"] = {n: ("ok" if (ctx.bin_dir / n).is_file() and sha_file(ctx.bin_dir / n) == h else "changed-or-missing")
                      for n, h in (st.get("launchers") or {}).items()}
    return d


COPY_WORDS = {"v1-copy": "unmodified copy of v1 -> install moves it to the backup", "repo-copy": "copy of the package file -> install moves it away",
              "modified": "modified copy -> install backs it up and removes it", "link-to-repo": "symlink to the package file -> install removes the link",
              "link-other": "symlink elsewhere -> you decide", "dir": "is a directory (unexpected)"}
PLACED_WORDS = {"same": "in sync", "repo-newer": "the repo has a newer version (update/install will sync it)", "user-edited": "you edited it (never overwritten)",
                "user-owned": "your own file (never touched)", "missing": "was placed, now missing", "unplaced": "not placed yet"}
SETTING_WORDS = {"migrated": "pi >= 1.6.1 keeps this as notices.* (fine)", "same": "in sync", "unset": "not set yet", "repo-newer": "the repo suggests a newer value", "user-set": "you set a different value (kept)"}


def print_status(d):
    r = d["repo"]
    say("pinew repo   : %s  v%s%s%s" % (r["path"], r["version"], "  commit %s" % r["commit"] if r["commit"] else "",
                                         "  (uncommitted changes)" if r["dirty"] else ""))
    if r["markers"]:
        say("release marks: %s" % ", ".join("v" + m for m in r["markers"]))
    say("pi           : %s  %s" % (d["pi"]["version"] or "?", d["pi"]["path"] or "(not on PATH)"))
    say("agent dir    : %s%s" % (d["agent"], "" if d["agent_exists"] else "  (MISSING)"))
    say("installed    : %s" % ("v%s" % d["installed_version"] if d["installed_version"] else "no pinew install record"))
    g = d["registered"]
    say("package      : registered %d time(s) in settings.json%s" % (g["count"], "  (expected 1)" if g["count"] != 1 else ""))
    for o in g["other_pinew"]:
        say("  WARNING another pinew checkout is registered: %s" % o)
    say("v1 copies in the agent dir (they load twice / shadow the package):" if d["copies"] else "v1 copies in the agent dir: none")
    for c in d["copies"]:
        say("  %-28s %s" % (c["rel"], COPY_WORDS[c["kind"]]))
    for k, v in d["placed"].items():
        say("placed       : %-14s %s" % (k, PLACED_WORDS[v]))
    for k, v in d["settings"].items():
        say("settings.json: %-24s %s" % (k, SETTING_WORDS[v]))
    if d.get("launchers"):
        say("launchers    : %s" % ", ".join("%s (%s)" % kv for kv in d["launchers"].items()))
    c = d.get("compact") or {}
    if c.get("set_by_pinew"):
        say("compaction   : pinew set the trigger on %d model(s) (%s pinew.py compact-at show)" % (c["set_by_pinew"], py_cmd()))
    elif c.get("late"):
        say("compaction   : pi's default (window - 16,384) on %d model(s) with windows >= 400k; `compact-at 350k` compacts earlier (opt-in, undoable)" % c["late"])
    for t in d["transactions"]:
        say("transaction  : %s  pinew %s  %s%s" % (t["time"], t["pinew"], t["state"], "  (undone)" if t["undone"] else ""))
    for p in d["problems"]:
        say("PROBLEM      : " + p)
    reg, cp = d["registered"]["count"], len(d["copies"])
    if reg == 1 and not cp:
        iv, rv = d["installed_version"], d["repo"]["version"]
        zh = "已装好 pinew v%s。" % (iv or rv)
        if iv and rv and iv != rv:
            zh += "（装进 agent 目录的东西——AGENTS.md、设置——自 v%s 起没变，所以安装记录还是 v%s；pi 实际加载的扩展来自仓库，现在是 v%s。）" % (iv, iv, rv)
    elif reg >= 1 and cp:
        zh = "⚠ 包已登记，但旧的 v1 复制品还在，pi 会起不来：跑 install。"
    elif cp:
        zh = "还没装 pinew；agent 目录里是复制式的 v1（%d 个文件）。先跑 install --dry-run 看计划。" % cp
    else:
        zh = "还没装 pinew（agent 目录里也没有旧的 v1 复制品）。"
    say("结论：" + zh)


# ------------------------------------------------------------------------------------------------ update
def is_wsl():
    return "microsoft" in platform.release().lower() or os.path.exists("/proc/sys/fs/binfmt_misc/WSLInterop")


SYSTEM_PROFILES = {"Default", "Default User", "Public", "All Users"}


def windows_downloads():
    """Candidate download folders (WSL: the Windows user's Downloads, found with cmd.exe; fallbacks: /mnt/c/Users/*/Downloads, ~/Downloads)."""
    cands = []
    if is_wsl() and shutil.which("cmd.exe"):
        try:
            r = subprocess.run(["cmd.exe", "/c", "echo %USERPROFILE%"], capture_output=True, text=True, timeout=15, cwd="/mnt/c",
                               stdin=subprocess.DEVNULL, **UTF8)
            prof = (r.stdout or "").strip().replace("\r", "")
            if prof and "%" not in prof and shutil.which("wslpath"):
                w = subprocess.run(["wslpath", "-u", prof], capture_output=True, text=True, timeout=10, **UTF8)
                if w.returncode == 0 and w.stdout.strip():
                    cands.append(Path(w.stdout.strip()) / "Downloads")
        except (OSError, subprocess.TimeoutExpired):
            pass
        if Path("/mnt/c/Users").is_dir():
            cands += [p for p in sorted(Path("/mnt/c/Users").glob("*/Downloads")) if p.parent.name not in SYSTEM_PROFILES]
    cands.append(Path.home() / "Downloads")
    seen, out = set(), []
    for c in cands:
        if c.is_dir() and str(c) not in seen:
            seen.add(str(c))
            out.append(c)
    return out


def inbox_file():
    return Path.home() / ".cache" / "pinew" / "inbox.json"


def known_inboxes():
    """Folders where new pinew archives show up: $PINEW_INBOX (os.pathsep separated) plus the ones remembered from earlier updates."""
    dirs = [Path(p).expanduser() for p in (os.environ.get("PINEW_INBOX") or "").split(os.pathsep) if p.strip()]
    try:
        dirs += [Path(x) for x in json.loads(inbox_file().read_text(encoding="utf-8")).get("dirs", [])]
    except (OSError, ValueError):
        pass
    return [d for d in dirs if d.is_dir()]


def remember_inbox(d):
    d = str(Path(d).expanduser().resolve())
    try:
        old = json.loads(inbox_file().read_text(encoding="utf-8")).get("dirs", [])
    except (OSError, ValueError):
        old = []
    try:
        inbox_file().parent.mkdir(parents=True, exist_ok=True)
        inbox_file().write_text(json.dumps({"dirs": ([d] + [x for x in old if x != d])[:5]}, indent=1), encoding="utf-8")
    except OSError:
        pass


def search_dirs(extra=()):
    seen, out = set(), []
    for d in list(extra) + known_inboxes() + windows_downloads():
        d = Path(d).expanduser()
        if d.is_dir() and str(d.resolve()) not in seen:
            seen.add(str(d.resolve()))
            out.append(d)
    return out


def find_incoming(extra=()):
    files = []
    for d in search_dirs(extra):
        for pat in ("pinew-*.tar.gz", "pinew-*.zip"):
            files += [p for p in d.glob(pat) if p.is_file()]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def safe_extract_tar(src, dest):
    with tarfile.open(str(src)) as tf:
        members = []
        for m in tf.getmembers():
            n = m.name
            if n.startswith("/") or ".." in Path(n).parts:
                raise Stop("unsafe path in the archive: %s" % n)
            if (m.issym() or m.islnk()) and (os.path.isabs(m.linkname) or ".." in Path(m.linkname).parts):
                raise Stop("unsafe link in the archive: %s -> %s" % (n, m.linkname))
            members.append(m)
        try:
            tf.extractall(str(dest), members=members, filter="data")
        except TypeError:
            tf.extractall(str(dest), members=members)


def stage_source(src):
    """src: a directory, a .tar.gz or a .zip. Returns (root dir, temp dir to delete or None). An archive that is refused leaves no temp folder behind."""
    src = Path(src).expanduser()
    tmp = None
    try:
        if src.is_dir():
            root = src
        elif src.is_file():
            tmp = Path(tempfile.mkdtemp(prefix="pinew-incoming-"))
            if src.name.endswith(".zip"):
                with zipfile.ZipFile(str(src)) as z:
                    z.extractall(str(tmp))
            else:
                safe_extract_tar(src, tmp)
            root = tmp
            if not (root / "package.json").is_file():
                kids = [k for k in tmp.iterdir() if k.is_dir() and (k / "package.json").is_file()]
                if len(kids) != 1:
                    raise Stop("%s does not contain one pinew repository folder" % src)
                root = kids[0]
        else:
            raise Stop("no such file or folder: %s" % src)
        if not is_pinew_repo(root):
            raise Stop("%s is not a pinew repository (package.json name must be 'pinew')" % root)
        for need in ("tools/pinew.py", BASELINE, "config/AGENTS.md", "config/settings.json", "config/presets.json"):
            if not (root / need).is_file():
                raise Stop("the new pinew is incomplete: %s is missing" % need)
        try:
            compile((root / "tools" / "pinew.py").read_text(encoding="utf-8"), "pinew.py", "exec")
        except SyntaxError as e:
            raise Stop("the new tools/pinew.py does not even parse: %s" % e)
        return root, tmp
    except BaseException:
        if tmp:
            shutil.rmtree(str(tmp), ignore_errors=True)
        raise


def version_tuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def swap_repo(repo, staged):
    """Replace `repo` by a copy of `staged`; the old one is kept as <repo>.prev-<stamp> (rollback = update --from that folder)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    k = 1
    while (repo.parent / ("%s.prev-%s" % (repo.name, stamp))).exists():      # two updates within one second must not collide
        k += 1
        stamp = "%s-%d" % (time.strftime("%Y%m%d-%H%M%S"), k)
    prev = repo.parent / ("%s.prev-%s" % (repo.name, stamp))
    new = repo.parent / (".%s.new-%s" % (repo.name, stamp))
    shutil.copytree(str(staged), str(new), symlinks=True)
    if sha_file(new / "package.json") != sha_file(staged / "package.json"):
        shutil.rmtree(str(new), ignore_errors=True)
        raise Stop("the copy does not match the source; nothing was replaced")
    moved = []
    try:
        for rel in CARRY:                                                      # the arena's configs/ and runs/ live in the repo folder
            if (repo / rel).is_dir() and not (new / rel).exists():
                (new / rel).parent.mkdir(parents=True, exist_ok=True)
                os.rename(str(repo / rel), str(new / rel))                     # same filesystem: instant
                moved.append(rel)
        os.rename(str(repo), str(prev))                                        # Windows: fails while a program has the folder open
        try:
            os.rename(str(new), str(repo))
        except OSError:
            os.rename(str(prev), str(repo))
            raise
    except BaseException:
        for rel in moved:
            if (new / rel).is_dir() and not (repo / rel).exists():
                os.rename(str(new / rel), str(repo / rel))
        raise
    olds = sorted(p for p in repo.parent.glob(repo.name + ".prev-*") if p.is_dir() and is_pinew_repo(p))
    for p in olds[:-3]:                                                        # keep the newest three rollbacks
        rmtree_force(p)
    return prev


def reexec_install(repo, dest, extra=(), bin_dir=None):
    os.chdir(str(Path.home()))                                                 # the old cwd may have just been renamed away
    argv = [sys.executable, str(Path(repo) / "tools" / "pinew.py"), "--dest", dest] + (["--bin-dir", str(bin_dir)] if bin_dir else []) + ["install"] + list(extra)
    say("")
    say("-> continuing with the new tools/pinew.py ...")
    run_again(argv)


def cmd_update(ctx, args):
    if args.from_ is not None:
        if not args.from_.strip():
            raise Stop("--from needs a file, a folder or `auto` (an empty value usually means the shell found no archive)")
        if args.from_ == "auto":
            extra = [args.inbox] if args.inbox else []
            files = find_incoming(extra)
            if not files:
                where = ", ".join(str(d) for d in search_dirs(extra)) or "(no folder found)"
                raise Stop("no pinew-*.tar.gz found (looked in: %s). Download the newest one from the chat, pass the file with --from, "
                           "or name its folder once with --inbox DIR (it is remembered)." % where)
            src = files[0]
            say("using %s  (newest of %d pinew archive(s) found)" % (src, len(files)))
        else:
            src = Path(args.from_).expanduser()
        staged, tmp = stage_source(src)
        if not args.dry_run:                                   # learn where the archives live; a dry run writes nothing
            if Path(src).is_file():
                remember_inbox(Path(src).parent)
            if args.inbox:
                remember_inbox(args.inbox)
        if os.environ.get("PINEW_DELEGATED") != "1" and sha_file(SELF) != sha_file(staged / "tools" / "pinew.py"):
            # The checks that decide whether an update is acceptable belong to the NEW version (an older installed updater may not
            # know what the new one changed on purpose, e.g. a declared deletion). Hand the whole job over to it.
            say("handing over to the new version's tools/pinew.py (it does the checks and the swap)")
            argv = [sys.executable, str(staged / "tools" / "pinew.py"), "--repo-dir", str(ctx.repo), "--dest", str(ctx.agent)]
            if getattr(args, "bin_dir", None):
                argv += ["--bin-dir", str(ctx.bin_dir)]
            argv += ["update", "--from", str(staged)]
            argv += ["--" + f.replace("_", "-") for f in ("dry_run", "create", "allow_downgrade", "launchers") if getattr(args, f, False)]
            if args.inbox:
                argv += ["--inbox", args.inbox]
            os.chdir(str(Path.home()))
            run_again(argv, dict(os.environ, PINEW_DELEGATED="1", PINEW_DELEGATE_CLEAN=str(tmp) if tmp else ""))
        try:
            old, new = package_json(ctx.repo).get("version"), package_json(staged).get("version")
            say("pinew %s (%s)  ->  %s (%s)" % (old, ctx.repo, new, staged))
            rep = baseline_report(staged)
            if rep["undeclared"] or rep["missing"]:
                raise Stop("the new pinew changed baseline files without declaring it: %s %s" % (rep["undeclared"], rep["missing"]))
            if version_tuple(new) < version_tuple(old) and not args.allow_downgrade:
                raise Stop("%s is older than the installed %s; add --allow-downgrade if that is what you want" % (new, old))
            if staged.resolve() == ctx.repo:
                raise Stop("source and installed repo are the same folder")
            if args.dry_run:
                say("(--dry-run) would keep the current folder as %s.prev-<time> and put the new one in %s; then run `install` from it." % (ctx.repo.name, ctx.repo))
                plan = make_plan(Ctx(staged, ctx.agent, reg_path=ctx.repo), create=args.create, launchers=args.launchers)
                show_plan(ctx, plan, True)
                for p in plan["problems"]:
                    say("PROBLEM: " + p)
                return 0
            try:
                prev = swap_repo(ctx.repo, staged)
            except PermissionError as e:
                raise Stop("could not rename the pinew folder, nothing was replaced (%s).\n"
                           "结论：没换成，什么都没改：有程序正开着这个文件夹（比如一个停在里面的终端窗口），关掉它再跑一次。" % e)
            say("replaced. The previous folder is kept at %s (roll back: `%s`)."
                % (prev, cmdline([py_cmd(), str(ctx.repo / "tools" / "pinew.py"), "update", "--from", str(prev), "--allow-downgrade"])))
        finally:
            if tmp:
                shutil.rmtree(str(tmp), ignore_errors=True)
            clean = os.environ.get("PINEW_DELEGATE_CLEAN")
            if clean and Path(clean).name.startswith("pinew-incoming-") and Path(clean).parent == Path(tempfile.gettempdir()):
                shutil.rmtree(clean, ignore_errors=True)       # the temp folder the delegating updater extracted into
        reexec_install(ctx.repo, str(ctx.agent), (["--create"] if args.create else []) + (["--launchers"] if args.launchers else []), bin_dir=args.bin_dir)
        return 0
    # git mode
    r = ctx.repo
    if not (r / ".git").exists():
        raise Stop("this folder has no .git, so there is nothing to pull. Use `update --from <file.tar.gz>` (attachment mode).")
    rc, out = git(r, "status", "--porcelain", "--untracked-files=no")        # untracked files (arena output, notes) do not block a fast-forward
    if out.strip():
        raise dirty_clone_stop(r, out)
    problem = fetch_releases(r)
    marks = release_markers(r)
    if not marks:
        raise Stop("no release marker found (a tag vX.Y.Z or a commit titled 'Release vX.Y.Z')")
    if args.to:
        want = args.to.lstrip("v")
        pick = next((m for m in marks if m[1] == want), None)
        if not pick:
            raise Stop("version %s not found; known: %s" % (want, ", ".join(m[1] for m in marks)))
    else:
        pick = marks[-1]
    rc, head = git(r, "rev-parse", "HEAD")
    # A fresh clone is at the tip of main, which can hold commits made after the newest release: there is nothing to move to then.
    here = pick[2] == head or (not args.to and git(r, "symbolic-ref", "--short", "-q", "HEAD")[1].strip() == "main"
                               and git(r, "merge-base", "--is-ancestor", pick[2], "HEAD")[0] == 0)
    if problem and here and not args.to:
        say("没连上 GitHub（%s），这次没查到有没有新版本。" % problem)
        say("结论：什么都没改，你现在还是 v%s。网络通了再跑一次 update。" % package_json(r).get("version"))
        return 1
    if problem:
        say("没连上 GitHub（%s）；下面用的是之前下载过的版本。" % problem)
    if here:
        say("already at v%s" % pick[1])
        if not args.dry_run:
            return run_install(ctx, args)
        return 0
    say("%s v%s (%s)" % ("would move to" if args.dry_run else "moving to", pick[1], pick[2][:7]))
    if args.dry_run:
        return 0
    if args.to:
        rc, out = git(r, "checkout", "--detach", pick[2])
    else:
        git(r, "checkout", "main")
        rc, out = git(r, "merge", "--ff-only", pick[2])
    if rc != 0:
        raise Stop("git could not move to v%s: %s" % (pick[1], out))
    reexec_install(ctx.repo, str(ctx.agent), (["--create"] if args.create else []) + (["--launchers"] if args.launchers else []), bin_dir=args.bin_dir)
    return 0


# ------------------------------------------------------------------------------------------------ commands
def run_install(ctx, args):
    plan = make_plan(ctx, create=args.create, launchers=args.launchers)
    say("repo : %s  (v%s)" % (ctx.repo, package_json(ctx.repo).get("version")))
    say("agent: %s%s" % (ctx.agent, "" if ctx.agent.exists() else "  (does not exist yet)"))
    if plan["problems"]:
        raise Stop("cannot install:\n  " + "\n  ".join(plan["problems"]))
    show_plan(ctx, plan, args.dry_run)
    if not plan["ops"]:
        say("\nNothing to change in the agent folder.")
        say("结论：你的配置不用改。刚才要是更新了版本（上面有 moving to），重开正在跑的 pi 才生效。")
        return 0
    say("\n" + zh_plan_summary(plan))
    if args.dry_run:
        say("\n(--dry-run: nothing was changed. Run again without --dry-run to apply.)")
        say("这是 --dry-run，什么都没改；确认没问题，去掉 --dry-run 再跑一次才会真装。")
        return 0
    tx, bad = apply_plan(ctx, plan)
    say("")
    if bad:
        say("Read-back check FAILED:\n  " + "\n  ".join(bad))
        say("Run `%s` to go back." % self_cmd("undo"))
        return 1
    say("Done; every change was read back and matches.")
    say("结论：装好了，每一项都读回核对过。退回：undo；体检：doctor；记得重开正在跑的 pi。")
    say("backup/journal: %s" % tx)
    say("undo: %s        check: %s" % (self_cmd("undo"), self_cmd("doctor")))
    say("Restart any running pi so it picks the new setup up.")
    return 0


def run_undo(ctx, args):
    live = [t for t in reversed(transactions(ctx)) if not t["undone"]]
    if not live:
        say("No install record to undo (nothing installed by pinew, or already undone).")
        say("结论：没有可撤销的安装记录。")
        return 0
    for t in (live if args.all else live[:1]):
        undo_tx(ctx, t, args.dry_run)
    say("结论：" + ("这是 --dry-run，什么都没改。" if args.dry_run else "已撤销；agent 目录回到安装前的样子。重开正在跑的 pi。"))
    return 0


# ------------------------------------------------------------------------------------------------ compact-at
def parse_threshold(text):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kKmM]?)\s*", text or "")
    if not m:
        raise Stop("compact-at: cannot read %r as a size. Use 350k, 350000, 0.5m, or the words `show` / `off`." % text)
    n = int(round(float(m.group(1)) * {"": 1, "k": 1000, "m": 1000000}[m.group(2).lower()]))
    if n < COMPACT_MIN:
        raise Stop("compact-at: %s is too small. A conversation right after a compaction is about 45k tokens (system prompt, tools, the summary and the last 20k), so below "
                   "%s pi would compact again and again. Use %s or more." % (fmt_n(n), fmt_n(COMPACT_MIN), fmt_k(COMPACT_MIN)))
    return n


def fmt_n(n):
    return "{:,}".format(n)


def fmt_k(n):
    return ("%gm" % (n / 1000000.0)) if n >= 1000000 and n % 100000 == 0 else ("%gk" % (n / 1000.0))


def model_windows(ctx):
    """[("provider/id", contextWindow or None)] from <agent>/models.json, in file order. Only ids and windows are read out of it."""
    f = ctx.agent / "models.json"
    if not f.is_file():
        return []
    obj = parse_json_file(f, "models.json")
    out, seen = [], set()
    provs = obj.get("providers")
    for pname, prov in (provs.items() if isinstance(provs, dict) else []):
        for m in (prov.get("models") if isinstance(prov, dict) and isinstance(prov.get("models"), list) else []):
            if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"]:
                continue
            key = "%s/%s" % (pname, m["id"])
            w = m.get("contextWindow")
            if isinstance(w, float) and w.is_integer():
                w = int(w)
            if key not in seen:
                seen.add(key)
                out.append((key, w if isinstance(w, int) and not isinstance(w, bool) and w > 0 else None))
    return out


def compact_record(ctx):
    f = ctx.state_dir / COMPACT_FILE
    if f.is_file():
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(r, dict) and isinstance(r.get("set"), dict):
                return r
        except ValueError:
            pass
    return {"schema": 1, "set": {}}


def compact_settings(ctx):
    """-> (settings object, compaction.modelOverrides dict or {}, enabled flag). Stops when the shapes are not what pi itself accepts."""
    if ctx.settings.is_symlink():
        raise Stop("%s is a symlink; pinew does not touch links, handle it first" % ctx.settings)
    cur = parse_json_file(ctx.settings, "settings.json") if ctx.settings.is_file() else {}
    comp = cur.get("compaction")
    if comp is not None and not isinstance(comp, dict):
        raise Stop("settings.json: \"compaction\" is not an object; pi would refuse it too. Fix it first.")
    ov = (comp or {}).get("modelOverrides")
    if ov is not None and not isinstance(ov, dict):
        raise Stop("settings.json: compaction.modelOverrides is not an object; pi would refuse it too. Fix it first.")
    return cur, (ov or {}), (comp or {}).get("enabled") is not False


def compact_rows(ctx, threshold):
    """Read-only: what compact-at <threshold> would do to every model in models.json. Row: key, window, reserve, now (current reserveTokens override), by, action, why."""
    cur, ov, _ = compact_settings(ctx)
    rec = compact_record(ctx)["set"]
    ordinary = ((cur.get("compaction") or {}).get("reserveTokens"))
    base_reserve = ordinary if isinstance(ordinary, int) and not isinstance(ordinary, bool) and ordinary >= 0 else PI_RESERVE
    rows = []
    for key, win in model_windows(ctx):
        e = ov.get(key)
        if e is not None and not isinstance(e, dict):
            raise Stop("settings.json: compaction.modelOverrides[\"%s\"] is not an object; pi would refuse it too. Fix it first." % key)
        now = (e or {}).get("reserveTokens")
        row = {"key": key, "window": win, "now": now, "by": None, "reserve": None, "action": None, "why": ""}
        if isinstance(now, int) and not isinstance(now, bool):
            row["by"] = "pinew" if (rec.get(key) or {}).get("reserveTokens") == now else "you"
        if win is None:
            row.update(action="skip", why="no contextWindow in models.json (pi assumes a small default; its own trigger applies)")
        else:
            row["reserve"] = win - threshold
            trig = win - (now if isinstance(now, int) and not isinstance(now, bool) else base_reserve)
            if win - base_reserve <= threshold and row["by"] is None:
                row.update(action="skip", why="pi already compacts at %s (window %s), not later than %s" % (fmt_n(win - base_reserve), fmt_n(win), fmt_n(threshold)))
            elif row["reserve"] < PI_RESERVE and row["by"] is None:
                row.update(action="skip", why="a trigger at %s would leave under %s tokens below the %s window (room for the answer and one more tool result)" % (fmt_n(threshold), fmt_n(PI_RESERVE), fmt_n(win)))
            elif row["by"] == "you":
                row.update(action="keep", why="you set reserveTokens %s yourself (compacts at %s); left as it is" % (fmt_n(now), fmt_n(trig)))
            elif row["by"] == "pinew" and now == row["reserve"]:
                row.update(action="same", why="already set")
            else:
                row["action"] = "set"
        rows.append(row)
    return rows


def show_compact_rows(rows, threshold):
    w = max([len(r["key"]) for r in rows] + [5])
    for r in rows:
        win = fmt_n(r["window"]) if r["window"] else "?"
        if r["action"] == "set":
            what = "reserveTokens %s (was %s)" % (fmt_n(r["reserve"]), fmt_n(r["now"]) if r["now"] is not None else "unset")
            say("  %-*s  window %-10s  -> compacts at %s: %s" % (w, r["key"], win, fmt_n(threshold), what))
        else:
            say("  %-*s  window %-10s  %s: %s" % (w, r["key"], win, r["action"], r["why"]))


def write_compact(ctx, obj, rec):
    if ctx.settings.is_file():
        bk = ctx.state_dir / "backups" / ("settings-before-compact-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
        if not bk.exists():
            copy_atomic(ctx.settings, bk)
    write_atomic(ctx.settings, settings_bytes(obj), like=ctx.settings if ctx.settings.is_file() else None)
    if rec["set"]:
        write_atomic(ctx.state_dir / COMPACT_FILE, settings_bytes(rec))
    elif (ctx.state_dir / COMPACT_FILE).exists():
        (ctx.state_dir / COMPACT_FILE).unlink()
    back = parse_json_file(ctx.settings, "settings.json")
    if back != obj:
        raise Stop("read-back check FAILED: settings.json is not what pinew wrote. The copy from before is in %s" % (ctx.state_dir / "backups"))


def compact_set(ctx, threshold, dry):
    models = model_windows(ctx)
    say("agent: %s" % ctx.agent)
    if not models:
        say("No models are declared in %s: pi uses its own windows and defaults, nothing to set." % (ctx.agent / "models.json"))
        say("结论：models.json 里没有模型，没有可设置的东西（pi 自带模型按它自己的默认压缩）。")
        return 0
    rows = compact_rows(ctx, threshold)
    cur, ov, enabled = compact_settings(ctx)
    say("auto-compaction: when a model's prompt passes %s tokens pi summarises the older part once and the task carries on (pi's default is window - %s)" % (fmt_n(threshold), fmt_n(PI_RESERVE)))
    show_compact_rows(rows, threshold)
    if not enabled:
        say("NOTE: settings.json has compaction.enabled = false, so pi will not compact on its own whatever is set here.")
    todo = [r for r in rows if r["action"] == "set"]
    if not todo:
        same = [r for r in rows if r["action"] in ("same",)]
        say("\nNothing to change.")
        say("结论：没有要改的%s。" % ("（%d 个模型已经是这个阈值）" % len(same) if same else ""))
        return 0
    if dry:
        say("\n(--dry-run: nothing was changed. Run again without --dry-run to apply.)")
        say("结论：这是 --dry-run，什么都没改；上面是会设置的模型，确认后去掉 --dry-run 再跑。")
        return 0
    rec = compact_record(ctx)
    rec.update(schema=1, threshold=threshold)
    obj = json.loads(json.dumps(cur))
    for r in todo:
        e = obj.setdefault("compaction", {}).setdefault("modelOverrides", {}).setdefault(r["key"], {})
        e["reserveTokens"] = r["reserve"]
        rec["set"][r["key"]] = {"window": r["window"], "reserveTokens": r["reserve"]}
    write_compact(ctx, obj, rec)
    say("\nDone: %d model(s) set, settings.json read back and matches (models.json untouched)." % len(todo))
    say("结论：已设好 %d 个模型：上下文超过 %s 时 pi 自动压缩一次、然后接着干。撤销：%s。重开正在跑的 pi 才生效。" % (len(todo), fmt_k(threshold), self_cmd("compact-at", "off")))
    return 0


def compact_off(ctx, dry):
    rec = compact_record(ctx)
    if not rec["set"]:
        say("pinew has not set any compaction trigger here (no %s); nothing to remove." % (ctx.state_dir / COMPACT_FILE))
        say("结论：pinew 没设过压缩阈值，没有要撤销的。")
        return 0
    cur, ov, _ = compact_settings(ctx)
    obj = json.loads(json.dumps(cur))
    left = {}
    for key, was in sorted(rec["set"].items()):
        e = ((obj.get("compaction") or {}).get("modelOverrides") or {}).get(key)
        if not isinstance(e, dict) or "reserveTokens" not in e:
            say("  %s: already gone" % key)
        elif e["reserveTokens"] != was.get("reserveTokens"):
            say("  %s: keep (you changed reserveTokens to %s after pinew set %s)" % (key, fmt_n(e["reserveTokens"]) if isinstance(e["reserveTokens"], int) else e["reserveTokens"], fmt_n(was.get("reserveTokens") or 0)))
            left[key] = was
        else:
            say("  %s: remove reserveTokens %s" % (key, fmt_n(was["reserveTokens"])))
            del e["reserveTokens"]
            if not e:
                del obj["compaction"]["modelOverrides"][key]
    comp = obj.get("compaction")
    if isinstance(comp, dict):
        if isinstance(comp.get("modelOverrides"), dict) and not comp["modelOverrides"]:
            del comp["modelOverrides"]
        if not comp:
            del obj["compaction"]
    if dry:
        say("\n(--dry-run: nothing was changed.)")
        say("结论：这是 --dry-run，什么都没改。")
        return 0
    rec["set"] = left
    write_compact(ctx, obj, rec)
    say("\nDone: settings.json read back and matches.")
    say("结论：已撤销，pi 回到自己的默认压缩点（窗口减 16,384）%s。重开正在跑的 pi 才生效。" % ("；有 %d 个你后来改过的值留着没动" % len(left) if left else ""))
    return 0


def compact_summary(ctx):
    """For `status`: {"models": n, "set_by_pinew": n, "late": n (windows >= 400k left at pi's default trigger), "enabled": bool}; never raises."""
    try:
        models = model_windows(ctx)
        cur, ov, enabled = compact_settings(ctx)
    except Stop:
        return {"models": 0, "set_by_pinew": 0, "late": 0, "enabled": True, "unreadable": True}
    rec = compact_record(ctx)["set"]
    out = {"models": len(models), "set_by_pinew": 0, "late": 0, "enabled": enabled}
    for key, win in models:
        e = ov.get(key)
        now = e.get("reserveTokens") if isinstance(e, dict) else None
        if isinstance(now, int) and not isinstance(now, bool):
            out["set_by_pinew"] += 1 if (rec.get(key) or {}).get("reserveTokens") == now else 0
        elif win and win >= 400000:
            out["late"] += 1
    return out


def compact_show(ctx):
    models = model_windows(ctx)
    cur, ov, enabled = compact_settings(ctx)
    rec = compact_record(ctx)
    ordinary = (cur.get("compaction") or {}).get("reserveTokens")
    base = ordinary if isinstance(ordinary, int) and not isinstance(ordinary, bool) and ordinary >= 0 else PI_RESERVE
    say("agent: %s" % ctx.agent)
    if not models:
        say("No models are declared in %s; nothing to show." % (ctx.agent / "models.json"))
        say("结论：models.json 里没有模型；pi 自带模型按它自己的默认压缩。")
        return 0
    n_set = n_late = 0
    for key, win in models:
        e = ov.get(key)
        now = e.get("reserveTokens") if isinstance(e, dict) else None
        now = now if isinstance(now, int) and not isinstance(now, bool) else None
        if win is None:
            say("  %-40s no contextWindow declared" % key)
            continue
        reserve = now if now is not None else base
        by = "" if now is None else ("  (set by pinew)" if (rec["set"].get(key) or {}).get("reserveTokens") == now else "  (set by you)")
        say(("  %-40s window %-10s compacts at %-10s%s" % (key, fmt_n(win), fmt_n(max(win - reserve, 0)), by)).rstrip())
        n_set += 1 if by.startswith("  (set by pinew") else 0
        n_late += 1 if now is None and win >= 400000 else 0
    if not enabled:
        say("NOTE: compaction.enabled is false: pi does not compact on its own.")
    if n_set:
        zh = "pinew 给 %d 个模型设了压缩阈值（撤销：compact-at off）。" % n_set
    elif n_late:
        zh = "%d 个模型窗口很大（>= 400k），pi 默认要到快满才压缩；想早点压缩：compact-at 350k（可撤销）。" % n_late
    else:
        zh = "没有窗口特别大的模型，pi 的默认压缩点够用。"
    say("结论：" + zh)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pinew.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--dest", help="pi agent dir (default: $PI_CODING_AGENT_DIR or ~/.pi/agent)")
    ap.add_argument("--bin-dir", help="where launcher scripts go (default: $PINEW_BIN_DIR or ~/.local/bin)")
    ap.add_argument("--repo-dir", help="the pinew folder pi loads (default: the folder this script lives in); `update` replaces THIS folder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status", help="read-only report")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("install", help="migrate / register / place / merge")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--create", action="store_true", help="allow creating the agent dir (brand-new machine)")
    p.add_argument("--launchers", action="store_true", help="also write the pq/pe/pd/prv launcher scripts into the bin dir")
    p = sub.add_parser("update", help="move to a newer pinew (git, or --from an archive downloaded from the chat)")
    p.add_argument("--from", dest="from_", help="auto | FILE.tar.gz | FILE.zip | DIR")
    p.add_argument("--to", help="git mode: go to this version (also rolls back)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--create", action="store_true")
    p.add_argument("--allow-downgrade", action="store_true")
    p.add_argument("--launchers", action="store_true")
    p.add_argument("--inbox", help="folder that holds the downloaded pinew-*.tar.gz (remembered for the next --from auto)")
    p = sub.add_parser("undo", help="revert the latest transaction")
    p.add_argument("--all", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    sub.add_parser("doctor", help="read-only: pi list + loaded commands")
    p = sub.add_parser("compact-at", help="opt-in: auto-compact once the prompt passes this size (350k | 350000 | off | show)")
    p.add_argument("value", nargs="?", default="show")
    p.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    ctx = Ctx(os.path.expanduser(args.repo_dir) if args.repo_dir else SELF_REPO, resolve_agent(args))
    if args.bin_dir:
        ctx.bin_dir = Path(os.path.expanduser(args.bin_dir))
    try:
        if args.cmd == "status":
            d = gather_status(ctx)
            if args.json:
                say(json.dumps(d, ensure_ascii=False, indent=1))
            else:
                print_status(d)
            return 0
        if args.cmd == "install":
            return run_install(ctx, args)
        if args.cmd == "update":
            return cmd_update(ctx, args)
        if args.cmd == "undo":
            return run_undo(ctx, args)
        if args.cmd == "compact-at":
            v = (args.value or "show").strip()
            if v.lower() == "show":
                return compact_show(ctx)
            if v.lower() == "off":
                return compact_off(ctx, args.dry_run)
            return compact_set(ctx, parse_threshold(v), args.dry_run)
        if args.cmd == "doctor":
            problems = doctor(ctx)
            say("doctor     : %s" % ("all good" if not problems else "%d problem(s)" % len(problems)))
            say("结论：" + ("一切正常（包只登记一次，命令都来自包，没有被旧复制品盖住）。" if not problems else "有 %d 个问题，见上面 PROBLEM 行。" % len(problems)))
            return 0 if not problems else 1
    except Stop as e:
        say("\n" + str(e))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
