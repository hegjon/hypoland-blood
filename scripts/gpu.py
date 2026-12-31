#!/usr/bin/env python3
"""Compares what the GPU draws with what the CPU draws, runs clients that draw with the GPU themselves,
and shows it all in a window of another build/hypoland, which gets the frames as dmabufs.

Everything happens in runtime directories of its own. It needs a GPU, foot, grim, hyprctl and mpv, and takes vkcube if it is there.
(es2gears_wayland does not do: it crashes when a seat has no keyboard, as here.)

    blood build -o build/hypoland && scripts/gpu.py
"""
import re
import shutil
import struct
import subprocess
import sys
import time

import e2e
import gbm

# draws with EGL, and something else in every frame
MOVIE = ["mpv", "--no-config", "--vo=gpu", "--gpu-api=opengl", "--gpu-context=wayland", "--hwdec=no", "av://lavfi:testsrc2=size=640x480:rate=60"]

COLORS = {"one": "aa0000", "two": "00aa00", "three": "0000aa"}


def log(s):
    return (s.dir / "log").read_text()


def client(s, *command, **env):
    """A client that says what it sends, in a file."""
    path = s.dir / f"client-{len(s.clients)}"
    n = len(s.json("clients"))
    s.clients.append(subprocess.Popen(command, env=s.env | {"WAYLAND_DEBUG": "1"} | env, stdout=subprocess.DEVNULL, stderr=open(path, "w")))
    s.wait(lambda: len(s.json("clients")) == n + 1, command[0])
    return path


def difference(a, b):
    """The largest of any colour of any pixel, and how many differ."""
    assert len(a) == len(b)
    apart = [abs(x - y) for x, y in zip(a, b) if x != y]
    return max(apart, default=0), len(apart)


def same_picture(sessions, what):
    a, b = (s.shot() for s in sessions)
    most, n = difference(a, b)
    assert most <= 1, f"{what}: {n} values differ, by up to {most}"
    print(f"ok {what}: the GPU draws what the CPU does ({n} of {len(a)} values are 1 off)")


def compare_painters():
    sessions = gpu, cpu = e2e.Session(), e2e.Session(options=["--software"])
    try:
        assert "drawing with" in log(gpu), f"no GPU: {log(gpu)}"
        assert "drawing with" not in log(cpu)
        print("ok", re.search("drawing with .*", log(gpu))[0])
        same_picture(sessions, "an empty screen")
        for s in sessions:
            for title, color in COLORS.items():
                s.foot(title, color)
            s.dispatch('hl.dsp.focus({ direction = "left" })')
        time.sleep(0.5)
        same_picture(sessions, "three windows")
        for s in sessions:
            s.ctl("eval", 'hl.config({ general = { border_size = 9, col = { active_border = "rgba(3399ff80)", inactive_border = "rgba(ff000033)" } } })')
            # foot scales nothing, but a window that is too small is cut off
            s.dispatch('hl.dsp.window.resize({ x = -500, y = 0, relative = true })')
        time.sleep(0.5)
        same_picture(sessions, "borders that shine through")
        for s in sessions:
            x, y, w, h = s.windows()["three"]
            px = s.shot()
            # ff0000 at 20 % on the background, 111111
            assert difference(bytes.fromhex(e2e.pixel(px, x - 5, y + 50)), bytes((65, 14, 14)))[0] <= 1, e2e.pixel(px, x - 5, y + 50)
        print("ok they have the colour they should")
    finally:
        for s in sessions:
            s.close()


def moving(s, title):
    """Whether what a window shows changes."""
    x, y, w, h = s.windows()[title]

    def part():
        px = s.shot()
        return b"".join(px[((y + j) * e2e.W + x) * 3:][:w * 3] for j in range(0, h, 4))

    a = part()
    time.sleep(0.2)
    b = part()
    assert len(set(a[i:i + 3] for i in range(0, len(a), 3))) > 20, f"{title} shows nothing"
    return a != b


def gpu_clients():
    s = e2e.Session()
    try:
        path = client(s, *MOVIE)
        s.wait(lambda: "create_immed" in path.read_text(), "a dmabuf")
        assert "zwp_linux_dmabuf_feedback_v1" in path.read_text()
        time.sleep(0.5)
        title = next(iter(s.windows()))
        assert moving(s, title)
        print("ok mpv draws with EGL and its picture moves")

        seen = path.read_text()
        attached, released = seen.count(".attach(wl_buffer"), seen.count(".release()")
        buffers = seen.count("create_immed")
        assert attached - released <= buffers and released > 10, (attached, released, buffers)
        print(f"ok its {buffers} buffers come back: {attached} attached, {released} released")

        s.dispatch('hl.dsp.window.resize({ x = 100, y = 100 })')
        s.foot("beside", "aa5500")
        time.sleep(0.5)
        assert moving(s, title)
        print("ok it goes on in another size")

        if shutil.which("vkcube"):
            path = client(s, "vkcube", "--wsi", "wayland")
            s.wait(lambda: "create_immed" in path.read_text(), "a dmabuf of Vulkan")
            time.sleep(0.5)
            assert moving(s, next(t for t in s.windows() if t not in (title, "beside")))
            print("ok vkcube draws with Vulkan")
        else:
            print("without vkcube: it is not here")

        def fds():
            return len(list(e2e.pathlib.Path(f"/proc/{s.server.pid}/fd").iterdir()))

        for c in s.clients:
            c.kill()
            c.wait()
        s.clients.clear()
        s.wait(lambda: s.json("clients") == [], "them to go")
        s.shot()
        before = fds()
        for _ in range(10):
            client(s, *MOVIE)
            time.sleep(0.1)
            s.clients[-1].kill()
            s.clients.pop().wait()
            s.wait(lambda: s.json("clients") == [], "it to go")
        s.shot()
        assert fds() <= before + 1, (before, fds())
        print("ok nothing is left of clients that are killed")
    finally:
        s.close()


class Raw:
    """A client by hand, with a `wl_registry` 2, a callback 3 and a dmabuf global 4."""

    def __init__(self, s, version=4):
        self.sock = e2e.socket.socket(e2e.socket.AF_UNIX)
        self.sock.settimeout(3)
        self.sock.connect(str(s.run / "wayland-1"))
        self.got = b""
        self.send(1, 1, 2)
        for obj, op, body in self.sync(3):
            if obj != 2:
                continue
            name, n = struct.unpack_from("<II", body)
            if body[8:8 + n - 1] == b"zwp_linux_dmabuf_v1":
                self.sock.sendall(e2e.message(2, 0, body[:8 + (n + 3) // 4 * 4] + struct.pack("<II", version, 4)))

    def send(self, obj, op, *numbers, fd=None):
        data = e2e.message(obj, op, struct.pack(f"<{len(numbers)}I", *(n & 0xFFFFFFFF for n in numbers)))
        try:
            e2e.socket.send_fds(self.sock, [data], [] if fd is None else [fd])
        except BrokenPipeError:
            pass  # it has been cut off, and the reason is there to read

    def sync(self, callback):
        """What has come, up to the answer or an error."""
        self.send(1, 0, callback)
        events = []
        while True:
            while len(self.got) < 8 or len(self.got) < struct.unpack_from("<I", self.got, 4)[0] >> 16:
                chunk = self.sock.recv(65536)
                assert chunk, f"cut off after {events}"
                self.got += chunk
            obj, word = struct.unpack_from("<II", self.got)
            events.append((obj, word & 0xFFFF, self.got[8:word >> 16]))
            self.got = self.got[word >> 16:]
            if obj == callback or events[-1][:2] == (1, 0):
                return events


def by_hand():
    """Requests that drivers do not send, and what C++ Hypoland answers to them."""
    s = e2e.Session()
    b = gbm.Buffer(64, 64, 0xFF3366CC)
    nothing = open("/dev/zero")
    x = gbm.XRGB8888

    def ends_with(code, *requests):
        c = Raw(s)
        c.send(4, 1, 5)
        for op, fd, *numbers in requests:
            c.send(5, op, *numbers, fd=fd)
        last = c.sync(6)[-1]
        if code is None:
            assert last[0] == 6, last
        else:
            assert last[:2] == (1, 0) and struct.unpack_from("<II", last[2]) == (5, code), (last, code)
        c.sock.close()

    try:
        fds = len(list(e2e.pathlib.Path(f"/proc/{s.server.pid}/fd").iterdir()))
        plane = lambda i: (1, b.fd, i, 0, b.stride, 0, 0)
        ends_with(3, (2, None, 64, 64, x, 0))
        ends_with(3, plane(1), (2, None, 64, 64, x, 0))
        ends_with(4, plane(0), plane(2), (2, None, 64, 64, x, 0))
        ends_with(1, plane(4))
        ends_with(1, plane(0), plane(0))
        ends_with(5, plane(0), (2, None, 0, 64, x, 0))
        ends_with(6, (1, b.fd, 0, 0, 1 << 30, 0, 0), (2, None, 64, 64, x, 0))
        ends_with(4, plane(0), (2, None, 64, 64, 1, 0))
        ends_with(0, plane(0), (2, None, 64, 64, x, 0), (2, None, 64, 64, x, 0))
        print("ok wrong planes, sizes and formats end the client with the error that C++ has")

        # a flag, and something that is not GPU memory: no buffer, but the client goes on
        for requests in ([plane(0), (2, None, 64, 64, x, 1)], [(1, nothing.fileno(), 0, 0, 256, 0, 0), (2, None, 64, 64, x, 0)],
                         [(1, nothing.fileno(), 0, 0, 256, 0, 0), (3, None, 7, 64, 64, x, 0)]):
            c = Raw(s)
            c.send(4, 1, 5)
            for op, fd, *numbers in requests:
                c.send(5, op, *numbers, fd=fd)
            assert [e[:2] for e in c.sync(8) if e[0] == 5] == [(5, 1)], requests
            c.sock.close()
        print("ok what cannot be a buffer is said to have failed")

        c = Raw(s)
        ids = []
        for n in range(3):
            c.send(4, 1, 5 + n)
            c.send(5 + n, 1, 0, 0, b.stride, 0, 0, fd=b.fd)
            c.send(5 + n, 2, 64, 64, x, 0)
            events = c.sync(20 + n)
            ids += [struct.unpack("<I", body)[0] for obj, op, body in events if (obj, op) == (5 + n, 0)]
        assert ids == [0xFF000000, 0xFF000001, 0xFF000002], ids
        for i in ids:
            c.send(i, 0)
        assert c.sync(30)[-1][0] == 30
        c.sock.close()
        s.wait(lambda: len(list(e2e.pathlib.Path(f"/proc/{s.server.pid}/fd").iterdir())) == fds, "every descriptor to be closed")
        print("ok buffers with ids of the server come and go, and leave no descriptors")
    finally:
        s.close()
        b.close()


def shares_frames(s, w, h):
    """Whether the session has frames in shared memory."""
    sizes = []
    for fd in e2e.pathlib.Path(f"/proc/{s.server.pid}/fd").iterdir():
        try:
            sizes.append(fd.stat().st_size)
        except OSError:
            pass
    return w * h * 4 in sizes


def nested(inner_options, dmabufs):
    outer = e2e.Session()
    inner = None
    try:
        inner = e2e.Session(outside=outer, options=inner_options)
        outer.wait(lambda: outer.json("clients"), "the window")
        x, y, w, h = next(iter(outer.windows().values()))
        assert (inner.json("monitors")[0]["width"], inner.json("monitors")[0]["height"]) == (w, h)
        for title, color in COLORS.items():
            inner.foot(title, color)

        def drawn():
            px = outer.shot()
            return all(
                e2e.pixel(px, x + a + c - 20, y + b + d - 20) == COLORS[t] for t, (a, b, c, d) in inner.windows().items()
            )

        outer.wait(drawn, "the windows inside to show outside")
        assert shares_frames(inner, w, h) != dmabufs, "how the frames get out"
        outer.dispatch('hl.dsp.window.resize({ x = 100, y = 100 })')
        outer.foot("beside", "aa5500")
        time.sleep(0.3)
        x, y, w, h = next(r for t, r in outer.windows().items() if t.startswith("aquamarine"))
        assert (inner.json("monitors")[0]["width"], inner.json("monitors")[0]["height"]) == (w, h)
        outer.wait(drawn, "the windows inside to show in the new size")
        assert shares_frames(inner, w, h) != dmabufs, "how the frames get out in the new size"
        movie = client(inner, *MOVIE)
        inner.wait(lambda: ("create_immed" in movie.read_text()) == ("--software" not in inner_options), "the movie")
        time.sleep(0.5)
        assert moving(outer, next(t for t in outer.windows() if t.startswith("aquamarine")))
    finally:
        if inner:
            inner.close()
        outer.close()


def main():
    compare_painters()
    gpu_clients()
    by_hand()
    nested([], True)
    print("ok in a window: frames go out as dmabufs")
    nested(["--software"], False)
    print("ok in a window without a GPU: they go out in shared memory")


if __name__ == "__main__":
    main()
