# Changelog

## [1.1.0] - 2026-11-25

Mechanism release: install, migrate, update, undo and self-check. Nothing the model sees changes.

Added
- `tools/pinew.py` (standard library only): `status`, `install [--dry-run]`, `update [--from auto|FILE|DIR] [--to X.Y.Z]`, `undo [--all]`, `doctor`.
  - `install` migrates a copy of v1 made by `install_v1.py`: the 11 copied files whose bytes equal the measured v1 (or the package's own file) are backed up and removed, so pi no longer loads two copies (the `--preset` flag conflict) and nothing shadows the package; a modified copy is backed up and removed too (undo puts it back); your own files, `models.json`, `auth.json` and `sessions/` are never touched. Then it registers the package in `settings.json` `packages` (relative path, the form pi itself writes), places `AGENTS.md` and merges the two settings keys pinew owns. Each placed file/value has a hash record: what you edited is reported, never overwritten.
  - Journal first, atomic writes, read-back check. `undo` restores the agent dir byte for byte, also after `kill -9` at any of the 13 steps (tested).
  - `update --from auto` takes the newest `pinew-*.tar.gz` of the Windows Downloads folder (attachment mode); `update` without `--from` moves a git checkout to the newest `Release vX.Y.Z` commit or `vX.Y.Z` tag (`--to` goes back). The old folder is kept as `pinew.prev-<time>` (roll back with `update --from <that folder> --allow-downgrade`). Archives with paths that escape their folder are refused.
  - `doctor`: `pi list` shows the package once and every command pi loads (`/preset`, 5 templates, 2 skills) comes from the package (no model request).
- `tools/check.py`: the regression gate (pi 1.5.0 + mock gateway, no network, $0): package load, presets, safety gate, append-only prefix over a 3-request session, golden system+tools fingerprint, baseline/secret hygiene, and the installer scenarios (fresh, copied v1, modified v1, user files, kill -9 at every step, update from archive/git, refusals).
- `tools/smoke.py`: the one real-gateway check for the install (about $0.001): first-request prompt tokens before vs after must match within 70.
- `tools/golden/request.json`: fingerprint of the model-facing request; `docs/baseline/intentional-changes.txt`: baseline files that were changed on purpose (check.py fails on undeclared changes).

Changed
- `extensions/preset.ts` (baseline file, intentional): reads `<package>/config/presets.json` as the lowest layer (global `~/.pi/agent/presets.json` and project `.pi/presets.json` still win, same-named). `pi --preset explore` no longer needs a copy of `presets.json` in `~/.pi/agent` (it was a silent no-op without it), and updating the package updates the presets.
- `tools/collect-state.py` also prints the Windows Downloads folder, any `pinew-*.tar.gz` in it and `pinew.py status`.
- `dev/seed-check.sh` is now a thin wrapper around `tools/check.py`.

prefix: +0 tokens/request. The system + tools bytes of a fresh pinew install are identical (sha256) to the copied v1 (3,375 + 2,952 chars, about 1,601 tokens by the 4-chars-per-token estimate; mock gateway, pi 1.5.0, `tools/golden/request.json`). Real gateway: `python3 tools/smoke.py compare before after` checks it on the user's machine.

Known issues:
- `--preset X` overrides an explicit `--thinking` (`pi --preset deep --thinking low` sends high). Measured with pi 1.5.0 on the mock gateway (`tools/check.py` pins it; `docs/FACTS.md` G7). Planned for 1.2.0.

## [1.0.0] - 2026-11-23

Baseline. The files in `extensions/`, `skills/`, `prompts/` and `config/` are byte-identical to the "v1" pack that was measured in rounds 2-4 and lessons 0-8 (older documents call it "v1.2"; `docs/baseline/v1-SHA256SUMS.txt` has the hashes, `python3 tools/verify-baseline.py` checks them). Only the packaging is new:

- `package.json` with a pi manifest, so the pack can be installed with `pi install <path-or-git>`; `config/` holds the three files a package cannot ship (`AGENTS.md`, `settings.json`, `presets.json`) and still needs an installer.
- Tooling around it: `dev/` (mock gateway, RPC command lister, `seed-check.sh`), `tools/` (read-only `collect-state.py`, `verify-baseline.py`, `real-gateway/` request inspectors, the legacy v1 installer), `labs/` (lessons 1-8), `bench/` (arena v0.3), `archive/` (evidence), `docs/` (handoff, facts, roadmap).

prefix: +0 tokens/request compared with the measured v1 (same files; measured with MiniMax-M3.1-Flash on pi 1.5.0 — see `docs/FACTS.md` section C for what each part costs).

Known issues:
- Installing this package on a machine that already has v1 copied into `~/.pi/agent/` (what `tools/legacy/install_v1.py` does) makes pi exit at startup with `Flag "--preset" conflicts`. Recover with `pi -ne`. The 1.1.0 installer is meant to remove the copies first.
- `--preset X` overrides an explicit `--thinking` (`pi --preset deep --thinking low` sends high), although the header of `extensions/preset.ts` says CLI flags win; `--tools` is not affected. Measured with pi 1.5.0 on the mock gateway (`dev/seed-check.sh` checks it; `docs/FACTS.md` G7). Planned for 1.2.0.
