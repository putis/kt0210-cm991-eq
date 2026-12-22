# The protocol

Read out of a UGREEN CM991 (`2b89:7565`, chip id `0210B02`, firmware `1.0.1_251016_B1`) that I own.
The five commands `tools/kt0210.py` sends were tried on that device. Everything else on this page
comes from its firmware's code, unless it says measured. Addresses are the ones the firmware's read
command sees: ROM at `0x00000`-`0x1FFFF`, RAM from `0x40000`, the flash window from `0x80000`, chip
registers at `0xC00xxxxx` (which `tools/kt0210.py` refuses to read).

## The frame

One HID report on **report id `0x4B`**, 11 bytes on `/dev/hidraw*` (the report id and 10 data bytes),
sent on the interrupt OUT endpoint of the DAC's only HID interface, which also carries the headset
buttons:

```text
4b  a0 a1 a2 a3  op  00  v0 v1 v2 v3
    address,         |   value,
    low byte         |   low byte first
    first            unused
```

Answers come back as input reports on the same id. There is no checksum, no sequence number and no
flow control; send one frame, wait for its answer, then send the next. About 2 ms per exchange is
comfortable.

## The commands

In the evidence column, *tried* means sent to my device and answered as described, and *code* means
read from the disassembly only.

| op | address field | value field | what it does | answer | evidence |
|---|---|---|---|---|---|
| `0x08` | memory address | | reads the 32-bit word there | report `0x4B`, the word in data bytes 0-3 | tried, thousands of times |
| `0x21` | settings index 0-255 | | reads that settings word | index and op echoed, the word in data bytes 6-9 | tried |
| `0x31` | settings index 0-255 | the new word | writes it; applied at once for indices 21-148 and 190-202, otherwise only stored | ack, value 3 (1 outside those ranges) | tried: 37 logged acks, all 3; the 1 is from the code |
| `0x32` | 0 | | saves the settings table to flash `0x81000`, then resets the chip | ack, value 3, then about a second off the USB bus | tried twice |
| `0x33` | 0 | | erases that saved copy, then resets the chip | ack, value 3, then about a second off the USB bus | tried once |
| `0x88` | memory address | the new word | writes that word of memory, no checks at all | none | code |
| `0xF1`-`0xF9` | varies | varies | build a 30-byte block that replaces the USB serial string; `0xF5`, `0xF7` and `0xF9` erase and program a flash sector and then reset the chip | ack with the op echoed | code |

**Counting the bytes.** The data bytes are numbered from the byte after the report id, the way the
frame above is drawn. On `/dev/hidraw*` the report id is byte 0, so "data byte 6" is byte 7 of what
you read. Getting that wrong is the easiest bug to write here, and I wrote it once.

`0x52`, `0x57`, `0x53` and `0x43`, which other KTMicro tools use, **are not implemented in this
firmware**: neither the report handler nor the command hook knows them. `0x52`, the register read of
those tools, was sent 41 times and never answered; for the other three that conclusion comes from
the code, not from sending them.

The ack of `0x31` marks the index range, not an effect: index 52 acks 3, and I found no code that
reads it.

`tools/kt0210.py` can send `0x08`, `0x21`, `0x31`, `0x32` and `0x33`. It cannot build `0x88`, the
`0xF*` family or a bootloader frame; see [SAFETY.md](SAFETY.md).

## The settings table

256 words in RAM. Word 0 and word 255 both hold `0x12345678`, but only word 255 is checked: at boot
the firmware loads **flash `0x81000`** when the last word of that block is `0x12345678`, otherwise
the factory block at **flash `0x82000`**. I found no code that reads word 0. `0x32` writes the
block at `0x81000`, `0x33` erases it. The factory block is never touched by either, so a factory
reset is always one command away.

Writes with `0x31` go into the live table and, for indices 21-148, also into a second copy the DSP
reads, followed by the routine that recomputes that parameter. That is why a band changes the sound
while music is playing, with no replug and no save.

What each index means: [SETTINGS-MAP.md](SETTINGS-MAP.md).

## The EQ bands

20 bands of two words each: **indices 53-82 are the 15 playback bands**, **indices 83-92 the 5
microphone bands**. Bands count from 0: band *n* of the playback EQ starts at index `53 + 2n`, band
*n* of the microphone EQ at `83 + 2n`.

Word 1, gain and Q:

```text
bits 31-16   gain in 0.1 dB, signed      (-600 .. +240 = -60.0 .. +24.0 dB)
bits 15-0    Q times 1000                (200 .. 60000 = 0.2 .. 60; only peaking goes above 5000)
```

Word 2, frequency, type and the switch:

```text
bit 31       1 = this band is on        <- without this, nothing is audible
bits 30-28   filter type, 0..4
bits 19-0    centre frequency in 0.1 Hz (150 .. 200000 = 15 Hz .. 20 kHz)
```

The ranges are the firmware's own, read from the code; I did not probe the edges on the device.

The five filter types, each identified by measuring it on one band (band 11 at 4 kHz,
[MEASUREMENTS.md](MEASUREMENTS.md)). The name is what `tools/kt0210.py eq set --type` takes:

| type | name | shape | notes |
|---|---|---|---|
| 0 | `peak` | peaking | the usual EQ band |
| 1 | `lowpass` | low pass | gain 0 or a Q above 5 switches it off, see below |
| 2 | `highpass` | high pass | gain 0 or a Q above 5 switches it off, see below |
| 3 | `lowshelf` | low shelf | a Q above 5 is clamped to 5 |
| 4 | `highshelf` | high shelf | a Q above 5 is clamped to 5 |

**The pass filters have traps.** Their gain does not change the curve (measured at +10.0 dB), but a gain
of 0 makes the firmware pass the sound through unfiltered, and so does a Q above 5 (both from the code
at ROM `0xC650`, not tried). `tools/kt0210.py eq set` refuses both. And the set frequency is the -3 dB
point only at Q 0.707, which is what I measured; by the formula the level there is 20 log10(Q), so at Q 5
a pass filter *boosts* its corner by 14 dB.

The factory value of every slot is `0xFFC402C3` / frequency: -6.0 dB, Q 0.707, **switched off**. The
frequencies are 25, 40, 63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 16000 Hz,
and 25, 40, 63, 100, 160 Hz for the microphone.

Example, 4 kHz at -15.0 dB with Q 0.3, switched on:

```text
index 75 := 0xFF6A012C      4b 4b 00 00 00 31 00 2c 01 6a ff
index 76 := 0x80009C40      4b 4c 00 00 00 31 00 40 9c 00 80
```

Index **24**, the DSP switch, sits in front of the EQ: with bit 0 clear, no band, no limiter, no
fixed digital gain and nothing in the microphone chain is applied. Two stages run either way, before
the EQ: the polynomial correction at indices 193-200 (probably a harmonic-distortion compensation)
and the crosstalk cancellation (201/202). Index 24 ships as 1. It was never written on my device;
that reading is from the code and a live memory read-back.

Index 52 sits right in front of the bands and looks like an EQ switch. It is not: I found no code
that reads it, and writing it five times changed nothing audible.

The firmware brings an enabled band into the ranges above and then computes the filter coefficients
itself; you send the band, not biquad coefficients. Measured on band 11, each type follows the common
audio biquad formulas with a mean deviation of 0.04 to 0.21 dB, so a filter designed with those
formulas transfers directly. For shelves, see the note on formula sets in
[MEASUREMENTS.md](MEASUREMENTS.md).

## Where this lives, for anyone checking the code

Addresses in the firmware of my device, so the claims above can be found in a disassembly of a dump
of your own:

| what | address |
|---|---|
| report id dispatch | ROM `0x1C0FC` |
| report `0x4B` handler, decodes address/op/value | ROM `0x1BFEC` |
| `0x88` store / `0x08` load | ROM `0x1C068` / `0x1C072` |
| everything else goes to a hook | ROM `0x1C054`, hook pointer at RAM `0x43524` |
| the hook the flash installs | flash `0x84CC4` (registered at `0x85078`) |
| `0x21` / `0x31` / `0x32` / `0x33` | flash `0x84E4C` / `0x84D8C` / `0x84E74` / `0x84E00` |
| boot: which settings block to load | flash `0x8507C` |
| the live settings table / the DSP's copy | RAM `0x4513C` / `0x42F8C` |
| the 15-band EQ object / the 5-band one | RAM `0x42B70` / `0x42AD8` |
| playback band 0's parameters (`decode_ram.py --eq` lists the others) | RAM `0x4BB7C` |
| the dynamics modules: limiter, gate, expander, level detector | RAM `0x4C244` |
| the global pointer `$gp`, set at ROM `0x1480` | `0x43588` |
| band setup and the clamps | ROM `0xCB10` |
| the pass filters' coefficients | ROM `0xC650` |
| report `0x54` handler (bootloader entry) | ROM `0x1C090`, password string at ROM `0x1F798` |

`analysis/verify_claims.py` checks four of these rows against your dump: the hook, the `0x4B`
handler, the global pointer and the password string. `analysis/disassemble.py` prints any of these
ranges from your own dump ([ANALYSIS.md](ANALYSIS.md)).

The chip is an Andes NDS32 core. A disassembly that works:

```sh
nds32le-elf-objdump -D -b binary -m nds32  -EL --adjust-vma=0x80000 flash.bin
nds32le-elf-objdump -D -b binary -m n1h_v3 -EL --adjust-vma=0       rom.bin
```

Three instructions are missing from that build (`ifcall9`, `ifcall`, `ifret`), printed as
`*unknown*` or as unrelated bytes, which matters when you follow calls: several handlers end in an
`ifret` that objdump does not show, so they look like they simply stop. `analysis/disassemble.py`
decodes all three.

## What I did not work out

- The unit of the analogue gain fields (indices 190-192): the firmware writes raw 4-bit register
  fields and has no dB table for them. Only a measurement would tell.
- The purpose of the polynomial coefficients at indices 193-200 beyond what their maths does.
- Whether a `0x88` store into the flash window programs flash. I did not try.
