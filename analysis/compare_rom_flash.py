#!/usr/bin/env python3
"""compare_rom_flash.py - show which of the chip's ROM functions the flash firmware replaces.

The ROM carries a long list of function pointers, and the flash image carries its own copy of parts
of it. Where an entry differs, the flash has taken that function over from the ROM.

    analysis/compare_rom_flash.py rom.bin flash.bin
    analysis/compare_rom_flash.py flash.bin rom.bin --table-address 0x87230 --entries 120

The flash copy is not one table: it is several runs of the ROM's pointer area, stitched together.
This lines the two up by matching runs instead of assuming a fixed layout, so it still works when a
firmware stitches them differently. It reports every entry that differs inside a run, and every
flash code address that sits between two runs. Each of those is a candidate for "the flash replaced
this ROM function"; confirm one by disassembling both addresses.
"""

import argparse
import collections
import struct

import _shared
from _shared import Problem

DEFAULT_TABLE = 0x87230  # where the flash copy sits in the firmware these notes describe
MIN_RUN = 3  # a shorter match is coincidence, not a stitched-in run
CODE_RANGES = ((0x100, 0x20000), (0x83000, 0x88000))  # ROM code, flash code


def looks_like_code(value):
    """A plausible function address, as opposed to a number that happens to sit in the table."""
    return any(low <= value < high for low, high in CODE_RANGES)


def read_table(flash, address, entries):
    try:
        return list(struct.unpack_from("<%dI" % entries, flash, address - _shared.FLASH_BASE))
    except struct.error:
        raise Problem("the flash dump is too short for %d entries at 0x%X" % (entries, address))


def align(flash_table, rom_words):
    """Split the flash copy into runs that follow the ROM's pointer area.

    Returns [(first, last, rom_index, differing), ...] where `differing` lists the entries inside
    that run whose value is not the ROM's: [(entry, rom_value, flash_value), ...].
    """
    where = collections.defaultdict(list)
    for index, value in enumerate(rom_words):
        where[value].append(index)

    def run_length(flash_at, rom_at):
        length = 0
        while (
            flash_at + length < len(flash_table)
            and rom_at + length < len(rom_words)
            and flash_table[flash_at + length] == rom_words[rom_at + length]
        ):
            length += 1
        return length

    runs, at = [], 0
    while at < len(flash_table):
        best = (0, None)
        for candidate in where.get(flash_table[at], ()):
            best = max(best, (run_length(at, candidate), candidate))
        length, rom_at = best
        if length < MIN_RUN:
            at += 1
            continue
        end, differing = at + length, []
        # One differing entry does not end a run: that is exactly what a replaced function looks like.
        while True:
            next_rom = rom_at + (end - at) + 1
            if end + 1 >= len(flash_table) or next_rom >= len(rom_words):
                break
            if flash_table[end + 1] != rom_words[next_rom]:
                break
            differing.append((end, rom_words[rom_at + (end - at)], flash_table[end]))
            end += 1 + run_length(end + 1, next_rom)
        runs.append((at, end, rom_at, differing))
        at = end
    return runs


def between_runs(flash_table, runs):
    """(entry, value) for every flash code address outside all runs: a replaced function whose ROM
    original the alignment could not pair it with."""
    inside = {entry for first, last, _, _ in runs for entry in range(first, last)}
    return [
        (entry, value)
        for entry, value in enumerate(flash_table)
        if entry not in inside and CODE_RANGES[1][0] <= value < CODE_RANGES[1][1]
    ]


def main():
    p = argparse.ArgumentParser(description="Find the ROM functions this firmware replaces.")
    p.add_argument(
        "dumps",
        nargs=2,
        metavar="DUMP",
        help="a ROM dump (0x0 + 0x20000) and a flash dump (0x80000 + 0x7900), in either order",
    )
    p.add_argument(
        "--table-address",
        type=lambda s: int(s, 0),
        default=DEFAULT_TABLE,
        help="address of the pointer table in the flash image (default 0x%X)" % DEFAULT_TABLE,
    )
    p.add_argument("--entries", type=int, default=120, help="how many entries to read (default 120)")
    args = p.parse_args()

    found = {}
    for path in args.dumps:
        data = _shared.read_binary(path)
        found[_shared.guess_kind(path, data)] = (path, data)
    if set(found) != {"rom", "flash"}:
        raise Problem("give one ROM dump and one flash dump; both of these look like %s dumps" % ", ".join(found))
    (rom_path, rom), (flash_path, flash) = found["rom"], found["flash"]

    flash_table = read_table(flash, args.table_address, args.entries)
    rom_words = list(struct.unpack_from("<%dI" % (len(rom) // 4), rom, 0))
    runs = align(flash_table, rom_words)
    if not runs:
        raise Problem(
            "no run of this table matches the ROM; is 0x%X the right address for your firmware?" % args.table_address
        )

    replaced, other = [], []
    for first, last, rom_at, differing in runs:
        print(
            "flash entries %3d-%-3d  follow the ROM list from 0x%05X" % (first, last - 1, _shared.ROM_BASE + 4 * rom_at)
        )
        for entry, rom_value, flash_value in differing:
            is_code = looks_like_code(rom_value) and looks_like_code(flash_value)
            (replaced if is_code else other).append((entry, rom_value, flash_value))
            print(
                "    entry %3d: ROM 0x%05X  ->  flash 0x%05X   %s"
                % (
                    entry,
                    rom_value,
                    flash_value,
                    "<- replaced function" if is_code else "(not code addresses: data in the table)",
                )
            )

    loose = between_runs(flash_table, runs)
    for entry, value in loose:
        print(
            "    entry %3d: between two runs   ->  flash 0x%05X   <- replaced function, "
            "ROM original not matched" % (entry, value)
        )

    covered = sum(last - first for first, last, _, _ in runs)
    print(
        "\n%d of %d entries line up with the ROM, in %d run(s). %d replaced function(s)"
        "%s."
        % (
            covered,
            args.entries,
            len(runs),
            len(replaced) + len(loose),
            ", and %d differing entry/entries that are not code addresses" % len(other) if other else "",
        )
    )
    if replaced:
        _, rom_value, flash_value = replaced[0]
        print(
            "Look at the first one with:\n  analysis/disassemble.py %s 0x%X 0x%X\n"
            "  analysis/disassemble.py %s 0x%X 0x%X"
            % (rom_path, rom_value, rom_value + 0x60, flash_path, flash_value, flash_value + 0x60)
        )
    return 0


if __name__ == "__main__":
    _shared.run(main)
