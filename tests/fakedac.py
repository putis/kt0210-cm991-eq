"""fakedac.py - a simulated KT0210 for the device tests. It opens no device.

It answers on one end of a socket pair the way the firmware answers on hidraw, as far as
docs/PROTOCOL.md describes it: op 0x08 returns a memory word and no address, 0x21 and 0x31 echo
index and op, 0x31 acks 3 for indices 21..148 and 190..202 and 1 otherwise, 0x32 copies the live
table to flash 0x81000 and 0x33 erases that copy, and after either the DAC leaves the bus.

Knobs let a test slow an answer down, stay silent for an op, drop writes, or leave a stray report
waiting before the first command.
"""

import contextlib
import errno
import io
import os
import socket
import struct
import threading
import time

import synthetic  # first: it puts tools/ and analysis/ on sys.path

# isort: split
import kt0210

ROM_END, RAM, RAM_END = 0x20000, 0x40000, 0x50000
FLASH, FLASH_END = 0x80000, 0x88000


class FakeDac:
    def __init__(self, table=None, latency=0.002, late=None, mute=(), ignore_writes=False, preload=()):
        self.table = list(synthetic.settings_table() if table is None else table)
        self.flash = bytearray(synthetic.flash_image(self.table))
        self.flash += b"\xff" * (FLASH_END - FLASH - len(self.flash))
        self.latency = latency
        self.late = dict(late or {})  # {frame number: extra seconds}: a slow answer, not a lost one
        self.mute = set(mute)  # ops this DAC never answers
        self.ignore_writes = ignore_writes  # acks 0x31 but keeps the old value
        self.frames = []
        self.violations = []  # what the tool should never have done
        self.gone = False
        self.host, self.dev = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.host.setblocking(False)
        for report in preload:  # e.g. a late answer left over from an earlier run
            self.dev.send(report)
        threading.Thread(target=self.serve, daemon=True).start()

    def __del__(self):
        self.host.close()

    def load(self, address):
        if synthetic.LIVE_TABLE <= address < synthetic.LIVE_TABLE + 1024:
            return self.table[(address - synthetic.LIVE_TABLE) // 4]
        if FLASH <= address < FLASH_END:
            return struct.unpack_from("<I", self.flash, address - FLASH)[0]
        if address < ROM_END or RAM <= address < RAM_END:
            return synthetic.pattern_word(address)
        self.violations.append("read unmapped address 0x%X" % address)
        return 0xDEADBEEF

    def ops(self):
        return [frame[5] for frame in self.frames]

    def unplug(self):
        self.gone = True
        with contextlib.suppress(OSError):
            self.dev.shutdown(socket.SHUT_RDWR)
            self.dev.close()

    def serve(self):
        number = 0
        while True:
            try:
                frame = self.dev.recv(64)
            except OSError:
                return
            if not frame:
                return
            self.frames.append(frame)
            address, op = int.from_bytes(frame[1:5], "little"), frame[5]
            value = int.from_bytes(frame[7:11], "little")
            time.sleep(self.latency + self.late.pop(number, 0))
            number += 1
            if op in self.mute:
                continue
            if op == kt0210.OP_PEEK:
                answer = struct.pack("<I", self.load(address)) + bytes(6)
            elif op == kt0210.OP_TABLE_READ:
                answer = struct.pack("<IBBI", address, op, 0, self.table[address])
            elif op == kt0210.OP_TABLE_WRITE:
                if not self.ignore_writes:
                    self.table[address] = value
                acked = 3 if 21 <= address <= 148 or 190 <= address <= 202 else 1
                answer = struct.pack("<IBBI", address, op, 0, acked)
            elif op == kt0210.OP_SAVE:
                struct.pack_into("<256I", self.flash, synthetic.SAVED_OFFSET, *self.table)
                answer = struct.pack("<IBBI", 0, op, 0, 3)
            elif op == kt0210.OP_FACTORY_RESET:
                self.flash[synthetic.SAVED_OFFSET : synthetic.FACTORY_OFFSET] = b"\xff" * 0x1000
                answer = struct.pack("<IBBI", 0, op, 0, 3)
            else:
                self.violations.append("sent op 0x%02X" % op)
                continue
            try:
                self.dev.send(bytes([kt0210.REPORT_KT]) + answer)
            except OSError:
                return
            if op in (kt0210.OP_SAVE, kt0210.OP_FACTORY_RESET):
                time.sleep(0.01)
                self.unplug()
                return


class _Os:
    """os for kt0210, except that a closed socket fails like a hidraw node whose DAC is gone."""

    def __init__(self, dac, write_error):
        self.dac, self.write_error = dac, write_error

    def __getattr__(self, name):
        return getattr(os, name)

    def read(self, fd, size):
        data = os.read(fd, size)
        if not data:
            raise OSError(errno.EIO, "Input/output error")
        return data

    def write(self, fd, data):
        if self.write_error:
            self.write_error(data)  # may raise, to stand for a write that never left
        if self.dac.gone:
            raise OSError(errno.ENODEV, "No such device")
        return os.write(fd, data)


def _fake_device(dac):
    class FakeDevice(kt0210.Device):
        def __init__(self, vid, pid, node):
            self.vid, self.pid, self.node, self.usb_dir = vid, pid, "/dev/hidraw-fake", None
            self.fd = os.dup(dac.host.fileno())
            self.poller = kt0210.select.poll()
            self.poller.register(self.fd, kt0210.select.POLLIN)
            self.sent = self.retries = self.ignored = 0
            self.last_frame = None

    return FakeDevice


def run(line, dac, write_error=None):
    """One command line through kt0210's real main(), against `dac`.

    Returns (exit code, everything printed). Exit 2 is "refused before anything was sent", as on
    the command line; a SystemExit message is added to the text, as the shell would show it.
    """
    saved = kt0210.Device, kt0210.os
    kt0210.Device, kt0210.os = _fake_device(dac), _Os(dac, write_error)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = kt0210.main(["kt0210.py"] + line.split())
            except SystemExit as stop:
                code = stop.code if isinstance(stop.code, int) else 1
                if not isinstance(stop.code, int):
                    print(stop.code)
            except kt0210.Refused as why:
                code = 2
                print("refused before anything was sent: %s" % why)
    finally:
        kt0210.Device, kt0210.os = saved
    return code, out.getvalue()
