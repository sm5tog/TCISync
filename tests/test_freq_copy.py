# -*- coding: utf-8 -*-
"""The Freq buttons (freq_copy.py)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import freq_copy
from station import default_station


class Link:
    is_connected = True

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


class CopyCellTest(FreqCopyTest):
    """Drag copy of one VFO (copy_cell): keys are (radio_key, rx, vfo)."""

    def cell(self, src=("local", 1, 1), dst=("remote", 0, 0)):
        return freq_copy.copy_cell(self.station, self.links, src, dst, lambda *a: self.guarded.append(a))

    def test_vfo_b_to_vfo_a_copies_the_frequency_and_the_mode(self):
        self.station.radios[1].rx[0].mode = "USB"
        self.assertEqual(self.cell(), (True, "14027000 Hz"))
        self.assertEqual(self.links["remote"].sent, ["MODULATION:0,CW;", "VFO:0,0,14027000;"])
        self.assertEqual(len(self.guarded), 2)

    def test_same_mode_is_not_sent_again(self):
        self.station.radios[1].rx[0].mode = "CW"
        self.cell(src=("local", 1, 0))
        self.assertEqual(self.links["remote"].sent, ["VFO:0,0,14025000;"])

    def test_a_vfo_b_target_follows_in_frequency_only(self):
        self.assertEqual(self.cell(dst=("remote", 0, 1)), (True, "14027000 Hz"))
        self.assertEqual(self.links["remote"].sent, ["VFO:0,1,14027000;"])

    def test_refused_while_transmitting_unconnected_unknown_or_into_qo100(self):
        self.station.radios[1].rx[0].trx_on = True
        self.assertFalse(self.cell()[0])
        self.station.radios[1].rx[0].trx_on = False
        self.links["remote"].is_connected = False
        self.assertEqual(self.cell(), (False, "target radio is not connected"))
        self.links["remote"].is_connected = True
        self.assertFalse(self.cell(src=("remote", 0, 0), dst=("local", 1, 0))[0])      # source frequency unknown
        self.station.radios[1].rx[0].freq = {0: 2_400_100_000, 1: None}
        self.assertEqual(self.cell(src=("remote", 0, 0), dst=("local", 1, 0)), (False, "QO-100 is not changed by copying"))
        self.assertFalse(self.cell(src=("local", 1, 0), dst=("local", 1, 0))[0])
        self.assertEqual(self.links["remote"].sent + self.links["local"].sent, [])


if __name__ == "__main__":
    unittest.main()
