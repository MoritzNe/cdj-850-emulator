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

The emulator draws the panel's 5x7 cells as the deck does (decoded from the
indicator pages in the packer's order), so the page looks there as on the
glass.

## Frequency bands (HBND)

`scripts/media/band_export.py <stick>` adds an `HBND` tag to every
`ANLZ0000.DAT` on a rekordbox stick. It decodes the audio the `.DAT` names
(PPTH) with ffmpeg and, for each 16th note of rekordbox's own beat grid
(PQTZ), stores the level of the low end (20-200 Hz: kick and bass) and of the
high end (200 Hz-16 kHz), 0..7 each in 3 dB steps below that half's own 98th
percentile in the track (`SPLIT_HZ` sets the split). Layout, big-endian
(version 2):

| offset | field |
| --- | --- |
| 0 | `HBND`, header length 24, tag length |
| 12 | version 2, 4 steps a beat, 2 bands, 0 |
| 16 | beats n, 0 |
| 24 | n × u32 beat start (ms), n × u8 beat in bar, 4n × u8 low-end level, 4n × u8 high-end level, padding to 4 |

The beat starts are rekordbox's grid unless it drifts against the kick. An
estimated grid (a stick made without rekordbox, or an analysis a fraction of
a BPM off) puts the kick half a 16th into the next column within a few
minutes. When the grid has one steady tempo, the exporter fits tempo (the
grid's +-3 %) and phase to the low-end onsets (below 200 Hz: energy in 2 ms
steps smoothed over 20 ms, rises on a log scale) and stores the fitted beats,
numbered in bars from the grid's first downbeat, if they line the onsets up
at least 1.5 times better (onsets within 10 ms count, for grid and fit
alike) and the track has a clear pulse. A grid with tempo changes, or a track
without a clear kick, keeps the grid; `--keep-grid` always does. rekordbox's
PQTZ is not changed, so the deck's BPM and quantize still follow rekordbox.
On the two demo tracks the kick sits 2-5 ms from the stored beats over the
whole track, against up to 53 ms on the estimated grid.

The tag goes last and the PMAI file length is updated; players skip tags they
do not know. A new rekordbox export rewrites the `.DAT`s, so run it again
after exporting; `--remove` takes the tags out.

With an HBND, INFO page 2 shows it instead of the PWAV graph: one cell per
beat (2 behind, the current beat, 10 ahead), dot columns 0..3 the beat's
16th notes. The top row is a bar of the high end, the bottom row a bar of
the low end, 0..7 dots each. The current 16th blinks, and column 4
ticks at the top and foot on the last beat of a bar.

The mod reads the tag when the grid opens the `.DAT` (about 13 bytes a beat,
4.8 KB for 6 minutes at 128 BPM) into 64 KB at 0x0DF60000, in the reserved
loader region past the payload. It walks the tags itself: the stock search
(0x0C000F58) only finds the eight names in its table at 0x0C1397E4. The
position comes from the play frame (1/75 s) against the beat starts, so a
tempo change in the grid is followed.

## Tests

`tests/test_cdj350_loudness.py`: pool words stock and read once, boot gating,
the ANLZ tag table and bar fill table the payload relies on, no FPU code,
composition with every other CDJ-350 mod, and a live emulator run (needs
`extract/teststick.img` or `extract/usbmedia3.img` with rekordbox analysis)
that checks the page graph moves with the playhead and the UTILITY switches.
`tests/test_band_export.py` builds a `.DAT` and a kick-and-hat track and
checks the HBND layout, the low and high levels, re-runs, `--remove`, and
that a grid 1 BPM off is replaced by beats on the kick (and kept with
`--keep-grid`).
`tests/test_cdj350_display.py` checks the cell decoding and drawing.

## Open

- Bands on a real deck: readability of the band dots from playing distance,
  load time with the larger read on a big stick.
- The band thresholds are first guesses, tuned on two demo tracks.
