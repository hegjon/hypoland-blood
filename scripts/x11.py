#!/usr/bin/env python3
"""X11 programs on build/hypoland: that Xwayland starts for the first one and again after it has ended, what their windows
get, what they can ask for, and that what they set about themselves counts.

Xwayland takes the first display that is free, next to the one of a running session.

    blood build -o build/hypoland && scripts/x11.py
"""
import os
import pathlib
import random
import signal
import struct
import subprocess
import time

import e2e
from drag import LEFT
from drag import Pointer as Mouse
from floating import Window, connect, expect, pixel
from x import X, XWindow

W, H = e2e.W, e2e.H


class Pointer(Mouse):
    def click(self, x, y):
        self.to(x, y)
        self.button(LEFT, True)
        self.button(LEFT, False)


def display_of(s):
    """The display of a session: that of the lock with its process in it."""
    for lock in pathlib.Path("/tmp").glob(".X*-lock"):
        try:
            if int(lock.read_text()) == s.server.pid:
                return ":" + lock.name[2:-5]
        except (ValueError, FileNotFoundError):
            pass
    return None


def xwayland_of(s):
    got = subprocess.run(["pgrep", "-P", str(s.server.pid), "-x", "Xwayland"], capture_output=True, text=True).stdout.split()
    return int(got[0]) if got else None


def test(options):
    s = e2e.Session(options=options)
    d = s.dispatch
    try:
        info = lambda title: next(w for w in s.json("clients") if w["title"] == title)
        there = lambda: sorted(w["title"] for w in s.json("clients"))
        focus = lambda: s.json("activewindow").get("title")
        color = lambda x, y: pixel(s, x, y)

        def box(title):
            w = info(title)
            return (*w["at"], *w["size"], w["floating"])

        def until(what, get, want):
            """What X does takes a moment."""
            end = time.time() + 3
            while get() != want and time.time() < end:
                time.sleep(0.02)
            expect(what, get(), want)

        display = display_of(s)
        expect("there is a display", display is not None, True)
        expect("but no Xwayland before the first program", xwayland_of(s), None)
        x = X(display)
        expect("which starts it", (xwayland_of(s) is not None, x.size), (True, (W, H)))
        root = lambda name: x.get(x.root, name)
        expect("there is a window manager", x.get(root("_NET_SUPPORTING_WM_CHECK")[0], "_NET_WM_NAME"), b"Hyprland :D")

        a = XWindow(x, "a", 0xAA0000)
        until("a window opens", there, ["a"])
        until("X has it where it is", lambda: (*a.box(), False), box("a"))
        expect("which is the whole screen", box("a"), (21, 21, W - 42, H - 42, False))
        w = info("a")
        expect("it has a class and a process", (w["class"], w["initialClass"], w["xwayland"], w["pid"]), ("A", "A", True, os.getpid()))
        until("it is drawn", lambda: color(600, 300), "aa0000")
        until("it has the focus in X", lambda: (x.focus(), a.states(), root("_NET_ACTIVE_WINDOW")), (a.id, ["focused"], [a.id]))
        expect("it is a normal window", x.get(a.id, "WM_STATE"), [1, 0])

        b = XWindow(x, "b", 0x0000AA)
        until("a second one is next to it", there, ["a", "b"])
        until("the first one is told", lambda: (*a.box(), False), box("a"))
        expect("and smaller", a.box()[2] < W // 2, True)
        until("the focus is in the new one", lambda: (focus(), x.focus(), a.states()), ("b", b.id, []))
        until("the lists have both", lambda: (root("_NET_CLIENT_LIST"), root("_NET_CLIENT_LIST_STACKING")), ([a.id, b.id], [a.id, b.id]))
        d('hl.dsp.focus({ window = "title:a" })')
        until("the focus goes back", lambda: (x.focus(), root("_NET_CLIENT_LIST_STACKING")), (a.id, [b.id, a.id]))
        expect("they are not told to take it, as they did not say that they have to be", (a.told()[1], b.told()[1]), (0, 0))
        a.rename("æ ø")
        until("a title can change", there, ["b", "æ ø"])
        a.rename("a")

        was = box("b")
        seen = x.count("configured")
        b.place(5, 5, 200, 200)
        expect("a tiled one stays", (box("b"), b.box()), (was, was[:4]))
        until("and is told so", lambda: x.count("configured") > seen, True)

        # dialogs and sizes
        c = XWindow(x, "c", 0x00AA00, parent=a)
        until("a dialog floats in the middle", lambda: box("c"), ((W - 300) // 2, (H - 200) // 2, 300, 200, True))
        until("and is on top", lambda: color(W // 2, H // 2), "00aa00")
        c.place(100, 120)
        until("it can move itself", lambda: (box("c"), c.box()), ((100, 120, 300, 200, True), (100, 120, 300, 200)))
        c.place(w=400, h=250)
        until("and has the size that it wants", lambda: box("c"), (100, 120, 400, 250, True))
        d('hl.dsp.window.move({ x = 200, y = 210 })')
        until("X is told of a move", c.box, (200, 210, 400, 250))
        c.hide()
        until("a hidden one is gone", there, ["a", "b"])
        expect("and has no state", (x.get(c.id, "WM_STATE"), x.get(c.id, "_NET_WM_STATE")), ([0, 0], None))
        c.show()
        until("and can come back", there, ["a", "b", "c"])
        c.destroy()
        until("or end", there, ["a", "b"])

        fixed = XWindow(x, "fixed", box=(0, 0, 320, 240), least=(320, 240), most=(320, 240))
        until("one with a fixed size floats", lambda: box("fixed"), ((W - 320) // 2, (H - 240) // 2, 320, 240, True))
        fixed.destroy()
        at = XWindow(x, "at", box=(300, 150, 200, 100), kind="DIALOG")
        until("one that says where goes there", lambda: box("at"), (300, 150, 200, 100, True))
        at.destroy()
        tiny = XWindow(x, "tiny", box=(0, 0, 1, 1), kind="DIALOG", show=False)
        # what it says only counts here once the window manager knows the window
        x.sync()
        time.sleep(0.2)
        tiny.sizes(base=(260, 130))
        tiny.show()
        until("one without a size gets one", lambda: box("tiny")[2:], (260, 130, True))
        tiny.destroy()
        quiet = XWindow(x, "quiet", kind="UTILITY")
        until("a utility window opens", there, ["a", "b", "quiet"])
        expect("without the focus", focus(), "b" if focus() == "b" else "a")
        quiet.destroy()
        active = XWindow(x, "active", kind="DIALOG", takes_input=False)
        until("one that takes the focus itself is told to", lambda: active.told()[1], 1)
        expect("and it is up to it", x.focus() != active.id, True)
        active.destroy()

        # those that place themselves
        d('hl.dsp.focus({ window = "title:a" })')
        until("the focus is back", x.focus, a.id)
        menu = XWindow(x, "menu", 0xAAAA00, box=(50, 60, 120, 90), unmanaged=True, kind="POPUP_MENU")
        until("a menu is where it says", lambda: box("menu"), (50, 60, 120, 90, True))
        until("without a border", lambda: (color(50, 60), color(49, 60)), ("aaaa00", "aa0000"))
        expect("and without the focus", (focus(), x.focus()), ("a", a.id))
        expect("X does not manage it", x.get(menu.id, "WM_STATE"), None)
        p = Pointer(s, connect(s))
        p.click(100, 100)
        until("a click gets to it", lambda: x.count("button"), 1)
        expect("and leaves the focus", (focus(), x.focus()), ("a", a.id))
        menu.place(200, 220, 130, 80)
        until("it can go elsewhere", lambda: (box("menu"), menu.box()), ((200, 220, 130, 80, True), (200, 220, 130, 80)))
        menu.destroy()
        until("and close", there, ["a", "b"])

        # what programs ask for
        b.state(1, "FULLSCREEN")
        until("one can be fullscreen", lambda: (box("b")[:4], b.box(), info("b")["fullscreen"]), ((0, 0, W, H), (0, 0, W, H), 2))
        until("and is told so", lambda: "fullscreen" in b.states(), True)
        b.state(2, "FULLSCREEN")
        until("and not any more", lambda: (box("b"), b.states().count("fullscreen")), (was, 0))
        b.state(1, "MAXIMIZED_VERT", "MAXIMIZED_HORZ")
        time.sleep(0.1)
        expect("to be maximized right after that does not count", info("b")["fullscreen"], 0)
        b.state(1, "MAXIMIZED_VERT", "MAXIMIZED_HORZ")
        until("but then it does", lambda: info("b")["fullscreen"], 1)
        b.state(0, "MAXIMIZED_VERT", "MAXIMIZED_HORZ")
        until("until it takes that back", lambda: info("b")["fullscreen"], 0)
        d('hl.dsp.focus({ window = "title:a" })')
        b.activate()
        expect("it does not get the focus by asking", focus(), "a")
        s.ctl("eval", "hl.config({ misc = { focus_on_activate = true } })")
        b.activate()
        until("unless that is allowed", focus, "b")

        game = XWindow(x, "game", 0x888888, box=(0, 0, W, H), unmanaged=True, bare=True)
        until("a game that covers the screen by itself is fullscreen", lambda: info("game")["fullscreen"] if "game" in there() else None, 2)
        game.destroy()
        until("until it ends", there, ["a", "b"])

        # with a Wayland window
        cw = connect(s)
        way = Window(cw, "way", 0xFF336699)
        until("a Wayland window takes the focus", lambda: (focus(), root("_NET_ACTIVE_WINDOW"), x.focus()), ("way", [0], 0))
        expect("and no X11 window says that it has it", (a.states(), b.states()), ([], []))
        expect("only Xwayland gets its protocol", "xwayland_shell_v1" in cw.globals, False)
        way.close()
        until("X gets it back", lambda: x.focus() in (a.id, b.id), True)

        # closing
        d('hl.dsp.window.close({ window = "title:b" })')
        until("a program is asked to close", lambda: b.told()[0], True)
        b.destroy()
        y = X(display)
        rude = XWindow(y, "rude", closes=False)
        until("one that can not be asked", there, ["a", "rude"])
        d('hl.dsp.window.close({ window = "title:rude" })')
        until("is ended", there, ["a"])
        expect("with no errors in X", x.errors, [])

        # the end of the server
        os.kill(xwayland_of(s), signal.SIGKILL)
        until("without Xwayland the windows are gone", there, [])
        until("the same display is there again", lambda: display_of(s), display)
        x = X(display)
        XWindow(x, "again", 0x00AAAA)
        until("and works", there, ["again"])
        s.ctl("eval", "hl.config({ xwayland = { enabled = false } })")
        assert s.server.poll() is None
        x.close()
    finally:
        print("ended with", s.close())
    expect("no display is left behind", pathlib.Path(f"/tmp/.X11-unix/X{display[1:]}").exists(), False)


def test_random(seed, steps=6000):
    """Windows that say anything about themselves."""
    rng = random.Random(seed)
    s = e2e.Session(options=["--software"])
    try:
        x = X(display_of(s))
        names = ["WM_CLASS", "WM_NAME", "WM_TRANSIENT_FOR", "WM_HINTS", "WM_NORMAL_HINTS", "WM_PROTOCOLS", "WM_WINDOW_ROLE", "_NET_WM_NAME", "_NET_WM_STATE",
                 "_NET_WM_WINDOW_TYPE", "_MOTIF_WM_HINTS", "_NET_ACTIVE_WINDOW", "WL_SURFACE_ID", "WL_SURFACE_SERIAL", "WM_CHANGE_STATE"]
        atoms = [x.atom(n) for n in names] + [x.atom(f"_NET_WM_STATE_{n}") for n in ("FULLSCREEN", "MAXIMIZED_VERT", "MODAL", "DEMANDS_ATTENTION")]
        kinds = [x.atom(f"_NET_WM_WINDOW_TYPE_{n}") for n in ("DIALOG", "MENU", "SPLASH", "NORMAL", "DND")]
        windows = []
        number = lambda: rng.choice([0, 1, 2, 3, 5, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, rng.getrandbits(32), rng.randrange(2000), *atoms, *kinds, *[w.id for w in windows]])
        for n in range(steps):
            if not windows or (len(windows) < 12 and rng.random() < 0.05):
                box = (rng.randrange(-32768, 32768), rng.randrange(-32768, 32768), rng.choice([1, 50, 300, 4000]), rng.choice([1, 50, 300, 4000]))
                windows.append(XWindow(x, f"r{n}", box=box, unmanaged=rng.random() < 0.3, show=rng.random() < 0.8))
                continue
            w = rng.choice(windows)
            what = rng.randrange(8)
            if what == 0:
                x.change(w.id, rng.choice(names), rng.choice(atoms + [4, 31, 33, 35, 41]), [number() for _ in range(rng.randrange(20))])
            elif what == 1:
                x.change(w.id, rng.choice(names), rng.choice([31, x.atom("UTF8_STRING")]), rng.randbytes(rng.choice([0, 1, 30, 9000])), 8)
            elif what == 2:
                x.message(w.id, rng.choice(names), [number() for _ in range(5)])
            elif what == 3:
                w.place(*[rng.choice([None, rng.randrange(-32768, 32768)]) for _ in range(2)], *[rng.choice([None, rng.randrange(1, 3000)]) for _ in range(2)])
            elif what == 4:
                rng.choice([w.show, w.hide])()
            elif what == 5 and rng.random() < 0.2:
                windows.remove(w)
                w.destroy()
            elif what == 6:
                x.send(42, 0, struct.pack("<III", w.id, 0, 0))  # takes the focus
            elif what == 7 and rng.random() < 0.3:
                s.ctl("dispatch", rng.choice(["hl.dsp.window.float()", "hl.dsp.window.fullscreen()", "hl.dsp.focus({ workspace = %d })" % rng.randint(1, 3)]))
            if n % 50 == 0:
                x.sync()
        x.sync()
        expect(f"{steps} requests of any kind do no harm", s.server.poll(), None)
        x.close()
        end = time.time() + 5
        while s.json("clients") and time.time() < end:
            time.sleep(0.05)
        expect("and nothing is left of them", s.json("clients"), [])
    finally:
        s.close()


def test_off():
    s = e2e.Session(options=["--software", "--config", str(config("hl.config({ xwayland = { enabled = false } })"))])
    try:
        expect("it can be turned off", display_of(s), None)
    finally:
        s.close()


def config(text):
    path = pathlib.Path(os.environ.get("TMPDIR", "/tmp")) / f"hl-x11-{os.getpid()}.lua"
    path.write_text(text + "\n")
    return path


def main():
    for options in ([], ["--software"]):
        print("==", *options or ["with the GPU"])
        test(options)
    for seed in range(4):
        test_random(seed)
    test_off()


if __name__ == "__main__":
    main()
