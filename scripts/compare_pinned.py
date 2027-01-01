#!/usr/bin/env python3
"""Pinned windows with dialogs on this port and a C++ Hypoland: both get the same windows, made by hand as foot has no
dialogs, and the same dispatches, and are compared after each step. Arguments and needs are those of compare.py.

Some of what it goes through looks like a mistake, and is what Hypoland does: a dialog of a pinned window is pinned when it
opens, and stays so whatever becomes of its parent.
"""
import time

import compare
from floating import Window
from wl import Client


class Both:
    def __init__(self, ref, port):
        self.sides, self.same = (ref, port), True
        self.clients, self.windows = {}, {side: {} for side in self.sides}
        for side in self.sides:
            c = self.clients[side] = Client(side.dir / side.env["WAYLAND_DISPLAY"])
            c.wm, c.compositor = c.bind("xdg_wm_base"), c.bind("wl_compositor")
            c.sync = self.slow(c.sync)

    @staticmethod
    def slow(sync):
        """The C++ one takes a frame for the size of a window."""
        def later():
            time.sleep(0.12)
            return sync()
        return later

    def each(self, what, act):
        said = [act(side, self.clients[side], self.windows[side]) for side in self.sides]
        time.sleep(0.2)
        for side in self.sides:
            for w in self.windows[side].values():
                w.draw()
        a, b = compare.settle(*self.sides)
        # the C++ one puts a place in Lua into some answers
        if a != b or str(said[0]).split(":")[0] != str(said[1]).split(":")[0]:
            self.same = False
            print(f"different after: {what}\n    ref  {said[0]!r} {a}\n    port {said[1]!r} {b}")

    def open(self, title, parent=None):
        def act(side, c, windows):
            windows[title] = Window(c, title, 0xFF336699, own=(300, 200), parent=windows.get(parent))
        self.each(f"open {title}", act)

    def close(self, *titles):
        for title in titles:
            self.each(f"close {title}", lambda side, c, windows: windows.pop(title).close())

    def ask(self, title, name):
        self.each(f"{title} asks: {name}", lambda side, c, windows: c.call(windows[title].top, name))

    def do(self, *codes):
        for code in codes:
            self.each(code, lambda side, c, windows: side.ctl("dispatch", code))

    def eval(self, code):
        self.each(code, lambda side, c, windows: side.ctl("eval", code))


PIN = 'hl.dsp.window.pin({ window = "title:%s" })'
GO = "hl.dsp.focus({ workspace = %d })"
FULL = 'hl.dsp.window.fullscreen({ window = "title:%s", mode = "%s" })'


def run(ref, port, seed, _, size):
    compare.begin((ref, port), size)
    both = Both(ref, port)

    # the parent is let go of, tiled, and closed
    both.open("a")
    both.open("p", "a")
    both.do(PIN % "p")
    both.open("c", "p")
    both.do(PIN % "p", GO % 2, GO % 1, PIN % "p", 'hl.dsp.window.float({ window = "title:p", action = "disable" })', GO % 2, GO % 1)
    both.close("c", "p")
    both.open("p", "a")
    both.do(PIN % "p")
    both.open("c", "p")
    both.close("p")
    both.do(GO % 2, GO % 1)
    both.close("c")

    # maximized and fullscreen, as the client asks and by dispatchers
    both.open("m", "a")
    both.do(PIN % "m")
    both.ask("m", "set_maximized")
    both.do(PIN % "m", FULL % ("m", "fullscreen"), FULL % ("m", "maximized"), FULL % ("m", "maximized"), FULL % ("m", "maximized"))
    both.ask("m", "unset_maximized")
    both.close("m")

    # let go of under the pointer while another one has the focus, and which one gets it on the way back
    both.eval("hl.config({ input = { follow_mouse = 0, float_switch_override_focus = 0 } })")
    both.open("u", "a")
    both.do(PIN % "u", 'hl.dsp.window.move({ window = "title:u", x = 100, y = 100 })', 'hl.dsp.focus({ window = "title:a" })')
    both.do("hl.dsp.cursor.move({ x = 200, y = 200 })", PIN % "u", GO % 2, GO % 1)
    both.do('hl.dsp.focus({ window = "title:u" })', PIN % "u", GO % 2, GO % 1, 'hl.dsp.focus({ window = "title:a" })', GO % 2, GO % 1)
    # the pinned one had the focus last here, but does not count
    both.do('hl.dsp.focus({ window = "title:u" })', GO % 2)
    both.open("x")
    both.do(GO % 1, GO % 2, 'hl.dsp.window.move({ window = "title:u", workspace = 1, follow = false })', GO % 1)

    for c in both.clients.values():
        c.close()
    print(f"seed {seed}: {'the same' if both.same else 'different'}")
    return both.same


if __name__ == "__main__":
    # the C++ one opens a window of its own for clients that do not answer pings
    compare.REF_ONLY += "\nhl.config({ misc = { enable_anr_dialog = false } })\n"
    compare.run = run
    compare.main()
