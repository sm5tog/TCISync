import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import qso  # noqa: E402
from panel_functions import DEFAULT_MACROS, DEFAULT_RTTY_MACROS  # noqa: E402


def test_fill_replaces_and_reports_actions():
    assert qso.fill("[CALL] [EXCH]-[EXCH]-[MYCALL]", mycall="SM5K", call="DL5BAW", nr="001") == (
        "DL5BAW 599-001-599-001-SM5K", False, False, True)
    assert qso.fill("[CALL] [EXCH]", mycall="SM5K", call="DL5BAW")[0] == "DL5BAW 599"
    assert qso.fill("TU [SAVE]")[:3] == ("TU", True, False)
    assert qso.fill("[CLEAR]")[:3] == ("", False, True)


def test_default_tu_logs_in_both_modes():
    assert "[SAVE]" in DEFAULT_MACROS[2]["text"] and "[SAVE]" in DEFAULT_RTTY_MACROS[2]["text"]


def test_next_nr_keeps_three_digits():
    assert qso.next_nr("001") == "002" and qso.next_nr("099") == "100" and qso.next_nr("") == ""


def test_call_locks_and_vfo_move_starts_over():
    q = qso.Qso()
    q.update(14080000, "DL5BAW", [(99.0, "186")], 100.0)
    assert (q.call, q.rcvd) == ("DL5BAW", "186")
    q.lock(100.0)
    q.update(14080000, "ON5GQ", [(99.0, "186")], 101.0)          # someone else heard: the call stays
    assert q.call == "DL5BAW"
    q.update(14080000, "ON5GQ", [(110.0, "042")], 111.0)         # his number after our call
    assert q.rcvd == "042"
    q.update(14081000, "ON5GQ", [], 112.0)
    assert (q.call, q.rcvd) == ("ON5GQ", "")


def test_typed_fields_are_not_overwritten():
    q = qso.Qso()
    q.type_call("ja1abc")
    q.type_rcvd("7")
    q.update(14080000, "DL5BAW", [(99.0, "186")], 100.0)
    assert (q.call, q.rcvd) == ("JA1ABC", "7")
    q.type_call("")
    q.update(14080000, "DL5BAW", [], 101.0)
    assert q.call == "DL5BAW"


def test_adif_record():
    a = qso.build_adif("DL5BAW", datetime(2026, 12, 12, 18, 30, 5, tzinfo=timezone.utc), 14082300.0, "RTTY",
                       "SM5K", "JO89CS", stx="001", srx="186")
    for part in ("<CALL:6>DL5BAW", "<BAND:3>20m", "<MODE:4>RTTY", "<FREQ:9>14.082300", "<STX:1>1", "<SRX:3>186",
                 "<MY_GRIDSQUARE:6>JO89CS", "<TIME_ON:6>183005"):
        assert part in a
    assert a.endswith("<EOR>")


def _record(call="DL5BAW"):
    return qso.build_adif(call, datetime(2026, 12, 12, tzinfo=timezone.utc), 14082300.0, "RTTY", "SM5K")


def test_log_writes_sends_once_and_knows_worked(tmp_path):
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:       # stands in for Log4OM
        server.bind(("127.0.0.1", 0))
        server.settimeout(3)
        log = qso.QsoLog(str(tmp_path / "l.adi"), port=server.getsockname()[1], running=lambda: True)
        log.save(_record(), "DL5BAW").join(3)
        assert server.recv(4000).decode().startswith("<CALL:6>DL5BAW")
    assert log.status == "Logged DL5BAW"
    assert log.save(_record(), "DL5BAW") is None and "NOT logged again" in log.status
    again = qso.QsoLog(str(tmp_path / "l.adi"))
    assert again.worked("DL5BAW", 14090000, "RTTY") and not again.worked("DL5BAW", 7040000, "RTTY")


def test_log_keeps_record_when_log4om_is_closed(tmp_path):
    log = qso.QsoLog(str(tmp_path / "l.adi"), running=lambda: False)
    log.save(_record(), "DL5BAW").join(3)
    assert "NOT in Log4OM" in log.status
    assert "DL5BAW" in (tmp_path / "l.adi").read_text()


def test_logged_call_is_not_filled_in_again():
    q = qso.Qso()
    q.update(7046470, "LZ1YF", [(99.0, "148")], 100.0)
    q.done(100.0)
    q.update(7046470, "LZ1YF", [(99.0, "148")], 101.0)
    assert (q.call, q.rcvd) == ("", "")
    q.update(7046470, "", [], 102.0)
    q.update(7046470, "LZ1YF", [], 103.0)
    assert q.call == ""
    q.update(7046470, "HG2DX", [], 104.0)          # another station
    assert q.call == "HG2DX"
    q.done(104.0)
    q.update(7050000, "HG2DX", [], 105.0)          # another frequency
    assert q.call == "HG2DX"


def _when():
    return datetime(2026, 12, 12, 17, 32, tzinfo=timezone.utc)


def test_sent_line_lands_where_it_happened_and_stays_there():
    t = qso.TxLog()
    t.merge("CQ OL7J OL7J CQ")
    t.sent("SM5K", 2.0, _when(), 100.0)
    assert t.merge("CQ OL7J OL7J CQ") == "CQ OL7J OL7J CQ\n>> 17:32z SM5K"
    later = "CQ OL7J OL7J CQ SM5K 599 196 CQ OL7J OL7J CQ"          # the same words again must not move it
    assert t.merge(later) == "CQ OL7J OL7J CQ\n>> 17:32z SM5K\nSM5K 599 196 CQ OL7J OL7J CQ"
    assert t.merge(later[6:]) == later[6:15].strip() + "\n>> 17:32z SM5K\n" + later[15:].strip()


def test_queued_presses_grow_one_line_and_stop_marks_it():
    t = qso.TxLog()
    t.sent("SM5K", 2.0, _when(), 100.0)
    t.sent("SM5K", 1.0, _when(), 101.0)
    assert t.merge("") == ">> 17:32z SM5K SM5K"
    t.sent("TU", 2.0, _when(), 110.0)                       # the first one has ended: a new line
    t.stop(111.0)
    assert t.merge("HI") == ">> 17:32z SM5K SM5K\n>> 17:32z TU  [stopped]\nHI"


def test_sent_line_goes_to_the_top_when_its_text_has_scrolled_away():
    t = qso.TxLog()
    t.merge("ABCDEFGHIJKLMNOPQRSTUVWX")
    t.sent("SM5K", 2.0, _when(), 100.0)
    assert t.merge("0123456789 0123456789 0123456789").startswith(">> 17:32z SM5K\n")


def test_moved_vfo_clears_the_sent_lines():
    t = qso.TxLog()
    t.tune(7053942)
    t.sent("SM5K", 2.0, _when(), 100.0)
    t.tune(7053960)
    assert t.merge("") != ""
    t.tune(7049000)
    assert t.merge("") == ""
