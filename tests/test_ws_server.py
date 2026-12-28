# -*- coding: utf-8 -*-
"""The WebSocket server (ws_server.py)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import websocket

from ws_server import WsServer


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


if __name__ == "__main__":
    unittest.main()
