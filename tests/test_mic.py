"""Mikrofonsändning: PTT släpps av vakten när ljudet uteblir, mot en låtsaslänk (ingen radio)."""
import time

import numpy as np

import voice_keyer


class Link:
    def __init__(self):
        self.sent = []
        self.raw_listeners = []

    def send(self, text):
        self.sent.append(text)

    def send_binary(self, data):
        self.sent.append(data)


def test_guard_releases_ptt_when_audio_stops(monkeypatch):
    monkeypatch.setattr(voice_keyer, "LIVE_IDLE_S", 0.2)
    monkeypatch.setattr(voice_keyer, "CHRONO_GIVE_UP_S", 1.0)
    link = Link()
    keyer = voice_keyer.VoiceKeyer({"a": link}, lambda: ("a", 0, "Test"))
    assert keyer.start_live(("a", 0, "Test"))
    time.sleep(0.15)
    assert keyer.live and keyer.feed_live(np.zeros(4800, dtype=np.float32))
    for _ in range(40):
        if not keyer.active:
            break
        time.sleep(0.05)
    assert not keyer.active
    assert "TRX:0,true,tci;" in link.sent and "TRX:0,false;" in link.sent
    assert not keyer.feed_live(np.zeros(10, dtype=np.float32))
