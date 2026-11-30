#!/usr/bin/env python3
"""tools/arena-candidate.py - the folder that makes `bench/arena` run pinew exactly the way it is installed (v2.0 acceptance).

    python3 tools/arena-candidate.py [OUTDIR]       # default OUTDIR: ~/.cache/pinew/arena-candidate

The arena's `--pi-config DIR` layers DIR on top of its blank baseline pi config: `settings.json` is merged key by key, every other
file is added. This script writes

    OUTDIR/settings.json   {"packages": ["<this repo>"], + the keys pinew owns (config/settings.json)}
    OUTDIR/AGENTS.md       config/AGENTS.md, i.e. the rules `pinew.py install` places in ~/.pi/agent

so the pinew arm loads the package BY PATH (extensions, prompt templates, skills, packaged presets), the same way pi loads it on your
machine, instead of a copy of its files. Everything else (provider, model, models.json) stays the arena's blank baseline, so baseline
and pinew arms use the same gateway entry. Nothing outside OUTDIR is written; the folder is rebuilt from scratch on every call.
"""
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def build(outdir):
    out = Path(outdir).expanduser().resolve()
    if out.exists():
        shutil.rmtree(str(out))                           # our own folder, rebuilt each time
    out.mkdir(parents=True)
    settings = {"packages": [str(REPO)]}
    settings.update(json.loads((REPO / "config" / "settings.json").read_text(encoding="utf-8")))
    (out / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(str(REPO / "config" / "AGENTS.md"), str(out / "AGENTS.md"))
    return out


def main():
    out = build(sys.argv[1] if len(sys.argv) > 1 else Path.home() / ".cache" / "pinew" / "arena-candidate")
    print("candidate overlay written to %s" % out)
    print("  settings.json: %s" % (out / "settings.json").read_text(encoding="utf-8").replace("\n", " "))
    print("use it:  python3 arena.py suite --label pinew --agents pi --pi-thinking low --pi-config %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
