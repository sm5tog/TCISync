# -*- coding: utf-8 -*-
"""Tester för play_rtty och macros i styrgränssnittet (metoderna i tcisync_qt.py, utan fönster)."""

import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tcisync_qt


class Router:
    def __init__(self):
        self.calls = []
        self.macros = [{"label": "CQ", "text": "CQ SM5K", "voice": ""}, {"label": "", "text": "", "voice": ""}]
        self.rtty_macros = [{"label": "Tu", "text": "TU", "voice": ""}]
        self.result = {"kind": "rtty", "seconds": 1.5, "text": "TU"}

    def play_rtty(self, n, radio_key=None, rx=None, values=None):
        self.calls.append((n, radio_key, rx))
        return self.result


def make_app():
    cls = next(v for v in vars(tcisync_qt).values()
               if isinstance(v, type) and "_control_play_rtty" in vars(v))
    app = types.SimpleNamespace(router=Router(), bridge=types.SimpleNamespace(ptt_active=False),
                                station=types.SimpleNamespace(radios=[types.SimpleNamespace(key="EED1", port=40001)]))
    app._qso_cfg = {"mycall": "SM5K", "nr": ""}
    app._control_values = lambda req, text: cls._control_values(app, req, text)
    app._control_send = lambda *a: cls._control_send(app, *a)
    app.play = lambda req: cls._control_play_rtty(app, req)
    app.macros = lambda: cls._control_macros(app)
    return app


class ControlRttyTest(unittest.TestCase):
    def test_plays_on_the_radio_behind_the_port(self):
        app = make_app()
        r = app.play({"cmd": "play_rtty", "slot": 3, "port": 40001, "rx": 1})
        self.assertEqual(r, {"ok": True, "kind": "rtty", "seconds": 1.5})
        self.assertEqual(app.router.calls, [(3, "EED1", 1)])

    def test_refused_by_the_router(self):
        app = make_app()
        app.router.result = {"kind": "none", "seconds": 0.0, "text": "RTTY needs DIGL or DIGU, not CW"}
        r = app.play({"slot": 1, "port": 40001, "rx": 0})
        self.assertEqual(r, {"ok": False, "error": "RTTY needs DIGL or DIGU, not CW"})

    def test_not_during_wsjt_transmission(self):
        app = make_app()
        app.bridge.ptt_active = True
        self.assertFalse(app.play({"slot": 1})["ok"])
        self.assertEqual(app.router.calls, [])

    def test_bad_arguments(self):
        app = make_app()
        for req in ({"slot": "1"}, {"slot": True}, {"slot": 1, "rx": "0"}, {"slot": 1, "port": 1}):
            self.assertFalse(app.play(req)["ok"], req)
        self.assertEqual(app.router.calls, [])

    def test_macro_list_skips_empty_slots(self):
        r = make_app().macros()
        self.assertEqual(r["cw"], [{"n": 1, "label": "CQ", "text": "CQ SM5K", "voice": False}])
        self.assertEqual(r["rtty"], [{"n": 1, "label": "Tu", "text": "TU", "voice": False}])


if __name__ == "__main__":
    unittest.main()
