#!/usr/bin/env python3
"""measure_eq.py - measure what the EQ really does, using the DAC's own microphone input.

The CM991 has one 3.5 mm jack that carries both the headphone output and a microphone input (a
headset socket). Plug in a headset with an inline microphone, or a splitter with headphones and a
microphone, lay the earpieces against the microphone, and the DAC can measure itself: this plays
stepped tones through the headphone output, records them on the capture side, and reports the level
of each tone. Nobody should be wearing the earpieces; turn the volume up so the tones stand clear of
the room noise.

    sudo tools/measure_eq.py --out flat.txt                      # with every band off
    sudo tools/kt0210.py eq set 11 --freq 4000 --gain -15 --q 0.3 --on --yes
    sudo tools/measure_eq.py --baseline flat.txt --expect peak:4000:-15:0.3

The second run prints what changed against the first one, which is exactly what the EQ did: the
earpiece, the air path and the microphone are the same in both runs and cancel out. With --expect it
also prints what a textbook biquad of that shape would do, and the mean and worst difference;
docs/MEASUREMENTS.md has my results.

Needs numpy, alsa-utils (aplay, arecord) and a free sound card: it opens the hw: device directly, so
nothing else may be playing or recording on the DAC. I ran it with sudo, so root's Python needs
numpy; nothing in it needs root, and a user who may open the sound card should manage without (not
tried). Nothing is written except the file you ask for, and nothing is sent to the DAC's settings;
changing the EQ is kt0210.py's job.

MITNC-1.0 (MIT + NO CLAUDE), see LICENSE.
"""

import argparse
import glob
import math
import os
import shutil
import subprocess
import threading
import time

try:
    import numpy as np
except ImportError:  # only this tool needs it; say so instead of a traceback
    np = None

import kt0210  # the filter names and the USB ids are defined there

RATE = 48000
LEAD, GAP, TONE_SECS, AMPLITUDE = 0.4, 0.08, 0.35, 0.5
FREQS = [250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500, 16000]
SHAPES = tuple(kt0210.TYPES[n] for n in sorted(kt0210.TYPES))  # filter types 0..4, in that order


def find_card(vid=kt0210.VID, pid=kt0210.PID):
    """ALSA device name of the DAC, from its USB ids."""
    for path in sorted(glob.glob("/proc/asound/card[0-9]*")):
        try:
            with open(os.path.join(path, "usbid")) as f:
                if f.read().strip() == "%04x:%04x" % (vid, pid):
                    return "hw:CARD=%s,DEV=0" % os.path.basename(os.path.realpath(path)).replace("card", "")
        except OSError:
            continue
    return None


def sine(freq, secs, amp=AMPLITUDE):
    t = np.arange(int(RATE * secs)) / RATE
    fade = np.minimum(1.0, np.minimum(t, secs - t) / 0.015)  # no clicks between tones
    return amp * fade * np.sin(2 * np.pi * freq * t)


def build_signal():
    parts, starts, at = [np.zeros(int(RATE * LEAD))], [], LEAD
    for freq in FREQS:
        starts.append(at)
        parts.append(sine(freq, TONE_SECS))
        parts.append(np.zeros(int(RATE * GAP)))
        at += TONE_SECS + GAP
    parts.append(np.zeros(int(RATE * 0.3)))
    return np.concatenate(parts), starts, at + 0.3


def narrowband(x, freq):
    """Level of the component at freq inside x, in dBFS; everything else is ignored."""
    if len(x) < 64:
        return -120.0
    t = np.arange(len(x)) / RATE
    amplitude = 2 * abs(np.mean(x * np.exp(-2j * np.pi * freq * t) * np.hanning(len(x))) / 0.5)
    return -120.0 if amplitude <= 1e-9 else float(20 * np.log10(amplitude))


def envelope(x, freq):
    """Level of the component at freq in the tone-long window that STARTS at each sample."""
    n = int(RATE * TONE_SECS)
    total = np.concatenate([[0], np.cumsum(x * np.exp(-2j * np.pi * freq * np.arange(len(x)) / RATE))])
    return 2 * np.abs(total[n:] - total[:-n]) / n


def play_and_record(device, signal, seconds):
    """Play the signal and record at the same time. The recording is drained while it runs: a pipe
    holds well under a second of audio, and a full pipe makes arecord overrun into silence."""
    stereo = np.repeat((signal * 32767).astype("<i2")[:, None], 2, axis=1).tobytes()
    english = dict(os.environ, LC_ALL="C")  # alsa-utils translates "underrun" and "overrun"
    for program in ("arecord", "aplay"):
        if not shutil.which(program):
            raise SystemExit("%s is not installed (apt install alsa-utils)" % program)
    recorder = subprocess.Popen(
        [
            "arecord",
            "-D",
            device,
            "-f",
            "S16_LE",
            "-r",
            str(RATE),
            "-c",
            "1",
            "-d",
            str(int(seconds) + 2),
            "-t",
            "raw",
            "-q",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=english,
    )
    out, errors = recorder.stdout, recorder.stderr
    if out is None or errors is None:
        raise SystemExit("arecord gave no pipes")
    chunks = []
    reader = threading.Thread(target=lambda: chunks.extend(iter(lambda: out.read(8192), b"")), daemon=True)
    reader.start()
    time.sleep(0.5)
    player = subprocess.Popen(
        ["aplay", "-D", device, "-f", "S16_LE", "-r", str(RATE), "-c", "2", "-t", "raw", "-q"],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=english,
    )
    _, play_error = player.communicate(stereo)
    recorder.wait()
    reader.join(timeout=5)
    recorder_said = errors.read()
    out.close()
    errors.close()
    if player.returncode:
        raise SystemExit("aplay failed: %s" % play_error.decode()[:200])
    if b"underrun" in play_error:  # a gap moves every later tone
        raise SystemExit("playback ran dry, so the tones are not where they should be; run it again")
    if recorder.returncode:
        raise SystemExit("arecord failed: %s" % recorder_said.decode()[:200])
    return np.frombuffer(b"".join(chunks), dtype="<i2").astype(float) / 32768, recorder_said


def measure(device):
    signal, starts, seconds = build_signal()
    recorded, recorder_said = play_and_record(device, signal, seconds)
    if len(recorded) < RATE:
        raise SystemExit("nothing was recorded (%s)" % recorder_said.decode()[:200])
    if b"overrun" in recorder_said:
        raise SystemExit(
            "the recording overran, so the tones are not where they should be; run it again (%s)"
            % recorder_said.decode().strip()
        )

    # Each tone is found by its own frequency; the confident ones fix the timeline, and every tone is
    # then measured in its scheduled window, so a weak bass tone cannot latch onto a loud neighbour.
    candidates, strength = [], []
    for freq, start in zip(FREQS, starts):
        env = envelope(recorded, freq)
        peak = int(np.argmax(env))
        candidates.append(peak / RATE - start)
        strength.append(float(env[peak]) / max(1e-12, float(np.median(env))))
    confident = [offset for offset, s in zip(candidates, strength) if s > 8]
    t0 = float(np.median(confident if confident else candidates))
    agree = sum(1 for offset in candidates if abs(offset - t0) < 0.06)
    if agree < 5:
        print(
            "warning: only %d of %d tones agree on where the signal starts; is the volume up and "
            "are the earpieces at the microphone?" % (agree, len(FREQS))
        )

    quiet = recorded[: int(RATE * 0.3)]
    half = int(RATE * TONE_SECS * 0.3)
    levels, noises = {}, {}
    for freq, start in zip(FREQS, starts):
        centre = int(RATE * (t0 + start + TONE_SECS / 2))
        levels[freq] = narrowband(recorded[max(0, centre - half) : centre + half], freq)
        noises[freq] = narrowband(quiet, freq)
    return levels, noises, agree


def biquad_db(shape, freq, centre, gain_db, q):
    """Magnitude of a textbook biquad of that shape at freq, in dB (the usual audio EQ formulas)."""
    A = 10 ** (gain_db / 40)
    w0 = 2 * math.pi * centre / RATE
    alpha, cos0 = math.sin(w0) / (2 * q), math.cos(w0)
    if shape == "peak":
        b, a = [1 + alpha * A, -2 * cos0, 1 - alpha * A], [1 + alpha / A, -2 * cos0, 1 - alpha / A]
    elif shape == "lowpass":
        b, a = [(1 - cos0) / 2, 1 - cos0, (1 - cos0) / 2], [1 + alpha, -2 * cos0, 1 - alpha]
    elif shape == "highpass":
        b, a = [(1 + cos0) / 2, -(1 + cos0), (1 + cos0) / 2], [1 + alpha, -2 * cos0, 1 - alpha]
    elif shape == "lowshelf":
        s = 2 * math.sqrt(A) * alpha
        b = [A * ((A + 1) - (A - 1) * cos0 + s), 2 * A * ((A - 1) - (A + 1) * cos0), A * ((A + 1) - (A - 1) * cos0 - s)]
        a = [(A + 1) + (A - 1) * cos0 + s, -2 * ((A - 1) + (A + 1) * cos0), (A + 1) + (A - 1) * cos0 - s]
    elif shape == "highshelf":
        s = 2 * math.sqrt(A) * alpha
        b = [
            A * ((A + 1) + (A - 1) * cos0 + s),
            -2 * A * ((A - 1) + (A + 1) * cos0),
            A * ((A + 1) + (A - 1) * cos0 - s),
        ]
        a = [(A + 1) - (A - 1) * cos0 + s, 2 * ((A - 1) - (A + 1) * cos0), (A + 1) - (A - 1) * cos0 - s]
    else:
        raise SystemExit("unknown filter shape %r (one of %s)" % (shape, ", ".join(SHAPES)))
    w = 2 * math.pi * freq / RATE
    top = complex(b[0] + b[1] * math.cos(w) + b[2] * math.cos(2 * w), -(b[1] * math.sin(w) + b[2] * math.sin(2 * w)))
    bottom = complex(a[0] + a[1] * math.cos(w) + a[2] * math.cos(2 * w), -(a[1] * math.sin(w) + a[2] * math.sin(2 * w)))
    return 20 * math.log10(abs(top / bottom))


def read_levels(path):
    try:
        with open(path) as f:
            for line in f:
                if line.startswith("RESULT"):
                    levels = {int(p.split(":")[0]): float(p.split(":")[1]) for p in line.split() if ":" in p}
                    if all(freq in levels for freq in FREQS):
                        return levels
    except (OSError, ValueError) as e:
        raise kt0210.Refused("cannot use %s as a baseline: %s" % (path, e))
    raise kt0210.Refused("%s holds no complete RESULT line" % path)


def main():
    p = argparse.ArgumentParser(description="Measure the DAC's playback response through its own microphone input.")
    p.add_argument("--device", help="ALSA device, e.g. hw:CARD=Audio,DEV=0 (found automatically by default)")
    p.add_argument("--label", default="run", help="a name for this run")
    p.add_argument("--out", help="write the result here, to use as --baseline later")
    p.add_argument("--baseline", help="an earlier result file: print what changed since then")
    p.add_argument(
        "--expect",
        help="compare the change with a filter: shape:frequency:gain:Q, "
        "e.g. peak:4000:-15:0.3 (shapes: %s)" % ", ".join(SHAPES),
    )
    args = p.parse_args()

    if np is None:
        raise SystemExit(
            "this tool needs numpy (apt install python3-numpy, or pip install numpy). "
            "The other tools in this repository do not."
        )
    if args.out is not None:
        kt0210.check_output_file(args.out)  # find out now, not after the tones
    baseline = read_levels(args.baseline) if args.baseline is not None else None
    expected = None
    if args.expect is not None:
        try:
            shape, centre, gain, q = args.expect.split(":")
            expected = (shape, float(centre), float(gain), float(q))
        except ValueError:
            raise kt0210.Refused("--expect wants shape:frequency:gain:Q, e.g. peak:4000:-15:0.3")
        if baseline is None:
            raise kt0210.Refused("--expect compares a change, so it needs --baseline as well")
        if shape not in SHAPES:
            raise kt0210.Refused("--expect: the shape is one of %s" % ", ".join(SHAPES))
        problem = kt0210.band_problem(expected[1], expected[2], expected[3], kt0210.TYPE_NUMBERS[shape])
        if problem:  # a filter this DAC would not compute
            raise kt0210.Refused("--expect: " + problem)
    device = args.device if args.device is not None else find_card()
    if not device:
        raise SystemExit("no CM991 sound card found; name one with --device (see arecord -L)")
    print("device %s, %d tones, %.1f s" % (device, len(FREQS), LEAD + len(FREQS) * (TONE_SECS + GAP)))
    levels, noises, agree = measure(device)
    print("timeline: %d of %d tones agree on where the signal starts" % (agree, len(FREQS)))

    header = "%9s %10s %8s" % ("frequency", "level", "SNR")
    if baseline:
        header += " %10s" % "change"
    if expected:
        header += " %10s %9s" % ("a filter", "difference")
    print(header)
    deviations = []
    for freq in FREQS:
        line = "%7d Hz %7.2f dB %5.1f dB" % (freq, levels[freq], levels[freq] - noises[freq])
        if baseline:
            change = levels[freq] - baseline[freq]
            line += " %+9.2f dB" % change
            if expected:
                want = biquad_db(expected[0], freq, expected[1], expected[2], expected[3])
                line += " %+9.2f dB %+8.2f" % (want, change - want)
                if freq >= 630:
                    deviations.append(abs(change - want))
        print(line + ("   <- weak" if levels[freq] - noises[freq] < 12 else ""))
    if deviations:
        print(
            "deviation from that filter, 630 Hz and up: mean %.2f dB, worst %.2f dB"
            % (sum(deviations) / len(deviations), max(deviations))
        )
    label = "_".join(args.label.replace(":", "_").split()) or "run"  # one word, so it reads back
    result = "RESULT %s %s" % (label, " ".join("%d:%.2f" % (f, levels[f]) for f in FREQS))
    print(result)
    if args.out is not None:
        with open(args.out, "w") as f:
            f.write(result + "\n")
        print("written to %s" % args.out)
    return 0


if __name__ == "__main__":
    kt0210.run_program(main, kt0210.Refused)
