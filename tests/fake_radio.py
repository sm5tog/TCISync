# -*- coding: utf-8 -*-
"""Fake radio and helpers for the tests."""
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ws_server import WsServer


def block(typ, rx, n=8, rate=48000):
    head = struct.pack("<8I", rx, rate, 3, 0, 0, n, typ, 2) + b"\0" * 32
    return head + b"\x01" * (n * 4)


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class FakeRadio:
    def __init__(self, name, extra_hello=()):
        self.name = name
        self.extra_hello = list(extra_hello)
        self.texts = []
        self.binaries = []
        self.conns = []
        self.server = WsServer("127.0.0.1", 0, self._serve)
        self.server.start()
        self.port = self.server._srv.getsockname()[1]

    def _serve(self, conn):
        self.conns.append(conn)
        for t in ["protocol:ExpertSDR3,2.1;", "device:%s;" % self.name] + self.extra_hello + ["ready;"]:
            conn.send_text(t)
        try:
            while True:
                m = conn.recv()
                (self.binaries if isinstance(m, bytes) else self.texts).append(m)
        except (ConnectionError, OSError):
            pass

    def emit(self, data):
        for c in self.conns:
            try:
                (c.send_binary if isinstance(data, bytes) else c.send_text)(data)
            except OSError:                                  # stängd äldre anslutning (radion tappade länken)
                pass

    def stop(self):
        self.server.stop()
