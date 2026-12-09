"""Tester för cw_decoder.py (klassisk CW-avkodare) och cw_text.py (ljud till avkodaren)."""
import os
import struct
import sys
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tci_frames as frames
from cw_decoder import CwDecoder, synth
from cw_text import CwTextReader, parse_rx_audio

TEXT = "CQ CQ DE SM5K SM5K K 5NN TU 73"


def decode(x, sr=48000, block=480, center=600.0, clock=None):
    d = CwDecoder(center=center, **({"clock": clock} if clock else {}))
    for i in range(0, len(x), block):
        d.feed(x[i:i + block], sr)
    return d


def frame(rx, x, sr=48000, fmt=3, ch=2):
    data = np.repeat(x, ch).astype("<f4") if fmt == 3 else (np.repeat(x, ch) * 32767).astype("<i2")
    hdr = struct.pack("<8I", rx, sr, fmt, 0, 0, len(data), frames.RX_AUDIO_STREAM, ch) + bytes(32)
    return hdr + data.tobytes()


class DecoderTest(unittest.TestCase):
    def test_clean_signal_speeds(self):
        for wpm in (15, 20, 28):
            d = decode(synth(TEXT, wpm=wpm))
            self.assertIn("DE SM5K SM5K K 5NN TU 73", d.text, wpm)
            self.assertAlmostEqual(d.wpm, wpm, delta=wpm * 0.15)

    def test_noise_10_db(self):
        d = decode(synth(TEXT, wpm=20, snr_db=10))
        self.assertIn("SM5K SM5K K 5NN TU 73", d.text)

    def test_pitch_found(self):
        d = decode(synth(TEXT, pitch=630))
        self.assertAlmostEqual(d.pitch, 630, delta=15)       # inom ±50 Hz från pitchen 600

    def test_low_snr(self):
        d = decode(synth(TEXT, wpm=20, snr_db=3))
        self.assertIn("SM5K SM5K K 5NN TU 73", d.text)

    def test_neighbour_outside_pitch_is_ignored(self):
        a = synth("CQ DE SM5K CQ", wpm=22, pitch=900)
        b = synth("TEST TEST", wpm=18, pitch=600)
        n = min(len(a), len(b))
        d = decode((a[:n] + b[:n]).astype(np.float32))
        self.assertIn("TEST", d.text)
        self.assertNotIn("SM5K", d.text)

    def test_lone_char_is_dropped(self):
        d = CwDecoder()
        d._add_char("E")
        self.assertEqual(d.text, "E")              # syns medan ordet pågår
        d._end_word()
        self.assertEqual(d.text, "")               # ensamt tecken utanför löpande text = brus
        for ch in "TU":
            d._add_char(ch)
        d._end_word()
        d._add_char("K")
        d._end_word()                              # ensamt tecken i löpande text behålls
        self.assertEqual(d.text, "TU K ")

    def test_silence_gives_no_text(self):
        d = decode(np.random.default_rng(3).normal(0, 0.01, 48000 * 5).astype(np.float32))
        self.assertEqual(d.text.strip(), "")

    def test_cpu_budget(self):
        x = synth(TEXT, wpm=25, snr_db=10)
        t = time.perf_counter()
        decode(x)
        share = (time.perf_counter() - t) / (len(x) / 48000)
        self.assertLess(share, 0.05)       # under 5 % av en kärna (mätt cirka 0,5 %)


class FakeLink:
    def __init__(self):
        self.sent = []
        self.raw_listeners = []
        self.connect_listeners = []

    def send(self, cmd):
        self.sent.append(cmd)

    def push(self, msg):
        for cb in list(self.raw_listeners):
            cb("r", msg)


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.link = FakeLink()
        self.in_use = set()
        self.reader = CwTextReader({"r": self.link}, audio_in_use=lambda k, r: (k, r) in self.in_use)

    def tearDown(self):
        self.reader.stop()

    def test_parse_formats(self):
        x = np.linspace(-0.5, 0.5, 100).astype(np.float32)
        rx, sr, y = parse_rx_audio(frame(1, x))
        self.assertEqual((rx, sr), (1, 48000))
        np.testing.assert_allclose(y, x, atol=1e-6)
        _, _, y16 = parse_rx_audio(frame(0, x, fmt=0, ch=1))
        np.testing.assert_allclose(y16, x, atol=1e-3)
        self.assertIsNone(parse_rx_audio(b"\0" * 10))

    def test_start_decode_stop(self):
        self.reader.set_target(("r", 0))
        self.assertEqual(self.link.sent, ["AUDIO_START:0;"])
        x = synth("SM5K TEST 5NN", wpm=22)
        for i in range(0, len(x), 960):
            while self.reader._q.qsize() > 100:      # kön kastar över MAX_QUEUE, mata som en radio
                time.sleep(0.005)
            self.link.push(frame(0, x[i:i + 960]))
            self.link.push(frame(1, np.zeros(960, np.float32)))     # annan mottagare ignoreras
        deadline = time.monotonic() + 5
        while "5NN" not in self.reader.decoder.text and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("TEST 5NN", self.reader.decoder.text)
        self.reader.set_target(None)
        self.assertEqual(self.link.sent[-1], "AUDIO_STOP:0;")
        self.assertEqual(self.link.raw_listeners, [])

    def test_no_stop_for_cell_the_bridge_uses(self):
        self.in_use.add(("r", 1))
        self.reader.set_target(("r", 1))
        self.reader.set_target(None)
        self.assertEqual(self.link.sent, ["AUDIO_START:1;"])

    def test_transmitting_pauses(self):
        self.reader.set_target(("r", 0))
        self.link.push("trx:0,true;")
        self.assertTrue(self.reader.transmitting)
        self.link.push("trx:0,false;")
        self.assertFalse(self.reader.transmitting)

    def test_reconnect_restarts_audio(self):
        self.reader.set_target(("r", 0))
        for cb in self.link.connect_listeners:
            cb("r", 2)
        self.assertEqual(self.link.sent, ["AUDIO_START:0;", "AUDIO_START:0;"])


if __name__ == "__main__":
    unittest.main()
