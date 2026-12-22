"""Shared helpers for the analysis tools. Not a command: import it, do not run it.

Everything in `analysis/` reads files you produced from your own device and prints what they mean.
Nothing here opens a USB device, and nothing writes anything except where you ask for it.

The band and filter definitions come from `tools/kt0210.py`, so there is one source of truth for
them in this repository.
"""

import os
import re
import struct
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import kt0210  # found through the line above

# Addresses of the one firmware these notes were written on (docs/PROTOCOL.md, "Where this lives").
FLASH_BASE = 0x80000
ROM_BASE = 0x00000
FACTORY_BLOCK = 0x82000  # the settings block the chip boots from when nothing is saved
SAVED_BLOCK = 0x81000  # where command 0x32 puts a saved copy
LIVE_TABLE = 0x4513C  # the 256 settings words in RAM
DSP_SHADOW = 0x42F8C  # the copy the DSP reads, index 21 lands at offset 0
GP = 0x43588  # the global pointer, set at flash 0x83000
TABLE_WORDS = kt0210.TABLE_WORDS
OBJDUMP = "nds32le-elf-objdump"
MACHINE = {"flash": "nds32", "rom": "n1h_v3"}

HEX_LINE = re.compile(r"^([0-9A-Fa-f]{8})  ((?:[0-9A-Fa-f]{2} )*[0-9A-Fa-f]{2})\s*(?:\|.*)?$")


class Problem(Exception):
    """Something about the input, reported as one line instead of a traceback."""


def read_binary(path):
    """A dump file written by `tools/kt0210.py dump`."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise Problem("cannot read %s: %s" % (path, e.strerror))
    if not data:
        raise Problem("%s is empty" % path)
    return data


def read_hex_dump(path):
    """Text from `tools/kt0210.py peek` -> (first address, bytes).

    Accepts the tool's own layout, `ADDRESS  xx xx xx ...  |text|`, and ignores everything else in
    the file, so you can keep notes around the hex.
    """
    start, data = None, bytearray()
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise Problem("cannot read %s: %s" % (path, e.strerror))
    for line in lines:
        found = HEX_LINE.match(line)
        if not found:
            continue
        address = int(found.group(1), 16)
        chunk = bytes.fromhex(found.group(2).replace(" ", ""))
        if start is None:
            start = address
        elif address != start + len(data):
            raise Problem(
                "%s jumps from 0x%08X to 0x%08X; dump one continuous range" % (path, start + len(data), address)
            )
        data += chunk
    if start is None:
        raise Problem("%s holds no hex dump lines (expected lines like '00080000  4b 54 ...')" % path)
    return start, bytes(data)


def window(data, base, address, length):
    """`length` bytes at `address` out of a dump that starts at `base`."""
    offset = address - base
    if offset < 0 or offset + length > len(data):
        raise Problem("0x%08X + %d is outside this dump (0x%08X..0x%08X)" % (address, length, base, base + len(data)))
    return data[offset : offset + length]


def words_at(data, base, address, count):
    return list(struct.unpack("<%dI" % count, window(data, base, address, 4 * count)))


def settings_words(flash, block=FACTORY_BLOCK):
    """The 256 settings words out of a flash dump."""
    return words_at(flash, FLASH_BASE, block, TABLE_WORDS)


def as_text(value):
    return "".join(chr(b) if 32 <= b < 127 else "." for b in struct.pack("<I", value))


def signed(value, half=False):
    if half:
        return struct.unpack("<h", struct.pack("<H", value & 0xFFFF))[0]
    return struct.unpack("<i", struct.pack("<I", value))[0]


def objdump(path, base, start, end, machine):
    """Disassemble one range of a dump. Returns the listing, or raises Problem.

    This runs the NDS32 build of GNU objdump on a file you provide; nothing is stored.
    """
    if machine not in MACHINE.values():
        raise Problem("unknown machine %r (use %s)" % (machine, " or ".join(sorted(set(MACHINE.values())))))
    command = [
        OBJDUMP,
        "-D",
        "-b",
        "binary",
        "-m",
        machine,
        "-EL",
        "-z",
        "--adjust-vma=0x%X" % base,
        "--start-address=0x%X" % start,
        "--stop-address=0x%X" % end,
        os.fspath(path),
    ]
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError:
        raise Problem("%s is not installed. It is the NDS32 build of GNU binutils; see README.md." % OBJDUMP)
    if done.returncode or "\t" not in done.stdout:
        raise Problem("%s could not read that range: %s" % (OBJDUMP, done.stderr.strip()[:200]))
    return done.stdout


def guess_kind(path, data):
    """'flash' or 'rom', from the dump's own header, so the caller need not say which it is."""
    if data[:16] == b"KT_slv1b_flash__":
        return "flash"
    if b"KTselene" in data[0x1F000:]:
        return "rom"
    name = os.path.basename(path).lower()  # a truncated dump or another firmware: go by its name
    for kind, base in (("flash", FLASH_BASE), ("rom", ROM_BASE)):
        if re.search(r"(?<![a-z])%s(?![a-z])" % kind, name):  # not the rom in "from"
            print(
                "note: %s is taken for a %s dump by its name alone, and read as if it started at 0x%X"
                % (path, kind, base),
                file=sys.stderr,
            )
            return kind
    raise Problem(
        "%s has neither the flash tag nor the ROM name in it; if it really is a dump, "
        "put 'flash' or 'rom' in its file name" % path
    )


def run(main):
    """Every tool here as a program: a Problem is one line on stderr and exit 2."""
    kt0210.run_program(main, Problem)
