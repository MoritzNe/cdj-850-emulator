/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * loudness (CDJ-350 MAIN 1.14): where a USB track is loud and where it is
 * quiet, from the rekordbox waveform previews of its ANLZ .DAT (see
 * ../patch.py and docs/cdj350-loudness.md).
 *
 *   B  the 30-segment playing-address bar becomes a loudness map of the
 *      whole track: a segment is lit where its slice of the track is louder
 *      than the track's middle level, dark where it is quieter. The segment
 *      under the playhead blinks.
 *   C  INFO page 2 (stock: the phase meter) shows both rows as a 13-column
 *      bar graph of the next few seconds (14 pixel levels over the two rows
 *      of 5x7 cells): 2 columns behind the playhead, the playhead column
 *      (blinks) and 10 ahead, one rekordbox PWAV column each (1/400 of the
 *      track).
 *
 * Data. MAIN 1.14 opens the loaded track's ANLZxxxx.DAT for the beat grid
 * (beat_grid_ctx 0x0C9B8F34: +4 track, +8 open file) with anlz_open
 * (0x0C000EEC), then finds PQTZ with anlz_find_tag (0x0C000F58), which
 * starts reading tag headers at the current file position. The mod wraps
 * anlz_open: right after a successful open it finds PWAV (400 x 5-bit
 * heights) and PWV2 (100 x 4-bit heights) with the same stock routine, reads
 * them, and seeks back to 0, so the grid's own PQTZ search runs as stock.
 * 520 bytes per track load, from a file MAIN has just opened anyway.
 *
 * Display. The display task's loop (0x0C065390) runs every staging writer,
 * then the indicator packer (0x0C069058, through the word at 0x0C0654F4),
 * then waits about 20 ms. The mod sits in front of the packer: it rewrites
 * the bar's four staging bytes +0x18..+0x1B (keeping the two non-segment
 * bits) and, on page 2, the text slot's rows, then packs as stock.
 *
 * Bands. When the .DAT also carries an HBND tag (added by
 * scripts/media/band_export.py, not by rekordbox), page C shows it instead:
 * per 16th note of rekordbox's beat grid, the level of the low end (kick,
 * bass) and of the high end, 0..7 each. One cell per beat (2 behind, the
 * current beat, 10 ahead); dot columns 0..3 are its 16th notes, the top row
 * a bar of the high end, the bottom row a bar of the low end. Column 4 ticks
 * top and bottom on the last beat of a bar. The tag is
 * read with the same stock tag search into LD_BND, a buffer in the unused
 * part of the payload region.
 *
 * Without a waveform for the loaded track (CD, a track rekordbox did not
 * analyse, a different track than the one captured), everything is stock.
 *
 * Integer only (no FPU).
 */
#include "c350.h"
#include "c350_ui.h"

volatile u32 loudness_on = 1;
volatile u32 loudness_meter_skips;      /* evidence: stock meter passes skipped */

/* ---- firmware ---- */
#define LD_GRID_CTX         0x0C9B8F34u
#define LD_CTX_FILE(ctx)    C350_U32((ctx) + 8u)
#define LD_LOADED_TRACK     C350_U16(0x0C7E4D38)       /* the player's track (passed to the grid page-in) */
#define ld_anlz_open        C350_FN(0x0C000EEC, int, (u32 ctx, u32 track))
#define ld_anlz_find_tag    C350_FN(0x0C000F58, int, (u32 ctx, const char *tag))
#define ld_fread            C350_FN(0x0C0F8A98, int, (void *dst, int size, int count, u32 file))
#define ld_fseek            C350_FN(0x0C0F8BD4, int, (u32 file, int offset, int whence))
#define ld_stock_pack       C350_FN(0x0C069058, void, (void))  /* indicator packer */
#define ld_stock_meter      C350_FN(0x0C0675CC, void, (void))  /* phase meter glyphs (INFO page 2) */

#define LD_BAR_TABLE        0x0C13F13Au                /* 31 x 4 bytes: fill patterns 0..30 */
#define LD_BAR              ((volatile u8 *)0x0C9B8188) /* staging +0x18..+0x1B */
#define LD_TEXT_SLOT        ((volatile u8 *)0x0C9B85CC) /* 2 rows of 16 wire bytes */
#define LD_METER_PAGE       C350_U8(0x0C9B8ABF)        /* 1 while INFO page 2 (phase meter) shows */
#define LD_INFO_LAMP        (C350_U8(0x0C9B818C) & 0x80u)
#define LD_INFO_MODE        C350_U8(0x0CD48BE1)        /* 0: the INFO pages (as 0x0C060D7C tests) */
#define LD_INFO_PAGE        C350_U8(0x0CD48BE2)        /* 0 artist, 1 album, 2 phase meter */

#define LD_SEGS             30u
#define LD_COLS             13u                        /* cells of a row on the glass */
#define LD_COL0             2u                         /* text column of cell 0 (stock renders columns 2..14) */
#define LD_BEHIND           2u                         /* page C columns before the playhead */
/* The real panel shows no text: MAIN renders text columns 2..14 of both rows
 * into 5x7 bitmaps (loop 0x0C068B82, font 0x0C13EB3A), one 6-byte cell per
 * character, row 1 at 0x0C9B89F4 and row 2 at 0x0C9B8A48, and only when
 * stock redraws the rows (page change, BPM, pitch). The packer 0x0C069058
 * sends the cells. Bit (6 - r) * 5 + c of a cell's first 5 bytes (little
 * endian) is pixel row r (0 top), column c. Cell 0 holds the page icon. */
#define LD_CELLS_ROW1       ((volatile u8 *)0x0C9B89F4)
#define LD_CELLS_ROW2       ((volatile u8 *)0x0C9B8A48)

/* HBND body (band_export.py, version 2): n u32 beat starts (ms), n u8 beat
 * in bar, 4n u8 low-end levels, 4n u8 high-end levels (0..7). In the reserved region past the payload
 * (c850loader REGION 0x0DE00000..0x0DF70000; the payload is far below). */
#define LD_BND              0x0DF60000u
#define LD_BND_SIZE         0xFFF0u
#define LD_BND_MAX_BEATS    5000u                      /* 13 bytes a beat: fits LD_BND_SIZE */
#define LD_BND_STEPS        4u
#define LD_BND_VERSION      2u
#define LD_BND_BANDS        2u                         /* low end, high end */
#define LD_BND_BEAT_MS(i)   (((const volatile u32 *)LD_BND)[i])
#define LD_BND_BAR(i)       (((const volatile u8 *)LD_BND)[4u * ld_bnd_beats + (i)])
#define LD_BND_LOW(i)       (((const volatile u8 *)LD_BND)[5u * ld_bnd_beats + (i)])
#define LD_BND_HIGH(i)      (((const volatile u8 *)LD_BND)[9u * ld_bnd_beats + (i)])

/* ---- settings ---- */
/* Settings record +0x17 bit 0x02 was DRIFT FIX of builds before block loops,
 * ignored since (c350_ui.h); it is reused as "LOUD BAR off". LOUD PAGE is in
 * RAM only (on at every power-on). */
#define LD_FLAG_BAR_OFF     0x02u
static u32 ld_page_off;

/* ---- captured data ---- */
static u8 ld_pwav[400];
static u8 ld_pwv2[100];
static u32 ld_track;                    /* track the data belongs to; 0 = none */
static u32 ld_have;                     /* bit 0 PWV2, bit 1 PWAV, bit 2 HBND */
static u32 ld_bnd_beats;                /* beats in LD_BND */
static u32 ld_bar_lit;                  /* word-space bits of the lit segments */
static u32 ld_seg_mask[LD_SEGS];        /* word-space bit of each segment, left to right */
static u32 ld_all_segs;
static u32 ld_wav_max;                  /* loudest PWAV column, 1..31 */
static u32 ld_tick;

volatile u32 loudness_captures;         /* evidence: waveforms read */
volatile u32 loudness_misses;           /* evidence: opens without a usable waveform */
volatile u32 loudness_bar_draws;        /* evidence: bars written */
volatile u32 loudness_page_draws;       /* evidence: page rows written */
volatile u32 loudness_last_open;        /* evidence: track of the last open */
volatile u8 loudness_levels[LD_SEGS];   /* evidence: the 30 slice levels (0..15) */
volatile u32 loudness_band_beats;       /* evidence: beats of the last HBND read */

static u32 be32(const u8 *p)
{
    return (u32)p[0] << 24 | (u32)p[1] << 16 | (u32)p[2] << 8 | p[3];
}

/* The stock fill table holds the bytes for staging +0x1B, +0x1A, +0x19 and
 * +0x18 of n lit segments; as a word (staging +0x18 the high byte) each step
 * adds one bit, the next segment to the right. */
static u32 ld_table_word(u32 n)
{
    const volatile u8 *e = (const volatile u8 *)(LD_BAR_TABLE + n * 4u);

    return (u32)e[3] << 24 | (u32)e[2] << 16 | (u32)e[1] << 8 | e[0];
}

static void ld_segments(void)
{
    u32 s;

    if (ld_all_segs)
        return;
    for (s = 0; s < LD_SEGS; s++)
        ld_seg_mask[s] = ld_table_word(s + 1u) ^ ld_table_word(s);
    ld_all_segs = ld_table_word(LD_SEGS);
}

/* Reads `count` bytes of a tag's body: the stock tag search leaves the file
 * after the 12-byte common header; PWAV and PWV2 have 8 more header bytes,
 * the first of them the body length. */
static int ld_read_tag(u32 file, const char *tag, u8 *dst, u32 count)
{
    u8 head[8];

    if (ld_anlz_find_tag(LD_GRID_CTX, tag) != 1)
        return 0;
    if (ld_fread(head, 1, 8, file) != 8 || be32(head) != count)
        return 0;
    return ld_fread(dst, 1, (int)count, file) == (int)count;
}

/* The 30 bar slices from PWV2 (100 columns, 4 bits), else PWAV (400, 5 bits
 * scaled to 4): each slice's mean, lit when above the middle of the track's
 * quietest and loudest slice. */
static void ld_make_bar(void)
{
    u32 s, c, lo = 255u, hi = 0u, mid, n, cols, sum, h;

    ld_segments();
    for (s = 0; s < LD_SEGS; s++) {
        cols = (ld_have & 1u) ? 100u : 400u;
        c = s * cols / LD_SEGS;
        n = (s + 1u) * cols / LD_SEGS;
        for (sum = 0, h = c; h < n; h++)
            sum += (ld_have & 1u) ? (ld_pwv2[h] & 0x0Fu) : ((ld_pwav[h] & 0x1Fu) >> 1);
        loudness_levels[s] = (u8)(n > c ? sum / (n - c) : 0u);
        if (loudness_levels[s] < lo)
            lo = loudness_levels[s];
        if (loudness_levels[s] > hi)
            hi = loudness_levels[s];
    }
    mid = (lo + hi + 1u) / 2u;
    ld_bar_lit = 0;
    for (s = 0; s < LD_SEGS; s++)
        if (hi == lo || loudness_levels[s] >= mid)
            ld_bar_lit |= ld_seg_mask[s];
    ld_wav_max = 1u;
    if (ld_have & 2u)
        for (h = 0; h < 400u; h++)
            if ((ld_pwav[h] & 0x1Fu) > ld_wav_max)
                ld_wav_max = ld_pwav[h] & 0x1Fu;
}

/* Leaves the file after the 12-byte common header of tag `name`. The stock
 * search (0x0C000F58) knows only the eight names at 0x0C1397E4 (PMAI ..
 * PCPT): for any other it compares against a stack word it never set. So
 * this walks the tags itself, as the stock one does: the PMAI header length,
 * then each tag's length (seek from the current position, whence 1). */
static int ld_find_own_tag(u32 file, const char *name)
{
    u8 head[12];
    u32 i, len;

    if (ld_fseek(file, 0, 0) != 0 || ld_fread(head, 1, 12, file) != 12 ||
        head[0] != 'P' || head[1] != 'M' || head[2] != 'A' || head[3] != 'I')
        return 0;
    len = be32(head + 4);
    if (len < 12u || ld_fseek(file, (int)(len - 12u), 1) != 0)
        return 0;
    for (i = 0; i < 32u; i++) {
        if (ld_fread(head, 1, 12, file) != 12)
            return 0;
        if (head[0] == (u8)name[0] && head[1] == (u8)name[1] &&
            head[2] == (u8)name[2] && head[3] == (u8)name[3])
            return 1;
        len = be32(head + 8);
        if (len < 12u || ld_fseek(file, (int)(len - 12u), 1) != 0)
            return 0;
    }
    return 0;
}

/* The HBND tag: 12 more header bytes (version, steps a beat, bands, 0, beats,
 * 0), then the body into LD_BND. */
static int ld_read_bands(u32 file)
{
    u8 head[12];
    u32 n, len;

    ld_bnd_beats = 0;
    if (!ld_find_own_tag(file, "HBND"))
        return 0;
    if (ld_fread(head, 1, 12, file) != 12 || head[0] != LD_BND_VERSION ||
        head[1] != LD_BND_STEPS || head[2] != LD_BND_BANDS)
        return 0;
    n = be32(head + 4);
    if (n < 2u || n > LD_BND_MAX_BEATS)
        return 0;
    len = (n * 13u + 3u) & ~3u;
    if (ld_fread((void *)LD_BND, 1, (int)len, file) != (int)len)
        return 0;
    ld_bnd_beats = n;
    loudness_band_beats = n;
    return 1;
}

static void ld_capture(u32 track)
{
    u32 file = LD_CTX_FILE(LD_GRID_CTX), got = 0;

    ld_have = 0;
    ld_track = 0;
    loudness_last_open = track;
    if (file == 0)
        return;
    if (ld_read_tag(file, "PWAV", ld_pwav, 400u))
        got |= 2u;
    ld_fseek(file, 0, 0);
    if (ld_read_tag(file, "PWV2", ld_pwv2, 100u))
        got |= 1u;
    ld_fseek(file, 0, 0);
    if (got && ld_read_bands(file))
        got |= 4u;
    ld_fseek(file, 0, 0);       /* the grid's PQTZ search starts at the file's start */
    if (got == 0) {
        loudness_misses++;
        return;
    }
    ld_have = got;
    ld_make_bar();
    ld_track = track;
    loudness_captures++;
}

/* Pool 0x0C00262C (read at 0x0C002450 in the grid page-in 0x0C0023FA):
 * anlz_open(ctx, track). Opens as stock, then reads the waveforms of the
 * player's own grid context. */
int loudness_anlz_open(u32 ctx, u32 track)
{
    int ok = ld_anlz_open(ctx, track);

    if (ok && loudness_on && ctx == LD_GRID_CTX)
        ld_capture(track);
    return ok;
}

/* The waveform of the track that plays now, or 0. */
static int ld_ready(void)
{
    return loudness_on && ld_track != 0u && ld_track == LD_LOADED_TRACK
           && C350_SOURCE_INDEX == 2u && C350_TRACK_LENGTH != 0u;
}

static u32 ld_position(u32 parts)
{
    u32 f = C350_PLAY_FRAME, len = C350_TRACK_LENGTH, p;

    if (f >= len)
        return parts - 1u;
    p = f * parts / len;        /* parts <= 400: exact below 10.7M frames (39 h) */
    return p < parts ? p : parts - 1u;
}

static int ld_blink_off(void)
{
    return (ld_tick >> 4) & 1u;     /* ~40 passes/s: about 1.2 blinks/s */
}

static void ld_draw_bar(void)
{
    u32 word, stock, seg;

    stock = (u32)LD_BAR[0] << 24 | (u32)LD_BAR[1] << 16 | (u32)LD_BAR[2] << 8 | LD_BAR[3];
    word = ld_bar_lit;
    seg = ld_seg_mask[ld_position(LD_SEGS)];
    if (ld_blink_off())
        word ^= seg;
    word = (stock & ~ld_all_segs) | (word & ld_all_segs);
    LD_BAR[0] = (u8)(word >> 24);
    LD_BAR[1] = (u8)(word >> 16);
    LD_BAR[2] = (u8)(word >> 8);
    LD_BAR[3] = (u8)word;
    loudness_bar_draws++;
}

/* One column of the page graph: 0..8 (0 silent, 8 the track's loudest),
 * drawn over two rows from " _-=#". */
static const char ld_steps[5] = { ' ', '_', '-', '=', '#' };

/* One cell: h of its 7 pixel rows lit from the bottom (0..7), full width. */
static void ld_cell(volatile u8 *cell, u32 h)
{
    u32 lo = h >= 7u ? 0xFFFFFFFFu : h ? (1u << (5u * h)) - 1u : 0u;

    cell[0] = (u8)lo;
    cell[1] = (u8)(lo >> 8);
    cell[2] = (u8)(lo >> 16);
    cell[3] = (u8)(lo >> 24);
    cell[4] = (u8)(h >= 7u ? 0x07u : 0u);
    cell[5] = 0;
}

/* A cell from a 35-bit dot pattern: bit (6 - r) * 5 + (4 - c) is dot row r
 * (0 top), column c (0 left); lo holds bits 0..31, hi bits 32..34. */
static void ld_cell_bits(volatile u8 *cell, u32 lo, u32 hi)
{
    cell[0] = (u8)lo;
    cell[1] = (u8)(lo >> 8);
    cell[2] = (u8)(lo >> 16);
    cell[3] = (u8)(lo >> 24);
    cell[4] = (u8)(hi & 0x07u);
    cell[5] = 0;
}

static void ld_dot(u32 *lo, u32 *hi, u32 row_from_bottom, u32 col)
{
    u32 bit = row_from_bottom * 5u + (4u - col);

    if (bit < 32u)
        *lo |= 1u << bit;
    else
        *hi |= 1u << (bit - 32u);
}

/* The beat under the playhead (-1 before the first) and its 16th (0..3). */
static int ld_bnd_now(u32 *step)
{
    u32 ms = C350_PLAY_FRAME * 40u / 3u, n = ld_bnd_beats, lo = 0, hi = n, len;
    int b;

    *step = 0;
    if (ms < LD_BND_BEAT_MS(0))
        return -1;
    while (hi - lo > 1u) {              /* last beat that starts at or before ms */
        u32 mid = (lo + hi) / 2u;

        if (LD_BND_BEAT_MS(mid) <= ms)
            lo = mid;
        else
            hi = mid;
    }
    b = (int)lo;
    len = lo + 1u < n ? LD_BND_BEAT_MS(lo + 1u) - LD_BND_BEAT_MS(lo)
                      : LD_BND_BEAT_MS(lo) - LD_BND_BEAT_MS(lo - 1u);
    if (len)
        *step = (ms - LD_BND_BEAT_MS(lo)) * LD_BND_STEPS / len;
    if (*step >= LD_BND_STEPS)
        *step = LD_BND_STEPS - 1u;
    return b;
}

/* The band page: cell k shows beat now - LD_BEHIND + k; per 16th note a bar
 * of the high end in the top row and of the low end in the bottom row. */
static void ld_draw_bands(void)
{
    volatile u8 *row2 = LD_TEXT_SLOT + 16;
    u32 step, k, c, j;
    int now = ld_bnd_now(&step);

    for (k = 0; k < LD_COLS; k++) {
        int beat = now - (int)LD_BEHIND + (int)k;
        u32 tlo = 0, thi = 0, blo = 0, bhi = 0, lmax = 0;

        if (beat >= 0 && (u32)beat < ld_bnd_beats) {
            for (c = 0; c < LD_BND_STEPS; c++) {
                u32 i = (u32)beat * LD_BND_STEPS + c;
                u32 low = LD_BND_LOW(i), high = LD_BND_HIGH(i);

                if (k == LD_BEHIND && c == step && ld_blink_off())
                    continue;
                if (low > 7u)
                    low = 7u;
                if (high > 7u)
                    high = 7u;
                for (j = 0; j < high; j++)
                    ld_dot(&tlo, &thi, j, c);
                for (j = 0; j < low; j++)
                    ld_dot(&blo, &bhi, j, c);
                if (low > lmax)
                    lmax = low;
            }
            if ((u32)beat + 1u < ld_bnd_beats && LD_BND_BAR((u32)beat + 1u) == 1u) {
                ld_dot(&tlo, &thi, 6u, 4u);     /* bar line: top of the top row */
                ld_dot(&blo, &bhi, 0u, 4u);     /* ... and foot of the bottom row */
            }
        }
        ld_cell_bits(LD_CELLS_ROW1 + 6u * k, tlo, thi);
        ld_cell_bits(LD_CELLS_ROW2 + 6u * k, blo, bhi);
        LD_TEXT_SLOT[LD_COL0 + k] = ' ';
        row2[LD_COL0 + k] = (u8)ld_steps[(lmax + 1u) / 2u];
    }
    loudness_page_draws++;
}

/* The page: one column per cell, 2 behind the playhead, the playhead (blinks)
 * and 10 ahead, one PWAV column each. On the glass a bar of 0..14 pixel rows
 * over both rows of cells (what the panel shows); in the text rows the same
 * graph from " _-=#" (what the emulator shows). */
static void ld_draw_page(void)
{
    volatile u8 *row1 = LD_TEXT_SLOT, *row2 = LD_TEXT_SLOT + 16;
    u32 at = ld_position(400u), k, col, lvl, bars;
    u8 top, bottom;

    if (ld_have & 4u) {
        ld_draw_bands();
        return;
    }
    for (k = 0; k < LD_COLS; k++) {
        col = at + k;
        if (col < LD_BEHIND || col - LD_BEHIND >= 400u) {
            lvl = 0;
            bars = 0;
        } else {
            u32 h = ld_pwav[col - LD_BEHIND] & 0x1Fu;

            lvl = (h * 8u + ld_wav_max / 2u) / ld_wav_max;
            bars = (h * 14u + ld_wav_max / 2u) / ld_wav_max;
            if (h && !bars)
                bars = 1;
        }
        if (k == LD_BEHIND && ld_blink_off())
            lvl = bars = 0;
        bottom = (u8)(lvl >= 4u ? '#' : ld_steps[lvl]);
        top = (u8)(lvl <= 4u ? ' ' : ld_steps[lvl - 4u]);
        row1[LD_COL0 + k] = top;
        row2[LD_COL0 + k] = bottom;
        ld_cell(LD_CELLS_ROW1 + 6u * k, bars > 7u ? bars - 7u : 0u);
        ld_cell(LD_CELLS_ROW2 + 6u * k, bars > 7u ? 7u : bars);
    }
    loudness_page_draws++;
}

/* INFO page 2 belongs to the graph: LOUD PAGE on, a PWAV for the loaded
 * track, the INFO view on page 2 (0x0CD48BE1 0, 0x0CD48BE2 2, as 0x0C060D7C
 * tests before it sets the meter flag). */
static int ld_page_claimed(void)
{
    return loudness_on && !ld_page_off && ld_ready() && (ld_have & 6u) &&
           LD_INFO_MODE == 0u && LD_INFO_PAGE == 2u;
}

/* ... and page 2 shows now: the meter flag (cleared when another screen,
 * such as UTILITY, takes the rows) and the INFO lamp in the staging. Not
 * tested for the meter writer: the page code runs it before it sets the
 * lamp, and the writer itself runs only while the flag is set. */
static int ld_page_shown(void)
{
    return ld_page_claimed() && LD_METER_PAGE == 1u && LD_INFO_LAMP;
}

/* Pool 0x0C05FCB4 (read at 0x0C05FC74): the phase meter writer 0x0C0675CC
 * (runs only while the meter flag 0x0C9B8ABF is 1). The stock meter is not
 * text: it puts its glyphs into the spare bytes of the other panel pages,
 * and the panel draws them over the two text rows (which keep the title),
 * so a graph written as text never shows on a real deck while it runs.
 * Skipped while the graph owns page 2: the panel pages stay as on pages 0
 * and 1 and the panel shows the rows. */
void loudness_meter(void)
{
    if (ld_page_claimed()) {
        loudness_meter_skips++;
        return;
    }
    ld_stock_meter();
}

/* Pool 0x0C0654F4 (read at 0x0C0653C0 in the display task's loop): the
 * loudness bar and page over the stock ones, then the stock packer. */
void loudness_display(void)
{
    ld_tick++;
    if (ld_ready()) {
        if (!c350_ui_flag(LD_FLAG_BAR_OFF))
            ld_draw_bar();
        if (ld_page_shown())
            ld_draw_page();
    }
    ld_stock_pack();
}

/* ---- UTILITY: LOUD BAR (saved) and LOUD PAGE (RAM) after the other mods ---- */
static const char *ld_bar_value(void)
{
    if (!loudness_on)
        return 0;
    return c350_ui_flag(LD_FLAG_BAR_OFF) ? "OFF" : "ON";
}

static void ld_bar_select(void)
{
    c350_ui_set_flag(LD_FLAG_BAR_OFF, !c350_ui_flag(LD_FLAG_BAR_OFF));
}

static const c350_ui_utility_item ld_bar_item = {
    40u, "LOUD BAR", ld_bar_value, ld_bar_select,
};
C350_UI_UTILITY_ITEM(ld_bar_item);

static const char *ld_page_value(void)
{
    if (!loudness_on)
        return 0;
    return ld_page_off ? "OFF" : "ON";
}

static void ld_page_select(void)
{
    ld_page_off = !ld_page_off;
}

static const c350_ui_utility_item ld_page_item = {
    41u, "LOUD PAGE", ld_page_value, ld_page_select,
};
C350_UI_UTILITY_ITEM(ld_page_item);
