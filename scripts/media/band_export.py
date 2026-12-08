#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Add frequency-band data for the CDJ-350 `loudness` mod to a rekordbox USB stick.

For every track rekordbox exported (each PIONEER/USBANLZ/.../ANLZ0000.DAT), this
decodes the audio file the .DAT names (its PPTH tag) with ffmpeg and appends an
HBND tag to the .DAT: per 16th note of rekordbox's own beat grid (PQTZ), which of
7 frequency bands carry content (one bit each, bit 0 the lowest) and the volume
(0..7). The deck's INFO page 2 then shows the bands over the volume, one cell per
beat (docs/cdj350-loudness.md). Players skip tags they do not know, and the
.DAT's PMAI length is updated. Run it again after every rekordbox export (a new
export rewrites the .DAT files); `--remove` takes the tags out again.

usage: band_export.py <stick root> [--remove] [--only SUBSTRING] [--dry-run]

HBND layout (big-endian, like the rest of the file):
  0   'HBND'
  4   u32 header length (24)
  8   u32 tag length (header + body)
  12  u8 version (1), u8 steps per beat (4), u8 bands (7), u8 0
  16  u32 beats (n)
  20  u32 0
  24  n x u32   beat start, ms (from PQTZ)
      n x u8    beat in bar (1..4, from PQTZ)
      n*4 x u8  band bits per 16th note
      n*4 x u8  volume per 16th note, 0..7
      zero padding to a multiple of 4
Requires numpy and ffmpeg.
"""
import argparse
import os
import struct
import subprocess
import sys

import numpy as np

TAG = b'HBND'
VERSION = 1
STEPS = 4
RATE = 44100
# Band edges in Hz: sub, bass, low mid, mid, high mid, presence, air.
EDGES = (20, 60, 150, 400, 1000, 2500, 6000, 16000)
BANDS = len(EDGES) - 1
MAX_BEATS = 5000          # the deck's buffer (payload/loudness.c LD_BND_MAX_BEATS)
BAND_RANGE_DB = 15.0      # a band is "on" within this of its own loud level
BAND_FLOOR_DB = 45.0      # ... and within this of the track's loudest band
VOLUME_STEP_DB = 3.0      # one volume level


def tags(data):
    """(name, offset, header length, tag length) of each tag after PMAI."""
    if data[:4] != b'PMAI':
        raise ValueError('not an ANLZ file')
    off = struct.unpack('>I', data[4:8])[0]
    while off + 12 <= len(data):
        name = data[off:off + 4]
        head, length = struct.unpack('>II', data[off + 4:off + 12])
        if length < 12 or off + length > len(data):
            break
        yield name, off, head, length
        off += length


def audio_path(data):
    for name, off, head, _ in tags(data):
        if name == b'PPTH':
            n = struct.unpack('>I', data[off + 12:off + 16])[0]
            return data[off + head:off + head + n].decode('utf-16-be').rstrip('\0')
    return None


def beat_grid(data):
    """[(ms, beat in bar)] from PQTZ."""
    for name, off, head, _ in tags(data):
        if name == b'PQTZ':
            n = struct.unpack('>I', data[off + 20:off + 24])[0]
            body = data[off + head:off + head + 8 * n]
            return [(struct.unpack('>I', body[i + 4:i + 8])[0],
                     struct.unpack('>H', body[i:i + 2])[0]) for i in range(0, len(body), 8)]
    return []


def without_tag(data):
    out = bytearray()
    first = struct.unpack('>I', data[4:8])[0]
    out += data[:first]
    for name, off, _, length in tags(data):
        if name != TAG:
            out += data[off:off + length]
    struct.pack_into('>I', out, 8, len(out))
    return bytes(out)


def decode(path):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'f32le', '-ac', '1',
                          '-ar', str(RATE), '-'], check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype='<f4')


def analyse(pcm, grid):
    """Band bits and volume levels per 16th note."""
    ms = [b[0] for b in grid]
    ms.append(ms[-1] + (ms[-1] - ms[-2] if len(ms) > 1 else 500))
    bands, rms = [], []
    for i in range(len(grid)):
        for s in range(STEPS):
            t0 = ms[i] + (ms[i + 1] - ms[i]) * s / STEPS
            t1 = ms[i] + (ms[i + 1] - ms[i]) * (s + 1) / STEPS
            seg = pcm[int(t0 * RATE / 1000):int(t1 * RATE / 1000)]
            if len(seg) < 64:
                bands.append([-120.0] * BANDS)
                rms.append(-120.0)
                continue
            spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
            freqs = np.fft.rfftfreq(len(seg), 1 / RATE)
            row = []
            for b in range(BANDS):
                sel = (freqs >= EDGES[b]) & (freqs < EDGES[b + 1])
                row.append(10 * np.log10(spec[sel].sum() + 1e-12))
            bands.append(row)
            rms.append(20 * np.log10(np.sqrt(np.mean(seg.astype(np.float64) ** 2)) + 1e-9))
    bands = np.array(bands)
    rms = np.array(rms)
    loud = np.percentile(bands, 95, axis=0)            # each band's own loud level
    floor = loud.max() - BAND_FLOOR_DB
    on = (bands >= loud - BAND_RANGE_DB) & (bands >= floor)
    bits = (on * (1 << np.arange(BANDS))).sum(axis=1).astype(np.uint8)
    top = np.percentile(rms, 98)
    vol = np.clip(np.round((rms - (top - 7 * VOLUME_STEP_DB)) / VOLUME_STEP_DB), 0, 7)
    vol[(rms > top - 8 * VOLUME_STEP_DB) & (vol == 0)] = 1
    vol[rms < -60] = 0
    return bits, vol.astype(np.uint8)


def hbnd(grid, bits, vol):
    n = len(grid)
    body = b''.join(struct.pack('>I', ms) for ms, _ in grid)
    body += bytes(min(max(b, 0), 255) for _, b in grid)
    body += bits.tobytes() + vol.tobytes()
    body += b'\0' * (-len(body) % 4)
    head = struct.pack('>4sII4BII', TAG, 24, 24 + len(body), VERSION, STEPS, BANDS, 0, n, 0)
    return head + body


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('stick')
    ap.add_argument('--remove', action='store_true', help='take the HBND tags out again')
    ap.add_argument('--only', help='only tracks whose audio path contains this')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    root = os.path.join(a.stick, 'PIONEER', 'USBANLZ')
    if not os.path.isdir(root):
        sys.exit('no PIONEER/USBANLZ on %s: export with rekordbox first' % a.stick)
    done = skipped = 0
    for folder, _, files in sorted(os.walk(root)):
        if 'ANLZ0000.DAT' not in files:
            continue
        dat = os.path.join(folder, 'ANLZ0000.DAT')
        data = open(dat, 'rb').read()
        try:
            track = audio_path(data)
            base = without_tag(data)
        except ValueError as e:
            print('skip %s: %s' % (dat, e))
            skipped += 1
            continue
        if a.only and (not track or a.only not in track):
            continue
        if a.remove:
            out = base
        else:
            grid = beat_grid(data)
            src = os.path.join(a.stick, track.lstrip('/')) if track else None
            if not grid or len(grid) > MAX_BEATS or not src or not os.path.isfile(src):
                print('skip %s: %s' % (track or dat, 'no beat grid' if not grid else
                                       'too long' if len(grid) > MAX_BEATS else 'audio file missing'))
                skipped += 1
                continue
            bits, vol = analyse(decode(src), grid)
            out = bytearray(base + hbnd(grid, bits, vol))
            struct.pack_into('>I', out, 8, len(out))
            out = bytes(out)
            print('%s: %d beats, %d bytes' % (track, len(grid), len(out) - len(base)))
        if not a.dry_run and out != data:
            tmp = dat + '.tmp'
            with open(tmp, 'wb') as f:
                f.write(out)
            os.replace(tmp, dat)
        done += 1
    print('%s %d track(s), skipped %d' % ('removed from' if a.remove else 'wrote', done, skipped))


if __name__ == '__main__':
    main()
