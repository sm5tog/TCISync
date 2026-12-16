# -*- coding: utf-8 -*-
"""Sync pairs the local radio's RX2 with the remote radio's RX1."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sync  # noqa: E402


class Link:
    def __init__(self):
        self.sent = []

    def send(self, text):
        self.sent.append(text)


def make(local_rx_count=2):
    radios = [types.SimpleNamespace(key="local", rx_count=local_rx_count),
              types.SimpleNamespace(key="remote", rx_count=1)]
    links = {"local": Link(), "remote": Link()}
    s = sync.Sync(types.SimpleNamespace(radios=radios, sync_mode=True), links)
    s.sync_vfob = s.sync_rit = s.sync_filter = True
    return s, links


def cmd(radio, name, *args):
    return {"kind": "cmd", "radio": radio, "name": name, "args": list(args)}


class SyncMappingTest(unittest.TestCase):
    def test_local_rx2_goes_to_remote_rx1(self):
        s, links = make()
        s.relay(cmd("local", "VFO", "1", "0", "7010000"))
        s.relay(cmd("local", "MODULATION", "1", "CW"))
        s.relay(cmd("local", "RIT_OFFSET", "1", "20"))
        self.assertEqual(links["remote"].sent, ["VFO:0,0,7010000;", "MODULATION:0,CW;", "RIT_OFFSET:0,20;"])

    def test_local_rx1_is_left_alone(self):
        s, links = make()
        s.relay(cmd("local", "VFO", "0", "0", "7074000"))
        self.assertEqual(links["remote"].sent, [])

    def test_remote_rx1_goes_to_local_rx2(self):
        s, links = make()
        s.relay(cmd("remote", "VFO", "0", "0", "7020000"))
        s.relay(cmd("remote", "RX_FILTER_BAND", "0", "-200", "200"))
        self.assertEqual(links["local"].sent, ["VFO:1,0,7020000;", "RX_FILTER_BAND:1,-200,200;"])

    def test_align_asks_the_local_rx2(self):
        s, links = make()
        s.align()
        self.assertEqual(links["local"].sent[:3], ["VFO:1,0;", "VFO:1,1;", "MODULATION:1;"])

    def test_single_receiver_radio_uses_rx1(self):
        s, links = make(local_rx_count=1)
        s.relay(cmd("local", "VFO", "0", "0", "7010000"))
        self.assertEqual(links["remote"].sent, ["VFO:0,0,7010000;"])


if __name__ == "__main__":
    unittest.main()
