"""Tester för valet av synliga mottagare (tcisync.visible_rx_for, _build_slots)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from station import Radio, Station
from tcisync import _build_slots, visible_rx_for


def station():
    return Station([Radio("L", "Local", "127.0.0.1", 40001, "local", 3),
                    Radio("R", "Remote", "127.0.0.1", 50001, "remote", 3)])


class VisibleRx(unittest.TestCase):
    def test_default_is_local_two_remote_one(self):
        s = station()
        self.assertEqual([(k, i) for k, i, _ in _build_slots(s)], [("L", 0), ("L", 1), ("R", 0)])

    def test_default_with_fewer_receivers(self):
        r = Radio("R", "Remote", "127.0.0.1", 50001, "remote", 1)
        self.assertEqual(visible_rx_for(r), [0])

    def test_choice_overrides_default(self):
        s = station()
        slots = _build_slots(s, {"L": [2], "R": [0, 1, 2]})
        self.assertEqual([(k, i) for k, i, _ in slots], [("L", 2), ("R", 0), ("R", 1), ("R", 2)])
        self.assertEqual([t for _, _, t in slots], ["RX3", "Remote RX1", "Remote RX2", "Remote RX3"])

    def test_radio_missing_in_choice_uses_default(self):
        s = station()
        slots = _build_slots(s, {"L": [0, 1, 2]})
        self.assertEqual([(k, i) for k, i, _ in slots], [("L", 0), ("L", 1), ("L", 2), ("R", 0)])

    def test_out_of_range_and_bad_values_dropped(self):
        r = Radio("L", "Local", "127.0.0.1", 40001, "local", 3)
        self.assertEqual(visible_rx_for(r, {"L": [5, -1, "x", 1, 1]}), [1])

    def test_nothing_selected_falls_back_to_default(self):
        s = station()
        slots = _build_slots(s, {"L": [], "R": []})
        self.assertEqual([(k, i) for k, i, _ in slots], [("L", 0), ("L", 1), ("R", 0)])


if __name__ == "__main__":
    unittest.main()
