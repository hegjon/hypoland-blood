#!/usr/bin/env python3
"""Runs build/hypoland in a window of a compositor that is only here for the test: it checks what it
is told more strictly than a real one, and its pointer and keyboard do what the test says. foot runs
inside and writes down what it gets.

    blood build -o build/hypoland && scripts/nested.py [--keep DIR]
"""
import json
import mmap
import os
import pathlib
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

import wl

ROOT = pathlib.Path(__file__).resolve().parent.parent
SEARCH = [pathlib.Path("/usr/share/wayland"), pathlib.Path("/usr/share/wayland-protocols")]
GLOBALS = [("wl_compositor", 6), ("wl_shm", 1), ("wl_seat", 9), ("xdg_wm_base", 6), ("wp_cursor_shape_manager_v1", 1)]
KEYS = {"h": 35, "e": 18, "l": 38, "o": 24, "x": 45, "\n": 28, "shift": 42}
LEFT = 272


def protocols():
    found = {}
    for name in ("wayland", "xdg-shell", "cursor-shape-v1"):
        path = next(p for base in SEARCH for p in sorted(base.rglob(name + ".xml")))
        for node in ET.parse(path).getroot().findall("interface"):
            read = lambda tag: [
                (m.get("name"), [(a.get("type"), a.get("interface")) for a in m.findall("arg")]) for m in node.findall(tag)
            ]
            found[node.get("name")] = read("request"), read("event")
    return found


class Host:
    """One client, one seat, no picture."""

    def __init__(self, path):
        self.interfaces = protocols()
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(path))
        self.listener.listen(1)
        self.sock = None
        self.objects, self.highest = {1: "wl_display"}, 1
        self.data, self.fds = b"", []
        self.pools, self.buffers, self.busy = {}, {}, set()
        self.attached, self.callbacks = {}, []
        self.size, self.serial, self.sent, self.acked = (0, 0), 0, [], None
        self.window, self.image, self.commits = {}, None, 0
        self.hold_frames = False
        self.cursor = None

    def id_of(self, interface):
        return next(i for i, t in self.objects.items() if t == interface)

    def event(self, obj, name, *values, fds=()):
        """Sends an event of an object, or of the only one of an interface."""
        if isinstance(obj, str):
            obj = self.id_of(obj)
        events = self.interfaces[self.objects[obj]][1]
        op = next(i for i, e in enumerate(events) if e[0] == name)
        body, values = b"", list(values)
        for kind, _ in events[op][1]:
            if kind == "fd":
                continue
            v = values.pop(0)
            if kind == "string":
                v = v.encode() + b"\0"
            if kind in ("string", "array"):
                body += struct.pack("<I", len(v)) + v.ljust((len(v) + 3) // 4 * 4, b"\0")
            else:
                body += struct.pack("<I", (round(v * 256) if kind == "fixed" else v) & 0xFFFFFFFF)
        data = struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body
        socket.send_fds(self.sock, [data], list(fds)) if fds else self.sock.sendall(data)

    def next_serial(self):
        self.serial += 1
        return self.serial

    def pump(self, wait=0.02):
        if not self.sock:
            if select.select([self.listener], [], [], wait)[0]:
                self.sock = self.listener.accept()[0]
            return
        if not select.select([self.sock], [], [], wait)[0]:
            return
        data, fds, _, _ = socket.recv_fds(self.sock, 65536, 28)
        self.data += data
        self.fds += fds
        while len(self.data) >= 8:
            obj, word = struct.unpack_from("<II", self.data)
            if len(self.data) < word >> 16:
                return
            body, self.data = self.data[8:word >> 16], self.data[word >> 16:]
            self.request(obj, word & 0xFFFF, body)

    def request(self, obj, op, body):
        interface = self.objects[obj]
        name, signature = self.interfaces[interface][0][op]
        at, args = 0, []
        for kind, target in signature:
            if kind == "fd":
                args.append(self.fds.pop(0))
                continue
            v, = struct.unpack_from("<I", body, at)
            at += 4
            if kind == "string" or (kind == "new_id" and not target):
                text = body[at:at + v - 1].decode()
                at += (v + 3) // 4 * 4
                if kind == "new_id":
                    version, v = struct.unpack_from("<II", body, at)
                    at += 8
                    self.add(v, text)
                    v = text, version, v
                else:
                    v = text
            elif kind == "new_id":
                self.add(v, target)
            elif kind == "int":
                v = v - (1 << 32) if v >> 31 else v
            args.append(v)
        assert at == len(body), f"{interface}.{name}: {len(body) - at} bytes too many"
        handler = getattr(self, f"{interface}_{name}", None)
        if handler:
            handler(obj, *args)
        if name in ("destroy", "release"):
            self.remove(obj)

    def add(self, new, interface):
        # as libwayland: ids are used again or follow each other
        assert new not in self.objects and new <= self.highest + 1, f"id {new} for {interface}, after {self.highest}"
        self.highest = max(self.highest, new)
        self.objects[new] = interface

    def remove(self, obj):
        del self.objects[obj]
        self.event(1, "delete_id", obj)

    def wl_display_sync(self, _, callback):
        self.event(callback, "done", 0)
        self.remove(callback)

    def wl_display_get_registry(self, _, registry):
        for i, (interface, version) in enumerate(GLOBALS):
            self.event(registry, "global", i + 1, interface, version)

    def wl_registry_bind(self, _, name, new):
        interface, version, obj = new
        assert GLOBALS[name - 1][0] == interface and version <= GLOBALS[name - 1][1]
        if interface == "wl_seat":
            self.event(obj, "capabilities", 3)

    def wl_seat_get_keyboard(self, _, keyboard):
        text = subprocess.run(["xkbcli", "compile-keymap", "--layout", "us"], capture_output=True, check=True).stdout + b"\0"
        fd = os.memfd_create("keymap")
        os.write(fd, text)
        self.event(keyboard, "keymap", 1, len(text), fds=[fd])
        os.close(fd)
        self.event(keyboard, "repeat_info", 25, 600)

    def wl_shm_create_pool(self, _, pool, fd, size):
        assert os.fstat(fd).st_size >= size, "the pool is larger than its file"
        self.pools[pool] = mmap.mmap(fd, size, prot=mmap.PROT_READ)
        os.close(fd)

    def wl_shm_pool_create_buffer(self, pool, buffer, offset, w, h, stride, fmt):
        assert fmt in (0, 1) and offset + stride * h <= len(self.pools[pool])
        self.buffers[buffer] = self.pools[pool], offset, w, h, stride

    def wl_buffer_destroy(self, buffer):
        assert buffer not in self.busy, "a buffer in use is destroyed"
        # Hypoland releases some twice, and the second time can cross this
        self.event(buffer, "release")

    def xdg_surface_get_toplevel(self, _, toplevel):
        self.window["toplevel"] = toplevel

    def xdg_toplevel_set_title(self, _, title):
        self.window["title"] = title

    def xdg_toplevel_set_app_id(self, _, app_id):
        self.window["app_id"] = app_id

    def xdg_surface_ack_configure(self, _, serial):
        assert serial in self.sent, "a serial that was not sent"
        self.sent = [s for s in self.sent if s > serial]
        self.acked = serial

    def xdg_wm_base_get_xdg_surface(self, _, new, surface):
        self.window["surface"] = surface

    def wl_surface_attach(self, surface, buffer, x, y):
        assert (x, y) == (0, 0) and (buffer == 0 or buffer in self.buffers)
        assert buffer not in self.busy, "a buffer in use is attached again"
        self.attached[surface] = buffer

    def wl_surface_frame(self, surface, callback):
        self.callbacks.append(callback)

    def wl_surface_commit(self, surface):
        buffer = self.attached.pop(surface, None)
        if surface != self.window.get("surface"):
            if buffer:
                self.busy.add(buffer)
                self.release(buffer)
            return
        self.commits += 1
        if buffer:
            assert self.acked is not None, "a buffer before the first configure"
            memory, offset, w, h, stride = self.buffers[buffer]
            self.image = w, h, memory[offset:offset + stride * h]
            self.busy.add(buffer)
            for old in self.busy - {buffer}:
                self.release(old)
        elif self.acked is None:
            self.configure(*self.size)
        if not self.hold_frames:
            self.send_frames()

    def release(self, buffer):
        self.busy.discard(buffer)
        self.event(buffer, "release")

    def send_frames(self):
        for c in self.callbacks:
            self.event(c, "done", now())
            self.remove(c)
        self.callbacks = []

    def configure(self, w, h):
        self.size = w, h
        self.sent.append(self.next_serial())
        self.event("xdg_toplevel", "configure", w, h, b"")
        self.event("xdg_surface", "configure", self.serial)

    def wl_pointer_set_cursor(self, _, serial, surface, x, y):
        self.cursor = "surface" if surface else "hidden"

    def wp_cursor_shape_device_v1_set_shape(self, _, serial, shape):
        self.cursor = shape

    def pixel(self, x, y):
        w, _, px = self.image
        return px[(y * w + x) * 4:][:3][::-1].hex()

    # what a user does

    def enter(self, x, y):
        self.event("wl_pointer", "enter", self.next_serial(), self.window["surface"], x, y)
        self.event("wl_pointer", "frame")

    def move(self, x, y):
        self.event("wl_pointer", "motion", now(), x, y)
        self.event("wl_pointer", "frame")

    def button(self, down):
        self.event("wl_pointer", "button", self.next_serial(), now(), LEFT, down)
        self.event("wl_pointer", "frame")

    def wheel(self, clicks):
        self.event("wl_pointer", "axis_source", 0)
        self.event("wl_pointer", "axis_value120", 0, clicks * 120)
        self.event("wl_pointer", "axis", now(), 0, clicks * 15)
        self.event("wl_pointer", "frame")

    def key(self, name, down):
        self.event("wl_keyboard", "key", self.next_serial(), now(), KEYS[name], down)

    def modifiers(self, depressed):
        self.event("wl_keyboard", "modifiers", self.next_serial(), depressed, 0, 0, 0)

    def type(self, text):
        for c in text:
            if c.isupper():
                self.key("shift", 1)
                self.modifiers(1)
            self.key(c.lower(), 1)
            self.key(c.lower(), 0)
            if c.isupper():
                self.key("shift", 0)
                self.modifiers(0)


def now():
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


class Session:
    def __init__(self, w, h, keep=None):
        self.dir = pathlib.Path(keep or tempfile.mkdtemp(prefix="hl-"))
        self.run = self.dir / "run"
        self.run.mkdir(mode=0o700, parents=True)
        self.host = Host(self.run / "outside")
        self.host.size = w, h
        self.env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        self.env.update(XDG_RUNTIME_DIR=str(self.run), WAYLAND_DISPLAY="outside")
        self.log = open(self.dir / "log", "w")
        self.server = subprocess.Popen([ROOT / "build/hypoland"], env=self.env, stdout=self.log, stderr=self.log)
        self.clients = []
        self.wait(lambda: self.host.image, "the window")
        self.env.update(WAYLAND_DISPLAY="wayland-1", HYPRLAND_INSTANCE_SIGNATURE=next(self.run.glob("hypr/*")).name)

    def wait(self, ready, what, seconds=5):
        end = time.time() + seconds
        while time.time() < end:
            self.host.pump()
            if self.server.poll() is not None:
                sys.exit(f"hypoland ended with {self.server.returncode}, waiting for {what}:\n{(self.dir / 'log').read_text()}")
            if got := ready():
                return got
        sys.exit(f"timed out waiting for {what}\n{(self.dir / 'log').read_text()}")

    def pass_time(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.host.pump()

    def ctl(self, *args):
        return subprocess.run(["hyprctl", *args], env=self.env, capture_output=True, text=True, timeout=5).stdout.strip()

    def json(self, what):
        return json.loads(self.ctl("-j", what))

    def foot(self, title, color, script):
        n = len(self.json("clients"))
        command = ["foot", "--config=/dev/null", f"--title={title}", f"--override=colors-dark.background={color}", "sh", "-c", script]
        out = open(self.dir / f"foot-{title}", "w")
        self.clients.append(subprocess.Popen(command, env=self.env, cwd=self.dir, stdout=out, stderr=out))
        self.wait(lambda: len(self.json("clients")) == n + 1, f"foot {title}")

    def place(self, title):
        return next((*c["at"], *c["size"]) for c in self.json("clients") if c["title"] == title)

    def active(self):
        return self.json("activewindow").get("title")

    def end(self):
        for c in self.clients:
            c.kill()
            c.wait()
        shutil.rmtree(self.dir)


def main():
    keep = sys.argv[2] if sys.argv[1:2] == ["--keep"] else None
    s = Session(800, 600, keep)
    host = s.host
    read = lambda name: (s.dir / name).read_text() if (s.dir / name).exists() else ""

    assert host.window["title"] == "aquamarine - WL-1" and host.window["app_id"] == "aquamarine", host.window
    m = s.json("monitors")[0]
    assert (m["name"], m["width"], m["height"]) == ("WL-1", 800, 600) and host.image[:2] == (800, 600)
    print("ok a window of the size the compositor outside wants")

    s.foot("one", "aa0000", "IFS= read -r line; printf %s \"$line\" > typed; stty raw -echo; exec cat > held")
    x, y, w, h = s.place("one")
    s.wait(lambda: host.pixel(x + w - 20, y + h - 20) == "aa0000", "foot in the window")
    assert host.pixel(5, 5) == "111111"
    print("ok foot is drawn in it")

    host.event("wl_keyboard", "enter", host.next_serial(), host.window["surface"], b"")
    host.modifiers(0)
    host.type("Hello\n")
    s.wait(lambda: read("typed") == "Hello", "foot to get what was typed")
    print("ok typing, with shift")

    # a key that is down when the keyboard goes elsewhere must not repeat for ever
    s.pass_time(0.3)
    host.key("x", 1)
    s.wait(lambda: read("held").count("x") > 3, "the key to repeat")
    host.event("wl_keyboard", "leave", host.next_serial(), host.window["surface"])
    s.pass_time(0.3)
    n = len(read("held"))
    s.pass_time(0.4)
    assert len(read("held")) == n, "the key still repeats"
    print("ok a held key repeats, and goes up when the keyboard leaves")

    s.foot("two", "00aa00", "stty raw -echo; printf '\\033[?1003h\\033[?1006h'; exec cat > mouse")
    assert s.active() == "two"
    x, y, w, h = s.place("one")
    host.enter(x + 100, y + 100)
    s.pass_time(0.1)
    assert s.active() == "two", "the pointer arriving took the focus"
    for i in range(5):
        host.move(x + 100 + i, y + 100)
    s.wait(lambda: s.active() == "one", "the focus to follow the pointer")
    s.wait(lambda: host.cursor == 9, "the shape that foot asks for")
    host.move(5, 5)
    s.wait(lambda: host.cursor == 1, "the plain cursor in the gap")

    # one that draws its own
    c = wl.Client(s.run / "wayland-1")
    pointer = c.call(c.bind("wl_seat"), "get_pointer")
    wl.Layer(c, "drawn", 2, 0xFF101010, anchor=wl.TOP | wl.LEFT, size=(60, 60))
    c.sync()
    c.sync()
    host.move(30, 30)
    s.pass_time(0.1)
    c.sync()
    serial = c.last(pointer, "enter")[0]
    picture = c.call(next(i for i, t in c.objects.items() if t == "wl_compositor"), "create_surface")
    c.call(picture, "attach", c.buffer(10, 20, 0xFFFFFF00), 0, 0)
    c.call(picture, "commit")
    c.call(pointer, "set_cursor", serial, picture, 5, 6)
    c.sync()
    s.wait(lambda: host.cursor == "surface", "a client's own cursor")
    c.call(pointer, "set_cursor", serial, 0, 0, 0)
    c.sync()
    s.wait(lambda: host.cursor == "hidden", "no cursor")
    c.close()
    s.wait(lambda: host.cursor == 9, "that of foot below, after the client is gone")
    print("ok the focus follows the pointer, and the cursor is that of what is below")

    # foot tells about motion from one cell to another
    x, y, w, h = s.place("two")
    for i in range(5):
        host.move(x + 100 + 20 * i, y + 100)
    s.wait(lambda: s.active() == "two" and "\x1b[<35;" in read("mouse"), "motion in foot")
    host.button(1)
    host.button(0)
    s.wait(lambda: "\x1b[<0;" in read("mouse") and "m" in read("mouse"), "a click in foot")
    host.wheel(1)
    s.wait(lambda: "\x1b[<65;" in read("mouse"), "the wheel in foot")
    host.wheel(-1)
    s.wait(lambda: "\x1b[<64;" in read("mouse"), "the wheel the other way")
    print("ok motion, clicks and the wheel")

    s.ctl("eval", "hl.config({ input = { follow_mouse = 2 } })")
    x, y, w, h = s.place("one")
    for i in range(5):
        host.move(x + 100 + i, y + 100)
    s.pass_time(0.2)
    assert s.active() == "two", "the focus followed with follow_mouse = 2"
    host.button(1)
    host.button(0)
    s.wait(lambda: s.active() == "one", "a click to focus")
    print("ok follow_mouse = 2: a click focuses")

    host.configure(1000, 500)
    s.wait(lambda: host.image[:2] == (1000, 500), "a frame of the new size")
    x, y, w, h = s.place("two")
    m = s.json("monitors")[0]
    assert (m["width"], m["height"]) == (1000, 500) and x + w == 1000 - 21 and y + h == 500 - 21, (m, x, y, w, h)
    s.wait(lambda: host.pixel(x + w - 20, y + h - 20) == "00aa00", "foot to fill its new place")
    print("ok resizing the window")

    host.hold_frames = True
    s.ctl("dispatch", 'hl.dsp.layout("splitratio 0.1")')
    s.pass_time(0.3)
    n = host.commits
    s.ctl("dispatch", 'hl.dsp.layout("splitratio -0.1")')
    s.pass_time(0.3)
    assert host.commits == n, "a frame nobody asked for"
    host.hold_frames = False
    host.send_frames()
    s.wait(lambda: host.commits > n, "the next frame")
    s.pass_time(0.5)
    n = host.commits
    s.pass_time(1)
    assert host.commits - n <= 4, f"{host.commits - n} frames in an idle second"
    print("ok frames only when they are due, and few when idle")

    host.event("xdg_toplevel", "close")
    assert s.server.wait(5) == 0, read("log")
    print("ok closing the window ends it")
    if not keep:
        s.end()

    s = Session(640, 480)
    s.host.sock.close()
    assert s.server.wait(5) == 1 and "the compositor outside: it is gone" in (s.dir / "log").read_text()
    left = [p.name for p in s.run.rglob("*") if p.name.startswith(("wayland-", "blood_"))]
    assert not left, left
    s.end()
    print("ok the compositor outside goes away")


if __name__ == "__main__":
    signal.alarm(120)
    main()
