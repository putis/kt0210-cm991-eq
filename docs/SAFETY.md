# Safety

The firmware of this DAC trusts most of what arrives on report `0x4B`. It does not check that a
settings index is inside the table, and it does not check that a memory address is mapped. (It does
check the values of an enabled EQ band, which it clamps to its own limits.) Almost everything here is
harmless and reversible by unplugging the device, but a few things are not, and this page is about
those.

## The short version

- **Unplugging is the undo button.** Anything written with `0x31` lives in RAM. Pull the DAC out,
  plug it back in, and the settings in flash are what comes back.
- **`0x32` (save) and `0x33` (factory reset) write flash.** Both are normal operations the firmware
  does to its own settings sector, both end with a chip reset that takes the DAC off the USB bus for
  about a second, and `0x33` always gets you back to the factory settings, because it only erases the
  saved copy. Do not pull the cable *while* one of them runs.
- **`tools/kt0210.py` cannot send anything else.** Five commands, one gate (`check_frame`),
  everything else refused before a byte leaves the program. It also refuses to write a dump into
  anything but an ordinary file: a dump written to `/dev/hidrawN` by mistake would reach the DAC as
  frames nobody checked. The other tools send nothing to the DAC: `measure_eq.py` only plays and
  records sound, and `analysis/` only reads files.

## What the tool deliberately cannot do

| not implemented | why |
|---|---|
| `0x88`, a raw 32-bit store to any address | it writes to RAM, to chip registers, to the stack. A wrong address crashes the running firmware or worse. It has no answer, so you cannot even tell what happened. |
| `0xF1`-`0xF9`, the serial-number block | three of them (`0xF5`, `0xF7`, `0xF9`) erase and program a flash sector and then reset the chip; the other six fill a RAM buffer for them. A half-written block changes what the DAC reports to the host at boot. |
| report `0x54` with its password | that is the way into the chip's own bootloader. I did not send it, so I cannot tell you how a DAC behaves afterwards or how to get it back. The password string sits in plain text in the ROM; leave it there. |
| writing indices outside 0-255 | the write handler stores before it checks, so index 300 writes past the table into whatever follows it in RAM. |
| reading outside the regions the chip maps | a read is a raw load in the firmware, so an unmapped address can hang the DAC. The tool allows the ROM, the RAM window and the flash window, and refuses everything else, including the gap at `0x20000`, which I never read. |
| sweeping unknown ops | an op number means something different on each KT firmware generation. `0x43` does nothing in this firmware (from the code), but the projects for other KT chips describe it as a handshake, as the command that clears the saved settings, or as one that stalls the USB pipe. |

Three more things the tool allows but makes you ask for twice, with `--force` on top of `--yes`:

- `write` to indices 0, 255 or anything from 149 up (the USB identity and the jack setup);
- `write` of a band word that selects filter type 5, 6 or 7, which the firmware does not have;
- any change to a device whose settings table does not look like the documented one.

One `--force` never lifts two of them: on a device with an unknown table, `write` still refuses those
indices and those filter types.

If you want any of that, you are past what I am willing to put a `--yes` flag on: read the protocol,
write your own frames, and accept the risk knowingly.

## What I actually did to my device

For the record, because "I tested it" should mean something specific:

- About 104,000 memory reads (`0x08`) and 2,100 settings reads (`0x21`) in the logs; every dumped word
  was read twice and compared.
- The tool ran on the DAC on 22 December. The reading commands (`info`, `read`, `eq`, `peek`, `dump`):
  no read went unanswered, and all 256 settings were the same before and after. `eq set`: it changed
  the gain of a band that was off and set it back; of the 256 settings only that one moved, and it
  returned to its old value. A later fix changed how memory reads begin, so `info`, `read`, `eq` and
  `peek` ran again: every byte matched my dumps. `eq on`, `eq off`, `dsp`, `write`, `save` and
  `factory-reset` ran only against the simulated DAC since their last changes.
- Settings writes (`0x31`) to EQ band words (indices 53-76), five to index 52 before I knew it does
  nothing, and the measurement runs; 37 of them are in the logs, the measurement runs' writes are
  not. Index 24 was never written.
- `0x32` twice, `0x33` once.
- 41 frames with `0x52`, the register read of other KT tools; this firmware never answered one.
- Never `0x88`, never `0xF1`-`0xF9`, never a register sweep. Report `0x54` was never sent; it was
  only requested twice, with GET_REPORT. Reports `0x01` and `0x4B` were requested that way too, about
  20 times together.
- The DAC left the bus by itself three times, once for each save and the reset, about a second each.
  It also dropped and came back once on its own two minutes after a write, with nothing being sent.
  And once, at 21:54 on the evening of the memory dumps, it dropped off while audio was streaming,
  failed to enumerate again (error -71) and stayed away until I replugged it at about 01:53. It was
  unplugged by hand several times; four more disconnects in the kernel log of 16 December are ones my
  notes do not explain. Wiggling the plug makes my DAC drop off the bus too, so a loose contact may be
  behind those. It still works, plays and records, and reads back the factory settings.

The one lasting trace: the flash sector at `0x81000` is erased now, where the factory image had it
filled with zeros. The boot code treats both the same.

## If something goes wrong

- **A change you cannot hear:** check the `eq` output. A band needs bit 31 (`--on`) *and* the DSP
  switch (index 24) on. The usual reason for no audible change is a band that is still off.
- **Too loud, or distorted after a boost:** I never traced where this signal path clips, and a band
  can boost by up to +24 dB (a pass filter with a high Q boosts too, around its corner). If a boost
  sounds broken, undo it (unplug, or set the band back) and use less gain. Lowering the fixed digital
  gain at index 26 should help too, but I have not tried it:
  `sudo tools/kt0210.py write 26 0x10001000 --yes` would set both channels to 4096 (Q13, -6 dB).
  Keep the low half at 4001 or above unless you want the other distortion-compensation set
  ([SETTINGS-MAP.md](SETTINGS-MAP.md), index 26).
- **The DAC sounds wrong after a save:** `sudo tools/kt0210.py factory-reset --yes`. That erases the
  saved copy, and the next boot uses the factory block.
- **The DAC does not answer any more:** unplug it, wait a few seconds, plug it back in. A hung
  firmware is gone after a power cycle; nothing in RAM survives.
- **It enumerates with a different USB id, or with none:** the chip has its own bootloader, and the
  USB id also sits in the settings table (indices 183/184), so a saved wrong value can do this too.
  Nothing in this repository sends the bootloader frame, and `write` guards those indices; but if you
  got there, I have nothing tested to offer you. The vendor's own flashing tools exist; I have not
  used them.

## No warranty

Unofficial, unaffiliated with UGREEN and KTMicro, and certainly not approved by either. The
MITNC-1.0 licence (MIT + NO CLAUDE) in plain words: if it breaks your DAC, that is your DAC and your
decision.
