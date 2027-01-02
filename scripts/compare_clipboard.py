#!/usr/bin/env python3
"""Copying and pasting on this port and a C++ Hypoland: the same programs copy, paste, get the focus, the pointer and go at
random, and everything that they are told and get is compared after each step. Arguments are those of compare.py, and it runs
in the sandbox too:

    scripts/apart.sh scripts/compare_clipboard.py --ref hypoland --seeds 20
"""
import random
import time

import compare
from compare_x11 import display_of
from copier import KINDS, Copier, XCopier, drain
from x import X, XWindow

TEXT = "text/plain;charset=utf-8"
MIMES = [TEXT, "text/plain", "text/html", "image/png", "UTF8_STRING", "STRING", "x-special/odd one"]
TARGETS = ["UTF8_STRING", "TEXT", "STRING", "text/html", "image/png", TEXT]
# with a window or not, and what they know
PROGRAMS = {
    "a": (True, tuple(KINDS)), "b": (True, tuple(KINDS)), "c": (True, ("core",)), "d": (True, ("core", "primary")), "tool": (False, ("ext", "wlr")),
}
X_PROGRAMS = ["x", "y"]


class Side:
    def __init__(self, side):
        self.side = side
        self.path = side.dir / side.env["WAYLAND_DISPLAY"]
        self.there = {}
        self.x = X(display_of(side))
        self.aside = XWindow(self.x, "aside", show=False)

    def open(self, name):
        if name in X_PROGRAMS:
            self.there[name] = XCopier(X(display_of(self.side)), name, part=50000)
        else:
            window, kinds = PROGRAMS[name]
            self.there[name] = Copier(self.path, name if window else None, kinds)

    def turn(self):
        # the C++ one keeps some of what it has to say to X until something comes from there
        self.x.change(self.aside.id, "WM_WINDOW_ROLE", 31, b"aside", 8)
        for who in self.there.values():
            who.turn()

    def state(self):
        for _ in range(2):
            self.turn()
            for who in self.there.values():
                if isinstance(who, Copier):
                    who.c.sync()
        windows, active, _, pointer, _ = self.side.state()
        said = {}
        for name, who in self.there.items():
            if isinstance(who, Copier):
                said[name] = [e for e in who.log if e[0] != "primary"]
                # the same again only says that the pointer has left and come back
                marked = [e for e in who.log if e[0] == "primary"]
                said[f"{name}, primary"] = [e for n, e in enumerate(marked) if n == 0 or marked[n - 1] != e]
        over = [name for name, who in self.there.items() if isinstance(who, Copier) and who.under_pointer]
        return {"windows": windows, "focus": active, "pointer": pointer, "over": over, **said}


def contents(rng):
    return {m: rng.randbytes(rng.choice([0, 1, 20, 20, 300, 200000])) for m in rng.sample(MIMES, rng.randint(1, 4))}


def put(side, x, y):
    side.side.ctl("dispatch", f"hl.dsp.cursor.move({{ x = {x}, y = {y} }})")


def point(side, name):
    """Puts the pointer on a window. A window that opens, closes or gets the focus by a dispatcher does not always have the
    pointer when it has it in the C++, which is not what this is about."""
    end = time.time() + 3
    while time.time() < end:
        c = next((c for c in side.side.json("clients") if c["title"] == name), None)
        if c:
            # with many of them, some are not 40 high
            return put(side, *(at + min(40, size // 2) for at, size in zip(c["at"], c["size"])))
        side.turn()
        time.sleep(0.02)
    raise TimeoutError(f"{name} has no window")


def opens(side, name):
    put(side, 1, 1)
    side.open(name)
    if name in X_PROGRAMS or PROGRAMS[name][0]:
        point(side, name)


def focuses(side, name):
    point(side, name)
    side.side.ctl("dispatch", f'hl.dsp.focus({{ window = "title:{name}" }})')
    point(side, name)


def ends(side, name):
    put(side, 1, 1)
    side.there.pop(name).close()
    end = time.time() + 3
    while any(c["title"] == name for c in side.side.json("clients")) and time.time() < end:
        time.sleep(0.02)
    left = next((n for n in side.there if n in X_PROGRAMS or PROGRAMS[n][0]), None)
    if left:
        point(side, left)


def choose(rng, sides):
    """A step: what it is called, and what to do on each side. That may return something, which has to be the same."""
    there = sides[0].there
    gone = [n for n in [*PROGRAMS, *X_PROGRAMS] if n not in there]
    if len(there) < 3 or (gone and rng.random() < 0.2):
        name = rng.choice(gone)
        return f"open {name}", lambda s: opens(s, name)
    windows = [n for n in there if n in X_PROGRAMS or PROGRAMS[n][0]]
    copiers = [n for n in there if n not in X_PROGRAMS]
    kind = rng.choices(["focus", "point", "copy", "paste", "forget", "x copy", "x paste", "x give up", "close", "device"],
                       [6, 6, 8, 8, 2, 4, 5, 1, 1, 2])[0]
    if kind == "focus" and windows:
        name = rng.choice(windows)
        return f"focus {name}", lambda s: focuses(s, name)
    if kind == "point" and windows:
        name = rng.choice(windows)
        return f"point at {name}", lambda s: point(s, name)
    if kind == "copy" and copiers:
        name = rng.choice(copiers)
        if not there[name].devices:
            return None
        how = rng.choice(sorted(there[name].devices))
        primary = how == "primary" or (how != "core" and rng.random() < 0.4)
        what = None if rng.random() < 0.12 else contents(rng)
        return f"{name} copies {list(what or [])} by {how}{' as marked' * primary}", lambda s: s.there[name].copy(how, what, primary) and None
    if kind == "forget" and copiers:
        name = rng.choice(copiers)
        if not there[name].sources:
            return None
        key = rng.choice(sorted(there[name].sources))
        return f"{name} forgets what it copied by {key}", lambda s: s.there[name].forget(s.there[name].sources[key])
    if kind == "paste" and copiers:
        name = rng.choice(copiers)
        now = {k: v for k, v in there[name].now.items() if v and k[0] in there[name].devices}
        if not now:
            return None
        key = rng.choice(sorted(now))
        mime = rng.choice([m for m in there[name].offers[now[key]] if not m.startswith("action")] * 4 + MIMES)
        return f"{name} pastes {mime} by {key}", lambda s: drain(s.there[name].ask(*key, mime), [s], 1.0)
    if kind == "device" and copiers:
        name = rng.choice(copiers)
        how = rng.choice(PROGRAMS[name][1])
        if how in there[name].devices:
            return f"{name} drops its {how} device", lambda s: s.there[name].drop_device(how)
        return f"{name} gets a {how} device", lambda s: s.there[name].device(how)
    xs = [n for n in there if n in X_PROGRAMS]
    if kind.startswith("x ") and xs:
        name, selection = rng.choice(xs), rng.choice(["CLIPBOARD", "CLIPBOARD", "PRIMARY"])
        if kind == "x copy":
            what = {t: rng.randbytes(rng.choice([1, 20, 300, 180000])) for t in rng.sample(TARGETS, rng.randint(1, 4))}
            return f"{name} copies {list(what)} as {selection}", lambda s: s.there[name].copy(selection, what)
        if kind == "x paste":
            target = rng.choice(["TARGETS", "TARGETS", "nothing"] + TARGETS)
            return f"{name} pastes {target} from {selection}", lambda s: s.there[name].paste(selection, target, [s], 1.5)
        return f"{name} gives up {selection}", lambda s: s.there[name].give_up(selection) if s.there[name].contents else None
    if kind == "close" and len(there) > 3:
        name = rng.choice(copiers or windows)
        if name in X_PROGRAMS:
            return None
        return f"{name} ends", lambda s: ends(s, name)
    return None


def short(v):
    return f"{len(v)} bytes {v[:12]!r}" if isinstance(v, bytes) else v


def run(ref, port, seed, steps, size):
    rng = random.Random(seed)
    compare.begin((ref, port), size)
    sides = Side(ref), Side(port)
    history, pasted = [], 0
    for _ in range(steps):
        got = choose(rng, sides)
        if not got:
            continue
        what, act = got
        history.append(what)
        try:
            results = [act(s) for s in sides]
        except Exception as e:  # noqa: BLE001
            gone = [s.side.name for s in sides if s.side.proc.poll() is not None]
            print(f"seed {seed}: {type(e).__name__} {e} after {len(history)} steps, gone: {gone}")
            print("\n".join("    " + h for h in history[-25:]))
            return False
        if "paste" in what:
            pasted += bool(results[0])
        end = time.time() + 2
        if what.startswith("x ") or "copies" in what or "focus" in what or "gives" in what or "open" in what:
            time.sleep(0.12)
        if what[0] in "xy" and ("copies" in what or "gives" in what):
            # both still saying what was there before is not the same as both being done
            until = time.time() + 0.6
            while time.time() < until:
                for s in sides:
                    s.turn()
                time.sleep(0.02)
        while True:
            a, b = (s.state() for s in sides)
            if a == b or time.time() > end:
                break
            time.sleep(0.05)
        if a != b or results[0] != results[1]:
            print(f"seed {seed}: different after {len(history)} steps")
            print("\n".join("    " + h for h in history[-25:]))
            if results[0] != results[1]:
                print(f"  it gave: ref {short(results[0])}, port {short(results[1])}")
            for key in a:
                if a[key] != b.get(key):
                    if isinstance(a[key], list):
                        n = next((i for i, (p, q) in enumerate(zip(a[key], b[key])) if p != q), min(len(a[key]), len(b[key])))
                        print(f"  {key}, from {n}:\n    ref  {a[key][n:]}\n    port {b[key][n:]}")
                    else:
                        print(f"  {key}: ref {a[key]} port {b.get(key)}")
            return False
    print(f"seed {seed}: the same through {len(history)} steps, {pasted} pastes with something in it")
    return True


if __name__ == "__main__":
    compare.CONFIG = compare.CONFIG.replace("follow_mouse = 0", "follow_mouse = 2")
    compare.REF_ONLY = compare.REF_ONLY.replace("xwayland = { enabled = false }", "xwayland = { enabled = true }")
    compare.REF_ONLY += "\nhl.config({ misc = { enable_anr_dialog = false } })\n"
    compare.run = run
    compare.main()
