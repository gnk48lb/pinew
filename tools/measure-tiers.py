#!/usr/bin/env python3
"""Real-gateway measurement of every tier: how many prompt tokens the FIRST request of a session carries with `--preset NAME`.

    python3 tools/measure-tiers.py            # runs one tiny request per row: 6-8 requests, about $0.001 each, about a minute

Rows: no preset (the default), no preset + grep/find/ls (the real price of the three search tools, ROADMAP v1.2), then one row per preset in
config/presets.json. Nothing in ~/.pi is changed. Results are stored in ~/.cache/pinew/tiers.json with the model and pi version they were
measured with (FACTS rule: every number carries its label) and printed as a table. Tiers only differ by tools + instruction text, so the
first request is all that is needed (token counts of identical requests are deterministic, FACTS B8; cache hits do not change the total).
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smoke  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
PROMPT = "Reply with the single word OK."


def main():
    tiers = json.loads((REPO / "config" / "presets.json").read_text(encoding="utf-8"))
    rows = [("(no preset)", "read,bash,edit,write", []), ("(no preset) + grep,find,ls", "read,bash,edit,write,grep,find,ls", []), ("(no preset) + --delegate", None, ["--delegate"])]
    rows += [(name, None, ["--preset", name]) for name in tiers]
    out, base = [], None
    for label, tools, extra in rows:
        try:
            rec = smoke.run_first(PROMPT, tools, extra)
        except RuntimeError as e:
            print("%s: %s" % (label, e))
            return 1
        base = rec["prompt_tokens"] if base is None else base
        out.append((label, rec))
        print("%-30s %6d tokens  %+5d vs no preset   cost $%.5f" % (label, rec["prompt_tokens"], rec["prompt_tokens"] - base, float(rec["cost"] or 0)), flush=True)
    store = Path.home() / ".cache" / "pinew" / "tiers.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    first = out[0][1]
    store.write_text(json.dumps({"measured": time.strftime("%Y-%m-%d %H:%M:%S"), "model": first["model"], "pi": first["pi"],
                                 "note": "first request of a session, thinking low, real gateway", "rows": {l: r["prompt_tokens"] for l, r in out}}, indent=1))
    print("\nlabel: model=%s pi=%s, real gateway, n=1 per row (token counts of identical requests are deterministic). Saved to %s" % (first["model"], first["pi"], store))
    print("结论：上面每一行是这一档开局第一个请求的总 token 数；“+ grep,find,ls”那行减去第一行，就是三个搜索工具在真网关上的前缀代价。把整段贴给我。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
