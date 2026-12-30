#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""freq_copy.py - the Freq buttons: copy one place's frequency and mode to the other.

One responsibility: tell which receiver each place means, and write the copy to the radio. Ramnäs is the local
radio's RX2, or RX1 when "ramnas_rx" is 0 under "wsjt_bridge" in the settings (the key keeps its old name).
Blecket is the remote radio's RX1. Refused while anything transmits.
"""

PLACES = ("ramnas", "blecket")
SPLIT_DELTA_LIMIT_HZ = 20000          # a larger gap between VFO B and VFO A is not a split offset


def local_cell_rx(setting, rx_count):
    """Receiver index on the local radio: setting 0 = RX1, anything else = RX2. None when it has too few."""
    idx = 0 if setting == 0 else 1
    return idx if rx_count > idx else None


def place_cells(station, ramnas_rx):
    """{'ramnas': (radio_key, rx), 'blecket': (radio_key, rx)}; a missing radio or receiver has no entry."""
    cells = {}
    for radio in station.radios:
        rx = local_cell_rx(ramnas_rx, radio.rx_count) if radio.place == "local" else None
        if rx is not None:
            cells["ramnas"] = (radio.key, rx)
        elif radio.place == "remote":
            cells["blecket"] = (radio.key, 0)
    return cells


QO100_HZ = 1_000_000_000              # at or above this the radio runs the QO-100 transverter band


def copy_cell(station, links, src, dst, echo_guard=None):
    """Drag copy of one VFO to another. src and dst are (radio_key, rx, vfo) with vfo 0 = A and 1 = B, any radio.
    The target gets the frequency, and the mode too when it is VFO A (the mode belongs to the receiver, so a VFO B
    target only follows in frequency). Nothing is sent while anything transmits, to a radio that is not connected,
    or when the copy would move the target to or from the QO-100 band. Returns (ok, text)."""
    if transmitting(station):
        return False, "not during transmission"
    if src == dst:
        return False, "source and target are the same cell"
    source = station.by_key(src[0]).rx[src[1]]
    target = station.by_key(dst[0]).rx[dst[1]]
    freq = source.freq[src[2]]
    if freq is None:
        return False, "source frequency not known yet"
    link = links.get(dst[0])
    if link is None or not link.is_connected:
        return False, "target radio is not connected"
    freq = int(freq)
    if dst[2] == 0 and target.freq[0] is not None and (freq >= QO100_HZ) != (target.freq[0] >= QO100_HZ):
        return False, "QO-100 is not changed by copying"

    def send(name, *args):
        if echo_guard is not None:
            echo_guard(dst[0], name, args)          # Sync must not relay the radio's echo back to the source
        link.send("%s:%s;" % (name, ",".join(args)))

    rx = str(dst[1])
    if dst[2] == 0 and source.mode and source.mode != target.mode:
        send("MODULATION", rx, source.mode)
    send("VFO", rx, str(dst[2]), str(freq))
    return True, "%d Hz" % freq


def transmitting(station):
    return any(rx.trx_on for radio in station.radios for rx in radio.rx)


def copy_frequency(station, links, src, dst, echo_guard=None):
    """src and dst are (radio_key, rx). Copies VFO A and mode. When TX sits on the target's VFO B, that VFO gets
    the new frequency plus the source's split offset. Returns (ok, text)."""
    if transmitting(station):
        return False, "not during transmission"
    if src == dst:
        return False, "source and target are the same cell"
    source = station.by_key(src[0]).rx[src[1]]
    freq = source.freq[0]
    if freq is None:
        return False, "source frequency not known yet"

    def send(name, *args):
        if echo_guard is not None:
            echo_guard(dst[0], name, args)          # Sync must not relay the radio's echo back to the source
        links[dst[0]].send("%s:%s;" % (name, ",".join(args)))

    rx = str(dst[1])
    if source.mode:
        send("MODULATION", rx, source.mode)
    send("VFO", rx, "0", str(int(freq)))
    text = "%d Hz" % int(freq)
    if station.tx == (station.index_of(dst[0]), dst[1], 1):
        delta = 0 if source.freq[1] is None else int(source.freq[1]) - int(freq)
        delta = delta if abs(delta) <= SPLIT_DELTA_LIMIT_HZ else 0
        send("VFO", rx, "1", str(int(freq) + delta))
        text += ", TX %+d Hz" % delta
    return True, text
