# SPDX-License-Identifier: GPL-2.0-or-later
"""browse on the CDJ-350 MAIN 1.14: played markers and TRACK sort.

* static: every redirect applies, alone and with quant_loops and info_order (the UTILITY words
  are shared), the browse pool words are outside the boot-critical closure, and the image passes
  the validator;
* the payload on the SH-2A interpreter: the 1 ms tick counts the loaded track's play time only
  while it plays, a title played more than 20 s gets a '*' in the reply, every USB request's
  cache key carries the order chosen now (word 7), the finish_results hook (r12 = results)
  reorders a track list's index by BPM or key keeping the stock order among equal values and
  leaves other lists and the DEFAULT order alone, UTILITY SORT cycles DEFAULT, BPM, KEY in the
  mod flags and reorders the open list in place (no database call), and only while the results
  still hold it.
Live (QEMU, by hand, docs/cdj350.md): UTILITY SORT BPM lists TRACK and a playlist by BPM, a SORT
change applies inside an open list; after 20 s of play the list shows "*BBB 128".
"""
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mods"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import patch_main  # noqa: E402
import payloadbuild  # noqa: E402
from sh2a import Memory, Sh2a  # noqa: E402
from test_cdj850_hot_cues import _stub  # noqa: E402

MAIN = ROOT / "extract" / "cdj350" / "c350_main_unpacked.bin"
BASE = 0x0C000000
BROWSE = ["browse_played", "browse_rows", "browse_mount", "browse_unmount",
          "browse_sort_cache", "browse_sort_results", "browse_utility_scroll",
          "browse_utility_select", "browse_utility_draw"]
OTHERS = ["quant_loops", "quant_loops_utility_scroll", "quant_loops_utility_select", "quant_loops_utility_draw",
          "info_order_page0", "info_order_page1", "info_order_scroll", "info_order_meta"]
POOLS = [0x0C0AE44C, 0x0C02CE98, 0x0C053D94, 0x0C0542E4, 0x0C04F478]
HOOK_SPAN = (0x0C0AFB5A, 0x0C0AFB66)                     # browse_sort_results, in finish_results
SETTINGS = 0x0C9BE004
LOG = 0x0DDFE000
REC, CACHE, ARGS = 0x0F100000, 0x0F101000, 0x0F102000
RESULTS, ROWS, INDEX, DBROWS, HEAP = 0x0F103000, 0x0F103100, 0x0F103300, 0x0F103400, 0x0F104000
NEXT_PTR = 0x0F103F00

needs_toolchain = pytest.mark.skipif(not payloadbuild.have_toolchain(), reason="sh-elf toolchain not installed")
needs_main = pytest.mark.skipif(not MAIN.is_file(), reason="extract/cdj350/c350_main_unpacked.bin is not present")


@needs_main
def test_pool_words_outside_the_boot_closure():
    import bootcrit
    img = MAIN.read_bytes()
    bc = bootcrit.closure(img, BASE, byteorder=">")
    for pool in POOLS:
        assert not bc.hit(pool - BASE, pool - BASE + 4), hex(pool)
    assert not bc.hit(HOOK_SPAN[0] - BASE, HOOK_SPAN[1] - BASE)


@needs_main
@needs_toolchain
@pytest.mark.parametrize("names", [BROWSE, BROWSE + OTHERS])
def test_redirects_apply_and_validate(names):
    import c850loader
    import validate
    from players.cdj350 import GATED_BOOT_POOLS, LOADER_STARTUP, MAIN_PROFILE
    stock = MAIN.read_bytes()[:LOADER_STARTUP.image_len]
    report, spans = {}, {}
    out = patch_main.patch(stock, patch_main.with_loader(names, "cdj350"), "cdj350", report, spans)
    assert {report[n][0] for n in names} == {"applied"}, report
    if "quant_loops_utility_scroll" in names:
        shared = [report[n][1] for n in ("browse_utility_scroll", "quant_loops_utility_scroll")]
        assert any(w.startswith("shared with") for w in shared), report
    assert c850loader.verify(stock, out, startup=LOADER_STARTUP) == []
    rep = validate.Report()
    validate.check_main_image(stock, out, MAIN_PROFILE, spans, rep, startup=LOADER_STARTUP,
                              gated_boot_pools=GATED_BOOT_POOLS)
    assert rep.exit_code == 0, rep.text()


# ---- interpreter ----

@pytest.fixture(scope="module")
def p():
    if not payloadbuild.have_toolchain():
        pytest.skip("sh-elf toolchain not installed")
    return payloadbuild.build(["browse"], "cdj350")


def _sym(p, name):
    a = payloadbuild.lookup(p.symbols, name)
    assert a is not None, name
    return a


def _log(k, ret=0):
    """Record r4..r7 and the call count in log slot k; return `ret`."""
    return """
        mov.l   1f,r1
        mov.l   r4,@r1
        mov.l   r5,@(4,r1)
        mov.l   r6,@(8,r1)
        mov.l   r7,@(12,r1)
        mov.l   @(28,r1),r0
        add     #1,r0
        mov.l   r0,@(28,r1)
        mov.l   2f,r0
        rts
        nop
        .align 2
1:      .long   %#x
2:      .long   %#x
""" % (LOG + 0x40 * k, ret)


def _mem(p):
    m = Memory()
    m.add(0x0DE00020, p.blob)
    m.add(0x0DDFD000, bytes(0x3000))
    m.add(0x0F100000, bytes(0x8000))
    m.put32(HEAP, HEAP + 0x10)
    m.add(SETTINGS, b"\xC3\x02\x10" + bytes(0x15))
    m.add(0x0CD48500, bytes(0x80))                        # view track, VIEW_SHOWN
    m.add(0x0C9B8160, bytes(0x10))
    m.add(0x0CD48D00, bytes(0x40))                        # source, USB mode, player state
    m.write(0x0CD48D06, b"\x02")
    m.write(0x0CD48D0E, b"\x01")
    _stub(m, 0x0C0C6EBC, _log(0))                         # keys_tick_1ms
    _stub(m, 0x0C02B900, _log(1))                         # reply item adder
    _stub(m, 0x0C06CC04, _log(2))                         # load sort menu
    _stub(m, 0x0C04CA9C, _log(3))                         # unmount
    _stub(m, 0x0C0B083C, _log(4))                         # menu cache
    _stub(m, 0x0C073C68, _log(5, 0x1234))                 # content query
    _stub(m, 0x0C107712, """
        mov.l   1f,r1
        mov.l   @r1,r2
        mov.l   @r2+,r0
        rts
        mov.l   r2,@r1
        .align 2
1:      .long   %#x
""" % NEXT_PTR)                                           # cursor next: the next row of a 0-ended list
    _stub(m, 0x0C107786, """
        mov     r5,r0
        shll2   r0
        rts
        add     r4,r0
""")                                                      # row column: the word at row + 4 * column
    _stub(m, 0x0C10753C, _log(6))                         # cursor close
    _stub(m, 0x0C07F49C, """
        mov.l   1f,r1
        mov.l   @r1,r0
        mov     r0,r2
        add     r4,r2
        add     #3,r2
        mov     #-4,r3
        and     r3,r2
        rts
        mov.l   r2,@r1
        .align 2
1:      .long   %#x
""" % HEAP)                                               # edbmalloc: a bump allocator
    _stub(m, 0x0C07F508, _log(7))                         # edbfree
    _stub(m, 0x0C036902, _log(11))                        # browser redraw (cmd 3 / 0)
    m.add(0x0C9998F0, bytes(16))
    m.put32(0x0C9998F0, 4)                                # browser idle
    _stub(m, 0x0C06BD38, _log(8, REC))                    # record_of_track
    _stub(m, 0x0C084DE4, _log(9, 1))                      # settings_save
    _stub(m, 0x0C06777A, _log(10))                        # display_request
    m.add(0x0C1CAF00, bytes(0x20))                        # UTILITY timeout, level, cursor
    return m


def _call(p, m, name, *args, stack=()):
    cpu = Sh2a(m)
    sp = 0x0DDFFF00
    for i, v in enumerate(stack):
        m.put32(sp + 4 * i, v)
    cpu.r[15] = sp
    for i, a in enumerate(args):
        cpu.r[4 + i] = a & 0xFFFFFFFF
    cpu.run(_sym(p, name), Sh2a.RET)
    return cpu.r[0]


def _calls(m, k):
    return m.u32(LOG + 0x40 * k + 28)


def _arg(m, k, i):
    return m.u32(LOG + 0x40 * k + 4 * i)


def _playing(m, rid, state=3):
    m.put32(REC + 0x10, rid)
    m.write(0x0CD48534, b"\x01")
    m.write(0x0CD48546, struct.pack(">h", 5))
    m.write(0x0CD48D11 + 2, bytes([state]))


def _entry(m, rid, title):
    m.write(CACHE, bytes(0x114))
    m.put32(CACHE, rid)
    m.write(CACHE + 0x14, title.encode("utf-16-be") + b"\0\0")


def _utf16(m, a):
    raw = bytes(m.read(a, 64))
    end = next(i for i in range(0, len(raw), 2) if raw[i:i + 2] == b"\0\0")
    return raw[:end].decode("utf-16-be")


def test_played_marker_after_20_seconds(p):
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    assert _calls(m, 2) == 1 and _arg(m, 2, 0) == 3
    _playing(m, 42)
    for _ in range(20002):
        _call(p, m, "browse_tick")
    assert _calls(m, 0) == 20002
    assert _call(p, m, "browse_played", 42) == 1
    assert _call(p, m, "browse_played", 43) == 0
    _entry(m, 42, "BBB 128")
    _call(p, m, "browse_add_item", 0x77, 0x04, 0x10, CACHE + 0x14)
    assert _arg(m, 1, 0) == 0x77 and _arg(m, 1, 1) == 0x04 and _arg(m, 1, 2) == 0x10
    assert _utf16(m, _arg(m, 1, 3)) == "*BBB 128"
    _entry(m, 43, "AAA 200")
    _call(p, m, "browse_add_item", 0x77, 0x04, 0x10, CACHE + 0x14)
    assert _arg(m, 1, 3) == CACHE + 0x14                  # not played: stock title
    _entry(m, 42, "BBB 128")
    _call(p, m, "browse_add_item", 0x77, 0x8001, 0, CACHE + 0x14)
    assert _arg(m, 1, 3) == CACHE + 0x14                  # a header, not a track item

    _call(p, m, "browse_mount_export", 3)                 # a new export clears the table
    _call(p, m, "browse_tick")
    assert _call(p, m, "browse_played", 42) == 0


def test_paused_or_unmounted_does_not_count(p):
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    _playing(m, 42, state=6)                               # cued
    for _ in range(25000):
        _call(p, m, "browse_tick")
    assert _call(p, m, "browse_played", 42) == 0
    _call(p, m, "browse_unmount_export", 0x55, 3)
    assert _calls(m, 3) == 1 and _arg(m, 3, 1) == 3
    _playing(m, 42)
    for _ in range(25000):
        _call(p, m, "browse_tick")
    assert _call(p, m, "browse_played", 42) == 0


def _hook(p, m, results):
    cpu = Sh2a(m)
    cpu.r[15] = 0x0DDFFF00
    cpu.r[4], cpu.r[5], cpu.r[12] = 0x0DDFFE00, 0x0DDFFF00, results
    cpu.run(_sym(p, "browse_results_hook"), Sh2a.RET)


# (content ID, BPM x100, key ID), in the list's own (title / playlist) order
TRACKS = [(11, 20000, 5), (12, 12800, 9), (13, 40000, 1), (14, 12800, 2)]


def _results(m, tracks, selection=0x00010301, kind=0x04):
    m.write(RESULTS, bytes(0x50))
    m.write(RESULTS + 2, struct.pack(">H", len(tracks)))
    m.put32(RESULTS + 0xC, selection)
    m.put32(RESULTS + 0x2C, INDEX)
    m.put32(RESULTS + 0x44, ROWS)
    m.put32(RESULTS + 0x48, 0xAFD837B9)                    # finish_results' magic
    for i, (rid, _, _) in enumerate(tracks):
        row = ROWS + 0x14 * i
        m.write(row, bytes(0x14))
        m.put32(row, rid)
        m.write(row + 0x0C, bytes([kind]))
        m.write(INDEX + 2 * i, struct.pack(">H", i))
    # djdbContent in its own order (ID order here, reversed), plus an unrelated track
    db = list(reversed(tracks)) + [(99, 100, 3)]
    for i, (rid, bpm, key) in enumerate(db):
        rec = DBROWS + 0x80 * i
        m.put32(rec, rid)
        m.put32(rec + 4 * 8, bpm)
        m.put32(rec + 4 * 0x14, key)
        m.put32(DBROWS + 0x800 + 4 * i, rec)
    m.put32(DBROWS + 0x800 + 4 * len(db), 0)
    m.put32(NEXT_PTR, DBROWS + 0x800)


def _order(m, n):
    return [struct.unpack(">H", bytes(m.read(INDEX + 2 * i, 2)))[0] for i in range(n)]


def _request(p, m, sort, selection=0x00010301, request=0x1105):
    m.write(SETTINGS + 0x17, bytes([0x50 | sort << 2]))
    m.write(ARGS, bytes(32))
    _call(p, m, "browse_track_cache", 0x10, selection, request, ARGS)
    return m.u32(ARGS + 28)


def test_sort_setting_cycles(p):
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    for want in (0x54, 0x58, 0x00):                        # SORT: BPM, KEY, DEFAULT
        _call(p, m, "c350_ui_utility_select", 3, 5)        # SORT is item 5 in a browse-only build
        assert m.read(SETTINGS + 0x17, 1) == bytes([want])


def test_cache_key_carries_the_current_order(p):
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    assert _request(p, m, 1, request=0x1004) == 1 and _calls(m, 4) == 1
    # a later page of the open list (selection byte 2 != 1) takes a changed SORT at once
    assert _request(p, m, 2, selection=0x00020301, request=0x1004) == 2
    assert _request(p, m, 1, request=0x1202) == 1          # an album's tracks
    assert _request(p, m, 0) == 0
    assert _request(p, m, 1, selection=0x00010201) == 0    # not the USB library


@pytest.mark.parametrize("sort,want", [(1, [1, 3, 0, 2]), (2, [2, 3, 0, 1])])
def test_track_list_sorted_by_bpm_or_key(p, sort, want):
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    _request(p, m, sort)
    _results(m, TRACKS)
    _hook(p, m, RESULTS)
    # BPM: 128 (12), 128 (14, after 12: list order), 200, 400; key: 1, 2, 5, 9
    assert _order(m, 4) == want
    assert _calls(m, 5) == 1 and _arg(m, 5, 0) == 0 and _arg(m, 5, 1) == 4   # one kind-4 content cursor
    assert _calls(m, 6) == 1                               # closed


def test_playlist_with_a_track_twice(p):
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    _request(p, m, 1)
    _results(m, [(13, 40000, 1), (12, 12800, 9), (13, 40000, 1)])
    _hook(p, m, RESULTS)
    assert _order(m, 3) == [1, 0, 2]


def test_default_and_other_lists_keep_stock_order(p):
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    _request(p, m, 0)
    _results(m, TRACKS)
    _hook(p, m, RESULTS)
    assert _order(m, 4) == [0, 1, 2, 3] and _calls(m, 5) == 1   # values kept for a later SORT change
    m.put32(LOG + 0x40 * 5 + 28, 0)
    _request(p, m, 1)
    _results(m, TRACKS, kind=0x08)                          # playlists, not tracks
    _hook(p, m, RESULTS)
    assert _order(m, 4) == [0, 1, 2, 3] and _calls(m, 5) == 0
    _results(m, TRACKS, selection=0x00010201)               # another medium
    _hook(p, m, RESULTS)
    assert _order(m, 4) == [0, 1, 2, 3] and _calls(m, 5) == 0


def _positions(m, n):
    return [struct.unpack(">H", bytes(m.read(ROWS + 0x14 * i + 0x0A, 2)))[0] for i in range(n)]


def test_sort_change_reorders_the_open_list(p):
    """UTILITY SORT inside an open list reorders it in place, from the values kept when it was
    built: no database call, rows renumbered, and the cache key moves to a new generation."""
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    assert _request(p, m, 0, request=0x1004) == 0
    _results(m, TRACKS)
    m.write(RESULTS + 7, b"\x01")                           # numbered rows
    _hook(p, m, RESULTS)
    assert _order(m, 4) == [0, 1, 2, 3] and _calls(m, 5) == 1
    for want in ([1, 3, 0, 2], [2, 3, 0, 1], [0, 1, 2, 3]):    # SORT -> BPM, KEY, DEFAULT
        _call(p, m, "c350_ui_utility_select", 3, 5)
        assert _order(m, 4) == want
        assert _positions(m, 4) == [want.index(r) + 1 for r in range(4)]
    assert _calls(m, 5) == 1                               # no query from the key task
    assert m.u32(_sym(p, "browse_resorted")) == 3 and _calls(m, 11) == 3   # redrawn each time
    m.put32(0x0C9998F0, 2)                                 # browser waiting for a reply
    _call(p, m, "c350_ui_utility_select", 3, 5)
    assert _order(m, 4) == [1, 3, 0, 2] and _calls(m, 11) == 3             # reordered, no redraw
    m.put32(0x0C9998F0, 4)
    for _ in range(2):
        _call(p, m, "c350_ui_utility_select", 3, 5)            # back to DEFAULT
    assert _request(p, m, 1, request=0x1004) == 1 | 6 << 8  # lists cached before never match


def test_sort_change_leaves_replaced_results_alone(p):
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    _request(p, m, 0)
    _results(m, TRACKS)
    _hook(p, m, RESULTS)
    m.put32(RESULTS + 0x44, ROWS + 0x100)                  # the results now hold another list
    _call(p, m, "c350_ui_utility_select", 3, 5)
    assert _order(m, 4) == [0, 1, 2, 3] and m.u32(_sym(p, "browse_resorted")) == 0
    assert _calls(m, 11) == 0
    m.put32(RESULTS + 0x44, ROWS)
    _call(p, m, "browse_unmount_export", 0x55, 3)          # the export closed
    _call(p, m, "c350_ui_utility_select", 3, 5)
    assert _order(m, 4) == [0, 1, 2, 3] and m.u32(_sym(p, "browse_resorted")) == 0


def test_track_rows_show_bpm(p):
    """Every track row gets its rekordbox BPM before the title, from one table filled in the
    sort's own pass over djdbContent: also tracks of lists the menu cache serves later."""
    m = _mem(p)
    _call(p, m, "browse_mount_export", 3)
    _request(p, m, 0)
    _results(m, TRACKS)
    _hook(p, m, RESULTS)
    assert _calls(m, 5) == 1                               # no extra query for the table
    _call(p, m, "browse_tick")                             # the 1 ms tick takes the new mount

    def row(rid, title="Title", kind=0x04):
        _entry(m, rid, title)
        _call(p, m, "browse_add_item", 0x77, kind, 0x10, CACHE + 0x14)
        return _arg(m, 1, 3)

    assert _utf16(m, row(12)) == "128 Title"
    assert _utf16(m, row(13)) == "400 Title"
    assert _utf16(m, row(99)) == "  1 Title"               # in the export, not in this list
    assert row(50) == CACHE + 0x14                         # unknown track: stock title
    assert row(12, kind=0x8001) == CACHE + 0x14            # a header
    assert m.u32(_sym(p, "browse_bpm_rows")) == 3

    _playing(m, 12)
    for _ in range(20002):
        _call(p, m, "browse_tick")
    assert _utf16(m, row(12)) == "*128 Title"              # played marker first

    _call(p, m, "c350_ui_utility_select", 3, 6)            # LIST BPM -> OFF (after SORT)
    assert _calls(m, 11) == 1                              # the open list redrawn
    assert _utf16(m, row(12)) == "*Title"
    assert row(13) == CACHE + 0x14
    _call(p, m, "c350_ui_utility_select", 3, 6)            # ... -> ON
    assert _utf16(m, row(13)) == "400 Title"

    _call(p, m, "browse_unmount_export", 0x55, 3)          # the table goes with the drive
    _call(p, m, "browse_mount_export", 3)
    _call(p, m, "browse_tick")
    assert row(13) == CACHE + 0x14
