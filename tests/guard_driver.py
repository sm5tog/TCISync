# -*- coding: utf-8 -*-
"""TCISync's real router and keyers against one fake radio and a running TX guard, driven over stdin.

Used by ft8skim's integration test: guard_driver.py <guard port> <radio port>. Each line "use" on stdin tries every
manual way of starting a transmission; "stop" ends them. Every command answers with one line."""
import os
import queue
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import encoder_router
import ftc_reservation
from station import default_station
from tci_link import TciLink
from test_ftc_reservation import FakeTone


def main(guard_port, radio_port):
    guard = ftc_reservation.Reservations(guard_port).start()
    station = default_station()
    radio = station.by_key("local")
    radio.ip, radio.port = "127.0.0.1", radio_port
    links = {"local": TciLink("local", radio.ip, radio.port, queue.Queue())}
    links["local"].start()
    encoder_router.Sidetone = FakeTone
    router = encoder_router.EncoderRouter(station, links, log=lambda _t: None)
    TciLink.gate = guard.allowed
    router.set_refusal(lambda key: guard.blocked(radio.ip, radio.port) if key == "local" else None)
    end = time.time() + 15
    while not (guard.connected and links["local"].is_connected) and time.time() < end:
        time.sleep(0.05)
    print("ready", flush=True)
    station.tx = (station.index_of("local"), 0)
    radio.rx[0].mode = "cw"
    for line in sys.stdin:
        if line.strip() == "use":
            router._ptt(True)
            router._toggle_tune()
            router.play_macro("CQ", "")
            router._trx_owner("paddle")(True)
            router._send_keyer(True, 0)
        else:
            router._send_keyer(False, 60)
            router._trx_owner("paddle")(False)
            router.stop_macros()
            if radio.tune:
                router._toggle_tune()
            router._ptt(False)
        time.sleep(0.5)
        print("done %d" % router.sidetone.ons, flush=True)
    router.stop()
    links["local"].stop()
    guard.stop()


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]))
