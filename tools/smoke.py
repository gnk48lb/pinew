#!/usr/bin/env python3
"""Real-gateway smoke test for the installer: one tiny request, costs about $0.001, takes about 10 s. Run it in WSL.

    python3 tools/smoke.py record before         # on the current setup, BEFORE `pinew.py install`
    python3 tools/smoke.py record after          # after the install
    python3 tools/smoke.py compare before after  # the first request must carry the same number of prompt tokens (+-70, FACTS B12)
    python3 tools/smoke.py record NAME [--tools read,bash,edit,write] [--prompt TEXT]     # any other label works too

It runs `pi -p ... --mode json --no-session --thinking low` in a fixed empty folder (~/.cache/pinew/smoke-cwd), takes the usage of the
first assistant message and stores it in ~/.cache/pinew/smoke.json. Needs your real gateway; changes nothing in ~/.pi.
Numbers carry their labels: model and pi version are stored with every record.
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

STORE = Path.home() / ".cache" / "pinew" / "smoke.json"
CWD = Path.home() / ".cache" / "pinew" / "smoke-cwd"
TOLERANCE = 70


def load():
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_first(prompt, tools, extra=()):
    """One tiny request through the user's real setup; returns the usage of the first assistant message (dict) or raises RuntimeError."""
    pi = shutil.which("pi")
    if not pi:
        raise RuntimeError("pi was not found on PATH")
    CWD.mkdir(parents=True, exist_ok=True)
    ver = subprocess.run([pi, "--version"], capture_output=True, text=True).stdout.strip().splitlines()[-1:] or ["?"]
    cmd = [pi, "-p", prompt, "--mode", "json", "--no-session", "--thinking", "low"] + (["--tools", tools] if tools else []) + list(extra)
    t0 = time.time()
    r = subprocess.run(cmd, cwd=str(CWD), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)
    first = None
    for line in r.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "message_end" and (ev.get("message") or {}).get("role") == "assistant":
            first = ev["message"]
            break
    if not first or not first.get("usage"):
        raise RuntimeError("no usage found in pi's output (exit %s). stderr tail:\n%s" % (r.returncode, r.stderr[-600:]))
    u = first["usage"]
    if first.get("stopReason") in ("error", "aborted") or (u.get("input", 0) + u.get("cacheRead", 0) + u.get("cacheWrite", 0)) == 0:
        raise RuntimeError("the request did not succeed (stopReason=%s): %s\nA run with no prompt tokens is not a measurement; check the gateway/model first (`pi -p hi`)."
                           % (first.get("stopReason"), first.get("errorMessage") or r.stderr.strip()[-300:] or "no error text"))
    cost = u.get("cost")
    rec = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "pi": ver[0], "model": first.get("model"), "input": u.get("input", 0),
           "cacheRead": u.get("cacheRead", 0), "cacheWrite": u.get("cacheWrite", 0), "output": u.get("output", 0),
           "cost": cost.get("total") if isinstance(cost, dict) else cost, "seconds": round(time.time() - t0, 1), "tools": tools, "args": list(extra)}
    rec["prompt_tokens"] = rec["input"] + rec["cacheRead"] + rec["cacheWrite"]
    return rec


def record(label, prompt, tools):
    try:
        rec = run_first(prompt, tools)
    except RuntimeError as e:
        print(e)
        return 1
    rec["label"] = label
    data = load()
    data[label] = rec
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print("[%s] model=%s pi=%s  first request: prompt %d tokens (input %d + cacheRead %d + cacheWrite %d), output %d, cost %s, %.1f s"
          % (label, rec["model"], rec["pi"], rec["prompt_tokens"], rec["input"], rec["cacheRead"], rec["cacheWrite"], rec["output"], rec["cost"], rec["seconds"]))
    return 0


def compare(a, b):
    data = load()
    if a not in data or b not in data:
        print("missing record(s): %s" % ", ".join(x for x in (a, b) if x not in data))
        return 2
    if not data[a]["prompt_tokens"] or not data[b]["prompt_tokens"]:
        print("a record has 0 prompt tokens: that run failed, record it again")
        return 2
    d = data[b]["prompt_tokens"] - data[a]["prompt_tokens"]
    same_model = data[a]["model"] == data[b]["model"]
    print("%s: %d tokens   %s: %d tokens   difference %+d (tolerance +-%d)%s" % (a, data[a]["prompt_tokens"], b, data[b]["prompt_tokens"], d, TOLERANCE,
                                                                            "" if same_model else "   WARNING: different models"))
    ok = abs(d) <= TOLERANCE and same_model
    print("结论：" + ("前缀一样大（差 %+d token，在容差内）：装完行为和以前一样。" % d if ok else "前缀大小变了（差 %+d token）：贴给我看。" % d))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("record")
    p.add_argument("label")
    p.add_argument("--prompt", default="Reply with the single word OK.")
    p.add_argument("--tools", default="read,bash,edit,write")
    p = sub.add_parser("compare")
    p.add_argument("a")
    p.add_argument("b")
    args = ap.parse_args()
    return record(args.label, args.prompt, args.tools) if args.cmd == "record" else compare(args.a, args.b)


if __name__ == "__main__":
    sys.exit(main())
