#!/usr/bin/env python3
"""Gives this port and a C++ Hypoland the same random binds and key presses, and compares which binds
run and which keys a client still gets.

Both run in windows of another C++ one, which gets the keys from a virtual keyboard. So this needs a
Wayland session, on a machine where that is no bother.

    scripts/compare_binds.py [--ref hypoland] [--port build/hypoland] [--seeds 50] [--first 0]
"""
import argparse
import os
import pathlib
import random
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

import compare

KEYS = {"A": 30, "B": 48, "C": 46, "D": 32}
MODIFIERS = {
    "SUPER_L": (125, 64), "SUPER_R": (126, 64), "SHIFT_L": (42, 1), "SHIFT_R": (54, 1), "CTRL_L": (29, 4), "ALT_L": (56, 8),
}
FLAGS = ["release", "non_consuming", "auto_consuming", "transparent", "ignore_mods", "submap_universal"]
CONFIG = """
fired = ""
function note(what, value) return function() fired = fired .. what .. " "; return value end end
function took() local all = fired; fired = ""; return all end
"""
QUIET = "hl.config({ input = { follow_mouse = 0, repeat_delay = 2000 } })\n"


class Keyboard:
    """A client with nothing but a virtual keyboard."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(path)
        self.last, self.down, self.data = 1, [], b""
        registry = self.new()
        self.send(1, 1, struct.pack("<I", registry))
        found = {}
        for obj, op, body in self.sync():
            if (obj, op) == (registry, 0):
                name, n = struct.unpack_from("<II", body)
                found[body[8:8 + n - 1].decode()] = name
        ids = []
        for interface in ("wl_seat", "zwp_virtual_keyboard_manager_v1"):
            text = interface.encode() + b"\0"
            ids.append(self.new())
            text = struct.pack("<I", len(text)) + text.ljust((len(text) + 3) // 4 * 4, b"\0")
            self.send(registry, 0, struct.pack("<I", found[interface]) + text + struct.pack("<II", 1, ids[-1]))
        self.id = self.new()
        self.send(ids[1], 0, struct.pack("<II", ids[0], self.id))
        keymap = subprocess.run(["xkbcli", "compile-keymap", "--layout", "us"], capture_output=True, check=True).stdout + b"\0"
        fd = os.memfd_create("keymap")
        os.write(fd, keymap)
        self.send(self.id, 0, struct.pack("<II", 1, len(keymap)), [fd])
        self.modifiers()
        self.sync()

    def new(self):
        self.last += 1
        return self.last

    def send(self, obj, op, body, fds=()):
        socket.send_fds(self.sock, [struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body], list(fds))

    def sync(self):
        callback, events = self.new(), []
        self.send(1, 0, struct.pack("<I", callback))
        while True:
            while len(self.data) >= 8 and len(self.data) >= struct.unpack_from("<I", self.data, 4)[0] >> 16:
                obj, word = struct.unpack_from("<II", self.data)
                body, self.data = self.data[8:word >> 16], self.data[word >> 16:]
                if (obj, word & 0xFFFF) == (1, 0):
                    sys.exit(f"virtual keyboard: {body}")
                if obj == callback:
                    return events
                events.append((obj, word & 0xFFFF, body))
            got = self.sock.recv(65536)
            if not got:
                sys.exit("virtual keyboard: cut off")
            self.data += got

    def modifiers(self):
        mask = 0
        for name in self.down:
            mask |= MODIFIERS.get(name, (0, 0))[1]
        self.send(self.id, 2, struct.pack("<IIII", mask, 0, 0, 0))

    def key(self, name, down):
        self.down.append(name) if down else self.down.remove(name)
        code = KEYS[name] if name in KEYS else MODIFIERS[name][0]
        self.send(self.id, 1, struct.pack("<III", time.monotonic_ns() // 1000000 & 0xFFFFFFFF, code, int(down)))
        if name in MODIFIERS:
            self.modifiers()
        self.sync()


def binds(rng):
    """Lua that binds a few keys, so few that they get in each other's way."""
    lines = []
    for n in range(rng.randint(2, 7)):
        parts = rng.sample(["SUPER", "SHIFT", "CTRL", "ALT"], rng.choice([0, 1, 1, 1, 2]))
        if rng.random() < 0.15:
            parts.append(rng.choice(list(MODIFIERS)))
        kind = rng.random()
        if kind < 0.1:
            parts.append(rng.choice(["code:38", "code:56"]))
        elif kind > 0.15 or not parts:
            parts += rng.sample(list(KEYS), rng.choice([1, 1, 1, 2, 2, 3]))
        flags = [f for f in FLAGS if rng.random() < 0.15]
        value = rng.choice(["", "", "", ", { ok = false }", ", { ok = true, pass_event = true }"])
        options = "{ " + ", ".join(f + " = true" for f in flags) + " }"
        line = f'hl.bind("{" + ".join(parts)}", note("{n}"{value}), {options})'
        if rng.random() < 0.15:
            line = f'hl.define_submap("sub"{rng.choice(["", chr(44) + " " + chr(34) + "reset" + chr(34)])}, function() {line} end)'
        lines.append(line)
    if any("define_submap" in l for l in lines):
        lines.append(f'hl.bind("{rng.choice(["SUPER + ", ""])}D", hl.dsp.submap("sub"))')
        if rng.random() < 0.4:
            lines.append('hl.define_submap("sub", function() hl.bind("catchall", note("any")) end)')
    return lines


def presses(rng, lines):
    """Keys that go down and up, at most five at once, and all are up in the end. Most are those of a
    bind, now and then with one too many, one missing or two the other way round."""
    side = {"SUPER": ["SUPER_L", "SUPER_L", "SUPER_R"], "SHIFT": ["SHIFT_L", "SHIFT_R"], "CTRL": ["CTRL_L"], "ALT": ["ALT_L"]}
    side.update({"code:38": ["A"], "code:56": ["B"], "catchall": ["C"]})
    combinations = [re.search(r'hl.bind\("([^"]*)"', line)[1].split(" + ") for line in lines]
    down, out = [], []

    def up():
        out.append((down.pop(rng.randrange(len(down))), False))

    for _ in range(rng.randint(4, 8)):
        keys = [rng.choice(side.get(k, [k])) for k in rng.choice(combinations)]
        if rng.random() < 0.2:
            keys.insert(rng.randint(0, len(keys)), rng.choice([*KEYS, *MODIFIERS]))
        if rng.random() < 0.1:
            keys.pop(rng.randrange(len(keys)))
        if rng.random() < 0.15:
            rng.shuffle(keys)
        while down and rng.random() < 0.8:
            up()
        for k in keys:
            if k in down:
                continue
            if len(down) == 5:
                up()
            down.append(k)
            out.append((k, True))
            if rng.random() < 0.08:
                up()
    while down:
        up()
    return out


class Inner(compare.Side):
    def ready(self, outer):
        """Opens a client that writes down what it gets."""
        self.typed = self.dir / "typed"
        self.clients["typed"] = subprocess.Popen(
            ["foot", "--config=/dev/null", "--title=typed", "sh", "-c", f"stty raw -echo; exec cat > {self.typed}"],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        end = time.time() + 10
        while not self.typed.exists() or self.json("activewindow").get("title") != "typed":
            if time.time() > end:
                sys.exit(f"{self.name}: no client\n{(self.dir / 'log').read_text()[-2000:]}")
            time.sleep(0.1)
        self.address = next(c["address"] for c in outer.json("clients") if c["pid"] == self.proc.pid)

    def play(self, outer, keyboard, keys):
        """What ran and what was typed after every key."""
        reply = outer.ctl("dispatch", f'hl.dsp.focus({{ window = "address:{self.address}" }})')
        assert reply == "ok" and outer.json("activewindow")["address"] == self.address, reply
        time.sleep(0.05)
        self.ctl("repl", "took()")
        start, out = self.typed.stat().st_size, []
        for name, down in keys:
            keyboard.key(name, down)
            time.sleep(0.012)
            out.append((f"{name} {'down' if down else 'up'}", self.ctl("repl", "took()").strip(), self.ctl("submap").strip()))
        time.sleep(0.05)
        return out, self.typed.read_bytes()[start:]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ref", default="hypoland")
    p.add_argument("--port", default=str(pathlib.Path(__file__).resolve().parent.parent / "build/hypoland"))
    p.add_argument("--seeds", type=int, default=50)
    p.add_argument("--first", type=int, default=0)
    o = p.parse_args()

    runtime = pathlib.Path(os.environ["XDG_RUNTIME_DIR"])
    files = runtime / "hl-config"
    files.mkdir(exist_ok=True)
    (files / "outer.lua").write_text(compare.REF_ONLY)
    (files / "ref.lua").write_text(compare.REF_ONLY + QUIET + CONFIG)
    (files / "port.lua").write_text(QUIET + CONFIG)
    sides, same, ran, typed = [], 0, 0, 0
    try:
        outer = compare.Side("outer", [o.ref, "--config", str(files / "outer.lua")], {"WAYLAND_DISPLAY": str(runtime / os.environ["WAYLAND_DISPLAY"])})
        sides.append(outer)
        time.sleep(1)
        if not outer.json("monitors"):
            outer.ctl("output", "create", "headless")
            time.sleep(1)
        here = str(outer.dir / outer.env["WAYLAND_DISPLAY"])
        for name, command in ("ref", o.ref), ("port", o.port):
            side = Inner(name, [command, "--config", str(files / f"{name}.lua")], {"WAYLAND_DISPLAY": here})
            sides.append(side)
            time.sleep(1)
            side.ready(outer)
        ref, port = sides[1:]
        print(ref.ctl("version").splitlines()[0])
        keyboard = Keyboard(here)
        for seed in range(o.first, o.first + o.seeds):
            rng = random.Random(seed)
            lines = binds(rng)
            keys = presses(rng, lines)
            results = []
            for side in (ref, port):
                side.ctl("dispatch", 'hl.dsp.submap("reset")')
                side.ctl("eval", 'hl.unbind("all")')
                replies = [side.ctl("eval", line) == "ok" for line in lines]
                results.append((replies, *side.play(outer, keyboard, keys)))
            a, b = results
            ran += sum(len(step[1].split()) for step in a[1])
            typed += len(a[2])
            if a == b:
                same += 1
                continue
            print(f"seed {seed}: different")
            for line, x, y in zip(lines, a[0], b[0]):
                print(f"    {line}" + ("" if x and y else f"   accepted: ref {x} port {y}"))
            for x, y in zip(a[1], b[1]):
                print(f"  {x[0]:13} {x[1]:8} {x[2]}" + ("" if x == y else f"   <- port {y[1:]}"))
            print(f"  typed: ref {a[2]} port {b[2]}")
            sys.stdout.flush()
    finally:
        for side in sides[::-1]:
            side.stop()
        shutil.rmtree(files, ignore_errors=True)
    print(f"{same} of {o.seeds} seeds the same, {ran} binds ran and {typed} bytes were typed")
    sys.exit(same != o.seeds)


if __name__ == "__main__":
    signal.alarm(1500)
    main()
