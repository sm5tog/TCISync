#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""macro_text.py - what the text line of a per-receiver macro window shows: CW from cwskim's VFO decoder,
RTTY from cwskim's RTTY decoder (127.0.0.1:8782), otherwise why there is no text. No Qt, no audio."""

import json
import threading
import time
import urllib.parse
import urllib.request

RTTY_URL = "http://127.0.0.1:8782/text"
STALE_S = 5.0
IDLE_S = 3.0               # stop asking for a receiver this long after its window stopped asking
RTTY_MODES = ("DIGL", "DIGU", "RTTY")


class RttyTextReader:
    """Fetches the text for each asked receiver in a background thread; status() never blocks."""

    def __init__(self, url=RTTY_URL, interval=0.25):
        self.url, self.interval = url, interval
        self._queries, self._answers, self._lock = {}, {}, threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def status(self, rx, vfo_hz, mode):
        """(text, status or None) for receiver rx tuned to vfo_hz in mode."""
        with self._lock:
            self._queries[rx] = ((vfo_hz, mode), time.monotonic())
            answer = self._answers.get(rx)
        self._start()
        if answer is None or answer[0] != (vfo_hz, mode) or time.monotonic() - answer[1] > STALE_S:
            return "", "RTTY text: waiting for the RTTY window in cwskim"
        d = answer[2]
        return d.get("text", ""), None if d.get("ok") else "RTTY text: %s" % (d.get("status") or "no text")

    def qso(self, rx):
        """(call, [(time, number)]) of the station on receiver rx's VFO, from the latest answer."""
        with self._lock:
            answer = self._answers.get(rx)
        if answer is None or time.monotonic() - answer[1] > STALE_S:
            return "", []
        return answer[2].get("call", ""), answer[2].get("nrs", [])

    def _start(self):
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="rtty-text", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread = None

    def _loop(self):
        while not self._stop.is_set():
            with self._lock:
                now = time.monotonic()
                asked = [(rx, q) for rx, (q, t) in self._queries.items() if now - t <= IDLE_S]
            for rx, (vfo_hz, mode) in asked:
                url = "%s?%s" % (self.url, urllib.parse.urlencode({"rx": rx, "vfo": vfo_hz, "mode": mode.lower()}))
                try:
                    with urllib.request.urlopen(url, timeout=1.0) as r:
                        d = json.loads(r.read().decode("utf-8"))
                    with self._lock:
                        self._answers[rx] = ((vfo_hz, mode), time.monotonic(), d)
                except Exception:
                    pass
            self._stop.wait(self.interval)


def station(rx, mode, cw, rtty):
    """(call, [(time, number)]) for the window of receiver rx."""
    mode = (mode or "").upper()
    if mode == "CW" and cw.rx() == rx:
        return cw.qso()
    if mode in RTTY_MODES:
        return rtty.qso(rx)
    return "", []


def line(rx, mode, vfo_hz, cw, rtty):
    """(text, status or None) for the window of receiver rx (0 = RX1). cw is a CwskimTextReader."""
    mode = (mode or "").upper()
    if mode == "CW":
        cw.start()
        listens = cw.rx()
        if listens is None:
            return cw.status()[0], "CW text: %s" % (cw.status()[1] or "waiting")
        text, status = cw.status()
        if listens != rx:          # the decoder follows the ear, the window follows its own receiver: show the text and say whose it is
            return text, "CW text from RX%d (follows the ear)%s" % (listens + 1, ": %s" % status if status else "")
        return text, ("CW text: %s" % status) if status else None
    if mode in RTTY_MODES and vfo_hz:
        return rtty.status(rx, int(vfo_hz), mode)
    return "", "RX%d is in %s: no text" % (rx + 1, mode or "?")
