#!/usr/bin/env python3
"""test_measure.py - tools/measure_eq.py on synthetic recordings: no sound card, no DAC.

play_and_record() is replaced by a function that returns a recording built here, with a known
level, a known delay and a little noise, so the analysis can be checked against the truth. The
tests of play_and_record() itself run small stand-ins for aplay and arecord. Needs numpy, like the
tool; without it these tests are skipped.

    python3 -m unittest discover tests
"""

import contextlib
import io
import math
import os
import signal
import subprocess
import sys
import tempfile
import unittest

import synthetic  # noqa: F401 - first: it puts tools/ and analysis/ on sys.path

# isort: split
import kt0210
import measure_eq

np = measure_eq.np
TONE_DBFS = 20 * math.log10(measure_eq.AMPLITUDE)


def recording(delay, gain_db=0.0, seed=1):
    """What the microphone input would hear: every tone `delay` s late and `gain_db` louder (a number,
    or a function of the frequency), rising from 0.9 to 1.1 of its level while it plays, so its
    loudest instant is near its end."""
    rng = np.random.default_rng(seed)
    _, starts, seconds = measure_eq.build_signal()
    out = rng.normal(0, 1e-4, int(measure_eq.RATE * (seconds + delay + 0.5)))
    gain_for = gain_db if callable(gain_db) else (lambda freq: gain_db)
    samples = int(measure_eq.RATE * measure_eq.TONE_SECS)
    for freq, start in zip(measure_eq.FREQS, starts):
        tone = measure_eq.sine(freq, measure_eq.TONE_SECS) * np.linspace(0.9, 1.1, samples)
        at = int(measure_eq.RATE * (start + delay))
        out[at : at + len(tone)] += 10 ** (gain_for(freq) / 20) * tone
    return out


@contextlib.contextmanager
def recorded(signal_for_device, arecord_said=b""):
    real = measure_eq.play_and_record
    measure_eq.play_and_record = lambda device, signal, seconds: (signal_for_device(device), arecord_said)
    try:
        yield
    finally:
        measure_eq.play_and_record = real


def run_main(*argv):
    """measure_eq.main() with that command line; returns (exit code, everything printed)."""
    saved = sys.argv
    sys.argv = ["measure_eq.py", "--device", "fake"] + list(argv)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = measure_eq.main()
            except SystemExit as stop:
                code = stop.code if isinstance(stop.code, int) else 1
                print(stop.code)
            except kt0210.Refused as why:
                code = 2
                print(why)
    finally:
        sys.argv = saved
    return code, out.getvalue()


@unittest.skipIf(np is None, "numpy is not installed")
class Levels(unittest.TestCase):
    def test_every_tone_is_measured_at_its_true_level_whatever_the_delay(self):
        for delay in (0.0, 0.137, 0.29):
            with self.subTest(delay=delay), recorded(lambda device, delay=delay: recording(delay, gain_db=-6)):
                levels, _noises, agree = measure_eq.measure("fake")
                worst = max(abs(levels[f] - (TONE_DBFS - 6)) for f in measure_eq.FREQS)
                self.assertLess(worst, 0.1, "delay %.3f s: a tone is %.2f dB off" % (delay, worst))
                self.assertEqual(agree, len(measure_eq.FREQS))

    def test_a_change_against_a_baseline_and_a_filter(self):
        with tempfile.TemporaryDirectory() as work:
            flat = os.path.join(work, "flat.txt")
            with recorded(lambda device: recording(0.1)):
                code, text = run_main("--label", "flat run", "--out", flat)
            self.assertEqual(code, 0, text)
            self.assertEqual(set(measure_eq.read_levels(flat)), set(measure_eq.FREQS))
            with recorded(lambda device: recording(0.2, gain_db=lambda freq: -3 if freq >= 4000 else 0)):
                code, text = run_main("--baseline", flat, "--expect", "peak:4000:0:1")
            self.assertEqual(code, 0, text)
            self.assertRegex(text, r"-(2\.9[5-9]|3\.0[0-5]) dB")
            # 7 of the 15 tones from 630 Hz up are 3 dB off the 0 dB filter: mean 1.40, worst 3.00
            self.assertRegex(text, r"mean 1\.(3[5-9]|4[0-5]) dB, worst (2\.9[5-9]|3\.0[0-5]) dB")
            self.assertNotIn("weak", text)

    def test_silence_is_called_weak(self):
        with recorded(lambda device: np.random.default_rng(1).normal(0, 1e-4, 480000)):
            _code, text = run_main()
        self.assertIn("agree on where the signal starts; is the volume up", text)
        self.assertGreater(text.count("<- weak"), 10)


class TextbookFilters(unittest.TestCase):
    """biquad_db(), which --expect and docs/MEASUREMENTS.md compare with, at points known by hand."""

    def test_peak(self):
        self.assertAlmostEqual(measure_eq.biquad_db("peak", 1000, 1000, -15, 0.3), -15, 3)
        self.assertAlmostEqual(measure_eq.biquad_db("peak", 20, 1000, -15, 5), 0, 1)

    def test_pass_filters(self):
        for shape, far in (("lowpass", 16000), ("highpass", 50)):
            for q in (0.5, 0.5**0.5, 2):  # at its frequency a pass filter passes 20 log10(Q)
                self.assertAlmostEqual(measure_eq.biquad_db(shape, 1000, 1000, 10, q), 20 * math.log10(q), 2)
            self.assertLess(measure_eq.biquad_db(shape, far, 1000, 10, 0.7), -40)

    def test_shelves(self):
        self.assertAlmostEqual(measure_eq.biquad_db("lowshelf", 20, 1000, 10, 0.7), 10, 1)
        self.assertAlmostEqual(measure_eq.biquad_db("highshelf", 20, 1000, 10, 0.7), 0, 1)


@unittest.skipIf(np is None, "numpy is not installed")
class Refusals(unittest.TestCase):
    """Bad options are refused before anything is played."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = work.name
        self.flat = os.path.join(self.work, "flat.txt")
        with open(self.flat, "w") as f:
            f.write("RESULT flat %s\n" % " ".join("%d:-10.00" % freq for freq in measure_eq.FREQS))

    def refused(self, *argv):
        def never(device):
            raise AssertionError("it started measuring")

        with recorded(never):
            code, text = run_main(*argv)
        self.assertNotEqual(code, 0, text)
        return text

    def test_expect_needs_a_baseline(self):
        self.assertIn("--baseline", self.refused("--expect", "peak:4000:-15:0.3"))

    def test_expect_must_be_a_filter_this_dac_would_compute(self):
        for filter_, word in (
            ("bell:4000:-15:1", "shape"),
            ("peak:4000:-15:0", "Q 0"),
            ("peak:4000:99999:1", "gain"),
            ("peak:4000:nan:1", "gain"),
            ("peak:inf:-15:1", "frequency"),
            ("lowpass:4000:0:0.7", "gain is 0"),
            ("peak:4000", "wants"),
            ("", "wants"),
        ):
            with self.subTest(filter=filter_):
                self.assertIn(word, self.refused("--baseline", self.flat, "--expect", filter_))

    def test_a_baseline_that_does_not_exist_or_holds_no_result(self):
        self.assertIn("baseline", self.refused("--baseline", "/nonexistent/flat.txt"))
        self.assertIn("baseline", self.refused("--baseline", ""))
        with open(self.flat, "w") as f:
            f.write("not a result\n")
        self.assertIn("RESULT", self.refused("--baseline", self.flat))

    def test_an_output_file_that_cannot_be_written(self):
        self.assertIn("cannot write", self.refused("--out", os.path.join(self.work, "no", "flat.txt")))
        for path in (self.work, "/dev/null", ""):
            self.assertIn("not an ordinary file", self.refused("--out", path))

    def test_an_empty_device_name_does_not_mean_any_device(self):
        real, measure_eq.find_card = measure_eq.find_card, lambda: "hw:CARD=9,DEV=0"
        try:
            self.assertIn("--device", self.refused("--device", ""))
        finally:
            measure_eq.find_card = real


@unittest.skipIf(np is None, "numpy is not installed")
class PlayingAndRecording(unittest.TestCase):
    """A run whose timing is broken must stop: its tones are not where measure() looks for them."""

    SILENCE = "sys.stdout.buffer.write(bytes(200000))"
    LISTEN = "sys.stdin.buffer.read()"

    def alsa(self, aplay=LISTEN, arecord=SILENCE):
        """Put stand-ins for the two programs, with these Python bodies, first on PATH."""
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        for name, body in (("aplay", aplay), ("arecord", arecord)):
            path = os.path.join(work.name, name)
            with open(path, "w") as f:
                f.write("#!%s\nimport os, signal, sys, time\n%s\n" % (sys.executable, body))
            os.chmod(path, 0o755)
        self.addCleanup(os.environ.__setitem__, "PATH", os.environ["PATH"])
        os.environ["PATH"] = work.name + ":" + os.environ["PATH"]

    def play(self):
        return measure_eq.play_and_record("fake", np.zeros(100), 0.1)

    def test_a_clean_run_returns_the_recording(self):
        self.alsa()
        samples, said = self.play()
        self.assertEqual((len(samples), said), (100000, b""))

    def test_an_underrun_stops_the_run_in_any_language(self):
        self.alsa(
            aplay=self.LISTEN + "\nenglish = os.environ.get('LC_ALL') == 'C'"
            "\nsys.stderr.write('underrun!!!' if english else 'perte!!!')"
        )
        with self.assertRaisesRegex(SystemExit, "ran dry"):
            self.play()

    def test_a_failing_arecord_stops_the_run(self):
        self.alsa(arecord=self.SILENCE + "\nsys.exit('read error: No such device')")
        with self.assertRaisesRegex(SystemExit, "arecord failed: read error"):
            self.play()

    def test_an_overrun_stops_the_run(self):
        said = b"overrun!!! (at least 5.0 ms long)"
        with recorded(lambda device: recording(0.1), said), self.assertRaisesRegex(SystemExit, "overran"):
            measure_eq.measure("fake")

    def test_a_missing_alsa_program_is_one_clean_line(self):
        real = measure_eq.shutil.which
        measure_eq.shutil.which = lambda program: None
        try:
            with self.assertRaisesRegex(SystemExit, "not installed"):
                self.play()
        finally:
            measure_eq.shutil.which = real

    def test_ctrl_c_is_not_a_traceback(self):
        self.alsa(arecord="os.kill(os.getppid(), signal.SIGINT); time.sleep(1)")
        # A shell's background job ignores Ctrl-C and its children inherit that, hence the preexec_fn.
        done = subprocess.run(
            [sys.executable, measure_eq.__file__, "--device", "fake"],
            capture_output=True,
            text=True,
            timeout=60,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
            check=False,
        )
        self.assertEqual((done.returncode, done.stderr), (130, "stopped\n"))


if __name__ == "__main__":
    unittest.main()
