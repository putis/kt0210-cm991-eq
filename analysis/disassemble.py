#!/usr/bin/env python3
"""disassemble.py - disassemble a range of your own dump, with the three instructions objdump mangles.

    analysis/disassemble.py flash.bin 0x84CC4 0x84D90      the command hook
    analysis/disassemble.py rom.bin   0x1BFEC 0x1C090      the report handler
    analysis/disassemble.py flash.bin 0x84CC4 0x84D90 > hook.dis

This is a wrapper around the NDS32 build of GNU objdump. It adds one thing: that build prints the
chip's `ifcall`, `ifcall9` and `ifret` instructions as `*unknown*` or as unrelated bytes, which makes
handlers look as if they simply stop. Those are decoded here, with the original line kept after a
semicolon so you can always see what objdump said.

The output is yours and stays on your machine; this repository does not carry listings of anyone's
firmware.
"""

import argparse
import re

import _shared
from _shared import Problem

LINE = re.compile(r"^\s+([0-9a-f]+):\t((?:[0-9a-f]{2} )+)\s*\t?(.*)$")


def decode_ifc(pc, raw):
    """The instructions binutils 2.45 does not know, worked out from the bytes.

    ifcall9  (16-bit, f8/f9 xx)      target = pc + (imm9 << 1)
    ifcall   (32-bit, 4e 0x xx xx)   target = pc + (signed imm16 << 1)
    ifret    (83 ff, or 4a 00 00 60) back to the instruction after the last ifcall
    """
    raw_bytes = [int(x, 16) for x in raw.split()]
    if len(raw_bytes) == 2 and raw_bytes[0] in (0xF8, 0xF9):
        imm9 = ((raw_bytes[0] & 1) << 8) | raw_bytes[1]
        return "ifcall9 0x%X" % (pc + (imm9 << 1))
    if raw_bytes in ([0x83, 0xFF], [0x4A, 0x00, 0x00, 0x60]):
        return "ifret"
    if len(raw_bytes) == 4 and raw_bytes[0] == 0x4E and (raw_bytes[1] >> 4) == 0:
        imm = (raw_bytes[2] << 8) | raw_bytes[3]
        if imm & 0x8000:
            imm -= 0x10000
        return "ifcall 0x%X" % (pc + (imm << 1))
    return None


def main():
    p = argparse.ArgumentParser(description="Disassemble a range of a KT0210 dump.")
    p.add_argument("dump", help="flash.bin or rom.bin, from tools/kt0210.py dump")
    p.add_argument("start", type=lambda s: int(s, 0))
    p.add_argument("end", type=lambda s: int(s, 0))
    p.add_argument("--kind", choices=("flash", "rom"), help="which dump this is (guessed by default)")
    p.add_argument("--raw", action="store_true", help="leave objdump's output exactly as it comes")
    args = p.parse_args()
    if args.end <= args.start:
        raise Problem("the end address must be above the start address")

    data = _shared.read_binary(args.dump)
    kind = args.kind or _shared.guess_kind(args.dump, data)
    base = _shared.FLASH_BASE if kind == "flash" else _shared.ROM_BASE
    if not base <= args.start < args.end <= base + len(data):
        raise Problem(
            "0x%X..0x%X is outside this %s dump (0x%X..0x%X)" % (args.start, args.end, kind, base, base + len(data))
        )

    listing = _shared.objdump(args.dump, base, args.start, args.end, _shared.MACHINE[kind])
    if args.raw:
        print(listing, end="")
        return 0

    decoded = 0
    for line in listing.splitlines():
        found = LINE.match(line)
        if not found:
            continue
        pc, raw, text = int(found.group(1), 16), found.group(2), found.group(3).strip()
        if "*unknown*" in text or raw.strip() in ("83 ff", "4a 00 00 60"):
            better = decode_ifc(pc, raw)
            if better:
                decoded += 1
                text = "%-22s ; objdump: %s" % (better, text)
        print("%6X:  %-14s %s" % (pc, raw.strip(), text))
    print(
        "\n; %s, 0x%X..0x%X, %d instruction(s) decoded that objdump does not know"
        % (kind, args.start, args.end, decoded)
    )
    return 0


if __name__ == "__main__":
    _shared.run(main)
