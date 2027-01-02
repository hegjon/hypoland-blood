#!/usr/bin/env python3
"""Writes proto/*.blood from Wayland protocol XML, as hyprwayland-scanner does for the C++.

Every interface becomes an enum of its requests with a `decode`, one function per event that
appends the message to a client's `Out`, and constants for its name, version and enum values.
proto/client.blood is the other way round, events to read and requests to send, for what the
compositor needs to be a client of the one it runs in.

    scripts/scan.py [--check]
"""
import pathlib
import re
import sys
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
SEARCH = [
    pathlib.Path.home() / "Work/hypoland/protocols",
    pathlib.Path("/usr/share/hyprland-protocols"),
    pathlib.Path("/usr/share/wayland-protocols"),
    pathlib.Path("/usr/share/wayland"),
]
PROTOCOLS = [
    "wayland",
    "xdg-shell",
    "xdg-output-unstable-v1",
    "xdg-decoration-unstable-v1",
    "viewporter",
    "linux-dmabuf-v1",
    "cursor-shape-v1",
    "wlr-layer-shell-unstable-v1",
    "wlr-virtual-pointer-unstable-v1",
    "wlr-screencopy-unstable-v1",
    "xwayland-shell-v1",
    "primary-selection-unstable-v1",
    "ext-data-control-v1",
    "wlr-data-control-unstable-v1",
]
CLIENT = {
    "wayland": ["wl_display", "wl_registry", "wl_callback", "wl_compositor", "wl_shm", "wl_shm_pool", "wl_buffer",
                "wl_surface", "wl_seat", "wl_pointer", "wl_keyboard"],
    "xdg-shell": ["xdg_wm_base", "xdg_surface", "xdg_toplevel"],
    "linux-dmabuf-v1": ["zwp_linux_dmabuf_v1", "zwp_linux_buffer_params_v1", "zwp_linux_dmabuf_feedback_v1"],
    "cursor-shape-v1": ["wp_cursor_shape_manager_v1", "wp_cursor_shape_device_v1"],
}
KEYWORDS = set(
    "as break catch const continue defer else ensures enum errdefer extern fail fails false fn for from if impl in "
    "is layer let linear loop match move mut namespace needs priv provide pub recur region requires return self "
    "service shareable struct test trait true try type view where while".split()
)
W = "hypoland.wire."
GET = {
    "int": ("i32", "get_i32(mut r)?"),
    "uint": ("u32", "get_u32(mut r)?"),
    "fixed": ("f64", "get_fixed(mut r)?"),
    "object": ("u32", "get_u32(mut r)?"),
    "new_id": ("u32", "get_u32(mut r)?"),
    "string": ("str", "get_text(mut r)?"),
    "array": ("Vec<u8>", "get_array(mut r)?"),
}
PUT = {
    "int": ("i32", W + "put_i32(mut out.bytes, {})"),
    "uint": ("u32", "out.bytes.push_u32_le({})"),
    "fixed": ("f64", W + "put_fixed(mut out.bytes, {})"),
    "object": ("u32", "out.bytes.push_u32_le({})"),
    "new_id": ("u32", "out.bytes.push_u32_le({})"),
    "string": ("str", W + "put_str(mut out.bytes, {})"),
    "array": ("[u8]", W + "put_array(mut out.bytes, {})"),
    "fd": ("i32", "out.fds.push({})"),
}


def camel(name):
    return "".join(p[:1].upper() + p[1:] for p in name.split("_"))


def ident(name):
    return name + "_" if name in KEYWORDS or name in ("out", "id", "r", "fds") else name


def fields_read(message):
    for arg in message.findall("arg"):
        kind, name = arg.get("type"), ident(arg.get("name"))
        if kind == "fd":
            yield name, "i32", "fds.take()?"
        elif kind == "string" and arg.get("allow-null") == "true":
            yield name, "Option<str>", W + "get_str(mut r)?"
        elif kind == "new_id" and arg.get("interface") is None:
            yield "interface", "str", W + "get_text(mut r)?"
            yield "version", "u32", W + "get_u32(mut r)?"
            yield name, "u32", W + "get_u32(mut r)?"
        else:
            typ, get = GET[kind]
            yield name, typ, W + get


def fields_sent(message):
    for arg in message.findall("arg"):
        if arg.get("type") == "new_id" and arg.get("interface") is None:
            yield "interface", *PUT["string"]
            yield "version", *PUT["uint"]
        if arg.get("type") == "string" and arg.get("allow-null") == "true":
            yield ident(arg.get("name")), "Option<str>", W + "put_maybe(mut out.bytes, {})"
            continue
        yield ident(arg.get("name")), *PUT[arg.get("type")]


def constants(node, out):
    name = node.get("name")
    const = name.upper()
    out.append(f'\npub const {const}: str = "{name}"')
    out.append(f"pub const {const}_VERSION: u32 = {node.get('version')}")
    for enum in node.findall("enum"):
        for entry in enum.findall("entry"):
            key = f"{const}_{enum.get('name')}_{entry.get('name')}".upper()
            out.append(f"pub const {re.sub(r'[^A-Z0-9_]', '_', key)}: u32 = {entry.get('value')}")


def interface(node, out, read="request", sent="event"):
    typ = camel(node.get("name"))
    requests = [(r, list(fields_read(r))) for r in node.findall(read)]
    if requests:
        out.append(f"\n@derive(Show)\npub enum {typ} {{")
        for req, fields in requests:
            body = ", ".join(f"{n}: {t}" for n, t, _ in fields)
            out.append(f"    {camel(req.get('name'))}" + (f" {{ {body} }}" if body else "") + ",")
        out.append("}\n")
        reads = any(not g.startswith("fds.") for _, f in requests for _, _, g in f)
        takes = any(g.startswith("fds.") for _, f in requests for _, _, g in f)
        out.append(
            f"pub fn {typ}.decode(opcode: u32, mut {'r' if reads else '_r'}: std.bytes.Reader, "
            f"mut {'fds' if takes else '_fds'}: {W}Fds) -> {typ} fails {{ {W}WireError }} {{"
        )
        out.append("    match opcode {")
        for i, (req, fields) in enumerate(requests):
            body = ", ".join(f"{n}: {g}" for n, _, g in fields)
            out.append(f"        {i} => {typ}.{camel(req.get('name'))}" + (f" {{ {body} }}" if body else "") + ",")
        out.append("        _ => fail .BadOpcode,\n    }\n}")

    for i, event in enumerate(node.findall(sent)):
        args = list(fields_sent(event))
        params = "".join(f", {n}: {t}" for n, t, _ in args)
        out.append(f"\npub fn {typ}.send_{event.get('name')}(mut out: {W}Out, id: u32{params}) {{")
        out.append(f"    let at = {W}begin(mut out.bytes, id)")
        out.extend("    " + put.format(n) for n, _, put in args)
        out.append(f"    {W}finish(mut out.bytes, at, {i})\n}}")


def find(name):
    for base in SEARCH:
        for path in sorted(base.rglob(name + ".xml")):
            return path
    sys.exit(f"scan: no {name}.xml in {', '.join(map(str, SEARCH))}")


def files():
    for name in PROTOCOLS:
        out = [f"/// Generated by scripts/scan.py from {name}.xml. Do not edit.", "namespace hypoland.proto"]
        for node in ET.parse(find(name)).getroot().findall("interface"):
            constants(node, out)
            interface(node, out)
        yield name.replace("-", "_"), out
    out = [f"/// Generated by scripts/scan.py from {', '.join(n + '.xml' for n in CLIENT)}. Do not edit.", "namespace hypoland.client"]
    for name, wanted in CLIENT.items():
        for node in ET.parse(find(name)).getroot().findall("interface"):
            if node.get("name") in wanted:
                interface(node, out, "event", "request")
    yield "client", out


def main():
    stale = []
    for name, out in files():
        path, text = ROOT / "proto" / f"{name}.blood", "\n".join(out) + "\n"
        if path.exists() and path.read_text() == text:
            continue
        stale.append(path.name)
        if "--check" not in sys.argv:
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
    print("scan:", ", ".join(stale) if stale else "up to date")
    sys.exit(1 if stale and "--check" in sys.argv else 0)


main()
