# -*- coding: utf-8 -*-
"""Tester för styrgränssnittet (bridge_control.py).
Körs med: python -m unittest discover -s tests"""

import json
import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bridge_control import ControlServer


class ControlServerTest(unittest.TestCase):
    def setUp(self):
        self.seen = []

        def handler(req):
            self.seen.append(req)
            if req["cmd"] == "boom":
                raise RuntimeError("boom")
            return {"ok": True, "echo": req}

        self.srv = ControlServer(handler, port=0)
        self.srv.start()
        self.port = self.srv._srv.getsockname()[1]
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        self.f = self.sock.makefile("rb")

    def tearDown(self):
        self.f.close()
        self.sock.close()
        self.srv.stop()

    def ask(self, raw):
        self.sock.sendall(raw)
        return json.loads(self.f.readline().decode("utf-8"))

    def test_request_reply(self):
        r = self.ask(b'{"cmd": "status"}\n')
        self.assertTrue(r["ok"])
        self.assertEqual(self.seen, [{"cmd": "status"}])

    def test_two_requests_in_one_packet_get_two_replies(self):
        self.sock.sendall(b'{"cmd": "a"}\n{"cmd": "b"}\n')
        self.assertEqual(json.loads(self.f.readline())["echo"]["cmd"], "a")
        self.assertEqual(json.loads(self.f.readline())["echo"]["cmd"], "b")

    def test_bad_json_and_missing_cmd_keep_the_connection(self):
        self.assertFalse(self.ask(b"not json\n")["ok"])
        self.assertFalse(self.ask(b'{"x": 1}\n')["ok"])
        self.assertFalse(self.ask(b"[1, 2]\n")["ok"])
        self.assertTrue(self.ask(b'{"cmd": "status"}\n')["ok"])

    def test_handler_exception_gives_error_reply_and_server_lives(self):
        r = self.ask(b'{"cmd": "boom"}\n')
        self.assertFalse(r["ok"])
        self.assertIn("boom", r["error"])
        self.assertTrue(self.ask(b'{"cmd": "status"}\n')["ok"])

    def test_stop_closes_connections(self):
        self.srv.stop()
        try:
            self.assertEqual(self.f.readline(), b"")        # ren stängning
        except ConnectionResetError:
            pass                                            # Windows ger återställd anslutning
        self.assertFalse(self.srv.running)


if __name__ == "__main__":
    unittest.main()
