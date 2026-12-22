# What the EQ actually does, measured

The CM991 can measure itself. Its one 3.5 mm jack carries both the headphone output and a
microphone input, so with a headset that has an inline microphone (or a splitter with headphones and
a microphone) and the earpieces lying against that microphone, the whole chain is one device:

```text
USB -> DAC -> headphone amp -> earpiece -> air -> microphone -> ADC -> USB
```

The absolute curve of that chain means nothing (the earpiece and the air path dominate it), but the
*difference* between two runs is exactly what the EQ did, because nothing else moved between them.

Method: 19 stepped tones from 250 Hz to 16 kHz, 0.35 s each, played and recorded at 48 kHz, each tone
measured narrowband at its own frequency (`tools/measure_eq.py`). One run with every band off is the
baseline; each later run is reported as the change against it. The tables below show a selection of
the 19 tones; the full runs are what the tool prints.

The tool needs numpy, alsa-utils and the sound card to itself: it opens the `hw:` device directly,
so stop anything that plays or records on the DAC first. Turn the volume up so the tones stand clear
of the room noise, and nobody should be wearing the earpieces. It sends nothing to the DAC's
settings. I ran it with sudo, so root's Python needs numpy; nothing in it needs root, and a user who
may open the sound card (usually the audio group) should manage without, but I have not tried that.

The first column of section 1 comes from:

```sh
sudo tools/measure_eq.py --out flat.txt
sudo tools/kt0210.py eq set 11 --freq 4000 --gain -15 --q 0.3 --on --yes
sudo tools/measure_eq.py --baseline flat.txt --expect peak:4000:-15:0.3
```

The other runs work the same way: change the `eq set` options, and `--expect` to the shape, frequency,
gain and Q you set.

## 1. Gain, frequency and Q are exactly what the words say

Band 11 (4000 Hz slot), filter type 0, against a textbook peaking biquad of the same settings:

| frequency | asked -15.0 dB, Q 0.3 | a textbook filter | asked +10.0 dB, Q 2.0 | a textbook filter | band off again |
|---|---|---|---|---|---|
| 250 Hz | -0.69 dB | -0.88 dB | -0.05 dB | +0.01 dB | -1.33 dB |
| 630 Hz | -3.76 dB | -3.86 dB | +0.12 dB | +0.08 dB | +0.17 dB |
| 1000 Hz | -6.67 dB | -6.64 dB | +0.21 dB | +0.20 dB | +0.05 dB |
| 2000 Hz | -11.67 dB | -11.73 dB | +1.09 dB | +1.10 dB | -0.01 dB |
| 3150 Hz | -14.38 dB | -14.50 dB | +4.90 dB | +4.99 dB | -0.03 dB |
| **4000 Hz** | **-15.01 dB** | **-15.00 dB** | **+9.87 dB** | **+10.00 dB** | **+0.04 dB** |
| 5000 Hz | -14.68 dB | -14.54 dB | +5.30 dB | +5.21 dB | +0.01 dB |
| 8000 Hz | -11.18 dB | -11.31 dB | +0.90 dB | +0.94 dB | +0.08 dB |
| 12500 Hz | -6.83 dB | -6.81 dB | +0.21 dB | +0.21 dB | +0.04 dB |
| 16000 Hz | -3.90 dB | -3.89 dB | +0.08 dB | +0.08 dB | +0.00 dB |

Mean deviation from the textbook filter, 630 Hz and up: **0.07 dB** for the dip, **0.04 dB** for the
boost (worst single point 0.21 dB). Switching the band off again returns to the baseline within
0.16 dB on average.

So the fields mean exactly what [PROTOCOL.md](PROTOCOL.md) says: **gain in units of 0.1 dB**,
**Q times 1000**, **frequency times 10**, and the firmware computes an ordinary biquad from them. The
250-500 Hz tones are the weak end of the measurement, not the EQ: a small earpiece next to a
microphone gives little bass, and those tones scatter by up to 2.4 dB, also between two runs with every
band off. In the high-pass run of section 2 they read 15 to 32 dB too loud, probably because the filter
pushes them below the noise.

## 2. All five filter types, identified by measurement

Same band, 4000 Hz, +10.0 dB, Q 0.707, filter types 1 to 4 (type 0 is the peaking filter above):

| frequency | type 1 | type 2 | type 3 | type 4 |
|---|---|---|---|---|
| 630 Hz | -0.01 dB | -34.40 dB | +10.16 dB | +0.14 dB |
| 1000 Hz | +0.13 dB | -24.51 dB | +10.10 dB | +0.18 dB |
| 2000 Hz | -0.33 dB | -12.61 dB | +9.14 dB | +0.59 dB |
| 4000 Hz | -2.90 dB | -2.89 dB | +5.05 dB | +5.06 dB |
| 8000 Hz | -13.45 dB | -0.26 dB | +0.45 dB | +9.16 dB |
| 16000 Hz | -32.45 dB | -0.04 dB | -0.02 dB | +10.21 dB |

Each column was compared with every textbook filter shape; the best fit and its mean deviation over
630 Hz to 16 kHz:

| type | it is a | mean deviation | next best shape |
|---|---|---|---|
| 0 | **peaking** | 0.07 dB (dip), 0.04 dB (boost) | high shelf, 5.12 dB and 5.92 dB |
| 1 | **low pass** | 0.09 dB | peaking, 11.30 dB |
| 2 | **high pass** | 0.21 dB | peaking, 14.53 dB |
| 3 | **low shelf** | 0.12 dB | peaking, 4.91 dB |
| 4 | **high shelf** | 0.12 dB | peaking, 4.10 dB |

The runner-up is at least 4.1 dB off in every case, so these are identifications, not guesses. The
means hide single points: the high pass is 1.90 dB off at 630 Hz, deep in its stop band.

Types 1 and 2 ignored the +10.0 dB, as a pass filter should: their pass band stayed at 0 dB. At this Q,
0.707, both sit close to -3 dB at the set frequency (type 1 reads -2.90 dB at 4 kHz, type 2 -2.89 dB),
the usual definition of the corner frequency. Neither holds for every setting: by the code, a gain of 0
switches a pass filter off, and another Q moves the level at the corner
([PROTOCOL.md](PROTOCOL.md), "The EQ bands").

## 3. What this costs the device

Nothing is written to flash by any of this. All the settings writes above live in RAM, and the band
was put back to its factory words afterwards (`0xFFC402C3` / `0x00009C40`). Unplugging the DAC does
the same thing.

## Limits of this method

- **One device, one band.** Everything here is one CM991 on one firmware, and every run used band
  11 at 4 kHz. That the other bands behave the same follows from the layout, not from a measurement.
- **The microphone input is the DAC's own**, so its own microphone path is in the loop. It is flat
  enough to cancel out between runs, but this is not a measurement microphone and not an absolute
  frequency response.
- **Up to 500 Hz the measurement is weak** (section 1 has the numbers). Treat the bass rows as
  qualitative.
- **No phase, no distortion, no level sweep.** Only magnitude, at one playback volume, at 48 kHz.
- The comparison curve is the common audio biquad formula set; a different formulation of shelves
  would shift the shelf rows slightly without changing which shape fits.
