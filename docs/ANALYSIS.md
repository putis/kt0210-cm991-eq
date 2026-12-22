# Reading the firmware yourself

The notes in this repository were written by dumping a CM991 and reading what came out. The tools in
`analysis/` are the ones that were used, cleaned up. They answer questions about **your** dump, on
**your** machine; none of them touches a device, and none of them needs the internet.

They read firmware; they do not produce firmware source code and they do not rebuild a firmware
image.

## The order things usually happen in

```sh
sudo tools/kt0210.py dump 0x80000 0x7900 flash.bin     # about half a minute
sudo tools/kt0210.py dump 0x0     0x20000 rom.bin      # about two minutes

analysis/verify_claims.py --flash flash.bin --rom rom.bin    # do the main claims hold on your DAC?
analysis/show_settings.py --flash flash.bin                  # what is in your settings block?
analysis/compare_rom_flash.py rom.bin flash.bin              # what does your firmware take over?
analysis/disassemble.py flash.bin 0x84CC4 0x84D90            # read the command hook
analysis/find_refs.py --table flash.bin rom.bin              # who touches which setting?
```

`disassemble.py` and `find_refs.py --table` need `nds32le-elf-objdump` (GNU binutils built for
NDS32); without it they stop with a message. The other tools run without it.

The tools tell the two dumps apart by their contents. A dump of only a part has nothing to go by, so put
`flash` or `rom` in its file name; it is then read as if it started at `0x80000` or `0x0`, and a note
says so.

## The tools, one by one

### `verify_claims.py`: check the main claims against your dump

Checks the main claims of this repository and prints PASS, FAIL or SKIP. 33 checks pass on the
device these notes describe; 22 pass plus 2 skips without a disassembler installed. A FAIL means your
firmware differs from mine, which is worth an issue. Details in [VERIFY.md](VERIFY.md).

### `show_settings.py`: the settings block, annotated

Prints every non-zero word (`--all` for all 256) with its value, its text, its halves and what
[SETTINGS-MAP.md](SETTINGS-MAP.md) says it means, then the strings and the decoded EQ bands.

```sh
analysis/show_settings.py --flash flash.bin            # the factory block at 0x82000
analysis/show_settings.py --flash flash.bin --saved    # the copy command 0x32 wrote, if any
analysis/show_settings.py --flash flash.bin --bands    # only the EQ
analysis/show_settings.py --ram live.txt               # the live table, see below
```

The live table is the one the DAC is actually running, which is the interesting one after you have
changed something:

```sh
sudo tools/kt0210.py peek 0x4513C --words 256 > live.txt
analysis/show_settings.py --ram live.txt
```

### `decode_ram.py`: what the DSP is really running

The settings table is what you *send*. These are the structures the firmware builds from it and the
audio code reads. When a write is acked and reads back correctly but changes nothing, this is where
the answer is; that is how I found out that a band does nothing until bit 31 is set.

```sh
sudo tools/kt0210.py peek 0x42B70 --words 40 > eq.txt
analysis/decode_ram.py --eq eq.txt                     # the 15-band object: where its bands live

sudo tools/kt0210.py peek 0x4BB7C --words 8 > band.txt
analysis/decode_ram.py --band band.txt                 # one band: frequency, Q, gain, on or off

sudo tools/kt0210.py peek 0x4C244 --words 80 > modules.txt
analysis/decode_ram.py --modules modules.txt           # limiter, gate, expander, level detector, gains
```

The addresses belong to my firmware version. On another one they move; `--eq` prints the parameter
pointers of its object, which is how you find the next address to dump. For the 5-band microphone
object at `0x42AD8`, add `--band-count 5` (I have not tried that one).

### `disassemble.py`: read the code

A wrapper around the NDS32 build of GNU objdump that fixes one thing: that build prints the chip's
`ifcall`, `ifcall9` and `ifret` instructions as `*unknown*`, which makes handlers look as if they
stop in the middle. Those are decoded, with objdump's own text kept after a semicolon.

```sh
analysis/disassemble.py flash.bin 0x84CC4 0x84D90      # the command hook
analysis/disassemble.py rom.bin   0x1BFEC 0x1C090      # the report handler
analysis/disassemble.py rom.bin   0xCB10  0xCC00 --raw # exactly what objdump says
```

Good places to start are in [PROTOCOL.md](PROTOCOL.md) under "Where this lives".

### `find_refs.py`: who touches this?

```sh
analysis/find_refs.py --table flash.bin rom.bin            # every access to the settings table
analysis/find_refs.py --table --index 24 flash.bin rom.bin # just that one setting
analysis/find_refs.py --calls 0x3120 flash.bin rom.bin     # who calls this address
```

`--table` finds accesses through the global pointer and through constants. It cannot see a function
that is *handed* a table address (the USB descriptor builder reads several words that way), so "no
hit" is not proof that nothing reads an index.

`--calls` needs no disassembler and scans the bytes directly. Much of this firmware is reached
through pointer tables rather than direct calls, so "no caller found" is a normal answer; then look
for the address as a table entry instead.

### `compare_rom_flash.py`: what the firmware takes over from the chip

The chip's ROM carries a long list of function pointers; the flash image carries runs of that list,
with individual entries replaced. Those replacements are the firmware's own code. The two dumps can
be given in either order.

```sh
analysis/compare_rom_flash.py rom.bin flash.bin
```

On my device this prints `107 of 120 entries line up with the ROM, in 8 run(s). 9 replaced
function(s), and 2 differing entry/entries that are not code addresses.` The first replaced one is
`ROM 0x0D2B0 -> flash 0x855E8`. Entries that differ but are not code addresses are marked as data,
so they do not get counted as functions, and an entry between two runs is still checked.

## Limits

- **One device, one firmware version.** Every address here is from `1.0.1_251016_B1` on a CM991.
  Treat them as starting points on anything else.
- **The decoders trust their layout.** If the structure moved, `decode_ram.py` will happily print
  nonsense. Sanity-check a value you can predict (a band's frequency, say) before believing the rest.
- **A disassembler is not an oracle.** Several conclusions in these notes needed a live memory
  read-back, or a measurement, before they were worth anything. Where the docs label a claim `code`,
  it was read from the disassembly and never exercised.
