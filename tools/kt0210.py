#!/usr/bin/env python3
"""kt0210.py - read and change the settings of a KTMicro KT0210 USB DAC from Linux.

Written for the UGREEN CM991 (USB 2b89:7565, chip id 0210B02, firmware 1.0.1_251016_B1), whose
protocol is documented in docs/PROTOCOL.md. It speaks the firmware's own vendor commands on HID
report 0x4B; it does not need a kernel driver, a vendor app or a bootloader.

    tools/kt0210.py selftest                frame builders and decoders, no device and no sudo needed
    sudo tools/kt0210.py info               what is plugged in, which firmware, where it boots from
    sudo tools/kt0210.py eq                 the 15 playback bands and the DSP switch (--mic: microphone bands)
    sudo tools/kt0210.py read 53            one settings word (op 0x21)
    sudo tools/kt0210.py peek 0x80000 --words 8                memory words (op 0x08)
    sudo tools/kt0210.py dump 0x80000 0x7900 flash.bin         memory to a file, read twice, with a SHA-256
    sudo tools/kt0210.py eq set 11 --freq 4000 --gain -6 --q 0.7 --on --yes    one band, live
    sudo tools/kt0210.py eq off 11 --yes    switch that band off again
    sudo tools/kt0210.py save --yes         keep the current settings across a replug (writes flash)
    sudo tools/kt0210.py factory-reset --yes    erase that saved copy, back to the factory settings

Safety, by design:
  * Only five documented commands can leave this program: 0x08 (read memory), 0x21 (read a settings
    word), 0x31 (write a settings word), 0x32 (save), 0x33 (factory reset). check_frame() is the last
    gate before any byte goes out. It cannot build the raw memory write (op 0x88), the serial-number
    ops (0xF1..0xF9) or a bootloader frame (report 0x54 with its password); docs/SAFETY.md says why
    each of them is left out.
  * Everything that changes the device needs --yes on the command line.
  * Before any change it checks that the device answers with the settings table layout this tool
    knows. --force skips that check, except for the settings the firmware itself depends on
    (indices 0, 255 and 149 up) and for filter types it does not have, where it only lifts write's
    own refusal; see docs/SAFETY.md.
  * A settings write lives in RAM only. Unplugging the DAC restores what is in flash, unless you ran
    save. That is the undo button for every experiment here.

Linux only (it talks to /dev/hidraw*), Python 3.8+, standard library only. Needs root, because hidraw
nodes belong to root; see README.md for a udev rule if you would rather not use sudo.

MITNC-1.0 (MIT + NO CLAUDE), see LICENSE. The protocol notes it implements were written from my own
measurements and from a disassembly of the firmware of a DAC I own; no vendor code is included.
"""

import argparse
import errno
import fcntl
import glob
import hashlib
import os
import random
import select
import struct
import sys
import time

VID, PID = 0x2B89, 0x7565  # UGREEN CM991; override with --vid / --pid
REPORT_KT = 0x4B  # the vendor report this firmware listens on
REPORT_BYTES = 11  # report id + 10 data bytes

OP_PEEK = 0x08  # read a 32-bit word of memory, answers
OP_TABLE_READ = 0x21  # read settings word [index], answers
OP_TABLE_WRITE = 0x31  # write settings word [index], applies live, acks
OP_SAVE = 0x32  # save the live settings table to flash, acks, drops off USB ~1 s
OP_FACTORY_RESET = 0x33  # erase that saved copy and reboot, acks, drops off USB ~1 s
SENDABLE = (OP_PEEK, OP_TABLE_READ, OP_TABLE_WRITE, OP_SAVE, OP_FACTORY_RESET)

TABLE_WORDS = 256  # the settings table is 256 words
IDX_MAGIC, IDX_END = 0, 255  # both hold 0x12345678 on a valid table
MAGIC = 0x12345678
# The DSP switch: bit 0 gates the EQ, the limiter, the fixed gain and the whole microphone chain.
IDX_DSP = 24
IDX_VERSION = (5, 17)  # firmware text, build date, build time, build id
KNOWN_FIRMWARE = "1.0.1_251016_B1"  # the one device these notes were written on
RISKY_INDICES = "indices 0, 255 and everything from 149 up (USB strings and ids, jack detection)"
PLAYBACK_BAND0, PLAYBACK_BANDS = 53, 15
MIC_BAND0, MIC_BANDS = 83, 5

# Only the regions this chip is known to map. A read is a raw load in the firmware, so an address
# that is mapped nowhere can hang the DAC until it is unplugged (docs/SAFETY.md).
PEEK_RANGES = (
    (0x00000000, 0x00020000),  # ROM
    (0x00040000, 0x00050000),  # RAM
    (0x00080000, 0x00088000),  # the flash window
)
FLASH_BASE = 0x80000
SAVED_MAGIC_ADDR = 0x813FC  # a saved settings copy ends here with MAGIC
FACTORY_BLOCK = 0x82000  # the factory settings block in flash

# The firmware clamps an enabled band to these (ROM 0xCB10), except that a pass filter with a Q above
# 5, or with gain 0, is not clamped but switched off (ROM 0xC650).
FREQ_MIN, FREQ_MAX = 15.0, 20000.0  # Hz
Q_MIN, Q_MAX, Q_MAX_OTHER = 0.2, 60.0, 5.0  # 60 for the peak filter, 5 for the other four
GAIN_MIN, GAIN_MAX = -60.0, 24.0  # dB
# The five filter types the firmware computes coefficients for; docs/MEASUREMENTS.md compares each,
# measured on the device, with its textbook biquad.
TYPES = {0: "peak", 1: "lowpass", 2: "highpass", 3: "lowshelf", 4: "highshelf"}
TYPE_NUMBERS = {name: number for number, name in TYPES.items()}


class Refused(Exception):
    """Raised before anything is sent. Nothing left the program when you see this."""


# ---------------------------------------------------------------- frames


def frame(op, addr, value=0):
    """One 11-byte report: [0x4B][address, 4 bytes low byte first][op][0][value, 4 bytes low first].

    For ops 0x21 and 0x31 the address field is a settings index (0..255), for 0x32 and 0x33 it is 0,
    for op 0x08 it is a word-aligned memory address.
    """
    if op not in SENDABLE:
        raise Refused("op 0x%02x is not one of the commands this tool may send" % op)
    if not 0 <= value < 2**32:
        raise Refused("value 0x%x does not fit in 32 bits" % value)
    if op in (OP_TABLE_READ, OP_TABLE_WRITE) and not 0 <= addr < TABLE_WORDS:
        raise Refused(
            "settings index %d is outside 0..%d (the firmware does not check this, so this tool does)"
            % (addr, TABLE_WORDS - 1)
        )
    if op in (OP_SAVE, OP_FACTORY_RESET) and addr:
        raise Refused("op 0x%02x takes address 0" % op)
    if op == OP_PEEK and not peek_allowed(addr):
        raise Refused(
            "0x%08X is not a word-aligned address in a region this chip maps (%s)"
            % (addr, ", ".join("0x%X..0x%X" % r for r in PEEK_RANGES))
        )
    return check_frame(bytes([REPORT_KT]) + addr.to_bytes(4, "little") + bytes([op, 0]) + value.to_bytes(4, "little"))


def peek_allowed(address):
    """True for a word-aligned address in a region this chip maps."""
    return address % 4 == 0 and any(low <= address < high for low, high in PEEK_RANGES)


def check_frame(data):
    """The last gate before bytes leave: the finished bytes are checked again, on their own.

    frame() has its own guards, but this gate reads only the bytes, so a frame assembled in any
    other way cannot slip through either.
    """
    data = bytes(data)
    if len(data) != REPORT_BYTES or data[0] != REPORT_KT or data[5] not in SENDABLE or data[6] != 0:
        raise Refused("not a frame this tool may send: " + data.hex(" "))
    op, address = data[5], int.from_bytes(data[1:5], "little")
    value = int.from_bytes(data[7:11], "little")
    if op in (OP_TABLE_READ, OP_TABLE_WRITE) and address >= TABLE_WORDS:
        raise Refused("frame would address settings index %d: %s" % (address, data.hex(" ")))
    if op == OP_TABLE_READ and value:
        raise Refused("a settings read carries no value: " + data.hex(" "))
    if op in (OP_SAVE, OP_FACTORY_RESET) and (address or value):
        raise Refused("op 0x%02X takes no address and no value: %s" % (op, data.hex(" ")))
    if op == OP_PEEK and (value or not peek_allowed(address)):
        raise Refused("frame would read 0x%08X: %s" % (address, data.hex(" ")))
    return data


def answer_value(report):
    """The value a settings answer or an ack carries: [0x4B][index x4][op][0][value x4], bytes 7..10."""
    return int.from_bytes(report[7:11], "little")


def peek_value(report):
    """The word a memory answer carries: [0x4B][word x4][zeros], bytes 1..4."""
    return int.from_bytes(report[1:5], "little")


def is_answer(report, op, addr=None):
    """True when this input report is the answer to the frame we just sent."""
    if len(report) < 7 or report[0] != REPORT_KT:
        return False
    if op == OP_PEEK:  # a memory answer carries the word and zeros, with no op echo
        return len(report) >= 11 and report[5] == 0 and not any(report[6:11])
    if len(report) < 11 or report[5] != op:
        return False
    return addr is None or int.from_bytes(report[1:5], "little") == addr


# ---------------------------------------------------------------- band encoding


def decode_band(word1, word2):
    """The two words of one band -> a readable dict. See docs/PROTOCOL.md."""
    return {
        "gain_db": struct.unpack("<h", struct.pack("<H", word1 >> 16))[0] / 10.0,
        "q": (word1 & 0xFFFF) / 1000.0,
        "freq_hz": (word2 & 0xFFFFF) / 10.0,
        "type": (word2 >> 28) & 7,
        "on": bool(word2 >> 31),
    }


def band_problem(freq_hz=None, gain_db=None, q=None, type_=None):
    """What is wrong with these band values, or None. Any value may be left out (None).

    The firmware would silently clamp such a value or switch the filter off; refusing beats both."""
    if type_ is not None and type_ not in TYPES:
        return "filter type %s is not one the firmware computes (%s)" % (
            type_,
            ", ".join("%d = %s" % t for t in sorted(TYPES.items())),
        )
    if freq_hz is not None and not FREQ_MIN <= freq_hz <= FREQ_MAX:
        return "frequency %g Hz is outside %g..%g Hz" % (freq_hz, FREQ_MIN, FREQ_MAX)
    if gain_db is not None and not GAIN_MIN <= gain_db <= GAIN_MAX:
        return "gain %g dB is outside %g..%g dB" % (gain_db, GAIN_MIN, GAIN_MAX)
    if type_ in (1, 2) and gain_db is not None and round(gain_db * 10) == 0:
        return (
            "the firmware switches a %s filter off when its gain is 0; give any other gain, it does not "
            "change the curve" % TYPES[type_]
        )
    q_max = Q_MAX if type_ in (None, 0) else Q_MAX_OTHER
    if q is not None and not Q_MIN <= q <= q_max:
        kind = "" if type_ is None else " for a %s filter" % TYPES[type_]
        return "Q %g is outside %g..%g%s" % (q, Q_MIN, q_max, kind)
    return None


def encode_band(freq_hz, gain_db, q, type_=0, on=True):
    """A band -> its two words. Refuses values the firmware would clamp, instead of silently clamping."""
    problem = band_problem(freq_hz, gain_db, q, type_)
    if problem:
        raise Refused(problem)
    gain = round(gain_db * 10) & 0xFFFF
    word1 = (gain << 16) | round(q * 1000) & 0xFFFF
    word2 = (int(on) << 31) | (type_ << 28) | round(freq_hz * 10)
    return word1, word2


def band_index(number, mic=False):
    """Settings index of the first word of playback band 0..14 or microphone band 0..4."""
    first, count = (MIC_BAND0, MIC_BANDS) if mic else (PLAYBACK_BAND0, PLAYBACK_BANDS)
    if not 0 <= number < count:
        raise Refused(
            "band %d does not exist (%s has bands 0..%d)"
            % (number, "the microphone EQ" if mic else "the playback EQ", count - 1)
        )
    return first + 2 * number


def words_to_text(words):
    """Settings words -> the string they hold, up to the first zero byte."""
    raw = b"".join(struct.pack("<I", w) for w in words)
    return raw.split(b"\0")[0].decode("ascii", "replace")


def band_table(words, first, count):
    """The lines that show `count` bands from settings index `first` (words: a list or a dict)."""
    lines = ["  %4s  %-7s %12s %10s %8s  %-9s %s" % ("band", "index", "frequency", "gain", "Q", "type", "state")]
    for number in range(count):
        index = first + 2 * number
        band = decode_band(words[index], words[index + 1])
        lines.append(
            "  %4d  %3d/%-3d %9.1f Hz %+7.1f dB %8.3f  %-9s %s"
            % (
                number,
                index,
                index + 1,
                band["freq_hz"],
                band["gain_db"],
                band["q"],
                TYPES.get(band["type"], band["type"]),
                "ON" if band["on"] else "off",
            )
        )
    return lines


# ---------------------------------------------------------------- the device


class Device:
    """One KT0210 on hidraw, with the request/answer loop its firmware expects."""

    leftovers = True  # memory answers may still be on their way, from an earlier run too

    def __init__(self, vid=VID, pid=PID, node=None):
        self.vid, self.pid = vid, pid
        self.node, self.usb_dir = check_node(node, vid, pid) if node is not None else find_device(vid, pid)
        try:
            self.fd = os.open(self.node, os.O_RDWR | os.O_NONBLOCK)
        except OSError as e:
            raise SystemExit(
                "cannot open %s: %s (run with sudo, or see the udev rule in README.md)"
                % (self.node, os.strerror(e.errno))
            )
        try:  # every open handle gets every answer, and a memory answer
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # does not say which address it is for
        except OSError:
            os.close(self.fd)
            raise SystemExit("%s is in use by another kt0210.py; wait for it to finish" % self.node)
        self.poller = select.poll()
        self.poller.register(self.fd, select.POLLIN)
        self.sent = self.retries = self.ignored = 0
        self.last_frame = None

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def ask(self, op, addr=0, value=0, timeout=0.3, tries=4):
        """Send one frame, return its answer report, or None if the firmware stayed silent. Every other
        report that comes in meanwhile (headset buttons, late answers) is skipped."""
        out = frame(op, addr, value)
        if op == OP_PEEK and self.leftovers:
            self.fence()
        self.last_frame = out
        for attempt in range(tries):
            try:
                os.write(self.fd, out)
            except OSError as e:  # the DAC left the bus, or the port went down
                raise DeviceGone(errno.errorcode.get(e.errno, e.errno))
            self.sent += 1
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                if not self.poller.poll(max(1, int(left * 1000))):
                    continue
                try:
                    report = os.read(self.fd, 64)
                except BlockingIOError:
                    continue
                except OSError as e:  # save and factory reset take the DAC off USB
                    raise DeviceGone(errno.errorcode.get(e.errno, e.errno))
                if is_answer(report, op, addr if op != OP_PEEK else None):
                    return bytes(report)
                self.ignored += 1
            if op == OP_PEEK:  # this try may still be answered, later
                self.leftovers = True
            if attempt + 1 < tries:
                self.retries += 1
                time.sleep(0.05)
        return None

    def fence(self):
        """Wait until no memory answer is on its way any more. A memory answer does not say which address
        it is for; a settings answer names its index, and the firmware answers in order, so once this
        one is here, every older answer has come in and been skipped. Two indices, picked anew each
        time, because a late answer to an earlier fence must not pass for an answer to this one."""
        self.leftovers = False
        for index in random.sample(range(TABLE_WORDS), 2):
            if self.ask(OP_TABLE_READ, index, tries=8) is None:
                raise SystemExit(
                    "stopped: no answer to a settings read (op 0x21). Without one, a late answer to an "
                    "earlier memory read could pass for the next one."
                )

    def peek_word(self, address):
        """One 32-bit word of memory (op 0x08), or None."""
        answer = self.ask(OP_PEEK, address)
        return None if answer is None else peek_value(answer)

    def read_index(self, index):
        """One settings word (op 0x21), or None."""
        answer = self.ask(OP_TABLE_READ, index)
        return None if answer is None else answer_value(answer)

    def read_indices(self, indices):
        out = {}
        for index in indices:
            word = self.read_index(index)
            if word is None:
                raise SystemExit("no answer for settings index %d after 4 tries" % index)
            out[index] = word
        return out

    def write_index(self, index, value):
        """Write one settings word (op 0x31). Returns the ack value: 3 for indices 21..148 and
        190..202, 1 for the rest. It marks the index range, not an effect (docs/PROTOCOL.md)."""
        answer = self.ask(OP_TABLE_WRITE, index, value)
        if answer is None:
            raise SystemExit("index %d was not acked; nothing can be said about what arrived" % index)
        return answer_value(answer)


class DeviceGone(Exception):
    """The DAC left the bus mid-command. Expected after save and factory reset."""


def check_node(node, vid, pid):
    """A hidraw node named by hand: make sure it really is the device the ids name."""
    name = os.path.basename(node.rstrip("/"))
    uevent = "/sys/class/hidraw/%s/device/uevent" % name
    want = "HID_ID=0003:%08X:%08X" % (vid, pid)
    try:
        with open(uevent) as f:
            text = f.read().upper()
    except OSError:
        raise SystemExit("%r is not a hidraw node of this system" % node)
    if want not in text:
        raise SystemExit("%s is not a %04x:%04x device; refusing to send vendor frames to it" % (node, vid, pid))
    interface = os.path.dirname(os.path.realpath("/sys/class/hidraw/%s/device" % name))
    return "/dev/" + name, os.path.dirname(interface)


def find_device(vid, pid):
    want = "HID_ID=0003:%08X:%08X" % (vid, pid)
    found = []
    for path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            with open(path + "/device/uevent") as f:
                uevent = f.read().upper()
        except OSError:
            continue
        if want in uevent:
            interface = os.path.dirname(os.path.realpath(path + "/device"))
            found.append(("/dev/" + os.path.basename(path), os.path.dirname(interface)))
    if not found:
        raise SystemExit("no USB device %04x:%04x with a HID interface is plugged in" % (vid, pid))
    if len(found) > 1:
        raise SystemExit("several hidraw nodes for %04x:%04x; name one with --node" % (vid, pid))
    if not os.access(found[0][0], os.R_OK | os.W_OK):
        raise SystemExit(
            "%s is not readable and writable for this user; run with sudo "
            "or install the udev rule from README.md" % found[0][0]
        )
    return found[0]


def sysfs(usb_dir, name, default="?"):
    try:
        with open(os.path.join(usb_dir, name), encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except (OSError, TypeError):
        return default


# ---------------------------------------------------------------- identity gate


def check_known(dev, force, what, hint="Read docs/SAFETY.md, then pass --force if you are sure."):
    """Refuse to change a device whose settings table is not the layout documented here."""
    magic, end = dev.read_index(IDX_MAGIC), dev.read_index(IDX_END)
    known = magic == MAGIC and end == MAGIC
    if not known:
        message = (
            "this device did not answer with the settings table this tool knows "
            "(index 0 = %s, index 255 = %s, expected 0x%08X in both)"
            % (
                "no answer" if magic is None else "0x%08X" % magic,
                "no answer" if end is None else "0x%08X" % end,
                MAGIC,
            )
        )
        if not force:
            raise SystemExit("refused to %s: %s.\n%s" % (what, message, hint))
        print("WARNING: %s; --force given, continuing" % message)
        return
    firmware = words_to_text(dev.read_indices(range(*IDX_VERSION)).values())
    if firmware != KNOWN_FIRMWARE:
        print(
            "note: this is firmware %r, while these notes were written for %r. The settings table "
            "has the documented layout, so the EQ should behave, but check docs/VERIFY.md." % (firmware, KNOWN_FIRMWARE)
        )


def is_risky(index):
    return index in (IDX_MAGIC, IDX_END) or index >= 149


def missing_type(index, value):
    """The filter type this raw word would select if the firmware has no coefficients for it, else None."""
    kind = (value >> 28) & 7
    second_words = range(PLAYBACK_BAND0 + 1, MIC_BAND0 + 2 * MIC_BANDS, 2)
    return kind if index in second_words and kind not in TYPES else None


def require_yes(args, what):
    if not args.yes:
        raise Refused("%s changes the device. Add --yes when you mean it." % what)


# ---------------------------------------------------------------- commands


def cmd_info(dev, args):
    print(
        "device    : %s (%s), USB %s:%s on %s"
        % (
            sysfs(dev.usb_dir, "product"),
            sysfs(dev.usb_dir, "manufacturer"),
            sysfs(dev.usb_dir, "idVendor"),
            sysfs(dev.usb_dir, "idProduct"),
            dev.node,
        )
    )
    print("USB serial: %s" % sysfs(dev.usb_dir, "serial"))
    table = dev.read_indices(list(range(*IDX_VERSION)) + [IDX_MAGIC, IDX_END, IDX_DSP])
    print("firmware  : %s" % words_to_text([table[i] for i in range(*IDX_VERSION)]))
    print(
        "table     : index 0 = 0x%08X, index 255 = 0x%08X (%s)"
        % (
            table[IDX_MAGIC],
            table[IDX_END],
            "valid" if table[IDX_MAGIC] == table[IDX_END] == MAGIC else "NOT the documented layout",
        )
    )
    print(
        "DSP switch: index 24 = 0x%08X (EQ, limiter, fixed gain and microphone chain %s)"
        % (table[IDX_DSP], "on" if table[IDX_DSP] & 1 else "off")
    )
    header = read_span(dev, FLASH_BASE, 0x20)
    print("flash tag : %s" % header.split(b"\0")[0].decode("ascii", "replace"))
    saved = dev.peek_word(SAVED_MAGIC_ADDR)
    print(
        "next boot : %s"
        % (
            "unknown, flash 0x%X did not answer" % SAVED_MAGIC_ADDR
            if saved is None
            else "from the saved copy at 0x81000 (run factory-reset to drop it)"
            if saved == MAGIC
            else "from the factory block at 0x%X (nothing saved)" % FACTORY_BLOCK
        )
    )


def cmd_eq(dev, args):
    if args.eq_command in ("set", "on", "off"):
        return cmd_eq_write(dev, args)
    mic = args.mic
    first = MIC_BAND0 if mic else PLAYBACK_BAND0
    count = MIC_BANDS if mic else PLAYBACK_BANDS
    table = dev.read_indices([IDX_DSP] + list(range(first, first + 2 * count)))
    print("DSP switch (index 24): %s" % ("on" if table[IDX_DSP] & 1 else "off -> no band is audible"))
    print("%s EQ, %d bands:" % ("microphone" if mic else "playback", count))
    print("\n".join(band_table(table, first, count)))
    if not args.mic and not args.no_hint:
        print("\nA band only changes the sound when it is ON and the DSP switch is on.")
        print("Example: kt0210.py eq set 11 --freq 4000 --gain -6 --q 0.7 --on --yes")


def cmd_eq_write(dev, args):
    what = "change the %s EQ" % ("microphone" if args.mic else "playback")
    require_yes(args, what)
    check_known(dev, args.force, what)
    index = band_index(args.band, args.mic)
    before = dev.read_indices([index, index + 1])
    old = decode_band(before[index], before[index + 1])
    if args.eq_command == "set":
        new = {
            "freq_hz": args.freq if args.freq is not None else old["freq_hz"],
            "gain_db": args.gain if args.gain is not None else old["gain_db"],
            "q": args.q if args.q is not None else old["q"],
            "type": args.type if args.type is not None else old["type"],
            "on": True if args.on else (False if args.off else old["on"]),
        }
        word1, word2 = encode_band(new["freq_hz"], new["gain_db"], new["q"], new["type"], new["on"])
    elif args.eq_command == "on":  # refuse what the firmware would clamp or skip, then set bit 31 only
        encode_band(old["freq_hz"], old["gain_db"], old["q"], old["type"])
        word1, word2 = before[index], before[index + 1] | 0x80000000
    else:  # never refuse to switch a band off, whatever its fields hold
        word1, word2 = before[index], before[index + 1] & 0x7FFFFFFF
    new = decode_band(word1, word2)  # what the words hold, which is not always what was typed
    print("band %d (index %d/%d)" % (args.band, index, index + 1))
    print(
        "  before: %9.1f Hz %+7.1f dB Q %.3f  %-9s %s  (0x%08X 0x%08X)"
        % (
            old["freq_hz"],
            old["gain_db"],
            old["q"],
            TYPES.get(old["type"], old["type"]),
            "ON" if old["on"] else "off",
            before[index],
            before[index + 1],
        )
    )
    print(
        "  after : %9.1f Hz %+7.1f dB Q %.3f  %-9s %s  (0x%08X 0x%08X)"
        % (
            new["freq_hz"],
            new["gain_db"],
            new["q"],
            TYPES.get(new["type"], new["type"]),
            "ON" if new["on"] else "off",
            word1,
            word2,
        )
    )
    ack1 = dev.write_index(index, word1)
    try:
        ack2 = dev.write_index(index + 1, word2)
    except (SystemExit, DeviceGone) as why:
        raise SystemExit(
            "index %d was written (ack %d), but index %d was not confirmed: %s\n"
            "The band is half written. Unplug the DAC to undo it, or write index %d again."
            % (index, ack1, index + 1, why, index + 1)
        )
    again = dev.read_indices([index, index + 1])
    ok = again[index] == word1 and again[index + 1] == word2
    print("  acks  : %d, %d (3 marks indices 21-148 and 190-202, not an effect)" % (ack1, ack2))
    print("  read back: 0x%08X 0x%08X  %s" % (again[index], again[index + 1], "OK" if ok else "DIFFERENT"))
    print("\nThis lives in RAM. Unplug and plug the DAC back in to undo it, or run save --yes to keep it.")
    return 0 if ok else 1


def cmd_dsp(dev, args):
    what = "switch the DSP %s" % args.state
    require_yes(args, what)
    check_known(dev, args.force, what)
    before = dev.read_indices([IDX_DSP])[IDX_DSP]
    value = (before | 1) if args.state == "on" else (before & ~1)
    ack = dev.write_index(IDX_DSP, value)
    after = dev.read_indices([IDX_DSP])[IDX_DSP]
    print(
        "index 24: 0x%08X -> 0x%08X (ack %d), reads back 0x%08X: DSP %s"
        % (before, value, ack, after, "on" if after & 1 else "off")
    )
    return 0 if after == value else 1


def cmd_read(dev, args):
    silent = 0
    for index in args.index:
        word = dev.read_index(index)
        silent += word is None
        print("index %3d: %s" % (index, "no answer" if word is None else "0x%08X  (%d)" % (word, word)))
    return 1 if silent else 0


def cmd_write(dev, args):
    what = "write settings index %d" % args.index
    require_yes(args, what)
    if is_risky(args.index) or missing_type(args.index, args.value) is not None:
        check_known(dev, False, what, "--force lifts write's own refusal here, never this one as well.")
    else:
        check_known(dev, args.force, what)
    before = dev.read_indices([args.index])[args.index]
    ack = dev.write_index(args.index, args.value)
    after = dev.read_indices([args.index])[args.index]
    print("index %d: 0x%08X -> 0x%08X (ack %d), reads back 0x%08X" % (args.index, before, args.value, ack, after))
    return 0 if after == args.value else 1


def read_span(dev, start, length):
    data = bytearray()
    for address in range(start, start + length, 4):
        word = dev.peek_word(address)
        if word is None:
            raise SystemExit("no answer at 0x%08X after 4 tries; %d bytes were read before it" % (address, len(data)))
        data += struct.pack("<I", word)
    return bytes(data)


def cmd_peek(dev, args):
    data = read_span(dev, args.address, 4 * args.words)
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        print("%08X  %-47s  |%s|" % (args.address + offset, chunk.hex(" "), text))


def cmd_dump(dev, args):
    began = time.monotonic()
    first = read_span(dev, args.address, args.length)
    second = read_span(dev, args.address, args.length)
    differing = [args.address + o for o in range(0, args.length, 4) if first[o : o + 4] != second[o : o + 4]]
    settled = 0
    data = bytearray(first)
    for address in differing:  # a third, fourth and fifth read decide
        votes = [dev.peek_word(address) for _ in range(3)]
        if votes[0] is not None and votes[0] == votes[1] == votes[2]:
            data[address - args.address : address - args.address + 4] = struct.pack("<I", votes[0])
            settled += 1
    unstable = len(differing) - settled
    with open(args.file, "wb") as f:
        f.write(data)
    print("%s: %d bytes from 0x%08X in %.1f s" % (args.file, len(data), args.address, time.monotonic() - began))
    print("sha256 %s" % hashlib.sha256(bytes(data)).hexdigest())
    print(
        "read twice: %d words differed, %d settled by three more reads, %d unstable"
        % (len(differing), settled, unstable)
    )
    print("frames sent %d, tries without an answer %d, reports ignored %d" % (dev.sent, dev.retries, dev.ignored))
    if unstable:
        print("RESULT: NOT verified, %d words never settled" % unstable)
        return 1
    if differing:
        print(
            "RESULT: complete; %d words differed between the two reads and three more reads agreed "
            "on each" % len(differing)
        )
    else:
        print("RESULT: complete and read twice with the same bytes")
    return 0


def cmd_save(dev, args):
    require_yes(args, "save the current settings to flash")
    check_known(dev, args.force, "save the current settings to flash")
    print("Saving the live settings table to flash 0x81000 (erase + program).")
    print("The DAC leaves the USB bus for about a second and comes back; audio stops briefly.")
    before = dev.sent
    try:
        answer = dev.ask(OP_SAVE, tries=1, timeout=1.0)
        print("ack: %s" % (answer.hex(" ") if answer else "none (the DAC may still have saved)"))
        if answer is None:
            return 1
    except DeviceGone as gone:
        if dev.sent == before:  # os.write() itself failed
            raise SystemExit("NOT saved: the DAC went away before the command was sent (%s)" % gone)
        print("the DAC left the bus while acking (%s); that is what a save looks like" % gone)
    print("\nUnplug it, plug it back in, then run 'eq': it should show the bands as you saved them.")


def cmd_factory_reset(dev, args):
    require_yes(args, "erase the saved settings and reboot the DAC")
    check_known(dev, args.force, "erase the saved settings and reboot the DAC")
    print("Erasing the saved copy at flash 0x81000 and rebooting the DAC.")
    print("The factory settings in flash are not touched; the DAC comes back in about a second.")
    before = dev.sent
    try:
        answer = dev.ask(OP_FACTORY_RESET, tries=1, timeout=1.0)
        print("ack: %s" % (answer.hex(" ") if answer else "none (the DAC may still have done it)"))
        if answer is None:
            return 1
    except DeviceGone as gone:
        if dev.sent == before:  # os.write() itself failed
            raise SystemExit("NOT reset: the DAC went away before the command was sent (%s)" % gone)
        print("the DAC left the bus while acking (%s); that is what the reset looks like" % gone)


# ---------------------------------------------------------------- selftest


def cmd_selftest(args):
    """Everything that can be checked without a device."""
    checks, failed = [], 0

    def check(name, ok):
        nonlocal failed
        checks.append((name, ok))
        failed += 0 if ok else 1

    def refuses(fn):
        try:
            fn()
            return False
        except Refused:
            return True

    check("read frame", frame(OP_TABLE_READ, 53).hex(" ") == "4b 35 00 00 00 21 00 00 00 00 00")
    check("write frame", frame(OP_TABLE_WRITE, 76, 0x80009C40).hex(" ") == "4b 4c 00 00 00 31 00 40 9c 00 80")
    check("peek frame", frame(OP_PEEK, 0x80000).hex(" ") == "4b 00 00 08 00 08 00 00 00 00 00")
    check("save frame", frame(OP_SAVE, 0).hex(" ") == "4b 00 00 00 00 32 00 00 00 00 00")
    check("reset frame", frame(OP_FACTORY_RESET, 0).hex(" ") == "4b 00 00 00 00 33 00 00 00 00 00")
    check("refuses index 256", refuses(lambda: frame(OP_TABLE_READ, TABLE_WORDS)))
    check("refuses a negative index", refuses(lambda: frame(OP_TABLE_WRITE, -1, 0)))
    check("refuses an unaligned peek", refuses(lambda: frame(OP_PEEK, 0x80002)))
    check("refuses a peek outside the mapped regions", refuses(lambda: frame(OP_PEEK, 0x88000)))
    check("refuses the raw memory write 0x88", refuses(lambda: frame(0x88, 0x4513C, 0)))
    check("refuses the serial ops 0xF1..0xF9", all(refuses(lambda op=op: frame(op, 0)) for op in range(0xF1, 0xFA)))
    check("refuses the old register read 0x52", refuses(lambda: frame(0x52, 0x24)))
    check("refuses a hand-made frame", refuses(lambda: check_frame(bytes([REPORT_KT]) + bytes(10))))
    check(
        "the last gate catches a bad index too",
        refuses(
            lambda: check_frame(
                bytes([REPORT_KT]) + (300).to_bytes(4, "little") + bytes([OP_TABLE_WRITE, 0]) + bytes(4)
            )
        ),
    )
    check(
        "the last gate catches an unmapped read",
        refuses(
            lambda: check_frame(
                bytes([REPORT_KT]) + (0xC00C0000).to_bytes(4, "little") + bytes([OP_PEEK, 0]) + bytes(4)
            )
        ),
    )
    check(
        "the last gate catches a save with a value",
        refuses(lambda: check_frame(bytes([REPORT_KT]) + bytes(4) + bytes([OP_SAVE, 0]) + (9).to_bytes(4, "little"))),
    )
    check(
        "reads are refused outside the mapped regions",
        refuses(lambda: frame(OP_PEEK, 0x20000))
        and refuses(lambda: frame(OP_PEEK, 0x3FFFC))
        and frame(OP_PEEK, 0x1FFFC)
        and frame(OP_PEEK, 0x40000)
        and frame(OP_PEEK, 0x87FFC),
    )

    factory1, factory2 = 0xFFC402C3, 0x00009C40
    band = decode_band(factory1, factory2)
    check("decodes the factory band", band == {"gain_db": -6.0, "q": 0.707, "freq_hz": 4000.0, "type": 0, "on": False})
    check("encodes it back", encode_band(4000, -6.0, 0.707, 0, False) == (factory1, factory2))
    check("encodes an enabled band", encode_band(4000, -15.0, 0.3, 0, True) == (0xFF6A012C, 0x80009C40))
    check(
        "round trip",
        all(
            encode_band(d["freq_hz"], d["gain_db"], d["q"], d["type"], d["on"]) == encode_band(f, g, q, t, o)
            for f, g, q, t, o in [(25, 0, 0.5, 0, True), (16000, 24, 60, 0, False), (100, -60, 0.2, 3, True)]
            for d in [decode_band(*encode_band(f, g, q, t, o))]
        ),
    )
    check("refuses 30 kHz", refuses(lambda: encode_band(30000, 0, 1)))
    check("refuses +30 dB", refuses(lambda: encode_band(1000, 30, 1)))
    check("refuses Q 0.1", refuses(lambda: encode_band(1000, 0, 0.1)))
    check("refuses Q 10 on a shelf", refuses(lambda: encode_band(1000, 0, 10, 3)))
    check("refuses filter type 5", refuses(lambda: encode_band(1000, 0, 1, 5)))
    check(
        "band indices",
        band_index(0) == 53
        and band_index(14) == 81
        and band_index(0, mic=True) == 83
        and band_index(4, mic=True) == 91,
    )
    check("refuses band 15", refuses(lambda: band_index(15)))
    check("refuses microphone band 5", refuses(lambda: band_index(5, mic=True)))
    check("reads a version string", words_to_text([0x302E31, 0x5F31]) == "1.0")
    read_answer = bytes.fromhex("4b 45 00 00 00 21 00 c3 02 3c 00".replace(" ", ""))
    write_ack = bytes.fromhex("4b 45 00 00 00 31 00 03 00 00 00".replace(" ", ""))
    peek_answer = bytes.fromhex("4b 4b 54 5f 73 00 00 00 00 00 00".replace(" ", ""))
    check("reads the value out of a real answer", answer_value(read_answer) == 0x003C02C3)
    check("reads the ack out of a real ack", answer_value(write_ack) == 3)
    check("reads the word out of a real peek answer", peek_value(peek_answer) == 0x735F544B)
    check(
        "matches those answers to their command",
        is_answer(read_answer, OP_TABLE_READ, 69)
        and is_answer(write_ack, OP_TABLE_WRITE, 69)
        and not is_answer(read_answer, OP_TABLE_READ, 70),
    )
    check(
        "a settings answer is not taken for a memory answer",
        is_answer(peek_answer, OP_PEEK) and not is_answer(read_answer, OP_PEEK) and not is_answer(write_ack, OP_PEEK),
    )
    check(
        "answer matching",
        is_answer(bytes([0x4B, 53, 0, 0, 0, 0x21, 0, 1, 0, 0, 0]), OP_TABLE_READ, 53)
        and not is_answer(bytes([0x4B, 54, 0, 0, 0, 0x21, 0, 1, 0, 0, 0]), OP_TABLE_READ, 53)
        and not is_answer(bytes([0x01, 0x10]), OP_TABLE_READ, 53),
    )

    width = max(len(name) for name, _ in checks)
    for name, ok in checks:
        print("%-*s  %s" % (width, name, "ok" if ok else "FAILED"))
    print("SELFTEST %d of %d" % (len(checks) - failed, len(checks)))
    return 1 if failed else 0


# ---------------------------------------------------------------- command line


class Parser(argparse.ArgumentParser):
    """No abbreviated flags: --y must not count as --yes, nor --f as --force. Subparsers inherit this."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)


def filter_type(text):
    """--type takes the names the docs use, or the number the firmware stores."""
    if text in TYPE_NUMBERS:
        return TYPE_NUMBERS[text]
    try:
        return int(text, 0)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a filter type (%s)" % (text, ", ".join(TYPE_NUMBERS)))


def build_parser():
    """Flags that mean "do it" belong to the command, so they can stand at the end of the line:
    kt0210.py eq set 11 --freq 4000 --on --yes"""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--vid", type=lambda s: int(s, 16), default=argparse.SUPPRESS, help="USB vendor id, hex (default 2b89)"
    )
    common.add_argument(
        "--pid", type=lambda s: int(s, 16), default=argparse.SUPPRESS, help="USB product id, hex (default 7565)"
    )
    common.add_argument("--node", default=argparse.SUPPRESS, help="a /dev/hidraw* node, instead of searching for one")
    write = argparse.ArgumentParser(add_help=False, parents=[common])
    write.add_argument("--yes", action="store_true", help="really change the device")
    write.add_argument(
        "--force",
        action="store_true",
        help="go ahead although the settings table is not the known layout; with write, "
        "also allow indices 0, 255 and 149 up and filter types 5 to 7, but never "
        "together with an unknown layout",
    )

    p = Parser(
        description="Read and change the settings of a KTMicro KT0210 USB DAC.",
        parents=[common],
        epilog="Everything that changes the device needs --yes. A change lives in RAM until you run save.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("selftest", help="frame builders and decoders, no device needed")
    sub.add_parser("info", parents=[common], help="what is plugged in, which firmware, where it boots from")

    eq = sub.add_parser("eq", parents=[common], help="show or change the EQ bands")
    eq.add_argument("--mic", action="store_true", help="the 5 microphone bands instead of the 15 playback bands")
    eq.add_argument("--no-hint", action="store_true", help="leave out the closing hint")
    band_help = "band number, counted from 0: 0..%d, or 0..%d with --mic" % (PLAYBACK_BANDS - 1, MIC_BANDS - 1)
    eqsub = eq.add_subparsers(dest="eq_command")
    eqset = eqsub.add_parser("set", parents=[write], help="change one band")
    eqset.add_argument("band", type=int, help=band_help)
    eqset.add_argument("--mic", action="store_true", dest="mic_sub", default=None, help="a microphone band")
    eqset.add_argument("--freq", type=float, help="centre frequency in Hz (%g..%g)" % (FREQ_MIN, FREQ_MAX))
    eqset.add_argument("--gain", type=float, help="gain in dB (%g..%g)" % (GAIN_MIN, GAIN_MAX))
    eqset.add_argument(
        "--q", type=float, help="Q (%g..%g for peak, %g..%g for the other types)" % (Q_MIN, Q_MAX, Q_MIN, Q_MAX_OTHER)
    )
    eqset.add_argument(
        "--type", type=filter_type, help="filter type: %s (or 0..4)" % ", ".join(TYPES[n] for n in sorted(TYPES))
    )
    eqset.add_argument("--on", action="store_true", help="switch the band on")
    eqset.add_argument("--off", action="store_true", help="switch the band off")
    for state in ("on", "off"):
        one = eqsub.add_parser(state, parents=[write], help="switch one band %s, nothing else" % state)
        one.add_argument("band", type=int, help=band_help)
        one.add_argument("--mic", action="store_true", dest="mic_sub", default=None, help="a microphone band")

    dsp = sub.add_parser(
        "dsp",
        parents=[write],
        help="the DSP switch (index 24), which gates the EQ, the limiter, the fixed gain "
        "and the microphone chain; never tried on a device",
    )
    dsp.add_argument("state", choices=("on", "off"))

    read = sub.add_parser("read", parents=[common], help="read settings words")
    read.add_argument("index", type=lambda s: int(s, 0), nargs="+")

    wr = sub.add_parser("write", parents=[write], help="write one settings word")
    wr.add_argument("index", type=lambda s: int(s, 0))
    wr.add_argument("value", type=lambda s: int(s, 0))

    peek = sub.add_parser("peek", parents=[common], help="read memory words")
    peek.add_argument("address", type=lambda s: int(s, 0))
    peek.add_argument("--words", type=int, default=4)

    dump = sub.add_parser("dump", parents=[common], help="read memory into a file, twice, with a SHA-256")
    dump.add_argument("address", type=lambda s: int(s, 0))
    dump.add_argument("length", type=lambda s: int(s, 0))
    dump.add_argument("file")

    sub.add_parser("save", parents=[write], help="keep the current settings across a replug (writes flash)")
    sub.add_parser("factory-reset", parents=[write], help="erase the saved settings and reboot the DAC")
    return p


CHANGES = {
    "write": "write a settings word",
    "dsp": "switch the DSP",
    "save": "save the current settings to flash",
    "factory-reset": "erase the saved settings and reboot the DAC",
    "eq": "change the EQ",
}


def check_output_file(path):
    """Refuse an output file that cannot be written, now and not after minutes of reading. Refuse
    anything but an ordinary file too: bytes written into a /dev/hidraw node would reach the DAC as
    frames that check_frame() never saw."""
    real = os.path.realpath(path)  # through a link, so the link itself survives
    existed = os.path.exists(real)
    if existed and not os.path.isfile(real):
        raise Refused("%r is not an ordinary file" % path)
    try:
        open(real, "ab").close()
    except OSError as e:
        raise Refused("cannot write %r: %s" % (path, e.strerror))
    if not existed:
        os.remove(real)  # the check must not leave a file behind


def check_before_opening(args):
    """Everything that can be refused without touching the device, refused here first."""
    changes = args.command in CHANGES and (args.command != "eq" or args.eq_command in ("set", "on", "off"))
    if changes:
        require_yes(args, CHANGES[args.command])
    if args.command == "write":
        frame(OP_TABLE_WRITE, args.index, args.value)  # refuses an index or a value that does not fit
        kind = missing_type(args.index, args.value)
        if kind is not None and not args.force:
            raise Refused(
                "this word would select filter type %d, for which the firmware computes no "
                "coefficients (0..4 exist); --force writes it anyway" % kind
            )
    if args.command == "write" and not args.force and is_risky(args.index):
        raise Refused(
            "index %d is one of the settings the firmware itself depends on (%s). "
            "A wrong value there plus save can change the USB identity of the DAC. "
            "Pass --force as well if you really mean it." % (args.index, RISKY_INDICES)
        )
    if args.command == "eq" and args.eq_command in ("set", "on", "off"):
        band_index(args.band, args.mic)  # refuses a band that does not exist
        if args.eq_command == "set":
            if getattr(args, "on", False) and getattr(args, "off", False):
                raise Refused("--on and --off at the same time")
            problem = band_problem(args.freq, args.gain, args.q, args.type)
            if problem:
                raise Refused(problem)
    if args.command == "read" and any(not 0 <= i < TABLE_WORDS for i in args.index):
        raise Refused("settings indices run 0..%d" % (TABLE_WORDS - 1))
    if args.command == "peek":
        if args.words < 1:
            raise Refused("--words must be at least 1")
        for address in range(args.address, args.address + 4 * args.words, 4):
            if not peek_allowed(address):
                raise Refused(
                    "0x%08X is not a word-aligned address in a region this chip maps (%s)"
                    % (address, ", ".join("0x%X..0x%X" % r for r in PEEK_RANGES))
                )
    if args.command == "dump":
        if args.length % 4 or args.length <= 0:
            raise Refused("length must be a positive multiple of 4")
        if args.address % 4 or not any(
            low <= args.address and args.address + args.length <= high for low, high in PEEK_RANGES
        ):
            raise Refused(
                "0x%08X + 0x%X is not inside one region this chip maps (%s)"
                % (args.address, args.length, ", ".join("0x%X..0x%X" % r for r in PEEK_RANGES))
            )
        check_output_file(args.file)


def main(argv):
    args = build_parser().parse_args(argv[1:])
    if args.command == "selftest":
        return cmd_selftest(args)
    if args.command == "eq" and args.eq_command is None:
        args.eq_command = "show"
    for flag, default in (
        ("yes", False),
        ("force", False),
        ("mic", False),
        ("no_hint", False),
        ("vid", VID),
        ("pid", PID),
        ("node", None),
    ):
        if not hasattr(args, flag):  # the flags use SUPPRESS, so a value given before
            setattr(args, flag, default)  # the subcommand is not overwritten by a default
    if getattr(args, "mic_sub", None) is not None:  # --mic after the subcommand wins
        args.mic = args.mic_sub
    check_before_opening(args)
    dev = Device(args.vid, args.pid, args.node)
    try:
        return {
            "info": cmd_info,
            "eq": cmd_eq,
            "dsp": cmd_dsp,
            "read": cmd_read,
            "write": cmd_write,
            "peek": cmd_peek,
            "dump": cmd_dump,
            "save": cmd_save,
            "factory-reset": cmd_factory_reset,
        }[args.command](dev, args) or 0
    except DeviceGone as gone:
        raise SystemExit(
            "the DAC left the bus (%s) after %d frames; last frame %s.\n"
            "Unplug it, plug it back in, and run info."
            % (gone, dev.sent, dev.last_frame.hex(" ") if dev.last_frame else "none")
        )
    except Refused as why:
        raise SystemExit("refused: %s\n%d frames had already been sent in this run." % (why, dev.sent))
    except BrokenPipeError:  # `| head` has seen enough; run_program ends it
        raise
    except OSError as e:
        raise SystemExit("stopped: %s (%d frames had been sent)" % (e, dev.sent))
    except KeyboardInterrupt:
        flashing = dev.last_frame and dev.last_frame[5] in (OP_SAVE, OP_FACTORY_RESET)
        print(
            "stopped after %d frames; last frame %s. %s"
            % (
                dev.sent,
                dev.last_frame.hex(" ") if dev.last_frame else "none",
                "The DAC may be writing its flash: leave it plugged in for a few seconds."
                if flashing
                else "Unplug the DAC to undo unsaved changes.",
            ),
            file=sys.stderr,
        )
        raise SystemExit(130)
    finally:
        dev.close()


def run_program(program, refusal, prefix=""):
    """How every tool in this repository ends: a refusal is one line on stderr and exit 2, Ctrl-C is
    exit 130, a reader that stops early (`| head`) ends it quietly, and a character the terminal
    cannot show is printed as an escape."""
    if sys.stdout is not None:
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        code = program()
        print(end="", flush=True)  # a closed pipe shows here, not at interpreter exit
        sys.exit(code)
    except refusal as why:
        print("%s%s" % (prefix, why), file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
        sys.exit(130)
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())  # no second error at exit
        sys.exit(141)
    except SystemExit as stop:
        # --help and argparse usage errors leave through SystemExit before the flush above.
        # Flush stdout here too, so a reader that is already gone ends quietly (141) instead
        # of printing a BrokenPipeError at interpreter exit. An exit that carries an error
        # message keeps it: only a clean exit (--help, stop.code is 0 or None) turns into 141.
        try:
            print(end="", flush=True)
        except BrokenPipeError:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            if not stop.code:
                sys.exit(141)
        raise


if __name__ == "__main__":
    run_program(lambda: main(sys.argv), Refused, "refused before anything was sent: ")
