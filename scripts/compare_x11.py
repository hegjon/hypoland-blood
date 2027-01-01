#!/usr/bin/env python3
"""X11 windows on this port and a C++ Hypoland: both get the same windows, requests of their programs, dispatches, clicks
and movements of the pointer at random, and are compared after each step, also in what the X server says: where each window
is, which has the focus and what states they have. Arguments and needs are those of compare.py.

It does not need the session it runs in, so it can be on any machine, in a sandbox without the seat:

    scripts/apart.sh scripts/compare_x11.py --ref hypoland --seeds 20
"""
import os
import pathlib
import random
import time

import compare
from drag import LEFT
from x import X, XWindow

KINDS = [None] * 8 + ["NORMAL", "DIALOG", "DIALOG", "UTILITY", "TOOLBAR", "SPLASH", "NOTIFICATION", "DROPDOWN_MENU", "POPUP_MENU", "TOOLTIP"]


def display_of(side):
    for _ in range(100):
        for lock in pathlib.Path("/tmp").glob(".X*-lock"):
            if int(lock.read_text()) == side.proc.pid:
                return ":" + lock.name[2:-5]
        time.sleep(0.05)
    raise SystemExit(f"{side.name} has no display")


class Both:
    def __init__(self, ref, port):
        self.sides = ref, port
        self.x = {side: X(display_of(side)) for side in self.sides}
        self.windows = {side: {} for side in self.sides}
        # one that is never shown
        self.aside = {side: XWindow(self.x[side], "aside", show=False) for side in self.sides}

    def each(self, act):
        for side in self.sides:
            act(side, self.x[side], self.windows[side])

    def state(self, side):
        x, windows = self.x[side], self.windows[side]
        # the C++ one keeps some of what it has to say until it has to ask X for something, as now
        x.change(self.aside[side].id, "WM_WINDOW_ROLE", 31, b"aside", 8)
        x.sync()
        there, active, workspace, pointer, order = side.state()
        hidden = {c["title"]: (c["hidden"], c["class"], c["initialTitle"]) for c in side.json("clients")}
        title = {w.id: t for t, w in windows.items()}
        inside = {t: (w.box(), w.states(), x.get(w.id, "WM_STATE")) for t, w in windows.items()}
        named = lambda ids: [title.get(i, i) for i in ids or []]
        focus = x.focus()
        lists = [named(x.get(x.root, n)) for n in ("_NET_ACTIVE_WINDOW", "_NET_CLIENT_LIST", "_NET_CLIENT_LIST_STACKING")]
        return {
            "windows": there, "more": hidden, "focus": active, "workspace": workspace, "pointer": pointer, "order": order,
            "in X": inside, "X focus": title.get(focus, focus), "X lists": lists, "errors": [e[1:] for e in x.errors],
            "told": {t: w.told() for t, w in windows.items()},
            "clicks": x.count("button"),
        }

    def settle(self, wait):
        """Both states once they agree twice in a row, or as they are in the end."""
        time.sleep(0.06)
        end, last = time.time() + wait, None
        while True:
            a, b = (self.state(side) for side in self.sides)
            if a == b and a == last:
                return a, b
            if time.time() > end:
                return a, b
            last = a
            time.sleep(0.04)


def options_of(rng, size, there):
    """What a window that opens is like."""
    o = {"color": rng.randrange(1 << 24), "kind": rng.choice(KINDS), "unmanaged": rng.random() < 0.2}
    w, h = rng.choice([(300, 200), (120, 400), (640, 480), (40, 30), (1, 1), (900, 700)])
    x, y = rng.choice([(0, 0), (0, 0), (0, 0), (rng.randrange(size[0]), rng.randrange(size[1])), (-50, 30), (size[0] - 20, size[1] - 20)])
    o["box"] = x, y, w, h
    if rng.random() < 0.12:
        o["box"], o["bare"] = (0, 0, *size), rng.random() < 0.8
    if there and rng.random() < 0.3:
        o["parent"] = rng.choice(there)
    elif rng.random() < 0.05:
        o["parent"] = 0
    if rng.random() < 0.25:
        o["least"] = rng.choice([(200, 150), (1, 1), (500, 400)])
        if rng.random() < 0.6:
            o["most"] = rng.choice([o["least"], (700, 500), (0, 0)])
    if rng.random() < 0.15:
        o["base"] = (250, 180)
    if rng.random() < 0.15:
        o["takes_input"] = rng.random() < 0.5
    o["modal"] = rng.random() < 0.08
    o["closes"] = True
    return o


def step(rng, both, state, size, count):
    """One random action as (what, how): a function of a side, or the code of a dispatch."""
    there = sorted(both.windows[both.sides[0]])
    if not there or (len(there) < 7 and rng.random() < 0.16):
        title, o = f"w{count}", options_of(rng, size, there)

        def act(side, x, windows):
            how = dict(o)
            if isinstance(how.get("parent"), str):
                how["parent"] = windows[how["parent"]].id
            elif "parent" in how:
                how["parent"] = x.root
            # it is known before it says what it is like, or it depends on the time what counts
            w = windows[title] = XWindow(x, title, show=False, **how)
            x.sync()
            time.sleep(0.05)
            for again in (lambda: w.sizes(how.get("least"), how.get("most"), how.get("base")),):
                again()
            x.sync()
            time.sleep(0.05)
            w.show()
        return f"open {title} {o}", act
    t = rng.choice(there)
    mapped = t in state["windows"]
    if rng.random() < 0.5:
        direct = {
            "destroy": lambda side, x, windows: windows.pop(t).destroy(),
            "hide": lambda side, x, windows: windows[t].hide(),
            "activate": lambda side, x, windows: windows[t].activate(),
        }
        if not mapped:
            direct = {"show": lambda side, x, windows: windows[t].show(), "destroy": direct["destroy"]}
        else:
            px, py = rng.randrange(-60, size[0]), rng.randrange(-60, size[1])
            w, h = rng.choice([(300, 200), (1, 1), (400, 300), (800, 600), (55, 45)])
            part = rng.choice([(px, py, None, None), (None, None, w, h), (px, py, w, h)])
            direct[f"place {part}"] = lambda side, x, windows: windows[t].place(*part)
            direct[f"again place {part}"] = direct[f"place {part}"]
            action, names = rng.randrange(3), rng.choice([["FULLSCREEN"], ["FULLSCREEN"], ["MAXIMIZED_VERT", "MAXIMIZED_HORZ"], ["DEMANDS_ATTENTION"]])
            direct[f"state {action} {names}"] = lambda side, x, windows: windows[t].state(action, *names)
            direct["rename"] = lambda side, x, windows: x.change(windows[t].id, "WM_WINDOW_ROLE", 31, b"pop-up", 8) or x.sync()
        name = rng.choice(sorted(direct))
        return f"{t}: {name}", direct[name]
    if rng.random() < 0.35:
        px, py = rng.randrange(size[0]), rng.randrange(size[1])
        on = [w for w in state["windows"].values() if w[0] == state["workspace"]]
        if on and rng.random() < 0.7:
            w = rng.choice(on)
            px, py = (min(max(v, 0), m - 1) for v, m in ((w[1] + w[3] // 2, size[0]), (w[2] + w[4] // 2, size[1])))
        click = rng.random() < 0.5

        def act(side, x, windows):
            m, p = side.mouse, side.pointer
            # the first movement after a pause does not count
            for dx in (2, 1, 0):
                m.call(p, "motion_absolute", 0, px - dx if px > 1 else px + dx, py, *size)
                m.call(p, "frame")
            m.sync()
            if click:
                for down in (1, 0):
                    m.call(p, "button", 0, LEFT, down)
                    m.call(p, "frame")
                    m.sync()
        return f"{'click' if click else 'move'} {px} {py}", act
    while True:
        kind, code = compare.step(rng, state["windows"], size)
        if kind == "dispatch" and "layout(" not in code and "pin(" not in code and "window.close" not in code:
            return code, None


def run(ref, port, seed, steps, size):
    rng = random.Random(seed)
    compare.begin((ref, port), size)
    for side in (ref, port):
        side.pointer = next(i for i, t in side.mouse.objects.items() if t == "zwlr_virtual_pointer_v1")
        side.ctl("eval", "hl.config({ input = { follow_mouse = %d }, misc = { focus_on_activate = %s } })" % (seed % 3 != 0, str(seed % 2 == 0).lower()))
    both = Both(ref, port)
    state, _ = both.settle(3)
    history, count, left_out, closed, stuck = [], 0, 0, False, set()
    for _ in range(steps):
        what, act = step(rng, both, state, size, count)
        if act is None and compare.is_odd(what, (state["windows"], state["focus"], state["workspace"])):
            left_out += 1
            continue
        if act is None and "last = true" in what and closed:
            # as in compare.py: those that have closed are still in the history of the C++ one
            left_out += 1
            continue
        title, _, how = what.partition(": ")
        modes = [str(m).split()[1:] for m in state["windows"].get(title, ()) if str(m).startswith("fullscreen")]
        w = state["windows"].get(title, ())
        if "FULLSCREEN" in how and ("under" in w or (modes and (modes[0][0] != modes[0][1] or ("floating" in w and modes[0][0] == "1")))):
            # the C++ one leaves windows covered by nothing after that, or in a place from before
            left_out += 1
            continue
        if how == "hide" and "covered" in state["windows"][title]:
            stuck.add(title)
        if how == "show" and title in stuck:
            # one that closed below a fullscreen window does not take input in the C++ one when it is back, until the next
            # window is fullscreen
            left_out += 1
            continue
        closed = closed or what.endswith((": hide", ": destroy"))
        count += what.startswith("open ")
        before = {side: [(c["title"], c["focusHistoryID"]) for c in side.json("clients")] for side in both.sides}
        if ": " in what and "place" in what and state["windows"][what.split(":")[0]][0] != state["workspace"]:
            # the C++ one takes a menu that does that to the workspace that is shown, but not to its layout
            left_out += 1
            continue
        history.append(what)
        was = state
        if act:
            both.each(act)
        else:
            for side in both.sides:
                side.ctl("dispatch", what)
        state, other = both.settle(2.5)
        if state != other:
            print(f"seed {seed}, {size[0]}x{size[1]}: different after {len(history)} steps")
            print("\n".join("    " + h for h in history[-40:]))
            for key in state:
                if state[key] == other[key]:
                    continue
                if isinstance(state[key], dict):
                    for t in sorted(state[key].keys() | other[key].keys()):
                        if state[key].get(t) != other[key].get(t):
                            print(f"  {key}, {t}:\n    ref  {state[key].get(t)}\n    port {other[key].get(t)}")
                else:
                    print(f"  {key}:\n    ref  {state[key]}\n    port {other[key]}")
            if os.environ.get("TRACE"):
                for side in both.sides:
                    print(side.name, before[side])
                print(was)
            return False
        covers = [(w[0], "floating" in w) for w in state["windows"].values() if any(str(m).startswith(("fullscreen 1", "fullscreen 2")) for m in w)]
        if len(covers) != len(set(covers)):
            # which of two that cover a workspace counts depends on where the C++ one has them in memory
            break
    print(f"seed {seed}: the same through {len(history)} steps, {count} windows opened, {left_out} steps left out")
    for x in both.x.values():
        x.close()
    return True


if __name__ == "__main__":
    compare.REF_ONLY = compare.REF_ONLY.replace("xwayland = { enabled = false }", "xwayland = { enabled = true }")
    compare.REF_ONLY += "\nhl.config({ misc = { enable_anr_dialog = false } })\n"
    compare.run = run
    compare.main()
