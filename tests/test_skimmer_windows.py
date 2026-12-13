import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import skimmer_windows as sw


class SkimmerWindowsTest(unittest.TestCase):
    def test_available_needs_both_files(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(sw.available(""))
            self.assertFalse(sw.available(d))
            for name in ("cwskim_gui.py", "Skimmer.cmd"):
                open(os.path.join(d, name), "w").close()
            self.assertTrue(sw.available(d))

    def test_open_window_is_raised_not_started_again(self):
        launched = []
        result = sw.open_window("d", "CWSkim", (), raise_window=lambda t: True,
                                launch=lambda *a: launched.append(a))
        self.assertEqual((result, launched), ("raised", []))

    def test_missing_window_is_started_with_its_arguments(self):
        launched = []
        result = sw.open_window("d", "CWSkim RTTY", ("--rtty",), raise_window=lambda t: False,
                                launch=lambda *a: launched.append(a))
        self.assertEqual((result, launched), ("started", [("d", ("--rtty",))]))


if __name__ == "__main__":
    unittest.main()
