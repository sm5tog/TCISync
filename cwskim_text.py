#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cwskim_text.py - CW-text till makrofönstret från cwskims VFO-ruta (2026-12-12).

Ersätter den egna enkla avkodaren (cw_text.py/cw_decoder.py) som raden använde: cwskims VFO-ruta
(CWK:s avkodningskedja) publicerar sin text på http://127.0.0.1:8781/text (tools/vfo_serve.py i cwskim).
Här hämtas den i en bakgrundstråd (GUI-tråden blockeras aldrig). Ingen ljudström öppnas av TCISync."""

import json
import threading
import time
import urllib.request

URL = "http://127.0.0.1:8781/text"
WF_URL = "http://127.0.0.1:8781/wf?w=%d&h=%d"
WF_H = 48
STALE_S = 5.0


class CwskimTextReader:
    def __init__(self, url=URL, interval=0.4):
        self.url, self.interval = url, interval
        self._data, self._t, self._lock = None, 0.0, threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self.wf_w = 0                     # bredd (px) som makrofönstret vill ha, 0 = inget vattenfall
        self._wf = None                   # (ppm, [(tecken, x, cc)])

    def start(self):
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="cwskim-text", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread = None

    def _loop(self):
        while not self._stop.is_set():
            try:
                with urllib.request.urlopen(self.url, timeout=1.0) as r:
                    d = json.loads(r.read().decode("utf-8"))
                with self._lock:
                    self._data, self._t = d, time.monotonic()
            except Exception:
                pass
            self._fetch_wf()
            self._stop.wait(self.interval)

    def _fetch_wf(self):
        w = self.wf_w
        if not w:
            return
        try:
            with urllib.request.urlopen(self.url.rsplit("/", 1)[0] + "/wf?w=%d&h=%d" % (w, WF_H), timeout=1.0) as r:
                ppm = r.read()
                letters = json.loads(r.headers.get("X-Letters") or "[]") if r.status == 200 and ppm else []
            with self._lock:
                self._wf = (ppm, letters) if ppm else None
        except Exception:
            with self._lock:
                self._wf = None

    def wf(self):
        """(ppm, [(tecken, x, cc)]) eller None."""
        with self._lock:
            return self._wf if self._data is not None and time.monotonic() - self._t <= STALE_S else None

    def rx(self):
        """Mottagaren (0-baserad) som cwskim-rutan lyssnar på, eller None."""
        with self._lock:
            return (self._data or {}).get("rx")

    def qso(self):
        """(anrop, [(tid, nummer)]) på rutans frekvens enligt skimmern."""
        with self._lock:
            d = self._data if self._data is not None and time.monotonic() - self._t <= STALE_S else None
        return ((d or {}).get("call", ""), (d or {}).get("nrs", []))

    def status(self):
        """(text, statusrad eller None)."""
        with self._lock:
            d, t = self._data, self._t
        if d is None or time.monotonic() - t > STALE_S:
            return "", "cwskim VFO window not running"
        if not d.get("ok"):
            return d.get("text", ""), d.get("status") or "no audio"
        return d.get("text", ""), None
