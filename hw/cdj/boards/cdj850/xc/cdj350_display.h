/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef CDJ350_DISPLAY_H
#define CDJ350_DISPLAY_H

#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "panel_wire.h"

#define CDJ350_CELLS 13
#define CDJ350_CELL_BYTES 5

typedef struct Cdj350Display {
    char rows[2][17];
    uint8_t segments[6][6];
    /* The 5x7 dot cells the panel actually lights: MAIN renders the text
     * rows (and its icons) into them and the packer 0x0C069058 spreads them
     * over indicator pages 1..6. cells[row][cell] holds the 5 wire bytes,
     * dot (r, c) from the top left is bit (6 - r) * 5 + (4 - c). */
    uint8_t cells[2][CDJ350_CELLS][CDJ350_CELL_BYTES];
} Cdj350Display;

/* Wire offsets of the cells in an indicator page, in the packer's order:
 * row 1 cell 0, row 2 cell 0, row 1 cell 1, ... Pages 1 and 2 carry five
 * cells, pages 3..6 four; the rest of frame 2 is segment data. */
static inline unsigned cdj350_page_cells(unsigned page, unsigned *first)
{
    static const uint8_t count[6] = { 5, 5, 4, 4, 4, 4 };
    unsigned n = 0;

    for (unsigned p = 1; p < page; p++) {
        n += count[p - 1];
    }
    *first = n;
    return count[page - 1];
}

static inline const uint8_t *cdj350_cell_wire(const uint8_t tx[][PANEL_FRAME_LEN],
                                              unsigned i)
{
    /* Frame 1 bytes 1, 6, 11, then frame 2 bytes 1, 6. */
    return i < 3 ? &tx[0][1 + i * 5] : &tx[1][1 + (i - 3) * 5];
}

/* Return the indicator page number, or zero for a non-indicator pair. */
static inline unsigned cdj350_display_page(const uint8_t tx[][PANEL_FRAME_LEN])
{
    unsigned first = tx[0][0];

    if ((first & 0x0f) == 1 && first >= 0x11 && first <= 0x61 &&
        tx[1][0] == first + 1 && !tx[1][13] && !tx[1][14] && !tx[1][15]) {
        return first >> 4;
    }
    return 0;
}

static inline bool cdj350_indicator_valid(const uint8_t tx[][PANEL_FRAME_LEN])
{
    uint8_t sum = 0;

    /* MAIN sums slot bytes 0..27 modulo 256 and stores it in byte 28. */
    for (unsigned i = 0; i < PANEL_FRAME_LEN; i++) {
        sum += tx[0][i];
    }
    for (unsigned i = 0; i < 12; i++) {
        sum += tx[1][i];
    }
    return sum == tx[1][12];
}

static inline bool cdj350_display_feed(Cdj350Display *s,
                                      const uint8_t tx[][PANEL_FRAME_LEN])
{
    unsigned page = cdj350_display_page(tx);
    char rows[2][17] = { 0 };

    if (page) {
        /* The decoded segment groups are in frame 2 bytes 6..11. */
        uint8_t *segments = s->segments[page - 1];
        const uint8_t *payload = &tx[1][6];

        unsigned first, count = cdj350_page_cells(page, &first);
        bool changed = false;

        if (!cdj350_indicator_valid(tx)) {
            return false;
        }
        for (unsigned i = 0; i < count; i++) {
            unsigned n = first + i;
            uint8_t *cell = s->cells[n & 1][n >> 1];
            const uint8_t *wire = cdj350_cell_wire(tx, i);

            if (memcmp(cell, wire, CDJ350_CELL_BYTES)) {
                memcpy(cell, wire, CDJ350_CELL_BYTES);
                changed = true;
            }
        }
        /* Pages 1 and 2 use bytes 6..10 for a cell; byte 11 is segments. */
        if (memcmp(segments, payload, sizeof(s->segments[0]))) {
            memcpy(segments, payload, sizeof(s->segments[0]));
            changed = true;
        }
        return changed;
    }

    for (unsigned row = 0; row < 2; row++) {
        for (unsigned col = 0; col < PANEL_FRAME_LEN; col++) {
            uint8_t c = tx[row][col];

            if (c == 0 || c == 0x0a) {
                rows[row][col] = ' ';
            } else if (c == 0x81 || c == 0x82) {
                rows[row][col] = c == 0x81 ? '>' : '<';
            } else if (c >= 0x20 && c < 0x7f) {
                rows[row][col] = c;
            } else {
                /* Out-of-step transactions can contain half an indicator. */
                return false;
            }
        }
    }
    if (!memcmp(s->rows, rows, sizeof(rows))) {
        return false;
    }
    memcpy(s->rows, rows, sizeof(rows));
    return true;
}

#endif
