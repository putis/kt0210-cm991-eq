#!/usr/bin/env python3
"""find_refs.py - find the code that touches a settings index, or that calls an address.

Two questions come up constantly when following this firmware, and both are answered from your own
dump:

    analysis/find_refs.py --table flash.bin rom.bin        who reads or writes the settings table
    analysis/find_refs.py --calls 0x3120 flash.bin rom.bin   who calls that address

`--table` disassembles both dumps and looks for accesses that land in the live table (0x4513C, 256
words) or in the copy the DSP reads (0x42F8C, where index 21 sits at offset 0). It sees accesses
through the global pointer and through plain constants; it cannot see a function that receives a
table address as an argument, which is how the USB descriptor builder reads its words. Absence of a
hit is therefore not proof that nothing reads an index.

`--calls` needs no disassembler: it scans the bytes for the chip's jump and call instructions,
`ifcall` and `ifcall9` included. The scan is halfword-aligned, so a hit inside data is possible;
check each one.
"""

import argparse
import collections
import re

import _shared
import disassemble
from _shared import Problem

LINE = re.compile(r"^\s+([0-9a-f]+):\t(?:[0-9a-f]{2} )+\s*\t?(.*)$")
GP_ACCESS = re.compile(r"^(\w+)\.gp\s+\$(\w+), \[ \+ #(-?0x[0-9a-f]+|-?\d+)\]")
GP_ADDI = re.compile(r"^addi\.gp\s+\$(\w+), #(-?0x[0-9a-f]+|-?\d+)")
CONSTANT = re.compile(r"^movi\s+\$(\w+), #(-?0x[0-9a-f]+|-?\d+)")
JUMP_OPS = {0x48: "j", 0x49: "jal"}


def which_index(address):
    """What a given address is, in settings terms, or None."""
    if _shared.LIVE_TABLE <= address < _shared.LIVE_TABLE + 4 * _shared.TABLE_WORDS:
        offset = address - _shared.LIVE_TABLE
        return "index %3d%s" % (offset // 4, "" if offset % 4 == 0 else " +%d" % (offset % 4))
    if _shared.DSP_SHADOW <= address < _shared.DSP_SHADOW + 0x200:
        offset = address - _shared.DSP_SHADOW
        return "index %3d%s (DSP copy)" % (21 + offset // 4, "" if offset % 4 == 0 else " +%d" % (offset % 4))
    return None


def find_table_refs(dumps, only_index):
    hits = collections.defaultdict(list)
    for path, data, kind in dumps:
        base = _shared.FLASH_BASE if kind == "flash" else _shared.ROM_BASE
        listing = _shared.objdump(path, base, base, base + len(data), _shared.MACHINE[kind])
        for line in listing.splitlines():
            found = LINE.match(line)
            if not found:
                continue
            pc, text = int(found.group(1), 16), found.group(2).strip()
            through_gp = GP_ACCESS.match(text) or GP_ADDI.match(text)
            if through_gp:
                address = _shared.GP + int(through_gp.groups()[-1], 0)
            else:
                constant = CONSTANT.match(text)
                if not constant:
                    continue
                address = int(constant.group(2), 0) & 0xFFFFFFFF
            where = which_index(address)
            if where and (only_index is None or where.startswith("index %3d" % only_index)):
                hits[where].append("%-5s 0x%05X  %s" % (kind, pc, text))

    if not hits:
        print("no accesses found" + ("" if only_index is None else " for index %d" % only_index))
        return
    for key in sorted(hits, key=lambda k: (int(k.split()[1]), k)):
        for hit in hits[key]:
            print("%-26s %s" % (key, hit))
    print(
        "\n%d access(es) to %d index(es). A function that gets a table address as an argument does "
        "not show up here." % (sum(len(v) for v in hits.values()), len(hits))
    )


def find_calls(target, dumps):
    found_any = False
    for path, data, kind in dumps:
        base = _shared.FLASH_BASE if kind == "flash" else _shared.ROM_BASE
        hits = []
        for offset in range(0, len(data) - 3, 2):
            name = JUMP_OPS.get(data[offset])
            if data[offset] in (0xF8, 0xF9) or data[offset : offset + 2] == b"\x4e\x00":  # ifcall9, ifcall
                raw = data[offset : offset + (4 if data[offset] == 0x4E else 2)]
                if disassemble.decode_ifc(base + offset, raw.hex(" ")).endswith(" 0x%X" % target):
                    hits.append("ifcall from 0x%05X" % (base + offset))
            if not name:
                continue
            imm = int.from_bytes(data[offset + 1 : offset + 4], "big")  # these instructions are big-endian
            if imm & 0x800000:
                imm -= 1 << 24
            if base + offset + imm * 2 == target:
                hits.append("%s from 0x%05X" % (name, base + offset))
        found_any = found_any or bool(hits)
        print("0x%05X, in %-5s: %s" % (target, kind, ", ".join(hits) or "no caller found"))
    if not found_any:
        print(
            "\nNo direct call anywhere. That is normal for this firmware: much of it is reached\n"
            "through pointer tables, so look for the address as a table entry instead:\n"
            "  analysis/compare_rom_flash.py rom.bin flash.bin"
        )


def main():
    p = argparse.ArgumentParser(description="Find what touches a settings index, or what calls an address.")
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument("--table", action="store_true", help="accesses to the settings table")
    what.add_argument("--calls", metavar="ADDRESS", type=lambda s: int(s, 0), help="callers of this address")
    p.add_argument("--index", type=int, help="with --table: only this settings index")
    p.add_argument("dumps", nargs="+", help="flash.bin and/or rom.bin")
    args = p.parse_args()

    dumps = []
    for path in args.dumps:
        data = _shared.read_binary(path)
        dumps.append((path, data, _shared.guess_kind(path, data)))
    if args.index is not None and not 0 <= args.index < _shared.TABLE_WORDS:
        raise Problem("settings indices run 0..%d" % (_shared.TABLE_WORDS - 1))

    if args.table:
        find_table_refs(dumps, args.index)
    else:
        find_calls(args.calls, dumps)
    return 0


if __name__ == "__main__":
    _shared.run(main)
