#!/usr/bin/env python3
"""Real-gateway check for automatic compaction (pinew v2.1.1, FACTS N48): does pi compact in the middle of a task on YOUR gateway and model, does the task
carry on, and do facts from before the compaction survive in the summary? Costs a few cents (about 120k input tokens), takes a few minutes. Run it in WSL.

    python3 tools/compact-check.py                      # the model your settings.json defaults to
    python3 tools/compact-check.py --model magpie/minimax-code/MiniMax-M3.1-Flash
    python3 tools/compact-check.py --dry-run            # say what it would do, send nothing

What it does: makes a throw-away agent dir in /tmp (symlinks to your models.json and auth.json, so no key is ever copied; a settings.json of its own whose
compaction trigger is low: the override is `compaction.modelOverrides["provider/model"].reserveTokens = window - 20000`, `keepRecentTokens 3000`), writes
four text files (about 32 KB each, a code word on the first line of each), and runs
    pi -p ... --mode json --no-session --tools read    (no extensions, no skills, no context files: only pi's own compaction is being tested)
asking the model to read them one by one, say `FILE n: <word>` after each, and finally list the four code words. The context passes 20k tokens after about two
reads, so pi has to compact once or twice on the way; the last answer needs words that are only in the summary by then. It reads the events pi prints
and says PASS / PARTIAL / FAIL / INCONCLUSIVE. Your ~/.pi, your sessions and your settings are not touched (nothing is written there); the temp folder is deleted at
the end (it holds no secret even if the run is killed: only links and a settings.json). Keys are never printed. Every number carries the model, the window and the pi version.

PASS: compacted at least once without an error, the task finished, all four code words came back in order.
PARTIAL: compaction works, but a code word is missing from the final answer (the summary lost it, or the model did not follow the task): do not trust it with long tasks yet.
FAIL: a compaction ended with an error, the run itself failed, or the prompt went well past the trigger and pi did not compact (the override was not honoured).
INCONCLUSIVE: the prompt never reached the trigger (raise --file-kb), or the gateway reports no token usage so nothing can be compared with the trigger.
Exit code: 0 PASS, 1 anything else, 2 could not start.
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

THRESHOLD = 20_000          # the compaction trigger used by this check (prompt tokens)
KEEP_RECENT = 3_000         # keepRecentTokens override: small, so the prompt after a compaction is well below the trigger
N_FILES = 4
WORDS = ["amber", "basalt", "cobalt", "dunlin", "ermine", "fescue", "garnet", "heron", "indigo", "juniper", "kestrel", "lichen", "marten", "nutmeg", "osprey", "pumice",
         "quince", "russet", "sorrel", "tamarind", "umber", "vetch", "willow", "yarrow"]
VOCAB = ("table river signal paper window engine garden bridge cable shadow market orange silver planet record ladder button pocket lantern harbor meadow pencil "
         "thread canvas forest memory copper violet anchor basket castle desert fabric galaxy hammer island jacket kettle lemon magnet needle ocean puzzle rocket").split()
PROMPT = ("This folder has four text files: notes_1.txt, notes_2.txt, notes_3.txt and notes_4.txt. Read them one at a time, in that order, with the read tool "
          "(one file per step; do not use any other tool). The first line of each file is `CODEWORD: <word>`. After reading each file, write one line "
          "`FILE <n>: <word>` before you read the next. When you have read all four, answer with ONE line containing the four code words in order, separated by "
          "commas, and nothing else.")


def make_words(seed=None):
    return random.Random(seed).sample(WORDS, N_FILES)


def write_files(work, words, file_kb, seed=None):
    rng = random.Random("filler:%s" % seed)
    for i, w in enumerate(words, 1):
        lines, size = ["CODEWORD: " + w], len("CODEWORD: " + w) + 1
        while size < file_kb * 1000:
            line = " ".join(rng.choice(VOCAB) for _ in range(rng.randint(9, 13)))
            lines.append(line)
            size += len(line) + 1
        (work / ("notes_%d.txt" % i)).write_text("\n".join(lines) + "\n", encoding="utf-8")


def redact(text):
    return re.sub(r"(sk-|key-|Bearer\s+)[A-Za-z0-9_.\-]{8,}", r"\1***", text or "")


def say(*a):
    print(*a, flush=True)


class Stop(Exception):
    pass


def load_json(path, what):
    try:
        v = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise Stop("cannot read %s: %s" % (what, e.strerror or e))
    except ValueError as e:
        raise Stop("%s is not valid JSON: %s" % (what, e))
    if not isinstance(v, dict):
        raise Stop("%s is not a JSON object" % what)
    return v


def pick_model(agent, want):
    """-> (provider name, model id, provider dict, model dict). Only this one entry is ever copied."""
    models = load_json(agent / "models.json", "models.json")
    provs = models.get("providers")
    if not isinstance(provs, dict) or not provs:
        raise Stop("no providers in %s: this check needs a custom provider (your gateway) declared in models.json" % (agent / "models.json"))
    keys = []
    for pname, prov in provs.items():
        for m in (prov.get("models") if isinstance(prov, dict) and isinstance(prov.get("models"), list) else []):
            if isinstance(m, dict) and isinstance(m.get("id"), str):
                keys.append((pname, m["id"], prov, m))
    if not keys:
        raise Stop("no models declared in models.json")
    if not want:
        st = load_json(agent / "settings.json", "settings.json") if (agent / "settings.json").is_file() else {}
        dp, dm = st.get("defaultProvider"), st.get("defaultModel")
        if isinstance(dp, str) and isinstance(dm, str):
            want = dp + "/" + dm
    if not want:
        raise Stop("settings.json has no defaultProvider / defaultModel: pass --model provider/id. Declared: " + ", ".join("%s/%s" % (k[0], k[1]) for k in keys))
    for pname, mid, prov, m in keys:
        if "%s/%s" % (pname, mid) == want:
            return pname, mid, prov, m
    raise Stop("%r is not declared in models.json. Declared: %s" % (want, ", ".join("%s/%s" % (k[0], k[1]) for k in keys)))


def judge(events, words, rc, threshold=THRESHOLD):
    """-> (verdict, why, numbers). Pure: takes the parsed `--mode json` events, the four code words and pi's exit code."""
    comps, errors, prompts, final, assistants, cost = [], [], [], "", 0, 0.0
    for e in events:
        t = e.get("type")
        if t == "compaction_end":
            if e.get("errorMessage"):
                errors.append(redact(str(e["errorMessage"]))[:200])
            elif e.get("result"):
                r = e["result"] or {}
                comps.append({"reason": e.get("reason"), "before": r.get("tokensBefore"), "after": r.get("estimatedTokensAfter")})
        elif t == "message_end" and (e.get("message") or {}).get("role") == "assistant":
            m = e["message"]
            u = m.get("usage") or {}
            assistants += 1
            prompts.append((u.get("input") or 0) + (u.get("cacheRead") or 0) + (u.get("cacheWrite") or 0))
            cost += ((u.get("cost") or {}).get("total") or 0)
            if m.get("stopReason") not in ("toolUse", "tool_use"):
                final = "".join(c.get("text", "") for c in (m.get("content") or []) if isinstance(c, dict) and c.get("type") == "text")
    nums = {"compactions": comps, "errors": errors, "assistant_messages": assistants, "max_prompt": max(prompts) if prompts else 0, "cost": cost, "final": final.strip()}
    if rc != 0 and not assistants:
        return "FAIL", "pi exited with code %s before any answer" % rc, nums
    if errors:
        return "FAIL", "a compaction ended with an error: " + errors[0], nums
    if not comps:
        if assistants and not any(prompts):
            return "INCONCLUSIVE", "the gateway reported no token usage in any reply, so pi cannot see the context grow and nothing can be judged here", nums
        if nums["max_prompt"] >= threshold + 2000:
            return "FAIL", "the prompt reached %s tokens (trigger %s) and pi did not compact: the override was not honoured" % (format(nums["max_prompt"], ","), format(threshold, ",")), nums
        return "INCONCLUSIVE", "the prompt never reached the trigger (largest %s tokens, trigger %s): raise --file-kb" % (format(nums["max_prompt"], ","), format(threshold, ",")), nums
    if rc != 0:
        return "FAIL", "pi exited with code %s after compacting" % rc, nums
    pos, ok_order = 0, True
    low = final.lower()
    for w in words:
        i = low.find(w, pos)
        if i < 0:
            ok_order = False
            break
        pos = i + len(w)
    if not ok_order:
        missing = [w for w in words if w not in low]
        return "PARTIAL", "compaction worked and the task finished, but the final answer lacks %s" % (", ".join(missing) if missing else "the right order"), nums
    return "PASS", "%d compaction(s) without error, the task finished, all %d code words came back in order" % (len(comps), len(words)), nums


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--agent-dir", help="where models.json lives (default: $PI_CODING_AGENT_DIR or ~/.pi/agent)")
    ap.add_argument("--model", help="provider/id as declared in models.json (default: the settings.json defaults)")
    ap.add_argument("--pi", help="the pi binary (default: pi on PATH)")
    ap.add_argument("--file-kb", type=int, default=32, help="size of each text file in KB (default 32 = about 8k tokens)")
    ap.add_argument("--seed", help="fix the code words (tests); default: random each run")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the temp folder (links and settings only; delete it yourself)")
    a = ap.parse_args(argv)
    agent = Path(a.agent_dir or os.environ.get("PI_CODING_AGENT_DIR") or (Path.home() / ".pi" / "agent")).expanduser()
    pi = a.pi or shutil.which("pi")
    try:
        if not pi:
            raise Stop("pi was not found on PATH (use --pi)")
        pname, mid, prov, model = pick_model(agent, a.model)
        window = model.get("contextWindow")
        if not isinstance(window, int) or window < THRESHOLD + 40_000:
            raise Stop("%s/%s has no usable contextWindow (%r) in models.json; this check needs one of at least %s" % (pname, mid, window, format(THRESHOLD + 40_000, ",")))
    except Stop as e:
        say("compact-check: " + str(e))
        return 2
    key = "%s/%s" % (pname, mid)
    try:
        ver = (subprocess.run([pi, "--version"], capture_output=True, text=True, timeout=60).stdout.strip().splitlines() or ["?"])[-1]
    except (OSError, subprocess.SubprocessError) as e:
        say("compact-check: cannot run %s: %s" % (pi, e))
        return 2
    reserve = window - THRESHOLD
    price = ((model.get("cost") or {}).get("input")) if isinstance(model.get("cost"), dict) else None
    say("compact-check: pi %s · %s · window %s · trigger %s (reserveTokens %s, keepRecentTokens %s) · 1 run on your real gateway" % (ver, key, format(window, ","), format(THRESHOLD, ","), format(reserve, ","), format(KEEP_RECENT, ",")))
    if a.dry_run:
        say("(--dry-run) would make a temp agent dir (links to your models.json / auth.json plus its own settings.json), write %d files of %d KB, and run pi once (about 120k input tokens). Nothing was sent." % (N_FILES, a.file_kb))
        say("结论：这是 --dry-run，什么都没发；去掉 --dry-run 才会真跑（约 $0.03–0.1，几分钟）。")
        return 0
    words = make_words(a.seed)
    tmp = Path(tempfile.mkdtemp(prefix="pinew-compact-check-"))
    os.chmod(tmp, 0o700)
    try:
        ta, work = tmp / "agent", tmp / "work"
        ta.mkdir(mode=0o700)
        work.mkdir()
        (ta / "models.json").symlink_to((agent / "models.json").resolve())
        if (agent / "auth.json").is_file():
            (ta / "auth.json").symlink_to((agent / "auth.json").resolve())
        (ta / "settings.json").write_text(json.dumps({"defaultProvider": pname, "defaultModel": mid, "defaultThinkingLevel": "low",
                                                      "compaction": {"modelOverrides": {key: {"reserveTokens": reserve, "keepRecentTokens": KEEP_RECENT}}}}, indent=1), encoding="utf-8")
        write_files(work, words, a.file_kb, a.seed)
        env = dict(os.environ, PI_CODING_AGENT_DIR=str(ta), PI_OFFLINE="1")
        cmd = [pi, "-p", PROMPT, "--mode", "json", "--no-session", "--tools", "read", "--no-extensions", "--no-skills", "--no-prompt-templates", "--no-context-files"]
        t0 = time.time()
        try:
            r = subprocess.run(cmd, cwd=str(work), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=a.timeout, env=env)
            out, err, rc = r.stdout, r.stderr, r.returncode
        except subprocess.TimeoutExpired as e:
            out, err, rc = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), "timed out after %d s" % a.timeout, 124
        wall = time.time() - t0
    finally:
        if a.keep:
            say("kept: %s (links and settings only; delete it when you are done)" % tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    events = []
    for line in out.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    verdict, why, n = judge(events, words, rc)
    say("run: %d model replies, %.0f s, largest prompt %s, cost of the replies %s" % (n["assistant_messages"], wall,
        ("%s tokens" % format(n["max_prompt"], ",")) if n["max_prompt"] else "not reported", ("$%.4f" % n["cost"]) if n["cost"] else "not reported"))
    for i, c in enumerate(n["compactions"], 1):
        est = ("; summary request about $%.4f" % ((c["before"] or 0) / 1e6 * price)) if price and c["before"] else ""
        say("  compaction %d (%s): %s -> %s tokens%s" % (i, c["reason"], format(c["before"] or 0, ","), format(c["after"] or 0, ","), est))
    for e in n["errors"]:
        say("  compaction error: " + e)
    if n["final"]:
        say("final answer: %s   (expected: %s)" % (redact(n["final"])[:160], ", ".join(words)))
    elif rc != 0:
        say("pi said: " + redact((err or "").strip())[-300:])
    say("VERDICT %s: %s" % (verdict, why))
    zh = {"PASS": "通过：pi 在你的网关和模型上会在任务中途自动压缩、压完接着做完、早先的内容没丢。可以请你开 `python3 ~/pinew/tools/pinew.py compact-at 350k`（可撤销）。",
          "PARTIAL": "压缩本身能用，但最后答案缺了东西（摘要丢了内容，或模型没按任务来）。先别开 compact-at，把上面的输出贴给我。",
          "FAIL": "不通过：先别开 compact-at，把上面的输出贴给我，我来查原因。",
          "INCONCLUSIVE": "没测出来：提示词没涨到触发点，或网关没回报 token 用量。把上面的输出贴给我，我来调一下再请你跑。"}[verdict]
    say("结论：" + zh)
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
