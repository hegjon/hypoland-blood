#!/usr/bin/env python3
"""The same as compare.py with a pointer that a client moves: windows are moved and resized with binds on its buttons,
clicked and pointed at, between and during the dispatches. Both sides are compared after every movement.

    scripts/compare_mouse.py [--ref hypoland] [--port build/hypoland] [--seeds 10] [--first 0] [--steps 60]
"""
import argparse
import os
import pathlib
import random
import shutil
import sys
import time

import compare
from wl import Client

MOVE, RESIZE, CLICK = 272, 273, 274


def config(rng):
    """Everything that the pointer goes by, and the defaults more often than not."""
    pick = lambda usual, *others: rng.choice([usual] * (len(others) + 1) + [*others])
    ratio = pick("", "{ keep_aspect_ratio = true }", "{ keep_aspect_ratio = false }")
    return f"""hl.config({{
    general = {{ gaps_in = {pick(5, 0)}, gaps_out = {pick(20, 0)}, border_size = {pick(1, 0, 4)}, layout = "dwindle", resize_corner = {pick(0, 1, 2, 3, 4)},
        snap = {{ enabled = {pick("false", "true")}, window_gap = {pick(10, 0, 40)}, monitor_gap = {pick(10, 0, 40)},
            border_overlap = {pick("false", "true")}, respect_gaps = {pick("false", "true")} }} }},
    dwindle = {{ force_split = {pick(2, 0, 1)}, preserve_split = {pick("true", "false")}, smart_split = {pick("false", "true")},
        smart_resizing = {pick("true", "false")}, precise_mouse_move = {pick("false", "true")} }},
    input = {{ follow_mouse = {pick(1, 0, 2, 3)}, float_switch_override_focus = {pick(1, 0, 2)} }},
    misc = {{ float_force_onscreen = {pick(0, 1, 2)}, on_focus_under_fullscreen = {pick(2, 0, 1)} }},
    binds = {{ movefocus_cycles_fullscreen = {pick("false", "true")}, allow_pin_fullscreen = {pick("false", "true")}, drag_threshold = {pick(0, 30)}, drag_center_window = {pick("true", "false")} }},
}})
hl.bind("mouse:{MOVE}", hl.dsp.window.drag())
hl.bind("mouse:{RESIZE}", hl.dsp.window.resize({ratio}))
"""


class Pointer:
    def __init__(self, side, size):
        self.size = size
        self.c = Client(side.dir / side.env["WAYLAND_DISPLAY"])
        self.id = self.c.call(self.c.bind("zwlr_virtual_pointer_manager_v1"), "create_virtual_pointer", 0)

    def send(self, name, *values):
        self.c.call(self.id, name, time.monotonic_ns() // 1000000 & 0xFFFFFFFF, *values)
        self.c.call(self.id, "frame")
        self.c.sync()

    def do(self, action):
        kind, *values = action
        if kind == "to":
            self.send("motion_absolute", *values, *self.size)
        elif kind == "by":
            self.send("motion", *values)
        else:
            self.send("button", values[0], int(kind == "down"))


def spot(rng, windows, workspace, size):
    """Somewhere on the screen, most of the time on a window or near its edge."""
    here = [w for w in windows.values() if w[0] == workspace]
    x, y = rng.randrange(size[0]), rng.randrange(size[1])
    if here and rng.random() < 0.8:
        _, left, top, w, h, *_ = rng.choice(here)
        x = left + (rng.randrange(max(w, 1)) if rng.random() < 0.6 else rng.choice([-8, -1, 0, 4, w - 4, w - 1, w, w + 8]))
        y = top + (rng.randrange(max(h, 1)) if rng.random() < 0.6 else rng.choice([-8, -1, 0, 4, h - 4, h - 1, h, h + 8]))
    return "to", min(max(x, 0), size[0] - 1), min(max(y, 0), size[1] - 1)


def gesture(rng, state, held, size):
    """What the pointer does next, as a list."""
    where = lambda: spot(rng, state[0], state[2], size)
    if held:
        if rng.random() < 0.5:
            return [("up", held.pop())]
        return [where()]
    kind = rng.choices(["drag", "resize", "click", "point", "hold"], [5, 5, 2, 4, 2])[0]
    if kind == "point":
        return [where()]
    button = {"drag": MOVE, "resize": RESIZE, "click": CLICK}.get(kind) or rng.choice([MOVE, RESIZE])
    out = [where(), ("down", button)]
    if kind == "click":
        return [*out, ("up", button)]
    if kind == "hold":
        held.append(button)
        return out
    for _ in range(rng.randint(0, 3)):
        out.append(where() if rng.random() < 0.6 else ("by", rng.randint(-200, 200), rng.randint(-200, 200)))
    return [*out, ("up", button)]


def is_glitch(code, state, held):
    """Whether a step takes a fullscreen window along to another workspace, in the middle of a drag. Hypoland 0.4.0 shows it
    where it was fullscreen until the next movement, and the port under the pointer."""
    return bool(held) and "workspace" in code and any(str(x).startswith("fullscreen") for x in state[0].get(state[1], ()))


def show(seed, history, before, a, b):
    print(f"seed {seed}: different after {len(history)} steps")
    print("\n".join("    " + h for h in history[-14:]))
    print(f"  before: {before}")
    for title in sorted(a[0].keys() | b[0].keys()):
        x, y = a[0].get(title), b[0].get(title)
        print(f"  {title}: ref {x}" + ("" if x == y else f"   port {y}"))
    print(f"  focus: ref {a[1]} port {b[1]}; workspace: ref {a[2]} port {b[2]}; pointer: ref {a[3]} port {b[3]}")
    print(f"  from the bottom to the top: ref {a[4]} port {b[4]}")


def run(ref, port, seed, steps, size):
    rng = random.Random(seed)
    sides = ref, port
    compare.begin(sides, size)
    mice = [Pointer(s, size) for s in sides]
    history, held, count, moved, pinned = [], [], 0, 0, 0
    a, b = compare.settle(ref, port, 0)
    for _ in range(steps):
        if rng.random() < 0.5:
            for action in gesture(rng, a, held, size):
                before = a
                history.append(" ".join(map(str, action)))
                for m in mice:
                    m.do(action)
                # both look at the pointer once for each frame
                time.sleep(0.04)
                moved = time.time()
                a, b = compare.settle(ref, port)
                if a != b:
                    show(seed, history, before, a, b)
                    return False
            continue
        kind, code = compare.step(rng, a[0], size)
        if code and ("last = true" in code or compare.is_odd(code, a)):
            continue
        if code and is_glitch(code, a, held):
            continue
        if code and "follow = false" in code and "pinned" in a[0].get(a[1], ()):
            # it can not be dragged when it is back: see compare.adrift
            continue
        # for half a second after a movement some dispatchers count as another one: not near the end of that
        if 0.2 < time.time() - moved < 0.6:
            time.sleep(0.6 - time.time() + moved)
        before, expected = a, None
        history.append(code or f"open w{count}")
        if kind == "open":
            for side in sides:
                side.open(f"w{count}")
            count += 1
            expected = len(a[0]) + 1
        else:
            if "close" in code:
                expected = len(a[0]) - (a[1] is not None)
            replies = [side.ctl("dispatch", code) for side in sides]
            if (replies[0] == "ok") != (replies[1] == "ok"):
                history[-1] += f"   ref: {replies[0]!r} port: {replies[1]!r}"
                show(seed, history, before, a, b)
                return False
        a, b = compare.settle(ref, port, expected)
        if a != b:
            show(seed, history, before, a, b)
            return False
        pinned += compare.pins(a)[1]
    print(f"seed {seed}: the same through {len(history)} steps, {count} windows opened, {pinned} with a pinned window among others")
    return True


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ref", default="hypoland")
    p.add_argument("--port", default=str(pathlib.Path(__file__).resolve().parent.parent / "build/hypoland"))
    p.add_argument("--seeds", type=int, default=10)
    p.add_argument("--first", type=int, default=0)
    p.add_argument("--steps", type=int, default=60)
    o = p.parse_args()
    here = os.environ["WAYLAND_DISPLAY"]
    if not here.startswith("/"):
        here = f"{os.environ['XDG_RUNTIME_DIR']}/{here}"
    files = pathlib.Path(os.environ["XDG_RUNTIME_DIR"]) / "hl-config"
    same = 0
    for seed in range(o.first, o.first + o.seeds):
        files.mkdir(exist_ok=True)
        text = config(random.Random(-1 - seed))
        (files / "ref.lua").write_text(text + compare.REF_ONLY)
        (files / "port.lua").write_text(text)
        ref = compare.Side("ref", [o.ref, "--config", str(files / "ref.lua")], {"WAYLAND_DISPLAY": here})
        port = None
        try:
            time.sleep(1)
            size = compare.headless(ref, seed)
            port = compare.Side("port", [o.port, "--headless", "--size", "%dx%d" % size, "--config", str(files / "port.lua")])
            if seed == o.first:
                print(ref.ctl("version").splitlines()[0])
            for side in (ref, port):
                if side.ctl("configerrors"):
                    sys.exit(f"{side.name}: {side.ctl('configerrors')}")
            if run(ref, port, seed, o.steps, size):
                same += 1
            else:
                print("\n".join("    | " + l for l in text.splitlines()))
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
