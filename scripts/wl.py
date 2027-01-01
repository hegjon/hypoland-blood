"""A Wayland client by hand, for what no program does when asked. It knows the protocols from their XML."""
import functools
import os
import pathlib
import select
import socket
import struct
import time
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
SEARCH = [
    pathlib.Path("/usr/share/wayland"), pathlib.Path("/usr/share/wayland-protocols"), ROOT / "build/protocols",
    pathlib.Path.home() / "Work/hypoland/protocols",
]


@functools.cache
def interfaces():
    """Name -> (requests, events), each of them (name, [(type, interface)])."""
    found = {}
    for base in SEARCH:
        for path in sorted(base.rglob("*.xml")):
            for node in ET.parse(path).getroot().findall("interface"):
                read = lambda tag: [
                    (m.get("name"), [(a.get("type"), a.get("interface")) for a in m.findall("arg")]) for m in node.findall(tag)
                ]
                found.setdefault(node.get("name"), (read("request"), read("event")))
    return found


class Refused(Exception):
    """The compositor has ended the connection with an error."""

    def __init__(self, interface, code, message):
        super().__init__(f"{interface} error {code}: {message}")
        self.interface, self.code, self.message = interface, code, message


class Client:
    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(str(path))
        self.objects, self.highest = {1: "wl_display"}, 1
        self.data, self.fds = b"", []
        self.events, self.handlers = [], {}
        self.globals = {}
        registry = self.call(1, "get_registry")
        self.on(registry, "global", lambda name, interface, version: self.globals.setdefault(interface, (name, version)))
        self.registry = registry
        self.sync()

    def on(self, obj, name, handler):
        self.handlers[obj, name] = handler

    def add(self, interface):
        self.highest += 1
        self.objects[self.highest] = interface
        return self.highest

    def bind(self, interface, version=99):
        name, most = self.globals[interface]
        new = self.add(interface)
        text = interface.encode() + b"\0"
        body = struct.pack("<II", name, len(text)) + text.ljust((len(text) + 3) // 4 * 4, b"\0")
        self.write(self.registry, 0, body + struct.pack("<II", min(version, most), new))
        return new

    def write(self, obj, op, body, fds=()):
        data = struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body
        try:
            socket.send_fds(self.sock, [data], list(fds)) if fds else self.sock.sendall(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the reason is still there to be read

    def call(self, obj, name, *values):
        """Sends a request. Returns the id of the object it makes, if it makes one."""
        requests = interfaces()[self.objects[obj]][0]
        op = next(i for i, r in enumerate(requests) if r[0] == name)
        body, fds, made, values = b"", [], None, list(values)
        for kind, target in requests[op][1]:
            if kind == "new_id":
                made = self.add(target)
                body += struct.pack("<I", made)
                continue
            v = values.pop(0)
            if kind == "fd":
                fds.append(v)
            elif kind == "string":
                text = v.encode() + b"\0"
                body += struct.pack("<I", len(text)) + text.ljust((len(text) + 3) // 4 * 4, b"\0")
            elif kind == "array":
                body += struct.pack("<I", len(v)) + v.ljust((len(v) + 3) // 4 * 4, b"\0")
            else:
                body += struct.pack("<I", (round(v * 256) if kind == "fixed" else v or 0) & 0xFFFFFFFF)
        assert not values, f"{name}: {values} too many"
        self.write(obj, op, body, fds)
        return made

    def pump(self, wait=0.0):
        """Reads what is there, and handles it. False once there is nothing more."""
        if not select.select([self.sock], [], [], wait)[0]:
            return False
        try:
            data, fds, _, _ = socket.recv_fds(self.sock, 65536, 28)
        except ConnectionResetError:
            data, fds = b"", []
        if not data:
            raise Refused("nothing", -1, "cut off without a reason")
        self.data += data
        self.fds += fds
        while len(self.data) >= 8:
            obj, word = struct.unpack_from("<II", self.data)
            if len(self.data) < word >> 16:
                break
            body, self.data = self.data[8:word >> 16], self.data[word >> 16:]
            self.event(obj, word & 0xFFFF, body)
        return True

    def event(self, obj, op, body):
        if obj not in self.objects:
            return  # it was destroyed before the compositor knew
        name, signature = interfaces()[self.objects[obj]][1][op]
        at, args = 0, []
        for kind, target in signature:
            if kind == "fd":
                args.append(self.fds.pop(0))
                continue
            v, = struct.unpack_from("<I", body, at)
            at += 4
            if kind in ("string", "array"):
                raw = body[at:at + v]
                at += (v + 3) // 4 * 4
                v = raw if kind == "array" else raw[:-1].decode() if v else None
            elif kind == "new_id":
                self.objects[v] = target
            elif kind in ("int", "fixed"):
                v = v - (1 << 32) if v >> 31 else v
                v = v / 256 if kind == "fixed" else v
            args.append(v)
        if (obj, name) == (1, "error"):
            raise Refused(self.objects.get(args[0], "?"), args[1], args[2])
        self.events.append((obj, name, args))
        handler = self.handlers.get((obj, name))
        if handler:
            handler(*args)

    def sync(self, wait=5):
        """Waits until all that was sent has been dealt with."""
        done = []
        callback = self.call(1, "sync")
        self.on(callback, "done", done.append)
        end = time.time() + wait
        while not done:
            assert time.time() < end, "no answer"
            self.pump(0.1)

    def last(self, obj, name):
        """What the newest event of that name of an object said."""
        return next((args for o, n, args in reversed(self.events) if (o, n) == (obj, name)), None)

    def buffer(self, w, h, color):
        """A `wl_buffer` in one colour, 0xAARRGGBB."""
        fd = os.memfd_create("buffer")
        os.write(fd, struct.pack("<I", color) * (w * h))
        if "wl_shm" not in self.objects.values():
            self.bind("wl_shm", 1)
        shm = next(i for i, t in self.objects.items() if t == "wl_shm")
        pool = self.call(shm, "create_pool", fd, w * h * 4)
        got = self.call(pool, "create_buffer", 0, w, h, w * 4, 0)
        self.call(pool, "destroy")
        os.close(fd)
        return got

    def close(self):
        self.sock.close()


TOP, BOTTOM, LEFT, RIGHT = 1, 2, 4, 8


class Layer:
    """A layer surface in one colour that does as it is told about its size."""

    def __init__(self, client, name, level, color, output=0, **state):
        self.client, self.color, self.size, self.closed = client, color, None, False
        for interface in ("wl_compositor", "zwlr_layer_shell_v1"):
            if interface not in client.objects.values():
                client.bind(interface)
        find = lambda interface: next(i for i, t in client.objects.items() if t == interface)
        self.surface = client.call(find("wl_compositor"), "create_surface")
        self.id = client.call(find("zwlr_layer_shell_v1"), "get_layer_surface", self.surface, output, level, name)
        client.on(self.id, "configure", self.configure)
        client.on(self.id, "closed", lambda: setattr(self, "closed", True))
        self.set(**state)

    def set(self, **state):
        """`size=(w, h)`, `margin=(top, right, bottom, left)`, `anchor`, `exclusive_zone`, `layer` ..., and commits."""
        for name, value in state.items():
            self.client.call(self.id, f"set_{name}", *(value if isinstance(value, tuple) else (value,)))
        self.client.call(self.surface, "commit")

    def configure(self, serial, w, h):
        self.client.call(self.id, "ack_configure", serial)
        self.size = w, h
        self.draw()

    def draw(self):
        w, h = self.size
        self.client.call(self.surface, "attach", self.client.buffer(max(w, 1), max(h, 1), self.color), 0, 0)
        self.client.call(self.surface, "damage_buffer", 0, 0, w, h)
        self.client.call(self.surface, "commit")

    def destroy(self):
        self.client.call(self.id, "destroy")
        self.client.call(self.surface, "destroy")
        for obj in (self.id, self.surface):
            del self.client.objects[obj]
