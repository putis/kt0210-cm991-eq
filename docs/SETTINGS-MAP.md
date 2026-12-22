# The settings table, index by index

256 words in RAM at `0x4513C`, loaded at boot from flash (see [PROTOCOL.md](PROTOCOL.md)). Read a
word with command `0x21`, write it with `0x31`.

Indices **21-148** are the audio parameter block: a write to one of them also lands in the copy the
DSP reads and is applied at once. Indices **190-202** have handlers of their own and also take effect
immediately. Every other index is only stored; the firmware's own code reads it (USB descriptors,
jack detection), mostly while it starts up.

**Keep out of index 0, 255 and everything from 149 up unless you mean it.** Those words hold the
table's own magic words (0 and 255), the USB strings, the USB vendor and product id, the sample
rates, the maximum power and the jack detection setup. A wrong value there, followed by a save, can
leave a DAC that identifies itself differently or does not detect its jack properly.
`tools/kt0210.py write` therefore asks for `--force` on top of `--yes` for those indices.

**How much to trust each row.** A disassembler cannot measure sound, so each row says where its
claim comes from:

- **measured**: measured acoustically on the device ([MEASUREMENTS.md](MEASUREMENTS.md))
- **tried**: written on the device and listened to, not measured
- **code+RAM**: read from the disassembly *and* confirmed by reading the live memory it writes
- **code**: read from the disassembly only, never exercised
- **data**: read out of the settings block itself
- **descriptor**: confirmed by the USB descriptors the device sends
- **guess**: an informed guess, named as such

Labels joined with `+` name every source a row stands on. "Purpose: guess" means the code shows what
the value does, and what it is for is guessed.

| idx | meaning | factory value | evidence |
|---|---|---|---|
| 0 | magic word; the boot code checks only index 255, and no code was found that reads this one | `0x12345678` | data |
| 1 | no code found that reads it | 1 | code |
| 5-16 | firmware version text, build date, build time, build id | `1.0.1_251016_B1`, `Nov  6 2025`, `09:47:10` | data |
| 21 | start of the audio parameter block, holds the tag `1***` | `0x2A2A2A31` | code |
| 24 | **DSP switch**, bit 0: gates the EQ, the limiter, the fixed gain and the whole microphone chain | 1 | code+RAM |
| 25 | microphone digital gain, Q13 (8192 = 0 dB), ramped | 18339 = +7.0 dB | code+RAM |
| 26 | playback fixed digital gain, one 16-bit Q13 value per channel (max 65535 = +18 dB). While the low half is below 4001 (about -6.2 dB), the second distortion-compensation set, 197-200, applies | 7556 = -0.7 dB each | code+RAM |
| 27-29 | **level detector**, changes no samples: above -9 dBFS it switches an analogue register to another mode, back after the level stayed under -12 dBFS for 2 s. Probably the headphone amp's power mode | on | code+RAM; purpose: guess |
| 37-39 | microphone noise gate: thresholds, gate level, opening and closing times | off | code+RAM |
| 44-46 | playback limiter: threshold -3 dB, soft-knee bit, gain and detector times. Note the time fields are *recovery* then *drop*, the reverse of the naming in other KT register notes | off | code+RAM |
| 49-50 | microphone downward expander: threshold, ratio, detector and gain times | off | code+RAM |
| 51, 52 | no code found that reads them. **Index 52 is not an EQ switch**, despite sitting right in front of the bands | 0 | code; 52 tried (written five times, nothing audible) |
| **53-82** | **playback EQ, 15 bands**, two words each; see [PROTOCOL.md](PROTOCOL.md) | all off, -6.0 dB, Q 0.707 | measured (band 11 at 4 kHz only; the rest by layout) |
| **83-92** | **microphone EQ, 5 bands**, same layout | all off | code |
| 153 | jack and headset detection setup; with bit 0 clear, bits 21-23 force an earphone type instead | `0x000182A7` (automatic) | code |
| 156-162 | USB manufacturer string | `KTMicro` | data |
| 163-170 | USB product string | `UGREEN CM991 USB Audio` | data |
| 171-178 | USB serial string, replaced at boot by a separate flash block when one is programmed (that is what commands `0xF1`-`0xF9` write) | `2025-10-28-v1.0.5` | code |
| 179-181 | pointers to those three strings, rewritten at every boot | addresses | code+RAM |
| 182, 183 low | string buffer sizes | 8, 23, 32 | code; purpose: guess |
| 183 high, 184 low | USB vendor and product id, patched into the device descriptor | `0x2B89` / `0x7565` | code |
| 184 high | sample rates the microphone stream offers (bit 7 = 44.1, 8 = 48, 9 = 96, 10 = 192 kHz) | 44.1 and 48 kHz | code+descriptor |
| 185 | low half: sample rates the playback stream offers; byte 2: maximum USB power in mA; byte 3 bits 0-2: the current jack state, rewritten on every detection; bits 29-30 pick the microphone format (2 = stereo) | `0x20640380` | code+descriptor |
| 186 | bits 0-1 are read by the USB streaming-state code; no code found that reads the rest | 1 | code |
| 190 | 4-bit register field, probably the microphone preamp gain step | 3 | guess |
| 191, 192 | 4-bit register fields, probably the analogue output gain step per channel | 14, 14 | guess |
| 193-196 | harmonic-distortion compensation, set 1: `y = x + a x² + b x³` per channel | tiny values | code+RAM; purpose: guess |
| 197-200 | the same, set 2, used while the low half of index 26 is below 4001 (about -6.2 dB) | | code; purpose: guess |
| 201, 202 | crosstalk cancellation per set: `L += R × k`, `R += L × k`. The firmware rewrites both to about -96 dB on every jack detection, so a write here lasts until the next one | -15 (≈ -72.8 dB) | code+RAM |
| 255 | end marker, the word the boot code checks | `0x12345678` | code |

Every index not listed reads 0 on my device, and I found no code that reads it. "No code found" is
weaker than "no code": the firmware passes table addresses around as arguments in a few places, and
a word read that way does not show up in a search for direct accesses.

## Pitfalls

- **Index 52 looks like an EQ switch and is not.** The switch that counts is the DSP switch, index
  24, and each band has its own bit 31. My first writes changed nothing audible for exactly this
  reason.
- **An ack of 3 marks the index range (21-148 and 190-202), not an effect.** Index 52 acks 3 and does
  nothing.
- **Neither the read nor the write command checks the index.** The write stores the word before it
  looks at anything, so an index above 255 writes past the table.
- **Indices 190-192 are ORed into their register fields unmasked**, so only values 0-15 make sense.
- **Time fields are not consistently "attack then release".** Each module assigns them by gain
  direction. Low half first, then high half: index 38 holds the closing and the opening time, index
  39 the wait before opening and the wait before closing, index 50 the gain drop and the gain
  recovery.
- **Indices 201/202 do not stay written.** The firmware rewrites them whenever it detects the jack.
