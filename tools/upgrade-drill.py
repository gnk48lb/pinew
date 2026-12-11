#!/usr/bin/env python3
"""tools/upgrade-drill.py - can pinew move to another pi version? Sandbox only: needs npm and network, never touches your machine.

    python3 tools/upgrade-drill.py latest          # the newest pi on npm
    python3 tools/upgrade-drill.py 1.6.0 1.6.1     # exact versions, one after the other

For each candidate it installs @earendil-works/pi-coding-agent@VERSION into ~/rt-<version> (cached for the next run), runs tools/check.py
with THAT pi (PI_BIN, PATH) against the mock gateway, and sorts the failures into two kinds:
  version-bound  the golden request fingerprint (pi's own system prompt / tool descriptions changed): expected, re-record it with
                 `python3 tools/check.py --update-golden` and say why in the CHANGELOG
  functional     everything else (package load, presets, plan mode, /undo, installer ...): pinew would be broken on that pi
and prints the pi CHANGELOG lines between the pinned version and the candidate that look like breaking changes.
Verdict, in plain words: OK on the mock / look at these / do not upgrade. The mock is not the real gateway: after a real upgrade run
`python3 tools/smoke.py record <label>` and `python3 tools/measure-tiers.py` on the real machine (FACTS rule: numbers are tied to model + pi version).
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PINNED = "1.5.0"                                   # the pi version every FACTS number and the golden file were measured with
PKG = "@earendil-works/pi-coding-agent"


def vt(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def npm_latest():
    r = subprocess.run(["npm", "view", PKG, "version"], capture_output=True, text=True, timeout=60)
    if r.returncode != 0 or not r.stdout.strip():
        raise SystemExit("npm view failed (no network?): " + r.stderr.strip()[-200:])
    return r.stdout.strip().splitlines()[-1]


def install(version):
    d = Path.home() / ("rt-" + version)
    pi = d / "node_modules" / ".bin" / "pi"
    if not pi.exists():
        d.mkdir(parents=True, exist_ok=True)
        print("  installing %s@%s into %s ..." % (PKG, version, d), flush=True)
        r = subprocess.run(["npm", "i", "%s@%s" % (PKG, version), "--prefix", str(d), "--no-audit", "--no-fund"], capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not pi.exists():
            raise SystemExit("npm install failed: " + (r.stderr or r.stdout).strip()[-300:])
    return d, pi


def breaking_lines(d, version):
    f = d / "node_modules" / PKG / "CHANGELOG.md"
    if not f.exists():
        return ["(no CHANGELOG.md in the package)"]
    out, cur = [], None
    for line in f.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^##\s*\[?v?(\d+\.\d+\.\d+)", line)
        if m:
            cur = m.group(1)
            continue
        if cur and vt(PINNED) < vt(cur) <= vt(version) and re.search(r"breaking|removed|renamed|deprecat|no longer|behavio", line, re.I):
            out.append("[%s] %s" % (cur, line.strip()[:200]))
    return out


def sort_failures(lines):
    """check.py's stdout lines -> (summary line or None, functional failures, version-bound failures).
    A failure is [its FAIL line, its detail lines ...]. Only a check whose name starts with `golden:` is version-bound (pi's own system
    prompt / tool descriptions changed); a check that compares against the golden file must therefore carry that prefix (check.py tests this)."""
    summary = next((l for l in reversed(lines) if re.search(r"\d+ checks, \d+ failed", l)), None)
    fails, i = [], 0
    while i < len(lines):
        if lines[i].startswith("FAIL"):               # the closing "failed:" recap is indented, so a failure is never counted twice
            block = [lines[i]]
            while i + 1 < len(lines) and lines[i + 1].startswith("        "):
                i += 1
                block.append(lines[i])
            fails.append(block)
        i += 1
    soft = [b for b in fails if b[0].startswith("FAIL  golden:")]
    hard = [b for b in fails if b not in soft]
    return summary, hard, soft


def verdict_of(hard, soft, version):
    if hard:
        return "不能升：pinew 的 %d 项功能检查在 pi %s 上失败（见 FUNCTIONAL 行）" % (len(hard), version)
    if soft:
        return "mock 上能升，但 pi 自己的提示/工具描述变了（黄金指纹不同）：升完要重录指纹并在真网关上重测前缀"
    return "mock 上全绿，能升；升完在真机上跑 smoke.py 和 measure-tiers.py 对一下真网关的数"


def drill(version):
    print("\n=== pi %s (pinned %s) ===" % (version, PINNED), flush=True)
    d, pi = install(version)
    env = dict(os.environ, PI_BIN=str(pi), PATH=str(pi.parent) + os.pathsep + os.environ.get("PATH", ""))
    env.pop("PI_CODING_AGENT_DIR", None)
    r = subprocess.run([sys.executable, str(REPO / "tools" / "check.py")], capture_output=True, text=True, env=env, timeout=1200)
    lines = r.stdout.splitlines()
    summary, hard, soft = sort_failures(lines)
    summary = summary or "(check.py printed no summary; exit %s)" % r.returncode
    ver = next((l for l in lines if l.startswith("pi ")), "")
    print("  " + ver[:80])
    print("  " + summary)
    for b in hard:
        print("  FUNCTIONAL  " + b[0][6:])
        for x in b[1:3]:
            print("      " + x.strip()[:200])
    for b in soft:
        print("  version-bound  " + b[0][6:])
        for x in b[1:2]:
            print("      " + x.strip()[:200])
    bl = breaking_lines(d, version)
    print("  pi CHANGELOG lines that mention breaking/removed/renamed/behaviour (%d):" % len(bl))
    for x in bl[:25]:
        print("    " + x)
    if r.returncode == 99 or not lines:
        verdict = "check.py did not run: " + (r.stderr.strip()[-200:] or "no output")
    else:
        verdict = verdict_of(hard, soft, version)
    print("  结论：" + verdict)
    return 0 if not hard and "did not run" not in verdict else 1


def main():
    args = sys.argv[1:] or ["latest"]
    if not shutil.which("npm"):
        print("npm not found")
        return 99
    rc = 0
    for a in args:
        rc |= drill(npm_latest() if a == "latest" else a)
    return rc


if __name__ == "__main__":
    sys.exit(main())
