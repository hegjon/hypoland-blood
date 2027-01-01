#!/usr/bin/env python3
"""Starts clients one at a time and tells which of them get a window with something in it, and whether they
send it in GPU memory.

    scripts/clients.py [--software] [--x11] [--shots DIR] "weston-simple-shm" "firefox --new-instance" ...
"""
import os
import pathlib
import shlex
import signal
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent


def main():
    args, shots, options = sys.argv[1:], None, []
    if args[:1] == ["--software"]:
        options, args = args[:1], args[1:]
    x11 = args[:1] == ["--x11"]
    if x11:
        args = args[1:]
    if args[:1] == ["--shots"]:
        shots, args = pathlib.Path(args[1]), args[2:]
        shots.mkdir(parents=True, exist_ok=True)
    run = pathlib.Path(tempfile.mkdtemp(prefix="hl-"))
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
    env.update(XDG_RUNTIME_DIR=str(run), WAYLAND_DISPLAY="wayland-1", GDK_BACKEND="wayland", QT_QPA_PLATFORM="wayland", WAYLAND_DEBUG="1")
    if options:
        env.update(LIBGL_ALWAYS_SOFTWARE="1", GSK_RENDERER="cairo", QT_QUICK_BACKEND="software")
    log = open(run / "log", "w")
    server = subprocess.Popen([ROOT / "build/hypoland", "--headless", "--size", "1280x720", *options], env=env, stderr=log)
    time.sleep(0.5)
    env["HYPRLAND_INSTANCE_SIGNATURE"] = next(run.glob("hypr/*")).name
    theirs = dict(env)
    if x11:
        # as programs of Xwayland, which has to be found
        for lock in pathlib.Path("/tmp").glob(".X*-lock"):
            if int(lock.read_text()) == server.pid:
                theirs["DISPLAY"] = ":" + lock.name[2:-5]
        theirs.update(GDK_BACKEND="x11", QT_QPA_PLATFORM="xcb", SDL_VIDEODRIVER="x11")
        del theirs["WAYLAND_DISPLAY"]
    ctl = lambda *a: subprocess.run(["hyprctl", *a], env=env, capture_output=True, text=True, timeout=10).stdout

    for command in args:
        name = pathlib.Path(shlex.split(command)[0]).name
        out = open(run / f"{name}.out", "w+")
        client = subprocess.Popen(shlex.split(command), env=theirs, stdout=out, stderr=out, start_new_session=True)
        end, window = time.time() + 20, ""
        while time.time() < end and client.poll() is None and not window:
            time.sleep(0.2)
            window = next((l for l in ctl("clients").splitlines() if l.startswith("Window")), "")
        time.sleep(3 if window else 0)
        path = (shots or run) / f"{name}.ppm"
        subprocess.run(["grim", "-t", "ppm", path], env=env | {"WAYLAND_DEBUG": "0"}, check=True, timeout=10)
        px = path.read_bytes().split(b"\n", 3)[3]
        inside = {px[(y * 1280 + x) * 3:][:3] for y in range(40, 680, 4) for x in range(40, 1240, 4)}
        still = client.poll() is None
        out.seek(0)
        text = out.read()
        said = [l for l in text.splitlines() if l.strip() and not l.startswith("[")][-1:]
        gpu = "through Xwayland" if x11 else "GPU memory" if ".create_immed(" in text or ".created(" in text else "shared memory"
        print(f"{'ok  ' if window and still and len(inside) > 1 else 'FAIL'} {command}: {window or 'no window'}, {len(inside)} colours, {gpu}"
              + ("" if still else f", ended with {client.returncode}") + ("" if window and still else f": {said}"))
        try:
            os.killpg(client.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        client.wait()
        time.sleep(0.5)
        if server.poll() is not None:
            sys.exit(f"the server ended with {server.returncode}: {(run / 'log').read_text()}")
        left = ctl("clients").strip()
        if left:
            print(f"     windows left: {left.splitlines()[0]}")
    server.send_signal(signal.SIGTERM)
    print("server ended with", server.wait(5))


main()
