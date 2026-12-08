# SPDX-License-Identifier: GPL-2.0-or-later
"""loudness on the CDJ-350 MAIN 1.14: the playing-address bar as a loudness
map and INFO page 2 as a look-ahead graph, from the rekordbox PWAV/PWV2.

* static: the two pool-word redirects (stock words, their only readers), both
  in the boot-critical closure and therefore listed in GATED_BOOT_POOLS;
  the hook sites the payload relies on (the PWAV and PWV2 tag names in the
  ANLZ module's table, the bar fill table's one-bit steps); the payload has
  no FPU code and small frames; it composes with every other CDJ-350 mod;
* live (QEMU cdj350 machine + a stick with rekordbox analysis): after a
  load, INFO page 2's rows are graph characters only, they move with the
  playhead, and UTILITY lists LOUD BAR and LOUD PAGE and switches them.
"""
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mods"))
sys.path.insert(0, str(ROOT / "mods" / "players"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import patch_main  # noqa: E402
import payloadbuild  # noqa: E402

EXTRACT = ROOT / "extract" / "cdj350"
MAIN = next((p for p in (EXTRACT / "c350_main_unpacked.bin", EXTRACT / "main_unpacked.bin") if p.is_file()),
            EXTRACT / "main_unpacked.bin")
FLASH = EXTRACT / "flash_cdj350.bin"
BASE = 0x0C000000

MODS = ["loudness_anlz", "loudness_display", "loudness_meter",
        "loudness_utility_scroll", "loudness_utility_select", "loudness_utility_draw"]
# (pool word, stock target, its readers)
POOLS = [
    (0x0C00262C, 0x0C000EEC, [0x0C002450]),   # anlz_open, in the grid page-in
    (0x0C0654F4, 0x0C069058, [0x0C0653C0]),   # indicator packer, display task loop
    (0x0C05FCB4, 0x0C0675CC, [0x0C05FC74]),   # phase meter writer, INFO page code
]
# the phase meter's glyphs (0x0C140368, 6 bytes each, 5 of them sent): on a real
# deck the panel draws them over the text rows, so none may go out under the graph
METER_GLYPHS = 0x0C140368
BAR_TABLE = 0x0C13F13A
TAG_TABLE = 0x0C1397E4

needs_toolchain = pytest.mark.skipif(not payloadbuild.have_toolchain(), reason="sh-elf toolchain not installed")
needs_main = pytest.mark.skipif(not MAIN.is_file(), reason="extract/cdj350/main_unpacked.bin is not present")


def _u32(img, a):
    return struct.unpack(">I", img[a - BASE:a - BASE + 4])[0]


@needs_main
def test_pool_words_are_stock_and_read_once():
    img = MAIN.read_bytes()
    readers_of = {p: [] for p, _, _ in POOLS}
    for pc in range(BASE, BASE + len(img) - 1, 2):
        w = struct.unpack(">H", img[pc - BASE:pc - BASE + 2])[0]
        if (w & 0xF000) == 0xD000:
            pool = (pc & ~3) + 4 + (w & 0xFF) * 4
            if pool in readers_of:
                readers_of[pool].append(pc)
    for pool, stock, readers in POOLS:
        assert _u32(img, pool) == stock, hex(pool)
        assert readers_of[pool] == readers, hex(pool)


@needs_main
def test_boot_path_pools_are_gated():
    import bootcrit
    import cdj350
    img = MAIN.read_bytes()
    bc = bootcrit.closure(img, BASE, byteorder=">")
    for pool, _, _ in POOLS:
        if bc.hit(pool - BASE, pool - BASE + 4):
            assert pool in cdj350.GATED_BOOT_POOLS, hex(pool)


@needs_main
def test_firmware_tables_the_payload_reads():
    img = MAIN.read_bytes()
    # anlz_find_tag (0x0C000F58) looks the wanted name up in 5-byte entries.
    names = img[TAG_TABLE - BASE:TAG_TABLE - BASE + 40].split(b"\0")
    assert b"PWAV" in names and b"PWV2" in names and b"PQTZ" in names
    # The bar fill table: n lit segments; each step adds exactly one bit.
    def word(n):
        e = img[BAR_TABLE - BASE + 4 * n:BAR_TABLE - BASE + 4 * n + 4]
        return e[3] << 24 | e[2] << 16 | e[1] << 8 | e[0]
    bits = [word(n) ^ word(n - 1) for n in range(1, 31)]
    assert all(b and b & (b - 1) == 0 for b in bits)
    assert len(set(bits)) == 30 and word(0) == 0


@needs_toolchain
def test_payload_has_no_fpu_code_and_small_frames(tmp_path):
    p = payloadbuild.build(["loudness"], "cdj350")
    assert all(b <= 512 for b in p.stack.values())
    blob = tmp_path / "payload.bin"
    blob.write_bytes(p.blob)
    dis = subprocess.run(
        [payloadbuild.tool_prefix() + "objdump", "-d", "-b", "binary", "-m", "sh2a", "-EB", str(blob)],
        capture_output=True, check=True).stdout.decode()
    assert not any(op in dis for op in ("fmov", "fadd", "fmul", "fdiv", "flds", "fsts"))
    for sym in ("loudness_anlz_open", "loudness_display"):
        assert payloadbuild.lookup(p.symbols, sym) != 0


@needs_toolchain
@needs_main
def test_composes_with_every_cdj350_mod():
    import modelfw
    folders = {"bpm999", "browse", "flac", "info_order", "quant_loops", "loudness"}
    names = [n for n, f in modelfw.routine_folders("cdj350").items() if f in folders]
    img = MAIN.read_bytes()
    out = patch_main.patch(img, patch_main.with_loader(names, "cdj350"), model="cdj350")
    assert len(out) == len(img)
    for pool, _, _ in POOLS:
        assert _u32(out, pool) != _u32(img, pool)


# ---- live ----

STICKS = [ROOT / "extract" / "teststick.img", ROOT / "extract" / "usbmedia3.img"]
GRAPH = set(" _-=#")


def _qemu():
    from test_cdj350 import _binary
    return _binary()


def _text_rows(log_path):
    rows = []
    for line in log_path.read_text(errors="replace").splitlines():
        if "cdj350-panel: text [" in line:
            a = line.split("text [", 1)[1]
            r1, rest = a.split("] [", 1)
            rows.append((r1, rest.split("]", 1)[0]))
    return rows


@needs_toolchain
@pytest.mark.skipif(not FLASH.is_file(), reason="flash_cdj350.bin not prepared")
def test_live_page_graph_and_utility(tmp_path):
    stick = next((s for s in STICKS if s.is_file()), None)
    if stick is None:
        pytest.skip("no stick image with rekordbox analysis in extract/")
    flash = tmp_path / "flash.bin"
    flash.write_bytes(patch_main.patch_flash(FLASH.read_bytes(), patch_main.with_loader(MODS, "cdj350"), "cdj350"))
    log_path = tmp_path / "qemu.log"
    capture = tmp_path / "panel.cap"
    env = dict(os.environ, CDJ_ATA="1", CDJ850_SCIF1_CAPTURE=str(capture), CDJ850_PANEL_SCRIPT=(
        "8000:usb:1500,11000:rot+2,13000:push,16000:push,20000:rot+2,"
        "40000:utility:1300,43000:rot+5,45000:push,47000:rot+1,49000:push,51000:utility:300"))
    cmd = [_qemu(), "-M", "cdj350", "-display", "none", "-monitor", "none", "-serial", "none",
           "-icount", "shift=2,align=off,sleep=off",
           "-drive", f"if=pflash,file={flash},format=raw,snapshot=on",
           "-drive", f"if=none,id=usbstk,file={stick},format=raw,snapshot=on",
           "-device", "usb-storage,drive=usbstk,port=1"]
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=log)
        try:
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                assert proc.poll() is None, log_path.read_text(errors="replace")
                if any("LOUD PAGE OFF" in r2 for _, r2 in _text_rows(log_path)):
                    break
                time.sleep(1)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
    rows = _text_rows(log_path)
    graphs = [(r1, r2) for r1, r2 in rows if set(r1 + r2) <= GRAPH and r2.strip()]
    # the graph sits in the 13 columns the panel shows (text columns 2..14)
    assert all(r2[:2] == "  " and r2[15] == " " for _, r2 in graphs), graphs[-5:]
    assert len({g for g in graphs}) >= 5, rows[-20:]          # the graph moves
    # no phase meter glyph in any panel frame (stock sends them from the
    # moment page 2 shows; the panel would draw them over the graph)
    img = MAIN.read_bytes()
    glyphs = {img[METER_GLYPHS - BASE + 6 * i:METER_GLYPHS - BASE + 6 * i + 5] for i in range(1, 16)}
    glyphs = {g for g in glyphs if any(g)}
    shown = [int(m) for m in re.findall(r"text \[[ _=#-]*\] \[[ _=#-]*[_=#-][ _=#-]*\] \((\d+) ms\)",
                                        log_path.read_text(errors="replace"))]
    assert shown
    def frames_in(a_ms, b_ms):
        out = []
        for line in capture.read_text().splitlines():
            for f in line.split()[5:] if line.startswith("T ") else ():
                t, h = f.split(":")
                if a_ms * 1e6 <= int(t) < b_ms * 1e6:
                    out.append(bytes.fromhex(h))
        return out
    before = frames_in(shown[0] - 4000, shown[0] - 200)          # page 0: no meter
    under = frames_in(shown[0] + 500, shown[0] + 5000)           # the graph, before UTILITY
    new = {g for g in glyphs if any(g in f for f in under) and not any(g in f for f in before)}
    assert before and under and not new, sorted(g.hex() for g in new)
    # the real panel draws 5x7 cells that MAIN renders from the rows, not the
    # rows: the graph must be in the cells as bars (h pixel rows from the bottom)
    bars = {((1 << (5 * h)) - 1).to_bytes(5, "little") for h in range(1, 8)}
    seen_bars = {f[i:i + 5] for f in under if f and 0x11 <= f[0] <= 0x62
                 for i in (1, 6, 11) if f[i:i + 5] in bars}
    assert len(seen_bars) >= 3, sorted(b.hex() for b in seen_bars)
    seen = [r2.strip() for _, r2 in rows]
    for want in ("LOUD BAR   ON", "LOUD BAR  OFF", "LOUD PAGE  ON", "LOUD PAGE OFF"):
        assert want in seen, seen
