"""Sändkön i ws_server.WsConnection (v0.26.1): send_* får aldrig blockera när klienten slutar läsa."""
import os
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import ws_server  # noqa: E402


def _pair():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    sock, _ = srv.accept()
    srv.close()
    cli.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    return sock, cli


def _read_frames(cli, n, timeout=5.0):
    cli.settimeout(timeout)
    buf, out = b"", []
    while len(out) < n:
        buf += cli.recv(65536)
        while len(buf) >= 2:
            ln, off = buf[1] & 0x7F, 2
            if ln == 126:
                if len(buf) < 4:
                    break
                ln, off = int.from_bytes(buf[2:4], "big"), 4
            elif ln == 127:
                if len(buf) < 10:
                    break
                ln, off = int.from_bytes(buf[2:10], "big"), 10
            if len(buf) < off + ln:
                break
            out.append((buf[0] & 0x0F, buf[off:off + ln]))
            buf = buf[off + ln:]
    return out


class SendQueueTest(unittest.TestCase):
    def test_send_does_not_block_when_client_stops_reading(self):
        sock, cli = _pair()
        conn = ws_server.WsConnection(sock)
        block = b"\0" * 16384
        t0 = time.monotonic()
        for _ in range(200):                      # ~3,2 MB, långt över socketbuffertarna
            conn.send_binary(block)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(conn.dropped_binary, 0)
        frames = _read_frames(cli, 200)           # klienten läser igen: allt kommer fram
        self.assertEqual(len(frames), 200)
        conn.close()
        cli.close()

    def test_order_of_text_and_binary_kept(self):
        sock, cli = _pair()
        conn = ws_server.WsConnection(sock)
        conn.send_text("a;")
        conn.send_binary(b"\1\2")
        conn.send_text("b;")
        frames = _read_frames(cli, 3)
        self.assertEqual(frames, [(ws_server.OP_TEXT, b"a;"), (ws_server.OP_BIN, b"\1\2"), (ws_server.OP_TEXT, b"b;")])
        conn.close()
        cli.close()

    def test_full_queue_drops_oldest_binary_never_text(self):
        old = ws_server.MAX_QUEUED_BINARY
        ws_server.MAX_QUEUED_BINARY = 100000
        try:
            sock, cli = _pair()
            conn = ws_server.WsConnection(sock)
            conn.send_text("first;")
            for _ in range(400):
                conn.send_binary(b"\0" * 16384)
            conn.send_text("last;")
            self.assertGreater(conn.dropped_binary, 0)
            cli.settimeout(5)
            data = b""
            deadline = time.monotonic() + 5
            while b"last;" not in data and time.monotonic() < deadline:
                data += cli.recv(1 << 20)
            self.assertIn(b"first;", data)
            self.assertIn(b"last;", data)
            conn.close()
            cli.close()
        finally:
            ws_server.MAX_QUEUED_BINARY = old

    def test_send_after_peer_gone_raises_connection_error(self):
        sock, cli = _pair()
        conn = ws_server.WsConnection(sock)
        cli.close()
        deadline = time.monotonic() + 5
        with self.assertRaises(ConnectionError):
            while time.monotonic() < deadline:
                conn.send_binary(b"\0" * 16384)
                time.sleep(0.001)
        conn.close()


if __name__ == "__main__":
    unittest.main()
