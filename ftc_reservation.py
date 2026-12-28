#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ftc_reservation.py - which radios the FTC TX guard has reserved or blocked.

One responsibility: read the guard's state in a background thread and say whether a new transmission may start on a
radio. It answers from memory, never waits, never stops anything and never sends a command to a radio. When the guard
cannot be reached nothing is blocked. The same file is used by TCISync, stationhub and the SPE tuner."""
import json
import socket
import threading
import time

PORT = 47631
RETRY_S = 2.0       # between connection attempts
POLL_S = 1.0        # how often the guard is asked, so that a frozen guard is noticed
SILENT_S = 3.0      # no answer for this long: the guard is gone


def _address(host, port):
    host = str(host).lower()
    return ("127.0.0.1" if host in ("localhost", "::1") else host), int(port)


def starts_transmission(command):
    """True for one TCI command (without ';') that would put a transmitter on the air. Stop commands are False."""
    name, _, rest = command.strip().partition(":")
    name = name.upper()
    if name in ("CW_MACROS", "CW_MSG"):
        return True
    args = rest.split(",")
    return name in ("TRX", "TUNE", "KEYER") and len(args) >= 2 and args[1].strip().lower() == "true"


class Reservations:
    def __init__(self, port=PORT, log=None):
        self.port = port
        self._log = log or (lambda _t: None)
        self._radios = {}           # (host, port) -> (owner or None, fault or None), replaced as a whole
        self._stop = threading.Event()
        self._thread = None
        self._told = set()
        self.connected = False

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name="ftc-reservation")
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(POLL_S + 1)

    def _once(self, key, text):
        if key not in self._told:
            self._told.add(key)
            self._log(text)

    def blocked(self, host, port):
        """None when a new transmission may start, else the reason."""
        radios = self._radios
        entry = radios.get(_address(host, port))
        if entry is None:
            if radios:
                self._once(_address(host, port), "TX guard: radio %s:%s is unknown to the guard, not protected"
                           % (host, port))
            return None
        owner, fault = entry
        if owner:
            return "reserved by %s" % owner
        if fault:
            return "blocked after a fault: %s" % fault
        return None

    def allowed(self, host, port, text):
        """(text without the commands that may not be sent now, reason or None). Stop commands always pass."""
        reason = self.blocked(host, port)
        if reason is None:
            return text, None
        parts = [p for p in text.split(";") if p.strip()]
        kept = [p for p in parts if not starts_transmission(p)]
        if len(kept) == len(parts):
            return text, None
        return "".join(p + ";" for p in kept), reason

    def _run(self):
        while not self._stop.is_set():
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=POLL_S) as sock:
                    self._follow(sock)
            except (OSError, ValueError):
                pass
            if self.connected:
                self._log("TX guard lost - transmitting is not blocked")
            elif not self._stop.is_set():
                self._once("gone", "TX guard not reachable - transmitting is not blocked")
            self.connected, self._radios = False, {}
            self._stop.wait(RETRY_S)

    def _follow(self, sock):
        sock.sendall(b'{"op":"watch"}\n')
        sock.settimeout(0.2)
        buffer, heard, asked = b"", time.monotonic(), 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now - asked >= POLL_S:
                asked = now
                sock.sendall(b'{"op":"status"}\n')
            if now - heard > SILENT_S:
                return
            try:
                data = sock.recv(4096)
            except socket.timeout:
                continue
            if not data:
                return
            heard, buffer = now, buffer + data
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                message = json.loads(line)
                if message.get("event") == "radio":
                    radios = dict(self._radios)
                    radios[_address(message["host"], message["port"])] = (message.get("reserved"),
                                                                          message.get("blocked"))
                    self._radios = radios
                    if not self.connected:
                        self.connected = True
                        self._told.discard("gone")
                        self._log("TX guard connected")
