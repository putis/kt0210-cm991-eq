"""synthetic.py - test fixtures built from the documented layout, with no vendor bytes in them.

The flash image and settings table here are written from docs/PROTOCOL.md and docs/SETTINGS-MAP.md
alone: a header, a settings block, erased flash elsewhere. They let the tests run every tool without
a DAC and without a firmware dump.
"""

import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, os.path.join(HERE, "..", "analysis"))

MAGIC = 0x12345678
FLASH_BASE = 0x80000
FLASH_SIZE = 0x7900  # what `dump 0x80000 0x7900` reads
SAVED_OFFSET = 0x1000  # 0x81000, the saved copy
FACTORY_OFFSET = 0x2000  # 0x82000, the factory block
LIVE_TABLE = 0x4513C  # the settings table in RAM
FACTORY_FREQS = [25, 40, 63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 16000, 25, 40, 63, 100, 160]
OFF_BAND = 0xFFC402C3  # -6.0 dB, Q 0.707, the first word of every factory band


def buffered():
    """The environment without PYTHONUNBUFFERED, which would hide output lost at interpreter exit."""
    return {name: value for name, value in os.environ.items() if name != "PYTHONUNBUFFERED"}


def text_words(text, count):
    """A string as `count` settings words, zero padded, the way the table stores it."""
    raw = text.encode("ascii")
    return list(struct.unpack("<%dI" % count, raw + b"\0" * (4 * count - len(raw))))


def settings_table(version="1.0.1_TEST"):
    """A table shaped like the factory one: magic at both ends, DSP on, 20 bands switched off."""
    words = [0] * 256
    words[0] = words[255] = MAGIC
    words[5:9] = text_words(version, 4)
    words[24] = 1
    for number, freq in enumerate(FACTORY_FREQS):
        words[53 + 2 * number] = OFF_BAND
        words[54 + 2 * number] = freq * 10
    words[156:163] = text_words("KTMicro", 7)
    words[163:171] = text_words("TEST DAC", 8)
    words[183], words[184] = 0x2B890020, 0x01807565
    return words


def with_band(words, index, gain_q, freq_type_on):
    """A copy of the table with one band's two words replaced."""
    words = list(words)
    words[index], words[index + 1] = gain_q, freq_type_on
    return words


def flash_image(words=None):
    """0x7900 bytes from 0x80000: the header, erased flash at the saved copy, the factory block."""
    image = bytearray(FLASH_SIZE)
    image[0:16] = b"KT_slv1b_flash__"
    image[16:24] = b"0210B02 "
    struct.pack_into("<I", image, 0x1C, FLASH_SIZE)
    image[SAVED_OFFSET:FACTORY_OFFSET] = b"\xff" * (FACTORY_OFFSET - SAVED_OFFSET)
    struct.pack_into("<256I", image, FACTORY_OFFSET, *(settings_table() if words is None else words))
    return bytes(image)


def pattern_word(address):
    """A different word at every address, so a read that slips by one shows."""
    return (address * 2654435761 + 0x9E3779B9) & 0xFFFFFFFF


def hex_dump(start, data):
    """The text `kt0210.py peek` prints, which the analysis tools read back."""
    lines = []
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append("%08X  %-47s  |%s|" % (start + offset, chunk.hex(" "), text))
    return "\n".join(lines) + "\n"
