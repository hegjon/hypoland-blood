#!/usr/bin/env python3
"""Opens, changes and closes the same random layers on this port and on a C++ Hypoland or Hyprland, with a few
windows between them, and compares after each step where all of them are, what is reserved, what has the focus,
and which sizes the client was asked for.

Like compare.py, it needs a Wayland session on a machine where that is no bother.

    scripts/compare_layers.py [--ref hypoland] [--port build/hypoland] [--seeds 10] [--first 0] [--steps 60]
"""
import argparse
import os
import pathlib
import random
import shutil
import sys
import time

import compare
from layers import layers
from wl import Client, Layer, Refused


def state_of(rng, size):
    """What a client could set, in values that make sense more often than not."""
    anchor = rng.choice([0, 1, 2, 4, 8, 5, 9, 6, 10, 3, 12, 13, 14, 7, 11, 15, 15, 13, 14])
    w = 0 if anchor & 12 == 12 and rng.random() < 0.7 else rng.choice([1, 31, 200, 333, size[0], size[0] + 50])
    h = 0 if anchor & 3 == 3 and rng.random() < 0.7 else rng.choice([1, 25, 40, 151, size[1], size[1] + 50])
    got = {"anchor": anchor, "size": (w, h)}
    if rng.random() < 0.6:
        got["exclusive_zone"] = rng.choice([-1, 0, 1, 25, 40, 77, 300, 5000])
    if rng.random() < 0.4:
        got["margin"] = tuple(rng.choice([0, 0, 5, 12, 60, -10]) for _ in range(4))
    sides = [e for e in (1, 2, 4, 8) if anchor & e]
    if sides and rng.random() < 0.3:
        got["exclusive_edge"] = rng.choice(sides)
    if rng.random() < 0.3:
        got["keyboard_interactivity"] = rng.choice([0, 1, 2])
    return got


class Side:
    """One compositor, and the client with the layers."""

    def __init__(self, side):
        self.side = side
        self.client = Client(side.dir / side.env["WAYLAND_DISPLAY"])
        self.layers = {}

    def do(self, kind, name, value):
        if kind == "open":
            level, state = value
            self.layers[name] = Layer(self.client, name, level, 0xFF336699, **state)
        elif kind == "change":
            self.layers[name].set(**value)
        elif kind == "close":
            self.layers.pop(name).destroy()
        elif kind == "window":
            self.side.open(name)
        else:
            self.side.ctl("dispatch", value)

    def state(self):
        for _ in range(3):  # a size, the buffer for it, and what follows from that
            self.client.sync()
        windows, active, workspace, pointer, order = self.side.state()
        return {
            "layers": list(layers(self.side).items()),
            "reserved": self.side.json("monitors")[0]["reserved"],
            "sizes": {n: l.size for n, l in self.layers.items()},
            "windows": windows,
            "order": order,
            "active": active,
            "workspace": workspace,
            "pointer": pointer.strip(),
        }


def agree(sides, windows):
    """Both states once they are the same, or as they are after two seconds."""
    end = time.time() + 2
    while True:
        a, b = (s.state() for s in sides)
        if (a == b and len(a["windows"]) == windows) or time.time() > end:
            return a, b
        time.sleep(0.05)


def run(ref, port, seed, steps, size):
    rng = random.Random(seed)
    sides = [Side(ref), Side(port)]
    history, count, windows, open_layers = [], 0, 0, []
    compare.begin((ref, port), size)
    for _ in range(steps):
        kinds = {
            "open": 5 if len(open_layers) < 7 else 0, "change": 6 if open_layers else 0, "close": 2 if open_layers else 0,
            "window": 2 if windows < 4 else 0, "focus": 2, "show": 1, "layer": 2 if open_layers else 0,
        }
        kind = rng.choices(list(kinds), kinds.values())[0]
        name = rng.choice(open_layers) if kind in ("change", "close", "layer") else f"{'w' if kind == 'window' else 'l'}{count}"
        value = None
        if kind == "open":
            value = rng.randrange(4), state_of(rng, size)
            open_layers.append(name)
            count += 1
        elif kind == "change":
            value = state_of(rng, size)
        elif kind == "layer":
            kind, value = "change", {"layer": rng.randrange(4)}
        elif kind == "close":
            open_layers.remove(name)
        elif kind == "window":
            count += 1
            windows += 1
        elif kind == "focus":
            value = f'hl.dsp.focus({{ direction = "{rng.choice(["left", "right", "up", "down"])}" }})'
        elif kind == "show":
            value = f"hl.dsp.focus({{ workspace = {rng.randint(1, 2)} }})"
        history.append(f"{kind} {name} {value}")
        ended = []
        for s in sides:
            try:
                s.do(kind, name, value)
                s.client.sync()
            except AssertionError as e:
                stat = pathlib.Path(f"/proc/{s.side.proc.pid}/stat")
                print(f"seed {seed}: {s.side.name} says nothing after {len(history)} steps: {history[-3:]}")
                print(f"  ended with {s.side.proc.poll()}, {stat.read_text()[:200] if stat.exists() else 'gone'}")
                raise e
            except Refused as e:
                ended.append((e.interface, e.code, e.message))
        if ended:
            # both have to end the client for the same reason, and that is the end of this run
            if len(ended) == 2 and ended[0] == ended[1]:
                print(f"seed {seed}: the same through {len(history)} steps, then both say {ended[0]}")
                return True
            a, b = ended, None
        else:
            a, b = agree(sides, windows)
        if a != b:
            print(f"seed {seed}: different after {len(history)} steps")
            print("\n".join("    " + h for h in history[-10:]))
            if b is None:
                print("  ended by one, or for another reason:", a)
            else:
                for key in a:
                    print(f"  {key}: {a[key]}" + ("" if a[key] == b[key] else f"\n    port: {b[key]}"))
            return False
    print(f"seed {seed}: the same through {len(history)} steps, {count - windows} layers, {windows} windows")
    return True


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ref", default="hypoland")
    p.add_argument("--port", default=str(pathlib.Path(__file__).resolve().parent.parent / "build/hypoland"))
    p.add_argument("--seeds", type=int, default=10)
    p.add_argument("--first", type=int, default=0)
    p.add_argument("--steps", type=int, default=60)
    o = p.parse_args()

    here = os.environ["WAYLAND_DISPLAY"]
    if not here.startswith("/"):
        here = f"{os.environ['XDG_RUNTIME_DIR']}/{here}"
    same = 0
    for seed in range(o.first, o.first + o.seeds):
        config = compare.CONFIG % (2, "true", "false")
        files = pathlib.Path(os.environ["XDG_RUNTIME_DIR"]) / "hl-config"
        files.mkdir(exist_ok=True)
        (files / "ref.lua").write_text(config + compare.REF_ONLY)
        (files / "port.lua").write_text(config)
        ref = compare.Side("ref", [o.ref, "--config", str(files / "ref.lua")], {"WAYLAND_DISPLAY": here})
        port = None
        try:
            time.sleep(1)
            size = compare.headless(ref, seed)
            if seed == o.first:
                print(ref.ctl("version").splitlines()[0], "on", ref.env["WAYLAND_DISPLAY"])
            port = compare.Side("port", [o.port, "--headless", "--size", "%dx%d" % size, "--config", str(files / "port.lua")])
            same += run(ref, port, seed, o.steps, size)
        finally:
            ref.stop()
            if port:
                port.stop()
            shutil.rmtree(files, ignore_errors=True)
        sys.stdout.flush()
    print(f"{same} of {o.seeds} seeds the same")
    sys.exit(same != o.seeds)


if __name__ == "__main__":
    main()
