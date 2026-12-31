#!/usr/bin/env python3
"""Compares edid.blood with libdisplay-info, which the C++ uses, on broken and odd EDIDs made from the ones given and
from those of this machine. Needs a C compiler and libdisplay-info's headers.

    scripts/edid.py [--count 20000] [--seed 0] [FILE...]
"""
import argparse
import pathlib
import random
import shutil
import struct
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent

C = r"""
#include <libdisplay-info/edid.h>
#include <libdisplay-info/info.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    FILE    *f = fopen(argv[1], "rb");
    uint32_t n;
    while (fread(&n, 4, 1, f) == 1) {
        uint8_t *data = malloc(n + 1);
        if (fread(data, 1, n, f) != n)
            return 1;
        struct di_info *info = di_info_parse_edid(data, n);
        if (!info)
            puts("broken");
        else {
            char *model = di_info_get_model(info), *serial = di_info_get_serial(info);
            printf("%.3s|%s|%s\n", di_edid_get_vendor_product(di_info_get_edid(info))->manufacturer, model ? model : "", serial ? serial : "");
            free(model);
            free(serial);
            di_info_destroy(info);
        }
        free(data);
    }
}
"""

MAIN = """namespace hypoland.server

pub fn main() -> u8 needs { std.sys.Env, std.sys.Fs, std.sys.Stdio } {
    let all = std.sys.Fs.read(std.os.args()[0]) catch { _ => return 1 }
    let r = std.bytes.Reader.new(all)
    let at = 0u64
    while at < all.len() {
        let n = (r.u32_le() ?? 0).to_u64()
        let _ = r.skip(n)
        at += 4 + n
        let text = if names_in(all[at - n..at]) is .Some(x) { "${x.make}|${x.model}|${x.serial}" } else { "broken" }
        std.sys.Stdio.eprintln(text)
    }
    0
}
"""

PACKAGE = """Package {
    name: "edid"
    version: "0.1.0"
    entry: "hypoland.server.main"
    toolchain: "0.0.28"
}
"""


def fixed(e):
    """With checksums that are right."""
    for at in range(0, len(e) - 127, 128):
        e[at + 127] = -sum(e[at:at + 127]) % 256
    return e


def changed(r, e):
    e = bytearray(e)
    for _ in range(r.randint(0, 4)):
        kind = r.randrange(8)
        at = 54 + 18 * r.randrange(4)
        if kind <= 2:
            # a text, with ends and letters that are not plain
            text = bytes(r.choice(b"AZaz09 -\\\n\0\x7f\x80\xff\t|~".replace(b"|", b"")) for _ in range(13))
            e[at:at + 18] = bytes([0, 0, r.choice([0, 0, 1]), r.choice([0xFC, 0xFF, 0xFE]), r.choice([0, 0, 1])]) + text
        elif kind == 3:
            e[at:at + 18] = bytes(18)
        elif kind == 4:
            e[8:18] = r.randbytes(10)
        elif kind == 5:
            e[12:16] = bytes(4)
        elif kind == 6:
            e[r.randrange(128)] = r.randrange(256)
        else:
            e[r.choice([18, 19, 20, 126])] = r.randrange(256)
    if r.random() < 0.9:
        fixed(e)
    if r.random() < 0.05:
        e = e[:r.randrange(len(e))]
    return bytes(e)


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--count", type=int, default=20000)
    a.add_argument("--seed", type=int, default=0)
    a.add_argument("files", nargs="*", type=pathlib.Path)
    a = a.parse_args()
    real = [f.read_bytes() for f in [*a.files, *pathlib.Path("/sys/class/drm").glob("card*-*/edid")]]
    real = [e for e in real if e]
    assert real, "no EDID to start from"
    r = random.Random(a.seed)
    cases = real + [changed(r, r.choice(real)) for _ in range(a.count)]
    with tempfile.TemporaryDirectory(prefix="hl-edid-") as d:
        d = pathlib.Path(d)
        (d / "cases").write_bytes(b"".join(struct.pack("<I", len(e)) + e for e in cases))
        (d / "their.c").write_text(C)
        subprocess.run(["cc", "-o", d / "their", d / "their.c", "-ldisplay-info"], check=True)
        shutil.copy(ROOT / "edid.blood", d)
        (d / "main.blood").write_text(MAIN)
        (d / "package.blood").write_text(PACKAGE)
        subprocess.run(["blood", "build", "-o", d / "ours"], cwd=d, check=True, stdout=subprocess.DEVNULL)
        ours, theirs = (subprocess.run([d / p, d / "cases"], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout.split(b"\n")[:-1]
                        for p in ("ours", "their"))
    assert len(ours) == len(theirs) == len(cases), (len(ours), len(theirs), len(cases))
    for name in theirs[:len(real)]:
        print("real:", name.decode())
    wrong = [i for i in range(len(cases)) if ours[i] != theirs[i]]
    for i in wrong[:8]:
        print(f"case {i}: {ours[i]}, not {theirs[i]}\n  {cases[i].hex()}")
    # an extension or timing that the library refuses is none of ours
    loose = [i for i in wrong if theirs[i] == b"broken"]
    print(f"{len(cases) - len(wrong)} of {len(cases)} the same, {len(set(theirs))} different names, {theirs.count(b'broken')} broken; "
          f"{len(loose)} only broken for the library")
    raise SystemExit(bool(wrong))


if __name__ == "__main__":
    main()
