# KT0210 (UGREEN CM991): reading and changing the EQ inside the DAC

The UGREEN CM991 is a USB-C to 3.5 mm adapter with a microphone input, and the KTMicro KT0210 inside
it computes a 15-band playback EQ on the chip (and, going by its code, a 5-band microphone EQ). So
whatever you set applies to every app, with no software mixer in the way, and once saved it goes
with the adapter to whatever you plug it into. I found no UGREEN app or tool that reaches it. I read
the firmware out of the chip over its own memory-read op (128 KiB of ROM and the 30,976-byte flash
image at `0x80000`, every word twice and compared), disassembled both, and this repository is the
command set that came out of it, plus a Linux tool that speaks it: read the settings, change a band,
hear it immediately, keep it across a replug, or put the factory settings back.

You can use this repository with Claude or any other AI tool. The NO CLAUDE licence only shuts out
Anthropic itself.

```sh
sudo tools/kt0210.py info                                                 # which firmware, which settings
sudo tools/kt0210.py eq                                                   # the 15 playback bands
sudo tools/kt0210.py eq set 11 --freq 4000 --gain -6 --q 0.7 --on --yes   # 4 kHz, -6 dB, switched on
sudo tools/kt0210.py save --yes                                           # keep it across a replug
sudo tools/kt0210.py eq off 11 --yes                                      # that band off again, live only
sudo tools/kt0210.py factory-reset --yes                                  # everything back
```

Bands count from 0, `--type` takes `peak`, `lowpass`, `highpass`, `lowshelf` or `highshelf`, and
`--mic` (on `eq` or `eq set`) picks the microphone bands. Unplugging the DAC undoes anything you have
not saved. That is the undo button behind every experiment here.

And because the CM991 has a microphone input, it can check its own work. Its one jack carries the
headphone output and the microphone input: with a headset that has an inline microphone, earpieces
lying against that microphone, `tools/measure_eq.py` plays tones, records them and prints what the
EQ did, in dB.

```sh
sudo tools/measure_eq.py --out flat.txt                                   # EQ flat: the baseline
sudo tools/kt0210.py eq set 11 --freq 4000 --gain -15 --q 0.3 --on --yes
sudo tools/measure_eq.py --baseline flat.txt --expect peak:4000:-15:0.3   # what changed, vs theory
```

## Specifications

Written for and tested on exactly one device. The microphone row and the limits in the last row are read
from its code, not tested:

| | |
|---|---|
| device | UGREEN CM991, USB-C to 3.5 mm with a microphone input |
| USB id | `2b89:7565` |
| chip | KTMicro KT0210, chip id `0210B02`, flash tag `KT_slv1b_flash__` |
| firmware | `1.0.1_251016_B1`, built 6 November 2025 |
| playback EQ | 15 bands, settings indices 53-82 |
| microphone EQ | 5 bands, settings indices 83-92 (from the code, untested) |
| per band | 15 Hz-20 kHz, gain -60 to +24 dB, Q 0.2-60 (shelves and pass filters 0.2-5), five filter types (the firmware's limits, not probed at the edges) |

Other KT0210 devices exist (the Tanchjim Bunny DSP is `31b2:1112`), and they may run a different
firmware generation with a different command set. `sudo tools/kt0210.py info --vid xxxx --pid xxxx`
only reads, so it is the gentlest thing to try first, but a read is still a raw load inside the
firmware and a `0x4B` report may mean something else entirely on another generation, so do it on a
DAC you can afford to unplug and replug. If yours answers, open an issue with the output: which
device runs which firmware generation is the part I am missing.

## The op codes

Report `0x4B`, eleven bytes: `4b [address, four bytes low byte first] [op] 00 [value, four bytes low
byte first]`. The ROM answers the memory ops itself and hands the rest to a hook the flash registers
at boot (the function at `0x84CC4` in the flash image), and that hook is built around a settings
table of 256 words in RAM. The table is loaded at boot from the factory block at `0x82000` in the
flash image, or from a saved copy at `0x81000` when there is one.

| op | what it does | answers |
|---|---|---|
| `0x08` | read a 32-bit word of memory | the word |
| `0x21` | read settings word *n* | the word |
| `0x31` | write settings word *n*; applied at once for indices 21-148 and 190-202, otherwise only stored | an ack |
| `0x32` | save the settings to flash (survives unplugging) | an ack, then the chip resets: about a second off the USB bus |
| `0x33` | erase that saved copy: back to the factory settings | the same |

A write looks like this: `4b 45 00 00 00 31 00 c3 02 3c 00` sets index 69, the gain-and-Q word of
playback band 8, to +6.0 dB at Q 0.707, and comes back as `4b 45 00 00 00 31 00 03 00 00 00`;
reading index 69 again with op `0x21` then answers `0x003C02C3`. Nothing is written to flash, and a
replug undoes it. Whether you hear it depends on the band's other word: bands ship with their enable
bit clear, so set that too (`sudo tools/kt0210.py eq set 8 --gain 6 --on --yes`) before listening.

Frame layout, the ops this tool deliberately does not send, and where each handler sits:
[docs/PROTOCOL.md](docs/PROTOCOL.md). What each of the 256 settings words does:
[docs/SETTINGS-MAP.md](docs/SETTINGS-MAP.md). What the EQ measurably does:
[docs/MEASUREMENTS.md](docs/MEASUREMENTS.md).

## Verification

The main claims can be checked against a dump of **your own** device:

```sh
sudo tools/kt0210.py dump 0x80000 0x7900 flash.bin     # about half a minute
sudo tools/kt0210.py dump 0x0     0x20000 rom.bin      # about two minutes
analysis/verify_claims.py --flash flash.bin --rom rom.bin
```

That prints PASS or FAIL for each check and the SHA-256 of your dumps next to mine. On my device it
is 33 of 33 with a disassembler installed, 22 plus 2 skips without one.
[docs/VERIFY.md](docs/VERIFY.md) walks through it and says what the checks leave out.

## What is measured, and what is only read from the code

The EQ is measured, not guessed at, on one band (band 11 at 4 kHz): stepped tones out of the
headphone jack, recorded on the DAC's own capture side with the earpieces against the microphone,
one run with the EQ flat as the baseline, and only the difference between runs is used. Numbers and
method in [docs/MEASUREMENTS.md](docs/MEASUREMENTS.md). Everything else was tried on the device or
read from the firmware's code, and the table says which. One listening test was blind: a script
toggled a dip at random times, and I reported what I heard without knowing the times. The save and
replug checks were not blind.

| claim | how I know |
|---|---|
| gain is in units of 0.1 dB | measured: asked -15.0 dB, got -15.01 dB at the centre frequency |
| frequency is in units of 0.1 Hz, the Q field is Q × 1000 | measured: the curve follows a textbook biquad with a mean deviation of 0.07 dB from 630 Hz up |
| filter types 0-4 are peak, low pass, high pass, low shelf, high shelf | measured: each fits its shape with a mean deviation of 0.21 dB or less; the next best shape is 4.1-14.5 dB off |
| a band is audible only with bit 31 set | measured, and separately heard in the blind test |
| reading settings and memory works | thousands of frames; every word of the dumps read twice and compared |
| a band write arrives and applies live | written, acked, read back and measured; heard switching in the blind test |
| unplugging reverts an unsaved change | written, heard, unplugged, heard gone, read back as factory |
| `0x32` keeps it across a replug | saved, replugged, still audible, flash read back |
| `0x33` restores the factory settings | run, gone again, flash sector read back erased |
| the frequency, Q and gain limits | from the code that applies them; not probed at the edges |
| the DSP switch (index 24) turns the EQ chain off | from the code and a live memory read-back; never written, so `tools/kt0210.py dsp` is untested |
| what the microphone EQ does | **untested**, read from the code only |
| the analogue gain steps (indices 190-192) | **guesses**, see [docs/SETTINGS-MAP.md](docs/SETTINGS-MAP.md) |

## Safety

The firmware checks almost nothing it receives: no bound on a settings index, no mapping check on a
memory address. So the tool builds exactly five kinds of frame, gates every one of them, and refuses
everything else: the raw store `0x88`, the serial-number ops, the bootloader frame. Read
[docs/SAFETY.md](docs/SAFETY.md) before you reach past it; it also lists what I did **not** do, and
what this DAC was sent.

No warranty: this is unofficial, unaffiliated with UGREEN and KTMicro, and it changes settings inside
a device that has no reset button.

## Project structure

```text
tools/                  point these at a DAC
  kt0210.py             read and change the settings; dump memory
  measure_eq.py         play tones, record them on the DAC's own microphone input, print what the EQ did
analysis/               point these at a dump; no device, nothing is sent
  verify_claims.py      check the main claims against your own dump
  show_settings.py      the 256 settings words, annotated
  decode_ram.py         the structures the DSP is really running
  disassemble.py        read the code, with the instructions objdump mangles decoded
  find_refs.py          who touches a setting, who calls an address
  compare_rom_flash.py  which ROM functions this firmware replaces
  _shared.py            what the analysis tools share; not a command
docs/                   PROTOCOL, SETTINGS-MAP, MEASUREMENTS, VERIFY, ANALYSIS, SAFETY
tests/                  run without a DAC and without a dump
```

## Installation

Linux and Python 3.8 or newer. Clone it and run it; there is nothing to build. `kt0210.py` and the
analysis tools need only the standard library. `tools/measure_eq.py` needs numpy and alsa-utils
(`aplay`, `arecord`). `analysis/disassemble.py` and `analysis/find_refs.py --table` need
`nds32le-elf-objdump` (GNU binutils for the NDS32 architecture, e.g. the Arch package
`nds32le-elf-binutils`); without it, `verify_claims.py` skips its code checks.

`kt0210.py` needs root because `/dev/hidraw*` belongs to root. If you would rather not use `sudo`,
a udev rule can give a group access to this one device. I have not used this rule myself (I ran
everything with sudo), and `plugdev` exists on Debian and Ubuntu; elsewhere create the group or pick
another:

```text
# /etc/udev/rules.d/70-kt0210.rules
KERNEL=="hidraw*", ATTRS{idVendor}=="2b89", ATTRS{idProduct}=="7565", MODE="0660", GROUP="plugdev"
```

`sudo udevadm control --reload && sudo udevadm trigger`, then replug the DAC.

With two matching DACs plugged in, `kt0210.py` stops and asks which one: add `--node /dev/hidrawN`.

The tests need no DAC and no dump, and are the fastest way to see whether anything here is broken:

```sh
tools/kt0210.py selftest                  # frame builders, band encoding and the guards
python3 -m unittest discover -s tests     # the tools against a simulated DAC and synthetic dumps
```

pytest runs the same tests. Most of those for `measure_eq.py` need numpy and are skipped without it.
`ruff check` and `ruff format --check` keep the style; their settings are in `ruff.toml`.

## Related work

- [Chronosauros/contour](https://github.com/Chronosauros/contour): Android app for DAC equalisers;
  the CM991 came up in its issue #82, which is where these notes started.
- [jeromeof/devicePEQ](https://github.com/jeromeof/devicePEQ): WebHID equaliser for many USB DACs.
- [onbot7/BunnyDSPLinux](https://github.com/onbot7/BunnyDSPLinux): Tanchjim Bunny DSP, also a KT0210,
  but the `0x52` generation.
- [eyad-elghareeb/kt0231h](https://github.com/eyad-elghareeb/kt0231h): a wide survey of which KT chip
  is which, and which image layout each one uses.
- [gxcreator/ktmicro-tools](https://github.com/gxcreator/ktmicro-tools): the `0x52` register
  protocol, documented.

## Licence

Everything in this repository (the tools, the docs, the measurements) is under the **MIT + NO
CLAUDE** licence, MITNC-1.0 ([LICENSE](LICENSE), SPDX `LicenseRef-MITNC-1.0`): MIT-style terms for
everyone except Anthropic, PBC and its affiliates, which makes it source-available rather than OSI
open source (GitHub lists the licence as "Other"). Copies and derived works must keep its Section 2,
and nobody may knowingly pass the work on to an excluded party. Using it with the tools of your
choice, including theirs, is explicitly not restricted; what is reserved is any right for Anthropic
to retain, train on, evaluate on or distill from the work.
