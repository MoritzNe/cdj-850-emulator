# CDJ-350 loudness mod

Shows where a USB track is loud and where it is quiet, from the rekordbox
waveform previews on the stick. CDJ-350 MAIN 1.14 only. **Untested on a real
deck**: verified in the emulator only.

## What it shows

**B: position bar as a loudness map (always on).** The 30-segment
playing-address bar covers the whole track, one segment per 1/30. A segment
is lit where its slice is louder than the track's middle level and dark where
it is quieter, so breakdowns show as gaps. The segment under the playhead
blinks. The time digits still show the position.

**C: INFO page 2 as a look-ahead graph (detail).** Both rows of the dot
matrix form one 13-column bar graph, 14 pixel rows high: 2 columns behind the
playhead, the playhead column (blinks) and 10 ahead. One column is one
rekordbox PWAV column, 1/400 of the track. This page replaces the stock beat
display (phase meter) while the mod's page is switched on.

**UTILITY:** `LOUD BAR ON/OFF` and `LOUD PAGE ON/OFF` switch B and C
separately.

Without a waveform for the loaded track (CD, a track not analysed in
rekordbox) the display is stock.

## How it works

| Patch | Pool word | Stock target | What it does |
|---|---|---|---|
| `loudness_anlz` | 0x0C00262C | anlz_open 0x0C000EEC | after MAIN opens `ANLZxxxx.DAT` for the beat grid, finds PWAV (400 × 5 bit) and PWV2 (100 × 4 bit) with the stock tag finder, reads them (520 bytes), seeks back to 0 |
| `loudness_display` | 0x0C0654F4 | indicator packer 0x0C069058 | before each pack (~every 20 ms) rewrites the bar staging bytes 0x0C9B8188..8B (keeping the two non-segment bits) and, on page 2, the text slot rows |
| `loudness_meter` | 0x0C05FCB4 | phase meter writer 0x0C0675CC | skipped while the graph owns INFO page 2 (see below) |
| `loudness_utility_*` | shared `c350_ui` list | — | the two UTILITY items |

Both pool words are in the boot-critical closure, so they are listed in
`GATED_BOOT_POOLS` in `mods/players/cdj350.py`. The level threshold for B is
the median of the track's PWAV heights. Integer-only code, no FPU.

**The real panel draws no text.** MAIN renders text columns 2..14 of both
rows into 5x7 bitmap cells itself (loop 0x0C068B82, font 0x0C13EB3A; row 1
cells at 0x0C9B89F4, row 2 at 0x0C9B8A48, 6 bytes each, bit (6-r)*5+c of the
first 5 bytes little endian is pixel row r, column c; cell 0 holds the page
icon), only when stock redraws the rows, and the packer sends the cells. The
second flashed build wrote the graph only into the text rows: the emulator,
which draws the rows, showed it; the deck kept the last stock render (title,
blank). `ld_draw_page` now writes the bars into the cells every pass, right
before the packer, and keeps the text rows for the emulator. The live test
decodes the captured panel frames and requires bar cells under the graph.

**The stock beat display is not text either.** On page 2 MAIN leaves the two text
rows as they were (the title) and sets the meter flag 0x0C9B8ABF; the writer
0x0C0675CC then puts glyphs from the table at 0x0C140368 into the spare bytes
of the other panel pages, and the panel draws them over the rows. The first
build wrote the graph into the rows only: correct in the emulator, which draws
just the rows, but covered by the 4-beat meter on a real deck (seen on the
first flashed deck, 2026-12-08). `loudness_meter` skips that writer while the
graph owns page 2, so the panel pages carry what pages 0 and 1 carry (plus
the stock page-2 indicator pattern, all zero) and the panel shows the rows.
The live test records the panel frames and fails if a meter glyph appears
under the graph.

The emulator's VFD renderer had no glyphs for `=`, `#` and `|`; they were
added as standard 5×7 shapes. They are plain ASCII, so the real panel font
should have them, but that is unobserved on a real deck.

## Tests

`tests/test_cdj350_loudness.py`: pool words stock and read once, boot gating,
the ANLZ tag table and bar fill table the payload relies on, no FPU code,
composition with every other CDJ-350 mod, and a live emulator run (needs
`extract/teststick.img` or `extract/usbmedia3.img` with rekordbox analysis)
that checks the page graph moves with the playhead and the UTILITY switches.

## Open before flashing a deck

- Real hardware: load time, no audio dropout from the extra 520-byte read.
- Real panel font for `=` and `#`.
- Whether the updater accepts an update of the same version (1.14).
