#!/usr/bin/env python3
"""Turn a third-party recovery boot image into a "stock-like" base for skyward-pack.

skyward-pack refuses to build on top of another custom recovery: it bails when the
ramdisk still carries TWRP's tree (`twres/`, `FFiles`). A TWRP image built for this
device nevertheless sits on the *stock* recovery ramdisk -- the same init, adbd,
SELinux policy and libraries -- and only adds files beside it. So strip what TWRP
added, keep everything the stock recovery had, and the packer will build on it:

  * unpack the boot image (header v3/v4) and the gzip'ed newc ramdisk;
  * drop TWRP's own tree, keeping `system/bin/recovery` (the packer replaces it);
  * repack the ramdisk, rewrite the header's ramdisk size, keep the kernel as is;
  * keep the original AVB footer *and its offsets*, so the packer still reads the
    rollback index the bootloader holds the partition to;
  * write an image of exactly the original partition size.

Usage: prepare_base.py <base.img> <out.img>
"""

import argparse
import gzip
import io
import struct
import sys

PAGE = 4096

# Paths TWRP adds beside the stock recovery ramdisk. Anything matched here is
dropped; `system/bin/recovery` is deliberately *not* matched (it must stay, the
packer overwrites it with skyward).
TWRP_PREFIXES = (
    "twres/",
    "customzip/",
    "sbin/",
)
TWRP_EXACT = (
    # The directories themselves, which the prefixes above do not match.
    "twres",
    "customzip",
    "sbin",
    "FFiles",
    "twrp_ramdisk-timestamp",
    "ramdisk-files.txt",
    "ramdisk-files.sha256sum",
    "relink_binaries-timestamp",
    "relink_libraries-timestamp",
    "relink_vendor_hw_binaries-timestamp",
    "magisk_prebuilt-timestamp",
    "miui_prebuilt-timestamp",
    "system/bin/twrp",
    "system/bin/magiskboot",
    "system/bin/me.twrp.twrpapp.apk",
    "system/bin/privapp-permissions-twrpapp.xml",
    "system/bin/bash_twrp-timestamp",
    "system/bin/nano_twrp-timestamp",
    "system/bin/tzdata_twrp-timestamp",
)


def align(n, a=PAGE):
    return (n + a - 1) // a * a


def parse_header(img):
    if img[:8] != b"ANDROID!":
        raise SystemExit("not an Android boot image: no ANDROID! magic")
    version = struct.unpack_from("<I", img, 40)[0]
    if version < 3:
        raise SystemExit(f"boot image header v{version}; only v3/v4 is handled")
    kernel_size, ramdisk_size, os_version, header_size = struct.unpack_from("<4I", img, 8)
    cmdline = img[44:44 + 1536].split(b"\0")[0].decode("utf-8", "replace")
    return {
        "version": version,
        "kernel_size": kernel_size,
        "ramdisk_size": ramdisk_size,
        "os_version": os_version,
        "header_size": header_size,
        "cmdline": cmdline,
        "kernel_off": PAGE,
        "ramdisk_off": PAGE + align(kernel_size),
    }


def decompress_ramdisk(blob):
    if blob[:2] == b"\x1f\x8b":
        return gzip.decompress(blob)
    if blob[:4] == b"\x28\xb5\x2f\xfd":
        raise SystemExit("ramdisk is zstd; this script only handles gzip")
    if blob[:4] == b"\x04\x22\x4d\x18":
        raise SystemExit("ramdisk is lz4; this script only handles gzip")
    raise SystemExit(f"unknown ramdisk compression: {blob[:8].hex()}")


def read_cpio(raw):
    """Return (name, mode, uid, gid, mtime, data, nlink) for each entry, in order."""
    out = []
    i = 0
    while i + 110 <= len(raw):
        if raw[i:i + 6] not in (b"070701", b"070702"):
            raise SystemExit(f"bad cpio magic at {i}: {raw[i:i + 6]!r}")
        hdr = raw[i:i + 110]
        f = [int(hdr[6 + j * 8:14 + j * 8], 16) for j in range(13)]
        mode, uid, gid, nlink, mtime, size, namesize = f[1], f[2], f[3], f[4], f[5], f[6], f[11]
        name = raw[i + 110:i + 110 + namesize - 1].decode("utf-8", "replace")
        doff = align(i + 110 + namesize, 4)
        data = raw[doff:doff + size]
        if name == "TRAILER!!!":
            break
        out.append((name, mode, uid, gid, mtime, data, nlink))
        i = align(doff + size, 4)
    return out


def write_cpio(entries):
    buf = io.BytesIO()
    ino = 0
    for name, mode, uid, gid, mtime, data, _nlink in entries:
        ino += 1
        namez = name.encode() + b"\0"
        fields = [ino, mode, uid, gid, 1, mtime, len(data), 0, 0, 0, 0, len(namez), 0]
        buf.write(b"070701" + b"".join(b"%08X" % v for v in fields))
        buf.write(namez)
        buf.write(b"\0" * ((-buf.tell()) % 4))
        buf.write(data)
        buf.write(b"\0" * ((-buf.tell()) % 4))
    trailer = b"TRAILER!!!\0"
    fields = [ino + 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, len(trailer), 0]
    buf.write(b"070701" + b"".join(b"%08X" % v for v in fields))
    buf.write(trailer)
    buf.write(b"\0" * ((-buf.tell()) % 512))
    return buf.getvalue()


def avb_footer(img):
    if len(img) < 64 or img[-64:-60] != b"AVBf":
        raise SystemExit("the image does not end in an AVB footer; give a whole partition image")
    original_size, vbmeta_off, vbmeta_size = struct.unpack_from(">QQQ", img, len(img) - 64 + 12)
    return {"original_size": original_size, "vbmeta_off": vbmeta_off, "vbmeta_size": vbmeta_size}


def rollback_index(img, footer):
    off = footer["vbmeta_off"]
    if img[off:off + 4] != b"AVB0":
        return None
    return struct.unpack_from(">Q", img, off + 112)[0]


def is_twrp(name):
    return name in TWRP_EXACT or name.startswith(TWRP_PREFIXES)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("out")
    args = ap.parse_args()

    img = open(args.base, "rb").read()
    h = parse_header(img)
    footer = avb_footer(img)
    print(f"base        {args.base}  {len(img)} bytes (partition)")
    print(f"header      v{h['version']}  kernel {h['kernel_size']}  ramdisk {h['ramdisk_size']}  os_version {h['os_version']:#x}")
    print(f"cmdline     {h['cmdline']!r}")
    print(f"avb footer  vbmeta at {footer['vbmeta_off']} ({footer['vbmeta_size']} bytes), rollback index {rollback_index(img, footer)}")

    rd_raw = decompress_ramdisk(img[h["ramdisk_off"]:h["ramdisk_off"] + h["ramdisk_size"]])
    entries = read_cpio(rd_raw)
    print(f"ramdisk     {len(entries)} entries, {len(rd_raw)} bytes unpacked")

    kept, dropped = [], []
    for e in entries:
        (dropped if is_twrp(e[0]) else kept).append(e)
    kept_bytes = sum(len(e[5]) for e in kept)
    dropped_bytes = sum(len(e[5]) for e in dropped)
    print(f"stripped    {len(dropped)} entries / {dropped_bytes} bytes of custom-recovery tree")
    print(f"kept        {len(kept)} entries / {kept_bytes} bytes")

    names = {e[0] for e in kept}
    for required in ("system/bin/recovery", "prop.default"):
        if required not in names:
            raise SystemExit(f"{required} is missing from the ramdisk; this is not a recovery ramdisk")
    if any(n == "FFiles" or n.startswith("twres") for n in names):
        raise SystemExit("TWRP tree survived the strip")

    new_rd = gzip.compress(write_cpio(kept), 9, mtime=0)
    print(f"repacked    ramdisk {len(new_rd)} bytes")

    kernel = img[h["kernel_off"]:h["kernel_off"] + h["kernel_size"]]
    header = bytearray(img[:PAGE])
    struct.pack_into("<I", header, 12, len(new_rd))

    body = bytes(header) + kernel + b"\0" * ((-len(kernel)) % PAGE) + new_rd
    body += b"\0" * ((-len(body)) % PAGE)
    if len(body) > footer["vbmeta_off"]:
        raise SystemExit(
            f"the rebuilt image ends at {len(body)}, past the original vbmeta at {footer['vbmeta_off']}"
        )

    out = bytearray(len(img))
    out[0:len(body)] = body
    out[footer["vbmeta_off"]:] = img[footer["vbmeta_off"]:]
    with open(args.out, "wb") as fh:
        fh.write(out)

    print(f"wrote       {args.out}  {len(out)} bytes; kernel kept, tail kept from {footer['vbmeta_off']}")


if __name__ == "__main__":
    sys.exit(main())
