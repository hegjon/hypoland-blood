#!/usr/bin/env python3
"""Sends the built binary well-formed messages with random contents, from many clients in turn.
It must cut them off or bear with them, but never end, hang or leak descriptors.

    scripts/fuzz.py [--clients 2000] [--seed 0]
"""
import argparse
import os
import pathlib
import random
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

import gbm

ROOT = pathlib.Path(__file__).resolve().parent.parent
SEARCH = [pathlib.Path("/usr/share/wayland"), pathlib.Path("/usr/share/wayland-protocols"), ROOT / "build/protocols"]
FILES = ["wayland", "xdg-shell", "xdg-output-unstable-v1", "xdg-decoration-unstable-v1", "viewporter", "wlr-screencopy-unstable-v1", "linux-dmabuf-v1",
         "cursor-shape-v1", "wlr-layer-shell-unstable-v1", "wlr-virtual-pointer-unstable-v1", "primary-selection-unstable-v1",
         "ext-data-control-v1", "wlr-data-control-unstable-v1"]
NUMBERS = [0, 1, 2, 3, 4, 7, 16, 64, 100, 255, 256, 4096, 65536, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 0xFFFFFF00]

# what a layer may be told: mostly the anchors that go without a size, or few of them would ever open
LAYER = {
    "layer": range(4), "anchor": [15, 15, 15, 13, 14, 7, 11, 5, 0], "keyboard_interactivity": range(3), "edge": [0, 0, 0, 1, 2, 4, 8],
    "zone": [0, 30, 100, 5000, 0xFFFFFFFF],
}


def protocols():
    found = {}
    for name in FILES:
        path = next((p for base in SEARCH for p in sorted(base.rglob(name + ".xml"))), None)
        if not path:
            print(f"without {name}: no XML here")
            continue
        for node in ET.parse(path).getroot().findall("interface"):
            found[node.get("name")] = [
                (r.get("name"), [(a.get("type"), a.get("interface"), a.get("name")) for a in r.findall("arg")])
                for r in node.findall("request")
            ]
    return found


PICTURE = gbm.Buffer(64, 64, 0xFF00FF00)


class Client:
    def __init__(self, path, rng, interfaces):
        self.rng, self.interfaces = rng, interfaces
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(2)
        self.sock.connect(path)
        self.objects = {1: "wl_display"}
        self.next = 2
        self.got, self.serial, self.presses = b"", 0, 0
        self.memory = os.memfd_create("fuzz")
        os.ftruncate(self.memory, 65536)
        self.picture = PICTURE
        # the buffer params that have one
        self.planes = set()

    def new(self, interface):
        self.objects[self.next] = interface
        self.next += 1
        return self.next - 1

    def send(self, obj, op, body=b"", fds=()):
        data = struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body
        if fds:
            socket.send_fds(self.sock, [data], list(fds))
        else:
            self.sock.sendall(data)

    def bind_all(self):
        registry = self.new("wl_registry")
        self.send(1, 1, struct.pack("<I", registry))
        done = self.new("wl_callback")
        self.send(1, 0, struct.pack("<I", done))
        got = b""
        while struct.pack("<II", done, 12 << 16) not in got:
            got += self.sock.recv(65536)
        del self.objects[done]
        at = 0
        while at + 8 <= len(got):
            obj, word = struct.unpack_from("<II", got, at)
            if obj == registry:
                name, n = struct.unpack_from("<II", got, at + 8)
                text = got[at + 16:at + 16 + n - 1].decode()
                version, = struct.unpack_from("<I", got, at + 16 + (n + 3) // 4 * 4)
                body = struct.pack("<II", name, n) + text.encode().ljust((n + 3) // 4 * 4, b"\0")
                if text in self.interfaces:
                    self.send(registry, 0, body + struct.pack("<II", version, self.new(text)))
            at += word >> 16

    def one(self, interface):
        return next(i for i, t in self.objects.items() if t == interface)

    def make(self, parent, op, interface, *rest):
        """A request that makes an object, which is its first argument."""
        new = self.new(interface)
        self.send(parent, op, struct.pack(f"<{1 + len(rest)}I", new, *rest))
        return new

    def open_window(self):
        """A window with something in it, the pointer on it, and a button down."""
        seat, compositor = self.one("wl_seat"), self.one("wl_compositor")
        self.make(seat, 0, "wl_pointer")
        surface = self.make(compositor, 0, "wl_surface")
        xdg = self.make(self.one("xdg_wm_base"), 2, "xdg_surface", surface)
        self.make(xdg, 1, "xdg_toplevel")
        self.send(surface, 6)
        serial = None
        while serial is None:
            self.got += self.sock.recv(65536)
            at = 0
            while at + 8 <= len(self.got):
                obj, word = struct.unpack_from("<II", self.got, at)
                if at + (word >> 16) > len(self.got):
                    break
                if obj == xdg:
                    serial, = struct.unpack_from("<I", self.got, at + 8)
                at += word >> 16
            self.got = self.got[at:]
        pool = self.new("wl_shm_pool")
        self.send(self.one("wl_shm"), 0, struct.pack("<II", pool, 65536), [self.memory])
        buffer = self.make(pool, 0, "wl_buffer", 0, 64, 64, 256, 0)
        self.send(xdg, 4, struct.pack("<I", serial))
        self.send(surface, 1, struct.pack("<Iii", buffer, 0, 0))
        self.send(surface, 6)
        mouse = self.make_after(self.one("zwlr_virtual_pointer_manager_v1"), 0, "zwlr_virtual_pointer_v1", 0)
        self.send(mouse, 1, struct.pack("<5I", 0, 320, 240, 640, 480))
        self.send(mouse, 2, struct.pack("<3I", 0, 272, 1))

    def make_after(self, parent, op, interface, first):
        new = self.new(interface)
        self.send(parent, op, struct.pack("<II", first, new))
        return new

    def pressed(self):
        """The serial of the last button that went down on this client, or 0: it can have its window moved with that."""
        while select.select([self.sock], [], [], 0)[0]:
            chunk = self.sock.recv(65536)
            if not chunk:
                break
            self.got += chunk
        at = 0
        while at + 8 <= len(self.got):
            obj, word = struct.unpack_from("<II", self.got, at)
            if at + (word >> 16) > len(self.got):
                break
            if self.objects.get(obj) == "wl_pointer" and word & 0xFFFF == 3 and struct.unpack_from("<I", self.got, at + 20)[0]:
                self.serial, = struct.unpack_from("<I", self.got, at + 8)
                self.presses += 1
            at += word >> 16
        self.got = self.got[at:]
        return self.serial

    def number(self):
        r = self.rng
        return r.choice(NUMBERS) if r.random() < 0.3 else r.randrange(0, 512)

    def request(self):
        r = self.rng
        obj = r.choice(list(self.objects))
        requests = self.interfaces.get(self.objects[obj], [])
        if not requests:
            return False
        op = r.randrange(len(requests))
        name, args = requests[op]
        # mostly sense, or the connection is over before anything interesting has happened
        wild = r.random() < 0.004
        if not wild and (self.objects[obj] == "wl_registry" or name in ("get_release", "set_sampling_device")):
            return False
        if not wild and name in ("create", "create_immed") and obj not in self.planes:
            return False
        if name == "add":
            self.planes.add(obj)
        if name in ("destroy", "release") and r.random() < 0.7:
            return False
        have = set(self.objects.values())
        if not wild and any(kind == "object" and interface not in have and arg != "source" for kind, interface, arg in args):
            return False
        body, fds = b"", []
        # real GPU memory only with a size that it has: what drivers do beyond is not ours to test
        dmabuf = self.objects[obj] == "zwp_linux_buffer_params_v1"
        real = dmabuf and self.picture.fd is not None and r.random() < 0.9
        for kind, interface, arg in args:
            if kind == "new_id" and interface:
                body += struct.pack("<I", self.number() if wild else self.new(interface))
            elif kind == "object":
                same = [i for i, t in self.objects.items() if t == interface]
                body += struct.pack("<I", r.choice(same) if same and not wild else self.number())
            elif kind == "string":
                s = bytes(r.randrange(256) for _ in range(r.randrange(20))) + b"\0"
                body += struct.pack("<I", len(s)) + s.ljust((len(s) + 3) // 4 * 4, b"\0")
            elif kind == "array":
                body += struct.pack("<I", 4) + b"abcd"
            elif kind == "fd":
                fds.append(self.picture.fd if real else self.memory)
            elif dmabuf and arg in ("width", "height"):
                body += struct.pack("<I", r.choice([1, 16, 63, 64]) if r.random() < 0.95 else r.choice([0, 0x80000000]))
            elif dmabuf and arg == "stride":
                body += struct.pack("<I", self.picture.stride if real else 256)
            elif dmabuf and arg == "format":
                body += struct.pack("<I", r.choice([gbm.XRGB8888, gbm.ARGB8888]) if r.random() < 0.95 else self.number())
            elif dmabuf and arg in ("plane_idx", "offset", "modifier_hi", "modifier_lo", "flags"):
                body += struct.pack("<I", 0 if arg == "offset" or r.random() < 0.97 else r.randrange(5))
            elif arg == "format":
                body += struct.pack("<I", self.number() if wild else r.randrange(2))
            elif arg in LAYER and self.objects[obj].startswith("zwlr_layer_"):
                body += struct.pack("<I", self.number() if wild else r.choice(LAYER[arg]))
            elif arg == "stride":
                body += struct.pack("<I", self.number() if wild else 1024)
            elif arg in ("transform", "offset") and not wild:
                body += struct.pack("<I", 0)
            elif arg in ("width", "height") and not wild:
                body += struct.pack("<I", r.choice([1, 2, 16, 64, 64, 200, 0x7FFFFFFF] if name != "create_buffer" else [1, 16, 63, 64]))
            elif arg == "axis" and not wild:
                body += struct.pack("<I", r.randrange(2))
            elif arg == "edges" and not wild:
                body += struct.pack("<I", r.choice([0, 1, 2, 4, 5, 6, 8, 9, 10]))
            elif arg == "serial" and name in ("move", "resize") and not wild:
                body += struct.pack("<I", self.pressed())
            elif arg == "button" and not wild:
                body += struct.pack("<I", r.randrange(272, 275))
            elif arg == "state" and name == "button":
                body += struct.pack("<I", r.randrange(2))
            elif arg in ("x_extent", "y_extent") and not wild:
                body += struct.pack("<I", 512)
            elif name == "resize" and not wild:
                body += struct.pack("<I", 1 << 30)
            elif arg == "size":
                body += struct.pack("<I", r.choice([65536, 65536, 65536, 1 << 30]))
            elif kind == "fixed":
                body += struct.pack("<I", self.number() * 256 & 0xFFFFFFFF)
            else:
                body += struct.pack("<I", self.number())
        self.send(obj, op, body, fds)
        if name in ("destroy", "release") and not wild:
            del self.objects[obj]
        return True

    def reason(self):
        """The text of the error the server ended the connection with."""
        got = b""
        try:
            while chunk := self.sock.recv(65536):
                got += chunk
        except OSError:
            pass
        at = 0
        while at + 8 <= len(got):
            obj, word = struct.unpack_from("<II", got, at)
            if (obj, word & 0xFFFF) == (1, 0):
                n, = struct.unpack_from("<I", got, at + 16)
                text = got[at + 20:at + 20 + n - 1].decode(errors="replace")
                return re.sub(r"-?\d+", "N", f"{self.objects.get(struct.unpack_from('<I', got, at + 8)[0])}: {text}")
            at += word >> 16
        return "unknown"

    def close(self):
        self.sock.close()
        os.close(self.memory)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--clients", type=int, default=2000)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--reasons", type=int, default=0, help="how many of the errors to list")
    o = p.parse_args()
    run = pathlib.Path(tempfile.mkdtemp(prefix="hl-"))
    log = open(run / "log", "w")
    env = dict(os.environ, XDG_RUNTIME_DIR=str(run))
    server = subprocess.Popen([ROOT / "build/hypoland", "--headless", "--size", "640x480"], env=env, stderr=log)
    path = str(run / "wayland-1")
    while not os.path.exists(path):
        time.sleep(0.02)
    time.sleep(0.1)
    interfaces = protocols()
    fds = lambda: len(os.listdir(f"/proc/{server.pid}/fd"))
    before, sent, cut, presses, why = fds(), 0, 0, 0, {}
    for seed in range(o.seed, o.seed + o.clients):
        rng = random.Random(seed)
        try:
            c = Client(path, rng, interfaces)
            c.bind_all()
            if seed % 3 == 0:
                c.open_window()
            for _ in range(rng.randrange(1, 800)):
                sent += c.request()
        except (BrokenPipeError, ConnectionResetError, TimeoutError) as e:
            cut += 1
            reason = c.reason()
            why[reason] = why.get(reason, 0) + 1
            if isinstance(e, TimeoutError):
                print(f"seed {seed}: the server does not answer")
        finally:
            presses += c.presses
            c.close()
        if server.poll() is not None:
            time.sleep(0.1)
            sys.exit(f"seed {seed}: the server ended with {server.returncode}\n{(run / 'log').read_text()[-1500:]}")
    time.sleep(0.5)
    if server.poll() is not None:
        sys.exit(f"the server ended with {server.returncode}\n{(run / 'log').read_text()[-1500:]}")
    after = fds()
    rss = next(l for l in open(f"/proc/{server.pid}/status") if l.startswith("VmRSS")).split()[1]
    server.send_signal(signal.SIGTERM)
    print(f"{o.clients} clients, {sent} requests, {presses} clicks, {cut} cut off; descriptors {before} -> {after}; {int(rss) // 1024} MB; exit {server.wait(5)}")
    for reason, n in sorted(why.items(), key=lambda x: -x[1])[:o.reasons]:
        print(f"  {n:5} {reason}")
    sys.exit(after != before)


main()
