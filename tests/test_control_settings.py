"""Fjärrsidans makro- och inställningskommandon: validering och att bara egna fält ändras."""
import types

import tcisync_qt as app


def owner():
    for value in vars(app).values():
        if isinstance(value, type) and "_control_set_macro" in vars(value):
            return value
    raise AssertionError("no window class")


def test_set_macro_keeps_voice_and_validates(monkeypatch):
    saved = []
    router = types.SimpleNamespace(macros=[{"label": "a", "text": "b", "voice": "v.wav"}], rtty_macros=[])
    this = types.SimpleNamespace(router=router, _macro_wins={}, _save_macros=saved.append,
                                 _save_rtty_macros=saved.append)
    cls = owner()
    assert cls._control_set_macro(this, {"kind": "cw", "n": 1, "label": "CQ", "text": "CQ SM5K"})["ok"]
    assert saved[0][0] == {"label": "CQ", "text": "CQ SM5K", "voice": "v.wav"}
    assert not cls._control_set_macro(this, {"kind": "cw", "n": 2, "label": "", "text": ""})["ok"]
    assert not cls._control_set_macro(this, {"kind": "cw", "n": 1, "label": "x" * 30, "text": ""})["ok"]


def test_set_setting_bounds(monkeypatch):
    saved = {}
    monkeypatch.setattr(app, "load_settings", lambda: dict(saved))
    monkeypatch.setattr(app, "save_settings", lambda d: saved.update(d))
    cls = owner()
    this = types.SimpleNamespace(CONTROL_SETTINGS=cls.CONTROL_SETTINGS, _qso_cfg={},
                                 router=types.SimpleNamespace(keyer=types.SimpleNamespace(break_in_ms=1)))
    assert cls._control_set_setting(this, {"key": "break_in_ms", "value": "600"})["ok"]
    assert saved["cw"]["break_in_ms"] == 600 and this.router.keyer.break_in_ms == 600
    assert not cls._control_set_setting(this, {"key": "break_in_ms", "value": "1"})["ok"]
    assert not cls._control_set_setting(this, {"key": "mycall", "value": " "})["ok"]
    assert not cls._control_set_setting(this, {"key": "password", "value": "1"})["ok"]
