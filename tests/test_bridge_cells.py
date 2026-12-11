"""Which local receiver the WSJT bridge uses (wsjt_bridge.ramnas_rx, 0.31.1)."""
import unittest

from bridge_router import companion_rx, local_cell_rx


class LocalCellTests(unittest.TestCase):
    def test_default_is_rx2_when_the_radio_has_two_receivers(self):
        self.assertEqual(local_cell_rx(1, 2), 1)
        self.assertEqual(local_cell_rx(None, 3), 1)

    def test_rx2_is_missing_on_a_single_receiver_radio(self):
        self.assertIsNone(local_cell_rx(1, 1))

    def test_setting_zero_selects_rx1_even_on_a_single_receiver_radio(self):
        self.assertEqual(local_cell_rx(0, 1), 0)
        self.assertEqual(local_cell_rx(0, 2), 0)

    def test_companion_follows_only_when_the_cell_is_rx2(self):
        self.assertEqual(companion_rx(1), 0)      # RX1 selects the antenna, so it follows RX2
        self.assertIsNone(companion_rx(0))        # the cell is RX1 itself: nothing follows


if __name__ == "__main__":
    unittest.main()
