#!/usr/bin/env python3
"""Tests of input.blood with the keyboard, mouse and tablet of a virtual machine.

    python3 scripts/input.py

A program in foot writes down what it gets, and hyprctl tells where the pointer is. No real device is touched, see
vm.py.
"""

import json
import time

import screen
from screen import expect
from vm import Vm

CONFIG = """
hl.config({ general = { gaps_in = 5, gaps_out = 20, border_size = 3 }, input = { kb_layout = "us,no", kb_options = "grp:caps_toggle", accel_profile = "flat" } })
hl.bind("SUPER + 2", hl.dsp.focus({ workspace = 2 }))
hl.bind("SUPER + 1", hl.dsp.focus({ workspace = 1 }))
hl.bind("SUPER + mouse_down", hl.dsp.focus({ workspace = 3 }))
"""


class Hands:
    def __init__(self, vm):
        self.vm = vm

    def send(self, *events):
        self.vm.qmp("input-send-event", events=list(events))
        time.sleep(0.03)

    def key(self, name, down):
        self.send({"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": name}}})

    def tap(self, *names):
        """The last one while the others are down."""
        for n in names:
            self.key(n, True)
        for n in reversed(names):
            self.key(n, False)

    def type(self, text):
        for c in text:
            self.tap({" ": "spc", "\n": "ret", ";": "semicolon"}.get(c, c))

    def button(self, name, down):
        self.send({"type": "btn", "data": {"down": down, "button": name}})

    def click(self, name="left"):
        self.button(name, True)
        self.button(name, False)

    def move(self, dx, dy):
        self.send({"type": "rel", "data": {"axis": "x", "value": dx}}, {"type": "rel", "data": {"axis": "y", "value": dy}})

    def point(self, x, y, size=(1280, 800)):
        """With the tablet, which says where it is and not how far it moved."""
        self.send(*({"type": "abs", "data": {"axis": a, "value": round(v * 0x7FFF / n)}} for a, v, n in zip("xy", (x, y), size)))


def eventually(vm, command, wanted, secs=5):
    end = time.time() + secs
    while True:
        got = vm.run(command, ok=False).strip()
        if wanted(got) or time.time() > end:
            return got
        time.sleep(0.05)


def pos(vm):
    return tuple(int(n) for n in vm.run("hyprctl cursorpos").split()[-2:] for n in [n.strip(",")])


def near(a, b, by=1):
    return abs(a[0] - b[0]) <= by and abs(a[1] - b[1]) <= by


def workspace(vm):
    return json.loads(vm.run("hyprctl -j activeworkspace"))["id"]


def foot(vm, command, windows):
    vm.run(f"foot sh -c '{command}' > /run/foot.log 2>&1 &")
    vm.run(f"for i in $(seq 100); do [ $(hyprctl clients | grep -c '^Window') = {windows} ] && break; sleep 0.05; done; sleep 0.3")


def main():
    vm = Vm(False)
    try:
        hands = Hands(vm)
        vm.run("export LIBSEAT_BACKEND=seatd; seatd -g root > /run/seatd.log 2>&1 & sleep 0.3")
        vm.run("base64 -d > /run/test.lua <<< " + __import__("base64").b64encode(CONFIG.encode()).decode())
        screen.start(vm)
        log = vm.run("cat /run/hl.log")
        expect("the devices are there", "input" not in log and "keyboard layout" not in log, log)

        foot(vm, "cat > /run/typed", 1)
        hands.type("hello world\n")
        got = eventually(vm, "cat /run/typed", lambda t: t == "hello world")
        expect("keys arrive", got == "hello world", repr(got))
        hands.key("shift", True)
        hands.type("ab")
        hands.key("shift", False)
        hands.type("c\n")
        got = eventually(vm, "tail -1 /run/typed", lambda t: t == "ABc")
        expect("with modifiers", got == "ABc", repr(got))
        hands.tap("caps_lock")
        hands.type(";\n")
        got = eventually(vm, "tail -1 /run/typed", lambda t: t == "ø")
        expect("the layout is the one of the config, and the second one too", got == "ø", repr(got))
        hands.tap("caps_lock")

        hands.point(640, 400)
        expect("the pointer goes where a tablet says", near(pos(vm), (640, 400), 2), pos(vm))
        x, y = pos(vm)
        hands.move(30, -20)
        expect("a mouse moves it from there", near(pos(vm), (x + 30, y - 20)), (pos(vm), (x, y)))
        hands.move(-5000, 5000)
        expect("not off the screen", near(pos(vm), (0, 799)), pos(vm))

        hands.tap("meta_l", "2")
        expect("a bind runs", workspace(vm) == 2, workspace(vm))
        hands.tap("meta_l", "1")
        expect("and back", workspace(vm) == 1, workspace(vm))
        hands.type("x\n")
        got = eventually(vm, "tail -1 /run/typed", lambda t: t == "x")
        expect("its keys did not reach the window", got == "x", repr(got))

        # a new window goes to the side the pointer is on
        hands.point(960, 400)
        # what a terminal says about the mouse: button, column, row
        foot(vm, 'stty raw -echo; printf "\\033[?1000h\\033[?1006h"; cat -v > /run/mouse', 2)
        hands.point(970, 400)
        hands.click()
        got = eventually(vm, "cat /run/mouse", lambda t: t.endswith("m"))
        expect("a click arrives", got.count("^[[<0;") == 2 and got.endswith("m"), repr(got))
        hands.click("right")
        got = eventually(vm, "cat /run/mouse", lambda t: "[<2;" in t and t.endswith("m"))
        expect("and which button it was", got.count("^[[<2;") == 2, repr(got))
        hands.click("wheel-down")
        got = eventually(vm, "cat /run/mouse", lambda t: "[<65;" in t)
        expect("and the wheel", "^[[<65;" in got and "^[[<64;" not in got, repr(got))
        # `binds.scroll_event_delay`
        time.sleep(0.4)
        hands.key("meta_l", True)
        hands.click("wheel-down")
        hands.key("meta_l", False)
        expect("a bind to the wheel runs", workspace(vm) == 3, workspace(vm))
        hands.tap("meta_l", "1")

        vm.run("hyprctl eval 'hl.config({ input = { left_handed = true } })'")
        vm.run(": > /run/mouse")
        hands.point(960, 400)
        hands.click()
        got = eventually(vm, "cat /run/mouse", lambda t: t.endswith("m"))
        expect("options change devices that are there", "[<2;" in got and "[<0;" not in got, repr(got))
        vm.run("hyprctl eval 'hl.config({ input = { left_handed = false } })'")

        # Ctrl+Alt+F2 and back
        vt = vm.run("cat /sys/class/tty/tty0/active").split()[-1]
        other = "2" if vt != "tty2" else "3"
        hands.point(320, 400)
        hands.type("before\n")
        hands.tap("ctrl", "alt", f"f{other}")
        got = eventually(vm, "cat /sys/class/tty/tty0/active", lambda t: t == f"tty{other}")
        expect("the keys switch the console", got == f"tty{other}", got)
        hands.type("away\n")
        hands.point(100, 100)
        vm.run(f"timeout 5 chvt {vt.removeprefix('tty')}")
        eventually(vm, "cat /sys/class/tty/tty0/active", lambda t: t == vt)
        time.sleep(0.5)
        hands.type("after\n")
        got = eventually(vm, "tail -1 /run/typed", lambda t: t == "after")
        expect("keys arrive again after that", got == "after", repr(vm.run("cat -A /run/typed")))
        expect("and none that was for the other console", "away" not in vm.run("cat /run/typed"))
        hands.point(500, 300)
        expect("the pointer too", near(pos(vm), (500, 300), 2), pos(vm))

        # whether it is there is in the difference between two screenshots
        def cursor():
            vm.run("grim -t ppm /run/a.ppm; grim -c -t ppm /run/b.ppm")
            return vm.run("cmp -s /run/a.ppm /run/b.ppm; echo $?").split()[-1] == "1"

        expect("the cursor is shown", cursor())
        vm.run("hyprctl eval 'hl.config({ cursor = { hide_on_key_press = true } })'")
        hands.type("z")
        expect("a key hides it", not cursor())
        hands.move(5, 5)
        expect("and a movement brings it back", cursor())
        vm.run("hyprctl eval 'hl.config({ cursor = { hide_on_key_press = false, inactive_timeout = 0.5 } })'")
        time.sleep(1.2)
        expect("it hides after a while", not cursor())
        hands.move(-5, -5)
        expect("until it moves", cursor())
        vm.run("hyprctl eval 'hl.config({ cursor = { inactive_timeout = 0 } })'")
        hands.type("\n")

        vm.run("hyprctl eval 'hl.config({ input = { kb_layout = \"nonsense\" } })'")
        time.sleep(0.2)
        hands.type("us\n")
        got = eventually(vm, "tail -1 /run/typed", lambda t: t == "us")
        log = vm.run("cat /run/hl.log")
        expect("a layout that does not exist is reported, and us used", got == "us" and "Invalid keyboard layout" in log, (got, log))
        expect("it still runs", vm.run("kill -0 $pid; echo $?").split()[-1] == "0")
    finally:
        vm.close()
    print("all passed")


if __name__ == "__main__":
    main()
