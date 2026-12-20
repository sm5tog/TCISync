#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audio_meter.py - mätning av RX-ljudet som bron skickar till WSJT-X.

Ett enda ansvar: räkna ljudblock per tidsfönster och logga en sammanfattningsrad med glapp mellan blocken,
hur stor del av realtiden ljudet täcker, RMS- och toppnivå (dBFS), antal klippta sampel och digitala tystnadsglapp
(sammanhängande nollsampel, ett tecken på att ljudkällan tappar ljud). Ingen routing, ingen
nätverkskod. Mätningen ändrar inget i ljudet och ska aldrig kasta undantag in i bron.

Egen sändning är ett driftläge, inte ett fel: ett fönster där radion sänder loggas inte (feed får `transmitting`),
och en paus på STALL_S eller mer (sändning, omstart av ljudet) startar ett nytt fönster i stället för att räknas som glapp.
"""

import math
import struct
import threading
import time

import tci_frames as frames

WINDOW_S = 15.0         # ett fönster per FT8-period
GAP_MS = 100.0          # ett intervall mellan block över detta (och över 2,5 blocklängder) räknas som glapp
STALL_S = 2.0           # längre paus än så startar ett nytt fönster
CLIP_LEVEL = 0.99       # |sampel| från detta räknas som klippt
SILENT_RUN = 64         # så många nollsampel i rad räknas som ett tystnadsglapp (1,3 ms)


def _dbfs(value):
    return -120.0 if value <= 1e-6 else 20.0 * math.log10(value)


class _Window:
    def __init__(self, t):
        self.t0 = t              # ankomsttid för första blocket
        self.t_last = t
        self.blocks = 0
        self.dur_after_first = 0.0   # sekunder ljud i alla block utom det första
        self.gaps = 0
        self.max_interval = 0.0
        self.sum_sq = 0.0
        self.count = 0
        self.peak = 0.0
        self.clipped = 0
        self.frames = 0
        self.silent_runs = 0
        self.silent_total = 0
        self.silent_max = 0
        self.open_run = 0        # nollsampel i rad som pågår vid blockets slut
        self.tx = False


class AudioMeter:
    def __init__(self, log, window_s=WINDOW_S, gap_ms=GAP_MS, clock=time.monotonic):
        self._log = log
        self._window_s = window_s
        self._gap_s = gap_ms / 1000.0
        self._clock = clock
        self._lock = threading.Lock()
        self._win = {}           # nyckel -> _Window

    def feed(self, key, data, transmitting=False):
        """Ett RX-ljudblock (hela TCI-ramen) från `key`, t.ex. "blecket rx0". Kastar aldrig."""
        try:
            self._feed(key, data, transmitting)
        except Exception:
            pass

    def _feed(self, key, data, transmitting):
        parsed = self._parse(data)
        if parsed is None:
            return
        rate, channels, samples = parsed
        now = self._clock()
        dur = (len(samples) // max(channels, 1)) / float(rate)
        with self._lock:
            w = self._win.get(key)
            if w is not None and now - w.t_last >= STALL_S:
                self._emit(key, w)
                w = None
            if w is None:
                w = self._win[key] = _Window(now)
            else:
                interval = now - w.t_last
                w.max_interval = max(w.max_interval, interval)
                if interval > self._gap_s and interval > 2.5 * dur:
                    w.gaps += 1
                w.dur_after_first += dur
                w.t_last = now
            w.blocks += 1
            w.tx = w.tx or bool(transmitting)
            self._level(w, samples, channels)
            if now - w.t0 >= self._window_s:
                self._emit(key, w)
                del self._win[key]

    @staticmethod
    def _parse(data):
        if len(data) < frames.HEADER_SIZE:
            return None
        rate, fmt = struct.unpack_from("<II", data, 4)
        length, _type, channels = struct.unpack_from("<III", data, 20)
        if fmt != frames.FLOAT32 or rate <= 0:
            return None
        import numpy as np
        n = min(length, (len(data) - frames.HEADER_SIZE) // 4)
        if n <= 0:
            return None
        return rate, channels or 1, np.frombuffer(data, dtype="<f4", count=n, offset=frames.HEADER_SIZE)

    @staticmethod
    def _close_run(w, length):
        if length >= SILENT_RUN:
            w.silent_runs += 1
            w.silent_total += length
            w.silent_max = max(w.silent_max, length)

    @classmethod
    def _level(cls, w, samples, channels):
        import numpy as np
        mag = np.abs(samples)
        w.sum_sq += float(np.dot(samples, samples))
        w.count += len(samples)
        w.peak = max(w.peak, float(mag.max()))
        w.clipped += int(np.count_nonzero(mag >= CLIP_LEVEL))
        mono = samples[::channels]
        w.frames += len(mono)
        zero = mono == 0.0
        if not zero[0] and w.open_run:
            cls._close_run(w, w.open_run)
            w.open_run = 0
        if not zero.any():
            return
        edges = np.diff(np.concatenate(([0], zero.view(np.int8), [0])))
        for start, end in zip(np.where(edges == 1)[0], np.where(edges == -1)[0]):
            length = int(end - start) + (w.open_run if start == 0 else 0)
            if start == 0:
                w.open_run = 0
            if end == len(zero):
                w.open_run = length          # fortsätter in i nästa block
            else:
                cls._close_run(w, length)

    def _emit(self, key, w):
        if w.tx or w.blocks < 2:
            return
        wall = w.t_last - w.t0
        rate_pct = 100.0 * w.dur_after_first / wall if wall > 0 else 0.0
        rms = math.sqrt(w.sum_sq / w.count) if w.count else 0.0
        self._log("WSJT bridge: audio %s, %.0f s: %d blocks, covers %.1f%% of real time, gaps over %d ms: %d "
                  "(longest interval %d ms), level rms %.1f dBFS peak %.1f dBFS, clipped samples %d, "
                  "silent runs over %d samples: %d (longest %.0f ms, %.2f%% of time)" % (
                      key, wall, w.blocks, rate_pct, int(self._gap_s * 1000), w.gaps, int(w.max_interval * 1000),
                      _dbfs(rms), _dbfs(w.peak), w.clipped, SILENT_RUN, w.silent_runs, w.silent_max / 48.0,
                      100.0 * w.silent_total / max(w.frames, 1)))
