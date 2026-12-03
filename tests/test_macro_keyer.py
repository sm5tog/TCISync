"""MacroKeyer: CW-makron nycklas element för element med lokal sidoton (v0.26.0)."""

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cw_keyer import MacroKeyer, text_to_morse  # noqa: E402


class _Tone:
    def __init__(self):
        self.on_count = 0
        self.is_on = False

    def on(self):
        self.on_count += 1
        self.is_on = True

    def off(self):
        self.is_on = False


class _Rec:
    def __init__(self):
        self.keyer = []
        self.trx = []
        self.lock = threading.Lock()

    def send_keyer(self, state, dur):
        with self.lock:
            self.keyer.append((state, dur, time.time()))

    def send_trx(self, state):
        with self.lock:
            self.trx.append(state)


def _make(wpm=60, break_in_ms=50, delay_ms=0):
    rec, tone = _Rec(), _Tone()
    mk = MacroKeyer(get_wpm=lambda: wpm, send_keyer=rec.send_keyer, send_trx=rec.send_trx,
                    sidetone=tone, break_in_ms=break_in_ms, ptt_cw_delay_ms=delay_ms)
    return mk, rec, tone


def _wait_idle(rec, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        with rec.lock:
            if rec.trx and rec.trx[-1] is False:
                return
        time.sleep(0.01)
    raise AssertionError("keyer never released TX")


def test_text_to_morse_letters_words_and_prosign():
    syms, unknown = text_to_morse("tu 5nn |sk|")
    assert syms == ["-", "..-", " ", ".....", "-.", "-.", " ", "...-.-"]
    assert unknown == []


def test_text_to_morse_skips_unknown_and_collapses_spaces():
    syms, unknown = text_to_morse("  E  #  T ")
    assert syms == [".", " ", "-"]
    assert unknown == ["#"]


def test_macro_keys_every_element_with_sidetone_and_releases_tx():
    mk, rec, tone = _make()
    try:
        mk.send("SM5K")
        _wait_idle(rec)
        downs = [k for k in rec.keyer if k[0]]
        ups = [k for k in rec.keyer if not k[0]]
        # S=3 M=2 5=5 K=3 element
        assert len(downs) == 13 and len(ups) == 13
        assert tone.on_count == 13 and not tone.is_on
        assert rec.trx == [True, False]
        unit = 1200.0 / 60
        assert sorted({u[1] for u in ups}) == [int(unit), int(unit * 3)]
    finally:
        mk.stop()


def test_queued_macro_follows_without_releasing_tx():
    mk, rec, _ = _make(break_in_ms=300)
    try:
        mk.send("E")
        mk.send("T")
        _wait_idle(rec)
        assert rec.trx == [True, False]
        assert len([k for k in rec.keyer if k[0]]) == 2
    finally:
        mk.stop()


def test_abort_cuts_element_and_turns_sidetone_off():
    mk, rec, tone = _make(wpm=10)
    try:
        mk.send("TTTT")
        time.sleep(0.1)          # mitt i första dah (360 ms vid 10 WPM)
        mk.abort()
        _wait_idle(rec)
        downs = [k for k in rec.keyer if k[0]]
        ups = [k for k in rec.keyer if not k[0]]
        assert len(downs) == 1 and len(ups) == 1
        assert ups[0][1] < 300
        assert not tone.is_on
        assert not mk.busy
    finally:
        mk.stop()


def test_router_trx_owner_keeps_tx_while_any_keyer_holds_it():
    import encoder_router

    sent = []

    class _R:
        pass

    r = _R()
    r._trx_lock = threading.Lock()
    r._trx_owners = set()
    r._send_keyer_trx = sent.append
    owner = encoder_router.EncoderRouter._trx_owner
    paddle = owner(r, "paddle")
    macro = owner(r, "macro")
    macro(True)
    paddle(True)
    macro(False)
    assert sent == [True]
    paddle(False)
    assert sent == [True, False]
