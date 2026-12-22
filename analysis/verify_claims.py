#!/usr/bin/env python3
"""verify_claims.py - check the main documented claims against a firmware dump of your own DAC.

The claims in docs/PROTOCOL.md and docs/SETTINGS-MAP.md that can be checked mechanically are checked
here against bytes you read out of your own device: the flash header, the settings block and its
band layout, the command hook in the flash code, and the ROM's report handler. It does not cover
every row of those documents (docs/VERIFY.md says what it leaves to you), so read a PASS as "this
holds on your DAC", not as "everything in the docs is proven".

    sudo tools/kt0210.py dump 0x80000 0x7900 flash.bin     # about half a minute
    sudo tools/kt0210.py dump 0x0     0x20000 rom.bin      # about two minutes
    analysis/verify_claims.py --flash flash.bin --rom rom.bin

Each line is PASS, FAIL or SKIP with what was expected and what was found, and the exit code is 0
only when nothing failed. FAIL is useful news: it most likely means your DAC runs a different
firmware than mine, and I would like to hear about it (see README.md).

The code checks need nds32le-elf-objdump (GNU binutils built for NDS32, e.g. the Arch package
nds32le-elf-binutils). Without it those checks say SKIP and everything else still runs.

MITNC-1.0 (MIT + NO CLAUDE), see LICENSE. Reads only files you provide; it never touches a device.
"""

import argparse
import hashlib
import re
import struct

import _shared
from _shared import Problem

kt0210 = _shared.kt0210
NAME_WIDTH = 60

# My own dumps, for comparison only: equal hashes mean identical firmware, different ones do not
# mean anything is wrong.
MINE = {
    "flash 0x80000 + 0x7900": "254830fd632468ec6c67feb68a6ddc1f5302901904ce1deaf68839ec550ff964",
    "ROM 0x0 + 0x20000": "3d1db8bb2016609ff3ff01695cfe83e22fa272985186b248f4a5978f55515331",
}

# The 15 playback and 5 microphone band frequencies of the factory settings, in Hz.
FACTORY_FREQS = [25, 40, 63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 16000, 25, 40, 63, 100, 160]


class Report:
    def __init__(self):
        self.passed = self.failed = self.skipped = 0

    def check(self, name, ok, detail=""):
        if ok is None:
            self.skipped += 1
            verdict = "SKIP"
        elif ok:
            self.passed += 1
            verdict = "PASS"
        else:
            self.failed += 1
            verdict = "FAIL"
        print("%s  %-*s %s" % (verdict, NAME_WIDTH, name, detail))

    def total(self):
        print("\n%d passed, %d failed, %d skipped" % (self.passed, self.failed, self.skipped))
        return 1 if self.failed else 0


def word(data, base, address):
    """The word at that address, or None when the dump is too short for it."""
    offset = address - base
    if offset < 0 or offset + 4 > len(data):
        return None
    return struct.unpack_from("<I", data, offset)[0]


def setting(flash, index):
    """Settings word `index` of the factory block, or None when the dump is too short."""
    return word(flash, _shared.FLASH_BASE, _shared.FACTORY_BLOCK + 4 * index)


def text_at(data, base, address, length):
    offset = address - base
    return data[offset : offset + length].split(b"\0")[0].decode("ascii", "replace")


def setting_text(flash, first, last):
    words = [setting(flash, i) for i in range(first, last)]
    return "" if None in words else kt0210.words_to_text(words)


def is_text(text):
    """Printable ASCII, and something at all: what a USB string looks like."""
    return bool(text) and all(32 <= ord(c) < 127 for c in text)


def shown(value):
    return "0x%08X" % value if value is not None else "dump too short"


def check_flash(flash, report):
    print("\n--- flash image, data (docs/PROTOCOL.md, docs/SETTINGS-MAP.md) ---")
    base = _shared.FLASH_BASE
    size = word(flash, base, base + 0x1C)
    tag = text_at(flash, base, base, 16)
    chip = text_at(flash, base, base + 16, 8)
    report.check("flash tag at 0x80000 is KT_slv1b_flash__", tag == "KT_slv1b_flash__", "found %s" % ascii(tag))
    report.check("chip id follows the tag", chip.strip() == "0210B02", "found %s" % ascii(chip.strip()))
    report.check(
        "size field at 0x8001C matches the dump",
        size == len(flash),
        "header says 0x%X, dump is 0x%X bytes" % (size or 0, len(flash)),
    )

    magic, end, dsp = setting(flash, 0), setting(flash, 255), setting(flash, 24)
    report.check("settings block starts with 0x12345678", magic == kt0210.MAGIC, shown(magic))
    report.check("and ends with it at index 255", end == kt0210.MAGIC, shown(end))
    report.check("DSP switch (index 24) is on", dsp == 1, shown(dsp))

    version = setting_text(flash, 5, 9)
    vendor = setting_text(flash, 156, 163)
    product = setting_text(flash, 163, 171)
    report.check("firmware string at indices 5..8", bool(re.match(r"^\d+\.\d+\.\d+", version)), ascii(version))
    report.check("USB vendor string at indices 156..162", is_text(vendor), ascii(vendor))
    report.check("USB product string at indices 163..170", is_text(product), ascii(product))
    vid, pid = (setting(flash, 183) or 0) >> 16, (setting(flash, 184) or 0) & 0xFFFF
    report.check(
        "USB ids at index 183 high / 184 low",
        vid not in (0, 0xFFFF) and pid not in (0, 0xFFFF),
        "%04x:%04x" % (vid, pid),
    )

    print("\n--- the EQ bands (docs/PROTOCOL.md: 'The EQ bands') ---")
    bands = []
    for number in range(20):
        first = kt0210.PLAYBACK_BAND0 + 2 * number
        word1, word2 = setting(flash, first), setting(flash, first + 1)
        if word1 is None or word2 is None:
            break
        bands.append((kt0210.decode_band(word1, word2), word1 & 0xFFFF))
    valid = [
        band
        for band, _ in bands
        if band["type"] in kt0210.TYPES and kt0210.FREQ_MIN <= band["freq_hz"] <= kt0210.FREQ_MAX
    ]
    report.check(
        "20 band slots at indices 53..92 decode as bands", len(valid) == 20, "%d of %d do" % (len(valid), len(bands))
    )
    if len(bands) < 20:
        report.check("the band layout", False, "the dump is too short to check the bands")
        return
    freqs = [band["freq_hz"] for band, _ in bands]
    report.check(
        "their frequency fields are sensible audio frequencies",
        all(10 <= f <= 24000 for f in freqs),
        "%s Hz" % ", ".join("%g" % f for f in freqs[:6]) + " ...",
    )
    report.check(
        "the first 15 rise from bass to treble",
        all(a < b for a, b in zip(freqs[:14], freqs[1:15])),
        "%g .. %g Hz" % (freqs[0], freqs[14]),
    )
    report.check(
        "the last 5 start over (the microphone EQ)",
        all(a < b for a, b in zip(freqs[15:], freqs[16:])) and freqs[15] < freqs[14],
        "%s Hz" % ", ".join("%g" % f for f in freqs[15:]),
    )
    gains = sorted({band["gain_db"] for band, _ in bands})
    qs = sorted({raw_q for _, raw_q in bands})
    report.check(
        "gain and Q fields are in range (0.1 dB and Q x 1000 units)",
        all(kt0210.GAIN_MIN <= g <= kt0210.GAIN_MAX for g in gains)
        and all(kt0210.Q_MIN * 1000 <= q <= kt0210.Q_MAX * 1000 for q in qs),
        "gains %s dB, Q fields %s" % (gains, qs),
    )
    rounded = [round(f) for f in freqs]
    report.check(
        "the factory frequencies documented here",
        rounded == FACTORY_FREQS,
        "the same" if rounded == FACTORY_FREQS else "yours: %s" % ", ".join("%g" % f for f in freqs),
    )
    enabled = sum(band["on"] for band, _ in bands)
    report.check("every band ships switched off (bit 31 clear)", enabled == 0, "%d are on" % enabled)


def listing_or_none(path, base, start, end, machine):
    """(the disassembly of that range, "") or (None, why) when objdump is missing or fails."""
    try:
        return _shared.objdump(path, base, start, end, machine), ""
    except Problem as why:
        return None, str(why)


def has_immediate(listing, value):
    """True when the listing COMPARES against this constant; objdump writes small ones as digits."""
    return re.search(r"\b(beqc|bnec|slti|sltsi|cmpi)\b[^\n]*#(0x%x|%d)\b" % (value, value), listing) is not None


def check_flash_code(path, report):
    print("\n--- flash code: the command hook (docs/PROTOCOL.md: 'Where this lives') ---")
    listing, why = listing_or_none(path, _shared.FLASH_BASE, 0x84CC4, 0x84D90, "nds32")
    if listing is None:
        report.check("the hook at 0x84CC4 compares the documented ops", None, why)
        return
    for op, what in (
        (0x21, "read a settings word"),
        (0x31, "write a settings word"),
        (0x32, "save"),
        (0x33, "factory reset"),
    ):
        found = has_immediate(listing, op)
        report.check(
            "op 0x%02X (%s) is compared in the hook" % (op, what),
            found,
            "found in the listing" if found else "not in 0x84CC4..0x84D90",
        )
    serial = sum(1 for op in range(0xF1, 0xFA) if has_immediate(listing, op))
    report.check(
        "the serial-number ops 0xF1..0xF9 are there too",
        serial >= 5,
        "%d of 9 found (they are compared in two chains)" % serial,
    )
    recognised = all(has_immediate(listing, op) for op in (0x21, 0x31, 0x32, 0x33))
    for op in (0x52, 0x57, 0x53, 0x43):
        hit = has_immediate(listing, op)
        report.check(
            "op 0x%02X (other KT tools) is NOT handled" % op,
            not hit if recognised else None,
            "cannot tell: this is not the hook the docs describe"
            if not recognised
            else "absent"
            if not hit
            else "FOUND: this DAC may speak the other protocol",
        )


def check_rom(rom, path, report):
    print("\n--- ROM (docs/PROTOCOL.md: 'Where this lives') ---")
    report.check("ROM dump is 128 KiB", len(rom) == 0x20000, "%d bytes" % len(rom))
    tail = text_at(rom, _shared.ROM_BASE, 0x1FFC0, 16)
    report.check("ROM name at 0x1FFC0", tail.startswith("KTselene"), ascii(tail))
    password = rom[0x1F798:0x1F7A0]
    report.check(
        "the report 0x54 password string at 0x1F798",
        password == b"12345678",
        "%s - never send this to a DAC you care about" % ascii(password),
    )
    at = rom.find(b"KT_slv1b_flash__")
    report.check("the flash tag the ROM looks for", at >= 0, "at 0x%X" % at if at >= 0 else "not in this dump")
    gp_setup = rom[0x1480:0x1484] == bytes.fromhex("45d43588")
    report.check(
        "global pointer setup at 0x1480",
        gp_setup,
        "movi $gp, #0x%X" % _shared.GP if gp_setup else rom[0x1480:0x1484].hex(" "),
    )
    listing, why = listing_or_none(path, _shared.ROM_BASE, 0x1BFEC, 0x1C090, "n1h_v3")
    if listing is None:
        report.check("the report 0x4B handler at 0x1BFEC", None, why)
        return
    report.check(
        "the handler at 0x1BFEC compares op 0x88 (raw memory write)", has_immediate(listing, 0x88), "see docs/SAFETY.md"
    )
    report.check("and op 0x08 (read memory)", has_immediate(listing, 8), "")


def print_hashes(dumps):
    """For your records, and to see whether your firmware is byte for byte mine. Not a check."""
    print("\n--- SHA-256, next to mine (different is not wrong) ---")
    for name, data in dumps:
        digest = hashlib.sha256(data).hexdigest()
        print("%-24s %s%s" % (name, digest, "   (identical to mine)" if digest == MINE[name] else ""))
        if digest != MINE[name]:
            print("%-24s mine: %s" % ("", MINE[name]))


def main():
    p = argparse.ArgumentParser(description="Check this repository's main claims against your own dump.")
    p.add_argument("--flash", help="dump of 0x80000 + 0x7900 (tools/kt0210.py dump)")
    p.add_argument("--rom", help="dump of 0x0 + 0x20000")
    args = p.parse_args()
    if args.flash is None and args.rom is None:
        p.error("give at least --flash or --rom")
    report = Report()
    dumps = []
    if args.flash is not None:
        flash = _shared.read_binary(args.flash)
        check_flash(flash, report)
        check_flash_code(args.flash, report)
        dumps.append(("flash 0x80000 + 0x7900", flash))
    if args.rom is not None:
        rom = _shared.read_binary(args.rom)
        check_rom(rom, args.rom, report)
        dumps.append(("ROM 0x0 + 0x20000", rom))
    print_hashes(dumps)
    return report.total()


if __name__ == "__main__":
    _shared.run(main)
