#!/usr/bin/env python3
"""show_settings.py - print the 256 settings words of your own DAC with what each one means.

    analysis/show_settings.py --flash flash.bin              what the DAC boots with
    analysis/show_settings.py --flash flash.bin --bands       just the EQ, decoded
    analysis/show_settings.py --flash flash.bin --saved       the copy command 0x32 wrote, if any
    analysis/show_settings.py --ram live.txt                  the live table, from `kt0210.py peek`

The meanings come from docs/SETTINGS-MAP.md; the values come from your dump. An index with no label
is one I found no code for, and it is printed as plain numbers; "(guess)" marks a label the code
does not settle.

Make the inputs with:
    sudo tools/kt0210.py dump 0x80000 0x7900 flash.bin
    sudo tools/kt0210.py peek 0x4513C --words 256 > live.txt
"""

import argparse

import _shared
from _shared import Problem

# Short labels for docs/SETTINGS-MAP.md. Ranges are inclusive. Keep this in step with that file.
LABELS = [
    (0, 0, "magic word (data: the boot code checks index 255)"),
    (1, 1, "no code found that reads it"),
    (5, 16, "firmware version, build date, build time, build id"),
    (21, 21, "start of the audio parameter block"),
    (24, 24, "DSP switch: EQ, limiter, fixed gain, microphone chain"),
    (25, 25, "microphone digital gain, Q13 (8192 = 0 dB)"),
    (26, 26, "playback fixed digital gain, one Q13 value per channel"),
    (27, 29, "level detector: thresholds, hold and times"),
    (37, 39, "microphone noise gate"),
    (44, 46, "playback limiter"),
    (49, 50, "microphone downward expander"),
    (51, 52, "no code found that reads them (52 is NOT an EQ switch)"),
    (53, 82, "playback EQ, 15 bands"),
    (83, 92, "microphone EQ, 5 bands"),
    (153, 153, "jack and headset detection setup"),
    (156, 162, "USB manufacturer string"),
    (163, 170, "USB product string"),
    (171, 178, "USB serial string"),
    (179, 181, "pointers to those strings, rewritten at boot"),
    (182, 182, "string buffer sizes"),
    (183, 183, "string buffer size, and the USB vendor id in the high half"),
    (184, 184, "USB product id (low), microphone sample rates (high)"),
    (185, 185, "playback sample rates, max power, jack state, mic format"),
    (186, 186, "bits 0-1 read by the USB streaming-state code"),
    (190, 190, "microphone preamp gain step (guess)"),
    (191, 192, "analogue output gain step per channel (guess)"),
    (193, 200, "harmonic-distortion compensation, two sets (guess)"),
    (201, 202, "crosstalk cancellation; the firmware rewrites these"),
    (255, 255, "end marker, checked at boot"),
]
STRINGS = (
    (156, 163, "USB manufacturer"),
    (163, 171, "USB product"),
    (171, 179, "USB serial"),
    (5, 9, "firmware"),
    (9, 13, "build date"),
    (13, 16, "build time"),
)


def label_for(index):
    for first, last, text in LABELS:
        if first <= index <= last:
            return text
    return ""


def print_bands(words):
    for name, first, count in (("playback", kt_band0(False), 15), ("microphone", kt_band0(True), 5)):
        print("\n%s EQ, %d bands (indices %d-%d):" % (name, count, first, first + 2 * count - 1))
        print("\n".join(_shared.kt0210.band_table(words, first, count)))


def kt_band0(mic):
    return _shared.kt0210.MIC_BAND0 if mic else _shared.kt0210.PLAYBACK_BAND0


def main():
    p = argparse.ArgumentParser(description="Print a KT0210 settings block with what each index means.")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--flash", help="a dump of 0x80000 + 0x7900")
    source.add_argument("--ram", help="`kt0210.py peek` output of the live table at 0x4513C")
    p.add_argument(
        "--saved", action="store_true", help="with --flash: read the saved copy at 0x81000 instead of the factory block"
    )
    p.add_argument("--bands", action="store_true", help="only the EQ bands, decoded")
    p.add_argument("--all", action="store_true", help="include the words that are zero")
    args = p.parse_args()

    if args.saved and args.flash is None:
        p.error("--saved goes with --flash")
    if args.flash is not None:
        flash = _shared.read_binary(args.flash)
        words = _shared.settings_words(flash)
        where = "factory block at 0x%X of %s" % (_shared.FACTORY_BLOCK, args.flash)
    else:
        start, data = _shared.read_hex_dump(args.ram)
        if len(data) < 4 * _shared.TABLE_WORDS:
            raise Problem(
                "%s holds %d bytes; the table is %d. Dump 256 words from 0x%X."
                % (args.ram, len(data), 4 * _shared.TABLE_WORDS, _shared.LIVE_TABLE)
            )
        words = _shared.words_at(data, start, _shared.LIVE_TABLE, _shared.TABLE_WORDS)
        where = "live table at 0x%05X of %s" % (_shared.LIVE_TABLE, args.ram)

    if not words[0] == words[255] == 0x12345678:
        raise Problem(
            "no settings table there: %s should start and end with 0x12345678, "
            "found 0x%08X and 0x%08X" % (where, words[0], words[255])
        )
    if args.saved:  # only now: a file without a factory block is no flash dump
        words = _shared.settings_words(flash, _shared.SAVED_BLOCK)
        where = "saved copy at 0x%X of %s" % (_shared.SAVED_BLOCK, args.flash)
        if words[255] != 0x12345678:  # the word the boot code checks (0x813FC)
            print(
                "note: 0x%X does not end with the magic word, so nothing is saved there and the "
                "DAC boots from the factory block.\n" % _shared.SAVED_BLOCK
            )
    print("%s\n" % where)
    if args.bands:
        print_bands(words)
        return 0

    print("%4s  %-10s %-6s %12s %7s %7s  %s" % ("idx", "value", "text", "signed", "high", "low", "meaning"))
    for index, value in enumerate(words):
        if not value and not args.all:
            continue
        print(
            "%4d  0x%08X %-6s %12d %7d %7d  %s"
            % (
                index,
                value,
                _shared.as_text(value),
                _shared.signed(value),
                _shared.signed(value >> 16, half=True),
                _shared.signed(value, half=True),
                label_for(index),
            )
        )

    print()
    for first, last, name in STRINGS:
        text = _shared.kt0210.words_to_text(words[first:last])
        if text:
            print("%-18s (indices %3d-%-3d): %r" % (name, first, last - 1, text))
    print_bands(words)
    return 0


if __name__ == "__main__":
    _shared.run(main)
