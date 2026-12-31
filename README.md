# Hypoland in Blood

A port of [Hypoland](https://github.com/hegjon/hypoland), a Wayland compositor in C++, to
[Blood](https://github.com/anomalyco/blood). It is a **tiling compositor in a window** of another one,
or without any output but screenshots: real clients connect, get tiled, are drawn and take keyboard and
mouse input, and the stock `hyprctl` drives it. It cannot drive a screen or input devices itself yet, so
it cannot be a desktop session.

    blood test
    blood build -o build/hypoland
    build/hypoland --config my.lua --exec foot

With `WAYLAND_DISPLAY` set it opens a window there, and closing that ends it. `--headless` goes without,
with `--size 1920x1080` for the size of the output. It prints the `WAYLAND_DISPLAY` and `HYPRLAND_INSTANCE_SIGNATURE` to use:

    WAYLAND_DISPLAY=wayland-2 HYPRLAND_INSTANCE_SIGNATURE=blood_... grim shot.png

`BLOOD_CPU=generic` builds for CPUs older than the build machine's.

## What is ported

| Here | C++ |
| --- | --- |
| `dwindle.blood` | `src/layout/algorithm/tiled/dwindle` |
| `server.blood` | windows, workspaces and focus from `src/desktop`, `src/state`, `src/config/shared/actions` |
| `seat.blood` | `src/managers/SeatManager.cpp`, `src/managers/input/InputManager.cpp`, `src/protocols/core/Seat.cpp` |
| `host.blood` | `subprojects/aquamarine/src/backend/Wayland.cpp`, with shared memory for dmabufs |
| `requests.blood` | `src/protocols`: core, xdg-shell, xdg-output, xdg-decoration, viewporter, wlr-screencopy |
| `ipc.blood` | `src/ipc/s1`: `clients`, `activewindow`, `workspaces`, `activeworkspace`, `monitors`, `cursorpos`, `version`, `dispatch`, `eval`, `--batch`, each also with `-j` |
| `call.blood`, `config.blood` | `hl.config({...})` and `hl.dsp.*(...)` with literal arguments. There is no Lua |
| `render.blood` | `src/render`, in software |
| `wire.blood`, `proto/` | libwayland and hyprwayland-scanner |
| `c/` | what Blood's std lacks: descriptors over sockets, client memory, signals |

The dispatchers: `focus`, `window.{close,move,swap}`, `layout`, `cursor.move`, `exec_cmd`, `exit`,
`no_op`. The options are in `config.blood`. Everything else answers with an error.

## What is not

Output on a screen (DRM/KMS), GPU rendering and client GPU buffers (dmabuf), so EGL and Vulkan
clients fall back or fail; libinput, so input only comes from the compositor outside; key binds, touch,
the clipboard, dragging, pointer locks and cursor themes; focus going to what ends up under the pointer
when the layout changes;
floating, fullscreen, pinned, grouped and special-workspace windows; the master, scrolling and
monocle layouts; layer-shell, so no bars or wallpapers; more than one output, scaling and
transforms; keeping popups on the screen; animations, blur, shadows and rounding; window and workspace rules; XWayland; session
lock; the event socket (`.socket2.sock`); plugins.

## Tests

- `blood test`: the units.
- `scripts/e2e.py`: foot, grim and hyprctl against the built binary, in a runtime directory of its
  own. Also malformed clients, descriptor leaks, idle CPU and clean exit.
- `scripts/nested.py`: the window, keyboard and mouse, in a compositor that is part of the test and
  strict about the protocol. foot runs inside and writes down what it gets.
- `scripts/fuzz.py`: many clients sending well-formed messages with random contents. The server must
  not end, hang or leak.
- `scripts/clients.py "firefox" "mpv ..."`: which clients get a window with something in it, with
  screenshots. These did on 2026-12-31: foot, Alacritty, kitty, imv, mpv (`--vo=wlshm`), Chromium,
  Firefox, Ladybird, Folio, Flea, a GTK 4 window and twelve of weston's demos.
- `scripts/compare.py`: runs a C++ Hypoland nested beside the port, sends both the same random
  dispatches, and compares every window's position and size, the focus, the workspace and the
  pointer after each one. Needs a Wayland session with Hypoland installed.

On 2026-12-31 the port and Hypoland 0.4.0 were the same through 200 runs of 100 random dispatches,
with `force_split` 0, 1 and 2, `preserve_split` on and off and `smart_split` on and off, on four
machines.

`proto/` is generated: `scripts/scan.py` rewrites it from the protocol XML.
