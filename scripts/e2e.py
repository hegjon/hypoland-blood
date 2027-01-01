#!/usr/bin/env python3
"""Runs build/hypoland with real clients: foot, grim and the hyprctl of a Hyprland or Hypoland.

Everything happens in a runtime directory of its own, so a running session is left alone.

    blood build -o build/hypoland && scripts/e2e.py [--keep DIR]
"""
import json
import os
import pathlib
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
W, H = 1280, 720


class Session:
    def __init__(self, keep=None, options=(), outside=None):
        """Without a window, or in a window of the session `outside`."""
        self.dir = pathlib.Path(keep or tempfile.mkdtemp(prefix="hl-"))
        self.run = self.dir / "run"
        self.run.mkdir(mode=0o700, parents=True)
        self.env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        self.env["XDG_RUNTIME_DIR"] = str(self.run)
        where = ["--headless", "--size", f"{W}x{H}"]
        if outside:
            self.env["WAYLAND_DISPLAY"] = str(outside.run / outside.env["WAYLAND_DISPLAY"])
            where = []
        self.log = open(self.dir / "log", "w+")
        self.server = subprocess.Popen(
            [ROOT / "build/hypoland", *where, *options], env=self.env, stdout=self.log, stderr=self.log
        )
        self.wait(lambda: list(self.run.glob("hypr/*/.socket.sock")), "the sockets")
        self.env["HYPRLAND_INSTANCE_SIGNATURE"] = next(self.run.glob("hypr/*")).name
        self.env["WAYLAND_DISPLAY"] = "wayland-1"
        self.clients = []

    def wait(self, ready, what):
        end = time.time() + 5
        while time.time() < end:
            if self.server.poll() is not None:
                sys.exit(f"hypoland ended with {self.server.returncode}:\n{(self.dir / 'log').read_text()}")
            got = ready()
            if got:
                return got
            time.sleep(0.02)
        sys.exit(f"timed out waiting for {what}\n{(self.dir / 'log').read_text()}")

    def ctl(self, *args):
        return subprocess.run(["hyprctl", *args], env=self.env, capture_output=True, text=True, timeout=5).stdout.strip()

    def json(self, what):
        return json.loads(self.ctl("-j", what))

    def dispatch(self, code):
        got = self.ctl("dispatch", code)
        assert got == "ok", f"{code}: {got}"

    def foot(self, title, color):
        n = len(self.json("clients"))
        command = ["foot", "--config=/dev/null", f"--title={title}", f"--override=colors-dark.background={color}", "sleep", "60"]
        out = open(self.dir / f"foot-{title}", "w")
        self.clients.append(subprocess.Popen(command, env=self.env, stdout=out, stderr=out))
        self.wait(lambda: len(self.json("clients")) == n + 1, f"foot {title}")

    def windows(self):
        return {c["title"]: (*c["at"], *c["size"]) for c in self.json("clients")}

    def shot(self, name="shot"):
        """The screen as rows of RGB bytes, through grim."""
        path = self.dir / f"{name}.ppm"
        subprocess.run(["grim", "-t", "ppm", path], env=self.env, check=True, timeout=5)
        head, size, depth, px = path.read_bytes().split(b"\n", 3)
        assert (head, size, depth) == (b"P6", f"{W} {H}".encode(), b"255")
        return px

    def close(self):
        for c in self.clients:
            c.kill()
            c.wait()
        if self.server.poll() is None:
            self.server.send_signal(signal.SIGTERM)
        return self.server.wait(5)


def pixel(px, x, y):
    return px[(y * W + x) * 3:][:3].hex()


def eventually(s, check, what):
    s.wait(check, what)


def raw(s, *messages):
    """Sends bytes as a client and returns all the answer."""
    c = socket.socket(socket.AF_UNIX)
    c.settimeout(3)
    c.connect(str(s.run / "wayland-1"))
    for m in messages:
        c.sendall(m)
    got = b""
    while chunk := c.recv(65536):
        got += chunk
    return got


def message(obj, op, body=b""):
    return struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body


def main():
    keep = sys.argv[2] if sys.argv[1:2] == ["--keep"] else None
    s = Session(keep)
    colors = {"one": "aa0000", "two": "00aa00", "three": "0000aa"}

    assert s.json("clients") == [] and s.json("activewindow") == {}
    assert s.json("monitors")[0]["width"] == W
    print("ok hyprctl on an empty session")

    for title, color in colors.items():
        s.foot(title, color)
    # gaps_out 20, gaps_in 5, border 1
    want = {"one": (21, 21, 613, 678), "two": (646, 21, 613, 333), "three": (646, 366, 613, 333)}
    assert s.windows() == want, s.windows()
    print("ok three foot windows, tiled")

    def drawn():
        px = s.shot()
        return all(pixel(px, x + w - 20, y + h - 20) == colors[t] for t, (x, y, w, h) in s.windows().items())

    eventually(s, drawn, "every window to have its colour where hyprctl says it is")
    px = s.shot()
    assert pixel(px, 5, 5) == "111111" and pixel(px, 640, 300) == "111111", "the gaps show the background"
    assert pixel(px, 645, 400) == "ffffff" and pixel(px, 20, 100) == "444444", "only the focused window has the active border"
    print("ok grim sees them, their gaps and borders")

    s.dispatch('hl.dsp.focus({ direction = "left" })')
    assert s.json("activewindow")["title"] == "one"
    s.dispatch('hl.dsp.window.swap({ direction = "right" })')
    assert s.windows()["one"][0] == 646
    eventually(s, drawn, "the swapped windows to be drawn")
    s.dispatch('hl.dsp.layout("splitratio 0.3")')
    eventually(s, drawn, "the resized windows to be drawn")
    print("ok focus, swap and splitratio")

    s.dispatch("hl.dsp.window.move({ workspace = 2, follow = false })")
    assert len(s.windows()) == 3 and {w["id"]: w["windows"] for w in s.json("workspaces")} == {1: 2, 2: 1}
    s.dispatch("hl.dsp.focus({ workspace = 2 })")
    assert s.windows()["one"] == (21, 21, 1238, 678) and s.json("activeworkspace")["id"] == 2
    eventually(s, lambda: pixel(s.shot(), 1200, 600) == colors["one"], "workspace 2 to be drawn")
    print("ok workspaces")

    s.dispatch("hl.dsp.window.close()")
    eventually(s, lambda: len(s.json("clients")) == 2, "the window to close")
    s.clients[1].kill()
    eventually(s, lambda: len(s.json("clients")) == 1, "a killed client's window to go")
    s.dispatch("hl.dsp.focus({ workspace = 1 })")
    assert s.windows() == {"three": (21, 21, 1238, 678)}, s.windows()
    print("ok close and kill")

    assert "is not ported" in s.ctl("dispatch", "hl.dsp.window.pseudo()")
    assert s.ctl("dispatch", "workspace 2").startswith("error:")
    assert s.ctl("--batch", "version ; splash").count("\n\n\n") == 1
    print("ok errors and batches")

    # a request for an object that is not there, one that does not exist, and a size below the header
    for bad in (message(99, 0), message(1, 7), struct.pack("<II", 1, 4 << 16)):
        got = raw(s, bad)
        assert struct.unpack("<I", got[:4]) == (1,) and got[4:6] == b"\0\0", got
    raw_pool = message(1, 1, struct.pack("<I", 2)) + message(2, 0, struct.pack("<II", 3, 7) + b"wl_shm\0\0" + struct.pack("<II", 1, 3))
    raw(s, raw_pool, message(3, 0, struct.pack("<Ii", 4, 4096)))  # create_pool without its descriptor
    assert len(s.json("clients")) == 1
    print("ok malformed clients are cut off, the rest go on")

    before = cpu(s.server.pid)
    time.sleep(1)
    used = cpu(s.server.pid) - before
    assert used <= 2, f"{used} ticks in an idle second"
    fds = len(os.listdir(f"/proc/{s.server.pid}/fd"))
    for _ in range(50):
        s.json("clients")
        raw(s, message(99, 0))
    assert len(os.listdir(f"/proc/{s.server.pid}/fd")) == fds, "descriptors leak"
    print("ok idle when idle, no descriptors left behind")

    assert s.close() == 0, (s.dir / "log").read_text()
    left = [p.name for p in s.run.rglob("*") if p.name.startswith(("wayland-", "blood_"))]
    assert not left, left
    print("ok ends on SIGTERM and cleans up")
    if not keep:
        shutil.rmtree(s.dir)


def cpu(pid):
    f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
    return int(f[11]) + int(f[12])


if __name__ == "__main__":
    main()
