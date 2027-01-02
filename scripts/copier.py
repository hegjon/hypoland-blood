"""Programs that copy and paste, by hand: Wayland clients with every kind of data device, and X11 ones."""
import os
import select
import struct
import time

from floating import Window
from wl import Client
from x import ATOM, PROPERTY, XWindow

KINDS = {
    "core": ("wl_data_device_manager", "create_data_source", "get_data_device"),
    "primary": ("zwp_primary_selection_device_manager_v1", "create_source", "get_device"),
    "ext": ("ext_data_control_manager_v1", "create_data_source", "get_data_device"),
    "wlr": ("zwlr_data_control_manager_v1", "create_data_source", "get_data_device"),
}
CLEAR, REQUEST, NOTIFY = 29, 30, 31


class Copier:
    """Remembers what it is told about what can be pasted, in `log`, and gives what it has copied."""

    def __init__(self, path, title=None, kinds=tuple(KINDS), color=0xFF336699):
        self.c, self.title, self.log = Client(path), title, []
        self.managers, self.devices, self.offers, self.now, self.sources, self.contents = {}, {}, {}, {}, {}, {}
        self.window, self.under_pointer = None, False
        self.seat = self.c.bind("wl_seat")
        pointer = self.c.call(self.seat, "get_pointer")
        self.c.on(pointer, "enter", lambda *_: setattr(self, "under_pointer", True))
        self.c.on(pointer, "leave", lambda *_: setattr(self, "under_pointer", False))
        # the keyboard and the pointer only count for a client that knows the seat
        for kind in kinds:
            self.managers[kind] = self.c.bind(KINDS[kind][0])
            self.device(kind)
        if title:
            self.c.wm, self.c.compositor = self.c.bind("xdg_wm_base"), self.c.bind("wl_compositor")
            self.window = Window(self.c, title, color)
        self.c.sync()

    def device(self, kind):
        c = self.c
        d = self.devices[kind] = c.call(self.managers[kind], KINDS[kind][2], self.seat)

        def offered(offer):
            self.offers[offer] = mimes = []
            c.on(offer, "offer", mimes.append)
            c.on(offer, "source_actions", lambda a: mimes.append(f"actions {a}"))
            c.on(offer, "action", lambda a: mimes.append(f"action {a}"))

        def selected(what):
            def handler(offer):
                self.now[kind, what] = offer or None
                self.log.append((kind, what, tuple(self.offers[offer]) if offer else None))
            return handler

        c.on(d, "data_offer", offered)
        c.on(d, "selection", selected("marked" if kind == "primary" else "copied"))
        c.on(d, "primary_selection", selected("marked"))

    def drop_device(self, kind):
        d = self.devices.pop(kind)
        self.c.call(d, "release" if kind == "core" else "destroy")
        del self.c.objects[d]
        self.c.sync()

    def copy(self, kind, contents, primary=False, slow=False):
        """Copies: `contents` is a dict of types and bytes, or None to have nothing copied."""
        c = self.c
        source = 0
        if contents is not None:
            source = c.call(self.managers[kind], KINDS[kind][1])
            self.contents[source] = contents
            self.sources[kind, primary] = source
            for mime in contents:
                c.call(source, "offer", mime)
            name = f"source {len(self.contents)}"
            c.on(source, "cancelled", lambda: self.log.append((name, "cancelled")))
            c.on(source, "target", lambda mime: self.log.append((name, "target", mime)))

            def send(mime, fd):
                self.log.append((name, "send", mime))
                give(fd, contents.get(mime, b"?"))

            c.on(source, "send", send)
        if kind == "primary" or kind == "core":
            c.call(self.devices[kind], "set_selection", source, 1)
        else:
            c.call(self.devices[kind], "set_primary_selection" if primary else "set_selection", source)
        c.sync()
        return source

    def forget(self, source):
        """Destroys a source."""
        self.c.call(source, "destroy")
        del self.c.objects[source]
        self.sources = {k: s for k, s in self.sources.items() if s != source}
        self.c.sync()

    def mimes(self, kind, what="copied"):
        """What it could paste now."""
        self.c.sync()
        offer = self.now.get((kind, what))
        return None if offer is None else [m for m in self.offers[offer] if not m.startswith("action")]

    def ask(self, kind, what, mime, offer=None):
        """Returns a pipe that it comes out of."""
        self.c.sync()
        out, into = os.pipe()
        self.c.call(offer or self.now[kind, what], "receive", mime, into)
        os.close(into)
        self.c.sync()
        return out

    def turn(self):
        while self.c.pump():
            pass
        w = self.window
        if w and tuple(self.c.last(w.top, "configure")[:2]) != w.size:
            w.draw()

    def close(self):
        self.c.close()


def give(fd, data):
    """Writes as the programs do, without hanging if nobody reads."""
    pid = os.fork()
    if pid == 0:
        try:
            while data:
                data = data[os.write(fd, data):]
        except OSError:
            pass
        os._exit(0)
    os.close(fd)


def drain(fd, everyone=(), wait=3.0, pause=0.0, piece=65536):
    """All that comes out of a pipe until its other end is closed, None if that does not happen."""
    data, end = b"", time.time() + wait
    try:
        while time.time() < end:
            for who in everyone:
                who.turn()
            if select.select([fd], [], [], 0.01)[0]:
                got = os.read(fd, piece)
                if not got:
                    return data
                data += got
                end = time.time() + wait
                time.sleep(pause)
        return None
    finally:
        os.close(fd)


class XCopier:
    """An X11 window that copies and pastes. With `part`, it sends what is longer in parts of that size."""

    def __init__(self, x, title, part=None, **options):
        self.x, self.title, self.part, self.contents, self.log = x, title, part, {}, []
        self.window = XWindow(x, title, **options)
        self.parts, self.busy = {}, True

    def copy(self, selection, contents):
        """`contents` is a dict of targets and bytes."""
        self.contents[self.x.atom(selection)] = {self.x.atom(k): v for k, v in contents.items()}
        self.x.send(22, 0, struct.pack("<III", self.window.id, self.x.atom(selection), 0))
        self.x.sync()

    def give_up(self, selection):
        self.contents.pop(self.x.atom(selection), None)
        self.x.send(22, 0, struct.pack("<III", 0, self.x.atom(selection), 0))
        self.x.sync()

    def owner(self, selection):
        return struct.unpack_from("<I", self.x.ask(23, 0, struct.pack("<I", self.x.atom(selection))), 8)[0]

    def take(self, kind):
        """The events of a kind since the last time."""
        got = [m for n, m in self.x.events if n == kind]
        self.x.events = [e for e in self.x.events if e[0] != kind]
        return got

    def turn(self):
        while self.x.pump():
            pass
        for m in self.take(CLEAR):
            self.log.append("lost it")
        if not self.busy:
            return
        for m in self.take(REQUEST):
            when, _, requestor, selection, target, prop = struct.unpack_from("<6I", m, 4)
            have = self.contents.get(selection, {})
            if target == self.x.atom("TARGETS"):
                self.x.change(requestor, prop, ATOM, [target, self.x.atom("TIMESTAMP"), *have])
            elif target in have:
                data = have[target]
                if self.part and len(data) > self.part:
                    # it wants to be told when the other one has taken a part
                    self.x.send(2, 0, struct.pack("<III", requestor, 1 << 11, PROPERTY))
                    self.parts[requestor, prop] = [data[i:i + self.part] for i in range(0, len(data), self.part)] + [b""], target
                    self.x.change(requestor, prop, "INCR", [len(data)])
                else:
                    self.x.change(requestor, prop, target, data, 8)
            else:
                prop = 0
            event = struct.pack("<BxHIIIII8x", NOTIFY, 0, when, requestor, selection, target, prop)
            self.x.send(25, 0, struct.pack("<II", requestor, 0) + event)
        for m in self.take("property"):
            window, name, _, deleted = struct.unpack_from("<IIIB", m, 4)
            left = self.parts.get((window, name))
            if deleted and left:
                self.x.change(window, name, left[1], left[0].pop(0), 8)
                if not left[0]:
                    del self.parts[window, name]
        self.x.sync()

    def pasted(self, delete):
        return self.x.ask(20, delete, struct.pack("<IIIII", self.window.id, self.x.atom("PASTED"), 0, 0, 1 << 26))

    def parts_of(self, everyone, wait):
        """What comes in parts: each is taken by deleting it, and an empty one is the end."""
        data, end = b"", time.time() + wait
        self.x.remove(self.window.id, "PASTED")
        while time.time() < end:
            for who in everyone:
                who.turn()
            self.turn()
            m = self.pasted(1)
            if struct.unpack_from("<I", m, 8)[0]:
                count, = struct.unpack_from("<I", m, 16)
                if not count:
                    return data
                data += m[32:32 + count * m[1] // 8]
                end = time.time() + wait
            time.sleep(0.005)
        return False

    def paste(self, selection, target, everyone=(), wait=3.0):
        """The bytes of a selection as a target, or the names of atoms for TARGETS. None if it is refused, False without an answer."""
        x = self.x
        self.take(NOTIFY)
        x.remove(self.window.id, "PASTED")
        x.send(24, 0, struct.pack("<IIIII", self.window.id, x.atom(selection), x.atom(target), x.atom("PASTED"), 0))
        x.sync()
        end = time.time() + wait
        while time.time() < end:
            for who in everyone:
                who.turn()
            self.turn()
            for m in self.take(NOTIFY):
                if not struct.unpack_from("<I", m, 20)[0]:
                    return None
                m = self.pasted(0)
                count, = struct.unpack_from("<I", m, 16)
                if struct.unpack_from("<I", m, 8)[0] == x.atom("INCR"):
                    return self.parts_of(everyone, wait)
                if target == "TARGETS":
                    return x.names(struct.unpack_from(f"<{count}I", m, 32))
                return m[32:32 + count * m[1] // 8]
            time.sleep(0.01)
        return False
