#!/usr/bin/env python3
"""Fullscreen and maximized windows on build/hypoland: by dispatchers and as clients ask for it, what stays above them, what
has the focus, and where everything is afterwards.

    blood build -o build/hypoland && scripts/fullscreen.py
"""
import e2e
from drag import LEFT, Pointer, states
from floating import Window, box, connect, expect, pixel
from wl import LEFT as AT_LEFT
from wl import RIGHT as AT_RIGHT
from wl import TOP, Layer

W, H = e2e.W, e2e.H
FULL, ACTIVE = 2, 4
SCREEN = (0, 0, W, H)


def test(options):
    s = e2e.Session(options=options)
    d = s.dispatch
    try:
        c = connect(s)
        info = lambda title: next(w for w in s.json("clients") if w["title"] == title)
        modes = lambda title: (info(title)["fullscreen"], info(title)["fullscreenClient"])
        focus = lambda: s.json("activewindow").get("title")
        color = lambda x, y: pixel(s, x, y)

        def draw(*windows):
            for w in windows:
                w.draw()

        bar = Layer(c, "bar", 2, 0xFF00FFFF, anchor=TOP | AT_LEFT | AT_RIGHT, size=(0, 30), exclusive_zone=30)
        c.sync()
        a = Window(c, "a", 0xFFAA0000)
        b = Window(c, "b", 0xFF0000AA)
        draw(a, b)
        before = box(s, "a"), box(s, "b")
        expect("two next to each other, and a bar", (before[0][1], focus()), (51, "b"))

        d("hl.dsp.window.fullscreen()")
        draw(b)
        expect("fullscreen is all of the screen", box(s, "b")[:4], SCREEN)
        expect("both modes are", modes("b"), (2, 2))
        expect("its client is told", FULL in states(b), True)
        expect("the other one keeps its place", box(s, "a"), before[0])
        expect("but is not in reach", (info("a")["acceptsInput"], info("b")["acceptsInput"]), (False, True))
        expect("the workspace says so", s.json("activeworkspace")["hasfullscreen"], True)
        expect("the bar is behind it, and there is no border", (color(W // 2, 10), color(0, 0)), ("0000aa", "0000aa"))
        above = Layer(c, "above", 2, 0xFF00FF00, anchor=TOP, size=(100, 20))
        c.sync()
        c.sync()
        expect("a new layer is not, and goes below the bar all the same", color(W // 2, 35), "00ff00")
        above.destroy()
        c.sync()

        d('hl.dsp.focus({ direction = "left" })')
        expect("there is nothing at its side", (focus(), modes("b")), ("b", (2, 2)))
        for name, code in (("moved", 'move({ direction = "left" })'), ("resized", "resize({ x = 300, y = 300 })"),
                           ("swapped", 'swap({ direction = "left" })')):
            expect(f"it is not {name}", "fullscreen" in s.ctl("dispatch", f"hl.dsp.window.{code}"), True)
        d("hl.dsp.window.cycle_next()")
        draw(a, b)
        expect("another one that gets the focus ends it", (focus(), modes("b"), box(s, "b")), ("a", (0, 0), before[1]))
        expect("its client is told of that", FULL in states(b), False)

        d('hl.dsp.window.fullscreen({ mode = "maximized" })')
        draw(a)
        expect("maximized leaves the gaps, the border and the bar", box(s, "a")[:4], (21, 51, W - 42, H - 72))
        expect("and the bar is there", color(W // 2, 10), "00ffff")
        expect("it is 1", modes("a"), (1, 1))
        d('hl.dsp.window.fullscreen({ mode = "maximized", action = "set" })')
        expect("set leaves it so", modes("a"), (1, 1))
        d("hl.dsp.window.fullscreen()")
        expect("the other mode takes over", modes("a"), (2, 2))
        d('hl.dsp.window.fullscreen({ action = "unset" })')
        draw(a, b)
        expect("and unset ends it", (modes("a"), box(s, "a")), ((0, 0), before[0]))

        # as the client wants it
        c.call(a.top, "set_fullscreen", 0)
        c.sync()
        draw(a)
        expect("a client can ask for it", (modes("a"), box(s, "a")[:4]), ((2, 2), SCREEN))
        c.call(a.top, "unset_fullscreen")
        c.sync()
        draw(a)
        expect("and for the end of it", (modes("a"), box(s, "a")), ((0, 0), before[0]))
        c.call(a.top, "unset_fullscreen")
        c.sync()
        expect("which does nothing twice", modes("a"), (0, 0))

        d("hl.dsp.window.fullscreen_state({ internal = 0, client = 2 })")
        draw(a)
        expect("a client can be told what is not so", (modes("a"), box(s, "a"), FULL in states(a)), ((0, 2), before[0], True))
        d("hl.dsp.window.fullscreen_state({ internal = 2, client = 0 })")
        draw(a)
        expect("and not be told", (modes("a"), box(s, "a")[:4], FULL in states(a)), ((2, 0), SCREEN, False))
        d("hl.dsp.window.fullscreen_state({ internal = 0, client = 0 })")
        draw(a)
        expect("until both are the same", (modes("a"), box(s, "a")), ((0, 0), before[0]))

        # floating ones
        dialog = Window(c, "dialog", 0xFF00AA00, parent=a, least=(200, 100))
        was = box(s, "dialog")
        d("hl.dsp.window.fullscreen()")
        draw(dialog)
        expect("a floating window too", (box(s, "dialog"), modes("dialog")), ((*SCREEN, True), (2, 2)))
        d("hl.dsp.window.fullscreen()")
        draw(dialog)
        expect("it is where it was before", box(s, "dialog"), was)
        d(f'hl.dsp.window.fullscreen({{ window = "title:a" }})')
        draw(a)
        expect("what floated is behind a fullscreen window", (info("dialog")["acceptsInput"], color(was[0] + 5, was[1] + 5)), (False, "aa0000"))
        d('hl.dsp.focus({ window = "title:dialog" })')
        expect("until it gets the focus", (focus(), modes("a"), color(was[0] + 5, was[1] + 5)), ("dialog", (2, 2), "00aa00"))
        late = Window(c, "late", 0xFFAAAA00, parent=a)
        expect("a new one is above it", (focus(), modes("a"), info("late")["acceptsInput"]), ("late", (2, 2), True))
        late.close()
        dialog.close()
        new = Window(c, "new", 0xFFFFFFFF)
        draw(a, b, new)
        expect("a new tiled window ends it", (focus(), modes("a")), ("new", (0, 0)))

        # elsewhere
        d("hl.dsp.window.fullscreen()")
        d("hl.dsp.window.move({ workspace = 2 })")
        draw(new)
        expect("it stays so on another workspace", (box(s, "new")[:4], s.json("activeworkspace")["id"]), (SCREEN, 2))
        d("hl.dsp.focus({ workspace = 1 })")
        draw(a, b)
        expect("and the first is as before", (box(s, "a")[:4], box(s, "b")[:4]), (before[0][:4], before[1][:4]))
        d("hl.dsp.focus({ workspace = 2 })")
        d("hl.dsp.window.float()")
        draw(new)
        expect("it can change to floating", (box(s, "new"), modes("new")), ((*SCREEN, True), (2, 2)))
        mouse = Pointer(s, c)
        s.ctl("eval", 'hl.bind("mouse:272", hl.dsp.window.drag())')
        mouse.to(400, 300)
        mouse.button(LEFT, True)
        expect("moving it with the pointer ends it", modes("new"), (0, 0))
        mouse.button(LEFT, False)
        new.close()

        asks = Window(c, "asks", 0xFF123456, first=lambda w: c.call(w.top, "set_fullscreen", 0))
        draw(asks)
        expect("a client can open that way", (modes("asks"), box(s, "asks")[:4]), ((2, 2), SCREEN))
        asks.close()
        expect("and close", (s.json("activeworkspace")["hasfullscreen"], s.server.poll()), (False, None))

        d("hl.dsp.focus({ workspace = 1 })")
        for option, want in ((0, ("a", (2, 2), (0, 0))), (1, ("b", (0, 0), (2, 2)))):
            s.ctl("eval", f"hl.config({{ misc = {{ on_focus_under_fullscreen = {option} }} }})")
            d('hl.dsp.focus({ window = "title:a" })')
            d('hl.dsp.window.fullscreen({ action = "set" })')
            d('hl.dsp.focus({ window = "title:b" })')
            expect(f"on_focus_under_fullscreen = {option}", (focus(), modes("a"), modes("b")), want)
        expect("wrong modes are refused", "invalid mode" in s.ctl("dispatch", 'hl.dsp.window.fullscreen({ mode = "big" })'), True)
        bar.destroy()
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
