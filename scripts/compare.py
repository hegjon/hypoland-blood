#!/usr/bin/env python3
"""Drives this port and a C++ Hypoland or Hyprland with the same random dispatches, and compares
where every window is, which are on top, what has the focus, which workspace is shown and where the pointer is after
each of them.

The C++ one runs nested, so this needs a Wayland session, on a machine where that is no bother.

    scripts/compare.py [--ref hypoland] [--port build/hypoland] [--seeds 10] [--first 0] [--steps 60]
"""
import argparse
import json
import os
import pathlib
import random
import shutil
import signal
import subprocess
import sys
import time

from wl import Client

CONFIG = """hl.config({
    general = { gaps_in = 5, gaps_out = 20, border_size = 1, layout = "dwindle" },
    dwindle = { force_split = %d, preserve_split = %s, smart_split = %s },
    input = { follow_mouse = 0 },
})
"""
# what happens to a window that covers the others when one of those gets the focus
FULLSCREEN = """hl.config({
    misc = { on_focus_under_fullscreen = %d }, binds = { movefocus_cycles_fullscreen = %s, allow_pin_fullscreen = %s },
})
"""
REF_ONLY = """hl.monitor({ output = "", mode = "preferred", position = "0x0", scale = "1" })
hl.config({
    animations = { enabled = false },
    misc = { disable_hyprland_logo = true, disable_splash_rendering = true, disable_autoreload = true },
    xwayland = { enabled = false },
    ecosystem = { no_update_news = true, no_donation_nag = true },
})
"""
MAX_WINDOWS = 7
KEYMAP = 'xkb_keymap { xkb_keycodes { include "evdev" }; xkb_types { include "complete" }; xkb_compat { include "complete" }; ' \
    'xkb_symbols { include "pc+us" }; };\0'


class Side:
    def __init__(self, name, command, extra=None):
        self.name = name
        self.dir = pathlib.Path(os.environ["XDG_RUNTIME_DIR"]) / f"hl-{name}"
        shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(mode=0o700)
        self.env = dict(os.environ, XDG_RUNTIME_DIR=str(self.dir), **(extra or {}))
        self.env.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        self.out = open(self.dir / "log", "w")
        self.proc = subprocess.Popen(command, env=self.env, stdout=self.out, stderr=self.out, start_new_session=True)
        self.clients = {}
        end = time.time() + 20
        while not (list(self.dir.glob("hypr/*/.socket.sock")) and list(self.dir.glob("wayland-?"))):
            if self.proc.poll() is not None or time.time() > end:
                sys.exit(f"{name} did not start:\n{(self.dir / 'log').read_text()[-3000:]}")
            time.sleep(0.05)
        self.env["HYPRLAND_INSTANCE_SIGNATURE"] = next(self.dir.glob("hypr/*")).name
        self.env["WAYLAND_DISPLAY"] = next(p.name for p in self.dir.glob("wayland-?"))

    def ctl(self, *args):
        return subprocess.run(["hyprctl", *args], env=self.env, capture_output=True, text=True, timeout=10).stdout.strip()

    def json(self, what):
        for _ in range(20):
            try:
                return json.loads(self.ctl("-j", what))
            except json.JSONDecodeError:
                time.sleep(0.1)
        sys.exit(f"{self.name}: no answer to {what}")

    def open(self, title):
        self.clients[title] = subprocess.Popen(
            ["foot", "--config=/dev/null", f"--title={title}", "sleep", "600"],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def state(self):
        clients = self.json("clients")
        windows = {}
        for c in clients:
            modes = c["fullscreen"], c["fullscreenClient"]
            windows[c["title"]] = (
                c["workspace"]["id"], *c["at"], *c["size"], *["floating"] * c["floating"], *["fullscreen %d %d" % modes] * any(modes),
                *["covered"] * (not c["acceptsInput"]), *["under"] * (not c["allowedOverFullscreen"]),
                *["pinned"] * c["pinned"], *["pinned again later"] * c["pinFullscreened"], *["unseen"] * (not c["visible"]))
        order = [c["title"] for c in clients]
        return windows, self.json("activewindow").get("title"), self.json("activeworkspace")["id"], self.ctl("cursorpos"), order

    def stop(self):
        for c in self.clients.values():
            c.kill()
            c.wait()
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.dir, ignore_errors=True)


def headless(ref, seed):
    """Moves the C++ one to an output that is not in a window, where clients get frames even if the screen of this machine
    is off. Without those they do not take a new size. Returns the size, which depends on the seed."""
    size = [(1256, 670), (621, 670), (1920, 1080), (800, 1280), (1366, 768)][seed % 5]
    ref.ctl("output", "create", "headless", "TEST")
    ref.ctl("eval", f'hl.monitor({{ output = "TEST", mode = "{size[0]}x{size[1]}", position = "0x0", scale = "1" }})')
    end = time.time() + 10
    while time.time() < end:
        there = [(m["name"], m["width"], m["height"], m["x"], m["y"], m["scale"]) for m in ref.json("monitors")]
        if there == [("TEST", *size, 0, 0, 1)]:
            return size
        for name, *_ in there:
            if name != "TEST":
                ref.ctl("eval", f'hl.monitor({{ output = "{name}", disabled = true }})')
        time.sleep(0.2)
    sys.exit(f"{ref.name}: no output of its own: {there}")


def give_keyboard(side):
    """In apart.sh there is none outside. Without one nothing has the focus of it, and the C++ one goes on looking for something."""
    c, keymap = side.mouse, os.memfd_create("keymap")
    os.write(keymap, KEYMAP.encode())
    keys = c.call(c.bind("zwp_virtual_keyboard_manager_v1"), "create_virtual_keyboard", c.bind("wl_seat"))
    c.call(keys, "keymap", 1, keymap, len(KEYMAP))
    c.sync()


def begin(sides, size):
    """The same start for all: the output of the C++ one came with workspace 2 if the first was still elsewhere.
    Both have a mouse, as the C++ one also takes that of the session around it, and nothing has the pointer without one."""
    for side in sides:
        side.mouse = Client(side.dir / side.env["WAYLAND_DISPLAY"])
        side.mouse.call(side.mouse.bind("zwlr_virtual_pointer_manager_v1"), "create_virtual_pointer", 0)
        side.mouse.sync()
        if "APART" in os.environ and "zwp_virtual_keyboard_manager_v1" in side.mouse.globals:
            give_keyboard(side)
        side.ctl("dispatch", "hl.dsp.focus({ workspace = 2 })")
        side.ctl("dispatch", "hl.dsp.focus({ workspace = 1 })")
        side.ctl("dispatch", f"hl.dsp.cursor.move({{ x = {size[0] // 2}, y = {size[1] // 2} }})")


def step(rng, windows, size):
    """One random action: ("open", None) or ("dispatch", code)."""
    direction = rng.choice(["left", "right", "up", "down"])
    floats = sorted(title for title, w in windows.items() if "floating" in w)
    none_pinned = not any("pinned" in w for w in windows.values())
    kinds = {
        "open": 6 if len(windows) < MAX_WINDOWS else 0,
        "close": 2 if windows else 0,
        "point": 3, "focus": 5, "swap": 3, "move": 3, "layout": 8, "show": 1, "send": 1,
        "resize": 3, "cycle": 2, "order": 1, "relative": 2, "last": 2, "monitor": 1,
        "float": 5, "place": 3, "nudge": 2, "center": 1, "size": 1, "full": 5, "modes": 1, "pin": 12 if floats and none_pinned else 2,
    }
    kind = rng.choices(list(kinds), kinds.values())[0]
    if kind == "open":
        return "open", None
    if kind == "pin" and floats and none_pinned:
        return "dispatch", f'hl.dsp.window.pin({{ window = "title:{rng.choice(floats)}" }})'
    if kind == "layout":
        message = rng.choice([
            "togglesplit", "swapsplit", "rotatesplit", f"rotatesplit {rng.choice([90, 180, 270, -90])}", "movetoroot",
            f"preselect {rng.choice('lrud')}", f"splitratio {rng.choice(['+0.1', '-0.1', '+0.25', '-0.3'])}",
            f"splitratio {rng.choice(['0.5', '1.0', '1.4'])} exact",
        ])
        return "dispatch", f'hl.dsp.layout("{message}")'
    return "dispatch", {
        "close": "hl.dsp.window.close()",
        "point": f"hl.dsp.cursor.move({{ x = {rng.randrange(size[0])}, y = {rng.randrange(size[1])} }})",
        "focus": f'hl.dsp.focus({{ direction = "{direction}" }})',
        "swap": f'hl.dsp.window.swap({{ direction = "{direction}" }})',
        "move": f'hl.dsp.window.move({{ direction = "{direction}" }})',
        "show": f"hl.dsp.focus({{ workspace = {rng.randint(1, 3)} }})",
        "resize": f"hl.dsp.window.resize({{ x = {rng.randrange(-150, 151, 50)}, y = {rng.randrange(-150, 151, 50)}, relative = true }})",
        "cycle": f"hl.dsp.window.cycle_next({{ next = {rng.choice(['true', 'false'])}{rng.choice(['', '', ', tiled = true', ', floating = true'])} }})",
        "float": f"hl.dsp.window.float({{ {rng.choice(['', '', '', 'action = \"enable\"', 'action = \"disable\"'])} }})",
        "place": f"hl.dsp.window.move({{ x = {rng.randrange(-100, size[0])}, y = {rng.randrange(-100, size[1])} }})",
        "nudge": f"hl.dsp.window.move({{ x = {rng.randrange(-90, 91, 45)}, y = {rng.randrange(-90, 91, 45)}, relative = true }})",
        "center": "hl.dsp.window.center()",
        "pin": f"hl.dsp.window.pin({{ {rng.choice(['', '', '', 'action = \"enable\"', 'action = \"disable\"'])} }})",
        "full": "hl.dsp.window.fullscreen({ %s })" % ", ".join(
            [f'mode = "{rng.choice(["fullscreen", "maximized"])}"'] + rng.choice([[], [], ['action = "set"'], ['action = "unset"']])
            + rng.choice([[], [], ["layout_aware = false"]])),
        "modes": "hl.dsp.window.fullscreen_state({ internal = %d, client = %d%s })" % (
            rng.randint(-1, 2), rng.randint(-1, 2), rng.choice(["", ', action = "toggle"', ', action = "unset"'])),
        "size": f"hl.dsp.window.resize({{ x = {rng.randrange(100, size[0])}, y = {rng.randrange(100, size[1])} }})",
        "last": f"hl.dsp.focus({{ {rng.choice(['last', 'last', 'urgent_or_last'])} = true }})",
        "monitor": f'hl.dsp.focus({{ monitor = "{rng.choice(["+1", "-1", "current"])}" }})',
        "order": f'hl.dsp.window.alter_zorder({{ mode = "{rng.choice(["top", "bottom"])}" }})',
        "relative": f'hl.dsp.focus({{ workspace = "{rng.choice(["m+1", "m-1", "e+1", "e-1", "m~1", "previous", "r-1", "empty"])}" }})',
        "send": f"hl.dsp.window.move({{ workspace = {rng.randint(1, 3)}, follow = {rng.choice(['true', 'false'])} }})",
    }[kind]


def is_odd(code, state):
    """Whether a step is a swap of a floating window with a tiled one that covers the workspace. Hypoland 0.4.0 leaves the
    workspace covered by a window that is not fullscreen after that, until it closes. Or whether it tiles a pinned window
    below a fullscreen one, which 0.4.0 then still says is visible and takes input."""
    windows, active, workspace = state[:3]
    if not code or not ("window.swap" in code or "window.float(" in code) or active not in windows:
        return False
    covers = lambda w: w[0] == workspace and any(str(x).startswith("fullscreen") and x[11] != "0" for x in w[5:])
    if "pinned" in windows[active] or ("window.swap" in code and any("pinned" in w for w in windows.values())):
        return any(covers(w) for w in windows.values())
    if "window.swap" not in code:
        return False
    return any(covers(w) and ("floating" in w) != ("floating" in windows[active]) for w in windows.values())


def adrift(before, after, known):
    """Pinned windows that came here from a hidden workspace by getting the focus. Hypoland 0.4.0 leaves them in the layout
    of the workspace they were on, which may be gone, until the workspace changes: they can not be dragged, fullscreen
    or placed then, and it crashes when one is tiled."""
    if before[2] != after[2]:
        return set()
    came = {t for t, w in before[0].items() if "pinned" in w and w[0] != before[2]}
    return {t for t, w in after[0].items() if t in known | came and "pinned" in w and w[0] == after[2]}


def needs_layout(code, active, lost):
    """Whether a step asks for what does not work with those: for any window, or only for one that is such itself."""
    places = ("window.center(", "window.resize(", "window.move({ x") if active in lost else ()
    return any(x in code for x in ("window.float(", "window.fullscreen", "window.swap(", "window.move({ direction", *places))


def pins(state):
    """Whether something is pinned, and whether it is so next to others, to see what the steps get to."""
    there = ["pinned" in w for w in state[0].values()]
    return any(there), any(there) and not all(there)


def settle(ref, port, count=None):
    """Both states once they agree, or as they are after two seconds."""
    end = time.time() + (2 if count is None else 8)
    while True:
        a, b = ref.state(), port.state()
        if a == b and (count is None or len(a[0]) == count):
            return a, b
        if time.time() > end:
            return a, b
        time.sleep(0.05)


def run(ref, port, seed, steps, size):
    rng = random.Random(seed)
    history, count, skipped, closed, differs, pinned, lost = [], 0, 0, False, False, 0, set()
    begin((ref, port), size)
    a, b = settle(ref, port, 0)
    for _ in range(steps):
        before = a
        kind, code = step(rng, a[0], size)
        if is_odd(code, a) or (lost and code and needs_layout(code, a[1], lost)):
            skipped += 1
            continue
        if code and "last = true" in code and closed:
            # Hypoland keeps the window that was closed last in its history, and then goes to that one
            recent = {c["focusHistoryID"] for c in ref.json("clients")}
            if "urgent" in code or not {0, 1} <= recent:
                skipped += 1
                continue
        history.append(code or f"open w{count}")
        expected = None
        if kind == "open":
            for side in (ref, port):
                side.open(f"w{count}")
            count += 1
            expected = len(a[0]) + 1
        else:
            if "close" in code:
                closed = True
                expected = len(a[0]) - (a[1] is not None)
            replies = [side.ctl("dispatch", code) for side in (ref, port)]
            if (replies[0] == "ok") != (replies[1] == "ok"):
                history[-1] += f"   ref: {replies[0]!r} port: {replies[1]!r}"
                differs = True
        a, b = settle(ref, port, expected)
        if a != b or differs:
            print(f"seed {seed}: different after {len(history)} steps")
            print("\n".join("    " + h for h in history[-12:]))
            print(f"  before: {before}")
            for title in sorted(a[0].keys() | b[0].keys()):
                x, y = a[0].get(title), b[0].get(title)
                print(f"  {title}: ref {x}" + ("" if x == y else f"   port {y}"))
            print(f"  focus: ref {a[1]} port {b[1]}; workspace: ref {a[2]} port {b[2]}; pointer: ref {a[3]} port {b[3]}")
            print(f"  from the bottom to the top: ref {a[4]} port {b[4]}")
            return False
        pinned += pins(a)[1]
        lost = adrift(before, a, lost)
    print(f"seed {seed}: the same through {len(history)} steps, {count} windows opened, {skipped} steps left out, "
          f"{pinned} with a pinned window among others")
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
        bools = ["true", "false"]
        config = CONFIG % ((2, 0, 1)[seed // 2 % 3], bools[seed % 2], bools[seed % 7 != 6])
        config += FULLSCREEN % ((2, 2, 1, 0)[seed // 3 % 4], bools[seed % 5 != 4], bools[seed % 2])
        files = pathlib.Path(os.environ["XDG_RUNTIME_DIR"]) / "hl-config"
        files.mkdir(exist_ok=True)
        (files / "ref.lua").write_text(config + REF_ONLY)
        (files / "port.lua").write_text(config)
        ref = Side("ref", [o.ref, "--config", str(files / "ref.lua")], {"WAYLAND_DISPLAY": here})
        port = None
        try:
            time.sleep(1)
            size = headless(ref, seed)
            if seed == o.first:
                print(ref.ctl("version").splitlines()[0], "on", ref.env["WAYLAND_DISPLAY"])
                errors = ref.ctl("configerrors")
                print(f"config errors of the reference: {errors or 'none'}")
            port = Side("port", [o.port, "--headless", "--size", "%dx%d" % size, "--config", str(files / "port.lua")])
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
