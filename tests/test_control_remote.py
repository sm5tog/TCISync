"""Control interface: macro values from the remote page, sync row and frequency copy."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tcisync_qt as app  # noqa: E402


def window_class():
    for value in vars(app).values():
        if isinstance(value, type) and "_control_set_sync" in vars(value):
            return value
    raise AssertionError("no class with _control_set_sync")


class ControlRemoteTest(unittest.TestCase):
    def setUp(self):
        cls = window_class()
        self.win = types.SimpleNamespace(
            _qso_cfg={"mycall": "SM5K", "nr": "007"},
            router=types.SimpleNamespace(voice_keyer=types.SimpleNamespace(active=False)),
            station=types.SimpleNamespace(sync_mode=False),
            sync=types.SimpleNamespace(sync_vfo=True, sync_mod=True, sync_vfob=False, sync_rit=False, sync_filter=False),
            bridge=types.SimpleNamespace(ptt_active=False), _bridge_cells=lambda: {"ramnas": ("a", 1)})
        for name in ("_control_values", "_control_sync", "_control_set_sync", "_control_copy_freq"):
            setattr(self.win, name, types.MethodType(vars(cls)[name], self.win))
        self.win._on_sync_toggle = lambda: setattr(self.win.station, "sync_mode", not self.win.station.sync_mode)

    def test_call_and_serial(self):
        values, error = self.win._control_values({"call": "sm0xyz"}, "[CALL] [EXCH]")
        self.assertIsNone(error)
        self.assertEqual(values, {"mycall": "SM5K", "call": "SM0XYZ", "nr": "007"})

    def test_call_macro_without_call_is_refused(self):
        values, error = self.win._control_values({}, "[CALL] TU")
        self.assertIsNone(values)
        self.assertFalse(error["ok"])
        self.assertIsNone(self.win._control_values({}, "CQ [MYCALL]")[1])

    def test_set_sync(self):
        self.assertTrue(self.win._control_set_sync({"key": "rit", "value": True})["sync"]["rit"])
        self.assertTrue(self.win._control_set_sync({"key": "on", "value": True})["sync"]["on"])
        self.assertTrue(self.win._control_set_sync({"key": "on", "value": True})["sync"]["on"])
        self.assertFalse(self.win._control_set_sync({"key": "tx", "value": True})["ok"])

    def test_copy_freq_refusals(self):
        self.assertFalse(self.win._control_copy_freq({"from": "ramnas", "to": "blecket"})["ok"])
        self.win.bridge.ptt_active = True
        self.assertIn("transmission", self.win._control_copy_freq({"from": "ramnas", "to": "blecket"})["error"])


if __name__ == "__main__":
    unittest.main()
