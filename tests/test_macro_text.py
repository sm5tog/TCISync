import time

from macro_text import RttyTextReader, line


class _Cw:
    def __init__(self, rx, text="CQ DE SM5K", status=None):
        self._rx, self._s = rx, (text, status)

    def start(self):
        pass

    def rx(self):
        return self._rx

    def status(self):
        return self._s


class _Rtty:
    def status(self, rx, vfo_hz, mode):
        return "RTTY %d %d %s" % (rx, vfo_hz, mode), None


def test_cw_text_follows_the_decoder_and_names_its_receiver():
    assert line(1, "cw", 14022000, _Cw(1), _Rtty()) == ("CQ DE SM5K", None)
    text, status = line(0, "CW", 14022000, _Cw(1), _Rtty())     # window RX1, decoder on RX2: text shown, source named
    assert text == "CQ DE SM5K" and "RX2" in status and "ear" in status


def test_decoder_not_running():
    assert line(1, "CW", 1, _Cw(None, "", "cwskim VFO window not running"), _Rtty())[1] == \
        "CW text: cwskim VFO window not running"


def test_digital_goes_to_rtty_and_other_modes_have_no_text():
    assert line(0, "digu", 14090742.0, _Cw(1), _Rtty()) == ("RTTY 0 14090742 DIGU", None)
    assert line(0, "USB", 14200000, _Cw(1), _Rtty()) == ("", "RX1 is in USB: no text")


def test_rtty_reader_without_server():
    r = RttyTextReader("http://127.0.0.1:1/text", interval=0.05)
    assert r.status(0, 14090000, "DIGU") == ("", "RTTY text: waiting for the RTTY window in cwskim")
    time.sleep(0.2)
    r.stop()
