# -*- coding: utf-8 -*-
"""Tester för röstmakron: wav-läsning (även med storlek 0 i headern), svar på TX_CHRONO,
TRX-sekvensen och valet CW/röst efter mode i EncoderRouter.play_macro.
Körs med: python -m unittest discover -s tests"""

import os
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

import tci_frames as frames
import voice_keyer as vk
from panel_functions import MACRO_COUNT, migrate_macros, normalize_macros


def wav_bytes(samples_i16, rate=44100, zero_sizes=False):
    data = np.asarray(samples_i16, dtype="<i2").tobytes()
    riff = 0 if zero_sizes else 36 + len(data)
    dsz = 0 if zero_sizes else len(data)
    return (b"RIFF" + struct.pack("<I", riff) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", dsz) + data)


def write_tmp(content):
    fd, path = tempfile.mkstemp(suffix=".wav")
    with os.fdopen(fd, "wb") as f:
        f.write(content)
    return path


def chrono(rx, n, rate=48000, fmt=3, channels=2):
    return struct.pack("<16I", rx, rate, fmt, 0, 0, n, frames.TX_CHRONO, channels, *([0] * 8))


class FakeLink:
    def __init__(self):
        self.sent = []
        self.binary = []
        self.raw_listeners = []

    def send(self, cmd):
        self.sent.append(cmd)

    def send_binary(self, data):
        self.binary.append(data)

    def feed(self, msg):
        for cb in list(self.raw_listeners):
            cb("r", msg)


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class ReadWav(unittest.TestCase):
    def test_zero_size_headers(self):
        path = write_tmp(wav_bytes([0, 16384, -16384, 32767] * 10, zero_sizes=True))
        x, rate = vk.read_wav(path)
        os.remove(path)
        self.assertEqual(rate, 44100)
        self.assertEqual(len(x), 40)
        self.assertAlmostEqual(float(x[1]), 0.5, places=3)

    def test_resample_length(self):
        x = np.zeros(44100, dtype=np.float32)
        self.assertEqual(len(vk.resample(x, 44100, 48000)), 48000)


class Process(unittest.TestCase):
    def test_peak_and_louder(self):
        rate = 44100
        t = np.arange(rate) / rate
        env = np.where((t * 4) % 1 < 0.5, 0.5, 0.05)       # starka och svaga partier
        x = (0.4 * env * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
        y = vk.process(x, rate)
        self.assertLessEqual(float(np.max(np.abs(y))), vk.PEAK + 1e-6)
        rms = lambda a: float(np.sqrt(np.mean(a ** 2)))
        self.assertGreater(20 * np.log10(rms(y) / rms(x)), 6.0)
        quiet = env < 0.1
        ratio_in = rms(x[~quiet]) / rms(x[quiet])
        ratio_out = rms(y[~quiet]) / rms(y[quiet])
        self.assertLess(ratio_out, ratio_in)                 # dynamiken minskad

    def test_silence_unchanged(self):
        x = np.zeros(1000, dtype=np.float32)
        self.assertEqual(float(np.max(np.abs(vk.process(x, 44100)))), 0.0)


class Playback(unittest.TestCase):
    def test_trx_chrono_answer_and_release(self):
        path = write_tmp(wav_bytes([8192] * 4410))          # 0,1 s
        link = FakeLink()
        k = vk.VoiceKeyer({"r": link}, lambda: ("r", 1, "Radio"), audio_in_use=lambda _k, _r: True)
        k.play(path)
        self.assertTrue(wait_for(lambda: link.sent))
        self.assertEqual(link.sent[0], "TRX:1,true,tci;")
        for _ in range(40):                                   # 40 x 512 ramar räcker gott
            link.feed(chrono(1, 1024))
            link.feed(chrono(0, 1024))                        # fel mottagare, ignoreras
        self.assertTrue(wait_for(lambda: not k.active))
        os.remove(path)
        self.assertIn("TRX:1,false;", link.sent)
        self.assertNotIn("AUDIO_START:1;", link.sent)       # bron har redan ljudet
        self.assertNotIn("AUDIO_STOP:1;", link.sent)
        first = link.binary[0]
        h = struct.unpack_from("<16I", first, 0)
        self.assertEqual(h[6], frames.TX_AUDIO_STREAM)
        self.assertEqual(h[0], 1)
        self.assertEqual(h[5], 1024)
        self.assertEqual(len(first), 64 + 1024 * 4)
        s = np.frombuffer(first, dtype="<f4", offset=64)
        self.assertGreater(float(s[0]), 0.5)                 # normaliserat av process()
        self.assertLessEqual(float(s[0]), vk.PEAK + 1e-6)
        self.assertEqual(float(s[0]), float(s[1]))  # båda kanalerna

    def test_audio_start_before_trx(self):
        path = write_tmp(wav_bytes([0] * 441))
        link = FakeLink()
        k = vk.VoiceKeyer({"r": link}, lambda: ("r", 0, "Radio"))
        k.play(path)
        self.assertTrue(wait_for(lambda: "TRX:0,true,tci;" in link.sent, 2.0))
        self.assertEqual(link.sent[:2], ["AUDIO_START:0;", "TRX:0,true,tci;"])
        for _ in range(10):                                   # filen + 0,15 s tystnad
            link.feed(chrono(0, 2048))
        self.assertTrue(wait_for(lambda: not k.active))
        os.remove(path)
        self.assertEqual(link.sent[-2:], ["TRX:0,false;", "AUDIO_STOP:0;"])

    def test_press_again_aborts(self):
        path = write_tmp(wav_bytes([1000] * 441000))         # 10 s
        link = FakeLink()
        k = vk.VoiceKeyer({"r": link}, lambda: ("r", 0, "Radio"))
        k.play(path)
        self.assertTrue(wait_for(lambda: k.active))
        link.feed(chrono(0, 1024))
        k.play(path)                                          # andra trycket stoppar
        self.assertTrue(wait_for(lambda: not k.active))
        os.remove(path)
        self.assertIn("TRX:0,false;", link.sent)


class LocalMonitor(unittest.TestCase):
    class Mon:
        def __init__(self):
            self.calls = []

        def play_samples(self, x, rate):
            self.calls.append(("play", len(x), rate))

        def stop_samples(self):
            self.calls.append(("stop",))

    def test_starts_at_first_chrono_and_stops_on_abort(self):
        path = write_tmp(wav_bytes([1000] * 441000))          # 10 s
        link = FakeLink()
        mon = self.Mon()
        k = vk.VoiceKeyer({"r": link}, lambda: ("r", 0, "Radio"),
                          audio_in_use=lambda _k, _r: True, monitor=mon)
        k.play(path)
        self.assertTrue(wait_for(lambda: link.sent))
        self.assertEqual(mon.calls, [])                       # inget före första chrono
        link.feed(chrono(0, 1024))
        link.feed(chrono(0, 1024))
        self.assertEqual(mon.calls, [("play", 441000, 44100)])
        k.abort()
        self.assertTrue(wait_for(lambda: not k.active))
        os.remove(path)
        self.assertEqual(mon.calls[-1], ("stop",))

    def test_sidetone_mixes_clip(self):
        import sidetone
        st = sidetone.Sidetone.__new__(sidetone.Sidetone)
        st._lock = __import__("threading").Lock()
        st._phase = st._amp = st._target = 0.0
        st._buf = np.empty(sidetone.BLOCKSIZE, dtype=np.float32)
        st._sr, st.ramp_ms, st.freq_hz, st.volume = 48000, 7, 600, 0.5
        st._clip = None
        st._clip_pos = 0
        st.play_samples(np.full(100, 0.4, dtype=np.float32), 48000)
        out = np.zeros((64, 1), dtype=np.float32)
        st._callback(out, 64, None, None)
        self.assertAlmostEqual(float(out[0, 0]), 0.2, places=5)
        out2 = np.zeros((64, 1), dtype=np.float32)
        st._callback(out2, 64, None, None)
        self.assertAlmostEqual(float(out2[35, 0]), 0.2, places=5)
        self.assertEqual(float(out2[36, 0]), 0.0)             # klippet slut efter 100 sampel
        self.assertIsNone(st._clip)


class ModeChoice(unittest.TestCase):
    def _router(self, mode, mode2="cw"):
        from encoder_router import EncoderRouter
        from panel_functions import DEFAULT_PANEL_MAP

        class Rx:
            pass

        class Radio:
            def __init__(self, key, name):
                self.key, self.name, self.rx_count, self.wpm = key, name, 2, 25
                self.rx = [Rx(), Rx()]

        class Station:
            def __init__(self):
                self.radios = [Radio("r", "Radio"), Radio("s", "Other")]
                self.tx = (0, 0, 0)

            def tx_radio(self):
                return self.radios[0]

            def by_key(self, key):
                return next((x for x in self.radios if x.key == key), None)

        st = Station()
        st.radios[0].rx[0].mode = mode
        st.radios[0].rx[1].mode = mode2
        st.radios[1].rx[0].mode = mode2
        st.radios[1].rx[1].mode = mode2
        r = EncoderRouter.__new__(EncoderRouter)
        r.station = st
        r._log = lambda _t: None
        r.panel_map = dict(DEFAULT_PANEL_MAP)
        r.macros = normalize_macros([{"label": "SM5K", "text": "SM5K", "voice": "a.wav"},
                                     {"label": "UR 5NN", "text": "UR 5NN"},
                                     {"label": "TU", "text": "TU"}])
        calls = []
        r._send_macro_text = lambda t: calls.append(("cw", t))
        r._send = lambda key, cmd: calls.append(("send", key, cmd))

        class V:
            active = False

            def play(self, p, target=None):
                calls.append(("voice", p, target))

            def duration(self, p):
                return 2.5

            def abort(self):
                calls.append(("abort",))
        r.voice_keyer = V()
        return r, calls

    def test_cw_mode_sends_text(self):
        r, calls = self._router("cw")
        res = r.play_macro("SM5K", "a.wav")
        self.assertEqual(calls, [("cw", "SM5K")])
        self.assertEqual(res["kind"], "cw")
        self.assertGreater(res["seconds"], 1.0)

    def test_ssb_mode_plays_voice(self):
        r, calls = self._router("usb")
        res = r.play_macro("SM5K", "a.wav")
        self.assertEqual(calls, [("voice", "a.wav", ("r", 0, "Radio"))])
        self.assertEqual(res, {"kind": "voice", "seconds": 2.5, "text": "a.wav"})

    def test_digital_mode_does_nothing(self):
        r, calls = self._router("digu")
        self.assertEqual(r.play_macro("SM5K", "a.wav")["kind"], "none")
        self.assertEqual(calls, [])

    def test_migration_moves_button_macros_to_slots(self):
        d = {"panel_map": {"zoom_up": {"func": "cw_macro", "param": "SM5K", "voice": "s.wav"},
                           "zoom_down": {"func": "cw_macro", "param": "UR 5NN"},
                           "tune": {"func": "tune"},
                           "listen_a": {"func": "cw_macro", "param": "TEST"}}}
        self.assertTrue(migrate_macros(d))
        self.assertEqual([m["text"] for m in d["macros"][:4]], ["SM5K", "UR 5NN", "TEST", ""])
        self.assertEqual(d["macros"][0]["voice"], "s.wav")
        self.assertEqual(len(d["macros"]), MACRO_COUNT)
        self.assertEqual(d["panel_map"]["zoom_up"], {"func": "macro", "param": 1})
        self.assertEqual(d["panel_map"]["listen_a"], {"func": "macro", "param": 3})
        self.assertEqual(d["panel_map"]["tune"], {"func": "tune"})
        self.assertFalse(migrate_macros(d))

    def test_migration_with_old_defaults(self):
        d = {"panel_map": {"split": {"func": "unused"}}}
        migrate_macros(d)
        self.assertEqual([m["text"] for m in d["macros"][:3]], ["SM5K", "UR 5NN", "TU"])
        self.assertEqual(d["panel_map"]["tune"], {"func": "macro", "param": 3})

    def test_empty_slot_does_nothing(self):
        r, calls = self._router("cw")
        self.assertEqual(r.play_slot(12)["kind"], "none")
        self.assertEqual(calls, [])

    def test_slot_on_other_cell_uses_cw_macros(self):
        r, calls = self._router("cw")
        res = r.play_slot(3, "s", 1)
        self.assertEqual(calls, [("send", "s", "CW_MACROS:1,TU;")])
        self.assertEqual(res["kind"], "cw")

    def test_slot_voice_on_other_cell(self):
        r, calls = self._router("cw", mode2="lsb")
        r.play_slot(1, "s", 0)
        self.assertEqual(calls, [("voice", "a.wav", ("s", 0, "Other"))])

    def test_bad_slot_and_radio(self):
        r, calls = self._router("cw")
        self.assertEqual(r.play_slot(13)["kind"], "none")
        self.assertEqual(r.play_slot(1, "x", 0)["kind"], "none")
        self.assertEqual(r.play_slot(1, "s", 5)["kind"], "none")
        self.assertEqual(calls, [])

    def test_cw_seconds_paris(self):
        from cw_keyer import cw_seconds
        self.assertAlmostEqual(cw_seconds("PARIS", 20), 2.58, places=3)


if __name__ == "__main__":
    unittest.main()
