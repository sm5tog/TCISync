"""Tester för valet och ordningen av synliga mottagare (tcisync.visible_panels, _build_slots)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from station import Radio, Station
from tcisync import _build_slots, all_rx, visible_panels


def station():
    return Station([Radio("L", "Local", "127.0.0.1", 40001, "local", 3),
                    Radio("R", "Remote", "127.0.0.1", 50001, "remote", 3)])


def keys(slots):
    return [(k, i) for k, i, _ in slots]


class VisibleRx(unittest.TestCase):
    def test_default_is_local_two_remote_one(self):
        self.assertEqual(keys(_build_slots(station())), [("L", 0), ("L", 1), ("R", 0)])
        self.assertEqual(keys(_build_slots(station(), {})), [("L", 0), ("L", 1), ("R", 0)])

    def test_default_with_fewer_receivers(self):
        s = Station([Radio("R", "Remote", "127.0.0.1", 50001, "remote", 1)])
        self.assertEqual(visible_panels(s), [("R", 0)])

    def test_order_is_kept_and_can_mix_radios(self):
        s = station()
        cfg = {"rx_panels": [["R", 0], ["L", 2], ["R", 2], ["L", 0]]}
        slots = _build_slots(s, cfg)
        self.assertEqual(keys(slots), [("R", 0), ("L", 2), ("R", 2), ("L", 0)])
        self.assertEqual([t for _, _, t in slots], ["Remote RX1", "RX3", "Remote RX3", "RX1"])

    def test_bad_entries_and_duplicates_dropped(self):
        s = station()
        cfg = {"rx_panels": [["L", 5], ["X", 0], ["L", "x"], [], ["L", 1], ["L", 1], ["R", 0]]}
        self.assertEqual(visible_panels(s, cfg), [("L", 1), ("R", 0)])

    def test_nothing_valid_falls_back_to_default(self):
        s = station()
        self.assertEqual(visible_panels(s, {"rx_panels": []}), [("L", 0), ("L", 1), ("R", 0)])
        self.assertEqual(visible_panels(s, {"rx_panels": [["Z", 9]]}), [("L", 0), ("L", 1), ("R", 0)])

    def test_migrates_old_visible_rx(self):
        s = station()
        self.assertEqual(visible_panels(s, {"visible_rx": {"L": [2, 0], "R": [0, 1]}}),
                         [("L", 0), ("L", 2), ("R", 0), ("R", 1)])

    def test_old_visible_rx_radio_missing_uses_default(self):
        s = station()
        self.assertEqual(visible_panels(s, {"visible_rx": {"L": [0, 1, 2]}}),
                         [("L", 0), ("L", 1), ("L", 2), ("R", 0)])

    def test_rx_panels_wins_over_old_visible_rx(self):
        s = station()
        cfg = {"rx_panels": [["R", 1]], "visible_rx": {"L": [0], "R": [0]}}
        self.assertEqual(visible_panels(s, cfg), [("R", 1)])

    def test_all_rx_in_radio_order(self):
        self.assertEqual(all_rx(station()),
                         [("L", 0), ("L", 1), ("L", 2), ("R", 0), ("R", 1), ("R", 2)])


if __name__ == "__main__":
    unittest.main()
