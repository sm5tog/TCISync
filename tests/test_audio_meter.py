"""Tester för audio_meter.py: glapp, täckning, nivå, klippning och att egen sändning inte loggas."""

import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from audio_meter import AudioMeter  # noqa: E402

RATE = 48000
FRAMES = 2048                      # 42,67 ms per block, 2 kanaler


def block(amp=0.1):
    samples = np.full(FRAMES * 2, amp, dtype="<f4")
    head = struct.pack("<16I", 0, RATE, 3, 0, 0, len(samples), 1, 2, *([0] * 8))
    return head + samples.tobytes()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def run(schedule, amp=0.1, tx_at=None):
    """schedule: lista med ankomsttider (s efter start). Ger de loggade raderna."""
    lines, clock = [], Clock()
    meter = AudioMeter(lines.append, clock=clock)
    start = clock.t
    for i, t in enumerate(schedule):
        clock.t = start + t
        meter.feed("blecket rx0", block(amp), transmitting=(tx_at is not None and i >= tx_at))
    return lines


def steady(seconds, step=FRAMES / RATE):
    out, t = [], 0.0
    while t < seconds:
        out.append(t)
        t += step
    return out


def test_steady_stream_has_no_gaps_and_full_coverage():
    lines = run(steady(16))
    assert len(lines) == 1
    assert "gaps over 100 ms: 0" in lines[0]
    assert "covers 100.0% of real time" in lines[0]
    assert "blecket rx0" in lines[0]


def test_one_300_ms_pause_counts_as_a_gap_and_lowers_coverage():
    times = steady(7)
    shifted = [t + 7.3 for t in steady(9)]
    lines = run(times + shifted)
    assert len(lines) == 1
    assert "gaps over 100 ms: 1" in lines[0]
    assert "longest interval 3" in lines[0]            # 300-ish ms
    pct = float(lines[0].split("covers ")[1].split("%")[0])
    assert 95.0 < pct < 99.5


def test_level_and_clipping_are_reported():
    lines = run(steady(16), amp=1.0)
    assert "peak 0.0 dBFS" in lines[0]
    assert "rms 0.0 dBFS" in lines[0]
    assert "clipped samples 0" not in lines[0]


def test_quiet_level_in_dbfs():
    lines = run(steady(16), amp=0.1)
    assert "rms -20.0 dBFS" in lines[0]
    assert "clipped samples 0" in lines[0]


def test_own_transmission_window_is_not_logged():
    lines = run(steady(16), tx_at=10)
    assert lines == []


def test_long_stall_starts_a_new_window_and_is_not_a_gap():
    first = steady(5)
    second = [t + 20.0 for t in steady(16)]
    lines = run(first + second)
    assert len(lines) == 2                              # ett fönster före pausen och ett efter
    assert all("gaps over 100 ms: 0" in line for line in lines)


def test_bad_input_never_raises():
    meter = AudioMeter(lambda _t: None)
    meter.feed("x", b"short")
    meter.feed("x", b"\x00" * 200)


def run_blocks(blocks):
    lines, clock = [], Clock()
    meter = AudioMeter(lines.append, clock=clock)
    start = clock.t
    for i, blk in enumerate(blocks):
        clock.t = start + i * FRAMES / RATE
        meter.feed("blecket rx0", blk)
    return lines


def with_zeros(amp, spans):
    samples = np.full((FRAMES, 2), amp, dtype="<f4")
    for a, b in spans:
        samples[a:b] = 0.0
    flat = samples.reshape(-1)
    head = struct.pack("<16I", 0, RATE, 3, 0, 0, len(flat), 1, 2, *([0] * 8))
    return head + flat.tobytes()


def test_silent_runs_are_counted_including_one_across_a_block_border():
    blocks = []
    for i in range(380):
        if i == 10:
            blocks.append(with_zeros(0.1, [(100, 400)]))               # 300 sampel
        elif i == 20:
            blocks.append(with_zeros(0.1, [(FRAMES - 100, FRAMES)]))   # 100 sampel, fortsätter in i nästa
        elif i == 21:
            blocks.append(with_zeros(0.1, [(0, 140)]))                 # +140 = 240 sampel (5 ms)
        elif i == 30:
            blocks.append(with_zeros(0.1, [(500, 530)]))               # 30 sampel, för kort för att räknas
        else:
            blocks.append(with_zeros(0.1, []))
    lines = run_blocks(blocks)
    assert len(lines) == 1
    assert "silent runs over 64 samples: 2 (longest 6 ms" in lines[0]


def test_no_silent_runs_in_clean_audio():
    lines = run_blocks([with_zeros(0.1, []) for _ in range(380)])
    assert "silent runs over 64 samples: 0 (longest 0 ms, 0.00% of time)" in lines[0]
