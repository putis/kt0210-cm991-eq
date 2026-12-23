#!/usr/bin/env python3
"""test_kt0210.py - the command line and the guards of tools/kt0210.py, with no device at all.

Every test here either parses a command line or runs main() with a Device that fails the test if
it is ever opened, so a refusal is proven to come before anything could be sent. The frames and
the band encoding are checked by `tools/kt0210.py selftest`; the device conversation by
tests/test_device.py. Standard library only.

    python3 -m unittest discover tests
"""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest

import synthetic  # first: it puts tools/ and analysis/ on sys.path

# isort: split
import kt0210


def parse(line):
    """The parsed arguments, or None when argparse rejects the line."""
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            return kt0210.build_parser().parse_args(line.split())
        except SystemExit:
            return None


def run_without_device(line):
    """Run a line far enough to hit a refusal. Returns (what happened, message)."""

    class NeverOpen:
        def __init__(self, *args):
            raise AssertionError("the device was opened before the command was refused")

    real = kt0210.Device
    kt0210.Device = NeverOpen
    try:
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            try:
                kt0210.main(["kt0210.py"] + line.split())
                return "ran", out.getvalue()
            except kt0210.Refused as why:
                return "refused", str(why)
            except SystemExit as stop:
                return "stopped", str(stop)
            except AssertionError as opened:
                return "opened the device", str(opened)
    finally:
        kt0210.Device = real


def device_arguments(line):
    """The (vid, pid, node) a line would open the device with."""
    seen = {}

    class Record:
        def __init__(self, vid, pid, node):
            seen.update(vid=vid, pid=pid, node=node)
            raise SystemExit("stop here")

    real = kt0210.Device
    kt0210.Device = Record
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit):
            kt0210.main(["kt0210.py"] + line.split())
    finally:
        kt0210.Device = real
    return seen.get("vid"), seen.get("pid"), seen.get("node")


class FlagsAtTheEnd(unittest.TestCase):
    """The flags that mean "do it" work at the end of the line, where people type them."""

    def test_eq_set(self):
        a = parse("eq set 11 --freq 4000 --gain -6 --q 0.7 --on --yes")
        self.assertTrue(a.yes)
        self.assertEqual((a.band, a.freq, a.gain, a.q, a.on), (11, 4000.0, -6.0, 0.7, True))
        self.assertFalse(a.mic)

    def test_every_changing_command_takes_yes(self):
        for line in ("eq on 11 --yes", "dsp off --yes", "write 53 0x1234 --yes", "save --yes", "factory-reset --yes"):
            with self.subTest(line=line):
                self.assertTrue(parse(line).yes)
        a = parse("write 53 0x1234 --yes")
        self.assertEqual((a.index, a.value), (53, 0x1234))

    def test_force_next_to_yes(self):
        self.assertTrue(parse("save --yes --force").force)

    def test_abbreviations_are_not_accepted(self):
        self.assertIsNone(parse("save --y"))
        self.assertIsNone(parse("write 60 5 --yes --f"))

    def test_the_help_says_bands_count_from_0(self):
        for command in ("set", "on", "off"):
            with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
                kt0210.build_parser().parse_args(["eq", command, "--help"])
            self.assertIn("counted from 0: 0..14, or 0..4 with --mic", " ".join(out.getvalue().split()), command)


class ReadingCommands(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse("read 0 24 53").index, [0, 24, 53])
        self.assertEqual(parse("read 0x35").index, [0x35])
        a = parse("peek 0x80000 --words 8")
        self.assertEqual((a.address, a.words), (0x80000, 8))
        a = parse("dump 0x80000 0x7900 f.bin")
        self.assertEqual((a.address, a.length, a.file), (0x80000, 0x7900, "f.bin"))

    def test_a_command_is_required_and_must_exist(self):
        self.assertIsNone(parse(""))
        self.assertIsNone(parse("flash-it"))


class DeviceFlags(unittest.TestCase):
    """--vid, --pid and --node reach the device wherever they stand on the line."""

    def test_before_the_command(self):
        self.assertEqual(device_arguments("--vid 31b2 --pid 1112 info")[:2], (0x31B2, 0x1112))

    def test_after_the_command(self):
        self.assertEqual(device_arguments("info --vid 31b2 --pid 1112")[:2], (0x31B2, 0x1112))

    def test_between_eq_and_its_subcommand(self):
        self.assertEqual(device_arguments("eq --vid 31b2 --pid 1112 set 3 --gain -6 --yes")[:2], (0x31B2, 0x1112))
        self.assertEqual(device_arguments("eq set 3 --gain -6 --vid 31b2 --pid 1112 --yes")[:2], (0x31B2, 0x1112))
        self.assertEqual(device_arguments("eq --node /dev/hidraw9 on 3 --yes")[2], "/dev/hidraw9")

    def test_defaults(self):
        self.assertEqual(device_arguments("info"), (kt0210.VID, kt0210.PID, None))


class FindingTheDevice(unittest.TestCase):
    """find_device() and check_node() on a made-up /sys/class/hidraw."""

    CM991 = "HID_ID=0003:00002B89:00007565\n"
    MOUSE = "HID_ID=0003:0000046D:0000C52B\n"

    def sysfs(self, **nodes):
        def opened(path, *args, **kwargs):
            name = str(path).split("/")[4] if str(path).startswith("/sys/class/hidraw/") else None
            return io.StringIO(nodes[name]) if name in nodes else open(path, *args, **kwargs)

        kt0210.open = opened  # found before the builtin
        self.addCleanup(delattr, kt0210, "open")
        self.addCleanup(setattr, kt0210.glob, "glob", kt0210.glob.glob)
        kt0210.glob.glob = lambda pattern: ["/sys/class/hidraw/" + name for name in nodes]

    def test_a_named_node_must_be_that_device(self):
        self.sysfs(hidraw3=self.CM991, hidraw4=self.MOUSE)
        with self.assertRaisesRegex(SystemExit, "refusing"):
            kt0210.check_node("/dev/hidraw4", 0x2B89, 0x7565)

    def test_the_node_that_was_checked_is_the_one_opened(self):
        self.sysfs(hidraw3=self.CM991)
        self.assertEqual(kt0210.check_node("/tmp/x/hidraw3", 0x2B89, 0x7565)[0], "/dev/hidraw3")

    def test_two_matching_dacs_must_be_told_apart(self):
        self.sysfs(hidraw3=self.CM991, hidraw4=self.CM991)
        with self.assertRaisesRegex(SystemExit, "several"):
            kt0210.find_device(0x2B89, 0x7565)

    def test_an_empty_node_name_does_not_mean_any_node(self):
        self.sysfs(hidraw3=self.CM991)
        with self.assertRaisesRegex(SystemExit, "'' is not a hidraw node"):
            kt0210.Device(node="")

    def test_a_name_that_is_not_utf8_can_be_read(self):
        with tempfile.TemporaryDirectory() as work:
            with open(os.path.join(work, "product"), "wb") as f:
                f.write(b"DAC \xff\xfe\n")
            self.assertTrue(kt0210.sysfs(work, "product").startswith("DAC "))


class LastGate(unittest.TestCase):
    """check_frame() reads every byte of the finished frame (selftest covers its other rules)."""

    def refused(self, *frame):
        with self.assertRaises(kt0210.Refused):
            kt0210.check_frame(bytes(frame))

    def test_the_byte_after_the_op_must_be_0(self):
        self.refused(0x4B, 53, 0, 0, 0, 0x21, 1, 0, 0, 0, 0)

    def test_a_read_carries_no_value(self):
        self.refused(0x4B, 53, 0, 0, 0, 0x21, 0, 1, 0, 0, 0)
        self.refused(0x4B, 0, 0x10, 0, 0, 0x08, 0, 1, 0, 0, 0)


class RefusedBeforeOpening(unittest.TestCase):
    """Each of these must be refused before the device is opened, so nothing can have been sent."""

    def assertRefused(self, line, *words):
        kind, message = run_without_device(line)
        self.assertIn(kind, ("refused", "stopped"), "%s: %s %s" % (line, kind, message))
        for word in words:
            self.assertIn(word, message)
        return message

    def assertAccepted(self, line):
        self.assertEqual(run_without_device(line)[0], "opened the device", line)

    def test_nothing_changes_without_yes(self):
        for line in ("eq set 11 --gain -6", "eq on 11", "dsp off", "write 53 0x1234", "save", "factory-reset"):
            with self.subTest(line=line):
                self.assertRefused(line, "--yes")
                self.assertEqual(run_without_device(line)[0], "refused")  # exit 2, like every refusal

    def test_band_values_outside_the_firmware_limits(self):
        self.assertRefused("eq set 11 --freq 30000 --on --yes", "30000")
        self.assertRefused("eq set 99 --gain -6 --yes", "99")
        self.assertRefused("eq set 3 --type 5 --yes")
        self.assertRefused("eq set 3 --type bandpass --yes")

    def test_settings_that_switch_a_pass_filter_off(self):
        for name in ("lowpass", "highpass"):
            self.assertRefused("eq set 3 --type %s --gain 0 --yes" % name, "gain is 0")
            self.assertRefused("eq set 3 --type %s --gain 0.04 --yes" % name, "gain is 0")  # stored as 0
            self.assertRefused("eq set 3 --type %s --gain 6 --q 5.1 --yes" % name, "0.2..5")
            self.assertAccepted("eq set 3 --type %s --gain 6 --q 5 --yes" % name)
        self.assertRefused("eq set 3 --type highshelf --q 5.1 --yes", "0.2..5")
        self.assertAccepted("eq set 3 --type peak --gain 0 --q 60 --yes")

    def test_indices_and_addresses_outside_what_exists(self):
        self.assertRefused("read 0 300")
        self.assertRefused("peek 0x20000", "20000")
        self.assertRefused("peek 0x1FFFC --words 2", "20000")
        self.assertRefused("peek 0x50000 --words 1", "50000")
        self.assertAccepted("peek 0x4FFFC --words 1")
        self.assertRefused("dump 0x1FFF0 0x40 out.bin", "not inside one region")
        self.assertRefused("dump 0x0 0x50000 out.bin", "not inside one region")  # only both ends are mapped

    def test_raw_writes_that_do_not_fit(self):
        self.assertRefused("write 300 5 --yes")
        self.assertRefused("write -1 5 --yes")
        self.assertRefused("write 53 0x100000000 --yes")

    def test_a_raw_write_selecting_a_filter_type_the_firmware_lacks(self):
        self.assertRefused("write 54 0xF0000000 --yes", "type 7")
        self.assertRefused("write 92 0x50000000 --yes", "type 5")
        self.assertAccepted("write 53 0xF0000000 --yes")  # a gain word

    def test_the_settings_the_firmware_depends_on_need_force(self):
        for line in ("write 183 0x12345678 --yes", "write 0 0 --yes", "write 255 0 --yes", "write 149 0 --yes"):
            with self.subTest(line=line):
                self.assertRefused(line, "force")
        self.assertAccepted("write 148 0 --yes")


class OutputFile(unittest.TestCase):
    """`dump` tests its output file before the DAC is asked for anything."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = work.name

    def dump_to(self, path):
        return run_without_device("dump 0x80000 0x40 %s" % path)

    def test_only_an_ordinary_file_will_do(self):
        for path in ("/dev/null", self.work):  # a /dev/hidraw node is such a device file too
            kind, message = self.dump_to(path)
            self.assertEqual(kind, "refused", path)
            self.assertIn("not an ordinary file", message)

    def test_a_folder_that_does_not_exist(self):
        kind, message = self.dump_to(os.path.join(self.work, "no", "such.bin"))
        self.assertEqual(kind, "refused")
        self.assertIn("cannot write", message)

    def test_the_check_leaves_nothing_behind(self):
        path, link = os.path.join(self.work, "flash.bin"), os.path.join(self.work, "link.bin")
        os.symlink(path, link)
        for name in (path, link):
            self.assertEqual(self.dump_to(name)[0], "opened the device")
            self.assertFalse(os.path.exists(path), name)
        self.assertTrue(os.path.islink(link))


class AsAProgram(unittest.TestCase):
    TOOL = os.path.join(synthetic.HERE, "..", "tools", "kt0210.py")

    def test_a_refusal_is_one_line_and_exit_2(self):
        done = subprocess.run([sys.executable, self.TOOL, "read", "300"], capture_output=True, text=True, check=False)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertRegex(done.stderr, r"^refused before anything was sent: .*\n$")

    def without_a_reader(self, *argv):
        """Run Python with `argv` while nobody reads its output: (exit code, what it said on stderr)."""
        read, write = os.pipe()
        os.close(read)
        done = subprocess.run(
            [sys.executable, *argv], stdout=write, stderr=subprocess.PIPE, env=synthetic.buffered(), check=False
        )
        os.close(write)
        return done.returncode, done.stderr.decode()

    def ending_without_a_reader(self, last_line):
        """The same for a program that prints something and then ends with `last_line`."""
        code = (
            "import sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import kt0210\n"
            "def program():\n"
            "    print('Saving the live settings table to flash.')\n"
            "    %s\n"
            "kt0210.run_program(program, kt0210.Refused, 'refused: ')\n"
        )
        return self.without_a_reader("-c", code % last_line, os.path.dirname(self.TOOL))

    def test_a_reader_that_is_gone_ends_it_quietly(self):
        self.assertEqual(self.without_a_reader(self.TOOL, "selftest"), (141, ""))

    def test_help_into_a_gone_reader_ends_quietly(self):
        self.assertEqual(self.without_a_reader(self.TOOL, "--help"), (141, ""))

    def test_a_system_exit_error_keeps_its_message_with_a_gone_reader(self):
        ending = self.ending_without_a_reader("raise SystemExit('NOT saved: the DAC went away')")
        self.assertEqual(ending, (1, "NOT saved: the DAC went away\n"))

    def test_a_refusal_with_a_gone_reader_is_still_one_line_and_exit_2(self):
        ending = self.ending_without_a_reader("raise kt0210.Refused('no such band')")
        self.assertEqual(ending, (2, "refused: no such band\n"))

    def test_ctrl_c_with_a_gone_reader_is_still_one_line_and_exit_130(self):
        self.assertEqual(self.ending_without_a_reader("raise KeyboardInterrupt"), (130, "stopped\n"))


if __name__ == "__main__":
    unittest.main()
