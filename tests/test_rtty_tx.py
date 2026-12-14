"""RTTY from the macro windows: Baudot codes, sideband, the band-segment lock and which cell is keyed."""
import threading
from types import SimpleNamespace

import numpy as np

import rtty_gen
from voice_keyer import VoiceKeyer
from encoder_router import EncoderRouter
from panel_functions import DEFAULT_RTTY_MACROS, normalize_macros


def test_codes_resend_figures_after_space():
    c = rtty_gen.codes("A 59 9")
    assert c[:4] == [rtty_gen.LTRS, rtty_gen.CR, rtty_gen.LF, rtty_gen.LTRS]
    assert c.count(rtty_gen.FIGS) == 2


def test_mark_tone_per_sideband():
    for mode, mark in (("DIGU", 2295.0), ("DIGL", 2125.0)):
        x, rate = rtty_gen.audio("A", mode)
        head = x[1000:9000]                      # the idle mark before the first start bit
        peak = np.argmax(np.abs(np.fft.rfft(head, 1 << 16))) * rate / (1 << 16)
        assert abs(peak - mark) < 5


def test_signal_frequency_and_segments():
    assert rtty_gen.signal_khz(14090000, "DIGU") == 14092.21
    assert rtty_gen.signal_khz(14090000, "digl") == 14087.79
    assert rtty_gen.in_rtty_segment(14092.21) and not rtty_gen.in_rtty_segment(14076.2)     # FT8 on 14074
    assert not rtty_gen.in_rtty_segment(7076.2)                                            # FT8 on 7074


class _Keyer:
    active = False

    def __init__(self):
        self.sent = []

    def play_samples(self, x, rate, label, target):
        self.sent.append((label, target, len(x) / rate))


def _router(mode="DIGU", vfo=14090000, split=False, vfo_b=14074000):
    receiver = SimpleNamespace(mode=mode, split=split, freq={0: vfo, 1: vfo_b})
    radio = SimpleNamespace(key="E1", name="Local", rx_count=2, rx=[receiver, receiver])
    keyer = _Keyer()
    router = SimpleNamespace(voice_keyer=keyer, qso_values={"mycall": "SM5K"}, rtty_macros=normalize_macros(DEFAULT_RTTY_MACROS),
                             station=SimpleNamespace(by_key=lambda k: radio, tx_radio=lambda: radio, tx=(0, 0, 0)))
    return router, keyer


def play(router, n=1, rx=1):
    return EncoderRouter.play_rtty(router, n, "E1", rx)


def test_sends_outside_the_rtty_part_of_the_band():
    router, keyer = _router(vfo=14074000)
    assert play(router)["kind"] == "rtty" and keyer.sent


def test_sends_on_the_asked_receiver():
    router, keyer = _router()
    r = play(router)
    assert r["kind"] == "rtty" and keyer.sent[0][1] == ("E1", 1, "Local")


def test_locked_in_other_modes():
    for kwargs in ({"mode": "CW"},):
        router, keyer = _router(**kwargs)
        assert play(router)["kind"] == "none" and keyer.sent == []
    router, keyer = _router()
    assert play(router, n=12)["kind"] == "none" and keyer.sent == []


def test_press_while_a_voice_macro_plays_stops_it():
    router, keyer = _router()
    keyer.active, keyer.abort = True, lambda: None
    assert play(router)["kind"] == "stopped" and keyer.sent == []


def test_more_presses_queue_after_each_other():
    router, keyer = _router()
    keyer.extended = []
    keyer.extend = lambda x, rate, cell, keep: keyer.extended.append((x, keep)) or True
    first = play(router)
    keyer.active = True
    second, third = play(router), play(router)
    assert len(keyer.sent) == 1 and len(keyer.extended) == 2
    assert first["text"] == second["text"] == third["text"] == "SM5K"
    x1 = rtty_gen.audio("SM5K", "DIGU")[0]
    x3, keep = keyer.extended[-1]
    assert np.array_equal(x3, rtty_gen.audio("SM5K SM5K SM5K", "DIGU")[0])
    assert np.array_equal(x3[:len(x1) - int(rtty_gen.IDLE_S * 48000) - 1], x1[:len(x1) - int(rtty_gen.IDLE_S * 48000) - 1])
    assert abs(first["seconds"] + second["seconds"] + third["seconds"] - len(x3) / 48000.0) < 0.05
    assert play(router, rx=0)["kind"] == "none"            # another receiver while sending


def test_extend_continues_where_the_radio_is():
    keyer = VoiceKeyer({}, lambda: ("E1", 0, "Local"))
    old = rtty_gen.audio("SM5K", "DIGU")[0]
    new = rtty_gen.audio("SM5K SM5K", "DIGU")[0]
    p = {"key": "E1", "rx": 1, "x": old, "rate": 48000, "out": old, "out_rate": 48000, "pos": len(old) + 4800,
         "tail": 4800, "generated": True, "done": threading.Event()}
    keyer._play = p
    keep = len(old) - 12001
    assert not keyer.extend(new, 48000, ("E1", 0), keep)        # not the running cell
    assert keyer.extend(new, 48000, ("E1", 1), keep)
    assert p["pos"] == keep and p["tail"] == 0 and len(p["out"]) == len(new)
