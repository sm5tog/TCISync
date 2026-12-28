# -*- coding: utf-8 -*-
"""The Freq buttons (freq_copy.py)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import freq_copy
from station import default_station


class Link:
    def __init__(self):
        self.sent = []

    def send(self, cmd):
        self.sent.append(cmd)


class FreqCopyTest(unittest.TestCase):
    def setUp(self):
        self.station = default_station()
        self.links = {"local": Link(), "remote": Link()}
        source = self.station.radios[0].rx[1]
        source.freq, source.mode = {0: 14025000, 1: 14027000}, "CW"
        self.guarded = []

    def copy(self, src=("local", 1), dst=("remote", 0)):
        return freq_copy.copy_frequency(self.station, self.links, src, dst,
                                        lambda *a: self.guarded.append(a))

    def test_places_follow_the_setting(self):
        self.assertEqual(freq_copy.place_cells(self.station, 1), {"ramnas": ("local", 1), "blecket": ("remote", 0)})
        self.assertEqual(freq_copy.place_cells(self.station, 0)["ramnas"], ("local", 0))

    def test_copies_vfo_a_and_mode_and_guards_the_echo(self):
        self.assertEqual(self.copy(), (True, "14025000 Hz"))
        self.assertEqual(self.links["remote"].sent, ["MODULATION:0,CW;", "VFO:0,0,14025000;"])
        self.assertEqual(self.links["local"].sent, [])
        self.assertEqual(len(self.guarded), 2)

    def test_tx_on_vfo_b_of_the_target_follows_with_the_split_offset(self):
        self.station.tx = (1, 0, 1)
        self.assertEqual(self.copy(), (True, "14025000 Hz, TX +2000 Hz"))
        self.assertEqual(self.links["remote"].sent[-1], "VFO:0,1,14027000;")

    def test_refused_while_transmitting_or_without_a_frequency(self):
        self.station.radios[1].rx[0].trx_on = True
        self.assertFalse(self.copy()[0])
        self.station.radios[1].rx[0].trx_on = False
        self.assertFalse(self.copy(src=("remote", 0), dst=("local", 1))[0])
        self.assertEqual(self.links["remote"].sent + self.links["local"].sent, [])


if __name__ == "__main__":
    unittest.main()
