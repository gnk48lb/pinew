#!/usr/bin/env python3
"""tools/arena-candidate.py - the folder that makes `bench/arena` run pinew exactly the way it is installed (v2.0 acceptance).

    python3 tools/arena-candidate.py [OUTDIR]       # default OUTDIR: ~/.cache/pinew/arena-candidate
    python3 tools/arena-candidate.py --fingerprint   # the payload fingerprint of this checkout; writes nothing

The arena's `--pi-config DIR` layers DIR on top of its blank baseline pi config: `settings.json` is merged key by key, every other
file is added. This script writes

    OUTDIR/settings.json   {"packages": ["<this repo>"], + the keys pinew owns (config/settings.json)}
    OUTDIR/AGENTS.md       config/AGENTS.md, i.e. the rules `pinew.py install` places in ~/.pi/agent

so the pinew arm loads the package BY PATH (extensions, prompt templates, skills, packaged presets), the same way pi loads it on your
machine, instead of a copy of its files. Everything else (provider, model, models.json) stays the arena's blank baseline, so baseline
and pinew arms use the same gateway entry. Nothing outside OUTDIR is written; the folder is rebuilt from scratch on every call (and an
existing OUTDIR that holds anything but these two files is left alone: it is not ours).

The overlay's digest only covers settings.json and AGENTS.md; the extensions, prompt templates and skills are read from this repo by path.
Their content fingerprint (PAYLOAD_DIRS, hashed by bench/arena's `payload_parts`, independent of where the repo lives) is what
tools/acceptance.py hands the arena as --payload-dir, so every pinew row says which payload it ran.  `--fingerprint` prints the value for
a checkout (release notes, checks).
"""
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PAYLOAD_DIRS = ("extensions", "config", "prompts", "skills")      # the same list as in tools/acceptance.py (tools/check.py compares them)
OWN_FILES = {"settings.json", "AGENTS.md"}


def fingerprint(repo=REPO):
    """(short digest, {directory: digest}) of the payload folders of the checkout at `repo`."""
    sys.path.insert(0, str(Path(repo) / "bench" / "arena"))
    try:
        import arena_core
    finally:
        sys.path.pop(0)
    parts = arena_core.payload_parts([str(Path(repo) / d) for d in PAYLOAD_DIRS])
    return arena_core.payload_sha(parts), parts


def build(outdir):
    out = Path(outdir).expanduser().resolve()
    if out.exists():
        if not out.is_dir() or {p.name for p in out.iterdir()} - OWN_FILES:
            raise SystemExit("%s exists and is not a folder this script wrote (it holds more than %s); not touching it"
                             % (out, " and ".join(sorted(OWN_FILES))))
        shutil.rmtree(str(out))                           # our own folder, rebuilt each time
    out.mkdir(parents=True)
    settings = {"packages": [str(REPO)]}
    settings.update(json.loads((REPO / "config" / "settings.json").read_text(encoding="utf-8")))
    (out / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(str(REPO / "config" / "AGENTS.md"), str(out / "AGENTS.md"))
    return out


def main():
    args = sys.argv[1:]
    if args == ["--fingerprint"]:
        sha, parts = fingerprint()
        print("payload fingerprint %s (%s)" % (sha, ", ".join("%s %s" % kv for kv in parts.items())))
        return 0
    if len(args) > 1 or (args and args[0].startswith("-")):
        print(__doc__.split("\n\n")[1].rstrip())
        return 2
    out = build(args[0] if args else Path.home() / ".cache" / "pinew" / "arena-candidate")
    print("candidate overlay written to %s" % out)
    print("  settings.json: %s" % (out / "settings.json").read_text(encoding="utf-8").replace("\n", " "))
    print("use it:  python3 arena.py suite --label pinew --agents pi --pi-thinking low --pi-config %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
