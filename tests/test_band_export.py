# SPDX-License-Identifier: GPL-2.0-or-later
"""scripts/media/band_export.py: the HBND tag the CDJ-350 loudness mod reads."""
import shutil
import struct
import subprocess
import sys
import wave

import numpy as np
import pytest

from helpers import path

sys.path.insert(0, path("scripts", "media"))
import band_export  # noqa: E402

RATE = 44100
BPM = 120.0
BEATS = 16


def tag(name, head, body):
    return struct.pack('>4sII', name, 12 + len(head), 12 + len(head) + len(body)) + head + body


def make_stick(root, audio_bpm=BPM):
    """A stick with one .DAT: PPTH to a WAV of a 50 Hz kick on every beat and a
    10 kHz hat on every off-beat 16th at `audio_bpm`; PQTZ at 120 BPM from 0 ms."""
    beat = int(RATE * 60 / audio_bpm)
    pcm = np.zeros(beat * BEATS)
    t = np.arange(beat // 4) / RATE
    for b in range(BEATS):
        pcm[b * beat:b * beat + len(t)] += 0.8 * np.sin(2 * np.pi * 50 * t) * np.exp(-t * 20)
        at = b * beat + beat // 2
        pcm[at:at + len(t)] += 0.3 * np.sin(2 * np.pi * 10000 * t) * np.exp(-t * 40)
    audio = root / 'Contents' / 'kick.wav'
    audio.parent.mkdir(parents=True)
    with wave.open(str(audio), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((pcm * 32767).astype('<i2').tobytes())
    name = '/Contents/kick.wav\0'.encode('utf-16-be')
    ppth = tag(b'PPTH', struct.pack('>I', len(name)), name)
    grid = b''.join(struct.pack('>HHI', b % 4 + 1, int(BPM * 100), int(b * 500)) for b in range(BEATS))
    pqtz = tag(b'PQTZ', struct.pack('>III', 0, 0x80000, BEATS), grid)
    body = ppth + pqtz
    dat = b'PMAI' + struct.pack('>II', 28, 28 + len(body)) + b'\0' * 16 + body
    folder = root / 'PIONEER' / 'USBANLZ' / 'P000' / '00000001'
    folder.mkdir(parents=True)
    (folder / 'ANLZ0000.DAT').write_bytes(dat)
    return folder / 'ANLZ0000.DAT', dat


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='requires ffmpeg')
def test_hbnd_layout_bands_and_remove(tmp_path):
    dat_path, original = make_stick(tmp_path)
    run = [sys.executable, path('scripts', 'media', 'band_export.py'), str(tmp_path)]
    subprocess.run(run, check=True, capture_output=True)
    data = dat_path.read_bytes()
    assert struct.unpack('>I', data[8:12])[0] == len(data)          # PMAI length follows
    assert [t[0] for t in band_export.tags(data)] == [b'PPTH', b'PQTZ', b'HBND']
    name, off, head, length = list(band_export.tags(data))[-1]
    assert (head, off + length) == (24, len(data)) and length % 4 == 0
    assert tuple(data[off + 12:off + 16]) == (2, 4, 2, 0)
    n = struct.unpack('>I', data[off + 16:off + 20])[0]
    assert n == BEATS
    body = data[off + 24:]
    assert [struct.unpack('>I', body[4 * i:4 * i + 4])[0] for i in range(n)] == [500 * i for i in range(n)]
    assert list(body[4 * n:5 * n]) == [i % 4 + 1 for i in range(n)]
    low = body[5 * n:9 * n]
    high = body[9 * n:13 * n]
    for b in range(1, n - 1):
        kick, hat = 4 * b, 4 * b + 2
        assert low[kick] == 7 and low[hat] == 0, (b, list(low[kick:kick + 4]))   # the kick is low end
        assert high[hat] == 7 and high[kick] < 7, (b, list(high[kick:kick + 4]))  # the hat is high end
    # Running again replaces the tag; --remove gives the file back.
    subprocess.run(run, check=True, capture_output=True)
    assert dat_path.read_bytes() == data
    subprocess.run(run + ['--remove'], check=True, capture_output=True)
    assert dat_path.read_bytes() == original


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='requires ffmpeg')
def test_drifting_grid_is_fitted_to_the_kick(tmp_path):
    """An estimated grid 1 BPM off (120 against a 121 BPM kick) drifts half a
    beat over 64 beats; the stored beats follow the kick instead."""
    global BEATS
    beats, BEATS = BEATS, 64
    try:
        dat_path, _ = make_stick(tmp_path, audio_bpm=121.0)
    finally:
        BEATS = beats
    run = [sys.executable, path('scripts', 'media', 'band_export.py'), str(tmp_path)]
    out = subprocess.run(run, check=True, capture_output=True, text=True).stdout
    assert 'beats fitted' in out, out
    data = dat_path.read_bytes()
    name, off, head, length = list(band_export.tags(data))[-1]
    n = struct.unpack('>I', data[off + 16:off + 20])[0]
    body = data[off + 24:]
    starts = [struct.unpack('>I', body[4 * i:4 * i + 4])[0] for i in range(n)]
    kick = 60000 / 121.0
    assert all(abs(t - round(t / kick) * kick) <= 3 for t in starts), starts[:8]
    assert list(body[4 * n:4 * n + 4]) == [1, 2, 3, 4]               # bars from the grid's downbeat
    low = body[5 * n:9 * n]
    assert all(low[4 * b] == 7 for b in range(1, n - 2))             # the kick stays on the beat

    # --keep-grid stores rekordbox's (drifting) grid unchanged.
    out = subprocess.run(run + ['--keep-grid'], check=True, capture_output=True, text=True).stdout
    assert 'grid kept' in out
    data = dat_path.read_bytes()
    name, off, head, length = list(band_export.tags(data))[-1]
    assert struct.unpack('>I', data[off + 28:off + 32])[0] == 500
