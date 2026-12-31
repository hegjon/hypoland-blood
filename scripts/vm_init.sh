#!/bin/bash
# The first process of the VM of vm.py: mounts what a system needs, starts udev and runs the lines that come in.
export PATH=/usr/bin HOME=/run/home XDG_RUNTIME_DIR=/run/user LANG=C.UTF-8
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev 2>/dev/null
mkdir -p /dev/pts /dev/shm
mount -t devpts devpts /dev/pts
mount -t tmpfs tmpfs /dev/shm
mount -t tmpfs tmpfs /run
mount -t tmpfs tmpfs /tmp
mkdir -p -m 700 "$HOME" "$XDG_RUNTIME_DIR"
exec > /dev/ttyS0 2>&1 < /dev/null

modprobe virtio_gpu
modprobe virtio_input
/usr/lib/systemd/systemd-udevd --daemon
udevadm trigger --action=add
udevadm settle --timeout=20
cd /run

stty -F /dev/ttyS1 raw -echo 115200
exec 3< /dev/ttyS1
printf '\n=== up\n'
while IFS= read -r line <&3; do
    eval "$line" 3<&-
    printf '\n=== done %s\n' $?
done
while :; do sleep 60; done
