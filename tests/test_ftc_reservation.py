# -*- coding: utf-8 -*-
"""FTC's reservation in TCISync, with the real TX guard (from ft8skim) as its own process and two fake radios.
Skipped when the guard's source is not on this machine."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import websocket

import bridge_router as br
import encoder_router
import ftc_reservation
from station import default_station
from sync import Sync
from tci_bridge import TciBridge
from tci_link import TciLink
from test_tci_bridge import FakeRadio, wait_for

GUARD = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "ft8skim",
                     "ftc_guard.py")


class FakeTone:
    """Stands in for sidetone.Sidetone: no audio device is opened."""

    def __init__(self, *_a, **_k):
        self.ons = 0

    def on(self):
        self.ons += 1

    def off(self):
        pass

    def play_samples(self, *_a):
        pass

    def stop_samples(self):
        pass

    def stop(self):
        pass


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Ftc:
    """What FTC does towards the guard: reserve a radio and keep the reservation alive."""

    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.file = self.sock.makefile("r", encoding="utf-8")
        self.lock = threading.Lock()
        self.rid = None
        self.done = threading.Event()

    def ask(self, **message):
        with self.lock:
            self.sock.sendall((json.dumps(message) + "\n").encode())
            while True:
                reply = json.loads(self.file.readline())
                if "event" not in reply:
                    return reply

    def reserve(self, radio):
        reply = self.ask(op="reserve", owner="FTC-Client", radio=radio)
        self.rid = reply.get("reservation")
        if self.rid:
            threading.Thread(target=self._keep, daemon=True).start()
        return reply

    def _keep(self):
        while not self.done.wait(0.5):
            try:
                self.ask(op="keep", reservation=self.rid)
            except (OSError, ValueError):
                return

    def close(self):
        self.done.set()
        with self.lock:
            self.sock.close()


@unittest.skipUnless(os.path.exists(GUARD), "the TX guard (ft8skim) is not here")
class ReservationTest(unittest.TestCase):
    def setUp(self):
        self.fakes = {"ramnas": FakeRadio("SunSDR2PRO"), "blecket": FakeRadio("SunSDR2DX")}
        self.port = free_port()
        fd, self.config = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump({"port": self.port, "radios": {
                name: {"host": "127.0.0.1", "port": fake.port, "devices": ["SunSDR2PRO", "SunSDR2DX"]}
                for name, fake in self.fakes.items()}}, f)
        self.process = self._start_guard()
        self.log = []
        self.guard = ftc_reservation.Reservations(self.port, log=self.log.append).start()
        self.assertTrue(wait_for(lambda: self.guard.connected, 10))

        # "local" is the Ramnas radio here, "remote" the Blecket radio.
        self.station = default_station()
        self.links = {}
        for key, name in (("local", "ramnas"), ("remote", "blecket")):
            radio = self.station.by_key(key)
            radio.ip, radio.port = "127.0.0.1", self.fakes[name].port
            link = TciLink(key, radio.ip, radio.port, __import__("queue").Queue())
            self.links[key] = link
            link.start()
        self.assertTrue(wait_for(lambda: all(l.is_connected for l in self.links.values()), 10))
        self._tone, encoder_router.Sidetone = encoder_router.Sidetone, FakeTone
        self.router = encoder_router.EncoderRouter(self.station, self.links, log=self.log.append)

        def refusal(key):
            radio = self.station.by_key(key)
            return self.guard.blocked(radio.ip, radio.port)

        TciLink.gate = self.guard.allowed
        self.router.set_refusal(refusal)
        self.refusal = refusal
        self.ftc = []

    def tearDown(self):
        TciLink.gate = None
        encoder_router.Sidetone = self._tone
        self.router.stop()
        for ftc in self.ftc:
            ftc.close()
        self.guard.stop()
        for link in self.links.values():
            link.stop()
        for fake in self.fakes.values():
            fake.stop()
        self.process.kill()
        self.process.wait()
        os.remove(self.config)

    def _start_guard(self):
        return subprocess.Popen([sys.executable, GUARD, "--config", self.config], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, cwd=os.path.dirname(GUARD))

    def reserve(self, radio="ramnas"):
        ftc = Ftc(self.port)
        self.ftc.append(ftc)
        self.assertTrue(wait_for(lambda: ftc.reserve(radio).get("ok"), 10))
        key = {"ramnas": "local", "blecket": "remote"}[radio]
        self.assertTrue(wait_for(lambda: self.refusal(key) is not None, 5))
        return ftc

    def keyed(self, name):
        """Commands at the fake radio that would put it on the air."""
        texts = "".join(self.fakes[name].texts)
        return [c for c in texts.split(";") if c and ftc_reservation.starts_transmission(c)]

    def use(self, key):
        """Every manual way of starting a transmission on the TX cell of radio `key`."""
        self.station.tx = (self.station.index_of(key), 0)
        radio = self.station.by_key(key)
        radio.rx[0].mode = "cw"
        self.router._ptt(True)
        self.router._toggle_tune()
        self.router.play_macro("CQ", "")
        paddle = self.router._trx_owner("paddle")
        paddle(True)
        self.router._send_keyer(True, 0)
        self.router.keyer_tone.on()
        self.router._send(radio.key, "CW_MACROS:0,TEST;")
        self.assertIsNotNone(self.router.voice_keyer)
        started = self.router.voice_keyer.start_live((key, 0, radio.name))
        paddle(False)
        return started

    def test_reserved_radio_cannot_be_keyed_and_stops_still_pass(self):
        self.reserve("ramnas")
        self.assertFalse(self.use("local"))
        time.sleep(1.0)
        self.assertEqual(self.keyed("ramnas"), [])
        self.assertEqual(self.router.sidetone.ons, 0)
        self.assertFalse(self.station.by_key("local").tune)
        self.assertNotIn("MON_VOLUME", "".join(self.fakes["ramnas"].texts))
        self.router._send("local", "TRX:0,false;")
        self.router._send("local", "TUNE:0,false;")
        self.router.stop_macros()
        self.assertTrue(wait_for(lambda: "TRX:0,false;" in "".join(self.fakes["ramnas"].texts)))
        self.assertTrue(wait_for(lambda: "TUNE:0,false;" in "".join(self.fakes["ramnas"].texts)))
        self.assertTrue(any("reserved by FTC-Client" in line for line in self.log))

    def radio_says(self, name, text):
        """The fake radio reports a change to every client, as ExpertSDR3 does (also the guard)."""
        self.fakes[name].emit(text)
        time.sleep(0.4)

    def test_a_mode_change_takes_the_radio_back_and_then_tcisync_may_key(self):
        """A client behind TCISync (Log4OM through the proxy) or ExpertSDR3 changes the mode: FTC is released."""
        self.radio_says("ramnas", "modulation:0,digu;")
        self.reserve("ramnas")
        self.links["local"].send("MODULATION:0,CW;")
        self.radio_says("ramnas", "modulation:0,cw;")           # the radio's echo
        self.assertTrue(wait_for(lambda: self.refusal("local") is None, 5))
        self.use("local")
        self.assertTrue(wait_for(lambda: self.keyed("ramnas"), 5))

    def test_a_refused_key_press_does_not_take_the_radio(self):
        self.radio_says("ramnas", "modulation:0,digu;")
        self.reserve("ramnas")
        self.use("local")
        time.sleep(1.0)
        self.assertIsNotNone(self.refusal("local"))

    def test_mode_sync_from_the_free_radio_also_takes_the_reserved_one(self):
        """Known consequence: with the sync lock on, a mode change on the other radio is copied here too."""
        self.radio_says("ramnas", "modulation:1,digu;")
        self.radio_says("ramnas", "modulation:0,digu;")
        self.reserve("ramnas")
        self.station.sync_mode = True
        sync = Sync(self.station, self.links)
        source_rx = sync._sync_rx("remote")
        sync.relay({"kind": "cmd", "radio": "remote", "name": "MODULATION", "args": [source_rx, "CW"]})
        target_rx = sync._sync_rx("local")
        self.assertTrue(wait_for(lambda: "MODULATION:%s,CW;" % target_rx in "".join(self.fakes["ramnas"].texts), 5))
        self.radio_says("ramnas", "modulation:%s,cw;" % target_rx)
        if target_rx == "0":                                     # FTC reserved RX1 here
            self.assertTrue(wait_for(lambda: self.refusal("local") is None, 5))
        else:                                                    # another receiver: FTC keeps the radio
            self.assertIsNotNone(self.refusal("local"))

    def test_the_other_radio_is_free(self):
        self.reserve("ramnas")
        self.assertTrue(self.use("remote"))
        self.assertTrue(wait_for(lambda: len(self.keyed("blecket")) >= 4))
        self.assertGreater(self.router.sidetone.ons, 0)
        self.assertEqual(self.keyed("ramnas"), [])
        self.router.stop_macros()
        self.router.voice_keyer.abort()

    def test_released_radio_works_again(self):
        ftc = self.reserve("ramnas")
        ftc.close()
        self.assertTrue(wait_for(lambda: self.refusal("local") is None, 8))
        self.station.tx = (self.station.index_of("local"), 0)
        self.router._ptt(True)
        self.assertTrue(wait_for(lambda: "TRX:0,true;" in "".join(self.fakes["ramnas"].texts)))

    def test_without_the_guard_everything_works_as_before(self):
        self.reserve("ramnas")
        self.process.kill()
        self.assertTrue(wait_for(lambda: self.refusal("local") is None, 8))
        self.station.tx = (self.station.index_of("local"), 0)
        self.router._ptt(True)
        self.assertTrue(wait_for(lambda: "TRX:0,true;" in "".join(self.fakes["ramnas"].texts)))
        self.assertTrue(any("not blocked" in line for line in self.log))

    def test_a_restarted_guard_is_found_again_and_has_forgotten(self):
        self.reserve("ramnas")
        self.process.kill()
        self.process.wait()
        self.assertTrue(wait_for(lambda: not self.guard.connected, 8))
        self.process = self._start_guard()
        self.assertTrue(wait_for(lambda: self.guard.connected, 10))
        self.assertIsNone(self.refusal("local"))
        self.reserve("ramnas")

    def test_wsjtx_over_the_bridge_is_not_keyed_and_is_told(self):
        bridge = TciBridge(self.links, lambda: br.Mapping("local", 0, "local", 0), port=0)
        bridge.watchdog_s = 60
        bridge.tx_refused = self.refusal
        bridge.start()
        client = websocket.create_connection("ws://127.0.0.1:%d" % bridge._server._srv.getsockname()[1], timeout=3)
        try:
            while "ready;" not in client.recv():
                pass
            self.reserve("ramnas")
            client.send("trx:0,true,tci;")
            got = []
            self.assertTrue(wait_for(lambda: got.append(client.recv()) or "trx:0,false;" in got))
            time.sleep(0.5)
            self.assertNotIn("trx:0,true", "".join(self.fakes["ramnas"].texts).lower())
            self.assertFalse(bridge.ptt_active)
            client.send("trx:0,false;")
            self.assertTrue(wait_for(lambda: "trx:0,false" in "".join(self.fakes["ramnas"].texts).lower()))
        finally:
            client.close()
            bridge.stop()

    def test_a_pause_in_manual_cw_does_not_protect_the_qso(self):
        """Documented limit: a quiet radio is no proof that a manual QSO has ended."""
        ftc = Ftc(self.port)
        self.ftc.append(ftc)
        radio = self.fakes["ramnas"]
        radio.emit("trx:0,true;")                       # the operator is keying
        self.assertTrue(wait_for(lambda: ftc.ask(op="status")["radios"]["ramnas"]["tx"], 5))
        self.assertFalse(ftc.ask(op="reserve", owner="FTC-Client", radio="ramnas").get("ok"))
        radio.emit("trx:0,false;")                      # pause between words, listening to the other station
        time.sleep(0.5)
        self.assertTrue(ftc.reserve("ramnas").get("ok"))


class CommandTest(unittest.TestCase):
    def test_what_counts_as_starting_a_transmission(self):
        for cmd in ("TRX:0,true", "trx:1,true,tci", "TUNE:0,true", "KEYER:0,true,0", "CW_MACROS:0,CQ", "cw_msg:0,a,b,c"):
            self.assertTrue(ftc_reservation.starts_transmission(cmd), cmd)
        for cmd in ("TRX:0,false", "TUNE:0,false", "KEYER:0,false,60", "CW_MACROS_STOP", "CW_MACROS_SPEED:25",
                    "VFO:0,0,14074000", "MON_VOLUME:-60", "TRX:0"):
            self.assertFalse(ftc_reservation.starts_transmission(cmd), cmd)


if __name__ == "__main__":
    unittest.main()
