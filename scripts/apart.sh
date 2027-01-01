#!/bin/sh
# Runs a command in a sandbox with a runtime directory, a /tmp and a compositor of its own, for the scripts that compare with
# a C++ Hypoland: that one opens its window in there, and can not get to the seat, the screen or the session of this machine.
#
#     scripts/apart.sh scripts/compare_x11.py --ref ~/Work/hypoland/build/hypoland
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
if [ "${APART:-}" != yes ]; then
    exec bwrap --dev-bind / / --tmpfs /run --dir "/run/user/$(id -u)" --chmod 0700 "/run/user/$(id -u)" --tmpfs /tmp \
        --unshare-net --unshare-pid --proc /proc --die-with-parent \
        --unsetenv DISPLAY --unsetenv WAYLAND_DISPLAY --unsetenv DBUS_SESSION_BUS_ADDRESS --unsetenv HYPRLAND_INSTANCE_SIGNATURE \
        --setenv XDG_RUNTIME_DIR "/run/user/$(id -u)" --setenv TMPDIR /tmp --setenv APART yes --chdir "$PWD" "$0" "$@"
fi
mkdir -m 0700 "$XDG_RUNTIME_DIR/outside"
# the one outside is a copy, so that the build can change meanwhile
cp "$here/build/hypoland" /tmp/outside
XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR/outside" /tmp/outside --headless --size 1920x1080 2> /tmp/outside.log &
for _ in $(seq 100); do
    [ -S "$XDG_RUNTIME_DIR/outside/wayland-1" ] && break
    sleep 0.05
done
export WAYLAND_DISPLAY="$XDG_RUNTIME_DIR/outside/wayland-1"
status=0
"$@" || status=$?
kill %1 2> /dev/null || true
exit $status
