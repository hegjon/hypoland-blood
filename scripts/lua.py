#!/usr/bin/env python3
"""Configs in Lua against the built binary, in a runtime directory of its own: modules, errors that must
not take the rest of a config with them, and code from hyprctl.

    blood build -o build/hypoland && scripts/lua.py
"""
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
FILES = {
    "main.lua": """
        local mine = require("mine")
        dofile(os.getenv("CONFIG_DIR") .. "/setup.lua")
        assert(require("mine") == mine, "loaded twice")
        hl.config({ general = { gaps_in = mine.gap // 2, gaps_out = 7, border_size = 3 } })
        hl.config({ general = { no_such = 1, border_size = 99 }, decoration = { rounding = 4 } })
        require("broken")
        require("throws")
        local ok, message = pcall(require, "missing")
        assert(not ok and message:find("module 'missing' not found", 1, true), message)
        require("deep.inner")
        assert(load("return 6 * 7")() == 42)
        local chunk, why = load("return +")
        assert(chunk == nil and type(why) == "string")
        hl.env("FROM_CONFIG", "caf\\u{e9}")
        assert(os.getenv("FROM_CONFIG") == "caf\\xc3\\xa9")
        hl.bind("SUPER + Q", hl.dsp.window.close())
        hl.gesture({ fingers = 3 })
        hl.on("hyprland.start", function()
          hl.exec_cmd("printf %s \\"$FROM_CONFIG\\" > started")
          hl.dispatch(hl.dsp.focus({ workspace = 3 }))
        end)
        local names = {}
        for name in io.popen("echo x >> runs; printf 'b\\\\na\\\\n'"):lines() do names[#names + 1] = name end
        table.sort(names)
        hl.exec_cmd("echo " .. table.concat(names) .. " >> executed")
        for line in io.open("setup.lua"):lines() do first = first or line end
        last = "reached"
    """,
    "mine.lua": "return { gap = 9 }",
    "setup.lua": "count = (count or 0) + 1\npackage.path = os.getenv('CONFIG_DIR') .. '/more/?.lua;' .. package.path",
    "broken.lua": "local x = = 1",
    "throws.lua": "error('on purpose')",
    "more/deep/inner.lua": "inner = ...",
}


def main():
    dir = pathlib.Path(tempfile.mkdtemp(prefix="hl-"))
    run = dir / "run"
    run.mkdir(mode=0o700)
    for name, text in FILES.items():
        (dir / name).parent.mkdir(parents=True, exist_ok=True)
        (dir / name).write_text(text)
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
    env.update(XDG_RUNTIME_DIR=str(run), CONFIG_DIR=str(dir))
    log = open(dir / "log", "w")
    server = subprocess.Popen([ROOT / "build/hypoland", "--headless", "--config", dir / "main.lua"], env=env, cwd=dir, stdout=log, stderr=log)
    try:
        end = time.time() + 5
        while not list(run.glob("hypr/*/.socket.sock")) or not (dir / "started").exists():
            assert server.poll() is None and time.time() < end, (dir / "log").read_text()
            time.sleep(0.02)
        env["HYPRLAND_INSTANCE_SIGNATURE"] = next(run.glob("hypr/*")).name

        def ctl(*args):
            return subprocess.run(["hyprctl", *args], env=env, capture_output=True, text=True, timeout=10).stdout.strip()

        time.sleep(0.1)
        errors = ctl("configerrors")
        text = (dir / "log").read_text()
        assert ctl("repl", "last") == "reached", text
        assert ctl("repl", "hl.get_config('general.gaps_in'), hl.get_config('general:gaps_out')") == "4\t7", text
        assert ctl("repl", "inner, count, first") == "deep.inner\t1\tcount = (count or 0) + 1"
        print("ok modules, dofile, load and files")

        for expected in ("general.no_such", "general.border_size': value 99 is more than the maximum of 20", "decoration.rounding",
                         'require("broken"): ', 'require("throws"): on purpose'):
            assert expected in errors, (expected, errors)
        assert len(errors.splitlines()) == 5, errors
        assert ctl("repl", "hl.get_config('general.border_size')") == "3"
        assert json.loads(ctl("-j", "configerrors")) == errors.splitlines()
        assert "not ported: hl.gesture\n" in text, text
        print("ok errors are told, and the rest of the config counts")

        assert (dir / "started").read_text() == "caf\u00e9" and json.loads(ctl("-j", "activeworkspace"))["id"] == 3
        assert (dir / "runs").read_text() == "x\n" and (dir / "executed").read_text() == "ab\n"
        print("ok commands run once, in the environment of the config")

        assert ctl("eval", "hl.config({ general = { gaps_in = 1 } })") == "ok"
        assert ctl("eval", "hl.config({ general = { gaps_in = -1 } })").startswith("error: error setting 'general.gaps_in'")
        assert ctl("eval", "for i = 1, 3 do hl.dispatch(hl.dsp.focus({ workspace = i })) end") == "ok"
        assert ctl("repl", "hl.get_active_workspace().id, hl.get_config('general.gaps_in')") == "3\t1"
        code = "hl.dispatch(hl.dsp.focus({ workspace = 5 })); print(hl.get_active_workspace().id)"
        assert ctl("repl", code) == "5", ctl("repl", code)
        assert ctl("dispatch", "function() hl.dispatch(hl.dsp.focus({ workspace = 6 })) end") == "ok"
        assert json.loads(ctl("-j", "activeworkspace"))["id"] == 6
        for code, reply in {
            "hl.dsp.focus({ direction = 'x' })": "error: hl.focus: invalid direction",
            "hl.dsp.window.close": "error: hl.dispatch: dispatcher factory supplied",
            "3": "error: hl.dispatch: expected a dispatcher",
            "workspace 3": "error: ",
            "hl.dsp.nope()": "error: ",
        }.items():
            assert ctl("dispatch", code).startswith(reply), (code, ctl("dispatch", code))
        assert ctl("repl", "tostring(hl.dsp.window.close())") == "HL.Dispatcher(close)"
        assert ctl("eval", "while true do end").startswith("error: ")
        assert ctl("repl", "1 + 1") == "2"
        assert ctl("repl", "hl.get_active_workspace().monitor.reserved.top, hl.get_active_monitor().width") == "0\t1920"
        print("ok eval, repl and dispatch, also with functions and loops without an end")

        (dir / "mine.lua").write_text("return { gap = 20 }")
        assert ctl("reload") == "ok"
        assert ctl("repl", "hl.get_config('general.gaps_in')") == "10" and ctl("configerrors") == errors
        (dir / "main.lua").write_text("hl.config({ general = { gaps_in = 2 } })\nx = = 1")
        assert ctl("reload") == "ok" and "main.lua" in ctl("configerrors"), ctl("configerrors")
        assert ctl("repl", "1") == "1" and json.loads(ctl("-j", "activeworkspace"))["id"] == 6
        print("ok reload")

        rss = lambda: int((pathlib.Path("/proc") / str(server.pid) / "status").read_text().split("VmRSS:")[1].split()[0])
        batch = "[[BATCH]]" + ";".join(["dispatch hl.dsp.focus({ workspace = 1 })"] * 300)

        def many():
            import socket
            for _ in range(10):
                s = socket.socket(socket.AF_UNIX)
                s.connect(str(next(run.glob("hypr/*/.socket.sock"))))
                s.sendall(batch.encode())
                assert s.makefile().read().count("ok") == 300
        many()
        before, start = rss(), time.time()
        many()
        took = time.time() - start
        assert rss() - before < 2000, f"{before} kB -> {rss()} kB"
        print(f"ok 3000 dispatches in {took:.2f} s, {rss()} kB")
    finally:
        server.send_signal(signal.SIGTERM)
        server.wait(5)
    assert server.returncode == 0
    shutil.rmtree(dir)


signal.alarm(120)
main()
