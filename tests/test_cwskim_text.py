import json, threading, http.server, time
from cwskim_text import CwskimTextReader


def _serve(payload):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            b = json.dumps(payload).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _wait(r, cond):
    for _ in range(50):
        if cond(r.status()):
            return True
        time.sleep(0.05)
    return False


def test_text_and_status():
    srv = _serve({"text": "CQ DE SM5K", "ok": True})
    r = CwskimTextReader("http://127.0.0.1:%d/text" % srv.server_port, interval=0.05); r.start()
    assert _wait(r, lambda s: s == ("CQ DE SM5K", None))
    r.stop(); srv.shutdown()


def test_no_audio_status_keeps_text():
    srv = _serve({"text": "AB", "ok": False, "status": "no audio from the radio"})
    r = CwskimTextReader("http://127.0.0.1:%d/text" % srv.server_port, interval=0.05); r.start()
    assert _wait(r, lambda s: s == ("AB", "no audio from the radio"))
    r.stop(); srv.shutdown()


def test_server_missing():
    r = CwskimTextReader("http://127.0.0.1:1/text", interval=0.05)
    assert r.status() == ("", "cwskim VFO window not running")
