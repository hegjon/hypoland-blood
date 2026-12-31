#!/usr/bin/env python3
"""Tests of drm.blood on the screen of a virtual machine, with a card that has a GPU and with one that has none.

    python3 scripts/screen.py [--gl | --no-gl]

What counts is on the screen: it has to be what our own screenshots show. No real screen is touched, see vm.py.
"""

import argparse
import json
import pathlib
import time

from vm import Vm, ppm

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG = 'hl.config({ general = { gaps_in = 5, gaps_out = 20, border_size = 3, col = { active_border = "rgba(33ccffff)" } } })'
BORDER = bytes([0x33, 0xCC, 0xFF])


def expect(what, ok, more=""):
    if not ok:
        raise SystemExit(f"FAILED: {what} {more}")
    print("ok:", what)


def pixel(shot, x, y):
    w, _, rgb = shot
    return rgb[(y * w + x) * 3:(y * w + x) * 3 + 3]


def same(a, b):
    """How many pixels differ, or None if the sizes do."""
    if a[:2] != b[:2]:
        return None
    return sum(a[2][i:i + 3] != b[2][i:i + 3] for i in range(0, len(a[2]), 3)) if a[2] != b[2] else 0


def settled(vm, wanted, secs=5):
    """The screen as soon as it is as `wanted` says, or else the last one."""
    end = time.time() + secs
    while True:
        shot = vm.shot()
        if wanted(shot) or time.time() > end:
            return shot
        time.sleep(0.1)


def own(vm):
    """Our screenshot with the cursor, which comes out of the VM as text."""
    import base64
    import zlib
    vm.run("grim -c -t ppm /run/own.ppm")
    text = vm.run("python3 -c 'import base64, zlib; print(base64.b64encode(zlib.compress(open(\"/run/own.ppm\", \"rb\").read())).decode())'")
    return ppm(zlib.decompress(base64.b64decode(text.split()[-1])))


def differs(vm, secs=5):
    """How much the screen differs from our screenshot, once clients had time to draw: both are taken again each time."""
    end = time.time() + secs
    while True:
        n = same(own(vm), vm.shot())
        if n == 0 or time.time() > end:
            return n
        time.sleep(0.1)


def start(vm, more=""):
    # with a display it would open a window there
    vm.run("unset WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE")
    vm.run(f"{ROOT}/build/hypoland --config /run/test.lua {more} > /run/hl.log 2>&1 & pid=$!")
    vm.run('for i in $(seq 100); do [ -S "$(echo /run/user/hypr/*/.socket.sock)" ] && break; sleep 0.05; done; '
           'export WAYLAND_DISPLAY=wayland-1 HYPRLAND_INSTANCE_SIGNATURE=$(ls /run/user/hypr); kill -0 $pid || { cat /run/hl.log; false; }')


def open_foot(vm, text, windows):
    vm.run(f"foot sh -c 'echo {text}; sleep 1000' > /run/foot.log 2>&1 &")
    vm.run(f"for i in $(seq 100); do [ $(hyprctl clients | grep -c '^Window') = {windows} ] && break; sleep 0.05; done; sleep 0.3")


def test(gl):
    vm = Vm(gl)
    try:
        vm.run("export LIBSEAT_BACKEND=seatd; seatd -g root > /run/seatd.log 2>&1 & sleep 0.3")
        vm.run(f"echo '{CONFIG}' > /run/test.lua")
        console = vm.shot()
        start(vm)
        log = vm.run("cat /run/hl.log")
        expect("the GPU is used if there is one", ("drawing with virgl" in log) == gl, log)

        m = json.loads(vm.run("hyprctl -j monitors"))[0]
        expect("the output is the screen", m["name"] == "Virtual-1" and (m["width"], m["height"]) == (1280, 800), m)
        expect("its size and modes are known", m["physicalWidth"] > 0 and m["refreshRate"] > 59 and len(m["availableModes"]) > 5, m)

        open_foot(vm, "first", 1)
        shot = settled(vm, lambda s: pixel(s, 21, 400) == BORDER)
        expect("a window is on the screen", pixel(shot, 21, 400) == BORDER and pixel(shot, 1258, 400) == BORDER, pixel(shot, 21, 400))
        n = differs(vm)
        expect("the screen is what our screenshot shows", n == 0, n)

        # an odd and an even number of frames, for both images
        for n in (2, 3):
            open_foot(vm, f"number {n}", n)
            d = differs(vm)
            expect(f"the same with {n} windows", d == 0, d)
        log = vm.run("cat /run/hl.log")
        # without a GPU it says once that frames go through the CPU
        errors = [line for line in log.splitlines() if "errno" in line]
        expect("nothing went wrong", len(errors) == (0 if gl else 1) and all("go through the CPU" in e for e in errors), log)

        vt = vm.run("cat /sys/class/tty/tty0/active").split()[-1].removeprefix("tty")
        other = "2" if vt != "2" else "3"
        vm.run(f"timeout 5 chvt {other}")
        away = settled(vm, lambda s: pixel(s, 21, 400) != BORDER)
        expect("another console gets the screen", pixel(away, 21, 400) != BORDER)
        open_foot(vm, "unseen", 4)
        expect("and keeps it while windows open", same(away, vm.shot()) == 0 or pixel(vm.shot(), 21, 400) != BORDER)
        vm.run(f"timeout 5 chvt {vt}")
        back = settled(vm, lambda s: pixel(s, 21, 400) == BORDER or pixel(s, 1258, 400) == BORDER)
        n = differs(vm)
        expect("the screen comes back with what has changed", n == 0 and same(back, away) != 0, n)

        vm.run("hyprctl dispatch 'hl.dsp.exit()'; for i in $(seq 100); do kill -0 $pid 2>/dev/null || break; sleep 0.05; done")
        expect("it ends when it is told to", vm.run("wait $pid; echo $?").split()[-1] == "0", vm.run("cat /run/hl.log"))
        after = settled(vm, lambda s: pixel(s, 21, 400) != BORDER)
        expect("and gives the screen back", pixel(after, 21, 400) != BORDER)

        start(vm)
        open_foot(vm, "again", 1)
        shot = settled(vm, lambda s: pixel(s, 21, 400) == BORDER)
        expect("it can start again", pixel(shot, 21, 400) == BORDER)
        vm.run("kill -9 $pid; sleep 0.5; rm -rf /run/user/*")
        start(vm)
        expect("also after a crash", json.loads(vm.run("hyprctl -j monitors"))[0]["name"] == "Virtual-1")
    finally:
        vm.close()


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--gl", action=argparse.BooleanOptionalAction)
    o = a.parse_args()
    for gl in (False, True) if o.gl is None else (o.gl,):
        print("== with a GPU" if gl else "== without a GPU")
        test(gl)
    print("all passed")


if __name__ == "__main__":
    main()
