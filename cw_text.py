#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cw_text.py - RX-ljud från en mottagare till CwDecoder (makrofönstrets CW-textrad).

CwTextReader.set_target((radio_key, rx)) startar ljudströmmen (AUDIO_START) för den
mottagaren på TCISyncs befintliga radiolänk, set_target(None) stoppar den. Ramarna
läggs i en kö från länkens lästråd (som aldrig blockeras) och avkodas i en egen tråd.
AUDIO_SAMPLERATE ändras aldrig (anslutningen delas med WSJT-bron); takt och format läses
ur varje rams header.

Egen sändning är ett driftläge (global regel 61): medan radion rapporterar trx/tune
pausas avkodningen och ljudvakten, ingen AUDIO_START skickas om under sändning.
Ljudvakten: inget ljud på 3 s utan sändning ger en ny AUDIO_START (WSJT-bron eller ett
röstmakro kan ha stoppat strömmen för samma mottagare).
"""

import queue
import struct
import threading
import time

import numpy as np

import tci_frames as frames
from bridge_router import split_commands
from cw_decoder import CwDecoder

AUDIO_WATCHDOG_S = 3.0
MAX_QUEUE = 200
_HDR = struct.Struct("<8I")
_FMT = {0: ("<i2", 32768.0), 2: ("<i4", 2147483648.0), 3: ("<f4", 1.0)}


def parse_rx_audio(buf):
    """(rx, sample_rate, mono float32) för ett RX-ljudblock, annars None."""
    if len(buf) < frames.HEADER_SIZE:
        return None
    rx, sr, fmt, _codec, _crc, length, typ, ch = _HDR.unpack_from(buf)
    if typ != frames.RX_AUDIO_STREAM or fmt not in _FMT or sr <= 0:
        return None
    dt, scale = _FMT[fmt]
    n = min(length, (len(buf) - frames.HEADER_SIZE) // np.dtype(dt).itemsize)
    x = np.frombuffer(buf, dtype=dt, count=n, offset=frames.HEADER_SIZE).astype(np.float32) / scale
    ch = max(1, ch)
    if ch > 1:
        x = x[: len(x) // ch * ch].reshape(-1, ch).mean(axis=1)
    return rx, sr, x


class CwTextReader:
    def __init__(self, links, audio_in_use=None, log=None):
        self.links = links
        self.audio_in_use = audio_in_use or (lambda _k, _r: False)
        self._log = log or (lambda _t: None)
        self.decoder = CwDecoder()
        self.target = None
        self._lock = threading.Lock()
        self._q = queue.Queue()
        self._tx = set()              # {("TRX"|"TUNE", rx)} som mål-radion rapporterar som sändande
        self._last_audio = 0.0
        self._last_start = 0.0
        self._thread = None
        self._stop = threading.Event()

    # ----- mål ----------------------------------------------------------------------
    def set_target(self, cell):
        """cell = (radio_key, rx) eller None. Byte nollställer avkodaren men inte texten."""
        with self._lock:
            if cell == self.target:
                return
            old, self.target = self.target, cell
            self._tx = set()
            self._last_audio = 0.0
        if old is not None:
            link = self.links.get(old[0])
            if link is not None:
                if self._on_raw in link.raw_listeners:
                    link.raw_listeners.remove(self._on_raw)
                if self._on_connected in link.connect_listeners:
                    link.connect_listeners.remove(self._on_connected)
                if not self.audio_in_use(*old):
                    link.send("AUDIO_STOP:%d;" % old[1])
        self._drain()
        self.decoder.reset()
        if cell is None:
            return
        link = self.links.get(cell[0])
        if link is None:
            return
        link.raw_listeners.append(self._on_raw)
        link.connect_listeners.append(self._on_connected)
        self._start_audio()
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="cw-text", daemon=True)
            self._thread.start()

    def stop(self):
        self.set_target(None)
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def status(self):
        """(text, statusrad eller None). Statusraden ersätter texten tills ljud kommit."""
        if self.target is None:
            return self.decoder.text, None
        if self.transmitting:
            return self.decoder.text, None
        if not self._last_audio:
            return self.decoder.text, "waiting for audio"
        return self.decoder.text, None

    @property
    def transmitting(self):
        return bool(self._tx)

    # ----- länkens lästråd: bara kö och tillstånd, inget arbete ----------------------
    def _on_raw(self, radio_key, msg):
        cell = self.target
        if cell is None or radio_key != cell[0]:
            return
        if isinstance(msg, bytes):
            if (frames.stream_type(msg) == frames.RX_AUDIO_STREAM
                    and frames.receiver(msg) == cell[1] and self._q.qsize() < MAX_QUEUE):
                self._q.put(msg)
            return
        for name, args in split_commands(msg):
            n = name.upper()
            if n in ("TRX", "TUNE") and len(args) >= 2:
                key = (n, args[0])
                if args[1].lower() == "true":
                    self._tx.add(key)
                else:
                    self._tx.discard(key)

    def _on_connected(self, radio_key, _number):
        """Ny anslutning till radion: den har ingen ljudström, starta om."""
        cell = self.target
        if cell is not None and radio_key == cell[0]:
            self._tx = set()
            self._start_audio()

    # ----- avkodningstråden ---------------------------------------------------------
    def _start_audio(self):
        cell = self.target
        link = self.links.get(cell[0]) if cell else None
        if link is not None:
            link.send("AUDIO_START:%d;" % cell[1])
            self._last_start = time.monotonic()

    def _drain(self):
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                return

    def _loop(self):
        was_tx = False
        while not self._stop.is_set():
            try:
                buf = self._q.get(timeout=0.5)
            except queue.Empty:
                buf = None
            now = time.monotonic()
            tx = self.transmitting
            if tx:
                was_tx = True
                continue                      # egen sändning: inget avkodas, ingen ljudvakt
            if was_tx:
                was_tx = False
                self.decoder.reset()          # nivåerna efter sändningen mäts om
                self._last_start = now        # vakten räknar tystnaden från sändningens slut
            if buf is not None:
                p = parse_rx_audio(buf)
                if p is not None:
                    self._last_audio = now
                    try:
                        self.decoder.feed(p[2], p[1])
                    except Exception as e:
                        self._log("CW text: decoder error: %s" % e)
                        self.decoder.reset()
                continue
            if (self.target is not None and now - max(self._last_audio, self._last_start)
                    > AUDIO_WATCHDOG_S):
                self._start_audio()
