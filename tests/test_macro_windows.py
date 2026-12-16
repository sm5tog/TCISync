"""Per-receiver macro windows: the key is sent on the window's own RX; the old single window becomes RX2."""
from types import SimpleNamespace

import qso
import tcisync_qt
from tcisync_qt import Cockpit


def _cockpit(ptt=False, rx1_mode="USB"):
    calls, log = [], []
    radio = SimpleNamespace(key="E1", name="Local", place="local",
                            rx=[SimpleNamespace(mode=rx1_mode, freq={0: 14090742}), SimpleNamespace(mode="CW", freq={0: 14022000})])

    def play_slot(n, radio_key=None, rx=None, values=None):
        calls.append((n, radio_key, rx))
        return {"kind": "cw"}

    me = SimpleNamespace(station=SimpleNamespace(radios=[radio], tx=(0, 0, 0), tx_radio=lambda: radio),
                         router=SimpleNamespace(play_slot=play_slot, voice_keyer=SimpleNamespace(active=False), macros=["cw"], rtty_macros=["rtty"],
                                                play_rtty=lambda n, radio_key=None, rx=None, values=None:
                                                    calls.append(("rtty", n, radio_key, rx)) or {"kind": "rtty"}), bridge=SimpleNamespace(ptt_active=ptt), _log=log.append,
                         _qsos={}, _tx_lines={}, _qso_cfg={"mycall": "SM5K", "grid": "", "nr": ""},
                         qso_log=SimpleNamespace(status=""))
    for name in ("_local_radio", "_local_receiver", "_macro_title", "_macro_info", "_macro_play", "_macro_rtty",
                 "_window_macros", "_qso", "_tx_line"):
        setattr(me, name, getattr(Cockpit, name).__get__(me))
    return me, calls, log


def test_key_goes_to_the_windows_receiver():
    me, calls, _ = _cockpit()
    me._macro_play(1, 0)
    me._macro_play(2, 1)
    me._macro_play(3, None)
    assert calls == [(1, "E1", 0), (2, "E1", 1), (3, None, None)]


def test_no_rx_macro_while_wsjt_transmits():
    me, calls, log = _cockpit(ptt=True)
    me._macro_play(1, 1)
    assert calls == [] and "not during" in log[0]


def test_header():
    me, _, _ = _cockpit()
    assert me._macro_info(1) == "Local RX2  CW"
    assert me._macro_info(None) == "TX: Local RX1"
    assert me._macro_title(0) == "Macros RX1"


def test_old_window_becomes_rx2_with_rx1_below(monkeypatch):
    store = {"macro_window": {"open": True, "x": 10, "y": 100, "w": 500, "h": 200, "wf": True}}
    monkeypatch.setattr(tcisync_qt, "load_settings", lambda: {k: dict(v) for k, v in store.items()})
    monkeypatch.setattr(tcisync_qt, "save_settings", lambda d: (store.clear(), store.update(d)))
    opened = []
    me = SimpleNamespace(_macro_key=Cockpit._macro_key, _open_macro_window=opened.append)
    Cockpit._restore_macro_windows(me)
    assert opened == [0, 1]
    assert store["macro_window_rx2"]["y"] == 100 and store["macro_window_rx1"]["y"] == 304
    assert store["macro_window"]["open"] is False
    opened.clear()
    Cockpit._restore_macro_windows(me)
    assert opened == [0, 1]


def test_digital_receiver_uses_rtty_macros():
    me, calls, _ = _cockpit(rx1_mode="DIGU")
    assert me._window_macros(0) == ["rtty"] and me._window_macros(1) == ["cw"]
    me._macro_play(1, 0)
    me._macro_play(1, None)
    assert calls == [("rtty", 1, "E1", 0), ("rtty", 1, None, None)]


def _logging_cockpit(tmp_path):
    me, calls, _ = _cockpit(rx1_mode="DIGU")
    me.router.rtty_macros = [{"text": "[CALL] [EXCH]"}, {"text": "TU [SAVE]"}]
    me.qso_log = qso.QsoLog(str(tmp_path / "q.adi"), port=9, running=lambda: False)
    me._qso_cfg["nr"] = "001"
    me._set_nr = lambda nr: me._qso_cfg.update(nr=nr)
    for name in ("_window_cell", "_qso_frequency", "_qso_save", "_signal_frequency", "_serial", "_log_contact",
                 "_control_log", "_control_log_qso", "_control_radio", "_signal_frequency_mode", "_control_send",
                 "_control_values"):
        setattr(me, name, getattr(Cockpit, name).__get__(me))
    receiver = me.station.radios[0].rx[0]
    receiver.split = False
    return me, calls


def test_tu_logs_and_counts_up(tmp_path):
    me, calls = _logging_cockpit(tmp_path)
    me._macro_play(1, 0)                              # no call yet: nothing is sent
    assert calls == [] and "no call" in me.qso_log.status
    me._qso(0).type_call("DL5BAW")
    me._macro_play(2, 0)
    assert calls == [("rtty", 2, "E1", 0)] and me._qso_cfg["nr"] == "002" and me._qso(0).call == ""
    record = (tmp_path / "q.adi").read_text()
    assert me._tx_line(0).merge("").startswith(">> ")
    assert "<CALL:6>DL5BAW" in record and "<MODE:4>RTTY" in record and "<STX:1>1" in record


def test_remote_save_logs_and_counts_up(tmp_path):
    me, _calls = _logging_cockpit(tmp_path)
    me.router.voice_keyer = SimpleNamespace(active=False)
    me.station.tx = ("E1", 0)
    me.station.by_key = lambda key: me.station.radios[0]
    sent = []
    reply = me._control_send({"call": "dl5baw", "rx": 0}, "TU [SAVE]", "E1", me.router.rtty_macros,
                             lambda values: sent.append(values) or {"kind": "rtty", "seconds": 1.0})
    assert reply["logged"] and reply["nr"] == "002" and len(sent) == 1
    record = (tmp_path / "q.adi").read_text()
    assert "<CALL:6>DL5BAW" in record and "<STX:1>1" in record
    again = me._control_log({"call": "DL5BAW", "rx": 0}, "E1", me.router.rtty_macros)
    assert not again["logged"] and "already logged" in again["log_status"] and again["nr"] == "002"


def test_remote_save_without_text_sends_nothing(tmp_path):
    me, _calls = _logging_cockpit(tmp_path)
    me.router.voice_keyer = SimpleNamespace(active=False)
    me.station.tx = ("E1", 0)
    me.station.by_key = lambda key: me.station.radios[0]
    sent = []
    reply = me._control_send({"call": "DL5BAW", "rx": 0, "rst_sent": "579"}, "[SAVE][CLEAR]", "E1",
                             me.router.rtty_macros, lambda values: sent.append(values))
    assert sent == [] and reply["kind"] == "logged" and reply["logged"] and reply["clear"]


def test_tu_alone_does_not_log_a_skimmed_call(tmp_path):
    me, calls = _logging_cockpit(tmp_path)
    me._qso(0).update(14090742, "LZ1YF", [], 1.0)
    me._macro_play(2, 0)                              # TU only: sent, not logged
    assert len(calls) == 1 and "press again" in me.qso_log.status and not (tmp_path / "q.adi").exists()
    me._macro_play(2, 0)
    assert "<CALL:5>LZ1YF" in (tmp_path / "q.adi").read_text() and me._qso(0).call == ""
