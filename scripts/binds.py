#!/usr/bin/env python3
"""Key binds in build/hypoland, in the compositor of nested.py: which run when, and which keys clients
still get.

    blood build -o build/hypoland && scripts/binds.py
"""
import json
import signal
import time

import nested

CODES = dict(zip("1234567890", range(2, 12)))
for row, first in ("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44):
    CODES.update(zip(row, range(first, first + len(row))))
CODES.update({"esc": 1, "tab": 15, "\n": 28, "space": 57, "f1": 59, "left": 105, "right": 106})
# key, then the bit in XKB's mask
MODIFIERS = {
    "ctrl": (29, 4), "ctrl_r": (97, 4), "shift": (42, 1), "shift_r": (54, 1), "alt": (56, 8), "super": (125, 64), "super_r": (126, 64),
}
CODES.update({name: code for name, (code, _) in MODIFIERS.items()})

CONFIG = """
fired = ""
function note(what) return function() fired = fired .. what .. " " end end
function took() local all = fired; fired = ""; return all end
hl.config({ input = { repeat_delay = 200, repeat_rate = 20, follow_mouse = 0 } })
hl.bind("SUPER + Q", note("q"), { description = "a \\"q\\"" })
"""


class Keyboard:
    """Presses keys as a keyboard does: the key, then the modifiers it leaves behind."""

    def __init__(self, host):
        self.host, self.down, self.locked = host, [], 0
        host.event("wl_keyboard", "enter", host.next_serial(), host.window["surface"], b"")
        self.modifiers()

    def modifiers(self):
        mask = 0
        for name in self.down:
            mask |= MODIFIERS.get(name, (0, 0))[1]
        self.host.event("wl_keyboard", "modifiers", self.host.next_serial(), mask, 0, self.locked, 0)

    def key(self, name, down):
        self.down.append(name) if down else self.down.remove(name)
        self.host.event("wl_keyboard", "key", self.host.next_serial(), nested.now(), CODES[name], int(down))
        if name in MODIFIERS:
            self.modifiers()

    def press(self, *names):
        for name in names:
            self.key(name, True)

    def release(self, *names):
        for name in names or self.down[::-1]:
            self.key(name, False)

    def tap(self, *names):
        self.press(*names)
        self.release(*names[::-1])


def main():
    s = nested.Session(800, 600)
    host = s.host
    (s.dir / "main.lua").write_text(CONFIG)
    keys = Keyboard(host)
    typed = lambda: (s.dir / "typed").read_text() if (s.dir / "typed").exists() else ""

    def took():
        s.pass_time(0.05)
        return s.ctl("repl", "took()").split()

    def lua(code):
        reply = s.ctl("eval", code)
        assert reply == "ok", (code, reply)

    def expect(what, wanted):
        got = took()
        assert got == wanted.split(), f"{what}: {got} instead of {wanted.split()}\n{(s.dir / 'log').read_text()}"

    lua(CONFIG)
    s.foot("one", "aa0000", "stty raw -echo; exec cat > typed")
    s.pass_time(0.3)

    keys.tap("super", "q")
    keys.tap("super_r", "q")
    keys.tap("q")
    keys.tap("super", "shift", "q")
    keys.locked = 16 | 2
    keys.modifiers()
    keys.tap("super", "q")
    keys.locked = 0
    keys.modifiers()
    expect("SUPER + Q", "q q q")
    s.wait(lambda: typed() == "qQ", "the keys that are not bound")
    print("ok a bind takes its key, with Num Lock and Caps Lock too, and others go to the client")

    bind = s.json("binds")
    assert len(bind) == 1 and (bind[0]["modmask"], bind[0]["key"], bind[0]["description"]) == (64, "Q", 'a "q"'), bind
    assert "\n\tmodmask: 64\n" in s.ctl("binds") and s.ctl("binds").startswith("bind\n\tflags: \n")
    lua('b = hl.bind("SUPER + W", note("w"), { repeating = true, locked = true })')
    assert s.ctl("repl", "b.key, b.modmask, b.locked, b.release, b.enabled, b.nope") == "W\t64\ttrue\tfalse\ttrue\tnil"
    assert "flags: locked, repeat\n" in s.ctl("binds")
    lua("b:set_enabled(false)")
    keys.tap("super", "w")
    lua("b:set_enabled(true)")
    keys.tap("super", "w")
    expect("disabled, then enabled", "w")
    lua("b:remove()")
    assert s.ctl("repl", "tostring(b), b.key") == "HL.Keybind(expired)\tnil" and len(s.json("binds")) == 1
    lua('hl.unbind("super+q")')
    keys.tap("super", "q")
    expect("unbound", "")
    print("ok hyprctl binds, set_enabled, remove and unbind")

    for code, reply in {
        'hl.bind("SUPER", note("x"))': "A bind requires a trigger",
        'hl.bind("SUPER + Nope", note("x"))': "Unknown key: Nope",
        'hl.bind("Q", 3)': "hl.bind: expected a dispatcher",
        'hl.bind("Q", hl.dsp.window.close)': "hl.bind: dispatcher factory supplied",
        'hl.bind("Q", note("x"), { repeating = true, release = true })': "incompatible with repeat",
        'hl.bind("catchall", note("x"))': "only allowed in submaps",
        'hl.is_key_down("Enter")': 'did you mean "Return"?',
        'hl.dispatch(hl.dsp.submap("nope"))': "submap doesn't exist",
    }.items():
        assert reply in s.ctl("eval", code), (code, s.ctl("eval", code))
    assert s.json("binds") == []
    print("ok wrong binds are refused")

    lua('hl.bind("SUPER + R", note("up"), { release = true }); hl.bind("SUPER + SUPER_L", note("menu"), { release = true })')
    keys.press("super", "r")
    expect("before the release", "")
    keys.release("r", "super")
    expect("the release", "up")
    keys.press("super", "r")
    keys.release("super", "r")
    expect("the release, with SUPER up first", "")
    keys.tap("super")
    expect("SUPER alone", "menu")
    lua('hl.unbind("all"); hl.bind("SUPER + R", note("again"), { repeating = true }); hl.bind("SUPER + L", note("long"), { long_press = true })')
    keys.press("super", "r")
    s.pass_time(0.12)
    assert took() == ["again"]
    s.pass_time(0.4)
    keys.release("r")
    n = len(took())
    assert 5 <= n <= 12, f"{n} repeats in half a second"
    s.pass_time(0.2)
    expect("nothing after the release", "")
    keys.tap("l")
    expect("too short", "")
    keys.press("l")
    s.pass_time(0.35)
    keys.release()
    expect("long", "long")
    print("ok release, repeating and long_press")

    lua('hl.unbind("all"); hl.bind("SUPER + A", note("a")); hl.bind("SUPER + A + B", note("ab")); hl.bind("SUPER + B", note("b"))')
    keys.tap("super", "a", "b")
    expect("the chord", "ab")
    keys.tap("super", "a")
    expect("its first key alone, when it goes up", "a")
    keys.tap("super", "b")
    expect("its last key alone", "b")
    print("ok chords")

    lua("""hl.unbind("all")
        hl.bind("SUPER + S", hl.dsp.submap("size"))
        hl.bind("SUPER + U", note("everywhere"), { submap_universal = true })
        hl.define_submap("size", function()
          hl.bind("H", note("h")); hl.bind("escape", hl.dsp.submap("reset")); hl.bind("catchall", note("any"))
        end)
        hl.define_submap("once", "reset", function() hl.bind("H", note("once")) end)""")
    before = typed()
    keys.tap("h")
    s.wait(lambda: typed() == before + "h", "h outside of the submap")
    keys.tap("super", "s")
    assert s.ctl("submap") == "size" and s.ctl("repl", "hl.get_current_submap()") == "size"
    keys.tap("h")
    keys.tap("x")
    keys.tap("super", "u")
    keys.tap("esc")
    assert s.ctl("submap") == "default" and s.json("submap") == "default"
    got = took()
    assert got.count("h") == 1 and "any" in got and got[-1] == "everywhere", got
    assert typed() == before + "h", "the client got keys of a submap"
    lua('hl.dispatch(hl.dsp.submap("once"))')
    keys.tap("h")
    keys.tap("x")
    s.wait(lambda: typed() == before + "hx", "x after the submap")
    expect("a submap for one key", "once")
    print("ok submaps, with catchall and reset")

    lua("""hl.unbind("all")
        hl.bind("Z", note("z"), { non_consuming = true })
        hl.bind("X", function() note("x")(); return { ok = true, pass_event = true } end)
        hl.bind("C", function() error("oops") end)
        hl.bind("V", function() hl.unbind("all") end)""")
    before = typed()
    for k in "zxcvx":
        keys.tap(k)
    s.wait(lambda: typed() == before + "zxx", "the keys that go on to the client")
    expect("those binds", "z x")
    assert "error in keybind lambda" in s.ctl("configerrors") and "oops" in (s.dir / "log").read_text()
    print("ok keys that go on to clients, errors, and binds that unbind")

    keys.press("a")
    assert s.ctl("repl", 'hl.is_key_down("a"), hl.is_key_down(38), hl.is_key_down("b")') == "true\ttrue\tfalse"
    keys.release()
    s.foot("two", "00aa00", "printf '\\033[?1003h\\033[?1006h'; stty raw -echo; exec cat > mouse")
    lua("""hl.bind("SUPER + mouse:272", note("click")); hl.bind("SUPER + mouse_down", note("down")); hl.bind("SUPER + mouse_up", note("up"))
        hl.config({ binds = { scroll_event_delay = 50 } })""")
    x, y, w, h = s.place("two")
    host.enter(x + 100, y + 100)
    keys.press("super")
    host.button(1)
    host.button(0)
    host.wheel(1)
    s.pass_time(0.1)
    host.wheel(-1)
    expect("the mouse", "click down up")
    keys.release()
    mouse = lambda: (s.dir / "mouse").read_text()
    assert "\x1b[<0;" not in mouse() and "\x1b[<6" not in mouse(), "the client got a click or the wheel"
    s.pass_time(0.1)
    host.button(1)
    host.button(0)
    s.wait(lambda: "\x1b[<0;" in mouse(), "a click without SUPER")
    print("ok binds on buttons and the wheel")

    # what Omarchy binds: windows and workspaces
    lua("""hl.unbind("all")
        hl.bind("SUPER + LEFT", hl.dsp.focus({ direction = "l" })); hl.bind("SUPER + RIGHT", hl.dsp.focus({ direction = "r" }))
        hl.bind("SUPER + SHIFT + LEFT", hl.dsp.window.swap({ direction = "l" })); hl.bind("SUPER + W", hl.dsp.window.close())
        hl.bind("SUPER + code:20", hl.dsp.window.resize({ x = -100, y = 0, relative = true }))
        hl.bind("ALT + TAB", hl.dsp.window.cycle_next()); hl.bind("SUPER + TAB", hl.dsp.focus({ workspace = "m+1" }))
        hl.bind("SUPER + CTRL + TAB", hl.dsp.focus({ workspace = "previous_per_monitor" }))
        for n = 1, 9 do
          hl.bind("SUPER + code:" .. n + 9, hl.dsp.focus({ workspace = n }))
          hl.bind("SUPER + SHIFT + code:" .. n + 9, hl.dsp.window.move({ workspace = n }))
        end""")
    CODES["minus"] = 12
    shown = lambda: s.json("activeworkspace")["id"]
    s.ctl("dispatch", 'hl.dsp.focus({ window = "title:one" })')
    for combination, ready in [
        (("super", "right"), lambda: s.active() == "two"), (("super", "left"), lambda: s.active() == "one"),
        (("alt", "tab"), lambda: s.active() == "two"), (("super", "shift", "left"), lambda: s.place("two")[0] < s.place("one")[0]),
        (("super", "shift", "3"), lambda: shown() == 3 and s.active() == "two"), (("super", "tab"), lambda: shown() == 1),
        (("super", "ctrl", "tab"), lambda: shown() == 3), (("super", "shift", "1"), lambda: shown() == 1),
    ]:
        keys.tap(*combination)
        s.wait(ready, " + ".join(combination))
    was = s.place("two")[2]
    keys.tap("super", "minus")
    s.wait(lambda: abs(s.place("two")[2] - was) == 100, "the new size")
    keys.tap("super", "w")
    s.wait(lambda: [c["title"] for c in s.json("clients")] == ["one"], "the window to close")
    print("ok binds for windows and workspaces")

    lua('hl.unbind("all"); hl.bind("SUPER + R", note("held"), { repeating = true })')
    keys.press("super", "r")
    s.pass_time(0.3)
    host.event("wl_keyboard", "leave", host.next_serial(), host.window["surface"])
    took()
    s.pass_time(0.3)
    expect("a repeating bind after the keyboard left", "")
    keys.down.clear()
    host.event("wl_keyboard", "enter", host.next_serial(), host.window["surface"], b"")
    keys.modifiers()
    keys.tap("super", "r")
    expect("and when it is back", "held")
    print("ok nothing repeats when the keyboard goes elsewhere")

    host.event("xdg_toplevel", "close")
    assert s.server.wait(5) == 0, (s.dir / "log").read_text()
    s.end()


if __name__ == "__main__":
    signal.alarm(120)
    main()
