#!/usr/bin/env python3
"""test_analysis.py - the tools in analysis/ against dumps built in tests/synthetic.py.

No firmware, no device. They cover the decoding, the input handling and the alignment logic; what
they cannot cover is whether the addresses in docs/ match your firmware, which is what
`analysis/verify_claims.py` on your own dump is for. A few tests run the disassembler and are
skipped where nds32le-elf-objdump is not installed. Standard library only.

    python3 -m unittest discover tests
"""

import contextlib
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

import synthetic  # first: it puts tools/ and analysis/ on sys.path

# isort: split
import _shared
import compare_rom_flash
import decode_ram
import disassemble
import find_refs
import show_settings
import verify_claims

ANALYSIS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "analysis")
HAVE_OBJDUMP = shutil.which(_shared.OBJDUMP) is not None


def run_tool(module, *argv):
    """A tool's main() with that command line: (exit code, stdout, stderr), as on the shell."""
    saved = sys.argv
    sys.argv = ["tool"] + list(argv)
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = module.main() or 0
            except _shared.Problem as why:
                print(why, file=sys.stderr)
                code = 2
            except SystemExit as stop:
                code = stop.code if isinstance(stop.code, int) else 1
    finally:
        sys.argv = saved
    return code, out.getvalue(), err.getvalue()


def run_program(name, *argv, **kwargs):
    return subprocess.run(
        [sys.executable, os.path.join(ANALYSIS, name)] + list(argv),
        capture_output=True,
        text=True,
        check=False,
        **kwargs,
    )


class Work(unittest.TestCase):
    def setUp(self):
        self._work = tempfile.TemporaryDirectory()
        self.work = self._work.name

    def tearDown(self):
        self._work.cleanup()

    def file(self, name, content):
        path = os.path.join(self.work, name)
        with open(path, "wb" if isinstance(content, bytes) else "w") as f:
            f.write(content)
        return path


class ShowSettings(Work):
    def test_the_factory_block(self):
        flash = self.file(
            "flash.bin",
            synthetic.flash_image(synthetic.with_band(synthetic.settings_table(), 75, 0xFF6A012C, 0x80009C40)),
        )
        code, text, _ = run_tool(show_settings, "--flash", flash)
        self.assertEqual(code, 0)
        for wanted in (
            "0x12345678",
            "DSP switch",
            "'TEST DAC'",
            "'KTMicro'",
            "4000.0 Hz",
            "-15.0 dB",
            "playback EQ, 15 bands",
            "microphone EQ, 5 bands",
        ):
            self.assertIn(wanted, text)
        code, bands, _ = run_tool(show_settings, "--flash", flash, "--bands")
        self.assertNotIn("magic", bands)
        self.assertIn("4000.0 Hz", bands)
        code, everything, _ = run_tool(show_settings, "--flash", flash, "--all")
        self.assertGreater(everything.count("\n"), text.count("\n"))

    def test_a_saved_copy_counts_only_with_its_closing_magic(self):
        image = bytearray(synthetic.flash_image())
        struct.pack_into("<I", image, synthetic.SAVED_OFFSET, synthetic.MAGIC)  # word 0 only
        _code, text, _ = run_tool(show_settings, "--flash", self.file("flash.bin", bytes(image)), "--saved")
        self.assertIn("nothing is saved", text)
        struct.pack_into("<256I", image, synthetic.SAVED_OFFSET, *synthetic.settings_table())
        _code, text, _ = run_tool(show_settings, "--flash", self.file("flash.bin", bytes(image)), "--saved")
        self.assertNotIn("nothing is saved", text)

    def test_a_ram_dump_is_read_at_the_table_address_wherever_it_starts(self):
        start = synthetic.LIVE_TABLE - 12
        data = struct.pack("<3I", 1, 2, 3) + struct.pack("<256I", *synthetic.settings_table())
        code, text, _ = run_tool(show_settings, "--ram", self.file("live.txt", synthetic.hex_dump(start, data)))
        self.assertEqual(code, 0, text)
        self.assertIn("'TEST DAC'", text)

    def test_a_file_without_a_settings_table_is_refused(self):
        image = bytearray(synthetic.flash_image())
        image[synthetic.FACTORY_OFFSET : synthetic.FACTORY_OFFSET + 1024] = bytes(1024)
        flash = self.file("flash.bin", bytes(image))
        ram = self.file("live.txt", synthetic.hex_dump(synthetic.LIVE_TABLE, bytes(1024)))
        for argv in (("--flash", flash), ("--flash", flash, "--saved"), ("--ram", ram)):
            with self.subTest(argv=argv[::2]):
                code, text, err = run_tool(show_settings, *argv)
                self.assertEqual((code, text), (2, ""))
                self.assertIn("no settings table", err)

    def test_saved_makes_sense_only_for_a_flash_dump(self):
        table = struct.pack("<256I", *synthetic.settings_table())
        ram = self.file("live.txt", synthetic.hex_dump(synthetic.LIVE_TABLE, table))
        code, text, err = run_tool(show_settings, "--ram", ram, "--saved")
        self.assertEqual((code, text), (2, ""))
        self.assertIn("--saved goes with --flash", err)

    def test_a_truncated_flash_dump_is_refused_cleanly(self):
        flash = self.file("flash.bin", synthetic.flash_image()[: synthetic.FACTORY_OFFSET + 0x100])
        code, text, err = run_tool(show_settings, "--flash", flash)
        self.assertEqual((code, text), (2, ""))
        self.assertIn("outside this dump", err)


class HexDumps(Work):
    def test_the_peek_format_is_read_back(self):
        start, data = _shared.read_hex_dump(
            self.file("peek.txt", "some note a reader wrote here\n" + synthetic.hex_dump(0x42B70, bytes(range(32))))
        )
        self.assertEqual((start, len(data), data[1]), (0x42B70, 32, 1))

    def test_a_note_that_starts_with_digits_is_not_data(self):
        start, _data = _shared.read_hex_dump(
            self.file("peek.txt", "20261221 ca. 3 pm, after the replug\n" + synthetic.hex_dump(0x42B70, bytes(16)))
        )
        self.assertEqual(start, 0x42B70)

    def test_a_gap_is_refused(self):
        path = self.file("gap.txt", "00042B70  01 00 04 00\n00042C00  02 00 04 00\n")
        with self.assertRaisesRegex(_shared.Problem, "continuous"):
            _shared.read_hex_dump(path)


class DumpKinds(unittest.TestCase):
    def kind(self, name, data):
        """(what the dump is taken for, what was said about it on stderr)"""
        with contextlib.redirect_stderr(io.StringIO()) as err:
            return _shared.guess_kind(name, data), err.getvalue()

    def test_a_whole_dump_is_known_by_its_header(self):
        rom = bytearray(0x20000)
        rom[0x1FFC0:0x1FFC8] = b"KTselene"
        self.assertEqual(self.kind("x.bin", synthetic.flash_image()), ("flash", ""))
        self.assertEqual(self.kind("x.bin", bytes(rom)), ("rom", ""))

    def test_a_part_is_known_by_its_name_and_the_assumed_start_is_said(self):
        for name, wanted, base in (
            ("my-rom-part.bin", "rom", "0x0\n"),
            ("rom2.bin", "rom", "0x0\n"),
            ("Flash_84000.bin", "flash", "0x80000\n"),
        ):
            kind, said = self.kind(name, bytes(0x400))
            self.assertEqual(kind, wanted, name)
            self.assertTrue(said.endswith("started at " + base), said)

    def test_any_other_file_is_refused(self):
        for name in ("dump.bin", "from-84000.bin", "chrome.bin"):  # "from" and "chrome" hold a "rom"
            with self.assertRaises(_shared.Problem):
                _shared.guess_kind(name, bytes(0x400))


class DecodeRam(Work):
    def band(self, freq, q, gain, on):
        return struct.pack("<IIhhI", freq, q, gain, 0, 48000) + bytes([0, on]) + b"\0\0"

    def test_a_band_struct(self):
        _code, text, _ = run_tool(
            decode_ram, "--band", self.file("band.txt", synthetic.hex_dump(0x4BB7C, self.band(40000, 300, -150, 1)))
        )
        for wanted in ("4000.0 Hz", "Q 0.300", "-15.0 dB", "ON"):
            self.assertIn(wanted, text)
        _code, text, _ = run_tool(
            decode_ram, "--band", self.file("band.txt", synthetic.hex_dump(0x4BB7C, self.band(10000, 707, -60, 0)))
        )
        self.assertIn("bypassed", text)

    def test_an_eq_object_lists_its_parameter_pointers(self):
        filters = [0x4A000 + 0x20 * i for i in range(15)]
        parameters = [0x4BB7C + 0x14 * i for i in range(15)]
        data = struct.pack("<38I", *(filters + parameters + [0] * 8))
        code, text, _ = run_tool(
            decode_ram, "--eq", self.file("eq.txt", synthetic.hex_dump(decode_ram.EQ_OBJECT_PLAYBACK, data))
        )
        self.assertIn("parameters: " + " ".join("0x%05X" % p for p in parameters), text)
        code, text, _err = run_tool(
            decode_ram, "--eq", self.file("eq.txt", synthetic.hex_dump(decode_ram.EQ_OBJECT_PLAYBACK, data[:80]))
        )
        self.assertEqual((code, text), (2, ""))  # half a list would look like a whole one

    def test_the_module_block_labels(self):
        block = bytearray(0x140)
        struct.pack_into("<6f", block, 0x00, 5.0, 250.0, -10.0, -40.0, 2000.0, 48000.0)  # level detector
        block[0x18] = 1
        struct.pack_into("<5f", block, 0x4C, 0.5, -41.0, 11.0, 31.0, 0)  # expander
        struct.pack_into("<8f", block, 0xB0, -42.0, -38.0, 12.0, 502.0, 13.0, 23.0, 0, -32.0)  # noise gate
        struct.pack_into("<5f", block, 0x104, -1.5, 1.0, 50.0, 2.0, 100.0)  # limiter
        block[0x117] = 1
        for offset, target in ((0x11C, 8192), (0x128, 4096), (0x134, 2048)):  # gain ramps
            struct.pack_into("<iih", block, offset, target, target, 8)
        code, text, _ = run_tool(
            decode_ram, "--modules", self.file("modules.txt", synthetic.hex_dump(decode_ram.MODULES_BASE, bytes(block)))
        )
        self.assertEqual(code, 0, text)
        self.assertIn("high -10.0 dB, low -40.0 dB, hold 2000 ms, attack 5.0 ms, release 250.0 ms", text)
        self.assertIn("ratio 0.50, threshold -41.0 dB, times 11.0 / 31.0 ms", text)
        self.assertIn("thresholds -42.0 / -38.0 dB, hold 12.0 ms, noise time 502.0 ms, times 13.0 / 23.0 ms", text)
        self.assertIn("threshold -1.5 dB, times 1.0 / 50.0 ms", text)
        self.assertRegex(text, r"microphone gain \(index 25\) +target +8192")
        self.assertRegex(text, r"first channel \(index 26 low\) +target +4096")
        self.assertRegex(text, r"second channel \(index 26 high\) +target +2048")

    def test_a_module_dump_that_starts_too_late_is_refused_cleanly(self):
        code, text, err = run_tool(
            decode_ram,
            "--modules",
            self.file("modules.txt", synthetic.hex_dump(decode_ram.MODULES_BASE + 0xC, bytes(0x140))),
        )
        self.assertEqual((code, text), (2, ""))
        self.assertIn("outside this dump", err)


class Disassemble(Work):
    """The instructions binutils prints as *unknown*, decoded from their bytes."""

    def test_ifcall9_and_ifcall(self):
        self.assertEqual(disassemble.decode_ifc(0x1000, "f8 10 "), "ifcall9 0x1020")
        self.assertEqual(disassemble.decode_ifc(0x2000, "4e 00 ff f0 "), "ifcall 0x1FE0")

    def test_both_forms_of_ifret(self):
        self.assertEqual(disassemble.decode_ifc(0x1000, "83 ff "), "ifret")
        self.assertEqual(disassemble.decode_ifc(0x1000, "4a 00 00 60 "), "ifret")

    def test_a_known_instruction_is_left_alone(self):
        self.assertIsNone(disassemble.decode_ifc(0x1000, "84 20 "))

    @unittest.skipUnless(HAVE_OBJDUMP, "nds32le-elf-objdump is not installed")
    def test_a_short_range_and_a_zero_block_are_listed_in_full(self):
        path = self.file("flash.bin", synthetic.flash_image())
        self.assertIn("80000:", _shared.objdump(path, 0x80000, 0x80000, 0x80004, "nds32"))
        zeros = _shared.objdump(path, 0x80000, 0x80100, 0x80120, "nds32")  # all zero bytes
        self.assertGreaterEqual(sum(1 for line in zeros.splitlines() if ":\t" in line), 8)

    @unittest.skipUnless(HAVE_OBJDUMP, "nds32le-elf-objdump is not installed")
    def test_the_listing_shows_the_decoded_instruction(self):
        image = bytearray(synthetic.flash_image())
        image[0x4000:0x4002] = b"\xf8\x10"
        code, text, _ = run_tool(disassemble, self.file("flash.bin", bytes(image)), "0x84000", "0x84008")
        self.assertEqual(code, 0)
        self.assertRegex(text, r"ifcall9 0x84020 +; objdump: ")

    def test_a_range_outside_the_dump_is_refused(self):
        path = self.file("flash.bin", synthetic.flash_image())
        code, text, err = run_tool(disassemble, path, "0x87800", "0x90000")
        self.assertEqual((code, text), (2, ""))
        self.assertIn("outside this flash dump", err)


class FindRefs(Work):
    def test_table_addresses_map_to_indices(self):
        self.assertEqual(find_refs.which_index(_shared.LIVE_TABLE + 4 * 24), "index  24")
        self.assertEqual(find_refs.which_index(_shared.DSP_SHADOW + 4 * 3), "index  24 (DSP copy)")
        self.assertIsNone(find_refs.which_index(0x40000))

    def test_gp_relative_accesses_land_on_their_index(self):
        listing = "".join(
            "   830%02x:\t3c 0c 10 6d \tlwi.gp $r0, [ + #0x%x]\n"
            % (4 * line, _shared.LIVE_TABLE + 4 * index - 0x43588)  # $gp as the firmware sets it
            for line, index in enumerate((24, 53))
        )
        real, _shared.objdump = _shared.objdump, lambda *args: listing
        try:
            for wanted, shown, hidden in ((None, ("24", "53"), ()), (24, ("24",), ("53",))):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    find_refs.find_table_refs([("flash.bin", bytes(0x40), "flash")], wanted)
                for index in shown:
                    self.assertIn("index  " + index, out.getvalue())
                for index in hidden:
                    self.assertNotIn("index  " + index, out.getvalue())
        finally:
            _shared.objdump = real

    def calls(self, code_bytes, target):
        image = bytearray(0x40)
        image[0x10 : 0x10 + len(code_bytes)] = code_bytes
        return run_tool(find_refs, "--calls", hex(target), self.file("flash-part.bin", bytes(image)))[1]

    def test_a_direct_call(self):
        self.assertIn("jal from 0x80010", self.calls(struct.pack(">I", (0x49 << 24) | 0x08), 0x80020))
        self.assertIn("jal from 0x80010", self.calls(struct.pack(">I", (0x49 << 24) | 0xFFFFFC), 0x80008))

    def test_an_ifcall_is_a_call_too(self):
        self.assertIn("ifcall from 0x80010", self.calls(b"\xf8\x10", 0x80030))
        self.assertIn("ifcall from 0x80010", self.calls(b"\x4e\x00\x00\x10", 0x80030))

    def test_no_caller(self):
        text = self.calls(b"", 0x80030)
        self.assertIn("no caller found", text)
        self.assertIn("pointer tables", text)


class CompareRomFlash(Work):
    def test_alignment(self):
        rom_words = list(range(0x1000, 0x1000 + 200))
        flash_table = rom_words[10:20] + rom_words[100:110]
        flash_table[5] = 0x85000
        runs = compare_rom_flash.align(flash_table, rom_words)
        self.assertEqual(len(runs), 2)
        self.assertTrue(any(d and d[0] == (5, rom_words[15], 0x85000) for _, _, _, d in runs))
        self.assertTrue(compare_rom_flash.looks_like_code(0x85000))
        self.assertFalse(compare_rom_flash.looks_like_code(0x70006))

    def test_a_replaced_function_between_two_runs_is_counted(self):
        rom_words = list(range(0x1000, 0x1000 + 200))
        flash_table = rom_words[10:20] + [0x85010] + rom_words[100:110]
        runs = compare_rom_flash.align(flash_table, rom_words)
        self.assertEqual(compare_rom_flash.between_runs(flash_table, runs), [(10, 0x85010)])

    def test_the_dumps_may_come_in_either_order(self):
        rom, flash = bytearray(0x20000), bytearray(synthetic.flash_image())
        rom[0x1FFC0:0x1FFC8] = b"KTselene"
        table = struct.pack("<120I", *range(0x2000, 0x2000 + 120))
        rom[0x1000 : 0x1000 + len(table)] = flash[0x7230 : 0x7230 + len(table)] = table  # the default address
        paths = self.file("a.bin", bytes(rom)), self.file("b.bin", bytes(flash))
        code, text, err = run_tool(compare_rom_flash, *paths)
        self.assertEqual(code, 0, err)
        self.assertIn("120 of 120 entries", text)
        self.assertEqual(run_tool(compare_rom_flash, *reversed(paths)), (code, text, err))


class VerifyClaims(Work):
    def graded(self, flash):
        report = verify_claims.Report()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            verify_claims.check_flash(flash, report)
        return report, out.getvalue()

    def test_a_flash_built_from_the_docs_passes(self):
        report, text = self.graded(synthetic.flash_image())
        self.assertEqual(report.failed, 0, text)

    def test_an_erased_flash_passes_nothing_about_the_settings(self):
        _report, text = self.graded(b"\xff" * synthetic.FLASH_SIZE)
        passed = [line for line in text.splitlines() if line.startswith("PASS")]
        self.assertEqual(passed, [], text)

    def test_a_failed_check_is_exit_1(self):
        flash = self.file("flash.bin", b"\xff" * synthetic.FLASH_SIZE)
        self.assertEqual(run_tool(verify_claims, "--flash", flash)[0], 1)

    def test_the_rom_checks_look_where_the_docs_say(self):
        rom = bytearray(0x20000)
        rom[0x1F798:0x1F7A0] = b"12345678"
        rom[0x1FFC0:0x1FFC8] = b"KTselene"
        for image, verdict in ((bytes(rom), "PASS"), (b"\xff" * 0x20000, "FAIL")):
            text = run_tool(verify_claims, "--rom", self.file("rom.bin", image))[1]
            for check in ("password", "ROM name"):
                self.assertIn(verdict, [line[:4] for line in text.splitlines() if check in line], text)

    def test_the_hash_comparison_is_not_counted_as_a_check(self):
        _code, text, _ = run_tool(verify_claims, "--flash", self.file("flash.bin", synthetic.flash_image()))
        graded = [line for line in text.splitlines() if line[:4] in ("PASS", "FAIL", "SKIP")]
        self.assertFalse([line for line in graded if "hash" in line], text)
        self.assertIn("SHA-256", text)

    def test_odd_bytes_print_on_a_latin1_terminal(self):
        raw = io.BytesIO()
        latin1 = io.TextIOWrapper(raw, encoding="latin-1", errors="strict")
        with contextlib.redirect_stdout(latin1):
            verify_claims.check_flash(b"\xff" * synthetic.FLASH_SIZE, verify_claims.Report())
            latin1.flush()

    @unittest.skipUnless(HAVE_OBJDUMP, "nds32le-elf-objdump is not installed")
    def test_code_that_is_not_the_known_hook_proves_nothing(self):
        report = verify_claims.Report()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            verify_claims.check_flash_code(self.file("flash.bin", synthetic.flash_image()), report)
        absent = [line for line in out.getvalue().splitlines() if "NOT handled" in line]
        self.assertEqual([line[:4] for line in absent], ["SKIP"] * 4, out.getvalue())
        present = [line for line in out.getvalue().splitlines() if "is compared in the hook" in line]
        self.assertEqual([line[:4] for line in present], ["FAIL"] * 4, out.getvalue())


class Programs(Work):
    """The tools as programs: one clean line on stderr for bad input, never a traceback."""

    def test_a_missing_file(self):
        done = run_program("show_settings.py", "--flash", os.path.join(self.work, "missing.bin"))
        self.assertEqual(done.returncode, 2)
        self.assertIn("cannot read", done.stderr)
        self.assertEqual(done.stdout, "")
        self.assertNotIn("Traceback", done.stderr)

    def test_an_empty_file_name(self):
        for tool, flag in (("show_settings.py", "--flash"), ("decode_ram.py", "--eq")):
            done = run_program(tool, flag, "")
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertNotIn("Traceback", done.stderr)

    def test_help(self):
        for tool in (
            "show_settings.py",
            "decode_ram.py",
            "disassemble.py",
            "find_refs.py",
            "compare_rom_flash.py",
            "verify_claims.py",
        ):
            done = run_program(tool, "--help")
            self.assertEqual(done.returncode, 0, tool)

    def test_a_reader_that_is_gone_ends_it_quietly(self):
        flash = self.file("flash.bin", synthetic.flash_image())
        for argv in (("--flash", flash, "--bands"), ("--flash", flash, "--all")):  # a little and a lot
            read, write = os.pipe()
            os.close(read)
            done = subprocess.run(
                [sys.executable, os.path.join(ANALYSIS, "show_settings.py")] + list(argv),
                stdout=write,
                stderr=subprocess.PIPE,
                env=synthetic.buffered(),
                check=False,
            )
            os.close(write)
            self.assertEqual((done.returncode, done.stderr), (141, b""), argv[-1])

    def test_odd_bytes_from_the_device_print_on_any_terminal(self):
        words = synthetic.settings_table()
        words[163] = 0xFFFE4344  # "DC" and two bytes that are no text
        done = run_program(
            "show_settings.py",
            "--flash",
            self.file("flash.bin", synthetic.flash_image(words)),
            env=dict(os.environ, PYTHONIOENCODING="latin-1"),
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("'DC\\ufffd\\ufffd", done.stdout)

    def test_ctrl_c_is_exit_130(self):
        def interrupted():
            raise KeyboardInterrupt

        with contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                _shared.run(interrupted)
            except SystemExit as stop:
                self.assertEqual((stop.code, err.getvalue()), (130, "stopped\n"))
            except KeyboardInterrupt:  # would end the whole test run
                self.fail("Ctrl-C reaches the user as a traceback")


if __name__ == "__main__":
    unittest.main()
