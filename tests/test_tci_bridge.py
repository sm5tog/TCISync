# -*- coding: utf-8 -*-
"""Tester för WSJT-bron: routing (ren logik), WebSocket-servern och hela bron mot två
falska radioservrar (byggda på ws_server.py). Körs med: python -m unittest discover -s tests"""

import os
import queue
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import websocket

import bridge_router as br
import tci_frames as frames
from tci_bridge import TciBridge
from tci_link import TciLink
from tx_timing import TxTiming
from ws_server import WsServer


def block(typ, rx, n=8, rate=48000):
    head = struct.pack("<8I", rx, rate, 3, 0, 0, n, typ, 2) + b"\0" * 32
    return head + b"\x01" * (n * 4)


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class FakeRadio:
    def __init__(self, name, extra_hello=()):
        self.name = name
        self.extra_hello = list(extra_hello)
        self.texts = []
        self.binaries = []
        self.conns = []
        self.server = WsServer("127.0.0.1", 0, self._serve)
        self.server.start()
        self.port = self.server._srv.getsockname()[1]

    def _serve(self, conn):
        self.conns.append(conn)
        for t in ["protocol:ExpertSDR3,2.1;", "device:%s;" % self.name] + self.extra_hello + ["ready;"]:
            conn.send_text(t)
        try:
            while True:
                m = conn.recv()
                (self.binaries if isinstance(m, bytes) else self.texts).append(m)
        except (ConnectionError, OSError):
            pass

    def emit(self, data):
        for c in self.conns:
            try:
                (c.send_binary if isinstance(data, bytes) else c.send_text)(data)
            except OSError:                                  # stängd äldre anslutning (radion tappade länken)
                pass

    def stop(self):
        self.server.stop()


class RouterTest(unittest.TestCase):
    M = br.Mapping("A", 0, "B", 1)

    def test_client_commands_route_by_group(self):
        m = self.M
        self.assertEqual(br.client_command("audio_samplerate:48000;", m),
                         [("A", "audio_samplerate:48000;")])
        self.assertEqual(br.client_command("trx:0,true,tci;", m), [("B", "trx:1,true,tci;")])
        self.assertEqual(br.client_command("vfo:0,0,14074000;", m), [("A", "vfo:0,0,14074000;")])   # dial = RX-cellen
        self.assertEqual(br.client_command("vfo:0,1,14077000;", m), [("B", "vfo:1,1,14077000;")])   # VFO B = TX-cellen
        self.assertEqual(br.client_command("modulation:0,digu;", m),
                         [("A", "modulation:0,digu;"), ("B", "modulation:1,digu;")])
        self.assertEqual(br.client_command("start;", m), [("B", "start;")])
        self.assertEqual(br.client_command("somethingnew:0,1;", m), [("B", "somethingnew:0,1;")])

    def test_same_cell_not_duplicated(self):
        m = br.Mapping("A", 0, "A", 0)
        self.assertEqual(br.client_command("vfo:0,0,7074000;", m), [("A", "vfo:0,0,7074000;")])

    def test_radio_messages_filtered_and_renumbered(self):
        m = self.M
        self.assertEqual(br.radio_message("A", "rx_sensors:0,-71.5;", m), "rx_sensors:0,-71.5;")
        self.assertIsNone(br.radio_message("B", "rx_sensors:1,-71.5;", m))   # fel radio för RX
        self.assertEqual(br.radio_message("B", "trx:1,false;", m), "trx:0,false;")
        self.assertIsNone(br.radio_message("A", "trx:0,false;", m))
        self.assertIsNone(br.radio_message("B", "trx:0,false;", m))          # fel mottagare
        self.assertEqual(br.radio_message("A", "vfo:0,0,14074000;", m), "vfo:0,0,14074000;")   # dial från RX-cellen
        self.assertIsNone(br.radio_message("B", "vfo:1,0,14074000;", m))                       # inte TX-cellens VFO A
        self.assertEqual(br.radio_message("B", "vfo:1,1,14077000;", m), "vfo:0,1,14077000;")   # VFO B från TX-cellen
        self.assertIsNone(br.radio_message("A", "vfo:0,1,14077000;", m))


    def test_rx2_client_numbers_are_translated_both_ways(self):
        m = self.M
        self.assertEqual(br.client_command("trx:1,true,tci;", m, "1"), [("B", "trx:1,true,tci;")])
        self.assertEqual(br.client_command("vfo:1,0,14074000;", m, "1"), [("A", "vfo:0,0,14074000;")])
        self.assertEqual(br.client_command("vfo:1,1,14077000;", m, "1"), [("B", "vfo:1,1,14077000;")])
        self.assertEqual(br.client_command("modulation:1,digu;", m, "1"),
                         [("A", "modulation:0,digu;"), ("B", "modulation:1,digu;")])
        self.assertEqual(br.radio_message("B", "trx:1,false;", m, "1"), "trx:1,false;")
        self.assertEqual(br.radio_message("A", "vfo:0,0,14074000;", m, "1"), "vfo:1,0,14074000;")
        self.assertIsNone(br.radio_message("B", "vfo:1,0,14074000;", m, "1"))

    def test_rx_enable_from_client_never_reaches_a_radio(self):
        for crx in ("0", "1"):
            self.assertEqual(br.client_command("rx_enable:1,true;", self.M, crx), [])
            self.assertEqual(br.client_command("rx_enable:0,false;", self.M, crx), [])

    def test_hello_message_gives_each_numbered_command_as_receiver_0_and_1(self):
        m = br.Mapping("B", 0, "B", 0)
        self.assertEqual(br.hello_message("B", "vfo:0,0,7074000;modulation:0,digu;device:X;", m),
                         ["vfo:0,0,7074000;", "vfo:1,0,7074000;", "modulation:0,digu;", "modulation:1,digu;",
                          "device:X;"])
        self.assertEqual(br.hello_message("A", "vfo:0,0,7074000;", m), [])


class WsServerTest(unittest.TestCase):
    def test_roundtrip_and_large_frame(self):
        got = []

        def serve(conn):
            try:
                while True:
                    m = conn.recv()
                    got.append(m)
                    (conn.send_binary if isinstance(m, bytes) else conn.send_text)(m)
            except (ConnectionError, OSError):
                pass

        srv = WsServer("127.0.0.1", 0, serve)
        srv.start()
        try:
            ws = websocket.create_connection("ws://127.0.0.1:%d" % srv._srv.getsockname()[1], timeout=3)
            ws.send("hej;")
            self.assertEqual(ws.recv(), "hej;")
            big = bytes(range(256)) * 400          # 102 400 byte -> 64-bitars längdfält
            ws.send_binary(big)
            self.assertEqual(ws.recv(), big)
            ws.close()
            ws6 = websocket.create_connection("ws://[::1]:%d" % srv._srv.getsockname()[1], timeout=3)
            ws6.send("v6;")
            self.assertEqual(ws6.recv(), "v6;")      # localhost kan lösas upp till ::1
            ws6.close()
        finally:
            srv.stop()


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.a = FakeRadio("SunSDR2PRO")
        self.b = FakeRadio("SunSDR2DX")
        self.events = queue.Queue()
        self.links = {}
        for key, r in (("A", self.a), ("B", self.b)):
            link = TciLink(key, "127.0.0.1", r.port, self.events)
            self.links[key] = link
            link.start()
        self.assertTrue(wait_for(lambda: all(l.hello for l in self.links.values())))
        self.assertTrue(wait_for(lambda: all(l.connections >= 1 for l in self.links.values())))
        time.sleep(0.2)                                       # första anslutningens callback är klar
        self.mapping = br.Mapping("A", 0, "B", 1)
        self.bridge = TciBridge(self.links, lambda: self.mapping, port=0)
        self.bridge.watchdog_s = 60                           # vakten provas i egna tester
        self.bridge.start()
        self.port = self.bridge._server._srv.getsockname()[1]
        self.client = websocket.create_connection("ws://127.0.0.1:%d" % self.port, timeout=3)
        self.hello = []
        while True:
            m = self.client.recv()
            self.hello.append(m)
            if "ready;" in m:
                break

    def tearDown(self):
        try:
            self.client.close()
        except Exception:
            pass
        self.bridge.stop()
        for l in self.links.values():
            l.stop()
        self.a.stop()
        self.b.stop()

    def test_hello_comes_from_tx_radio(self):
        self.assertIn("device:SunSDR2DX;", self.hello)

    def _new_client_hello(self):
        client = websocket.create_connection("ws://127.0.0.1:%d" % self.port, timeout=3)
        hello = []
        while True:
            m = client.recv()
            hello.append(m)
            if "ready;" in m:
                break
        client.close()
        return hello

    def _drain(self, seconds):
        """Everything the client receives for a while, as text."""
        got = []
        deadline = time.time() + seconds
        self.client.settimeout(0.1)
        while time.time() < deadline:
            try:
                m = self.client.recv()
            except Exception:
                continue
            if isinstance(m, str):
                got.append(m)
        return got

    def test_a_stop_followed_by_start_never_reaches_the_client(self):
        self.bridge.power_hold_s = 5
        self.b.emit("stop;")
        time.sleep(0.2)
        self.b.emit("start;")
        got = "".join(self._drain(0.6))
        self.assertNotIn("stop;", got)
        self.assertNotIn("start;", got)

    def test_a_stop_without_start_is_passed_on_after_the_hold_time(self):
        self.bridge.power_hold_s = 0.3
        self.b.emit("stop;")
        self.assertNotIn("stop;", "".join(self._drain(0.1)))
        self.assertIn("stop;", "".join(self._drain(0.8)))

    def test_a_lone_start_is_passed_on(self):
        self.b.emit("start;")
        self.assertIn("start;", "".join(self._drain(0.6)))

    def test_hello_follows_a_live_stop_and_start_of_the_tx_radio(self):
        self.b.emit("stop;")
        self.assertTrue(wait_for(lambda: "stop;" in self.links["B"].hello))
        hello = self._new_client_hello()
        self.assertIn("stop;", hello)                          # WSJT-X must see the radio as stopped, not a stale start;
        self.assertNotIn("start;", hello)
        self.b.emit("start;")
        self.assertTrue(wait_for(lambda: "start;" in self.links["B"].hello))
        hello = self._new_client_hello()
        self.assertIn("start;", hello)
        self.assertNotIn("stop;", hello)

    def _rx2_client(self):
        """Ny klient som Rig 'TCI Client RX2' mot mappningen A rx 0 (RX) och B rx 0 (TX)."""
        self.client.close()
        self.mapping = br.Mapping("A", 0, "B", 0)
        self.client = websocket.create_connection("ws://127.0.0.1:%d" % self.port, timeout=3)
        hello = []
        while True:
            m = self.client.recv()
            hello.append(m)
            if "ready;" in m:
                return hello

    def test_hello_tells_the_client_that_receiver_1_is_on(self):
        self.assertIn("rx_enable:1,true;", self.hello)
        self.assertEqual(self.hello[-1], "ready;")               # ready; fortfarande sist

    def test_rx2_client_audio_dial_and_ptt(self):
        self._rx2_client()
        self.client.send("rx_enable:1,true;")
        self.assertEqual(self.client.recv(), "rx_enable:1,true;")              # bron svarar själv
        self.client.send("audio_samplerate:48000;")
        self.client.send("audio_start:1;")
        self.assertTrue(wait_for(lambda: "AUDIO_START:0;" in self.a.texts and "AUDIO_START:0;" in self.b.texts))
        self.client.send("vfo:1,0,14074000;")
        self.client.send("vfo:1,1,14073000;")
        self.client.send("trx:1,true,tci;")
        self.assertTrue(wait_for(lambda: "vfo:0,0,14074000;" in self.a.texts and "vfo:0,1,14073000;" in self.b.texts
                                 and "trx:0,true,tci;" in self.b.texts))
        self.assertFalse([t for t in self.a.texts + self.b.texts if t.lower().startswith("rx_enable")])
        self.a.emit(block(frames.RX_AUDIO_STREAM, 0))
        got = self.client.recv()
        self.assertEqual((frames.stream_type(got), frames.receiver(got)), (frames.RX_AUDIO_STREAM, 1))
        self.a.emit("vfo:0,0,14075000;")
        self.assertEqual(self.client.recv(), "vfo:1,0,14075000;")
        self.b.emit("trx:0,false;")
        self.assertEqual(self.client.recv(), "trx:1,false;")

    def test_rx1_client_is_unchanged_after_an_rx2_client_has_been_served(self):
        self._rx2_client()
        self.client.send("vfo:1,0,14074000;")
        self.assertTrue(wait_for(lambda: "vfo:0,0,14074000;" in self.a.texts))
        self.client.close()
        self.mapping = br.Mapping("A", 0, "B", 1)
        self.client = websocket.create_connection("ws://127.0.0.1:%d" % self.port, timeout=3)
        while "ready;" not in self.client.recv():
            pass
        self.client.send("trx:0,true,tci;")
        self.assertTrue(wait_for(lambda: "trx:1,true,tci;" in self.b.texts))

    def test_audio_and_chrono_routing(self):
        self.client.send("audio_samplerate:48000;")
        self.client.send("audio_start:0;")
        self.assertTrue(wait_for(lambda: "AUDIO_START:0;" in self.a.texts))
        self.assertTrue(wait_for(lambda: "AUDIO_START:1;" in self.b.texts))
        self.assertEqual(self.a.texts.count("AUDIO_START:0;"), 1)
        self.b.emit(block(frames.RX_AUDIO_STREAM, 1))         # TX-radions RX-ljud ska inte till klienten
        self.a.emit(block(frames.RX_AUDIO_STREAM, 0))
        got = self.client.recv()
        self.assertEqual((frames.stream_type(got), frames.receiver(got)), (frames.RX_AUDIO_STREAM, 0))
        self.a.emit(block(frames.TX_CHRONO, 0))               # fel radio för TX_CHRONO
        self.b.emit(block(frames.TX_CHRONO, 1))
        got = self.client.recv()
        self.assertEqual((frames.stream_type(got), frames.receiver(got)), (frames.TX_CHRONO, 0))

    def test_tx_audio_goes_to_tx_radio_with_its_receiver_number(self):
        self.client.send_binary(block(frames.TX_AUDIO_STREAM, 0))
        self.assertTrue(wait_for(lambda: self.b.binaries))
        self.assertEqual(frames.receiver(self.b.binaries[0]), 1)
        self.assertEqual(self.a.binaries, [])

    def test_dial_to_rx_cell_vfo_b_to_tx_cell_ptt_to_tx_only(self):
        self.client.send("vfo:0,0,14074000;")
        self.client.send("vfo:0,1,14073000;")
        self.client.send("trx:0,true,tci;")
        self.assertTrue(wait_for(lambda: "vfo:0,0,14074000;" in self.a.texts
                                 and "vfo:1,1,14073000;" in self.b.texts))
        self.assertTrue(wait_for(lambda: "trx:1,true,tci;" in self.b.texts))
        self.assertFalse([t for t in self.a.texts if t.lower().startswith("trx")])
        self.assertFalse([t for t in self.a.texts if t.lower().startswith("vfo:0,1")])    # RX-cellen får ingen VFO B
        self.assertFalse([t for t in self.b.texts if t.lower().startswith("vfo:1,0")])    # TX-cellen får ingen dial

    def test_tx_cell_latched_during_ptt(self):
        self.client.send("trx:0,true,tci;")
        self.assertTrue(wait_for(lambda: "trx:1,true,tci;" in self.b.texts))
        self.mapping = br.Mapping("A", 0, "A", 0)             # TX-markören flyttas mitt i sändningen
        self.client.send("trx:0,false,tci;")
        self.assertTrue(wait_for(lambda: "trx:1,false,tci;" in self.b.texts))
        self.assertFalse([t for t in self.a.texts if t.lower().startswith("trx")])

    def test_tx_timing_summary_is_logged_per_transmission(self):
        lines = []
        self.bridge._log = lines.append
        self.client.send("trx:0,true,tci;")
        self.assertTrue(wait_for(lambda: "trx:1,true,tci;" in self.b.texts))
        self.b.emit("trx:1,true;")                                  # radions eko
        self.b.emit(block(frames.TX_CHRONO, 1))
        time.sleep(0.2)
        silent = block(frames.TX_AUDIO_STREAM, 0)[:frames.HEADER_SIZE] + struct.pack("<8f", *([0.0] * 8))
        loud = block(frames.TX_AUDIO_STREAM, 0)[:frames.HEADER_SIZE] + struct.pack("<8f", *([0.25] * 7 + [0.5]))
        self.client.send_binary(silent)
        time.sleep(0.15)
        self.client.send_binary(loud)
        self.assertTrue(wait_for(lambda: len(self.b.binaries) >= 2))
        self.client.send("trx:0,false,tci;")
        self.assertTrue(wait_for(lambda: any("TX timing" in l for l in lines)))
        line = [l for l in lines if "TX timing" in l][0]
        self.assertIn("1 TX_CHRONO", line)
        self.assertIn("peak 0.500", line)
        self.assertIn("first TX audio +", line)
        self.assertIn("2 TX audio blocks", line)
        tone_ms = int(line.split("first non-silent audio +")[1].split(" ms")[0])
        audio_ms = int(line.split("first TX audio +")[1].split(" ms")[0])
        self.assertGreaterEqual(tone_ms, audio_ms)               # tonen kan inte börja före första blocket

    def test_client_drop_during_ptt_unkeys_tx_radio(self):
        self.client.send("trx:0,true,tci;")
        self.assertTrue(wait_for(lambda: "trx:1,true,tci;" in self.b.texts))
        self.client.close()
        self.assertTrue(wait_for(lambda: "TRX:1,false;" in self.b.texts))

    def test_ear_change_moves_audio_stream(self):
        self.client.send("audio_start:0;")
        self.assertTrue(wait_for(lambda: "AUDIO_START:0;" in self.a.texts))
        self.mapping = br.Mapping("B", 1, "B", 1)             # örat flyttas till TX-radion
        self.bridge.on_mapping_changed()
        self.assertTrue(wait_for(lambda: "AUDIO_STOP:0;" in self.a.texts))
        self.b.emit(block(frames.RX_AUDIO_STREAM, 1))
        got = self.client.recv()
        self.assertEqual(frames.stream_type(got), frames.RX_AUDIO_STREAM)

    def test_audio_restarts_when_a_radio_link_reconnects(self):
        lines = []
        self.bridge._log = lines.append
        self.client.send("audio_samplerate:48000;")
        self.client.send("audio_start:0;")
        self.assertTrue(wait_for(lambda: "AUDIO_START:0;" in self.a.texts))
        self.assertTrue(wait_for(lambda: "AUDIO_START:1;" in self.b.texts))
        self.a.conns[0].close()                                 # radio A tappar länken, TciLink återansluter
        self.assertTrue(wait_for(lambda: self.a.texts.count("AUDIO_START:0;") == 2, timeout=8))
        self.assertEqual(self.a.texts.count("AUDIO_SAMPLERATE:48000;"), 2)
        self.assertEqual(self.b.texts.count("AUDIO_START:1;"), 1)   # radio B rörs inte
        self.assertTrue(any("radio 'A' connected (connection #2)" in l for l in lines))
        self.b.emit(block(frames.RX_AUDIO_STREAM, 1))
        self.a.emit(block(frames.RX_AUDIO_STREAM, 0))
        got = self.client.recv()
        self.assertEqual(frames.stream_type(got), frames.RX_AUDIO_STREAM)


    def test_audio_watchdog_restarts_silent_stream_but_not_a_running_one(self):
        lines = []
        self.bridge._log = lines.append
        self.bridge.watchdog_s, self.bridge.watchdog_tick_s = 0.5, 0.1
        self.client.send("audio_samplerate:48000;")
        self.client.send("audio_start:0;")
        self.assertTrue(wait_for(lambda: "AUDIO_START:0;" in self.a.texts))
        end = time.time() + 2.0                                 # ljudet rullar: ingen omstart
        while time.time() < end:
            self.a.emit(block(frames.RX_AUDIO_STREAM, 0))
            self.client.recv()
            time.sleep(0.05)
        self.assertEqual(self.a.texts.count("AUDIO_START:0;"), 1)
        self.assertTrue(wait_for(lambda: self.a.texts.count("AUDIO_START:0;") >= 2, timeout=5))   # tystnad: omstart
        self.assertEqual(self.b.texts.count("AUDIO_START:1;"), 1)                                   # TX-cellen rörs inte
        self.assertGreaterEqual(self.a.texts.count("AUDIO_SAMPLERATE:48000;"), 2)
        self.assertTrue(any("no RX audio from 'A'" in l for l in lines))

    def test_audio_watchdog_is_idle_without_client_audio(self):
        self.bridge.watchdog_s, self.bridge.watchdog_tick_s = 0.2, 0.05
        time.sleep(1.0)
        self.assertFalse([t for t in self.a.texts if t.upper().startswith("AUDIO_START")])

    # ----- ljudvakten och sändning (0.28.1) -----------------------------------
    def _watch(self, ear_tx_same_radio=True, tick=0.05, silent_s=0.4):
        """Vakten nedskalad. ear_tx_same_radio: Ram>Ram (öra och TX på radio A), annars öra A och TX B."""
        lines = []
        self.bridge._log = lines.append
        self.mapping = br.Mapping("A", 0, "A", 1) if ear_tx_same_radio else br.Mapping("A", 0, "B", 1)
        self.bridge.watchdog_s, self.bridge.watchdog_tick_s = silent_s, tick
        self.client.send("audio_samplerate:48000;")
        self.client.send("audio_start:0;")
        self.assertTrue(wait_for(lambda: "AUDIO_START:0;" in self.a.texts))
        self._audio(self.a, 0, 0.3)
        return lines

    def _audio(self, radio, rx, seconds):
        """Radion skickar RX-ljud i `seconds` sekunder (klienten läser det som kommer)."""
        end = time.time() + seconds
        self.client.settimeout(0.05)
        while time.time() < end:
            radio.emit(block(frames.RX_AUDIO_STREAM, rx))
            try:
                self.client.recv()
            except Exception:
                pass
            time.sleep(0.02)

    def _starts(self):
        return self.a.texts.count("AUDIO_START:0;")

    def test_watchdog_quiet_during_own_transmission_ram_ram(self):
        lines = self._watch()
        self.client.send("trx:0,true,tci;")                     # WSJT-X sänder (bron: PTT till A RX2)
        self.assertTrue(wait_for(lambda: "trx:1,true,tci;" in self.a.texts))
        self.a.emit("trx:1,true;")                              # radions eko, RX-ljudet tystnar
        time.sleep(2.0)                                          # fem gånger vaktens gräns
        self.assertEqual(self._starts(), 1, "no audio restart during TX")
        self.assertFalse([l for l in lines if "no RX audio" in l])
        self.client.send("trx:0,false,tci;")
        self.a.emit("trx:1,false;")
        self._audio(self.a, 0, 1.0)                             # ljudet tillbaka direkt
        self.assertEqual(self._starts(), 1, "no restart after TX when audio returns")

    def test_watchdog_restarts_when_audio_does_not_return_after_tx(self):
        lines = self._watch()
        self.client.send("trx:0,true,tci;")
        self.a.emit("trx:1,true;")
        time.sleep(1.0)
        self.assertEqual(self._starts(), 1)
        self.client.send("trx:0,false,tci;")
        self.a.emit("trx:1,false;")
        t_end = time.time()
        self.assertTrue(wait_for(lambda: self._starts() >= 2, timeout=3))   # verkligt fel: ljudet kom inte
        self.assertGreaterEqual(time.time() - t_end, 0.35, "silence counted from the end of TX")
        self.assertTrue(any("no RX audio from 'A'" in l for l in lines))

    def test_watchdog_repeated_ft8_cycles_no_restart(self):
        lines = self._watch()
        for _ in range(8):                                      # nedskalade FT8-perioder: sändning 0,8 s, mottagning 0,4 s
            self.client.send("trx:0,true,tci;")
            self.a.emit("trx:1,true;")
            time.sleep(0.8)
            self.client.send("trx:0,false,tci;")
            self.a.emit("trx:1,false;")
            self._audio(self.a, 0, 0.4)
        self.assertEqual(self._starts(), 1, "8 TX cycles without audio restart")
        self.assertFalse([l for l in lines if "no RX audio" in l])

    def test_watchdog_full_duplex_other_station_transmits(self):
        lines = self._watch(ear_tx_same_radio=False)            # öra Ramnäs (A), sändning Blecket (B)
        self.client.send("trx:0,true,tci;")
        self.assertTrue(wait_for(lambda: "trx:1,true,tci;" in self.b.texts))
        self.b.emit("trx:1,true;")
        self._audio(self.a, 0, 1.5)                             # A tar emot hela tiden: inget att göra
        self.assertEqual(self._starts(), 1)
        self.assertFalse([l for l in lines if "no RX audio" in l])
        time.sleep(0.2)                                          # A tystnar medan B sänder: verkligt fel på A
        self.assertTrue(wait_for(lambda: self._starts() >= 2, timeout=3))
        self.assertTrue(any("no RX audio from 'A'" in l for l in lines))
        self.client.send("trx:0,false,tci;")

    def test_watchdog_audio_continuing_during_tx_is_forwarded(self):
        self._watch()
        self.client.send("trx:0,true,tci;")
        self.a.emit("trx:1,true;")
        got = []
        end = time.time() + 1.0
        self.client.settimeout(0.05)
        while time.time() < end:                                # full duplex i radion: ljudet fortsätter
            self.a.emit(block(frames.RX_AUDIO_STREAM, 0))
            try:
                m = self.client.recv()
                if isinstance(m, bytes) and frames.stream_type(m) == frames.RX_AUDIO_STREAM:
                    got.append(m)
            except Exception:
                pass
            time.sleep(0.02)
        self.assertGreater(len(got), 10, "RX audio during TX reaches WSJT-X")
        self.assertEqual(self._starts(), 1)
        self.client.send("trx:0,false,tci;")

    def test_watchdog_waits_for_tx_from_another_source(self):
        lines = self._watch()
        self.a.emit("trx:0,true;")                              # paddel, makro eller ExpertSDR: ingen PTT från WSJT-X
        time.sleep(1.5)
        self.assertEqual(self._starts(), 1)
        self.assertFalse([l for l in lines if "no RX audio" in l])
        self.a.emit("tune:0,true;")
        self.a.emit("trx:0,false;")                             # tune pågår fortfarande
        time.sleep(1.0)
        self.assertEqual(self._starts(), 1)
        self.a.emit("tune:0,false;")
        self.assertTrue(wait_for(lambda: self._starts() >= 2, timeout=3))   # inget ljud efter: verkligt fel

    def test_watchdog_long_tx_rechecks_state_without_audio_restart(self):
        import tci_bridge as tb
        old = tb.TX_STATE_RECHECK_S
        tb.TX_STATE_RECHECK_S = 0.8
        try:
            lines = self._watch()
            self.a.emit("trx:0,true;")                          # lång sändning, ingen trx:false
            self.assertTrue(wait_for(lambda: "TRX:0;" in self.a.texts, timeout=3))   # läsfråga efter gränsen
            self.a.emit("trx:0,true;")                          # radion svarar: sänder fortfarande
            time.sleep(1.2)                                      # en kontroll till hinner göras
            self.assertGreaterEqual(self.a.texts.count("TRX:0;"), 2, "asks again after the same time")
            self.assertEqual(self._starts(), 1, "no audio restart during long TX")
            self.assertFalse([l for l in lines if "no RX audio" in l])
            self.assertEqual(sum("reading the TX state again" in l for l in lines), 1)
            self.a.emit("trx:0,false;")                         # svaret visar att sändningen är slut
            t_end = time.time()
            self.assertTrue(wait_for(lambda: self._starts() >= 2, timeout=3))   # inget ljud efter: verkligt fel
            self.assertGreaterEqual(time.time() - t_end, 0.35)
        finally:
            tb.TX_STATE_RECHECK_S = old

    def test_watchdog_long_tx_no_reply_keeps_waiting(self):
        import tci_bridge as tb
        old = tb.TX_STATE_RECHECK_S
        tb.TX_STATE_RECHECK_S = 0.5
        try:
            lines = self._watch()
            self.a.emit("tune:0,true;")                         # radion svarar aldrig på frågan
            time.sleep(2.0)
            self.assertIn("TUNE:0;", self.a.texts)
            self.assertEqual(self._starts(), 1, "no reply is not an audio fault")
            self.assertFalse([l for l in lines if "no RX audio" in l])
        finally:
            tb.TX_STATE_RECHECK_S = old

    def test_watchdog_waits_while_ear_link_is_down_and_audio_restarts_on_reconnect(self):
        lines = self._watch()
        conns_before = self.links["A"].connections
        for c in list(self.a.conns):                            # radion tappar anslutningen
            c.close()
        self.assertTrue(wait_for(lambda: not self.links["A"].is_connected, timeout=3))
        down_starts = self._starts()
        time.sleep(1.0)                                          # länken nere längre än vaktens gräns
        self.assertTrue(wait_for(lambda: self.links["A"].connections > conns_before, timeout=6))
        self.assertTrue(wait_for(lambda: self._starts() == down_starts + 1, timeout=3))
        self.assertFalse([l for l in lines if "no RX audio" in l], "no watchdog restart while the link was down")
        self._audio(self.a, 0, 0.8)
        self.assertEqual(self._starts(), down_starts + 1, "exactly one restart, by the reconnection")


class TxTimingTest(unittest.TestCase):
    """Ren tidslogik med falsk klocka (inga sockets, inga trådar)."""

    def test_first_non_silent_block_is_timed_separately_from_first_block(self):
        now = [100.0]
        t = TxTiming(clock=lambda: now[0])
        now[0] = 100.002
        t.radio_echo()
        now[0] = 100.060
        t.chrono()
        now[0] = 100.115
        t.audio(0.0)                      # tyst block
        now[0] = 100.400
        t.audio(0.8)                      # tonen startar
        now[0] = 100.650
        t.audio(0.8)
        now[0] = 102.000
        line = t.summary()
        self.assertIn("radio echo +2 ms", line)
        self.assertIn("first TX_CHRONO +60 ms", line)
        self.assertIn("first TX audio +115 ms", line)
        self.assertIn("first non-silent audio +400 ms", line)
        self.assertIn("PTT off 2000 ms", line)
        self.assertIn("3 TX audio blocks", line)
        self.assertIn("peak 0.800", line)

    def test_unknown_peak_and_missing_events_are_shown_as_dashes(self):
        t = TxTiming(clock=lambda: 5.0)
        t.audio(None)
        line = t.summary()
        self.assertIn("radio echo -", line)
        self.assertIn("first non-silent audio -", line)
        self.assertIn("peak ?", line)


class DialAndRx2Test(unittest.TestCase):
    """Ramnäs = A (RX2 = mottagare 1), Blecket = B (RX1 = mottagare 0). Frekvensen styrs av WSJT-X."""

    def setUp(self):
        self.a = FakeRadio("SunSDR2PRO", extra_hello=["vfo:0,0,3573000;", "vfo:1,0,14074000;",
                                                      "modulation:1,digu;"])
        self.b = FakeRadio("SunSDR2DX", extra_hello=["vfo:0,0,7074000;"])
        self.events = queue.Queue()
        self.links = {}
        for key, r in (("A", self.a), ("B", self.b)):
            link = TciLink(key, "127.0.0.1", r.port, self.events)
            self.links[key] = link
            link.start()
        self.assertTrue(wait_for(lambda: all(l.hello for l in self.links.values())))
        self.mapping = br.Mapping("A", 1, "A", 1)                 # läge 1: Ramnäs RX2 / Ramnäs RX2
        self.guarded = []
        self.bridge = TciBridge(self.links, lambda: self.mapping, port=0,
                                echo_guard=lambda k, n, a: self.guarded.append((k, n, tuple(a))))
        self.bridge.start()
        self.port = self.bridge._server._srv.getsockname()[1]
        self.client = websocket.create_connection("ws://127.0.0.1:%d" % self.port, timeout=3)
        self.hello = []
        while True:
            m = self.client.recv()
            self.hello.append(m)
            if "ready;" in m:
                break

    def tearDown(self):
        try:
            self.client.close()
        except Exception:
            pass
        self.bridge.stop()
        for l in self.links.values():
            l.stop()
        self.a.stop()
        self.b.stop()

    def test_hello_shows_the_tx_cells_own_frequency_as_receiver_0(self):
        self.assertIn("vfo:0,0,14074000;", self.hello)           # Ramnäs RX2, inte RX1:s 3573000
        self.assertNotIn("vfo:0,0,3573000;", self.hello)

    def test_ramnas_rx1_never_addressed(self):
        for cmd in ("vfo:0,0,14074000;", "modulation:0,digu;", "audio_samplerate:48000;", "audio_start:0;",
                    "trx:0,true,tci;", "drive:0,20;", "rx_mute:0,false;", "trx:0,false,tci;"):
            self.client.send(cmd)
        self.assertTrue(wait_for(lambda: any(t.lower().startswith("trx:1,false") for t in self.a.texts)))
        for t in self.a.texts:
            name, _, rest = t.partition(":")
            if name.upper() in br.ARG0_RX:
                self.assertEqual(rest.rstrip(";").split(",")[0], "1", t)       # aldrig mottagare 0 (RX1)

    def _recv_until(self, wanted):
        for _ in range(40):
            try:
                if self.client.recv().lower() == wanted:
                    return True
            except Exception:
                return False
        return False

    def test_mode_already_set_on_the_radio_is_answered_by_the_bridge(self):
        # radion står redan på digu och svarar därför inte, WSJT-X väntar annars förgäves
        self.client.send("modulation:0,digu;")
        self.assertTrue(self._recv_until("modulation:0,digu;"))

    def test_mode_different_from_the_radios_is_not_answered_by_the_bridge(self):
        self.client.send("modulation:0,cw;")
        self.assertFalse(self._recv_until("modulation:0,cw;"))

    def _reconnect(self):
        """Ny klient (ersätter den gamla); returnerar hello-meddelandena."""
        try:
            self.client.close()
        except Exception:
            pass
        self.client = websocket.create_connection("ws://127.0.0.1:%d" % self.port, timeout=3)
        hello = []
        while True:
            m = self.client.recv()
            hello.append(m)
            if "ready;" in m:
                return hello

    def _texts(self, radio, prefix):
        return [t for t in radio.texts if t.lower().startswith(prefix)]

    def test_mode_switch_writes_dial_to_new_rx_cell_and_vfo_b_split_to_new_tx_cell(self):
        for cmd in ("vfo:0,0,14074000;", "vfo:0,1,14073000;", "split_enable:0,true;"):
            self.client.send(cmd)
        self.assertTrue(wait_for(lambda: "split_enable:1,true;" in self.a.texts))
        self.mapping = br.Mapping("A", 1, "B", 0)                  # sänder nu Blecket, hör Ramnäs RX2
        self.bridge.on_mapping_changed()
        self.assertTrue(wait_for(lambda: "VFO:0,1,14073000;" in self.b.texts
                                 and "SPLIT_ENABLE:0,true;" in self.b.texts))
        self.assertEqual(self._texts(self.b, "vfo:0,0"), [])       # nya TX-cellen får ingen dial
        self.mapping = br.Mapping("B", 0, "B", 0)                  # hör nu Blecket också
        self.bridge.on_mapping_changed()
        self.assertTrue(wait_for(lambda: "VFO:0,0,14074000;" in self.b.texts))

    def test_dial_follows_rx_cell_and_vfo_b_follows_tx_cell_only(self):
        self.mapping = br.Mapping("A", 1, "B", 0)                  # RX Ramnäs RX2, TX Blecket
        self.bridge.on_mapping_changed()
        self.a.emit("vfo:1,0,5000000;")                            # ratt på RX-cellen: dialen i WSJT-X följer
        self.assertEqual(self.client.recv(), "vfo:0,0,5000000;")
        self.b.emit("vfo:0,0,7074000;")                            # TX-cellens VFO A hör inte till klientens bild
        time.sleep(0.2)
        self.b.emit("vfo:0,1,7073000;")
        self.assertEqual(self.client.recv(), "vfo:0,1,7073000;")   # TX-cellens VFO B gör det
        self.assertEqual(self._texts(self.b, "vfo"), [])           # och bron skickar inget tillbaka

    def test_hello_dial_is_the_rx_cells_vfo_a(self):
        self.mapping = br.Mapping("A", 1, "B", 0)
        hello = self._reconnect()
        self.assertIn("device:SunSDR2DX;", hello)                  # hello i övrigt från TX-cellen
        self.assertIn("vfo:0,0,14074000;", hello)                  # dialen: Ramnäs RX2, inte Blecket
        self.assertNotIn("vfo:0,0,7074000;", hello)

    def test_copy_to_tx_cell_sets_vfo_a_vfo_b_split_and_mode(self):
        self.mapping = br.Mapping("A", 1, "B", 0)
        self.bridge.on_mapping_changed()
        ok, _ = self.bridge.copy_frequency("A", 1, "B", 0)
        self.assertTrue(ok)
        self.assertTrue(wait_for(lambda: "SPLIT_ENABLE:0,true;" in self.b.texts))
        for cmd in ("MODULATION:0,digu;", "VFO:0,0,14074000;", "VFO:0,1,14074000;"):
            self.assertTrue(wait_for(lambda c=cmd: c in self.b.texts), cmd)

    def test_copy_keeps_wsjt_split_difference(self):
        self.mapping = br.Mapping("A", 1, "B", 0)
        self.bridge.on_mapping_changed()
        self.client.send("vfo:0,0,14074000;")
        self.client.send("vfo:0,1,14073000;")
        self.assertTrue(wait_for(lambda: "vfo:0,1,14073000;" in self.b.texts))
        self.assertTrue(self.bridge.copy_frequency("A", 1, "B", 0)[0])
        self.assertTrue(wait_for(lambda: "VFO:0,1,14073000;" in self.b.texts))   # 14074000 - 1000 Hz

    def test_copy_to_rx_only_cell_leaves_vfo_b_and_split_alone(self):
        self.mapping = br.Mapping("A", 1, "B", 0)
        self.bridge.on_mapping_changed()
        self.assertTrue(self.bridge.copy_frequency("B", 0, "A", 1)[0])
        self.assertTrue(wait_for(lambda: "VFO:1,0,7074000;" in self.a.texts))
        self.assertEqual(self._texts(self.a, "vfo:1,1"), [])
        self.assertEqual(self._texts(self.a, "split_enable"), [])

    def test_copy_refused_during_ptt_and_for_unknown_source(self):
        self.mapping = br.Mapping("A", 1, "B", 0)
        self.assertFalse(self.bridge.copy_frequency("B", 5, "A", 1)[0])      # okänd källcell
        self.client.send("trx:0,true,tci;")
        self.assertTrue(wait_for(lambda: "trx:0,true,tci;" in self.b.texts))
        self.assertFalse(self.bridge.copy_frequency("A", 1, "B", 0)[0])

    def test_echo_guard_called_for_every_command_the_bridge_sends(self):
        self.client.send("vfo:0,0,14074000;")
        self.assertTrue(wait_for(lambda: ("A", "VFO", ("1", "0", "14074000")) in self.guarded))


if __name__ == "__main__":
    unittest.main()
