#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qso.py - the QSO in a macro window: call, received number and own serial, macro placeholders, the ADIF record
and sending it to Log4OM (UDP ADIF_MESSAGE, default port 2236, the same way stationhub and JTSpots log).
No Qt, no TCI."""

import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

PROCESS = "L4ONG.exe"
DUP_S = 60.0               # the same call, band and mode again within this is not logged twice
MOVE_HZ = 100              # the VFO moved more than this: another station, start over
RECENT_S = 30.0            # received numbers older than this are ignored before the QSO has started
AFTER_LOCK_S = 6.0         # a decode window that ends this soon after our first macro still holds older text
CALL_RE = re.compile(r"^[A-Z0-9]+(/[A-Z0-9]+)*$")
_PLACEHOLDER = re.compile(r"\[([A-Z]+)\]")

BANDS = (("160m", 1.8, 2.0), ("80m", 3.5, 4.0), ("60m", 5.06, 5.45), ("40m", 7.0, 7.3), ("30m", 10.1, 10.15),
         ("20m", 14.0, 14.35), ("17m", 18.068, 18.168), ("15m", 21.0, 21.45), ("12m", 24.89, 24.99),
         ("10m", 28.0, 29.7), ("6m", 50.0, 54.0))


def fill(text, mycall="", call="", nr=""):
    """(text to send, save, clear, needs call). [MYCALL] [CALL] [EXCH] are replaced, [SAVE] and [CLEAR] are
    actions, anything else in brackets is removed."""
    names = set(_PLACEHOLDER.findall(text))
    values = {"MYCALL": mycall, "CALL": call, "EXCH": "599-%s" % nr if nr else "599"}
    out = _PLACEHOLDER.sub(lambda m: values.get(m.group(1), ""), text)
    return " ".join(out.split()), "SAVE" in names, "CLEAR" in names, "CALL" in names


NO_SERIAL = "no serial: only 599 is sent"


def next_nr(nr):
    return "%03d" % (int(nr) + 1) if nr.isdigit() else nr


def pick_nr(nrs, since):
    """The received number: the most common of the last four heard since `since`, the latest on a tie."""
    recent = [n for t, n in nrs if t >= since][-4:]
    return max(reversed(recent), key=recent.count) if recent else ""


class Qso:
    """One window's current QSO. Call and received number follow the skimmer until the first macro locks the call;
    text typed by the operator is never overwritten."""

    def __init__(self):
        self.vfo = None
        self.logged = ""                    # not filled in again until another call is heard
        self.floor = 0.0                    # numbers heard before this belong to the logged QSO
        self.clear()

    def done(self, now):
        """The QSO is logged: empty the row."""
        self.logged, self.floor = self.call, now
        self.clear()

    def clear(self):
        self.call, self.rcvd = "", ""
        self.locked = None                  # time of the first macro of this QSO
        self.typed_call = self.typed_rcvd = False

    def update(self, vfo_hz, auto_call, nrs, now):
        if vfo_hz and self.vfo and abs(vfo_hz - self.vfo) > MOVE_HZ:
            self.logged = ""
            self.clear()
        if vfo_hz:
            self.vfo = vfo_hz
        if auto_call and auto_call != self.logged:
            self.logged = ""
        if auto_call == self.logged:
            auto_call = ""
        if not self.typed_call and self.locked is None:
            self.call = auto_call or ""
        if not self.typed_rcvd:
            since = max(self.floor, now - RECENT_S) if self.locked is None else self.locked + AFTER_LOCK_S
            found = pick_nr(nrs or [], since)
            if found or self.locked is None:
                self.rcvd = found

    def type_call(self, text):
        self.call = text.strip().upper()
        self.typed_call = bool(self.call)
        self.locked = None if not self.call else self.locked

    def type_rcvd(self, text):
        self.rcvd = text.strip().upper()
        self.typed_rcvd = bool(self.rcvd)

    def lock(self, now):
        if self.call and self.locked is None:
            self.locked = now


class TxLog:
    """What one macro window has sent, placed in the received text where it happened. The received text belongs to
    the decoder (it grows at the end and is cut at the front), so each sent line remembers the text before it."""

    ANCHOR, KEEP = 24, 20

    def __init__(self):
        self.entries, self.last, self.vfo = [], "", None

    def tune(self, hz):
        """A moved VFO is another station: the received text starts over, and so do the sent lines."""
        if self.vfo is not None and abs(hz - self.vfo) > 50:
            self.entries, self.last = [], ""
        self.vfo = hz

    def sent(self, text, seconds, when, now):
        e = self.entries[-1] if self.entries else None
        if e and now < e["until"] and not e["stopped"]:        # queued onto the running transmission
            e["text"], e["until"] = e["text"] + " " + text, e["until"] + seconds
            return
        self.entries.append({"text": text, "stamp": when.strftime("%H:%Mz"), "until": now + seconds, "stopped": False,
                             "anchor": self.last[-self.ANCHOR:], "pos": len(self.last)})
        del self.entries[:-self.KEEP]

    def stop(self, now):
        for e in self.entries:
            if now < e["until"]:
                e["until"], e["stopped"] = now, True

    def _place(self, text, e):
        """Index in text where the sent line belongs."""
        anchor = e["anchor"]
        if not anchor:
            return 0
        for cut in range(min(17, max(1, len(anchor) - 5))):    # the last letters may have been revised
            for lead in range(max(1, len(anchor) - cut - 5)):  # the first ones may have been cut off
                part = anchor[lead:len(anchor) - cut]
                i = text.rfind(part, 0, e["pos"] + 8)          # the text only moves left, so never a later repeat
                if i >= 0:
                    e["pos"] = min(len(text), i + len(part) + cut)
                    return e["pos"]
        return 0 if text and e["pos"] <= 2 * len(anchor) else min(e["pos"], len(text))

    def merge(self, text):
        """The received text with the sent lines in it, each on a line of its own starting with >>."""
        self.last = text
        out, start = [], 0
        for e in self.entries:
            pos = max(start, self._place(text, e))
            out.append(text[start:pos].strip())
            out.append(">> %s %s%s" % (e["stamp"], e["text"], "  [stopped]" if e["stopped"] else ""))
            start = pos
        out.append(text[start:].strip())
        return "\n".join(p for p in out if p)


def band_of(hz):
    mhz = hz / 1e6
    return next((name for name, lo, hi in BANDS if lo <= mhz <= hi), None)


def _field(name, value):
    return "<%s:%d>%s" % (name, len(str(value).encode("utf-8")), value)


def build_adif(call, when, hz, mode, mycall, grid="", stx="", srx="", rst_sent="", rst_rcvd=""):
    """ADIF record for Log4OM. ValueError on a bad call or a frequency outside the bands."""
    if not CALL_RE.match(call) or not 3 <= len(call) <= 20:
        raise ValueError("bad callsign %r" % call)
    band = band_of(hz)
    if band is None:
        raise ValueError("frequency outside the bands")
    date, clock = when.strftime("%Y%m%d"), when.strftime("%H%M%S")
    parts = [("CALL", call), ("QSO_DATE", date), ("TIME_ON", clock), ("QSO_DATE_OFF", date), ("TIME_OFF", clock),
             ("FREQ", "%.6f" % (hz / 1e6)), ("BAND", band), ("MODE", mode), ("RST_SENT", rst_sent or "599"),
             ("RST_RCVD", rst_rcvd or "599")]
    for name, value in (("STX", stx), ("SRX", srx)):
        if value.isdigit():
            parts.append((name, str(int(value))))
    if grid:
        parts.append(("MY_GRIDSQUARE", grid.upper()))
    parts += [("STATION_CALLSIGN", mycall), ("OPERATOR", mycall), ("QSO_COMPLETE", "Y")]
    return "".join(_field(n, v) for n, v in parts) + "<EOR>"


def _running(name=PROCESS):
    if sys.platform != "win32":
        return True
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq %s" % name, "/NH"], capture_output=True, text=True,
                         timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return name.lower() in out.lower()


class QsoLog:
    """Writes every record to a local ADIF file (kept even if Log4OM is closed, UDP gives no answer) and sends it
    to Log4OM in a background thread. Also answers "worked before" from that file."""

    def __init__(self, path, port=2236, running=_running):
        self.path, self.port, self.running = path, port, running
        self.status = ""
        self._seen = set()
        self._recent = {}                  # (call, band, mode) -> time logged now
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    self._remember(line)
        except OSError:
            pass

    def _remember(self, record):
        f = dict(re.findall(r"<(CALL|BAND|MODE):\d+>([^<\r\n]+)", record))
        if "CALL" in f:
            self._seen.add((f["CALL"], f.get("BAND"), f.get("MODE")))

    def worked(self, call, hz, mode):
        return (call, band_of(hz), mode) in self._seen

    def save(self, adif, label):
        f = dict(re.findall(r"<(CALL|BAND|MODE):\d+>([^<\r\n]+)", adif))
        key = (f.get("CALL"), f.get("BAND"), f.get("MODE"))
        if now() - self._recent.get(key, -DUP_S) < DUP_S:
            self.status = "%s NOT logged again (already logged)" % label
            return None
        self._recent[key] = now()
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(adif + "\n")
        self._remember(adif)
        self.status = "Logging %s ..." % label
        t = threading.Thread(target=self._send, args=(adif, label), name="qso-log", daemon=True)
        t.start()
        return t

    def _send(self, adif, label):
        try:
            if not self.running():
                self.status = "%s NOT in Log4OM (not running), saved in %s" % (label, os.path.basename(self.path))
                return
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.sendto(adif.encode("utf-8"), ("127.0.0.1", self.port))
            self.status = "Logged %s" % label
        except Exception as e:
            self.status = "%s NOT in Log4OM: %s" % (label, type(e).__name__)


def utc_now():
    return datetime.now(timezone.utc)


def now():
    return time.time()
