import unittest

import tx_cells
from encoder_router import EncoderRouter
from station import default_station


class Idle:
    active = False
    busy = False
    ptt_active = False


class Router:
    """The real set_ear / set_tx / apply_tx / handle_tci, without keyers, sidetone or threads."""
    set_ear = EncoderRouter.set_ear
    set_tx = EncoderRouter.set_tx
    apply_tx = EncoderRouter.apply_tx
    handle_tci = EncoderRouter.handle_tci
    _valid = EncoderRouter._valid
    _cellname = EncoderRouter._cellname

    def __init__(self, station):
        self.station = station
        self.sent = []
        self.voice_keyer = Idle()
        self.macro_keyer = Idle()
        self._trx_owners = set()

    def _send(self, key, cmd):
        self.sent.append((key, cmd))

    def _log(self, _text):
        pass

    def _guard(self, *_a, **_k):
        pass

    def tci(self, radio, name, *args):
        self.handle_tci({"radio": radio, "kind": "cmd", "name": name, "args": list(args)})


class TxCellTests(unittest.TestCase):
    def setUp(self):
        self.station = default_station()              # Local port 50001 (2 RX), Remote port 40001 (1 RX)
        self.router = Router(self.station)
        self.bridge = Idle()
        self.up = True

    def move(self, which, port=50001, rx=1, vfo="a"):
        return tx_cells.move(self.station, self.router, self.bridge, lambda _r: self.up, which,
                             {"port": port, "rx": rx, "vfo": vfo})

    def test_status_names_the_cells_by_port(self):
        state = tx_cells.status(self.station, lambda _r: True)
        self.assertEqual(state["tx_cell"], {"port": 50001, "rx": 0, "vfo": "a", "connected": True})

    def test_tx_moves_and_split_and_tune_are_turned_off_on_the_receiver_it_leaves(self):
        self.router.tci("local", "SPLIT_ENABLE", "0", "true")
        self.router.tci("local", "TUNE", "0", "true")
        reply = self.move("tx")
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["tx_cell"]["rx"], 1)
        self.assertIn(("local", "TUNE:0,false;"), self.router.sent)
        self.assertIn(("local", "SPLIT_ENABLE:0,false;"), self.router.sent)

    def test_tx_is_not_moved_while_transmitting(self):
        for name, args in (("TRX", ("0", "true")), ("TRX", ("1", "true"))):
            self.router.tci("local", name, *args)
            reply = self.move("tx", port=40001, rx=0)
            self.assertFalse(reply["ok"])
            self.assertIn("transmitting", reply["error"])
            self.router.tci("local", name, args[0], "false")
        self.assertEqual(self.station.tx, (0, 0, 0))
        self.assertEqual(self.router.sent, [])

    def test_tune_on_another_receiver_blocks_the_move(self):
        self.router.tci("remote", "TUNE", "0", "true")
        self.assertIn("TUNE is on", self.move("tx")["error"])

    def test_bridge_ptt_and_keyers_block_the_move(self):
        self.bridge.ptt_active = True
        self.assertFalse(self.move("tx")["ok"])
        self.bridge.ptt_active = False
        self.router._trx_owners.add("paddle")
        self.assertFalse(self.move("tx")["ok"])
        self.router._trx_owners.clear()
        self.router.voice_keyer.active = True
        self.assertFalse(self.move("tx")["ok"])

    def test_ear_moves_even_while_transmitting_and_tx_needs_a_connected_radio(self):
        self.router.tci("local", "TRX", "0", "true")
        self.assertTrue(self.move("ear")["ok"])
        self.router.tci("local", "TRX", "0", "false")
        self.up = False
        self.assertIn("not connected", self.move("tx")["error"])

    def test_bad_requests(self):
        self.assertFalse(self.move("tx", port=1)["ok"])
        self.assertFalse(self.move("tx", rx=5)["ok"])
        self.assertFalse(self.move("tx", vfo="c")["ok"])


if __name__ == "__main__":
    unittest.main()
