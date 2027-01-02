# Hypoland in Blood

A port of [Hypoland](https://github.com/hegjon/hypoland), a Wayland compositor in C++, to
[Blood](https://github.com/anomalyco/blood). It is a **tiling compositor in a window** of another one,
on a screen of its own, or without any output but screenshots: real clients connect, get tiled, are drawn
and take keyboard and mouse input, and the stock `hyprctl` drives it. On a screen of its own it has run
in a virtual machine and on four laptops with Intel graphics, from Bay Trail to Skylake, and much of a desktop
session is missing.

    blood test
    blood build -o build/hypoland
    build/hypoland --config my.lua --exec foot

With `WAYLAND_DISPLAY` set it opens a window there, and closing that ends it. Without, it takes the seat
through libseat and the first connected screen; `AQ_DRM_DEVICES` says which card. `--headless` goes without
either, with `--size 1920x1080` for the size of the output. It prints the `WAYLAND_DISPLAY` and `HYPRLAND_INSTANCE_SIGNATURE` to use:

    WAYLAND_DISPLAY=wayland-2 HYPRLAND_INSTANCE_SIGNATURE=blood_... grim shot.png

It draws with GLES2, on the GPU of the compositor outside or else the first that works, and says which at
the start. Without one, or with `--software`, it draws on the CPU, and clients can only use shared memory.

`BLOOD_CPU=generic` builds for CPUs older than the build machine's.

Programs for X11 run if `Xwayland` is installed. It starts with the first of them, on the first display that is free, which is
in the `DISPLAY` of what is started from here. `xwayland.enabled = false` turns that off.

## What is ported

| Here | C++ |
| --- | --- |
| `dwindle.blood` | `src/layout/algorithm/tiled/dwindle` |
| `server.blood` | windows, workspaces and focus from `src/desktop`, `src/state`, `src/config/shared/actions` |
| `seat.blood` | `src/managers/SeatManager.cpp`, `src/managers/input/InputManager.cpp`, `src/protocols/core/Seat.cpp` |
| `host.blood` | `subprojects/aquamarine/src/backend/Wayland.cpp`; frames go out as dmabufs, or in shared memory if there is no GPU |
| `drm.blood`, `c/drm.c` | `subprojects/aquamarine/src/backend`: the seat of `Session.cpp`; from `drm/` the choice of card, CRTC, plane and mode, and atomic commits |
| `input.blood`, `c/input.c` | the events of `Session.cpp`, `src/devices/IKeyboard.cpp`, and from `InputManager.cpp` the options of devices |
| `cursor.blood`, `arrow.blood` | `src/managers/XCursorManager.cpp`, `src/protocols/CursorShape.cpp`, and from `src/render/Renderer.cpp` when the cursor is hidden |
| `edid.blood` | `SDRMConnector::parseEDID` of aquamarine's `src/backend/drm/DRM.cpp`, and libdisplay-info |
| `floating.blood` | `src/layout/algorithm/floating/default/DefaultFloatingAlgorithm.cpp`, and from `src/layout/target/WindowTarget.cpp` what a client asks for |
| `fullscreen.blood` | `src/managers/fullscreen`, without the handler of the scrolling layout |
| `pinned.blood` | `pinWindow` in `src/config/shared/actions/ConfigActions.cpp`, and `ITarget::assignToSpace` |
| `drag.blood` | `src/layout/supplementary/DragController.cpp`, and snapping to edges from `src/layout/LayoutManager.cpp` |
| `virtual.blood` | `src/protocols/VirtualPointer.cpp` |
| `x11.blood`, `c/xwm.c` | `src/xwayland`, `src/protocols/XWaylandShell.cpp`, `src/desktop/view/window/X11Backend.cpp`, and what is for X11 in `Window.cpp`, `WindowTarget.cpp`, `FocusState.cpp` and `ViewHitTester.cpp` |
| `clipboard.blood` | `src/protocols/core/DataDevice.cpp` without dragging, `PrimarySelection.cpp`, `ExtDataDevice.cpp`, `DataDeviceWlr.cpp`, and the selections of `SeatManager.cpp` |
| `xclip.blood` | the clipboard and the primary selection between X11 and Wayland: `src/xwayland/XDataSource.cpp`, and `SXSelection` and `SXTransfer` of `XWM.cpp` |
| `layers.blood` | `src/protocols/LayerShell.cpp`, `src/desktop/view/LayerSurface.cpp`, and from `src/render/Renderer.cpp` where layers go |
| `popup.blood` | the positioner of `src/protocols/XDGShell.cpp` |
| `keys.blood` | `src/keybinds`, with the parts of `tests/keybinds` that apply |
| `requests.blood` | `src/protocols`: core, xdg-shell, xdg-output, xdg-decoration, viewporter, wlr-screencopy |
| `ipc.blood` | `src/ipc/s1`: `clients`, `activewindow`, `workspaces`, `activeworkspace`, `monitors`, `layers`, `cursorpos`, `binds`, `submap`, `version`, `--batch`, each also with `-j` |
| `script.blood`, `prelude.blood`, `config.blood` | `src/config/lua`: the config file, `eval`, `repl`, `dispatch`, `reload` and `configerrors` |
| `gpu.blood`, `c/gpu.c` | `src/render/OpenGL.cpp`: surfaces, borders and the background; `subprojects/aquamarine/src/allocator/GBM.cpp` |
| `render.blood` | what there is to draw, and drawing it on the CPU |
| `dmabuf.blood` | `src/protocols/LinuxDMABUF.cpp`, `src/protocols/types/DMABuffer.cpp` |
| `wire.blood`, `proto/` | libwayland and hyprwayland-scanner |
| `c/` | what Blood's std lacks: descriptors over sockets, client memory, signals; and libxkbcommon for the names of keys |

The config is Lua, run by Blood's own [lua](https://github.com/anomalyco/blood/tree/dev/pkg/lua) package.
That is 5.1 with a part of the libraries, where Hypoland has all of 5.5: `//` and the newer escapes in
strings are translated, and `require`, `dofile`, `load`, `package.path`, `os.getenv`, and `io.open` and
`io.popen` for reading are there. `goto`, `<const>`, bit operators, coroutines and writing files are not. A
file that is new to a run makes the config start over, so what it starts or sets waits until it has come
to its end. Omarchy's config of 72 modules loads in about 0.1 s.

Functions of `hl` that are not ported do nothing, and are listed at the start. Without `--config` no file
is read, also not `~/.config/hypr/hyprland.lua`.

The dispatchers: `focus`, `window.{close,float,fullscreen,fullscreen_state,center,move,swap,resize,drag,cycle_next,bring_to_top,alter_zorder,pin}`,
`layout`, `submap`, `cursor.move`, `exec_cmd`, `reload_config`, `exit`, `no_op`. The options are in `config.blood`.
Everything else answers with an error.

`hl.bind` takes every flag: chords, sides of modifiers, release, repeating, long presses, click and drag,
the wheel, submaps and `catchall`. `resolve_binds_by_sym` is not there, so symbols are those of the first
layout, and `locked`, `dont_inhibit` and `allow_input_capture` are only listed, as there is nothing yet that
they make a difference to. The compositor outside comes first: keys that it binds itself do not get here.
It also has the keymap and the options of mice then; `input.kb_*`, `input.touchpad` and the like are for a screen of
its own, where Ctrl+Alt+F1 to F12 switch consoles.

## What is not

On a screen: more than one, screens that come and go, a plane for the cursor, so moving it draws a frame, choosing
the mode, gamma,
HDR and VRR, showing a client's buffer directly, and frames for a card from the GPU of another; a card without
atomic commits. Explicit sync, YUV buffers, screenshots into GPU memory and drawing only
what has changed; gestures, tablets, lid switches, options for one device (`hl.device`), a state for each keyboard
and `emulate_discrete_scroll`; touch,
dragging things from one window to another, pointer locks and themes of hyprcursor; focus going to what ends up under the pointer
when the layout changes;
resizing windows at their borders; grouped and special-workspace windows; the master, scrolling and
monocle layouts; more than one output, scaling and
transforms; layer rules; animations, blur, shadows and rounding; window and workspace rules; session
lock; of X11, dragging between it and Wayland, pings, and its options for scaling; the event socket (`.socket2.sock`); plugins.

## Tests

- `blood test`: the units.
- `scripts/e2e.py`: foot, grim and hyprctl against the built binary, in a runtime directory of its
  own. Also malformed clients, descriptor leaks, idle CPU and clean exit.
- `scripts/nested.py`: the window, keyboard and mouse, in a compositor that is part of the test and
  strict about the protocol. foot runs inside and writes down what it gets.
- `scripts/binds.py`: key binds in that same compositor: which run, and which keys foot still gets.
- `scripts/gpu.py`: that the GPU draws what the CPU does, clients that use EGL and Vulkan, wrong dmabufs, and
  frames going out both ways, in a window of another one of these.
- `scripts/layers.py`: bars, wallpapers and launchers: where they go, what they reserve, their popups, and
  who has the keyboard. Most are made by hand with `scripts/wl.py`; quickshell and slurp are tried if they are here.
- `scripts/screen.py`: a screen of its own, in a virtual machine with this machine's kernel and files
  (`scripts/vm.py`), with a GPU and without: that it shows what our screenshots do, switching consoles, and
  ending and starting again. Needs qemu, virtiofsd, KVM and seatd, but no root.
- `scripts/input.py`: the keyboard, mouse and tablet of such a machine: what arrives in foot, layouts, binds,
  options, and that keys for another console stay there.
- `scripts/cursor.py`: the cursor in screenshots that ask for it: themes, shapes, animations, a client's own
  picture, `setcursor` and hiding it.
- `scripts/edid.py`: the names in broken and odd EDIDs, compared with libdisplay-info.
- `scripts/floating.py`: dialogs, sizes that a client insists on, what is on top, and where floating windows go.
- `scripts/fullscreen.py`: fullscreen and maximized windows, by dispatchers and as clients ask for it: what is above them, what
  has the focus, and where everything is afterwards.
- `scripts/pinned.py`: pinned windows: that they stay on the screen and above all others, the focus, fullscreen, and dialogs.
- `scripts/x11.py`: X11 windows, made by hand with `scripts/x.py`: Xwayland starting, ending and coming back, sizes, dialogs,
  menus, the focus, what programs ask for, and closing them.
- `scripts/clipboard.py`: copying and pasting, with programs made by hand in `scripts/copier.py`, wl-clipboard and foot: the clipboard
  and the primary selection, programs that watch both, and X11 in both directions, also in parts and when Xwayland ends.
- `scripts/drag.py`: moving and resizing windows with the pointer, by binds and as clients ask for it, with a virtual pointer.
- `scripts/lua.py`: configs with modules, errors and commands, and Lua from hyprctl.
- `scripts/fuzz.py`: many clients sending well-formed messages with random contents. The server must
  not end, hang or leak.
- `scripts/clients.py "firefox" "mpv ..."`: which clients get a window with something in it, with
  screenshots, and whether they send it in GPU memory. Alacritty, mpv with OpenGL and Vulkan, vkcube and
  Chromium do. With `--software`, these got a window on 2026-12-31: foot, Alacritty, kitty, imv, mpv (`--vo=wlshm`), Chromium,
  Firefox, Ladybird, Folio, Flea, a GTK 4 window and twelve of weston's demos. With `--x11` they run on Xwayland: xeyes, glxgears,
  eglgears, vkcube, Alacritty, a GTK dialog, mpv, Chromium, VS Code and LibreOffice did on 2027-01-01.
- `scripts/compare.py`: runs a C++ Hypoland nested beside the port, sends both the same random
  dispatches, and compares every window's position and size, the focus, the workspace and the
  pointer after each one. Needs a Wayland session with Hypoland installed. It leaves out going to the last
  window where a closed one is in the way: Hypoland 0.4.0 keeps the window that was closed last in its
  history, so that does nothing there, while the port goes to the last one that is still open. It also leaves out swapping a
  floating window with a fullscreen tiled one, after which 0.4.0 has the workspace covered by a window that is not
  fullscreen, until that closes. The port ends fullscreen first. And while a pinned window that was sent to a hidden
  workspace is back because it got the focus, it leaves out tiling and swapping windows, fullscreen and placing that
  one: 0.4.0 still has that window in the layout of the other workspace then, and crashes when it is tiled. Tiling a
  pinned window below a fullscreen one is left out too, as 0.4.0 goes on saying that it is visible.
- `scripts/compare_layers.py`: opens, changes and closes the same random layers and windows on both, and
  compares after each step where they are, what is reserved, the focus, and the sizes that were asked for.
- `scripts/compare_pinned.py`: takes both through the same steps with pinned windows that have dialogs, or ask to be
  maximized themselves, and compares as `compare.py` does.
- `scripts/compare_binds.py`: gives both the same random binds and, from a virtual keyboard, the same keys,
  and compares after each key which binds ran and the submap, and in the end what foot was typed.
- `scripts/compare_mouse.py`: gives both the same random movements, clicks, moves and resizes from a virtual pointer,
  between random dispatches and in the middle of them, with random options, and compares as `compare.py` does. It leaves
  out carrying a fullscreen window to another workspace: 0.4.0 shows it where it was until the next movement. It also
  does not send pinned windows to a hidden workspace, as 0.4.0 can not drag them after that.
- `scripts/compare_x11.py`: gives both the same random X11 windows, requests of their programs, dispatches, movements and
  clicks, and compares after each step what hyprctl says and what the X server does: places, states, the focus and the lists of
  windows. What it leaves out, each with its reason, are places where 0.4.0 loses track of a window: a menu that moves itself while
  its workspace is hidden is in the layout of one workspace and on the other; one that closes below a fullscreen window does
  not take input when it is shown again; and when a program ends the fullscreen state of a window that is maximized too or is
  below another one, others stay covered by nothing or a tile keeps the size of the screen.
- `scripts/compare_clipboard.py`: the same Wayland and X11 programs copy, paste, get the focus and the pointer, and end at random
  on both, and what each of them is told and gets is compared after each step. One X11 program pastes at a time: with several,
  0.4.0 can give one what another asked for, and forgets the rest of a part that a slow reader did not take. The port does not.
- `scripts/apart.sh COMMAND`: a sandbox for the scripts that compare, with a headless one of these as the session outside. In there the
  C++ one can not get to the seat or the session of the machine, and many can run at once. It needs bubblewrap. Only
  `compare_binds.py` does not work in there.

On 2026-12-31 the port and Hypoland 0.4.0 were the same through 200 runs of 100 random dispatches,
with `force_split` 0, 1 and 2, `preserve_split` on and off and `smart_split` on and off, on four
machines.

`proto/` is generated: `scripts/scan.py` rewrites it from the protocol XML.
