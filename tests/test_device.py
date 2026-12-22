#!/usr/bin/env python3
"""test_device.py - tools/kt0210.py against a simulated DAC (tests/fakedac.py), no hardware.

These run the real main() end to end: the frames it sends, what it does with late, missing or
stray answers, and what it reports afterwards. Standard library only.

    python3 -m unittest discover tests
"""

import errno
import os
import random
import re
import struct
import tempfile
import time
import types
import unittest

import synthetic  # first: it puts tools/ and analysis/ on sys.path

# isort: split
import _shared
import kt0210
from fakedac import FakeDac, run

UNKNOWN_LAYOUT = [0] + synthetic.settings_table()[1:]  # index 0 is not the magic word
CHANGING = (kt0210.OP_TABLE_WRITE, kt0210.OP_SAVE, kt0210.OP_FACTORY_RESET)
NO_DEVICE = OSError(errno.ENODEV, "No such device")


def peeked_words(text):
    """The words in what `peek` printed, in order."""
    data = b"".join(
        bytes.fromhex(m.group(1)) for m in re.finditer(r"^[0-9A-F]{8}  ([0-9a-f ]+?)  \|", text, re.MULTILINE)
    )
    return list(struct.unpack("<%dI" % (len(data) // 4), data))


def true_words(address, count):
    return [synthetic.pattern_word(address + 4 * i) for i in range(count)]


def fail_writes_of(op, error, index=None):
    """A write_error hook: sending `op` (to that settings index) raises `error`."""

    def hook(frame):
        if frame[5] == op and index in (None, frame[1]):
            raise error

    return hook


class Gate(unittest.TestCase):
    def test_no_frame_leaves_without_the_gate(self):
        def closed(data):
            raise kt0210.Refused("gate closed")

        real, kt0210.check_frame = kt0210.check_frame, closed
        dac = FakeDac()
        try:
            run("read 53", dac)
        finally:
            kt0210.check_frame = real
        self.assertEqual(dac.frames, [])


class Saving(unittest.TestCase):
    def test_save_writes_the_copy_and_info_reports_it(self):
        dac = FakeDac()
        code, text = run("save --yes", dac)
        self.assertEqual(code, 0, text)
        self.assertIn("run 'eq'", text)
        self.assertEqual(list(struct.unpack_from("<256I", dac.flash, synthetic.SAVED_OFFSET)), dac.table)
        replugged = FakeDac(table=dac.table)
        replugged.flash = dac.flash
        code, text = run("info", replugged)
        self.assertIn("next boot : from the saved copy", text)

    def test_a_copy_without_its_closing_magic_is_not_taken_for_saved(self):
        dac = FakeDac()  # an interrupted save: word 0 written, word 255 still erased
        struct.pack_into("<I", dac.flash, synthetic.SAVED_OFFSET, synthetic.MAGIC)
        _code, text = run("info", dac)
        self.assertIn("from the factory block", text)

    def test_a_save_that_never_left_is_not_reported_as_saved(self):
        code, text = run("save --yes", FakeDac(), write_error=fail_writes_of(kt0210.OP_SAVE, NO_DEVICE))
        self.assertNotEqual(code, 0, text)
        self.assertIn("NOT saved", text)
        self.assertNotIn("that is what a save looks like", text)

    def test_a_reset_that_never_left_is_not_reported_as_done(self):
        code, text = run(
            "factory-reset --yes", FakeDac(), write_error=fail_writes_of(kt0210.OP_FACTORY_RESET, NO_DEVICE)
        )
        self.assertNotEqual(code, 0, text)
        self.assertIn("NOT reset", text)

    def test_a_flash_write_is_sent_once_and_a_missing_ack_exits_1(self):
        for op, line in ((kt0210.OP_SAVE, "save --yes"), (kt0210.OP_FACTORY_RESET, "factory-reset --yes")):
            with self.subTest(line=line):
                dac = FakeDac(mute={op})
                code, text = run(line, dac)
                self.assertEqual(code, 1, text)
                self.assertEqual(dac.ops().count(op), 1)

    def test_an_interrupt_while_saving_says_to_leave_the_dac_plugged_in(self):
        code, text = run("save --yes", FakeDac(), write_error=fail_writes_of(kt0210.OP_SAVE, KeyboardInterrupt()))
        self.assertEqual(code, 130, text)
        self.assertIn("leave it plugged in", text)
        self.assertNotIn("Unplug the DAC", text)


class Reading(unittest.TestCase):
    def test_what_peek_prints_is_what_the_analysis_tools_read(self):
        code, text = run("peek 0x1000 --words 8", FakeDac())
        self.assertEqual(code, 0, text)
        with tempfile.TemporaryDirectory() as work:
            path = os.path.join(work, "live.txt")
            with open(path, "w") as f:
                f.write(text)
            start, data = _shared.read_hex_dump(path)
        self.assertEqual(start, 0x1000)
        self.assertEqual(list(struct.unpack("<8I", data)), true_words(0x1000, 8))

    def test_a_stray_report_waiting_before_the_first_command_is_thrown_away(self):
        stray = bytes([kt0210.REPORT_KT]) + struct.pack("<I", 0xDEADBEEF) + bytes(6)
        _code, text = run("peek 0x1000 --words 1", FakeDac(preload=[stray]))
        self.assertEqual(peeked_words(text), true_words(0x1000, 1), text)

    def test_read_without_an_answer_exits_nonzero(self):
        code, text = run("read 53", FakeDac(mute={kt0210.OP_TABLE_READ}))
        self.assertEqual(code, 1, text)
        self.assertIn("no answer", text)

    def test_a_closed_pipe_is_not_taken_for_a_device_error(self):
        def closed(*args, **kwargs):
            raise BrokenPipeError

        kt0210.print = closed  # found before the builtin
        self.addCleanup(delattr, kt0210, "print")
        with self.assertRaises(BrokenPipeError):  # run_program() ends the program quietly on it
            run("peek 0x1000 --words 8", FakeDac())

    def test_a_dac_that_leaves_the_bus_is_no_success(self):
        code, text = run("eq", FakeDac(), write_error=fail_writes_of(kt0210.OP_TABLE_READ, NO_DEVICE, index=70))
        self.assertEqual(code, 1, text)
        self.assertIn("left the bus", text)

    def test_a_clock_that_is_set_back_does_not_stretch_the_timeout(self):
        calls = []

        def wall_clock():
            calls.append(None)
            return time.time() - (3 if len(calls) > 1 else 0)

        real, kt0210.time = (
            kt0210.time,
            types.SimpleNamespace(time=wall_clock, monotonic=time.monotonic, sleep=time.sleep),
        )
        began = time.monotonic()
        try:
            run("read 53", FakeDac(mute={kt0210.OP_TABLE_READ}))
        finally:
            kt0210.time = real
        self.assertLess(time.monotonic() - began, 3)

    def test_a_second_instance_is_refused(self):
        real_check_node = kt0210.check_node
        kt0210.check_node = lambda node, vid, pid: (node, None)
        try:
            with tempfile.NamedTemporaryFile() as node:
                first = kt0210.Device(node=node.name)
                try:
                    with self.assertRaises(SystemExit) as refused:
                        kt0210.Device(node=node.name)
                    self.assertIn("in use", str(refused.exception))
                finally:
                    first.close()
                kt0210.Device(node=node.name).close()  # free again once the first is gone
        finally:
            kt0210.check_node = real_check_node

    def test_info_reads_only_mapped_memory(self):
        dac = FakeDac()
        code, text = run("info", dac)
        self.assertEqual(code, 0, text)
        self.assertEqual(dac.violations, [])
        self.assertIn("1.0.1_TEST", text)
        self.assertNotIn("NOT the documented layout", text)

    def test_info_names_an_unknown_layout(self):
        self.assertIn("NOT the documented layout", run("info", FakeDac(table=UNKNOWN_LAYOUT))[1])


class LateMemoryAnswers(unittest.TestCase):
    """A memory answer does not say which address it is for, so a late one must never pass for the
    next. The simulated DAC works its queue off in order; `late` numbers count the frames it got."""

    def peek_is_true(self, dac):
        code, text = run("peek 0x1000 --words 8", dac)
        self.assertEqual(code, 0, text)
        self.assertEqual(peeked_words(text), true_words(0x1000, 8))

    def test_one_slow_answer(self):
        self.peek_is_true(FakeDac(late={4: 0.45}))

    def test_the_retry_is_slow_as_well(self):
        self.peek_is_true(FakeDac(late={4: 0.4, 5: 0.4}))

    def test_a_run_that_gave_up_leaves_nothing_behind_for_the_next(self):
        dac = FakeDac(late={2: 1.6})
        code, text = run("peek 0x1000 --words 8", dac)
        self.assertEqual(code, 1, text)
        self.assertIn("no answer at", text)
        self.peek_is_true(dac)

    def test_late_answers_to_an_earlier_fence_do_not_open_the_next(self):
        random.seed(1)  # two pairs can match by chance, once in 65,280 runs
        earlier = FakeDac()
        run("peek 0x1000 --words 1", earlier)
        fence = [frame for frame in earlier.frames if frame[5] == kt0210.OP_TABLE_READ]
        late = [bytes([kt0210.REPORT_KT]) + struct.pack("<IBBI", frame[1], frame[5], 0, 0) for frame in fence]
        memory = bytes([kt0210.REPORT_KT]) + struct.pack("<I", 0xDEADBEEF) + bytes(6)
        self.peek_is_true(FakeDac(preload=late[1:] + [memory] * 4))  # it repeated its second question
        self.peek_is_true(FakeDac(preload=late + [memory] * 4))  # and the run before it gave up
        self.assertEqual(len({frame[1] for frame in fence}), 2)  # one index would match once in 256

    def test_without_a_settings_answer_no_memory_is_read(self):
        dac = FakeDac(mute={kt0210.OP_TABLE_READ})
        code, text = run("peek 0x1000 --words 8", dac)
        self.assertEqual(code, 1, text)
        self.assertNotIn(kt0210.OP_PEEK, dac.ops())


class Dumping(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = os.path.join(work.name, "rom.bin")

    def dump(self, dac, words=8):
        return run("dump 0x1000 0x%X %s" % (4 * words, self.path), dac)

    def written(self):
        with open(self.path, "rb") as f:
            data = f.read()
        return list(struct.unpack("<%dI" % (len(data) // 4), data))

    def test_every_word_is_read_twice(self):
        dac = FakeDac()
        code, text = self.dump(dac)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.written(), true_words(0x1000, 8))
        self.assertEqual(dac.ops().count(kt0210.OP_PEEK), 16)

    def test_a_late_answer_does_not_spoil_the_bytes(self):
        _code, text = self.dump(FakeDac(late={5: 0.45}), words=16)
        self.assertEqual(self.written(), true_words(0x1000, 16), text)

    def test_a_word_that_never_settles_exits_1(self):
        class Flaky(FakeDac):
            count = 0

            def load(self, address):
                if address != 0x1008:
                    return super().load(address)
                self.count += 1
                return self.count

        code, text = self.dump(Flaky())
        self.assertEqual(code, 1, text)
        self.assertIn("NOT verified, 1 words", text)

    def test_a_dump_through_a_link_keeps_the_link(self):
        target = self.path + ".target"
        os.symlink(target, self.path)  # the target does not exist yet
        code, text = self.dump(FakeDac())
        self.assertEqual(code, 0, text)
        self.assertTrue(os.path.islink(self.path))
        self.assertEqual(os.path.getsize(target), 32)


class Changing(unittest.TestCase):
    def test_eq_set_writes_exactly_that_band(self):
        dac = FakeDac()
        before = list(dac.table)
        code, text = run("eq set 11 --freq 4000 --gain -15 --q 0.3 --on --yes", dac)
        self.assertEqual(code, 0, text)
        self.assertEqual(dac.table[75:77], list(kt0210.encode_band(4000, -15, 0.3, 0, True)))
        self.assertEqual(dac.table[:75] + dac.table[77:], before[:75] + before[77:])

    def test_mic_means_the_microphone_bands(self):
        for line in ("eq set 3 --mic --gain -3 --yes", "eq --mic set 3 --gain -3 --yes"):
            with self.subTest(line=line):
                dac = FakeDac()
                before = list(dac.table)
                self.assertEqual(run(line, dac)[0], 0)
                self.assertEqual([i for i in range(256) if dac.table[i] != before[i]], [89])
        shown = run("eq --mic", FakeDac())[1]
        self.assertIn("89/90", shown)
        self.assertNotIn("53/54", shown)

    def test_eq_set_takes_a_filter_type_by_name(self):
        dac = FakeDac()
        code, text = run("eq set 2 --type lowshelf --q 0.7 --yes", dac)
        self.assertEqual(code, 0, text)
        self.assertEqual(kt0210.decode_band(dac.table[57], dac.table[58])["type"], 3)

    def test_a_gain_of_0_is_a_gain(self):
        dac = FakeDac()
        self.assertEqual(run("eq set 3 --gain 0 --yes", dac)[0], 0)
        self.assertEqual(dac.table[59] >> 16, 0)

    def test_on_and_off_change_bit_31_and_nothing_else(self):
        spare = 0x0AB00000  # bits 20-27 have no documented meaning
        dac = FakeDac(table=synthetic.with_band(synthetic.settings_table(), 59, synthetic.OFF_BAND, spare | 1000))
        self.assertEqual(run("eq on 3 --yes", dac)[0], 0)
        self.assertEqual(dac.table[59:61], [synthetic.OFF_BAND, 0x80000000 | spare | 1000])
        self.assertEqual(run("eq off 3 --yes", dac)[0], 0)
        self.assertEqual(dac.table[59:61], [synthetic.OFF_BAND, spare | 1000])

    def test_set_with_off_switches_the_band_off(self):
        on = synthetic.with_band(synthetic.settings_table(), 59, synthetic.OFF_BAND, 0x80000000 | 1000)
        dac = FakeDac(table=on)
        self.assertEqual(run("eq set 3 --off --yes", dac)[0], 0)
        self.assertEqual(dac.table[60], 1000)

    def test_eq_off_switches_off_a_band_whose_fields_are_out_of_range(self):
        odd = synthetic.with_band(synthetic.settings_table(), 59, 0xFFC40000, 0x80000000 | 1000 * 10)  # Q 0, on
        dac = FakeDac(table=odd)
        code, text = run("eq off 3 --yes", dac)
        self.assertEqual(code, 0, text)
        self.assertEqual(dac.table[59:61], [0xFFC40000, 1000 * 10])

    def test_eq_on_refuses_a_band_the_firmware_would_change_or_skip(self):
        for word1, word2 in ((0xFFC40000, 10000), (0x000002C3, 0x10000000 | 10000)):  # Q 0; lowpass, gain 0
            dac = FakeDac(table=synthetic.with_band(synthetic.settings_table(), 59, word1, word2))
            code, text = run("eq on 3 --yes", dac)
            self.assertEqual(code, 1, text)
            self.assertNotIn(kt0210.OP_TABLE_WRITE, dac.ops())

    def test_a_pass_filter_that_would_do_nothing_is_not_written(self):
        flat = synthetic.with_band(synthetic.settings_table(), 59, 707, 1000 * 10)  # gain 0
        dac = FakeDac(table=flat)
        code, text = run("eq set 3 --type lowpass --on --yes", dac)
        self.assertEqual(code, 1, text)
        self.assertIn("gain is 0", text)
        self.assertNotIn(kt0210.OP_TABLE_WRITE, dac.ops())

    def test_after_shows_what_the_words_hold(self):
        text = run("eq set 3 --gain -59.85 --yes", FakeDac())[1]  # stored in steps of 0.1 dB
        self.assertRegex(text, r"after : .* -59\.8 dB")

    def test_a_write_that_does_not_stick_is_reported(self):
        for line in ("eq set 3 --gain -3 --yes", "dsp off --yes", "write 60 5 --yes"):
            with self.subTest(line=line):
                self.assertEqual(run(line, FakeDac(ignore_writes=True))[0], 1)

    def test_a_half_written_band_is_reported(self):
        code, text = run(
            "eq set 3 --gain -3 --yes",
            FakeDac(),
            write_error=fail_writes_of(kt0210.OP_TABLE_WRITE, NO_DEVICE, index=60),
        )
        self.assertEqual(code, 1, text)
        self.assertIn("half written", text)

    def test_dsp_changes_bit_0(self):
        dac = FakeDac()
        self.assertEqual(run("dsp off --yes", dac)[0], 0)
        self.assertEqual(dac.table[24], 0)
        self.assertEqual(run("dsp on --yes", dac)[0], 0)
        self.assertEqual(dac.table[24], 1)

    def test_another_firmware_gets_a_note(self):
        self.assertIn("note: this is firmware '1.0.1_TEST'", run("eq set 3 --gain -3 --yes", FakeDac())[1])


class UnknownLayout(unittest.TestCase):
    """Nothing is changed on a device whose settings table is not the documented one."""

    def refused(self, line):
        dac = FakeDac(table=UNKNOWN_LAYOUT)
        code, text = run(line, dac)
        self.assertEqual(code, 1, text)
        self.assertEqual([op for op in dac.ops() if op in CHANGING], [])
        return text

    def test_every_changing_command_checks_the_layout(self):
        for line in (
            "eq set 3 --gain -6 --yes",
            "eq on 3 --yes",
            "eq off 3 --yes",
            "dsp off --yes",
            "write 60 5 --yes",
            "save --yes",
            "factory-reset --yes",
        ):
            with self.subTest(line=line):
                self.assertIn("--force", self.refused(line))

    def test_force_overrides_the_check_for_an_ordinary_index(self):
        dac = FakeDac(table=UNKNOWN_LAYOUT)
        code, text = run("write 60 5 --yes --force", dac)
        self.assertEqual(code, 0, text)
        self.assertEqual(dac.table[60], 5)

    def test_one_force_never_lifts_two_refusals(self):
        for line in (
            "write 183 0x2B890020 --yes --force",  # an index the firmware depends on
            "write 76 0xF0009C40 --yes --force",  # a filter type it does not have
        ):
            with self.subTest(line=line):
                self.assertNotIn("pass --force", self.refused(line))


if __name__ == "__main__":
    unittest.main()
