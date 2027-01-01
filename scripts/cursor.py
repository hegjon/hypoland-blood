#!/usr/bin/env python3
"""The cursor on build/hypoland: themes, shapes, a client's own picture, and hiding it. It is looked at through
screenshots that ask for it, drawn by the GPU and by the CPU.

    blood build -o build/hypoland && scripts/cursor.py
"""
import os
import pathlib
import struct
import subprocess
import tempfile
import time

import e2e
from wl import LEFT, TOP, Client, Layer, Refused

W, H = e2e.W, e2e.H
RED, GREEN, BLUE, WHITE = 0xFFFF0000, 0xFF00FF00, 0xFF0000FF, 0xFFFFFFFF
# premultiplied: half of a blue
HALF = 0x80000080
TEXT, POINTER, WAIT, GRAB = 9, 4, 6, 16


def xcursor(*images):
    """A file with images of (size, hot x, hot y, delay, color), each a square."""
    head = struct.pack("<4sIII", b"Xcur", 16, 0x10000, len(images))
    at, table, chunks = 16 + 12 * len(images), b"", b""
    for size, x, y, delay, color in images:
        table += struct.pack("<III", 0xFFFD0002, size, at + len(chunks))
        chunks += struct.pack("<9I", 36, 0xFFFD0002, size, 1, size, size, x, y, delay) + struct.pack("<I", color) * size * size
    return head + table + chunks


def themes(base):
    files = {
        "test/index.theme": b"[Icon Theme]\nName=Test\nInherits=zparent\n",
        # the size that is not asked for comes first
        "test/cursors/left_ptr": xcursor((48, 0, 0, 0, WHITE), (24, 3, 2, 0, RED)),
        "test/cursors/xterm": xcursor((24, 12, 12, 0, GREEN)),
        "test/cursors/wait": xcursor((24, 0, 0, 200, RED), (24, 0, 0, 200, BLUE)),
        "zparent/cursors/hand2": xcursor((24, 0, 0, 0, BLUE)),
        "zparent/cursors/left_ptr": xcursor((24, 0, 0, 0, GREEN)),
        "other/cursors/arrow": xcursor((32, 0, 0, 0, HALF)),
        "broken/cursors/left_ptr": xcursor((24, 0, 0, 0, RED))[:-1],
    }
    for name, data in files.items():
        path = pathlib.Path(base, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def shot(s, cursor=True):
    path = s.dir / "cursor.ppm"
    subprocess.run(["grim", *(["-c"] if cursor else []), "-t", "ppm", path], env=s.env, check=True, timeout=5)
    return path.read_bytes().split(b"\n", 3)[3]


def box(s, color, px=None):
    """Where on the screen that color is, as x, y, w and h, if it fills all of that."""
    px, want = px or shot(s), bytes.fromhex(color)
    found = [(i % W, i // W) for i in range(W * H) if px[i * 3:i * 3 + 3] == want] if want in px else []
    if not found:
        return None
    xs, ys = [x for x, _ in found], [y for _, y in found]
    got = min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
    assert got[2] * got[3] == len(found), f"{color} does not fill {got}"
    return got


def move(s, x, y):
    s.dispatch(f"hl.dsp.cursor.move({{ x = {x}, y = {y} }})")


def expect(what, got, wanted):
    assert got == wanted, f"{what}: {got}, not {wanted}"
    print("ok", what)


def refused(s, shape):
    c = Client(s.run / "wayland-1")
    try:
        device = c.call(c.bind("wp_cursor_shape_manager_v1"), "get_pointer", c.call(c.bind("wl_seat"), "get_pointer"))
        c.call(device, "set_shape", 0, shape)
        c.sync()
    except Refused as e:
        return e.code, e.message
    finally:
        c.close()


def test(options):
    s = e2e.Session(options=options)
    try:
        move(s, 600, 300)
        expect("the arrow of the theme, in the size of the environment", box(s, "ff0000"), (597, 298, 24, 24))
        plain = shot(s, cursor=False)
        expect("only in screenshots that ask for it", b"\xff\x00\x00" in plain, False)
        move(s, 1, 1)
        expect("cut off at a corner", box(s, "ff0000"), (0, 0, 22, 23))
        move(s, W - 1, H - 1)
        expect("and at the other one", box(s, "ff0000"), (W - 4, H - 3, 4, 3))

        c = Client(s.run / "wayland-1")
        seat = c.bind("wl_seat")
        pointer = c.call(seat, "get_pointer")
        # nothing has the pointer without a device for it
        c.call(c.bind("zwlr_virtual_pointer_manager_v1"), "create_virtual_pointer", 0)
        shapes = c.bind("wp_cursor_shape_manager_v1")
        device = c.call(shapes, "get_pointer", pointer)
        Layer(c, "under", 2, 0xFF101010, anchor=TOP | LEFT, size=(400, 400))
        c.sync()
        c.sync()
        move(s, 200, 200)
        c.sync()
        entered = c.last(pointer, "enter")
        assert entered, "the pointer did not enter the layer"
        serial = entered[0]

        def shape(n):
            c.call(device, "set_shape", serial, n)
            c.sync()

        shape(TEXT)
        expect("a shape by its older name", box(s, "00ff00"), (188, 188, 24, 24))
        shape(POINTER)
        expect("a shape of the theme it falls back to", box(s, "0000ff"), (200, 200, 24, 24))
        shape(GRAB)
        expect("the arrow for a shape that no theme has", box(s, "ff0000"), (197, 198, 24, 24))
        shape(WAIT)
        seen, end = [], time.time() + 1.5
        while time.time() < end:
            px = shot(s)
            now = "red" if box(s, "ff0000", px) else "blue" if box(s, "0000ff", px) else "nothing"
            if seen[-1:] != [now]:
                seen.append(now)
        assert len(seen) >= 4 and set(seen) == {"red", "blue"}, seen
        print("ok an animated one goes round")

        surface = c.call(next(i for i, t in c.objects.items() if t == "wl_compositor"), "create_surface")
        c.call(surface, "attach", c.buffer(10, 20, 0xFFFFFF00), 0, 0)
        c.call(surface, "commit")
        c.call(pointer, "set_cursor", serial, surface, 5, 6)
        c.sync()
        expect("a client's own picture", box(s, "ffff00"), (195, 194, 10, 20))
        c.call(surface, "attach", c.buffer(8, 8, 0xFF00FFFF), 0, 0)
        c.call(surface, "damage_buffer", 0, 0, 8, 8)
        c.call(surface, "commit")
        c.sync()
        expect("and a new one", (box(s, "00ffff"), box(s, "ffff00")), ((195, 194, 8, 8), None))
        c.call(pointer, "set_cursor", serial, 0, 0, 0)
        c.sync()
        expect("and none", shot(s), shot(s, cursor=False))
        move(s, 800, 500)
        expect("ours again outside of it", box(s, "ff0000"), (797, 498, 24, 24))
        c.close()

        expect("shape 0 is refused", refused(s, 0), (1, "The shape is invalid"))
        expect("and one too many", refused(s, 37), (1, "The shape is invalid"))
        expect("the last one is not", refused(s, 36), None)

        expect("setcursor takes a size", s.ctl("setcursor", "test", "48"), "ok")
        expect("which is used", box(s, "ffffff"), (800, 500, 48, 48))
        s.ctl("setcursor", "other", "24")
        expect("another theme, which has no left_ptr, mixed in where it is not opaque", box(s, "080888"), (800, 500, 32, 32))
        s.ctl("setcursor", "broken", "24")
        broken = shot(s)
        s.ctl("setcursor", "nothing", "24")
        none = shot(s)
        expect("the built-in arrow without a theme that works", none == broken and none != shot(s, cursor=False), True)
        expect("wrong sizes", (s.ctl("setcursor", "test", "big"), s.ctl("setcursor", "test", "0")), ("size not int", "size not positive"))
        s.ctl("setcursor", "test", "24")

        s.ctl("eval", "hl.config({ cursor = { invisible = true } })")
        expect("invisible", box(s, "ff0000"), None)
        s.ctl("eval", "hl.config({ cursor = { invisible = false, inactive_timeout = 0.5 } })")
        s.wait(lambda: box(s, "ff0000") is None, "the cursor to hide")
        # as in the C++, that is not a movement
        move(s, 820, 500)
        expect("hidden after a while without a movement", box(s, "ff0000"), None)
        s.ctl("eval", "hl.config({ cursor = { inactive_timeout = 0 } })")
        expect("and back without a limit", box(s, "ff0000"), (817, 498, 24, 24))
        assert s.server.poll() is None
        assert "errno" not in (s.dir / "log").read_text()
    finally:
        s.close()


def main():
    with tempfile.TemporaryDirectory(prefix="hl-icons-") as base:
        themes(base)
        os.environ |= {"XCURSOR_PATH": f"{base}/none:{base}", "XCURSOR_THEME": "test", "XCURSOR_SIZE": "20"}
        for options in ([], ["--software"]):
            print("==", *options or ["with the GPU"])
            test(options)


if __name__ == "__main__":
    main()
