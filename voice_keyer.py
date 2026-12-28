#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""voice_keyer.py - voice macros: plays a wav file on the TX radio over TCI.

One responsibility: send a recorded wav file as transmit audio. Which file and
when is decided by EncoderRouter.play_macro (CW text in CW, wav in SSB).

TCI mechanism (tci_protocol.txt §3.4 and TRX): TRX:rx,true,tci makes ExpertSDR3
take the TX audio from TCI. The radio then sends TX_CHRONO blocks and the client
answers each with a TX_AUDIO_STREAM block of the same length, sample rate and
format (same answer pattern as WSJT-X's TCITransceiver). When the file is done,
TRX:rx,false releases the transmitter.

AUDIO_START is sent for the receiver before TRX (the radio sent no TX_CHRONO
when AUDIO_START came after TRX, 2026-12-03), and AUDIO_STOP afterwards. Both are
skipped if another part of the program (for example the CW text reader) already streams audio
from that receiver.
"""

import os
import struct
import threading
import time

import numpy as np

import tci_frames as frames

INT16 = 0
INT32 = 2
FLOAT32 = 3

AUDIO_LEAD_S = 0.1       # AUDIO_START this long before TRX (WSJT-X starts audio long before PTT)
CHRONO_GIVE_UP_S = 2.0   # no TX_CHRONO at all after this: give up and release TX
TAIL_S = 0.15            # silence after the file before TX is released
LIVE_RATE = 12000        # microphone audio from the remote page: mono int16
LIVE_IDLE_S = 1.2        # PTT guard: no microphone audio for this long releases TX
LIVE_MAX_S = 60.0        # PTT guard: longest microphone transmission
LIVE_BUFFER = LIVE_RATE * 3

_HEADER = struct.Struct("<16I")


def read_wav(path):
    """(mono float32 samples -1..1, sample rate). Reads the chunks itself, because
    recordings written as a stream can have size 0 in the RIFF and data headers
    (the Python wave module refuses those). PCM 16/24/32 bit and float32."""
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError("not a wav file")
    pos = 12
    fmt = None
    data = None
    while pos + 8 <= len(raw):
        cid = raw[pos:pos + 4]
        size = struct.unpack_from("<I", raw, pos + 4)[0]
        body = pos + 8
        if cid == b"fmt ":
            fmt = struct.unpack_from("<HHIIHH", raw, body)
        elif cid == b"data":
            end = body + size if 0 < size <= len(raw) - body else len(raw)
            data = raw[body:end]
            break
        pos = body + size + (size & 1)
    if fmt is None or data is None:
        raise ValueError("wav file without fmt or data chunk")
    tag, channels, rate, _byte_rate, _align, bits = fmt
    channels = max(1, channels)
    if tag == 3 and bits == 32:
        x = np.frombuffer(data[:len(data) // 4 * 4], dtype="<f4").astype(np.float32)
    elif bits == 16:
        x = np.frombuffer(data[:len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    elif bits == 32:
        x = np.frombuffer(data[:len(data) // 4 * 4], dtype="<i4").astype(np.float32) / 2147483648.0
    elif bits == 24:
        b = np.frombuffer(data[:len(data) // 3 * 3], dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v & 0x800000, v - 0x1000000, v)
        x = v.astype(np.float32) / 8388608.0
    else:
        raise ValueError("unsupported wav format (tag %d, %d bit)" % (tag, bits))
    n = len(x) // channels * channels
    x = x[:n].reshape(-1, channels).mean(axis=1) if channels > 1 else x[:n]
    return np.ascontiguousarray(x, dtype=np.float32), rate


PEAK = 0.95              # peak level after processing
COMP_THRESHOLD_DB = -24.0
COMP_RATIO = 3.0
COMP_KNEE_DB = 6.0
COMP_FRAME_S = 0.010     # level is measured in 10 ms frames
COMP_ATTACK_S = 0.005
COMP_RELEASE_S = 0.100
MAKEUP_DB = 6.0          # gain after the compressor; the limiter keeps the peaks at PEAK
LIMIT_RELEASE_S = 0.050


def process(x, rate):
    """More punch for a recorded voice macro: normalize, compress (soft knee), normalize
    the peak to PEAK again. Done once per file (cached), not per press."""
    x = np.asarray(x, dtype=np.float32)
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak <= 1e-6:
        return x
    x = x / peak
    n = max(1, int(rate * COMP_FRAME_S))
    frames = -(-len(x) // n)
    padded = np.zeros(frames * n, dtype=np.float32)
    padded[:len(x)] = x
    rms = np.sqrt(np.mean(padded.reshape(frames, n) ** 2, axis=1) + 1e-12)
    level = 20 * np.log10(rms)
    att = np.exp(-COMP_FRAME_S / COMP_ATTACK_S)
    rel = np.exp(-COMP_FRAME_S / COMP_RELEASE_S)
    env = np.empty(frames)
    e = level[0]
    for i, v in enumerate(level):          # a few hundred frames, cheap
        c = att if v > e else rel
        e = c * e + (1 - c) * v
        env[i] = e
    over = env - COMP_THRESHOLD_DB
    half = COMP_KNEE_DB / 2
    slope = 1.0 / COMP_RATIO - 1.0
    gain_db = np.where(over <= -half, 0.0,
                       np.where(over >= half, slope * over,
                                slope * (over + half) ** 2 / (2 * COMP_KNEE_DB)))
    centers = (np.arange(frames) + 0.5) * n
    g = np.interp(np.arange(len(x)), centers, 10 ** (gain_db / 20)).astype(np.float32)
    y = x * g
    y = y * (PEAK / float(np.max(np.abs(y))))
    return _limit(y * 10 ** (MAKEUP_DB / 20), rate)


def _limit(y, rate):
    """Peak limiter: 1 ms frames, gain taken from the frame and its neighbours (lookahead),
    release LIMIT_RELEASE_S. Hard clip at PEAK only as a last safety net."""
    n = max(1, int(rate * 0.001))
    frames = -(-len(y) // n)
    padded = np.zeros(frames * n, dtype=np.float32)
    padded[:len(y)] = np.abs(y)
    pk = padded.reshape(frames, n).max(axis=1)
    pk = np.maximum(pk, np.maximum(np.r_[pk[1:], 0], np.r_[0, pk[:-1]]))
    want = np.minimum(1.0, PEAK / np.maximum(pk, 1e-9))
    rel = np.exp(-0.001 / LIMIT_RELEASE_S)
    g = np.empty(frames)
    cur = 1.0
    for i, w in enumerate(want):           # a few thousand frames, cheap
        cur = w if w < cur else rel * cur + (1 - rel) * w
        g[i] = cur
    centers = (np.arange(frames) + 0.5) * n
    gs = np.interp(np.arange(len(y)), centers, g)
    return np.clip(y * gs, -PEAK, PEAK).astype(np.float32)


def resample(x, src_rate, dst_rate):
    if src_rate == dst_rate or len(x) == 0:
        return x
    n = int(round(len(x) * dst_rate / float(src_rate)))
    t = np.arange(n, dtype=np.float64) * (src_rate / float(dst_rate))
    return np.interp(t, np.arange(len(x)), x).astype(np.float32)


def encode(mono, channels, fmt):
    """Mono float block -> sample bytes in the radio's format, channels interleaved."""
    if channels > 1:
        mono = np.repeat(mono, channels)
    if fmt == INT16:
        return (np.clip(mono, -1, 1) * 32767).astype("<i2").tobytes()
    if fmt == INT32:
        return (np.clip(mono, -1, 1) * 2147483647).astype("<i4").tobytes()
    return mono.astype("<f4").tobytes()


class VoiceKeyer:
    """play(path) starts a playback in its own thread, abort() stops it. Only one at a
    time: play() while a playback runs stops the running one (press again = stop)."""

    def __init__(self, links, get_target, log=None, audio_in_use=None, monitor=None):
        """links: {radio_key: TciLink}. get_target() -> (radio_key, rx, radio name).
        audio_in_use(radio_key, rx) -> True if someone else uses that audio stream.
        monitor: local playback (Sidetone.play_samples/stop_samples), started at the
        first TX_CHRONO so that it follows the transmission."""
        self._monitor = monitor
        self.refusal = lambda _radio_key: None     # reason why the radio may not start sending, else None
        self.links = links
        self._get_target = get_target
        self._log = log or (lambda _t: None)
        self._audio_in_use = audio_in_use or (lambda _k, _r: False)
        self._lock = threading.Lock()
        self._cache = {}          # path -> (mtime, samples, rate)
        self._play = None         # running playback (dict), None when idle

    @property
    def active(self):
        return self._play is not None

    def stop(self):
        self.abort()

    def abort(self):
        with self._lock:
            p = self._play
        if p is not None:
            p["aborted"] = True
            p["done"].set()

    def _refused(self, target):
        key = (target or self._get_target())[0]
        reason = self.refusal(key)
        if reason:
            self._log("Not sending: %s" % reason)
        return bool(reason)

    def play(self, path, target=None):
        """target: (radio_key, rx, radio name), None = get_target() (the TX cell)."""
        if self.active:
            self.abort()
            return
        if self._refused(target):
            return
        threading.Thread(target=self._run, args=(path, target), daemon=True).start()

    def play_samples(self, x, rate, label, target):
        """Sends generated audio (RTTY) the same way as a voice file, without processing."""
        if self.active:
            self.abort()
            return
        if self._refused(target):
            return
        threading.Thread(target=self._run, args=(label, target, (x, rate)), daemon=True).start()

    def extend(self, x, rate, target, keep):
        """Replaces the running generated audio by x, whose first keep samples are what was queued before (same
        phase), so that the new part follows without a break. False if nothing suitable is running."""
        with self._lock:
            p = self._play
            if (p is None or not p["generated"] or p["done"].is_set() or p["rate"] != rate
                    or (p["key"], p["rx"]) != tuple(target[:2])):
                return False
            if p["out"] is not None:
                p["out"] = resample(x, rate, p["out_rate"])
                p["pos"] = min(p["pos"], int(keep * p["out_rate"] / float(rate)))
                p["tail"] = 0
            p["x"] = x
        more = getattr(self._monitor, "extend_samples", None)
        if more is not None:
            more(x, rate, keep)
        return True

    def start_live(self, target):
        """Microphone transmission, fed by feed_live(). False if something is already playing."""
        if self.active or self._refused(target):
            return False
        empty = np.zeros(0, dtype=np.float32)
        self._live = empty
        self._fed = time.monotonic()
        threading.Thread(target=self._run, args=("microphone", target, (empty, LIVE_RATE), True), daemon=True).start()
        return True

    def feed_live(self, x):
        """Adds microphone samples (float32, LIVE_RATE). False if no microphone transmission is running."""
        with self._lock:
            if self._play is None or not self._play.get("live"):
                return False
            self._live = np.concatenate([self._live, x])[-LIVE_BUFFER:]
            self._fed = time.monotonic()
        return True

    @property
    def live(self):
        p = self._play
        return p is not None and bool(p.get("live"))

    def duration(self, path):
        """Length of the (processed) file in seconds. Loads and caches the file."""
        x, rate = self._load(path)
        return len(x) / float(rate)

    # ----- inside the thread -------------------------------------------------
    def _load(self, path):
        mtime = os.path.getmtime(path)
        hit = self._cache.get(path)
        if hit is not None and hit[0] == mtime:
            return hit[1], hit[2]
        x, rate = read_wav(path)
        x = process(x, rate)
        self._cache[path] = (mtime, x, rate)
        return x, rate

    def _run(self, path, target=None, samples=None, live=False):
        name = os.path.basename(path)
        kind = "Microphone" if live else "Voice macro" if samples is None else "RTTY"
        try:
            x, rate = samples or self._load(path)
        except Exception as e:
            self._log("Voice macro: cannot read %s: %s" % (path, e))
            return
        key, rx, radio_name = target or self._get_target()
        link = self.links.get(key)
        if link is None:
            self._log("Voice macro: no connection to %s" % radio_name)
            return
        p = {"key": key, "rx": rx, "x": x, "rate": rate, "pos": 0, "out": None,
             "out_rate": None, "tail": 0, "chrono": 0, "aborted": False, "done": threading.Event(),
             "generated": samples is not None and not live, "live": live}

        def on_raw(_key, msg):
            if isinstance(msg, bytes):
                self._on_chrono(p, link, msg)

        with self._lock:
            if self._play is not None:
                return
            self._play = p
        started_audio = False
        link.raw_listeners.append(on_raw)
        try:
            if not self._audio_in_use(key, rx):
                link.send("AUDIO_START:%d;" % rx)
                started_audio = True
                p["done"].wait(AUDIO_LEAD_S)
            link.send("TRX:%d,true,tci;" % rx)
            self._log("%s: %s (%.1f s, sending on %s RX%d)"
                      % (kind, name, len(x) / float(rate), radio_name, rx + 1))
            t0 = time.monotonic()
            while not p["done"].wait(0.1):
                elapsed = time.monotonic() - t0
                if p["chrono"] == 0 and elapsed > CHRONO_GIVE_UP_S:
                    self._log("Voice macro: no TX_CHRONO from %s, stopped" % radio_name)
                    break
                if live:
                    if time.monotonic() - self._fed > LIVE_IDLE_S or elapsed > LIVE_MAX_S:
                        self._log("Microphone: PTT released by the guard")
                        break
                elif elapsed > len(p["x"]) / float(rate) + CHRONO_GIVE_UP_S + 1.0:     # x grows when queued
                    break
        finally:
            if on_raw in link.raw_listeners:
                link.raw_listeners.remove(on_raw)
            link.send("TRX:%d,false;" % rx)
            if started_audio and not self._audio_in_use(key, rx):
                link.send("AUDIO_STOP:%d;" % rx)
            if self._monitor is not None and not live and (p["aborted"] or p["chrono"] == 0):
                self._monitor.stop_samples()
            with self._lock:
                self._play = None
            self._log("Voice macro: done")

    def _on_chrono(self, p, link, msg):
        if frames.stream_type(msg) != frames.TX_CHRONO or frames.receiver(msg) != p["rx"]:
            return
        if p["done"].is_set():
            return
        h = list(_HEADER.unpack_from(msg, 0))
        rate, fmt, length, channels = h[1], h[2], h[5], max(1, h[7])
        with self._lock:                                  # extend() replaces the audio from the GUI thread
            self._send_chunk(p, link, h, rate, fmt, length, channels)

    def _send_chunk(self, p, link, h, rate, fmt, length, channels):
        if p.get("live"):
            n = length // channels
            need = int(round(n * LIVE_RATE / float(rate)))
            got, self._live = self._live[:need], self._live[need:]
            got = np.concatenate([got, np.zeros(need - len(got), dtype=np.float32)])
            chunk = np.interp(np.arange(n) * LIVE_RATE / float(rate), np.arange(need), got).astype(np.float32)
            p["chrono"] += 1
            h[6] = frames.TX_AUDIO_STREAM
            h[3] = 0
            h[4] = 0
            link.send_binary(_HEADER.pack(*h) + encode(chunk, channels, fmt))
            return
        if p["out_rate"] != rate:
            p["pos"] = int(p["pos"] * rate / float(p["out_rate"])) if p["out_rate"] else 0
            p["out"] = resample(p["x"], p["rate"], rate)
            p["out_rate"] = rate
        p["chrono"] += 1
        if p["chrono"] == 1 and self._monitor is not None:
            self._monitor.play_samples(p["x"], p["rate"])
        n = length // channels
        out = p["out"]
        chunk = out[p["pos"]:p["pos"] + n]
        p["pos"] += n
        if len(chunk) < n:
            chunk = np.concatenate([chunk, np.zeros(n - len(chunk), dtype=np.float32)])
            p["tail"] += n
            if p["tail"] >= TAIL_S * rate:
                p["done"].set()
        h[6] = frames.TX_AUDIO_STREAM
        h[3] = 0
        h[4] = 0
        link.send_binary(_HEADER.pack(*h) + encode(chunk, channels, fmt))
