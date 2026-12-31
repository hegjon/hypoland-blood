#!/usr/bin/env python3
"""A virtual machine with this machine's kernel and files, to try the screen and the input devices in.

Nothing it does reaches the real ones, and it needs no root: the files are read-only, and what is written in it is
in its memory. It wants qemu, virtiofsd, KVM and a kernel with virtio-pci and virtiofs built in.

    python3 scripts/vm.py [--gl] COMMAND    runs a command in it as root
"""

import argparse
import json
import pathlib
import platform
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent


class Qmp:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.connect(str(path))
        self.f = self.s.makefile("rw")
        self.f.readline()
        self("qmp_capabilities")

    def __call__(self, name, **arguments):
        self.f.write(json.dumps({"execute": name, "arguments": arguments}) + "\n")
        self.f.flush()
        while True:
            line = self.f.readline()
            if not line:
                raise OSError("qemu is gone")
            reply = json.loads(line)
            if "error" in reply:
                raise RuntimeError(reply["error"]["desc"])
            if "return" in reply:
                return reply["return"]


def rfb(path):
    """What a VNC server shows, as width, height and RGB."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(10)
    s.connect(str(path))
    f = s.makefile("rb")
    f.read(12)
    s.sendall(b"RFB 003.008\n")
    f.read(f.read(1)[0])
    s.sendall(b"\x01")
    assert f.read(4) == bytes(4), "the VNC server wants a password"
    s.sendall(b"\x01")
    w, h = struct.unpack(">HH", f.read(4))
    f.read(16)
    f.read(struct.unpack(">I", f.read(4))[0])
    # 32 bits, little endian, so blue comes first; and no encoding
    s.sendall(struct.pack(">Bxxx" "BBBBHHHBBBxxx", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
    s.sendall(struct.pack(">BxHi", 2, 1, 0))
    s.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, w, h))
    rgb = bytearray(w * h * 3)
    left = w * h
    while left > 0:
        kind = f.read(1)[0]
        assert kind == 0, f"VNC message {kind}"
        for _ in range(struct.unpack(">xH", f.read(3))[0]):
            rx, ry, rw, rh, _ = struct.unpack(">HHHHi", f.read(12))
            px = f.read(rw * rh * 4)
            row = bytearray(rw * rh * 3)
            row[0::3], row[1::3], row[2::3] = px[2::4], px[1::4], px[0::4]
            for y in range(rh):
                at = ((ry + y) * w + rx) * 3
                rgb[at:at + rw * 3] = row[y * rw * 3:(y + 1) * rw * 3]
            left -= rw * rh
    s.close()
    return w, h, bytes(rgb)


class Vm:
    def __init__(self, gl=False, size=(1280, 800)):
        self.gl = gl
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="hl-vm-"))
        self.log = self.dir / "serial.log"
        self.seen = 0
        self.qemu = self.fs = None
        release = platform.release()
        fs = self.dir / "fs.sock"
        self.fs = subprocess.Popen(
            ["/usr/lib/virtiofsd", "--socket-path", fs, "--shared-dir", "/", "--sandbox", "none", "--readonly", "--cache", "auto"],
            stdout=subprocess.DEVNULL, stderr=open(self.dir / "virtiofsd.log", "w"))
        self.appears(fs, self.fs, "virtiofsd.log")
        gpu = "virtio-gpu-gl-pci" if gl else "virtio-gpu-pci"
        self.qemu = subprocess.Popen([
            "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", "4", "-m", "4G", "-no-reboot", "-nodefaults",
            "-object", "memory-backend-memfd,id=mem,size=4G,share=on", "-numa", "node,memdev=mem",
            "-kernel", f"/usr/lib/modules/{release}/vmlinuz",
            "-append", f"rootfstype=virtiofs root=hostfs ro init=/bin/bash console=ttyS0 loglevel=4 panic=-1 -- {HERE}/vm_init.sh",
            "-chardev", f"socket,id=fs,path={fs}", "-device", "vhost-user-fs-pci,chardev=fs,tag=hostfs",
            "-device", f"{gpu},xres={size[0]},yres={size[1]}", "-display", "egl-headless" if gl else "none", "-vnc", f"unix:{self.dir}/vnc.sock",
            "-device", "virtio-keyboard-pci", "-device", "virtio-mouse-pci", "-device", "virtio-tablet-pci",
            "-serial", f"file:{self.log}", "-serial", f"unix:{self.dir}/sh.sock,server,nowait",
            "-qmp", f"unix:{self.dir}/qmp.sock,server,nowait",
        ], stdout=subprocess.DEVNULL, stderr=open(self.dir / "qemu.log", "w"))
        self.appears(self.dir / "qmp.sock", self.qemu, "qemu.log")
        self.qmp = Qmp(self.dir / "qmp.sock")
        self.sh = socket.socket(socket.AF_UNIX)
        self.sh.connect(str(self.dir / "sh.sock"))
        self.until("=== up", 60)

    def appears(self, path, process, log):
        while not path.exists():
            if process.poll() is not None:
                self.close()
                raise SystemExit(f"{process.args[0]} ended: " + (self.dir / log).read_text()[-600:])
            time.sleep(0.05)

    def until(self, what, secs):
        """What was printed up to a line that starts with `what`, and the rest of that line."""
        end = time.time() + secs
        while time.time() < end:
            text = self.log.read_text(errors="replace").replace("\r", "") if self.log.exists() else ""
            at = text.find("\n" + what, self.seen)
            stop = text.find("\n", at + 1)
            if at >= 0 and stop >= 0:
                out = text[self.seen:at]
                self.seen = stop
                return out.strip("\n"), text[at + 1 + len(what):stop].strip()
            if self.qemu.poll() is not None:
                break
            time.sleep(0.03)
        raise RuntimeError(f"the VM did not say {what!r}:\n" + (text[self.seen:] or text)[-3000:])

    def run(self, command, secs=30, ok=True):
        """Runs a line of bash as root in the VM and returns what it prints. Variables stay for the next one."""
        assert "\n" not in command
        self.sh.sendall(command.encode() + b"\n")
        out, status = self.until("=== done", secs)
        if ok and status != "0":
            raise RuntimeError(f"{command}: exit {status}\n{out}")
        return out

    def shot(self):
        """What is on the screen, as width, height and RGB."""
        if self.gl:
            return rfb(self.dir / "vnc.sock")
        path = self.dir / "shot.ppm"
        self.qmp("screendump", filename=str(path))
        return ppm(path.read_bytes())

    def close(self):
        for p, end in ((self.qemu, lambda: self.qmp("quit")), (self.fs, lambda: None)):
            if p is None:
                continue
            try:
                end()
                p.wait(5)
            except (OSError, AttributeError, subprocess.TimeoutExpired):
                p.kill()
                p.wait()
        shutil.rmtree(self.dir, ignore_errors=True)


def ppm(data):
    """A PPM as grim and qemu write it."""
    kind, size, top, rgb = data.split(b"\n", 3)
    assert kind == b"P6" and top == b"255"
    w, h = map(int, size.split())
    return w, h, rgb


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--gl", action="store_true", help="with a GPU")
    a.add_argument("--secs", type=float, default=60)
    a.add_argument("command")
    o = a.parse_args()
    vm = Vm(o.gl)
    try:
        print(vm.run(o.command, o.secs))
    finally:
        vm.close()


if __name__ == "__main__":
    sys.exit(main())
