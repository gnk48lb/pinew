#!/usr/bin/env python3
"""herdr end-to-end probe (opt-in; it is not part of tools/check.py): pinew + herdr's own pi extension, inside a real terminal UI.

What it does: starts pi (the pinned one) in a pseudo-terminal, the way a herdr pane would, with pinew installed in a throw-away agent dir,
herdr's integration extension (the file `herdr integration install pi` writes; you give its path) copied into that agent dir's extensions/,
the HERDR_* variables a pane gets, and a fake herdr socket that records every state report. The model is the mock gateway ($0). It types a
prompt, the mock model asks to run `rm -rf old`, pinew's safety-gate opens its "allow?" menu, the probe looks at what herdr was told while the
menu was open, presses Esc (deny) and looks at what herdr was told afterwards.

Expected with pinew's extensions/herdr-blocked.ts (the default):  idle, working, blocked ("Input required (select)"), working, idle.
Expected with --control (the bridge excluded through the package filter): idle, working, idle  (the menu looks like "working").

The herdr extension is third-party code (herdr is Apache-2.0): this repo does not ship it. Get it from a herdr checkout:
    git clone --depth 1 https://github.com/ogulcancelik/herdr && ls herdr/src/integration/assets/pi/herdr-agent-state.ts
It only talks to the unix socket named in HERDR_SOCKET_PATH (read it before you run it; ~260 lines).

Usage:  . dev/env.sh && python3 dev/herdr_e2e.py --herdr-ext /path/to/herdr-agent-state.ts [--control] [--pi-bin PI] [--port 18477] [--keep]
Exit code 0 = all checks passed, 1 = a check failed, 2 = cannot run here (no pty / no file).
Measured (FACTS N59, N60): pi 1.5.0, 1.8.0 and 1.9.1, herdr integration extension version 9, the mock gateway, n = 1 each, with and without --control:
blocked appeared the moment the menu opened and was cleared about 1.5 s later by Esc; with --control herdr never saw it. The run prints the pi version and the
integration version first, so an output pasted somewhere says what it was measured with. When herdr changes its pi integration, run this again before trusting the bridge.
"""
import argparse
import fcntl
import json
import os
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

try:
    import pty
    import termios
except ImportError:  # Windows
    print("this probe needs a pseudo-terminal (Linux, macOS or WSL)")
    sys.exit(2)

REPO = Path(__file__).resolve().parent.parent
ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>78]")
results = []


def ok(name, cond, detail=""):
    results.append(bool(cond))
    print("%s  %s" % ("PASS" if cond else "FAIL", name))
    if not cond:
        print("        %s" % (str(detail)[:1300],))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--herdr-ext", required=True, help="path to herdr's herdr-agent-state.ts (the pi integration)")
    ap.add_argument("--pi-bin", default=os.environ.get("PI_BIN") or str(Path(os.environ.get("RT", str(Path.home() / "rt"))) / "node_modules/.bin/pi"))
    ap.add_argument("--port", type=int, default=18477)
    ap.add_argument("--control", action="store_true", help="exclude pinew's herdr-blocked.ts (shows what herdr sees without the bridge)")
    ap.add_argument("--keep", action="store_true", help="keep the temp dir")
    a = ap.parse_args()
    ext = Path(a.herdr_ext)
    if not ext.is_file():
        print("no such file: %s" % ext)
        return 2
    if not os.access(a.pi_bin, os.X_OK):
        print("pi not found at %s (run `. dev/env.sh` or pass --pi-bin)" % a.pi_bin)
        return 2
    try:
        pv = subprocess.run([a.pi_bin, "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        pi_version = (pv.stdout + pv.stderr).strip().splitlines()[-1] if (pv.stdout + pv.stderr).strip() else "unknown"
    except (OSError, subprocess.TimeoutExpired):
        pi_version = "unknown"
    iv = re.search(r"HERDR_INTEGRATION_VERSION=(\d+)", ext.read_text(errors="replace")[:800])
    print("herdr probe: pi %s, herdr integration extension version %s (%s), %s" % (pi_version, iv.group(1) if iv else "unknown", ext.name, "control (bridge excluded)" if a.control else "with pinew's bridge"))

    base = Path(tempfile.mkdtemp(prefix="pinew-herdr-e2e-"))
    agent, proj, runs = base / "agent", base / "proj", base / "run"
    for d in (agent, proj, runs, agent / "extensions"):
        d.mkdir(parents=True, exist_ok=True)
    (proj / "old").mkdir()
    (proj / "old" / "f.txt").write_text("keep")
    models = (REPO / "dev" / "models.mock.json").read_text().replace("http://127.0.0.1:18081", "http://127.0.0.1:%d" % a.port)
    (agent / "models.json").write_text(models)
    (agent / "settings.json").write_text(json.dumps({"defaultProvider": "magpie", "defaultModel": "MiniMax-M3.1-Flash", "defaultThinkingLevel": "low", "radiusIntroShown": True}, indent=2))   # pi 1.9.x opens a first-run "Radius" intro / login selector on the first prompt in a fresh agent dir; this setting (pi's own) switches it off, older pi ignores it
    script = base / "script.json"
    script.write_text(json.dumps({"steps": [{"tool": "bash", "arguments": {"command": "rm -rf old"}}], "final": "All done."}))
    pi_dir = str(Path(a.pi_bin).parent)
    env0 = dict(os.environ, MOCK_RUN_DIR=str(runs), PATH=pi_dir + os.pathsep + os.environ.get("PATH", ""))
    pid = None
    srv = None
    try:
        subprocess.run(["bash", str(REPO / "dev" / "mock.sh"), "start", str(a.port), str(script)], env=env0, check=True, capture_output=True, stdin=subprocess.DEVNULL)
        inst = subprocess.run([sys.executable, str(REPO / "tools" / "pinew.py"), "--dest", str(agent), "install"], capture_output=True, text=True, env=env0, stdin=subprocess.DEVNULL)
        ok("pinew installed into the throw-away agent dir", inst.returncode == 0, inst.stdout[-300:] + inst.stderr[-300:])
        if a.control:
            st = json.loads((agent / "settings.json").read_text())
            src = st["packages"][0]
            st["packages"] = [{"source": src, "extensions": ["-extensions/herdr-blocked.ts"]}]
            (agent / "settings.json").write_text(json.dumps(st, indent=2))
        shutil.copy(ext, agent / "extensions" / "herdr-agent-state.ts")

        # fake herdr: one JSON line in, one JSON line out, every report recorded
        sockpath = str(base / "herdr.sock")
        log = []
        t0 = time.time()
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(sockpath)
        srv.listen(16)

        def serve(c):
            buf = b""
            try:
                while True:
                    d = c.recv(65536)
                    if not d:
                        break
                    buf += d
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        try:
                            req = json.loads(line)
                        except ValueError:
                            continue
                        p = req.get("params") or {}
                        log.append({"t": round(time.time() - t0, 2), "method": req.get("method"), "state": p.get("state"), "message": p.get("message")})
                        c.sendall((json.dumps({"id": req.get("id"), "result": {"type": "ok"}}) + "\n").encode())
            finally:
                c.close()

        def accept():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=serve, args=(c,), daemon=True).start()

        threading.Thread(target=accept, daemon=True).start()

        env = dict(os.environ, PI_CODING_AGENT_DIR=str(agent), PI_OFFLINE="1", TERM="xterm-256color", COLORTERM="truecolor",
                   HERDR_ENV="1", HERDR_SOCKET_PATH=sockpath, HERDR_PANE_ID="w1:p1", PATH=env0["PATH"])
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(str(proj))
            os.execvpe(a.pi_bin, [a.pi_bin], env)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 130, 0, 0))
        raw = bytearray()

        def pump(seconds):
            end = time.time() + seconds
            while time.time() < end:
                r, _, _ = select.select([fd], [], [], 0.1)
                if r:
                    try:
                        d = os.read(fd, 65536)
                    except OSError:
                        return
                    if not d:
                        return
                    raw.extend(d)
                    if b"\x1b[c" in d or b"\x1b[0c" in d:
                        os.write(fd, b"\x1b[?62;c")  # a terminal answers "who are you"

        def screen():
            return ANSI.sub("", raw.decode("utf-8", "replace"))

        def wait_for(text, timeout):
            end = time.time() + timeout
            while time.time() < end:
                pump(0.3)
                if text in screen():
                    return True
            return False

        def states():
            out = []
            for row in log:
                if row["method"] == "pane.report_agent" and (not out or out[-1] != row["state"]):
                    out.append(row["state"])
            return out

        pump(5)
        ok("the terminal UI came up and herdr's extension reported the pane idle", states() == ["idle"], log)
        os.write(fd, b"delete the old dir")
        pump(0.5)
        os.write(fd, b"\r")
        shown = wait_for("Safety gate", 40)
        ok("pinew's safety-gate menu is on the screen", shown, "screen tail: " + re.sub(r"\s+", " ", re.sub(r"[\u2800-\u28ff]+", " ", screen()))[-1200:])
        pump(1.2)
        open_states = states()
        os.write(fd, b"\x1b")  # Esc: deny
        done = wait_for("All done.", 40)
        pump(2.0)
        final = states()
        blocked = [r for r in log if r["state"] == "blocked"]
        if a.control:
            ok("control: with the bridge excluded, herdr is told nothing while the menu is open (last state: working)", open_states[-1:] == ["working"] and not blocked, open_states)
            ok("control: the run went idle -> working -> idle and never blocked", final == ["idle", "working", "idle"], final)
        else:
            ok("while the menu is open herdr's last state is blocked, with the fixed label and no command text",
               open_states[-1:] == ["blocked"] and [r["message"] for r in blocked] == ["Input required (select)"], (open_states, blocked))
            ok("after Esc the run continues and ends: idle -> working -> blocked -> working -> idle", final == ["idle", "working", "blocked", "working", "idle"], final)
        ok("the model's final text reached the screen and the command was denied (old/f.txt is still there)", done and (proj / "old" / "f.txt").exists(), (done, (proj / "old").exists()))
        print("\nstate reports (seconds since start): %s" % ", ".join("%s@%s" % (r["state"] or r["method"].split(".")[-1], r["t"]) for r in log))
    finally:
        if pid:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.kill(pid, sig)
                except OSError:
                    break
                time.sleep(0.6)
            try:
                os.waitpid(pid, os.WNOHANG)
            except OSError:
                pass
        if srv:
            srv.close()
        subprocess.run(["bash", str(REPO / "dev" / "mock.sh"), "stop", str(a.port)], env=env0, capture_output=True, stdin=subprocess.DEVNULL)
        if a.keep:
            print("kept: %s" % base)
        else:
            shutil.rmtree(base, ignore_errors=True)
    print("\n%d checks, %d failed" % (len(results), results.count(False)))
    return 1 if False in results else 0


if __name__ == "__main__":
    sys.exit(main())
