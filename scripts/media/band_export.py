#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Add frequency-band data for the CDJ-350 `loudness` mod to a rekordbox USB stick.

For every track rekordbox exported (each PIONEER/USBANLZ/.../ANLZ0000.DAT), this
decodes the audio file the .DAT names (its PPTH tag) with ffmpeg and appends an
HBND tag to the .DAT: per 16th note of rekordbox's own beat grid (PQTZ), the
level of the low end (below SPLIT_HZ) and of the rest, 0..7 each. The deck's
INFO page 2 then shows the high end in the top row and the low end in the bottom
row, one cell per beat (docs/cdj350-loudness.md). Players skip tags they do not know, and the
.DAT's PMAI length is updated. Run it again after every rekordbox export (a new
export rewrites the .DAT files); `--remove` takes the tags out again.

Beats. The cells follow beat starts stored in the tag, normally rekordbox's
grid. When the grid has one steady tempo but the kick drifts against it (an
estimated grid a fraction of a BPM off), the tempo and phase are fitted to the
low-end onsets instead, and the fitted beats are stored (numbered in bars from
the grid's first downbeat). The fit is used only when it lines the onsets up
at least FIT_GAIN times better than the grid and the track has a clear pulse;
`--keep-grid` turns it off. rekordbox's own grid (PQTZ) is never changed.

usage: band_export.py <stick root> [--remove] [--keep-grid] [--only SUBSTRING] [--dry-run]

HBND layout (big-endian, like the rest of the file):
  0   'HBND'
  4   u32 header length (24)
  8   u32 tag length (header + body)
  12  u8 version (2), u8 steps per beat (4), u8 bands (2), u8 0
  16  u32 beats (n)
  20  u32 0
  24  n x u32   beat start, ms (from PQTZ)
      n x u8    beat in bar (1..4, from PQTZ)
      n*4 x u8  low-end level per 16th note, 0..7
      n*4 x u8  high-end level per 16th note, 0..7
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
VERSION = 2
STEPS = 4
RATE = 44100
SPLIT_HZ = 200            # low end: kick and bass; high end: everything above
EDGES = (20, SPLIT_HZ, 16000)
BANDS = len(EDGES) - 1
MAX_BEATS = 5000          # the deck's buffer (payload/loudness.c LD_BND_MAX_BEATS)
LEVEL_STEP_DB = 3.0       # one level; 7 = the band's own loud level in the track
SILENT_DB = -60.0         # a band this far below full scale shows nothing
HOP = 88                  # onset envelope step in samples (2 ms at 44.1 kHz)
HOP_MS = HOP * 1000.0 / RATE
TOLERANCE_MS = 10.0       # a beat counts an onset this close (grid and fit alike)
ONSET_LEAD_MS = 7.0       # the envelope shows a kick this much early (a 50 Hz kick: 7 ms)
FIT_RANGE = 0.03          # tempos tried: the grid's +-3 %
FIT_GAIN = 1.5            # the fit must line onsets up this much better than the grid
FIT_MIN = 0.08            # ... and reach this mean onset strength (a clear pulse)
STEADY_MS = 2.0           # a grid is one steady tempo if no beat differs more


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


def onset_envelope(pcm):
    """Rises of the low end (below SPLIT_HZ), one value per HOP_MS, about 0..1.
    Value k is the rise around k * HOP_MS: the low end is filtered out of the
    whole track, its energy taken in HOP_MS steps and smoothed over 20 ms (so
    a bass note's own ripple cancels), and the rise measured as a centred
    10 ms difference on a log scale above a floor 40 dB under the track's
    loud level, so near-silence between kicks cannot spike."""
    spec = np.fft.rfft(pcm.astype(np.float64))
    spec[np.fft.rfftfreq(len(pcm), 1 / RATE) >= SPLIT_HZ] = 0
    low = np.fft.irfft(spec, len(pcm))
    n = len(low) // HOP
    energy = (low[:n * HOP] ** 2).reshape(n, HOP).mean(1)
    energy = np.convolve(energy, np.ones(10) / 10, mode='same')  # 20 ms: a full 50 Hz cycle
    floor = np.percentile(energy, 95) * 1e-4 + 1e-12
    level = np.log10(energy + floor)
    rise = np.zeros_like(level)
    rise[3:-2] = level[5:] - level[:-5]                         # centred, over 10 ms
    rise = np.maximum(0, rise)
    return np.minimum(1, rise / (np.percentile(rise, 99) + 1e-9))


def tolerant(env):
    """Any onset within TOLERANCE_MS counts fully: how grid and fit are compared,
    so a correct grid scores as well as the best fit."""
    w = int(round(TOLERANCE_MS / HOP_MS))
    pad = np.pad(env, w)
    return np.max([pad[i:i + len(env)] for i in range(2 * w + 1)], axis=0)


def peaked(env):
    """Onsets spread over +-TOLERANCE_MS with a triangle: what the fit climbs,
    so its score has one top at the best alignment."""
    w = int(round(TOLERANCE_MS / HOP_MS))
    tri = np.concatenate([np.arange(1, w + 2), np.arange(w, 0, -1)]) / (w + 1.0)
    return np.convolve(env, tri, mode='same')


def pulse(env, beats_ms):
    """Mean onset strength at the given beat times."""
    i = (np.asarray(beats_ms) / HOP_MS).astype(int)
    i = i[(i >= 0) & (i < len(env))]
    return float(env[i].mean()) if len(i) else 0.0


def fit_beats(env, period0, count):
    """(score, period, phase) of the steady beat that best fits the onsets. The
    phase is the middle of the best-scoring phases (the tolerance makes it a
    plateau)."""
    best = (0.0, period0, 0.0)

    def scores(per):
        phases = np.arange(0, per, HOP_MS)
        idx = ((phases[:, None] + per * np.arange(count)[None, :]) / HOP_MS).astype(int)
        return phases, np.where(idx < len(env), env[np.minimum(idx, len(env) - 1)], 0).mean(1)

    def search(periods):
        nonlocal best
        for per in periods:
            phases, score = scores(per)
            k = int(score.argmax())
            if score[k] > best[0]:
                best = (float(score[k]), float(per), float(phases[k]))
    search(np.arange(period0 * (1 - FIT_RANGE), period0 * (1 + FIT_RANGE), 0.5))
    search(np.arange(best[1] - 0.5, best[1] + 0.5, 0.02))
    return best


def refine_grid(pcm, grid):
    """The beats to store: fitted ones when they line the kick up clearly better
    than a steady grid, else the grid. Returns (grid, note)."""
    ms = np.array([b[0] for b in grid], float)
    if len(ms) < 16:
        return grid, 'grid kept (short)'
    steps = np.diff(ms)
    period0 = float(np.median(steps))
    if np.abs(steps - period0).max() > STEADY_MS:
        return grid, 'grid kept (tempo changes in it)'
    env = onset_envelope(pcm)
    length_ms = len(pcm) * 1000 / RATE
    count = int(length_ms / period0) + 1
    _, period, phase = fit_beats(peaked(env), period0, count)
    phase += ONSET_LEAD_MS
    wide = tolerant(env)
    before = pulse(wide, ms)
    score = pulse(wide, phase + period * np.arange(count))
    if score < FIT_MIN or score < FIT_GAIN * before:
        return grid, 'grid kept (%.2f BPM, no clearly better fit)' % (60000 / period0)
    beats = phase + period * np.arange(int((length_ms - phase) / period) + 1)
    down = next((t for t, n in grid if n == 1), grid[0][0])
    first = int(np.argmin(np.abs(beats - down)))
    fitted = [(int(round(t)), (k - first) % 4 + 1) for k, t in enumerate(beats)]
    return fitted, 'beats fitted: grid %.2f BPM, kick %.2f BPM (pulse %.2f -> %.2f)' % (
        60000 / period0, 60000 / period, before, score)


def analyse(pcm, grid):
    """Low-end and high-end levels (0..7) per 16th note."""
    ms = [b[0] for b in grid]
    ms.append(ms[-1] + (ms[-1] - ms[-2] if len(ms) > 1 else 500))
    bands = []
    for i in range(len(grid)):
        for s in range(STEPS):
            t0 = ms[i] + (ms[i + 1] - ms[i]) * s / STEPS
            t1 = ms[i] + (ms[i + 1] - ms[i]) * (s + 1) / STEPS
            seg = pcm[int(t0 * RATE / 1000):int(t1 * RATE / 1000)]
            if len(seg) < 64:
                bands.append([-120.0] * BANDS)
                continue
            win = np.hanning(len(seg))
            spec = np.abs(np.fft.rfft(seg * win)) ** 2 / (win ** 2).sum() / len(seg) * 2
            freqs = np.fft.rfftfreq(len(seg), 1 / RATE)
            bands.append([10 * np.log10(spec[(freqs >= EDGES[b]) & (freqs < EDGES[b + 1])].sum() + 1e-12)
                          for b in range(BANDS)])
    bands = np.array(bands)
    top = np.percentile(bands, 98, axis=0)              # each band's own loud level
    lvl = np.clip(np.round((bands - (top - 7 * LEVEL_STEP_DB)) / LEVEL_STEP_DB), 0, 7)
    lvl[(bands > top - 8 * LEVEL_STEP_DB) & (lvl == 0)] = 1
    lvl[bands < SILENT_DB] = 0
    lvl = lvl.astype(np.uint8)
    return lvl[:, 0].copy(), lvl[:, 1].copy()


def hbnd(grid, low, high):
    n = len(grid)
    body = b''.join(struct.pack('>I', ms) for ms, _ in grid)
    body += bytes(min(max(b, 0), 255) for _, b in grid)
    body += low.tobytes() + high.tobytes()
    body += b'\0' * (-len(body) % 4)
    head = struct.pack('>4sII4BII', TAG, 24, 24 + len(body), VERSION, STEPS, BANDS, 0, n, 0)
    return head + body


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('stick')
    ap.add_argument('--remove', action='store_true', help='take the HBND tags out again')
    ap.add_argument('--keep-grid', action='store_true', help='always use rekordbox\'s grid')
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
            pcm = decode(src)
            note = 'grid kept (--keep-grid)'
            if not a.keep_grid:
                grid, note = refine_grid(pcm, grid)
            if len(grid) > MAX_BEATS:
                print('skip %s: too long' % track)
                skipped += 1
                continue
            low, high = analyse(pcm, grid)
            out = bytearray(base + hbnd(grid, low, high))
            struct.pack_into('>I', out, 8, len(out))
            out = bytes(out)
            print('%s: %d beats, %d bytes, %s' % (track, len(grid), len(out) - len(base), note))
        if not a.dry_run and out != data:
            tmp = dat + '.tmp'
            with open(tmp, 'wb') as f:
                f.write(out)
            os.replace(tmp, dat)
        done += 1
    print('%s %d track(s), skipped %d' % ('removed from' if a.remove else 'wrote', done, skipped))


if __name__ == '__main__':
    main()
