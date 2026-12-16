#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tx_cells.py - the ear and TX cells for other programs (stationhub, SM5K Remote).

One responsibility: tell where the ear and TX are and move them on request. TCISync owns both; the move itself goes
through EncoderRouter.set_ear / set_tx (same cleanup as a click in the window). A move of TX is refused while
anything transmits. A cell is named by the radio's TCI port, the receiver (0 = RX1) and the VFO ("a" / "b").
"""

VFOS = ("a", "b")


def describe(station, cell, connected):
    radio = station.radios[cell[0]]
    return {"port": radio.port, "rx": cell[1], "vfo": VFOS[cell[2]], "connected": bool(connected(radio))}


def status(station, connected):
    """connected(radio) -> True when the radio's TCI link is up."""
    return {"ear_cell": describe(station, station.ear, connected),
            "tx_cell": describe(station, station.tx, connected)}


def busy_reason(station, router, bridge):
    """Why TX cannot be moved now, or "". A TUNE on the receiver TX sits on does not count: the move turns it off."""
    if bridge.ptt_active:
        return "WSJT-X is transmitting"
    if router.voice_keyer.active or router.macro_keyer.busy or router._trx_owners:
        return "a macro or the paddle is transmitting"
    for index, radio in enumerate(station.radios):
        for rx in radio.rx:
            leaving = (index, rx.index) == (station.tx[0], station.tx[1])
            if rx.tune_on and not leaving:
                return "TUNE is on (%s RX%d)" % (radio.name, rx.index + 1)
            if rx.trx_on and not (leaving and rx.tune_on):
                return "transmitting (%s RX%d)" % (radio.name, rx.index + 1)
    return ""


def move(station, router, bridge, connected, which, req):
    """which is "ear" or "tx"; req carries port, rx and vfo. Returns the reply for the control interface."""
    port, rx, vfo = req.get("port"), req.get("rx"), req.get("vfo", "a")
    if not isinstance(rx, int) or isinstance(rx, bool) or vfo not in VFOS:
        return {"ok": False, "error": "rx must be an integer and vfo 'a' or 'b'"}
    found = [i for i, radio in enumerate(station.radios) if radio.port == port]
    if not found:
        return {"ok": False, "error": "no radio on TCI port %r" % (port,)}
    radio = station.radios[found[0]]
    if not 0 <= rx < radio.rx_count:
        return {"ok": False, "error": "no such receiver"}
    cell = (found[0], rx, VFOS.index(vfo))
    if which == "tx":
        if not connected(radio):
            return {"ok": False, "error": "%s is not connected" % radio.name}
        if cell != station.tx:
            reason = busy_reason(station, router, bridge)
            if reason:
                return {"ok": False, "error": "TX not moved: " + reason}
        ok = router.set_tx(cell)
    else:
        ok = router.set_ear(cell)
    reply = {"ok": bool(ok)}
    reply.update(status(station, connected))
    return reply
