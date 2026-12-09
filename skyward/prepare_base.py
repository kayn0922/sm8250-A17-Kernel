#!/usr/bin/env python3
"""Prepare a base boot image for skyward-pack.

A TWRP image for this board sits on the stock recovery ramdisk: the same init,
adbd, sepolicy and libraries, with TWRP's own tree added beside them. skyward-pack
refuses a ramdisk that still carries that tree (twres/, FFiles), and it only reads
a ramdisk in LZ4 legacy framing, which a TWRP ramdisk is not (gzip). So this strips
the tree, re-packs the ramdisk as LZ4 legacy, keeps the kernel and the AVB footer,
and hands the packer something it will build on.

Two things the stock recovery ramdisk leaves to the phone are put in place here,
both of which cost the recovery more than themselves when missing: the folder
/metadata is mounted before anything else is made, so without it super and all the
partitions behind it stay unmounted; and the USB script's MTP function has to exist
before functionfs is mounted for it, or file transfer has no endpoint at all.

Usage: prepare_base.py <base.img> <out.img>
"""

import argparse
import gzip
import io
import struct
import subprocess
import sys

PAGE = 4096
LZ4_LEGACY = b"\x02\x21\x4c\x18"
LZ4_ARGS = ["lz4", "-l", "-12", "--favor-decSpeed", "-c"]

# TWRP's own tree. system/bin/recovery is kept: the packer replaces it.
DROP_PREFIXES = ("twres/", "customzip/", "sbin/")
DROP_EXACT = {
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
}

# The commands skyward-pack answers itself: it points each of these at its own
# recovery binary (Ramdisk::link), which rewrites a symlink but refuses a real
# file. A stock recovery has no 7za/zstd/avbctl/resetprop at all, and its unzip
# is a symlink to ziptool, so nothing conflicts. TWRP ships avbctl and magisk's
# resetprop as real binaries, and those would stop the packer.
SKYWARD_COMMANDS = {
    "system/bin/7za",
    "system/bin/avbctl",
    "system/bin/resetprop",
    "system/bin/unzip",
    "system/bin/zstd",
}

S_IFMT = 0o170000
S_IFLNK = 0o120000

# Folders the recovery has to find at the top of its tree, with the mode the
# phone's own ramdisk gives them. Skyward mounts /metadata read-only before it
# makes anything, and a base that has no such folder makes that mount fail --
# which keeps every partition behind it unmounted too: super, vendor, the
# programs the phone's key service runs from, and so /data.
REQUIRED_DIRS = [("metadata", 0o40755)]

# The ramdisk's own USB script. It mounts functionfs for MTP at `fs` before
# the gadget carries an MTP function, and functionfs refuses a name the gadget
# does not have: the mount failed, and skyward found no ep0 to serve file
# transfer on. Its "mtp,adb" rule also links the kernel's old MTP function,
# mtp.gs0, which serves nothing here; skyward serves MTP itself, over
# functionfs, and the port binds that function once its descriptors are
# written (sys.usb.ffs.mtp.ready).
USB_RC = "init.recovery.usb.rc"
USB_RC_EDITS = [
    (
        "    mkdir /config/usb_gadget/g1/functions/ffs.fastboot\n",
        "    mkdir /config/usb_gadget/g1/functions/ffs.fastboot\n"
        "    mkdir /config/usb_gadget/g1/functions/ffs.mtp\n",
    ),
    (
        "    symlink /config/usb_gadget/g1/functions/mtp.gs0 /config/usb_gadget/g1/configs/b.1/f1\n"
        "    symlink /config/usb_gadget/g1/functions/ffs.adb /config/usb_gadget/g1/configs/b.1/f2\n",
        "    symlink /config/usb_gadget/g1/functions/ffs.mtp /config/usb_gadget/g1/configs/b.1/f1\n"
        "    symlink /config/usb_gadget/g1/functions/ffs.adb /config/usb_gadget/g1/configs/b.1/f2\n",
    ),
]


def align(n, a=PAGE):
    return (n + a - 1) // a * a


def lz4(args, data):
    try:
        p = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise SystemExit("lz4 is not installed (apt-get install lz4); the ramdisk must be LZ4 legacy")
    if p.returncode != 0:
        raise SystemExit("lz4 failed: " + p.stderr.decode("utf-8", "replace").strip())
    return p.stdout


def parse_header(img):
    if img[:8] != b"ANDROID!":
        raise SystemExit("not an Android boot image: no ANDROID! magic")
    version = struct.unpack_from("<I", img, 40)[0]
    if version < 3:
        raise SystemExit("boot image header v%d; only v3/v4 is handled" % version)
    kernel_size, ramdisk_size, os_version = struct.unpack_from("<3I", img, 8)
    cmdline = img[44:44 + 1536].split(b"\0")[0].decode("utf-8", "replace")
    return {
        "version": version,
        "kernel_size": kernel_size,
        "ramdisk_size": ramdisk_size,
        "os_version": os_version,
        "cmdline": cmdline,
        "kernel_off": PAGE,
        "ramdisk_off": PAGE + align(kernel_size),
    }


def decompress_ramdisk(blob):
    if blob[:2] == b"\x1f\x8b":
        return gzip.decompress(blob)
    if blob[:4] == LZ4_LEGACY:
        return lz4(["lz4", "-d", "-c"], blob)
    raise SystemExit("unknown ramdisk compression: " + blob[:8].hex())


def read_cpio(raw):
    """Return (name, mode, uid, gid, mtime, data) for each entry, in archive order."""
    out = []
    i = 0
    while i + 110 <= len(raw):
        if raw[i:i + 6] not in (b"070701", b"070702"):
            raise SystemExit("bad cpio magic at %d: %r" % (i, raw[i:i + 6]))
        hdr = raw[i:i + 110]
        f = [int(hdr[6 + j * 8:14 + j * 8], 16) for j in range(13)]
        mode, uid, gid, mtime, size, namesize = f[1], f[2], f[3], f[5], f[6], f[11]
        name = raw[i + 110:i + 110 + namesize - 1].decode("utf-8", "replace")
        doff = align(i + 110 + namesize, 4)
        data = raw[doff:doff + size]
        if name == "TRAILER!!!":
            break
        out.append((name, mode, uid, gid, mtime, data))
        i = align(doff + size, 4)
    return out


def write_cpio(entries):
    buf = io.BytesIO()
    ino = 0
    for name, mode, uid, gid, mtime, data in entries:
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


def add_required_dirs(entries):
    """Give the archive the top-level folders the base does not carry."""
    names = {e[0] for e in entries}
    out = list(entries)
    for name, mode in REQUIRED_DIRS:
        if name in names:
            continue
        out.append((name, mode, 0, 0, 0, b""))
        print("added       %s, which the base does not carry" % name)
    return out


def patch_usb_rc(entries):
    """Point the board's own USB script at the function skyward serves."""
    for i, (name, mode, uid, gid, mtime, data) in enumerate(entries):
        if name != USB_RC:
            continue
        text = data.decode("utf-8")
        for old, new in USB_RC_EDITS:
            if new in text:
                continue
            if old not in text:
                raise SystemExit("%s does not read as this board's USB script: %r is missing" % (name, old.strip()))
            text = text.replace(old, new, 1)
        entries[i] = (name, mode, uid, gid, mtime, text.encode("utf-8"))
        print("patched     %s: the MTP function made before its mount, and linked" % name)
        return entries
    raise SystemExit("%s is not in the ramdisk" % USB_RC)


def is_twrp(name, mode):
    if name in SKYWARD_COMMANDS and mode & S_IFMT != S_IFLNK:
        # A real file where the packer must place a link of its own.
        return True
    return name in DROP_EXACT or name.startswith(DROP_PREFIXES)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("out")
    args = ap.parse_args()

    img = open(args.base, "rb").read()
    h = parse_header(img)
    footer = avb_footer(img)
    print("base        %s  %d bytes (partition)" % (args.base, len(img)))
    print("header      v%d  kernel %d  ramdisk %d  os_version %#x" % (h["version"], h["kernel_size"], h["ramdisk_size"], h["os_version"]))
    print("cmdline     %r" % h["cmdline"])
    print("avb footer  vbmeta at %d (%d bytes), rollback index %s" % (footer["vbmeta_off"], footer["vbmeta_size"], rollback_index(img, footer)))

    rd_raw = decompress_ramdisk(img[h["ramdisk_off"]:h["ramdisk_off"] + h["ramdisk_size"]])
    entries = read_cpio(rd_raw)
    print("ramdisk     %d entries, %d bytes unpacked" % (len(entries), len(rd_raw)))

    kept = [e for e in entries if not is_twrp(e[0], e[1])]
    dropped = [e for e in entries if is_twrp(e[0], e[1])]
    print("stripped    %d entries / %d bytes of custom-recovery tree" % (len(dropped), sum(len(e[5]) for e in dropped)))
    kept = patch_usb_rc(add_required_dirs(kept))
    print("kept        %d entries / %d bytes" % (len(kept), sum(len(e[5]) for e in kept)))

    names = {e[0] for e in kept}
    for required in ("system/bin/recovery", "prop.default", *(n for n, _ in REQUIRED_DIRS)):
        if required not in names:
            raise SystemExit("%s is missing from the ramdisk; this is not a recovery ramdisk" % required)
    usb = next((e[5] for e in kept if e[0] == USB_RC), b"").decode("utf-8", "replace")
    if "/functions/ffs.mtp /config/usb_gadget/g1/configs/b.1/f1" not in usb:
        raise SystemExit("the USB script still binds the kernel's own MTP function")
    if any(n == "FFiles" or n.startswith("twres") for n in names):
        raise SystemExit("TWRP tree survived the strip")
    # The packer links each of these to its own binary, and bails on a real file.
    for name, mode, _uid, _gid, _mtime, _data in kept:
        if name in SKYWARD_COMMANDS and mode & S_IFMT != S_IFLNK:
            raise SystemExit("%s is still a real file; the packer cannot link it" % name)

    new_rd = lz4(LZ4_ARGS, write_cpio(kept))
    if new_rd[:4] != LZ4_LEGACY:
        raise SystemExit("lz4 did not write legacy framing; skyward-pack reads nothing else")
    print("repacked    ramdisk %d bytes (lz4 legacy)" % len(new_rd))

    kernel = img[h["kernel_off"]:h["kernel_off"] + h["kernel_size"]]
    header = bytearray(img[:PAGE])
    struct.pack_into("<I", header, 12, len(new_rd))

    body = bytes(header) + kernel + b"\0" * ((-len(kernel)) % PAGE) + new_rd
    body += b"\0" * ((-len(body)) % PAGE)
    if len(body) > footer["vbmeta_off"]:
        raise SystemExit("the rebuilt image ends at %d, past the original vbmeta at %d" % (len(body), footer["vbmeta_off"]))

    out = bytearray(len(img))
    out[0:len(body)] = body
    out[footer["vbmeta_off"]:] = img[footer["vbmeta_off"]:]
    with open(args.out, "wb") as fh:
        fh.write(out)

    print("wrote       %s  %d bytes; kernel kept, tail kept from %d" % (args.out, len(out), footer["vbmeta_off"]))


if __name__ == "__main__":
    sys.exit(main())
