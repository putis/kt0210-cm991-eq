# Checking this yourself

The main claims here are about bytes in a chip you own, so you can dump them and check my notes
against them. This page shows how far that goes and what is left to your judgement.

## 1. Dump your own firmware

Both commands only read:

```sh
sudo tools/kt0210.py dump 0x80000 0x7900 flash.bin     # the firmware image, about half a minute
sudo tools/kt0210.py dump 0x0     0x20000 rom.bin      # the chip's ROM, about two minutes
```

Each word is read twice and compared; a word that differs is read three more times and only accepted
when those agree. The last line says `complete and read twice with the same bytes` when the dump is
clean. You also get a SHA-256 for each file.

Music can keep playing while it runs: the audio stream kept going during my dumps, but I did not listen
for artefacts.

## 2. Check the main claims

```sh
analysis/verify_claims.py --flash flash.bin --rom rom.bin
```

Every line is PASS, FAIL or SKIP, with what was expected and what was found. The exit code is 0 only
when nothing failed. On my device:

```text
33 passed, 0 failed, 0 skipped
```

Without `nds32le-elf-objdump` installed the code checks turn into SKIP and the data checks still run
(22 passed and 2 skipped; 17 passed and 1 skipped on a flash dump alone).

The checks cover the flash header, the settings block and its band layout, the command hook, and
the ROM's report handler. They do not cover most of the addresses in [PROTOCOL.md](PROTOCOL.md), the
RAM structures, or the meaning of most rows in [SETTINGS-MAP.md](SETTINGS-MAP.md); sections 3 to 5
below are how you check those.

**A FAIL is not a bug report against your DAC.** It most likely means your device runs a different
firmware, and that is worth knowing. Please open an issue with the output of `sudo tools/kt0210.py info`
and the failing lines.

The SHA-256 lines at the end are not checks. My flash hash is from before any save or factory reset;
both change the sector at `0x81000`, which is inside the flash dump, so after either one your hash
differs even on identical firmware.

## 3. Check the live device against its own flash

At boot the DAC loads its settings from flash, so as long as nothing was saved or changed, the two agree:

```sh
sudo tools/kt0210.py read 0 24 53 54 183 184      # live settings words
analysis/show_settings.py --flash flash.bin       # the same words in your dump
```

The exceptions are a few words the firmware rewrites in RAM: the string pointers (179-181) always
differ, and the jack state in index 185 and the crosstalk words (201/202) can.

## 4. Read the code yourself

If you want to follow the handlers rather than trust the addresses in [PROTOCOL.md](PROTOCOL.md):

```sh
analysis/disassemble.py flash.bin 0x84CC4 0x84D90     # the command hook
analysis/disassemble.py rom.bin   0x1BFEC 0x1C090     # the report handler
```

That is a wrapper around `nds32le-elf-objdump` which also decodes the three instructions current
binutils prints as `*unknown*`, so handlers no longer look as if they stop in the middle.
[ANALYSIS.md](ANALYSIS.md) describes it and the rest of the `analysis/` tools.

## 5. Measure the EQ, or test it by ear

The reliable way is to measure it, and the CM991 can do that itself. Its one jack carries the
headphone output and a microphone input: plug in a headset with an inline microphone (or a splitter
with headphones and a microphone), lay the earpieces against the microphone, turn the volume up,
and then

```sh
sudo tools/measure_eq.py --out flat.txt                                   # with every band off
sudo tools/kt0210.py eq set 11 --freq 4000 --gain -15 --q 0.3 --on --yes
sudo tools/measure_eq.py --baseline flat.txt --expect peak:4000:-15:0.3
```

The last run prints, per frequency, what changed and what a textbook filter of that shape would do,
then the mean and the worst difference. On my device the mean was 0.07 dB from 630 Hz up
([MEASUREMENTS.md](MEASUREMENTS.md), which also lists what the tool needs). Below about 500 Hz a
small earpiece gives little level, so those rows scatter.

Without a microphone, by ear, blind:

1. Play something steady you know well.
2. Set a strong, obvious dip, switched off at first:
   `sudo tools/kt0210.py eq set 11 --freq 4000 --gain -15 --q 0.3 --off --yes`
3. Have someone else (or a script with random sleeps) toggle only the switch:
   `sudo tools/kt0210.py eq on 11 --yes` / `sudo tools/kt0210.py eq off 11 --yes`
4. Write down what you hear and when, then compare with the schedule afterwards.

A 4 kHz dip of -15 dB at Q 0.3 is wide and obvious: everything sounds duller with it on. If you hear
nothing at all, check that the DSP switch (index 24) is on; `sudo tools/kt0210.py eq` prints it.

When you are done: unplug the DAC, or run `sudo tools/kt0210.py factory-reset --yes`.
