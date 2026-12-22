#!/usr/bin/env python3
"""decode_ram.py - read the DSP's live working structures out of a RAM dump.

The settings table is what you send the DAC; these are the structures the firmware builds from it
and the audio code actually reads. Comparing the two is how you tell "the write arrived" from "the
write reached the sound".

    sudo tools/kt0210.py peek 0x42B70 --words 40 > eq.txt
    analysis/decode_ram.py --eq eq.txt

    sudo tools/kt0210.py peek 0x4BB7C --words 8 > band.txt
    analysis/decode_ram.py --band band.txt

    sudo tools/kt0210.py peek 0x4C244 --words 80 > modules.txt
    analysis/decode_ram.py --modules modules.txt

The layouts were read from the firmware's own code (ROM 0xCB10 for a band, ROM 0x17AB8 for the
modules) and checked against live memory on one device; the offsets are the ones in this file, and
docs/PROTOCOL.md lists the structures. Addresses differ between firmware versions, so treat them as
a starting point, not a promise.
"""

import argparse
import math
import struct

import _shared
from _shared import Problem

EQ_OBJECT_PLAYBACK = 0x42B70  # 15 bands
EQ_OBJECT_MIC = 0x42AD8  # 5 bands
MODULES_BASE = 0x4C244  # the four module structs, in the order below


def floats(data, start, address, count):
    return list(struct.unpack("<%df" % count, _shared.window(data, start, address, 4 * count)))


def decode_eq_object(start, data, bands):
    """Filter and parameter pointers, the coefficient buffer and the band count."""
    words = _shared.words_at(data, start, start, 0x26)  # refuses a dump that is too short
    print("EQ object at 0x%05X" % start)
    print("  filters:    " + " ".join("0x%05X" % w for w in words[:bands]))
    print("  parameters: " + " ".join("0x%05X" % w for w in words[15 : 15 + bands]))
    print("  coefficient buffer: 0x%05X   band count: %d" % (words[0x90 // 4], data[0x94]))
    print("\nEach parameter pointer above can be dumped and read with --band.")


def decode_band(start, data):
    """One band parameter struct: +0 frequency, +4 Q, +8 gain, +0xC rate, +0x10 type, +0x11 enable."""
    if len(data) < 0x12:
        raise Problem("a band struct is 18 bytes; this dump has %d" % len(data))
    freq, q = struct.unpack_from("<II", data, 0)
    gain = struct.unpack_from("<h", data, 8)[0]
    rate = struct.unpack_from("<I", data, 0xC)[0]
    kind = _shared.kt0210.TYPES.get(data[0x10], data[0x10])
    print("band parameters at 0x%05X" % start)
    print(
        "  %.1f Hz, Q %.3f, gain %+.1f dB, %s, sample rate %d, %s"
        % (freq / 10, q / 1000, gain / 10, kind, rate, "ON" if data[0x11] else "off (bypassed)")
    )
    if not data[0x11]:
        print("  A band that is off is bypassed in the audio path, whatever its gain says.")


def decode_modules(start, data):
    """The four processing modules the ROM builds from indices 25-50, plus the gain ramps."""

    def f(address, count=1):
        return floats(data, start, address, count)

    level = MODULES_BASE
    expander = MODULES_BASE + 0x4C
    gate = MODULES_BASE + 0xB0
    limiter = MODULES_BASE + 0x104
    gains = (
        (MODULES_BASE + 0x11C, "microphone gain (index 25)"),
        (MODULES_BASE + 0x128, "playback gain, first channel (index 26 low)"),
        (MODULES_BASE + 0x134, "playback gain, second channel (index 26 high)"),
    )
    _shared.window(data, start, MODULES_BASE, 0x140)  # refuses a dump that holds only part of it

    print("level detector, playback (indices 27-29), at 0x%05X" % level)
    values = f(level, 6)
    print(
        "  high %.1f dB, low %.1f dB, hold %.0f ms, attack %.1f ms, release %.1f ms, rate %.0f Hz, %s"
        % (
            values[2],
            values[3],
            values[4],
            values[0],
            values[1],
            values[5],
            "on" if data[level + 0x18 - start] else "off",
        )
    )

    print("\nexpander, microphone (indices 49-50), at 0x%05X" % expander)
    values = f(expander, 5)
    print(
        "  ratio %.2f, threshold %.1f dB, times %.1f / %.1f ms, %s"
        % (values[0], values[1], values[2], values[3], "on" if data[expander + 0x18 - start] else "off")
    )

    print("\nnoise gate, microphone (indices 37-39), at 0x%05X" % gate)
    values = f(gate, 8)
    print(
        "  thresholds %.1f / %.1f dB, hold %.1f ms, noise time %.1f ms, times %.1f / %.1f ms, "
        "gate level %.1f dB, %s"
        % (
            values[0],
            values[1],
            values[2],
            values[3],
            values[4],
            values[5],
            values[7],
            "on" if data[gate + 0x22 - start] else "off",
        )
    )

    print("\nlimiter, playback (indices 44-46), at 0x%05X" % limiter)
    values = f(limiter, 5)
    print(
        "  threshold %.1f dB, times %.1f / %.1f ms, detector %.1f / %.1f ms, soft knee %s, %s"
        % (
            values[0],
            values[1],
            values[2],
            values[3],
            values[4],
            "yes" if data[limiter + 0x16 - start] else "no",
            "on" if data[limiter + 0x17 - start] else "off",
        )
    )

    print("\ndigital gains (Q13: 8192 = 0 dB), each ramping towards its target:")
    for address, name in gains:
        target, current = struct.unpack_from("<ii", data, address - start)
        step = struct.unpack_from("<h", data, address + 8 - start)[0]
        print(
            "  %-42s target %6d (%+.2f dB), now %6d, step %d"
            % (name, target, 20 * math.log10(max(target, 1) / 8192), current, step)
        )


def main():
    p = argparse.ArgumentParser(description="Decode the DSP's live structures from a RAM dump.")
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument(
        "--eq",
        metavar="FILE",
        help="an EQ object (0x%05X playback, 0x%05X microphone)" % (EQ_OBJECT_PLAYBACK, EQ_OBJECT_MIC),
    )
    what.add_argument("--band", metavar="FILE", help="one band parameter struct")
    what.add_argument("--modules", metavar="FILE", help="the module block at 0x%05X" % MODULES_BASE)
    p.add_argument("--band-count", type=int, default=15, help="with --eq: how many bands this object has")
    args = p.parse_args()

    path = next(f for f in (args.eq, args.band, args.modules) if f is not None)
    start, data = _shared.read_hex_dump(path)
    if args.eq is not None:
        decode_eq_object(start, data, args.band_count)
    elif args.band is not None:
        decode_band(start, data)
    else:
        decode_modules(start, data)
    return 0


if __name__ == "__main__":
    _shared.run(main)
