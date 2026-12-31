#!/usr/bin/env python3
"""Bars, wallpapers and launchers on build/hypoland: layers by hand, and those of slurp and quickshell if
they are here. The keyboard part runs in a window of the compositor of nested.py.

    blood build -o build/hypoland && scripts/layers.py
"""
import shutil
import subprocess
import time

import e2e
import nested
from wl import BOTTOM, LEFT, RIGHT, TOP, Client, Layer, Refused

W, H = e2e.W, e2e.H
WIDE = LEFT | RIGHT
NONE, EXCLUSIVE, ON_DEMAND = 0, 1, 2

PANEL = """import Quickshell
import QtQuick
ShellRoot {
    PanelWindow {
        anchors { top: true; left: true; right: true }
        implicitHeight: 32
        color: "#336699"
        Text { anchors.centerIn: parent; text: "a bar"; color: "white" }
    }
}
"""


def layers(s):
    """Namespace -> (level, x, y, w, h), in the order they are drawn in."""
    levels = next(iter(s.json("layers").values()))["levels"]
    return {l["namespace"]: (int(n), l["x"], l["y"], l["w"], l["h"]) for n in sorted(levels) for l in levels[n]}


def reserved(s):
    return s.json("monitors")[0]["reserved"]


def refused(s, what, code, start):
    c = Client(s.run / "wayland-1")
    try:
        start(c)
        c.sync()
    except Refused as e:
        assert e.code == code & 0xFFFFFFFF, f"{what}: {e}"
        return
    finally:
        c.close()
    raise AssertionError(f"{what} is let through")


def places(s):
    c = Client(s.run / "wayland-1")
    s.foot("one", "aa0000")
    assert s.windows()["one"] == (21, 21, W - 42, H - 42)

    wall = Layer(c, "wall", 0, 0xFF224466, anchor=TOP | BOTTOM | WIDE, exclusive_zone=-1)
    bar = Layer(c, "bar", 2, 0xFF00AA00, anchor=TOP | WIDE, size=(0, 30), exclusive_zone=30)
    c.sync()
    c.sync()
    assert layers(s) == {"wall": (0, 0, 0, W, H), "bar": (2, 0, 0, W, 30)}, layers(s)
    assert wall.size == (W, H) and bar.size == (W, 30)
    assert reserved(s) == [0, 30, 0, 0], reserved(s)
    s.wait(lambda: s.windows()["one"] == (21, 51, W - 42, H - 72), "the window to make room")
    print("ok a bar reserves space, a wallpaper goes below it")

    def drawn():
        px = s.shot()
        return [e2e.pixel(px, *at) for at in ((600, 10), (5, 300), (600, H - 60))]

    s.wait(lambda: drawn() == ["00aa00", "224466", "aa0000"], "all three to be drawn")
    print("ok they are drawn, and the wallpaper instead of the background")

    menu = Layer(c, "menu", 3, 0xFFFFFF00, size=(200, 100))
    c.sync()
    c.sync()
    # in the middle of what the bar leaves
    assert layers(s)["menu"] == (3, 540, 325, 200, 100), layers(s)
    s.wait(lambda: e2e.pixel(s.shot(), 640, 370) == "ffff00", "the menu")
    menu.set(layer=0)
    c.sync()
    assert list(layers(s)) == ["wall", "menu", "bar"]
    s.wait(lambda: e2e.pixel(s.shot(), 640, 370) == "aa0000", "the window to be on top")
    menu.set(layer=1, anchor=BOTTOM | LEFT, margin=(1, 2, 3, 4), exclusive_zone=40, exclusive_edge=LEFT)
    c.sync()
    assert layers(s)["menu"] == (1, 4, H - 103, 200, 100) and reserved(s) == [44, 30, 0, 0], (layers(s), reserved(s))
    print("ok a layer changes its level, corner, margins and edge")

    menu.destroy()
    bar.destroy()
    c.sync()
    assert list(layers(s)) == ["wall"] and reserved(s) == [0, 0, 0, 0]
    assert s.windows()["one"] == (21, 21, W - 42, H - 42)
    c.close()
    s.wait(lambda: layers(s) == {}, "the last one to go with its client")
    s.wait(lambda: e2e.pixel(s.shot(), 5, 300) == "111111", "the background to come back")
    print("ok they give the space back")

    def bare(c, *calls, surface_first=None):
        compositor, shell = c.bind("wl_compositor"), c.bind("zwlr_layer_shell_v1")
        surface = c.call(compositor, "create_surface")
        layer = c.call(shell, "get_layer_surface", surface, None, 2, "bad")
        for name, *values in calls:
            c.call(surface if name in ("commit", "attach") else layer, name, *values)
        return surface, layer

    refused(s, "no size without both sides", -1, lambda c: bare(c, ("commit",)))
    refused(s, "an anchor of 16", 2, lambda c: bare(c, ("set_anchor", 16)))
    refused(s, "a keyboard mode of 3", 3, lambda c: bare(c, ("set_keyboard_interactivity", 3)))
    refused(s, "an edge that is not anchored", 4, lambda c: bare(c, ("set_anchor", TOP), ("set_exclusive_edge", LEFT)))
    refused(s, "a serial that was not sent", 0, lambda c: bare(c, ("ack_configure", 12345678)))

    def early(c):
        surface, _ = bare(c, ("set_size", 10, 10))
        c.call(surface, "attach", c.buffer(10, 10, 0xFFFFFFFF), 0, 0)
        c.call(surface, "commit")

    refused(s, "a buffer before the first configure", -1, early)

    def twice(c):
        surface, _ = bare(c)
        c.call(next(i for i, t in c.objects.items() if t == "zwlr_layer_shell_v1"), "get_layer_surface", surface, None, 2, "again")

    refused(s, "two roles for a surface", -1, twice)
    print("ok what is not allowed ends the client")


def popups(s):
    c = Client(s.run / "wayland-1")
    bar = Layer(c, "bar", 2, 0xFF00AA00, anchor=BOTTOM | WIDE, size=(0, 30), exclusive_zone=30)
    c.sync()
    c.sync()
    shell = c.bind("xdg_wm_base")
    rules = c.call(shell, "create_positioner")
    c.call(rules, "set_size", 120, 80)
    c.call(rules, "set_anchor_rect", W - 60, 0, 40, 30)
    c.call(rules, "set_anchor", 2)
    c.call(rules, "set_gravity", 2)
    c.call(rules, "set_constraint_adjustment", 1 | 8)  # slide_x, flip_y
    surface = c.call(next(i for i, t in c.objects.items() if t == "wl_compositor"), "create_surface")
    xdg = c.call(shell, "get_xdg_surface", surface)
    popup = c.call(xdg, "get_popup", None, rules)
    c.call(bar.id, "get_popup", popup)
    c.call(surface, "commit")
    c.sync()
    # below there is no room, so it is above; on the right it slides in, and 4 pixels are left free
    assert c.last(popup, "configure") == [W - 124, -80, 120, 80], c.last(popup, "configure")
    c.call(xdg, "ack_configure", c.last(xdg, "configure")[0])
    c.call(surface, "attach", c.buffer(120, 80, 0xFFFF00FF), 0, 0)
    c.call(surface, "commit")
    c.sync()
    s.wait(lambda: e2e.pixel(s.shot(), W - 60, H - 70) == "ff00ff", "the popup above the bar")
    print("ok a popup of a bar stays on the screen")
    c.call(popup, "destroy")
    c.call(xdg, "destroy")
    bar.destroy()
    c.sync()
    s.wait(lambda: e2e.pixel(s.shot(), W - 60, H - 70) != "ff00ff", "the popup to go")
    c.close()


def programs(s):
    if shutil.which("quickshell"):
        path = s.dir / "shell.qml"
        path.write_text(PANEL)
        out = open(s.dir / "quickshell", "w")
        bar = subprocess.Popen(["quickshell", "-p", path], env=s.env | {"QT_QPA_PLATFORM": "wayland"}, stdout=out, stderr=out)
        s.clients.append(bar)
        s.wait(lambda: layers(s), "the panel of quickshell")
        assert list(layers(s).values()) == [(2, 0, 0, W, 32)] and reserved(s) == [0, 32, 0, 0], (layers(s), reserved(s))
        s.wait(lambda: e2e.pixel(s.shot(), 10, 10) == "336699", "the panel to be drawn")
        px = s.shot()
        text = {e2e.pixel(px, x, y) for x in range(W // 2 - 20, W // 2 + 20) for y in range(5, 27)}
        assert len(text) > 5, "no text in it"
        bar.kill()
        bar.wait()
        s.clients.remove(bar)
        s.wait(lambda: reserved(s) == [0, 0, 0, 0], "the space back")
        print("ok a panel of quickshell")
    if shutil.which("slurp"):
        slurp = subprocess.Popen(["slurp"], env=s.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        s.clients.append(slurp)
        s.wait(lambda: "selection" in layers(s), "slurp")
        assert layers(s)["selection"] == (3, 0, 0, W, H), layers(s)
        slurp.kill()
        slurp.wait()
        s.clients.remove(slurp)
        s.wait(lambda: layers(s) == {}, "slurp to go")
        print("ok slurp covers the screen")


def keyboard():
    """Which client the keyboard and the pointer of the compositor outside end up with."""
    s = nested.Session(800, 600)
    host = s.host
    try:
        s.foot("one", "aa0000", "stty raw -echo; exec cat > typed")
        typed = lambda: (s.dir / "typed").read_text()
        host.event("wl_keyboard", "enter", host.next_serial(), host.window["surface"], b"")
        host.enter(400, 300)
        host.type("h")
        s.wait(lambda: typed() == "h", "foot to get a key")

        c = Client(s.run / "wayland-1")
        seat = c.bind("wl_seat", 5)
        keys, pointer = c.call(seat, "get_keyboard"), c.call(seat, "get_pointer")

        def turn():
            c.pump()
            return True

        def until(ready, what):
            s.wait(lambda: turn() and ready(), what)

        def settle():
            end = time.time() + 0.3
            while time.time() < end:
                host.pump()
                c.pump()

        def open_layer(name, level, **state):
            layer = Layer(c, name, level, 0xFF00AA00, **state)
            until(lambda: name in layers(s), name)
            settle()
            return layer

        has_keys = lambda: next((n == "enter" for o, n, _ in reversed(c.events) if o == keys and n in ("enter", "leave")), False)
        pressed = lambda: [a[2] for o, n, a in c.events if (o, n) == (keys, "key") and a[3] == 1]

        bar = open_layer("bar", 2, anchor=TOP | WIDE, size=(0, 30), exclusive_zone=30)
        assert not has_keys() and s.active() == "one"
        host.move(400, 10)
        until(lambda: c.last(pointer, "enter"), "the pointer on the bar")
        assert c.last(pointer, "enter")[1:] == [bar.surface, 400.0, 10.0], c.last(pointer, "enter")
        settle()
        assert not has_keys()
        host.type("e")
        s.wait(lambda: typed() == "he", "foot to keep the keyboard")
        print("ok a bar gets the pointer, but no keys")

        menu = open_layer("menu", 3, size=(200, 100), keyboard_interactivity=EXCLUSIVE)
        until(has_keys, "the menu to get the keyboard")
        host.type("l")
        until(lambda: pressed() == [nested.KEYS["l"]], "the key")
        assert typed() == "he"
        host.move(100, 500)
        host.move(110, 500)
        settle()
        assert has_keys(), "the pointer took the keyboard from the menu"
        s.ctl("dispatch", 'hl.dsp.focus({ direction = "left" })')
        settle()
        assert has_keys(), "a dispatcher took the keyboard from the menu"
        menu.destroy()
        settle()
        assert not has_keys()
        host.type("o")
        s.wait(lambda: typed() == "heo", "foot to have the keyboard again")
        print("ok a launcher has the keyboard until it is gone")

        menu = open_layer("search", 2, anchor=BOTTOM | LEFT, size=(200, 100), keyboard_interactivity=ON_DEMAND)
        until(has_keys, "it to start with the keyboard")
        host.move(500, 200)
        host.move(510, 200)
        until(lambda: not has_keys(), "the window under the pointer to get it")
        host.move(50, 550)
        host.move(51, 550)
        until(has_keys, "the layer under the pointer to get it")
        c.close()
        s.wait(lambda: layers(s) == {}, "the layers to go")
        host.type("x")
        s.wait(lambda: typed() == "heox", "foot to have it after the client is gone")
        print("ok one that takes the keyboard on demand")
    finally:
        s.server.terminate()
        s.end()


def main():
    s = e2e.Session()
    try:
        places(s)
        popups(s)
        programs(s)
    finally:
        s.close()
    keyboard()


if __name__ == "__main__":
    main()
