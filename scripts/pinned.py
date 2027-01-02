#!/usr/bin/env python3
"""Pinned windows on build/hypoland: that they stay on the screen and above all others, what has the focus meanwhile,
fullscreen with and without `binds:allow_pin_fullscreen`, and what their dialogs and a window that opens again get.

    blood build -o build/hypoland && scripts/pinned.py
"""
import e2e
from drag import LEFT
from drag import Pointer as Mouse
from floating import Window, box, connect, expect, pixel

W, H = e2e.W, e2e.H


class Pointer(Mouse):
    def click(self, x, y):
        self.to(x, y)
        self.button(LEFT, True)
        self.button(LEFT, False)


def test(options):
    s = e2e.Session(options=options)
    d = s.dispatch
    try:
        c = connect(s)
        info = lambda title: next(w for w in s.json("clients") if w["title"] == title)
        pins = lambda title: (info(title)["pinned"], info(title)["pinFullscreened"])
        home = lambda title: info(title)["workspace"]["id"]
        focus = lambda: s.json("activewindow").get("title")
        color = lambda x, y: pixel(s, x, y)

        a = Window(c, "a", 0xFFAA0000)
        expect("a tiled window can not be pinned", "does not qualify" in s.ctl("dispatch", "hl.dsp.window.pin()"), True)
        b = Window(c, "b", 0xFF0000AA, parent=a)
        was = box(s, "b")
        x, y = was[0] + 20, was[1] + 20
        d("hl.dsp.window.pin()")
        expect("a floating one can", (pins("b"), info("b")["allowedOverFullscreen"]), ((True, False), True))
        d("hl.dsp.focus({ workspace = 2 })")
        expect("it comes along", (home("b"), home("a"), box(s, "b")), (2, 1, was))
        expect("with the focus", (focus(), color(x, y)), ("b", "0000aa"))
        expect("and nothing else does", color(was[0] - 20, was[1] - 20) != "aa0000", True)

        over = Window(c, "over", 0xFF00AA00, own=(500, 400), parent=a)
        expect("a newer one is below it", (focus(), color(x, y), color(was[0] - 20, was[1] - 20)), ("over", "0000aa", "00aa00"))
        d('hl.dsp.window.alter_zorder({ mode = "top" })')
        expect("also if it is raised", color(x, y), "0000aa")
        p = Pointer(s, c)
        p.click(x, y)
        expect("a click goes to the pinned one", focus(), "b")
        p.click(was[0] - 20, was[1] - 20)
        expect("and next to it to the other one", focus(), "over")

        d("hl.dsp.window.fullscreen()")
        over.draw()
        expect("it is above a fullscreen window", (color(5, 5), color(x, y), info("b")["acceptsInput"]), ("00aa00", "0000aa", True))
        d('hl.dsp.focus({ window = "title:b" })')
        d('hl.dsp.window.alter_zorder({ mode = "bottom" })')
        expect("also from the bottom", (focus(), color(x, y)), ("b", "0000aa"))
        d("hl.dsp.window.pin()")
        expect("let go of, it is below and without the focus", (focus(), info("b")["visible"], color(x, y)), (None, False, "00aa00"))
        d('hl.dsp.window.pin({ window = "title:b" })')
        d('hl.dsp.focus({ window = "title:over" })')
        d("hl.dsp.window.fullscreen()")
        over.close()

        d('hl.dsp.focus({ window = "title:b" })')
        d("hl.dsp.window.fullscreen()")
        expect("it does not become fullscreen itself", (info("b")["fullscreen"], pins("b")), (0, (True, False)))
        d('hl.dsp.window.move({ workspace = 3, follow = false })')
        expect("on a hidden workspace it is still shown", (home("b"), color(x, y)), (3, "0000aa"))
        p.click(x, y)
        expect("and comes here when it gets the focus", (home("b"), focus()), (2, "b"))
        expect("which ends the workspace it was on", 3 in [w["id"] for w in s.json("workspaces")], False)

        d('hl.dsp.window.move({ workspace = 3, follow = false })')
        last = Window(c, "last", 0xFF555555)
        expect("a new window has the focus", (home("b"), focus()), (3, "last"))
        last.close()
        expect("closing the last one here gives it to the pinned one under the pointer", (home("b"), focus()), (2, "b"))

        s.ctl("eval", "hl.config({ binds = { allow_pin_fullscreen = true } })")
        d("hl.dsp.window.fullscreen()")
        b.draw()
        expect("if that is allowed, it is fullscreen and not pinned", (info("b")["fullscreen"], pins("b"), color(5, 5)), (2, (False, True), "0000aa"))
        d("hl.dsp.focus({ workspace = 1 })")
        expect("and stays on its workspace", (home("b"), focus()), (2, "a"))
        d("hl.dsp.focus({ workspace = 2 })")
        d("hl.dsp.window.fullscreen()")
        b.draw()
        expect("afterwards it is pinned again", (info("b")["fullscreen"], pins("b"), box(s, "b")), (0, (True, False), was))

        child = Window(c, "child", 0xFF888888, own=(100, 80), parent=b)
        expect("a dialog of it is pinned too", pins("child"), (True, False))
        d("hl.dsp.focus({ workspace = 4 })")
        expect("both come along", (home("b"), home("child")), (4, 4))
        child.close()

        c.call(b.surface, "attach", 0, 0, 0)
        c.call(b.surface, "commit")
        c.sync()
        expect("it can close", [w["title"] for w in s.json("clients")], ["a"])
        c.call(b.surface, "commit")
        b.draw()
        expect("and is pinned when it opens again", (pins("b"), box(s, "b")[4]), ((True, False), True))
        d("hl.dsp.window.float()")
        b.draw()
        expect("a tiled one is not", (pins("b"), box(s, "b")[4]), ((False, False), False))
        d("hl.dsp.focus({ workspace = 1 })")
        expect("so it stays", (home("b"), focus()), (4, "a"))

        Window(c, "late", 0xFF444444, own=(300, 200), parent=a)
        d('hl.dsp.focus({ window = "title:a" })')
        d('hl.dsp.window.fullscreen({ mode = "maximized" })')
        a.draw()
        d('hl.dsp.window.pin({ window = "title:late" })')
        x, y = box(s, "late")[:2]
        p.click(x + 20, y + 20)
        expect("one that is pinned above a maximized one gets a click", (pins("late"), focus()), ((True, False), "late"))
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
