#!/usr/bin/env python3
"""Copying and pasting on build/hypoland: the clipboard and the primary selection, between Wayland clients, for programs that
watch both, with wl-copy and wl-paste, and between X11 programs and the others.

    blood build -o build/hypoland && scripts/clipboard.py
"""
import os
import random
import subprocess
import tempfile
import time

import e2e
from copier import Copier, XCopier, drain
from drag import Pointer
from floating import expect
from wl import Client
from x import X
from x11 import display_of

TEXT = "text/plain;charset=utf-8"


def pipes(s):
    there = f"/proc/{s.server.pid}/fd"
    return sum(os.readlink(f"{there}/{f}").startswith("pipe:") for f in os.listdir(there))


def until(what, get, want, everyone=(), wait=3.0):
    """What X does takes a moment."""
    end = time.time() + wait
    while get() != want and time.time() < end:
        for who in everyone:
            who.turn()
        time.sleep(0.02)
    expect(what, get(), want)


def config(text):
    f = tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False)
    f.write(text)
    f.close()
    return ["--config", f.name]


def test_core(s, path):
    focus = lambda title: s.dispatch(f'hl.dsp.focus({{ window = "title:{title}" }})')
    a, b = Copier(path, "a"), Copier(path, "b")
    both = a, b
    expect("there is nothing at first", (a.mimes("core"), b.mimes("core"), b.mimes("ext")), (None, None, None))
    before = pipes(s)
    focus("a")
    a.copy("core", {TEXT: b"from a", "text/html": b"<b>a</b>"})
    expect("the one with the keyboard is told", a.mimes("core"), [TEXT, "text/html"])
    expect("the other one is not", b.mimes("core"), None)
    expect("but those that watch are", (b.mimes("ext"), b.mimes("wlr")), ([TEXT, "text/html"],) * 2)
    focus("b")
    expect("it is told when it gets the keyboard", b.mimes("core"), [TEXT, "text/html"])
    expect("text comes across", drain(b.ask("core", "copied", TEXT), both), b"from a")
    expect("and something else", drain(b.ask("core", "copied", "text/html"), both), b"<b>a</b>")
    expect("a type that there is not is empty", drain(b.ask("core", "copied", "image/png"), both), b"")
    expect("one that watches can paste", drain(b.ask("wlr", "copied", TEXT), both), b"from a")
    expect("one without the keyboard can not use what it was told earlier", drain(a.ask("core", "copied", TEXT), both), b"")
    big = random.Random(1).randbytes(3 << 20)
    a.log.clear()
    b.copy("core", {"image/png": big})
    a.c.sync()
    expect("the one before is told that it is over", ("source 1", "cancelled") in a.log, True)
    focus("a")
    expect("much of it", drain(a.ask("core", "copied", "image/png"), both) == big, True)
    b.forget(b.sources["core", False])
    expect("a source that is gone", (a.mimes("core"), a.mimes("ext")), (None, None))
    a.copy("ext", {TEXT: b"by a tool"})
    expect("what a tool copies is for all", (a.mimes("core"), b.mimes("wlr")), ([TEXT], [TEXT]))
    expect("and comes across", drain(b.ask("wlr", "copied", TEXT), both), b"by a tool")
    a.copy("ext", None)
    expect("nothing can be copied too", (a.mimes("core"), b.mimes("wlr")), (None, None))
    c = Copier(path, "c")
    c.copy("core", {TEXT: b"from c"})
    focus("a")
    expect("from a third one", a.mimes("core"), [TEXT])
    c.close()
    until("which is gone", lambda: a.mimes("core"), None)
    until("no pipes are left", lambda: pipes(s), before)
    return a, b


def test_primary(s, path, a, b):
    both = a, b
    mouse = Pointer(s, Client(path))
    place = {c["title"]: (c["at"][0] + 50, c["at"][1] + 50) for c in s.json("clients")}
    mouse.to(*place["a"])
    a.copy("primary", {TEXT: b"marked in a"})
    expect("the one under the pointer is told", a.mimes("primary", "marked"), [TEXT])
    expect("the other one is not", b.mimes("primary", "marked"), None)
    expect("those that watch are", (b.mimes("ext", "marked"), b.mimes("wlr", "marked")), ([TEXT], [TEXT]))
    expect("the clipboard stays as it is", b.mimes("ext"), None)
    mouse.to(*place["b"])
    expect("it is told when the pointer gets there", b.mimes("primary", "marked"), [TEXT])
    expect("and can paste", drain(b.ask("primary", "marked", TEXT), both), b"marked in a")
    b.copy("wlr", {TEXT: b"marked by a tool"}, primary=True)
    expect("a tool can mark", drain(b.ask("primary", "marked", TEXT), both), b"marked by a tool")
    b.copy("primary", None)
    expect("nothing can be marked", b.mimes("ext", "marked"), None)
    return mouse, place


def test_programs(s, path, a):
    """wl-copy and wl-paste, and foot with the middle button."""
    env = s.env
    subprocess.run(["wl-copy", "--type", "text/plain", "hello æøå"], env=env, check=True, timeout=5)
    expect("wl-copy is seen", "text/plain" in a.mimes("ext"), True)
    paste = lambda *args: subprocess.run(["wl-paste", "--no-newline", *args], env=env, capture_output=True, timeout=5).stdout
    expect("wl-paste gets it", paste().decode(), "hello æøå")
    big = random.Random(2).randbytes(5 << 20)
    subprocess.run(["wl-copy", "--type", "image/png"], input=big, env=env, check=True, timeout=5)
    expect("and a picture", paste("--type", "image/png") == big, True)
    subprocess.run(["wl-copy", "--primary", "marked"], env=env, check=True, timeout=5)
    expect("marked too", (paste("--primary"), paste("--list-types")), (b"marked", b"image/png\n"))
    subprocess.run(["wl-copy", "--clear"], env=env, check=True, timeout=5)
    expect("cleared", a.mimes("ext"), None)


def test_foot(s, mouse):
    got = s.dir / "typed"
    subprocess.Popen(["foot", "--config=/dev/null", "--title=foot", "sh", "-c", f"head -n 1 > {got}"], env=s.env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    s.wait(lambda: any(c["title"] == "foot" for c in s.json("clients")), "foot")
    time.sleep(0.5)
    subprocess.run(["wl-copy", "--primary", "pasted with the mouse\n"], env=s.env, check=True, timeout=5)
    at = next(c for c in s.json("clients") if c["title"] == "foot")
    mouse.to(at["at"][0] + 60, at["at"][1] + 60)
    time.sleep(0.2)
    mouse.button(0x112, True)
    mouse.button(0x112, False)
    s.wait(lambda: got.exists() and got.read_text(), "foot to get what was pasted")
    expect("foot pastes with the middle button", got.read_text(), "pasted with the mouse\n")


def test_x11(s, path, a, b, mouse):
    focus = lambda title: s.dispatch(f'hl.dsp.focus({{ window = "title:{title}" }})')
    x = X(display_of(s))
    p = XCopier(x, "x", part=60000)
    everyone = a, b, p
    until("an X11 window is there", lambda: any(c["title"] == "x" for c in s.json("clients")), True)

    # from Wayland
    a.copy("ext", {TEXT: "from a æ".encode(), "text/html": b"<b>a</b>", "image/png": b"png"})
    focus("x")
    until("the focus is there", lambda: x.focus(), p.window.id)
    time.sleep(0.2)
    before = pipes(s)
    expect("it sees what there is", p.paste("CLIPBOARD", "TARGETS", everyone), sorted(["TARGETS", "TIMESTAMP", "UTF8_STRING", "image/png", "text/html"]))
    expect("text", p.paste("CLIPBOARD", "UTF8_STRING", everyone), "from a æ".encode())
    expect("something else", p.paste("CLIPBOARD", "text/html", everyone), b"<b>a</b>")
    expect("the time since when", len(p.paste("CLIPBOARD", "TIMESTAMP", everyone)), 4)
    big = random.Random(3).randbytes(3 << 20)
    a.copy("ext", {"image/png": big})
    time.sleep(0.2)
    expect("much", p.paste("CLIPBOARD", "image/png", everyone, 10) == big, True)
    place = lambda title: next((c["at"][0] + 50, c["at"][1] + 50) for c in s.json("clients") if c["title"] == title)
    mouse.to(*place("x"))
    a.copy("ext", {TEXT: b"marked"}, primary=True)
    time.sleep(0.2)
    expect("what is marked while the pointer is on an X11 window is lost, as in Hypoland", p.paste("PRIMARY", "UTF8_STRING", everyone), None)
    mouse.to(*place("a"))
    a.copy("ext", {TEXT: b"marked"}, primary=True)
    time.sleep(0.2)
    expect("what is marked otherwise is not", p.paste("PRIMARY", "UTF8_STRING", everyone), b"marked")
    focus("a")
    time.sleep(0.2)
    expect("nothing without the focus", p.paste("CLIPBOARD", "image/png", everyone), None)
    focus("x")
    time.sleep(0.2)
    a.copy("ext", {"image/png": b"x" * (40 << 20)})
    time.sleep(0.2)
    expect("more than X takes is refused", p.paste("CLIPBOARD", "image/png", everyone, 20), None)
    expect("and the connection lives", p.paste("CLIPBOARD", "TARGETS", everyone) is not False, True)

    # to Wayland
    a.copy("ext", None)
    p.copy("CLIPBOARD", {"UTF8_STRING": b"from x", "TEXT": b"old", "image/png": big, "text/html": b"<i>x</i>"})
    until("those that watch are told", lambda: a.mimes("ext"), [TEXT, "text/plain", "image/png", "text/html"], everyone)
    expect("text from X", drain(a.ask("ext", "copied", TEXT), everyone), b"from x")
    expect("something else from X", drain(a.ask("ext", "copied", "text/html"), everyone), b"<i>x</i>")
    expect("in parts", drain(a.ask("ext", "copied", "image/png"), everyone) == big, True)
    expect("in parts, read slowly", drain(a.ask("ext", "copied", "image/png"), everyone, pause=0.002, piece=40000) == big, True)
    several = [a.ask("ext", "copied", m) for m in ("image/png", TEXT, "image/png", "text/html")]
    got = [drain(f, everyone) for f in several]
    expect("several at once", [g == w for g, w in zip(got, (big, b"from x", big, b"<i>x</i>"))], [True] * 4)
    expect("a type that it does not have", drain(a.ask("ext", "copied", "audio/ogg"), everyone), b"")
    focus("b")
    expect("a window gets it with the keyboard", b.mimes("core"), [TEXT, "text/plain", "image/png", "text/html"])
    expect("and pastes", drain(b.ask("core", "copied", TEXT), everyone), b"from x")
    os.close(b.ask("core", "copied", "image/png"))
    for _ in range(50):
        for who in everyone:
            who.turn()
        time.sleep(0.01)
    expect("one that does not want all of it is no harm", drain(b.ask("core", "copied", TEXT), everyone), b"from x")
    focus("x")
    time.sleep(0.2)
    p.copy("PRIMARY", {"UTF8_STRING": b"marked in x", "text/html": b""})
    until("marked in X", lambda: a.mimes("ext", "marked"), [TEXT, "text/html"], everyone)
    expect("which can be pasted", drain(a.ask("ext", "marked", TEXT), everyone), b"marked in x")
    p.give_up("CLIPBOARD")
    until("it gives it up", lambda: a.mimes("ext"), None, everyone)
    a.copy("ext", {TEXT: b"again"})
    until("a takes it over", lambda: p.owner("CLIPBOARD") not in (0, p.window.id), True, everyone)
    until("all pipes are closed", lambda: pipes(s), before, everyone)

    # Xwayland goes in the middle of it
    p.copy("CLIPBOARD", {"image/png": big})
    until("once more", lambda: a.mimes("ext"), ["image/png"], everyone)
    p.busy = False
    pipe = a.ask("ext", "copied", "image/png")
    time.sleep(0.2)
    x.close()
    subprocess.run(["pkill", "-P", str(s.server.pid), "-x", "Xwayland"])
    expect("the one that waits is not left waiting", drain(pipe, (a, b)), b"")
    expect("the server lives", s.server.poll(), None)
    a.copy("ext", {TEXT: b"after"})
    expect("and the clipboard works", drain(b.ask("ext", "copied", TEXT) if b.mimes("ext") else -1, (a, b)), b"after")


def test_without_marking():
    s = e2e.Session(options=config("hl.config({ misc = { middle_click_paste = false } })\n"))
    try:
        a = Copier(s.run / "wayland-1", "a")
        a.copy("primary", {TEXT: b"no"})
        expect("without middle_click_paste nothing is marked", a.mimes("ext", "marked"), None)
        a.copy("wlr", {TEXT: b"yes"}, primary=True)
        expect("but tools can", a.mimes("ext", "marked"), [TEXT])
    finally:
        s.close()


def main():
    s = e2e.Session(options=config("hl.config({ input = { follow_mouse = 2 } })\n"))
    path = s.run / "wayland-1"
    try:
        a, b = test_core(s, path)
        mouse, place = test_primary(s, path, a, b)
        test_programs(s, path, a)
        test_foot(s, mouse)
        test_x11(s, path, a, b, mouse)
    finally:
        s.close()
    test_without_marking()
    print("clipboard: ok")


if __name__ == "__main__":
    main()
