#!/usr/bin/env python3
"""Moving and resizing windows with the pointer on build/hypoland, by binds and as clients ask for it, and pointers that
a client moves.

    blood build -o build/hypoland && scripts/drag.py
"""
import json
import time

import e2e
from floating import Window, box, connect, expect, order
from wl import Refused

W, H = e2e.W, e2e.H
LEFT, RIGHT = 272, 273
CONFIG = """
hl.bind("mouse:272", hl.dsp.window.drag())
hl.bind("mouse:273", hl.dsp.window.resize())
"""


class Pointer:
    """A virtual one."""

    def __init__(self, s, c):
        self.s, self.c = s, c
        self.id = c.call(c.bind("zwlr_virtual_pointer_manager_v1"), "create_virtual_pointer", 0)

    def send(self, name, *values):
        self.c.call(self.id, name, time.monotonic_ns() // 1000000 & 0xFFFFFFFF, *values)
        self.c.call(self.id, "frame")
        self.c.sync()
        # a resize only looks at the pointer once for each frame
        time.sleep(0.04)

    def to(self, x, y):
        self.send("motion_absolute", x, y, W, H)

    def by(self, x, y):
        self.send("motion", x, y)

    def button(self, button, down):
        self.send("button", button, int(down))

    def drag(self, button, start, *stops):
        self.to(*start)
        self.button(button, True)
        for p in stops:
            self.to(*p)
        self.button(button, False)


def states(w):
    """Those a window has been told last."""
    data = w.c.last(w.top, "configure")[2]
    return {int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)}


def test(options):
    s = e2e.Session(options=options)
    d = s.dispatch
    lua = lambda code: expect(f"hl: {code.strip()[:60]!r}", s.ctl("eval", code), "ok")
    try:
        c = connect(s)
        mouse = Pointer(s, c)
        seat = c.bind("wl_seat")
        pointer = c.call(seat, "get_pointer")
        cursor = lambda: tuple(int(n) for n in s.ctl("cursorpos").split(", "))
        mouse.to(300, 200)
        expect("it goes where it is sent", cursor(), (300, 200))
        mouse.by(-20.5, 30)
        expect("and from there", cursor(), (279, 230))
        mouse.by(-9000, 9000)
        expect("but not off the screen", cursor(), (0, H - 1))

        lua(CONFIG)
        a = Window(c, "a", 0xFFAA0000)
        a.draw()
        full = box(s, "a")
        dialog = Window(c, "dialog", 0xFF00AA00, parent=a)
        x, y, w, h, _ = box(s, "dialog")
        # the first movement after a pause does not take the focus along, but that of a new one does
        mouse.to(x + 10, y + 20)
        time.sleep(0.6)
        Pointer(s, c).to(full[0] + 5, full[1] + 5)
        expect("a new pointer takes the focus along at once", s.json("activewindow")["title"], "a")
        mouse.drag(LEFT, (x + 10, y + 20), (x + 50, y + 60), (x + 110, y - 30))
        expect("a floating window goes along", box(s, "dialog"), (x + 100, y - 50, w, h, True))
        expect("and does not get the click", c.last(pointer, "button"), None)
        mouse.to(5, 5)
        expect("until the button is up", box(s, "dialog")[:2], (x + 100, y - 50))
        x, y = x + 100, y - 50

        mouse.to(x + w - 10, y + h - 10)
        mouse.button(RIGHT, True)
        mouse.to(x + w + 40, y + h + 20)
        c.sync()
        expect("its client is told of a resize", 3 in states(dialog), True)
        mouse.button(RIGHT, False)
        dialog.draw()
        expect("and of the end of it", 3 in states(dialog), False)
        expect("the corner next to the pointer moves", box(s, "dialog"), (x, y, w + 50, h + 30, True))
        mouse.drag(RIGHT, (x + 5, y + 5), (x + 25, y + 15))
        dialog.draw()
        expect("the first one too", box(s, "dialog"), (x + 20, y + 10, w + 30, h + 20, True))
        mouse.drag(RIGHT, (x + 25, y + 15), (x + 900, y + 900))
        dialog.draw()
        # one that sets no limit has 1x1, as in the C++, and not MIN_WINDOW_SIZE
        expect("down to nothing", box(s, "dialog")[2:4], (1, 1))
        dialog.close()
        dialog = Window(c, "dialog", 0xFF00AA00, parent=a, least=(120, 90), most=(500, 400))
        x, y, w, h, _ = box(s, "dialog")
        mouse.drag(RIGHT, (x + 5, y + 5), (x + 900, y + 900))
        dialog.draw()
        expect("but not below what the client allows", box(s, "dialog"), (x + w - 120, y + h - 90, 120, 90, True))
        d("hl.dsp.window.move({ x = 50, y = 50 })")
        x, y = 50, 50
        mouse.drag(RIGHT, (x + 115, y + 85), (x + 800, y + 600))
        dialog.draw()
        expect("nor above it", box(s, "dialog"), (x, y, 500, 400, True))
        dialog.close()

        b = Window(c, "b", 0xFF0000AA)
        a.draw()
        b.draw()
        left, right = box(s, "a"), box(s, "b")
        expect("two next to each other", (left[4], right[4], left[0] < right[0]), (False, False, True))
        mouse.to(left[0] + 50, left[1] + 50)
        mouse.button(LEFT, True)
        mouse.to(right[0] + right[2] - 40, right[1] + 100)
        a.draw()
        b.draw()
        expect("a tiled window floats while it is moved", (box(s, "a")[4], box(s, "b")[4]), (True, False))
        expect("the other one has all the space", box(s, "b"), full)
        expect("the window that is moved is on top", order(s)[-1], "a")
        mouse.button(LEFT, False)
        a.draw()
        b.draw()
        expect("and goes into the layout where it is let go", (box(s, "a"), box(s, "b")), (right, left))

        mouse.drag(RIGHT, (right[0] + 20, 300), (right[0] - 80, 300))
        a.draw()
        b.draw()
        now = box(s, "a"), box(s, "b")
        expect("a resize moves the edge between them", (now[0][0], now[1][2]), (right[0] - 100, left[2] - 100))
        a.close()

        # a client that has a title bar of its own
        lua('hl.unbind("all")')
        d('hl.dsp.window.float({ action = "enable" })')
        d("hl.dsp.window.resize({ x = 300, y = 200 })")
        d("hl.dsp.window.move({ x = 200, y = 200 })")
        b.draw()
        mouse.to(250, 220)
        c.call(b.top, "move", seat, 12345)
        mouse.to(300, 300)
        expect("a client can not move its window without a button", box(s, "b")[:2], (200, 200))
        mouse.to(250, 220)
        mouse.button(LEFT, True)
        serial = c.last(pointer, "button")[0]
        c.call(b.top, "move", seat, serial)
        c.sync()
        expect("with one it can, and the pointer leaves it", c.last(pointer, "leave") is not None, True)
        mouse.to(260, 250)
        mouse.to(350, 320)
        mouse.button(LEFT, False)
        expect("until the button is up", box(s, "b")[:2], (300, 300))
        c.call(b.top, "move", seat, serial)
        mouse.to(400, 400)
        expect("but not again with the same one", box(s, "b")[:2], (300, 300))
        mouse.to(350, 320)
        mouse.button(LEFT, True)
        c.call(b.top, "resize", seat, c.last(pointer, "button")[0], 8)
        c.sync()
        mouse.to(400, 390)
        mouse.button(LEFT, False)
        b.draw()
        expect("a resize to the right leaves the height", box(s, "b"), (300, 300, 350, 200, True))

        lua(CONFIG)
        lua("hl.config({ general = { snap = { enabled = true } } })")
        mouse.drag(LEFT, (310, 310), (100, 100), (17, 14))
        expect("it snaps to the corner", box(s, "b")[:2], (1, 1))
        mouse.drag(LEFT, (20, 20), (60, 60))
        expect("and lets go of it", box(s, "b")[:2], (41, 41))
        lua("hl.config({ general = { snap = { enabled = false } }, binds = { drag_threshold = 30 } })")
        mouse.drag(LEFT, (51, 51), (60, 60))
        expect("a short way does nothing with drag_threshold", box(s, "b")[:2], (41, 41))
        mouse.drag(LEFT, (51, 51), (101, 101), (111, 111))
        expect("a longer one does", box(s, "b")[:2] != (41, 41), True)

        mouse.to(*(n + 10 for n in box(s, "b")[:2]))
        mouse.button(LEFT, True)
        mouse.by(60, 60)
        c.close()
        time.sleep(0.2)
        expect("a window can go while it is moved", (s.json("clients"), s.server.poll()), ([], None))

        for bad in ("axis", "resize"):
            c = connect(s)
            try:
                if bad == "axis":
                    c.call(Pointer(s, c).id, "axis", 0, 2, 1.0)
                else:
                    c.call(Window(c, "w", 0xFFFFFFFF).top, "resize", c.bind("wl_seat"), 0, 3)
                c.sync()
                raise AssertionError(f"a wrong {bad} was taken")
            except Refused as e:
                expect(f"a wrong {bad} is refused", e.code, 0)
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
