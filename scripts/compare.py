#!/usr/bin/env python3
"""Drives this port and a C++ Hypoland or Hyprland with the same random dispatches, and compares
where every window is, what has the focus, which workspace is shown and where the pointer is after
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

CONFIG = """hl.config({
    general = { gaps_in = 5, gaps_out = 20, border_size = 1, layout = "dwindle" },
    dwindle = { force_split = %d, preserve_split = %s, smart_split = %s },
})
"""
REF_ONLY = """hl.monitor({ output = "", mode = "preferred", position = "0x0", scale = "1" })
hl.config({
    animations = { enabled = false },
    input = { follow_mouse = 0 },
    misc = { disable_hyprland_logo = true, disable_splash_rendering = true, disable_autoreload = true },
    xwayland = { enabled = false },
    ecosystem = { no_update_news = true, no_donation_nag = true },
})
"""
MAX_WINDOWS = 7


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
        windows = {c["title"]: (c["workspace"]["id"], *c["at"], *c["size"]) for c in self.json("clients")}
        return windows, self.json("activewindow").get("title"), self.json("activeworkspace")["id"], self.ctl("cursorpos")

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


def step(rng, windows, size):
    """One random action: ("open", None) or ("dispatch", code)."""
    direction = rng.choice(["left", "right", "up", "down"])
    kinds = {
        "open": 6 if len(windows) < MAX_WINDOWS else 0,
        "close": 2 if windows else 0,
        "point": 3, "focus": 5, "swap": 3, "move": 3, "layout": 8, "show": 1, "send": 1,
        "resize": 3, "cycle": 2, "order": 1, "relative": 2, "last": 2, "monitor": 1,
    }
    kind = rng.choices(list(kinds), kinds.values())[0]
    if kind == "open":
        return "open", None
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
        "cycle": f"hl.dsp.window.cycle_next({{ next = {rng.choice(['true', 'false'])} }})",
        "last": f"hl.dsp.focus({{ {rng.choice(['last', 'last', 'urgent_or_last'])} = true }})",
        "monitor": f'hl.dsp.focus({{ monitor = "{rng.choice(["+1", "-1", "current", "0"])}" }})',
        "order": f'hl.dsp.window.alter_zorder({{ mode = "{rng.choice(["top", "bottom"])}" }})',
        "relative": f'hl.dsp.focus({{ workspace = "{rng.choice(["m+1", "m-1", "e+1", "e-1", "m~1", "previous", "r-1", "empty"])}" }})',
        "send": f"hl.dsp.window.move({{ workspace = {rng.randint(1, 3)}, follow = {rng.choice(['true', 'false'])} }})",
    }[kind]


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
    history, count, skipped, closed, differs = [], 0, 0, False, False
    for side in (ref, port):
        side.ctl("dispatch", "hl.dsp.focus({ workspace = 1 })")
        side.ctl("dispatch", f"hl.dsp.cursor.move({{ x = {size[0] // 2}, y = {size[1] // 2} }})")
    a, b = settle(ref, port, 0)
    for _ in range(steps):
        before = a
        kind, code = step(rng, a[0], size)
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
            return False
    print(f"seed {seed}: the same through {len(history)} steps, {count} windows opened, {skipped} steps left out")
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
        files = pathlib.Path(os.environ["XDG_RUNTIME_DIR"]) / "hl-config"
        files.mkdir(exist_ok=True)
        (files / "ref.lua").write_text(config + REF_ONLY)
        (files / "port.lua").write_text(config)
        ref = Side("ref", [o.ref, "--config", str(files / "ref.lua")], {"WAYLAND_DISPLAY": here})
        port = None
        try:
            end = time.time() + 10
            while not ref.json("monitors") and time.time() < end:
                time.sleep(0.1)
            if not ref.json("monitors"):  # the session around it does not show new windows, when locked say
                ref.ctl("output", "create", "headless")
            time.sleep(1)
            m = ref.json("monitors")[0]
            if seed == o.first:
                print(ref.ctl("version").splitlines()[0], f"on {m['name']} {m['width']}x{m['height']} scale {m['scale']}")
                errors = ref.ctl("configerrors")
                print(f"config errors of the reference: {errors or 'none'}")
            port = Side("port", [o.port, "--headless", "--size", f"{m['width']}x{m['height']}", "--config", str(files / "port.lua")])
            same += run(ref, port, seed, o.steps, (m["width"], m["height"]))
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
