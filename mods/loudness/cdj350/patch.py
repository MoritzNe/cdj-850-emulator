# SPDX-License-Identifier: GPL-2.0-or-later
"""loudness on the CDJ-350 MAIN 1.14: where the loaded USB track is loud and
where it is quiet, from its rekordbox waveform previews (PWAV, PWV2).

Code is C in payload/loudness.c (shared SDRAM payload); the patches are pool-
word redirects, no cave bytes. docs/cdj350-loudness.md.

* loudness_anlz: pool 0x0C00262C (anlz_open 0x0C000EEC), read only at
  0x0C002450 in the beat grid's page-in 0x0C0023FA: opens as stock, then
  reads PWAV and PWV2 of beat_grid_ctx's file with the stock tag search
  (0x0C000F58) and seeks it back to 0 for the grid's own PQTZ search.
* loudness_display: pool 0x0C0654F4 (the indicator packer 0x0C069058), read
  only at 0x0C0653C0 in the display task's loop, after every staging writer
  of the pass (the USB play view writes the bar at 0x0C06007A/0x0C0600AE,
  other views at 0x0C069F78) and before the ~20 ms wait: rewrites the bar
  (staging 0x0C9B8188..0x0C9B818B) as the loudness map and, on INFO page 2,
  the text slot (0x0C9B85CC) as the look-ahead graph; then the packer.
* loudness_meter: pool 0x0C05FCB4 (the phase meter writer 0x0C0675CC), read
  only at 0x0C05FC74: the meter is glyphs in the spare bytes of the other
  panel pages, drawn by the panel over the text rows; skipped while the graph
  owns INFO page 2, so the panel shows the rows.
* loudness_utility_scroll / _select / _draw: the shared UTILITY list of
  payload/common/c350_ui.c (as quant_loops and browse): items LOUD BAR
  (ON/OFF, saved in the settings record +0x17 bit 0x02) and LOUD PAGE
  (ON/OFF, RAM).
"""
from sigpatch import Anchor, PoolRedirect

ANLZ_OPEN = 0x0C000EEC
INDICATOR_PACK = 0x0C069058

PAYLOAD_COMMON = ('c350_ui',)


def _redirect(what, sig, index, old, routine):
    return PoolRedirect(what=what, target='main', fw_versions=('1.14',),
                        anchor=Anchor(sig=sig, index=index, literal=True),
                        old=old, routine='payload:' + routine)


MODS = {
    # 0x0C002450: mov.l @(0x0C00262C),r2; jsr @r2; mov r14,r4; tst r0,r0; bt; mov.l @(PQTZ),r5
    'loudness_anlz': _redirect(
        'loudness: read the track\'s rekordbox waveform previews when its ANLZ file opens',
        [0xD276, 0x420B, 0x64E3, 0x2008, 0x8951, 0xD575], 0,
        ANLZ_OPEN, 'loudness_anlz_open'),
    # 0x0C0653BC: bsr; nop; mov.l @(0x0C0654F4),r3; jsr/n @r3; mov #0,r2; mov #20,r4; jsr @r14 (display task loop)
    'loudness_display': _redirect(
        'loudness: playing-address bar as a loudness map, INFO page 2 as a look-ahead graph',
        [0xBFA2, 0x0009, 0xD34C, 0x434B, 0xE200, 0xE414, 0x4E0B], 2,
        INDICATOR_PACK, 'loudness_display'),
    # 0x0C05FC70: bsr 0x0C05F4A0; add #1,r4; mov.l @(0x0C05FCB4),r3; jsr/n @r3; mov.l @(0x0C05FCB8),r3; jsr/n @r3; mov.l @(page mode),r7
    'loudness_meter': _redirect(
        'loudness: no stock phase meter glyphs while the graph shows on INFO page 2',
        [0xBC16, 0x7401, 0xD30F, 0x434B, 0xD30F, 0x434B, 0xD707], 2,
        0x0C0675CC, 'loudness_meter'),
    # 0x0C0C8EF6: mov.b @(0x18,r15),r4; mov.b @(0x1c,r15),r5; mov.l @(0x0C0C902C),r3; jsr/n @r3 (level 2 rotary)
    'loudness_utility_scroll': _redirect(
        'loudness: UTILITY list continues after Ver (shared c350_ui items)',
        [0x8802, 0x8B07, 0x34F1, 0x4018, 0x35F1, 0x401C, 0xD34B, 0x434B], 6,
        0x0C0D641A, 'c350_ui_utility_scroll'),
    # 0x0C0C9554: mov.l @(cursor),r6; movu.b @r6,r5; mov.l @(0x0C0C9670),r3; jsr @r3; mov #3,r4 (list push)
    'loudness_utility_select': _redirect(
        'loudness: LOUD BAR and LOUD PAGE ON/OFF in UTILITY (shared c350_ui items)',
        [0x8802, 0x8B07, 0xD645, 0x3561, 0x8000, 0xD345, 0x430B, 0xE403], 5,
        0x0C0D6374, 'c350_ui_utility_select'),
    # 0x0C0665E8: mov.l @(0x0C0666A4),r3; jmp @r3 (utility_display, level 2)
    'loudness_utility_draw': _redirect(
        'loudness: UTILITY rows of the mod items (shared c350_ui items)',
        [0xD230, 0x3021, 0x8000, 0x8802, 0x8B02, 0xD32E, 0x432B, 0x4F26], 5,
        0x0C063C88, 'c350_ui_utility_draw'),
}
