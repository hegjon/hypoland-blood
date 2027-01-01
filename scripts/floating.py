#!/usr/bin/env python3
"""Floating windows on build/hypoland: dialogs, sizes that a client insists on, what is on top, where they go, and
that they are drawn and clicked there.

    blood build -o build/hypoland && scripts/floating.py
"""
import json
import subprocess

import e2e
from wl import Client, Refused

W, H = e2e.W, e2e.H


class Window:
    """A toplevel that takes every size it is given, or keeps its own."""

    def __init__(self, c, title, color, own=(300, 200), parent=None, least=None, most=None, first=None):
        self.c, self.color, self.own = c, color, own
        self.surface = c.call(c.compositor, "create_surface")
        self.xdg = c.call(c.wm, "get_xdg_surface", self.surface)
        self.top = c.call(self.xdg, "get_toplevel")
        c.call(self.top, "set_title", title)
        if parent:
            c.call(self.top, "set_parent", parent.top)
        self.limit(least, most)
        if first:
            first(self)
        c.call(self.surface, "commit")
        c.sync()
        self.first = tuple(c.last(self.top, "configure")[:2])
        self.draw()

    def limit(self, least=None, most=None):
        if least:
            self.c.call(self.top, "set_min_size", *least)
        if most:
            self.c.call(self.top, "set_max_size", *most)

    def draw(self):
        """Acknowledges the last size and has something of that size shown."""
        c = self.c
        c.sync()
        w, h = c.last(self.top, "configure")[:2]
        self.size = w or self.own[0], h or self.own[1]
        c.call(self.xdg, "ack_configure", c.last(self.xdg, "configure")[0])
        c.call(self.xdg, "set_window_geometry", 0, 0, *self.size)
        c.call(self.surface, "attach", c.buffer(*self.size, self.color), 0, 0)
        c.call(self.surface, "commit")
        c.sync()

    def close(self):
        for obj, name in ((self.top, "destroy"), (self.xdg, "destroy"), (self.surface, "destroy")):
            self.c.call(obj, name)
        self.c.sync()


def connect(s):
    c = Client(s.run / "wayland-1")
    c.wm, c.compositor = c.bind("xdg_wm_base"), c.bind("wl_compositor")
    return c


def box(s, title):
    c = next(c for c in json.loads(s.ctl("-j", "clients")) if c["title"] == title)
    return (*c["at"], *c["size"], c["floating"])


def pixel(s, x, y):
    subprocess.run(["grim", "-t", "ppm", s.dir / "f.ppm"], env=s.env, check=True, timeout=5)
    px = (s.dir / "f.ppm").read_bytes().split(b"\n", 3)[3]
    return px[(y * W + x) * 3:(y * W + x) * 3 + 3].hex()


def expect(what, got, wanted):
    assert got == wanted, f"{what}: {got}, not {wanted}"
    print("ok", what)


def order(s):
    return [c["title"] for c in json.loads(s.ctl("-j", "clients"))]


def test(options):
    s = e2e.Session(options=options)
    d = s.dispatch
    try:
        c = connect(s)
        a = Window(c, "a", 0xFFAA0000)
        expect("the first one is asked to fill the screen", a.first, (W, H))
        a.draw()
        full = box(s, "a")

        dialog = Window(c, "dialog", 0xFF00AA00, parent=a)
        expect("a dialog picks its size", dialog.first, (0, 0))
        mid = full[0] + full[2] / 2, full[1] + full[3] / 2
        expect("and is in the middle of its parent", box(s, "dialog"), (round(mid[0] - 150), round(mid[1] - 100), 300, 200, True))
        expect("the parent stays as it was", box(s, "a"), full)
        x, y = box(s, "dialog")[:2]
        expect("it is drawn on top", (pixel(s, x, y), pixel(s, x + 299, y + 199), pixel(s, x - 10, y)), ("00aa00", "00aa00", "aa0000"))
        expect("with a border", pixel(s, x - 1, y - 1) not in ("00aa00", "aa0000"), True)

        fixed = Window(c, "fixed", 0xFF0000AA, own=(240, 160), least=(240, 160), most=(240, 160))
        expect("one of a fixed size floats in the middle", box(s, "fixed"), ((W - 240) // 2, (H - 160) // 2, 240, 160, True))
        d("hl.dsp.window.resize({ x = 50, y = 50, relative = true })")
        fixed.draw()
        expect("and gets its size back", box(s, "fixed"), ((W - 240) // 2, (H - 160) // 2, 240, 160, True))
        d('hl.dsp.window.float({ action = "disable" })')
        expect("it does not get tiled", box(s, "fixed")[4], True)

        expect("the last one is on top", order(s), ["a", "dialog", "fixed"])
        d('hl.dsp.window.alter_zorder({ mode = "bottom" })')
        expect("until it is lowered", order(s), ["fixed", "a", "dialog"])
        fx, fy = box(s, "fixed")[:2]
        expect("below the other one", pixel(s, fx + 120, fy + 80), "00aa00")
        d("hl.dsp.window.move({ x = 100, y = 100 })")
        expect("but above what is tiled", pixel(s, 101, 101), "0000aa")

        d('hl.dsp.window.move({ direction = "left" })')
        d('hl.dsp.window.move({ direction = "down" })')
        border = 1
        expect("to the corner", box(s, "fixed"), (border, H - 160 - border, 240, 160, True))
        d("hl.dsp.window.move({ x = 30, y = -40, relative = true })")
        expect("by some pixels", box(s, "fixed")[:2], (border + 30, H - 160 - border - 40))
        d("hl.dsp.window.move({ x = -100, y = 700 })")
        expect("partly off the screen", box(s, "fixed")[:2], (-100, 700))
        d("hl.dsp.window.center()")
        expect("and to the middle", box(s, "fixed")[:2], (fx, fy))

        d('hl.dsp.focus({ window = "title:a" })')
        d("hl.dsp.window.float()")
        a.draw()
        floats = box(s, "a")
        expect("a tiled window floats", floats[4], True)
        d("hl.dsp.window.resize({ x = 400, y = 300 })")
        a.draw()
        expect("resized around its middle", box(s, "a")[2:4], (400, 300))
        d("hl.dsp.window.float()")
        a.draw()
        expect("and goes back", box(s, "a"), full)
        d("hl.dsp.window.float()")
        a.draw()
        expect("it remembers its size", box(s, "a")[2:4], (400, 300))
        d("hl.dsp.window.float()")
        a.draw()

        most = Window(c, "most", 0xFFAAAA00, most=(200, 200))
        most.draw()
        expect("one with a small maximum does not get tiled", (box(s, "most")[4], most.size <= (200, 200)), (True, True))
        d("hl.dsp.window.move({ x = 77, y = 88 })")
        before = box(s, "most")
        d("hl.dsp.window.move({ workspace = 2 })")
        clients = {c["title"]: c["workspace"]["id"] for c in json.loads(s.ctl("-j", "clients"))}
        expect("one goes to another workspace alone", clients, {"a": 1, "dialog": 1, "fixed": 1, "most": 2})
        expect("and keeps its place there", (before[:2], box(s, "most")), ((77, 88), before))
        expect("where it is drawn", pixel(s, 78, 89), "aaaa00")
        d("hl.dsp.focus({ workspace = 1 })")
        expect("but not on the first", pixel(s, 78, 89) != "aaaa00", True)
        c.close()

        for parent in ("self", "child"):
            c = connect(s)
            one = Window(c, "one", 0xFFFFFFFF)
            two = Window(c, "two", 0xFFFFFFFF, parent=one)
            try:
                c.call(one.top, "set_parent", one.top if parent == "self" else two.top)
                c.sync()
                raise AssertionError(f"{parent} as parent was taken")
            except Refused as e:
                expect(f"{parent} is refused as parent", e.code, 1)
            finally:
                c.close()
        assert s.server.poll() is None
    finally:
        s.close()


def main():
    for options in ([], ["--software"]):
        print("==", *options or ["with the GPU"])
        test(options)


if __name__ == "__main__":
    main()
