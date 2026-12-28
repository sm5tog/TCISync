#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync.py - SunSync bidirektionell frekvenssynk mellan de två radiorna (steg 6).

Valfritt läge (`station.sync_mode`). När det är på reläas ett urval RX-parametrar
åt båda hållen mellan Ramnäs och Blecket, så de hålls på samma frekvens (och ev.
mode/RIT/filter). Portat ur SM5KRigSyncs bevisade relä-logik.

Dubbel-TX-skydd: allowlist, inte blocklist. Bara RX-parametrar reläas, ALDRIG
sändningskommandon (TRX, TUNE, DRIVE, CW_*, KEYER, MON_*, SPLIT). Synken sänder
alltså aldrig. Ett värde vi själva reläat ut skyddas av en eko-spärr så det inte
studsar tillbaka i en loop när radion bekräftar ändringen.

Spots (SPOT/SPOT_DELETE/SPOT_CLEAR, kommer via TCI från jtspots) reläas ALLTID mellan
radiorna, oberoende av synk-läget, så samma spots visas på båda panoramabilderna.

Vid lås-påslag snäpps remoten till RX1 direkt via `align()` (frågar RX1 om nuvarande
värden; svaren reläas), i stället för att bara reläa framtida ändringar.

RX-mappning: den lokala radions RX2 (mottagare 1) ↔ remote-radions RX1 (mottagare 0). FT8 går
på den lokala RX1 sedan 2026-12-09, så CW och SSB ligger på RX2. Har den lokala radion bara en
mottagare paras den ihop med remotens. Övriga mottagare reläas inte.
"""

import time

ECHO_WINDOW_S = 1.5     # hur länge ett nyss reläat värde skyddas mot att studsa tillbaka


class Sync:
    def __init__(self, station, links, log=None):
        self.station = station
        self.links = links                  # {radio_key: TciLink}
        self._log = log or (lambda _t: None)
        self._guard = {}                    # (radio_key, name, args) -> tidsstämpel
        # Per-parameter-väljare (defaults: frekvens + mode på, som SM5KRigSync).
        self.sync_vfo = True                # VFO A (kanal 0)
        self.sync_mod = True                # MODULATION
        self.sync_vfob = False              # VFO B (kanal 1) + kanalaktivering
        self.sync_rit = False               # RIT_ENABLE/RIT_OFFSET
        self.sync_filter = False            # RX_FILTER_BAND

    def ignore_echo(self, radio_key, name, args):
        """Någon annan del av programmet (Freq-knapparna) skickade just detta kommando till radion.
        Radions eko av det ska inte reläas av synken (annars kan den kopierade frekvensen ändra den andra
        radions RX1). Samma eko-spärr som synkens egna relän."""
        self._guard[(radio_key, name, tuple(args))] = time.time()

    def _sync_rx(self, radio_key):
        """Mottagaren (som text, så som TCI skickar den) som ingår i synken på den radion."""
        local = self.station.radios[0]
        return "1" if radio_key == local.key and local.rx_count > 1 else "0"

    def _other(self, source_key):
        for r in self.station.radios:
            if r.key != source_key:
                return r.key
        return None

    def _send(self, target_key, name, args):
        """Reläa ett kommando och minns det kort (eko-spärr)."""
        self._guard[(target_key, name, tuple(args))] = time.time()
        link = self.links.get(target_key)
        if link is not None:
            link.send("%s:%s;" % (name, ",".join(args)))

    def relay(self, ev):
        """Ett inkommande TCI-kommando (dict med radio/name/args). Spots reläas ALLTID
        (oberoende av synk-läget); övriga parametrar bara när synk-låset är på och de är
        i allowlisten. Reläas till den andra radion."""
        if ev.get("kind") != "cmd":
            return
        source = ev["radio"]
        name = ev["name"]
        args = ev["args"]

        gkey = (source, name, tuple(args))
        ts = self._guard.pop(gkey, None)
        if ts is not None and time.time() - ts < ECHO_WINDOW_S:
            return                          # eko av vår egen relä, inte en ny ändring

        target = self._other(source)
        if target is None:
            return

        # Spots (från jtspots via TCI) reläas alltid, oberoende av synk-läget.
        if name in ("SPOT", "SPOT_DELETE", "SPOT_CLEAR"):
            self._send(target, name, args)
            return

        # Övriga parametrar bara när synk-låset är på.
        if not self.station.sync_mode:
            return

        src_rx, dst_rx = self._sync_rx(source), self._sync_rx(target)
        if name == "VFO" and len(args) >= 3 and args[0] == src_rx:
            ch = args[1]
            if ch == "0" and self.sync_vfo:
                self._send(target, "VFO", [dst_rx, "0", args[2]])
            elif ch == "1" and self.sync_vfob:
                self._send(target, "VFO", [dst_rx, "1", args[2]])
        elif name == "MODULATION" and self.sync_mod and len(args) >= 2 and args[0] == src_rx:
            self._send(target, "MODULATION", [dst_rx, args[1]])
        elif name == "RX_CHANNEL_ENABLE" and self.sync_vfob and len(args) >= 3 \
                and args[0] == src_rx and args[1] == "1":
            self._send(target, "RX_CHANNEL_ENABLE", [dst_rx, args[1], args[2]])
        elif name in ("RIT_ENABLE", "RIT_OFFSET") and self.sync_rit \
                and len(args) >= 2 and args[0] == src_rx:
            self._send(target, name, [dst_rx] + list(args[1:]))
        elif name == "RX_FILTER_BAND" and self.sync_filter and len(args) >= 3 and args[0] == src_rx:
            self._send(target, "RX_FILTER_BAND", [dst_rx, args[1], args[2]])
        # Allt annat (TRX, TUNE, DRIVE, CW_*, KEYER, MON_*, SPLIT_ENABLE, ...) ignoreras alltid.

    def align(self):
        """Snäpp remoten till den lokala synkmottagaren vid lås-påslag. Frågar den (Ramnäs RX2) om
        nuvarande värden för de påslagna parametrarna; svaren kommer in som TCI-event och
        reläas av relay() till den andra radion (kräver att sync_mode redan är på). Så
        remoten hamnar rätt direkt i stället för att vänta på nästa manuella ändring."""
        master = self.station.radios[0]         # Ramnäs = referens
        rx = self._sync_rx(master.key)
        q = []
        if self.sync_vfo:
            q.append("VFO:%s,0;" % rx)
        if self.sync_vfob:
            q.append("VFO:%s,1;" % rx)
        if self.sync_mod:
            q.append("MODULATION:%s;" % rx)
        if self.sync_rit:
            q += ["RIT_OFFSET:%s;" % rx, "RIT_ENABLE:%s;" % rx]
        if self.sync_filter:
            q.append("RX_FILTER_BAND:%s;" % rx)
        link = self.links.get(master.key)
        if link is not None:
            for c in q:
                link.send(c)
