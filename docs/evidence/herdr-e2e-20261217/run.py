#!/usr/bin/env python3
"""Scratch experiment (not part of the repo): pinew + herdr's own pi extension (integration v9, copied from herdr's source) inside a real PTY TUI,
talking to a fake herdr socket; the model is the mock gateway. Prints a timeline of what herdr would have been told."""
import fcntl, json, os, pty, re, select, shutil, signal, socket, struct, subprocess, sys, termios, threading, time
from pathlib import Path

REPO = Path("/home/claude/v151/pinew")
BASE = Path("/tmp/an/herdr-e2e")
PI = os.environ.get("PI_BIN", "/root/rt/node_modules/.bin/pi")
PORT = int(os.environ.get("E2E_PORT", "18477"))
HERDR_EXT = Path("/tmp/an/herdr-src/herdr/src/integration/assets/pi/herdr-agent-state.ts")
WITH_BRIDGE = os.environ.get("E2E_BRIDGE", "1") == "1"

for d in ("agent", "proj", "run"):
    shutil.rmtree(BASE / d, ignore_errors=True)
agent, proj, run = BASE / "agent", BASE / "proj", BASE / "run"
agent.mkdir(); proj.mkdir(); run.mkdir()
(proj / "old").mkdir(); (proj / "old" / "f.txt").write_text("keep")
models = (REPO / "dev" / "models.mock.json").read_text().replace("http://127.0.0.1:18081", "http://127.0.0.1:%d" % PORT)
(agent / "models.json").write_text(models)
(agent / "settings.json").write_text(json.dumps({"defaultProvider": "magpie", "defaultModel": "MiniMax-M3.1-Flash", "defaultThinkingLevel": "low"}, indent=2))
script = BASE / "script.json"
script.write_text(json.dumps({"steps": [{"tool": "bash", "arguments": {"command": "rm -rf old"}}], "final": "All done."}))

env0 = dict(os.environ, MOCK_RUN_DIR=str(run))
subprocess.run(["bash", str(REPO / "dev" / "mock.sh"), "start", str(PORT), str(script)], env=env0, check=True, capture_output=True)
rc = subprocess.run([sys.executable, str(REPO / "tools" / "pinew.py"), "--dest", str(agent), "install"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
print("pinew install rc", rc.returncode)
(agent / "extensions").mkdir(exist_ok=True)
shutil.copy(HERDR_EXT, agent / "extensions" / "herdr-agent-state.ts")
if not WITH_BRIDGE:
    # simulate "without the bridge": make pi skip pinew's herdr-blocked by running without the gate variables is not possible, so hide the file in a copy of the package
    print("NOTE: E2E_BRIDGE=0 requested (not implemented in this script; run with git stash of the bridge instead)")

sockpath = str(BASE / "herdr.sock")
try:
    os.unlink(sockpath)
except OSError:
    pass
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
                log.append((round(time.time() - t0, 2), req.get("method"), {k: v for k, v in (req.get("params") or {}).items() if k in ("state", "message", "seq")}))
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
           HERDR_ENV="1", HERDR_SOCKET_PATH=sockpath, HERDR_PANE_ID="w1:p1")
pid, fd = pty.fork()
if pid == 0:
    os.chdir(str(proj))
    os.execvpe(PI, [PI], env)
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 130, 0, 0))
ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>78]")
raw = b""

def pump(seconds):
    global raw
    end = time.time() + seconds
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                d = os.read(fd, 65536)
            except OSError:
                return False
            if not d:
                return False
            raw += d
            # answer the usual terminal queries so the TUI does not wait for them
            if b"\x1b[c" in d or b"\x1b[0c" in d:
                os.write(fd, b"\x1b[?62;c")
    return True

def screen():
    return ANSI.sub("", raw.decode("utf-8", "replace"))

def wait_for(text, timeout):
    end = time.time() + timeout
    while time.time() < end:
        pump(0.3)
        if text in screen():
            return True
    return False

def stamp(msg):
    print("[%5.1fs] %s" % (time.time() - t0, msg), flush=True)

try:
    pump(5)
    stamp("started; screen has %d chars; socket log so far: %s" % (len(screen()), log))
    os.write(fd, b"delete the old dir")
    pump(0.5)
    os.write(fd, b"\r")
    stamp("prompt sent")
    seen = wait_for("Safety gate", 40)
    stamp("dialog on screen: %s" % seen)
    pump(1.0)
    stamp("socket log while the dialog is open: %s" % log)
    tail = screen()[-700:]
    print("---- screen tail ----\n" + tail + "\n---------------------")
    os.write(fd, b"\x1b")
    stamp("sent Esc (cancel the dialog)")
    done = wait_for("All done.", 40)
    stamp("model's final text on screen: %s" % done)
    pump(2.0)
    stamp("socket log at the end: %s" % log)
    stamp("old/f.txt still exists: %s" % (proj / "old" / "f.txt").exists())
finally:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    time.sleep(0.5)
    subprocess.run(["bash", str(REPO / "dev" / "mock.sh"), "stop", str(PORT)], env=env0, capture_output=True)
    print("\nFULL SOCKET LOG:")
    for row in log:
        print("  ", row)
