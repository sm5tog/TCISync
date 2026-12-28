#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tcisync_qt.py - TCISync (by SM5K), Qt-gränssnittet (PySide6).

Ersätter det tidigare customtkinter-fönstret (samma funktioner, samma inställningsfil). Cockpit
med öra/TX-mus-modell: vänsterklick på en frekvenscell = öra (grön ram, du hör), högerklick = TX
(orange ram, du sänder). Encodern stämmer den ena, E-Coder-knapp 13 växlar öra/TX. Knapp 14 =
tillfällig TX-lyssning, knapp 12 dess läge. "Hörs nu"-fyllning visar var ljudet kommer från.
Ljud (audio.py), styrning (encoder_router.py) och synk (sync.py) hänger på stationen.

Trådregel: allt som rör widgetar sker på GUI-tråden. Andra trådar (styrservern, uppdateringskollen)
skickar en signal via `Bus`, Qt köar den till GUI-tråden. Frekvenscellerna målas själva
(FreqCell.paintEvent), de uppdateras bara när text eller färg ändrats.

Trim-läge: `python tcisync.py --tweak` visar reglage för textstorlek och cellmått.
"""

import base64
import numpy as np
import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton,
                               QSizePolicy, QSlider, QVBoxLayout, QWidget)

import ee_theme as th
import win_snap
from app_icon import set_app_icon
from station import auto_station
from tci_link import TciLink
import ftc_reservation
from encoder_router import EncoderRouter
from audio import AudioSwitch
from sync import Sync
from tci_bridge import TciBridge, DEFAULT_PORT as BRIDGE_DEFAULT_PORT
from bridge_router import Mapping, companion_rx, local_cell_rx
from bridge_control import ControlServer, DEFAULT_PORT as CONTROL_DEFAULT_PORT
import tx_cells
from hotkeys import MacroHotkeys
from macro_window import MacroWindow
from cw_text import CwTextReader
from cwskim_text import CwskimTextReader
import macro_text
import skimmer_windows
import qso
import rtty_gen
from qso_row import QsoRow
from panel_functions import (DEFAULT_RTTY_MACROS, FUNCTION_CATALOG, MACRO_COUNT, migrate_macros,
                             normalize_macros)
from tci_proxy import TciProxy, DEFAULT_PORT as PROXY_DEFAULT_PORT
from ecoder_hid import EcoderHid
from ecoder_decode import Decoder, load_mapping
from ecoder_leds import LedController
from tcisync import (VERSION, BRIDGE_PLACES, BRIDGE_TX_LIVE, BRIDGE_ROLE_TEXT, HID_RETRY_S,
                     HID_SILENCE_S, _BASE_DIR, DONATE_URL, HELP_URL, UPDATE_REPO,
                     UPDATE_CHECK_URL, UPDATE_CHECK_MS, UPDATER_NAME, load_settings,
                     save_settings, DEFAULT_CW_SETTINGS, FREQ_SCALE, HEAD_SCALE, STATUS_SCALE,
                     CELL_W, CELL_H, _build_slots, all_rx, visible_panels, fmt_freq, fmt_split)

M = th.METRICS
WINDOW_H = 153      # fönsterhöjd (px), samma som rotorfönstret så att fönstren linjerar


def _px_font(role, scale=1.0, bold=False):
    """QFont i pixlar för en tema-roll (Consolas för frekvensrollerna, annars Segoe UI)."""
    base = th.FONT.get(role, th.FONT["body"])
    family = th.FONT["freq_family"] if role in ("freq_main", "freq_secondary") else th.FONT["family"]
    f = QFont(family)
    f.setPixelSize(max(1, round(base * scale)))
    f.setBold(bool(bold))
    return f


def _btn_qss(bg, hover=None, fg=None):
    return ("QPushButton{background:%s;color:%s;border:none;border-radius:%dpx;padding:0px 6px}"
            "QPushButton:hover{background:%s}" % (
                bg, fg or th.color("btn_text"), M["radius"], hover or bg))


def apply_theme(app):
    """Fusion med mörk palett härledd ur ExpertSDR3-paletten (ee_theme.PALETTE)."""
    app.setStyle("Fusion")
    pal = QPalette()
    for role, token in ((QPalette.Window, "bg_surface"), (QPalette.WindowText, "text_primary"),
                        (QPalette.Base, "bg_control"), (QPalette.AlternateBase, "bg_surface"),
                        (QPalette.Text, "text_primary"), (QPalette.Button, "btn_idle_bg"),
                        (QPalette.ButtonText, "btn_text"), (QPalette.Highlight, "accent_blue"),
                        (QPalette.HighlightedText, "btn_text_on_accent"),
                        (QPalette.ToolTipBase, "bg_control"), (QPalette.ToolTipText, "text_primary"),
                        (QPalette.PlaceholderText, "text_secondary")):
        pal.setColor(role, QColor(th.color(token)))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(th.color("text_disabled")))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(th.color("text_disabled")))
    app.setPalette(pal)


def set_topmost(widget, on):
    """Alltid överst via Windows-API (ingen omskapning av fönstret, till skillnad från
    setWindowFlag + show)."""
    try:
        import win32con
        import win32gui
        win32gui.SetWindowPos(int(widget.winId()),
                              win32con.HWND_TOPMOST if on else win32con.HWND_NOTOPMOST,
                              0, 0, 0, 0,
                              win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
    except Exception:
        pass


class Bus(QObject):
    """Signaler från andra trådar till GUI-tråden (Qt köar dem automatiskt)."""
    control = Signal(object)     # (req, box, done) från kontrollservern
    update = Signal(str)         # ny versionstagg från uppdateringskollen


class FreqCell(QWidget):
    """En frekvenscell: yttre ring = öra, inre ring = TX, fyllning = hörs nu. Målas själv."""

    def __init__(self, key, owner, font, cell_w, cell_h):
        super().__init__()
        self.key = key
        self.owner = owner
        self.text = fmt_freq(None)
        self._outer = th.color("bg_control")
        self._inner = th.color("bg_control")
        self._fill = th.color("bg_control")
        self.setFont(font)
        self.set_cell_size(cell_w, cell_h)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def set_cell_size(self, cell_w, cell_h):
        self.setFixedSize(cell_w + 24, cell_h + 16)

    def set_text(self, text):
        if text != self.text:
            self.text = text
            self.update()

    def set_rings(self, outer, inner, fill):
        if (outer, inner, fill) != (self._outer, self._inner, self._fill):
            self._outer, self._inner, self._fill = outer, inner, fill
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        bg = QColor(th.color("bg_control"))
        r = QRectF(self.rect())
        p.setBrush(bg)
        p.setPen(QPen(QColor(self._outer), 2))
        p.drawRoundedRect(r.adjusted(1, 1, -1, -1), M["radius"], M["radius"])
        p.setBrush(QColor(self._fill))
        p.setPen(QPen(QColor(self._inner), 2))
        p.drawRoundedRect(r.adjusted(5, 5, -5, -5), M["radius"] - 1, M["radius"] - 1)
        p.setPen(QColor(th.color("text_freq")))
        p.setFont(self.font())
        p.drawText(self.rect(), Qt.AlignCenter, self.text)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.owner._cell_click(self.key, "ear")
        elif event.button() == Qt.RightButton:
            self.owner._cell_click(self.key, "tx")
        event.accept()

    def contextMenuEvent(self, event):
        event.accept()      # högerklick är TX-markören, inte fönstermenyn

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self.owner._cell_wheel(self, event.position().x(), delta)
        event.accept()


class LinkLabel(QLabel):
    """Klickbar länktext (öppnar webbläsaren), orange vid hovring."""

    def __init__(self, text, url, parent=None):
        super().__init__(text, parent)
        self._url = url
        self.setCursor(Qt.PointingHandCursor)
        self.setAlignment(Qt.AlignCenter)
        self._paint(False)

    def _paint(self, hot):
        col = th.color("accent_orange_bright") if hot else th.color("text_secondary")
        self.setStyleSheet("color:%s" % col)

    def enterEvent(self, _event):
        self._paint(True)

    def leaveEvent(self, _event):
        self._paint(False)

    def mousePressEvent(self, _event):
        webbrowser.open(self._url)


def _dialog(parent, title):
    dlg = QDialog(parent, Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.WindowCloseButtonHint)
    dlg.setWindowTitle(title)
    return dlg


def _button_row(buttons):
    """buttons = [(text, callback), ...] i en centrerad rad."""
    row = QHBoxLayout()
    row.addStretch(1)
    for text, cb in buttons:
        b = QPushButton(text)
        b.setFixedWidth(90)
        b.clicked.connect(lambda _=False, c=cb: c())
        row.addWidget(b)
    row.addStretch(1)
    return row


def _func_text(entry):
    """Knappmappningens text för en knapp: funktionens namn, "Macro 2" för makroplatser."""
    func = entry.get("func", "unused")
    if func == "macro":
        return "Macro %s" % entry.get("param", 1)
    return FUNCTION_CATALOG.get(func, FUNCTION_CATALOG["unused"])["label"]


def _note(text):
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setMinimumWidth(320)
    lbl.setStyleSheet("color:%s" % th.color("text_secondary"))
    return lbl


class Cockpit(QWidget):
    def __init__(self, tweak=False, classic=False, ontop=True):
        flags = Qt.Window
        if not (tweak or classic):
            flags |= Qt.FramelessWindowHint
        super().__init__(None, flags)
        self.tweak = tweak
        self.classic = classic
        self.ontop = ontop
        self.setWindowTitle("TCISync (by SM5K)  v%s" % VERSION)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(QPalette.Window, QColor(th.color("bg_app")))
        self.setPalette(pal)

        self.station = auto_station()
        station_names = load_settings().get("station_names", {})
        for r in self.station.radios:
            if r.key in station_names:
                r.name = station_names[r.key]
        self.slots = _build_slots(self.station, load_settings())
        self.events = queue.Queue()
        self.links = {}
        self.cells = {}          # (radio_key, rx_idx, vfo) -> FreqCell
        self.dots = []           # (QLabel, radio_key) per panel
        self.split_btns = {}     # (radio_key, rx_idx) -> QPushButton (Split + diff)
        self._split_text = {}
        self._dot_col = {}
        self._cw_win = None
        self._panel_win = None
        self._about_win = None
        self._macro_wins = {}       # None = TX-cellens ruta, 0 = RX1, 1 = RX2
        self._closed = False
        self._drag = None
        self._moved = False

        # Färgtokens en gång (heta uppdateringsloopen slår inte upp i dict).
        self._c_inv = th.color("bg_control")
        self._c_green = th.color("accent_green")
        self._c_green_b = th.color("accent_green_bright")
        self._c_orange = th.color("accent_orange")
        self._c_orange_b = th.color("accent_orange_bright")
        self._c_txred = th.color("status_tx")
        self._c_heard = th.color("bg_heard")
        self._c_conn = th.color("status_connected")
        self._c_disc = th.color("status_disconnected")

        self.scales = {"freq": FREQ_SCALE, "head": HEAD_SCALE, "status": STATUS_SCALE}
        self.cell_w = CELL_W
        self.cell_h = CELL_H
        self._scalable = []      # (widget, roll, grupp, fet)

        self.bus = Bus()
        self.bus.control.connect(self._on_control)
        self.bus.update.connect(self._show_update_available)

        cw_cfg = dict(DEFAULT_CW_SETTINGS)
        cw_cfg.update(load_settings().get("cw", {}))
        cfg = load_settings()
        if migrate_macros(cfg):     # före 0.29.0 låg makrotexten på E-Coder-knapparna
            save_settings(cfg)
            self._log("Macros moved from the E-Coder buttons to the macro list (slots 1-%d)"
                      % sum(1 for m in cfg["macros"] if m["text"] or m["voice"]))
        panel_map_cfg = cfg.get("panel_map", {})
        led_cfg = cfg.get("leds", {})
        self.router = EncoderRouter(
            self.station, self.links, log=self._log,
            cw_settings=cw_cfg, panel_map=panel_map_cfg,
            led_map=led_cfg.get("map"), backlight_on=led_cfg.get("backlight"),
            macros=cfg.get("macros"))
        self.router.rtty_macros = normalize_macros(cfg.get("rtty_macros") or DEFAULT_RTTY_MACROS)
        self.leds = None   # sätts i _start_hid() om E-Codern öppnas
        self.audio = AudioSwitch(self.station, self.links, log=self._log)
        self.sync = Sync(self.station, self.links, log=self._log)
        self._last_audible = self._audible_key()

        self._build_ui()

        for r in self.station.radios:
            link = TciLink(r.key, r.ip, r.port, self.events, name=r.name)
            self.links[r.key] = link
            link.start()

        bridge_cfg = load_settings().get("wsjt_bridge", {})
        self._bridge_rx = bridge_cfg.get("rx", "ramnas")      # "ramnas" (lokala radions RX2) | "blecket" (fjärrradions RX1)
        self._bridge_tx = bridge_cfg.get("tx", "ramnas")
        self._bridge_ramnas_rx = bridge_cfg.get("ramnas_rx", 1)   # local radio receiver for the bridge: 1 = RX2 (default), 0 = RX1
        self.bridge = TciBridge(self.links, self._bridge_mapping, log=self._bridge_log,
                                port=int(bridge_cfg.get("port", BRIDGE_DEFAULT_PORT)),
                                echo_guard=self.sync.ignore_echo)
        self.bridge.tx_audio_blocked = lambda: self.router.voice_keyer.active
        self._start_ftc_guard(cfg)
        self.router.audio_in_use = lambda k, r: self.bridge.running and self.bridge.audio_cell_in_use(k, r)
        # Makrofönstrets CW-textrad (cw_text.py); ljudet stoppas inte för en cell som bron använder.
        self.cw_text = CwTextReader(self.links, audio_in_use=self.router.audio_in_use, log=self._log)
        self.cwskim_text = CwskimTextReader()      # makrofönstrets CW-rad kommer från cwskims VFO-ruta (2026-12-12)
        self.rtty_text = macro_text.RttyTextReader()   # RTTY-text till RX-rutorna från cwskims RTTY-fönster
        self._wf_widths = {}
        q = cfg.get("qso", {})
        self._qso_cfg = {"mycall": q.get("mycall", "SM5K"), "grid": q.get("grid", ""), "nr": q.get("nr", "")}
        self.router.qso_values = {"mycall": self._qso_cfg["mycall"]}
        self.qso_log = qso.QsoLog(os.path.join(os.path.dirname(os.path.abspath(__file__)), "qso_log.adi"),
                                  port=int(q.get("port", 2236)))
        self._qsos = {}             # per macro window: qso.Qso
        self._tx_lines = {}         # per macro window: qso.TxLog
        self._bridge_shown = False
        self._bridge_btn_cache = {}
        if bridge_cfg.get("enabled"):
            self._bridge_start()
        self.control = ControlServer(self._control_request, log=self._bridge_log,
                                     port=int(bridge_cfg.get("control_port", CONTROL_DEFAULT_PORT)))
        if bridge_cfg.get("control"):
            self._control_start()

        self.hotkeys = MacroHotkeys(self._on_macro_key, log=self._log)
        if load_settings().get("macro_keys"):
            self.hotkeys.start()

        self.proxy = None
        if load_settings().get("tci_proxy", {}).get("enabled"):
            self._proxy_start()

        self._start_hid()

        self._update_available_tag = None
        self._pump_timer = QTimer(self)
        self._pump_timer.timeout.connect(self._pump)
        self._pump_timer.start(20)
        self._bridge_timer = QTimer(self)
        self._bridge_timer.timeout.connect(self._bridge_ui_tick)
        self._bridge_timer.start(250)
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self._update_check_tick)
        self._update_timer.start(UPDATE_CHECK_MS)
        QTimer.singleShot(0, self._update_check_tick)
        self._refresh()

    # ----- auto-uppdatering (samma mönster som jtspots) -------------------------
    def _update_check_tick(self):
        threading.Thread(target=self._check_for_update, daemon=True).start()

    @staticmethod
    def _version_tuple(v):
        v = v.strip().lstrip("vV")
        parts = []
        for p in v.split("."):
            try:
                parts.append(int(p))
            except ValueError:
                break
        return tuple(parts)

    def _check_for_update(self):
        """Frågar bara GitHubs 'senaste release'-tagg, laddar aldrig ner något själv. Körs på en
        bakgrundstråd, resultatet går via signalen till GUI-tråden. Tyst vid nätverksfel."""
        try:
            req = urllib.request.Request(UPDATE_CHECK_URL, headers={"User-Agent": "TCISync"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode("utf-8"))
            tag = data.get("tag_name", "")
            if self._version_tuple(tag) > self._version_tuple(VERSION):
                self.bus.update.emit(tag)
        except Exception:
            pass

    def _show_update_available(self, tag):
        if self._update_available_tag == tag:
            return
        self._update_available_tag = tag
        self.update_btn.setText("Update: %s" % tag)
        self.update_btn.show()
        self._log("New version %s available - click 'Update: %s' to install" % (tag, tag))

    def _launch_updater(self):
        """Bara meningsfullt i en fryst .exe (se tcisync_updater.py), loggar och avbryter annars."""
        if not getattr(sys, "frozen", False):
            self._log("Update is only available in the .exe build")
            return
        updater = os.path.join(_BASE_DIR, UPDATER_NAME)
        if not os.path.exists(updater):
            self._log("%s not found in the program folder" % UPDATER_NAME)
            return
        try:
            subprocess.Popen([updater, "--update"], cwd=_BASE_DIR)
        except Exception as e:
            self._log("Could not launch updater: %s" % e)
            return
        self.close()

    def _log(self, text):
        print(text, flush=True)

    def _start_ftc_guard(self, cfg):
        """FTC's reservation of a radio (ftc_reservation.py). Off unless "tx_guard": true stands in the settings."""
        self.ftc_guard = None
        TciLink.gate = None
        if cfg.get("tx_guard") is not True:
            return
        self.ftc_guard = guard = ftc_reservation.Reservations(int(cfg.get("tx_guard_port", ftc_reservation.PORT)),
                                                              log=self._bridge_log).start()

        def refusal(radio_key):
            radio = self.station.by_key(radio_key)
            return None if radio is None else guard.blocked(radio.ip, radio.port)

        TciLink.gate = guard.allowed
        self.router.set_refusal(refusal)
        self.bridge.tx_refused = refusal

    def _audible_key(self):
        return tuple(sorted(self.station.audible_cells()))

    def _key(self, cell):
        """(radio_idx, rx_idx, vfo) -> cell-nyckel (radio_key, rx_idx, vfo)."""
        return (self.station.radios[cell[0]].key, cell[1], cell[2])

    # ----- typsnitt -------------------------------------------------------------
    def _font(self, widget, role, group, bold=False):
        """Sätter ett skalat typsnitt och minns det så trim-läget kan skala om det."""
        widget.setFont(_px_font(role, self.scales[group], bold))
        self._scalable.append((widget, role, group, bold))

    def _rescale_fonts(self, group=None):
        for widget, role, g, bold in self._scalable:
            if group is None or g == group:
                widget.setFont(_px_font(role, self.scales[g], bold))
        self.adjustSize()

    # ----- HID (E-Coder) -------------------------------------------------------
    def _start_hid(self):
        self.hid = None
        self.stop_flag = threading.Event()
        self.mapping, _ = load_mapping()
        self.decoder = Decoder(self.mapping)
        hid = EcoderHid()
        try:
            hid.open()
        except OSError as e:
            self._log("E-Coder not opened: %s" % e)
            return
        self.hid = hid
        self.leds = LedController(hid)
        threading.Thread(target=self._reader_loop, daemon=True).start()

    def _hid_log(self, text):
        """HID connection events go to tcisync_hid.log (pythonw has no console)."""
        line = "%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), text)
        self._log(line)
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "tcisync_hid.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def _reconnect_hid(self):
        """Retry opening the E-Coder every HID_RETRY_S until it works or the
        app closes, then hand the new handle to the LED controller."""
        old = self.hid
        try:
            old.close()
        except Exception:
            pass
        while not self.stop_flag.wait(HID_RETRY_S):
            hid = EcoderHid()
            try:
                hid.open()
            except OSError as e:
                self._hid_log("E-Coder reopen failed: %s" % e)
                continue
            self.hid = hid
            if self.leds:
                self.leds.rebind(hid)
            self._hid_log("E-Coder reconnected")
            return

    def _reader_loop(self):
        # The panel streams ~500 reports/s even at rest, so HID_SILENCE_S
        # without a report means the handle is dead.
        last_rx = time.monotonic()
        while not self.stop_flag.is_set():
            try:
                r = self.hid.read(150)
                if r is None and time.monotonic() - last_rx > HID_SILENCE_S:
                    raise OSError("no reports for %d s" % HID_SILENCE_S)
            except OSError as e:
                if self.stop_flag.is_set():
                    break
                self._hid_log("E-Coder connection lost: %s" % e)
                self._reconnect_hid()
                last_rx = time.monotonic()
                continue
            if r is not None:
                last_rx = time.monotonic()
                for key, kind, value in self.decoder.feed(r):
                    self.events.put({"src": "panel", "key": key,
                                     "kind": kind, "value": value})

    # ----- UI ------------------------------------------------------------------
    def _build_ui(self):
        pad = M["panel_pad"]
        root = QVBoxLayout(self)
        root.setContentsMargins(pad, pad - 4, pad, 0)
        root.setSpacing(4)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(0, 0, 0, 0)
        wrap.setSpacing(M["gap"] * 2 + 4)
        self._wrap = wrap
        for slot in self.slots:
            wrap.addWidget(self._rx_panel(slot), 1)
        root.addLayout(wrap, 1)
        root.addWidget(self._sync_bar())
        if self.tweak:
            root.addWidget(self._tweak_bar())

    def _rx_panel(self, slot):
        radio_key, rxi, title = slot
        radio = self.station.by_key(radio_key)
        f = QFrame()
        f.setObjectName("panel")
        f.setStyleSheet("QFrame#panel{background:%s;border:1px solid %s;border-radius:%dpx}" % (
            th.color("bg_surface"), th.color("border"), M["radius"]))
        lay = QVBoxLayout(f)
        lay.setContentsMargins(M["panel_pad"], 5, M["panel_pad"], M["panel_pad"] - 4)
        lay.setSpacing(2)

        head = QHBoxLayout()
        head.setSpacing(5)
        dot = QLabel("●")
        dot.setStyleSheet("color:%s" % th.color("status_disconnected"))
        self._font(dot, "body", "head", True)
        head.addWidget(dot)
        self.dots.append((dot, radio_key))
        place = "local" if radio.place == "local" else "remote"
        titlbl = QLabel("%s   %s · %s" % (title, radio.name, place))
        titlbl.setStyleSheet("color:%s" % th.color("text_primary"))
        self._font(titlbl, "body", "head", True)
        head.addWidget(titlbl)
        head.addStretch(1)
        lay.addLayout(head)

        cells = QHBoxLayout()
        cells.setSpacing(M["gap"] * 2)
        for vfo in (0, 1):
            key = (radio_key, rxi, vfo)
            cell = FreqCell(key, self, _px_font("freq_main", self.scales["freq"], True),
                            self.cell_w, self.cell_h)
            self._scalable.append((cell, "freq_main", "freq", True))
            self.cells[key] = cell
            cells.addWidget(cell, 0, Qt.AlignCenter)
        lay.addLayout(cells)

        split_btn = QPushButton("Split")
        split_btn.setFixedHeight(M["btn_height"])
        split_btn.setStyleSheet(_btn_qss(th.color("btn_idle_bg"), th.color("btn_hover_bg")))
        self._font(split_btn, "split", "status", True)
        split_btn.clicked.connect(lambda _=False, rk=radio_key, i=rxi: self._on_split(rk, i))
        lay.addWidget(split_btn)
        lay.addStretch(1)       # extra höjd hamnar under knappen, innehållet ligger överst
        self.split_btns[(radio_key, rxi)] = split_btn
        return f

    def _rebuild_panels(self):
        """Bygger om RX-panelerna efter ändrat val (inställningen "rx_panels"). Bara widgets i
        GUI-tråden, inget nätverk eller disk. Öra/TX och radiolänkar rörs inte."""
        t0 = time.perf_counter()
        self.slots = _build_slots(self.station, load_settings())
        removed = set()
        while self._wrap.count():
            w = self._wrap.takeAt(0).widget()
            if w is not None:
                removed.add(w)
                removed.update(w.findChildren(QWidget))
                w.setParent(None)
                w.deleteLater()
        self._scalable = [e for e in self._scalable if e[0] not in removed]
        self.cells.clear()
        self.dots.clear()
        self.split_btns.clear()
        self._split_text.clear()
        self._dot_col.clear()
        for slot in self.slots:
            self._wrap.addWidget(self._rx_panel(slot), 1)
        self._refresh()
        self.adjustSize()
        self._log("Receivers: %d panel(s) shown (%.0f ms)" % (
            len(self.slots), (time.perf_counter() - t0) * 1000))

    def _open_receivers(self):
        """Väljer vilka mottagare (RX) som visas och i vilken ordning (Up/Down). Bockade RX ritas
        i listans ordning, också blandat mellan radiorna. Slår igenom direkt. Dolda RX fungerar
        som vanligt för E-Codern, bron och synken, de ritas bara inte."""
        win = _dialog(self, "Receivers")
        win.setAttribute(Qt.WA_DeleteOnClose)
        shown = visible_panels(self.station, load_settings())
        order = shown + [k for k in all_rx(self.station) if k not in shown]
        lst = QListWidget()
        lst.setMinimumWidth(260)
        for key, rxi in order:
            radio = self.station.by_key(key)
            item = QListWidgetItem("%s RX%d  (%s)" % (radio.name, rxi + 1, radio.place))
            item.setData(Qt.UserRole, (key, rxi))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if (key, rxi) in shown else Qt.Unchecked)
            lst.addItem(item)
        lst.setCurrentRow(0)
        lst.setFixedHeight(min(300, 26 * lst.count() + 8))

        def move(delta):
            row = lst.currentRow()
            new = row + delta
            if row < 0 or not 0 <= new < lst.count():
                return
            item = lst.takeItem(row)
            lst.insertItem(new, item)
            lst.setCurrentRow(new)

        side = QVBoxLayout()
        up = QPushButton("Up")
        down = QPushButton("Down")
        for b, d in ((up, -1), (down, 1)):
            b.setFixedWidth(70)
            b.clicked.connect(lambda _=False, dd=d: move(dd))
            side.addWidget(b)
        side.addStretch(1)
        body = QHBoxLayout()
        body.addWidget(lst)
        body.addLayout(side)
        msg = _note("")

        def on_ok():
            panels = []
            for i in range(lst.count()):
                it = lst.item(i)
                if it.checkState() == Qt.Checked:
                    panels.append(list(it.data(Qt.UserRole)))
            if not panels:
                msg.setText("Select at least one receiver.")
                return
            d = load_settings()
            d["rx_panels"] = panels
            d.pop("visible_rx", None)
            save_settings(d)
            self._rebuild_panels()
            win.accept()

        outer = QVBoxLayout(win)
        outer.addWidget(_note("Tick the receivers to show. The panels follow the order of the list."))
        outer.addLayout(body)
        outer.addWidget(msg)
        outer.addLayout(_button_row([("OK", on_ok), ("Cancel", win.reject)]))
        win.show()

    def _cell_click(self, key, which):
        radio_key, rxi, vfo = key
        cell = (self.station.index_of(radio_key), rxi, vfo)
        dirty = self.router.set_ear(cell) if which == "ear" else self.router.set_tx(cell)
        if dirty:
            self._refresh()

    @staticmethod
    def _digit_step_hz(cell, x):
        """Platsvärdet (i Hz) för siffran under pekaren i en frekvenscell, t.ex. "14.074.500"
        -> 100 om pekaren står på "5". Consolas är monospace, varje tecken (siffra eller punkt)
        är lika brett, så pixel -> tecken är en ren division."""
        text = cell.text
        if not text or not any(c.isdigit() for c in text):
            return None
        text_w = QFontMetrics(cell.font()).horizontalAdvance(text)
        char_w = text_w / float(len(text))
        if char_w <= 0:
            return None
        text_start = (cell.width() - text_w) / 2.0
        idx = int((x - text_start) // char_w)
        idx = max(0, min(len(text) - 1, idx))
        while idx > 0 and not text[idx].isdigit():
            idx -= 1
        if not text[idx].isdigit():
            return None
        digits_right = sum(1 for c in text[idx + 1:] if c.isdigit())
        return 10 ** digits_right

    def _cell_wheel(self, cell, x, delta):
        """Scrollhjul över en frekvenscell. Positionsberoende steglängd, ingen acceleration
        (designbeslut): riktningen avgör tecknet, siffran under pekaren stegets storlek.
        Öra/TX/split rörs inte, egen tuningväg (tune_cell_by) skild från E-Coderns."""
        step_hz = self._digit_step_hz(cell, x)
        if step_hz is None:
            return
        radio_key, rxi, vfo = cell.key
        idx = (self.station.index_of(radio_key), rxi, vfo)
        if self.router.tune_cell_by(idx, step_hz if delta > 0 else -step_hz):
            self._refresh()

    def _on_split(self, radio_key, rxi):
        if self.router.split_offset(radio_key, rxi):
            self._refresh()

    # ----- synk-stripa ---------------------------------------------------------
    def _sync_bar(self):
        bar = QFrame()
        bar.setObjectName("syncbar")
        bar.setStyleSheet("QFrame#syncbar{background:%s;border-radius:%dpx}" % (
            th.color("bg_surface"), M["radius"]))
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(6)

        self.sync_btn = QPushButton("Sync off")
        self.sync_btn.setFixedSize(90, M["btn_height"])
        self.sync_btn.setStyleSheet(_btn_qss(th.color("btn_idle_bg"), th.color("btn_hover_bg")))
        self._font(self.sync_btn, "small", "status", True)
        self.sync_btn.clicked.connect(self._on_sync_toggle)
        lay.addWidget(self.sync_btn)
        lay.addSpacing(4)

        params = [("vfo", "Frequency", "sync_vfo"), ("mod", "Mode", "sync_mod"),
                  ("vfob", "VFO B", "sync_vfob"), ("rit", "RIT", "sync_rit"),
                  ("filter", "Filter", "sync_filter")]
        self._sync_checks = {}
        check_qss = ("QCheckBox{color:%s}"
                     "QCheckBox::indicator{width:14px;height:14px;border:1px solid %s;"
                     "border-radius:2px;background:%s}"
                     "QCheckBox::indicator:checked{background:%s;border-color:%s}" % (
                         th.color("text_secondary"), th.color("btn_idle_border"),
                         th.color("bg_control"), th.color("accent_blue"),
                         th.color("accent_blue_bright")))
        for key, label, attr in params:
            cb = QCheckBox(label)
            cb.setChecked(bool(getattr(self.sync, attr)))
            cb.setStyleSheet(check_qss)
            self._font(cb, "label", "status", False)
            cb.clicked.connect(lambda checked, a=attr: setattr(self.sync, a, bool(checked)))
            lay.addWidget(cb)
            self._sync_checks[key] = cb
        lay.addStretch(1)

        # Visas bara om en nyare version hittats (se _show_update_available).
        self.update_btn = QPushButton("")
        self.update_btn.setFixedHeight(M["btn_height"])
        self.update_btn.setStyleSheet(_btn_qss(th.color("accent_blue"), th.color("accent_blue_bright")))
        self._font(self.update_btn, "small", "status", True)
        self.update_btn.clicked.connect(self._launch_updater)
        self.update_btn.hide()
        lay.addWidget(self.update_btn)

        # WSJT-bron: en knapp per plats (grön RX, röd TX, orange RX+TX, grå av) och två knappar som
        # kopierar en plats frekvens till den andra. Visas när bron är påslagen. Pricken i
        # etiketten: grå utan klient, blå när WSJT-X är ansluten.
        self.bridge_frame = QWidget()
        bl = QHBoxLayout(self.bridge_frame)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        self.bridge_label = QLabel("WSJT ●")
        self.bridge_label.setStyleSheet("color:%s" % th.color("text_secondary"))
        self._font(self.bridge_label, "label", "status", False)
        bl.addWidget(self.bridge_label)
        self.bridge_place_btns = {}
        for place in BRIDGE_PLACES:
            b = QPushButton("")
            b.setFixedSize(64, M["btn_height"])
            b.setStyleSheet(_btn_qss(th.color("btn_idle_bg"), fg=th.color("btn_text_on_accent")))
            self._font(b, "small", "status", True)
            b.clicked.connect(lambda _=False, p=place: self._on_bridge_place(p))
            bl.addWidget(b)
            self.bridge_place_btns[place] = b
        fl = QLabel("Freq")
        fl.setStyleSheet("color:%s" % th.color("text_secondary"))
        self._font(fl, "label", "status", False)
        bl.addSpacing(4)
        bl.addWidget(fl)
        self.bridge_copy_btns = {}
        for src, dst in (("ramnas", "blecket"), ("blecket", "ramnas")):
            b = QPushButton("")
            b.setFixedSize(64, M["btn_height"])
            b.setStyleSheet(_btn_qss(th.color("btn_idle_bg"), th.color("btn_hover_bg")))
            self._font(b, "small", "status", True)
            b.clicked.connect(lambda _=False, s=src, d=dst: self._on_bridge_copy(s, d))
            bl.addWidget(b)
            self.bridge_copy_btns[(src, dst)] = b
        self.bridge_frame.hide()
        lay.addWidget(self.bridge_frame)

        # cwskims CW- och RTTY-fönster. Visas bara när "skimmer_dir" pekar på cwskim.
        folder = load_settings().get("skimmer_dir", "")
        if skimmer_windows.available(folder):
            for text, title, args in skimmer_windows.WINDOWS:
                b = QPushButton(text)
                b.setFixedSize(44, M["btn_height"])
                b.setStyleSheet(_btn_qss(th.color("btn_idle_bg"), th.color("btn_hover_bg")))
                self._font(b, "small", "status", True)
                b.setToolTip("Open the %s skimmer window" % text)
                b.clicked.connect(lambda _=False, b=b, f=folder, t=title, a=args: self._on_skimmer(b, f, t, a))
                lay.addWidget(b)

        # Rent ASCII-tecken ("alltid överst") i stället för emoji.
        self.ontop_btn = QPushButton("^")
        self.ontop_btn.setFixedSize(28, M["btn_height"])
        self._font(self.ontop_btn, "small", "status", True)
        self.ontop_btn.clicked.connect(self._on_ontop_toggle)
        lay.addWidget(self.ontop_btn)
        self._paint_ontop_btn()
        return bar

    def _skimmer_opener(self):
        """Callback for the SK button of the macro windows (opens the CW skimmer window), or None without cwskim."""
        folder = load_settings().get("skimmer_dir", "")
        if not skimmer_windows.available(folder):
            return None
        _text, title, args = skimmer_windows.WINDOWS[0]
        return lambda button: self._on_skimmer(button, folder, title, args)

    def _on_skimmer(self, button, folder, title, args):
        try:
            if skimmer_windows.open_window(folder, title, args) == "started":
                button.setEnabled(False)          # no second start while the window is loading
                self._await_skimmer(button, title, time.monotonic() + 60)
        except Exception as e:
            self._log("Skimmer window: %s" % e)

    def _await_skimmer(self, button, title, deadline):
        """Unlock the button when the window is there (a cold start has taken over 20 s), at the latest after 60 s."""
        if skimmer_windows.exists(title) or time.monotonic() > deadline:
            button.setEnabled(True)
        else:
            QTimer.singleShot(500, lambda: self._await_skimmer(button, title, deadline))

    # ----- WSJT-bro -------------------------------------------------------------
    def _bridge_cells(self):
        """{'ramnas': (radio_key, rx_idx), 'blecket': (radio_key, rx_idx)} efter roll, inte namn:
        Ramnäs = lokala radions RX2 (RX1 när "ramnas_rx" är 0 under wsjt_bridge, sedan 0.31.1), Blecket = fjärrradions RX1.
        Saknas en radio (eller den valda lokala mottagaren) saknas dess post."""
        cells = {}
        for r in self.station.radios:
            rx = local_cell_rx(self._bridge_ramnas_rx, r.rx_count) if r.place == "local" else None
            if rx is not None:
                cells["ramnas"] = (r.key, rx)
            elif r.place == "remote":
                cells["blecket"] = (r.key, 0)
        return cells

    def _bridge_mapping(self):
        c = self._bridge_cells()
        rx, tx = c[self._bridge_rx], c[self._bridge_tx]
        return Mapping(rx[0], rx[1], tx[0], tx[1])

    def _bridge_station_name(self, cell_id):
        key = self._bridge_cells().get(cell_id, (None,))[0]
        radio = self.station.by_key(key) if key else None
        return radio.name if radio else cell_id

    def _on_bridge_mode(self, rx_id, tx_id):
        if self.bridge.ptt_active:
            self._bridge_log("WSJT bridge: mode change ignored during transmission")
            return
        cells = self._bridge_cells()
        if rx_id not in cells or tx_id not in cells:
            return
        self._bridge_rx, self._bridge_tx = rx_id, tx_id
        d = load_settings()
        cfg = d.get("wsjt_bridge", {})
        cfg.update({"rx": rx_id, "tx": tx_id})
        d["wsjt_bridge"] = cfg
        save_settings(d)
        self._bridge_log("WSJT bridge: RX %s, TX %s" % (rx_id, tx_id))
        self.bridge.on_mapping_changed()
        self._bridge_ui_tick()

    def _bridge_role(self, place):
        rx, tx = self._bridge_rx == place, self._bridge_tx == place
        return "both" if rx and tx else "rx" if rx else "tx" if tx else "off"

    def _on_bridge_place(self, place):
        """Ett klick stegar platsen RX > TX > RX+TX; den andra platsen blir den som blir över."""
        other = BRIDGE_PLACES[1] if place == BRIDGE_PLACES[0] else BRIDGE_PLACES[0]
        rx, tx = {"rx": (other, place), "tx": (place, place),
                  "both": (place, other), "off": (place, place)}[self._bridge_role(place)]
        self._on_bridge_mode(rx, tx)

    def _on_bridge_copy(self, src_id, dst_id):
        """Kopierar frekvensen (och mode) från en plats cell till den andras."""
        if self.bridge.ptt_active:
            self._bridge_log("WSJT bridge: frequency copy ignored during transmission")
            return
        cells = self._bridge_cells()
        if src_id not in cells or dst_id not in cells:
            return
        (src_key, src_rx), (dst_key, dst_rx) = cells[src_id], cells[dst_id]
        ok, text = self.bridge.copy_frequency(src_key, src_rx, dst_key, dst_rx)
        self._bridge_log("WSJT bridge: copy frequency %s > %s: %s%s" % (
            self._bridge_station_name(src_id), self._bridge_station_name(dst_id),
            "" if ok else "refused, ", text))

    def _bridge_set(self, key, btn, text=None, bg=None, hover=None):
        """Sätter text och färg bara när något ändrats (undviker onödiga stilomräkningar)."""
        state = (text, bg, hover)
        if self._bridge_btn_cache.get(key) == state:
            return
        self._bridge_btn_cache[key] = state
        if text is not None:
            btn.setText(text)
        if bg is not None:
            btn.setStyleSheet(_btn_qss(bg, hover or bg, th.color("btn_text_on_accent")))

    def _bridge_log(self, text):
        """Bryggans händelser till tcisync_bridge.log bredvid skriptet (pythonw har ingen konsol)."""
        line = "%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), text)
        self._log(line)
        try:
            with open(os.path.join(_BASE_DIR, "tcisync_bridge.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def _bridge_start(self):
        cells = self._bridge_cells()
        if len(cells) < 2:
            self._bridge_log("WSJT bridge: needs a local radio with two receivers and a remote radio")
            return
        if self._bridge_rx not in cells or self._bridge_tx not in cells:
            self._bridge_rx = self._bridge_tx = "ramnas"
        try:
            self.bridge.start()
        except OSError as e:
            self._log("WSJT bridge: cannot listen on port %d: %s" % (self.bridge.port, e))
            return
        self._bridge_ui_tick()

    def _bridge_stop(self):
        self.bridge.stop()
        self._bridge_ui_tick()

    def _bridge_ui_tick(self):
        """Uppdaterar platsknapparna i synk-stripan, 4 ggr/s."""
        running = self.bridge.running
        if running != self._bridge_shown:
            self._bridge_shown = running
            self.bridge_frame.setVisible(running)
        if not running:
            return
        dot = th.color("accent_blue_bright") if self.bridge.client_connected \
            else th.color("text_secondary")
        if self._bridge_btn_cache.get("dot") != dot:
            self._bridge_btn_cache["dot"] = dot
            self.bridge_label.setStyleSheet("color:%s" % dot)
        colors = {"rx": self._c_green, "tx": BRIDGE_TX_LIVE if self.bridge.ptt_active else self._c_txred,
                  "both": BRIDGE_TX_LIVE if self.bridge.ptt_active else self._c_orange,
                  "off": th.color("btn_idle_bg")}
        for place, b in self.bridge_place_btns.items():
            role = self._bridge_role(place)
            self._bridge_set(place, b, "%s %s" % (self._bridge_station_name(place)[:3],
                                                  BRIDGE_ROLE_TEXT[role]), colors[role])
        for (src, dst), b in self.bridge_copy_btns.items():
            self._bridge_set((src, dst), b, "%s>%s" % (self._bridge_station_name(src)[:3],
                                                       self._bridge_station_name(dst)[:3]))

    # ----- TCI-proxy för andra program, t.ex. Log4OM (tci_proxy.py) -------------------
    def _proxy_log(self, text):
        """Proxyns händelser till tcisync_proxy.log bredvid skriptet."""
        line = "%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), text)
        self._log(line)
        try:
            with open(os.path.join(_BASE_DIR, "tcisync_proxy.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def _proxy_radio(self, cfg):
        """Radion proxyn går mot: inställningens nyckel, annars den lokala, annars den första."""
        r = self.station.by_key(cfg.get("radio"))
        if r is None:
            r = next((x for x in self.station.radios if x.place == "local"), None)
        return r or (self.station.radios[0] if self.station.radios else None)

    def _proxy_start(self):
        """Startar proxyn enligt tci_proxy i tcisync_settings.json (bara en socketbindning,
        anslutningarna går i egna trådar)."""
        cfg = load_settings().get("tci_proxy", {})
        r = self._proxy_radio(cfg)
        if r is None:
            self._proxy_log("TCI proxy: no radio found")
            return
        traffic = os.path.join(_BASE_DIR, "tcisync_proxy_traffic.log") if cfg.get("log_traffic") else None
        proxy = TciProxy(r.ip, r.port, port=int(cfg.get("port", PROXY_DEFAULT_PORT)),
                         log=self._proxy_log, traffic_path=traffic,
                         only_rx1=bool(cfg.get("only_rx1")))
        try:
            proxy.start()
        except OSError as e:
            self._proxy_log("TCI proxy: cannot listen on port %d: %s" % (proxy.port, e))
            return
        self.proxy = proxy

    def _proxy_stop(self):
        if self.proxy is not None:
            self.proxy.stop()
            self.proxy = None

    # ----- styrgränssnitt för andra program (bridge_control.py) ----------------------
    def _control_start(self):
        try:
            self.control.start()
        except OSError as e:
            self._bridge_log("Control interface: cannot listen on port %d: %s" % (self.control.port, e))

    def _control_request(self, req):
        """Anropas på servertråden. Själva åtgärden körs på GUI-tråden (widgetar är inte
        trådsäkra): servertråden väntar på resultatet, högst 3 s."""
        done, box = threading.Event(), {}
        self.bus.control.emit((req, box, done))
        if not done.wait(3.0):
            return {"ok": False, "error": "GUI busy, try again"}
        return box["r"]

    def _on_control(self, payload):
        req, box, done = payload
        try:
            box["r"] = self._control_exec(req)
        except Exception as e:
            box["r"] = {"ok": False, "error": "internal error: %s" % e}
        finally:
            done.set()

    def _control_companion(self, place):
        """Ramnäs RX1 (mottagare 0 på lokala radion): den styr vilken antenn som är inkopplad, medan
        FT8 går på RX2. Styrgränssnittet håller den på samma frekvens som RX2. Blecket har ingen."""
        cell = self._bridge_cells().get(place)
        rx = companion_rx(cell[1]) if place == "ramnas" and cell else None
        return (cell[0], rx) if rx is not None else None

    def _control_follow_companion(self, place, hz):
        comp = self._control_companion(place)
        if comp is None or not hz:
            return ""
        ok, _ = self.bridge.set_companion_dial(comp[0], comp[1], hz)
        return ", RX1 %s" % ("set" if ok else "refused")

    def _control_play_macro(self, req):
        """{"cmd": "play_macro", "slot": 1-12, "radio": "<serienummer>", "rx": 0}: makroplatsen
        mot given cell (utan radio/rx: TX-cellen). Svar: kind (cw|voice|stopped|none), seconds."""
        slot, radio, rx = req.get("slot"), req.get("radio"), req.get("rx")
        if not isinstance(slot, int) or isinstance(slot, bool):
            return {"ok": False, "error": "slot must be an integer"}
        if radio is not None and not isinstance(radio, str):
            return {"ok": False, "error": "radio must be a serial number string"}
        if rx is not None and (not isinstance(rx, int) or isinstance(rx, bool)):
            return {"ok": False, "error": "rx must be an integer"}
        port = req.get("port")
        if port is not None:
            match = [r.key for r in self.station.radios if r.port == port]
            if not match:
                return {"ok": False, "error": "no radio on TCI port %r" % (port,)}
            radio = match[0]
        if self.bridge.ptt_active:
            return {"ok": False, "error": "not during WSJT-X transmission"}
        macros = self.router.macros
        raw = macros[slot - 1]["text"] if 1 <= slot <= len(macros) else ""
        return self._control_send(req, raw, radio, macros, lambda values: self.router.play_slot(
            slot, radio, rx, values=values))

    def _control_send(self, req, raw, radio_key, macros, play):
        """Sends a macro for the control interface and does its [SAVE] and [CLEAR], like the macro window."""
        values, error = self._control_values(req, raw)
        if error:
            return error
        text, save, clear, _needs_call = qso.fill(raw, **values)
        if raw and not text and (save or clear):            # only actions, nothing to send
            reply = {"ok": True, "kind": "logged", "seconds": 0.0}
        else:
            r = play(values)
            if r["kind"] == "none":
                return {"ok": False, "error": r["text"]}
            reply = {"ok": True, "kind": r["kind"], "seconds": r["seconds"]}
            save = save and r["kind"] in ("cw", "rtty")
        if clear:
            reply["clear"] = True
        if save:
            reply.update(self._control_log(req, radio_key, macros))
        return reply

    def _control_play_rtty(self, req):
        """{"cmd": "play_rtty", "slot": 1-12, "port": 40001, "rx": 0}: RTTY-makrot mot given cell, samma spärrar som
        från makrofönstret (DIGL/DIGU och bandets RTTY-del, se EncoderRouter.play_rtty)."""
        slot, port, rx = req.get("slot"), req.get("port"), req.get("rx")
        text = req.get("text")                    # fri text i stället för en makroplats (fjärrsidan)
        if text is not None:
            if not isinstance(text, str) or not text.strip() or len(text) > 80:
                return {"ok": False, "error": "text must be 1-80 characters"}
            slot = 0
        if not isinstance(slot, int) or isinstance(slot, bool):
            return {"ok": False, "error": "slot must be an integer"}
        if rx is not None and (not isinstance(rx, int) or isinstance(rx, bool)):
            return {"ok": False, "error": "rx must be an integer"}
        radio = None
        if port is not None:
            match = [r.key for r in self.station.radios if r.port == port]
            if not match:
                return {"ok": False, "error": "no radio on TCI port %r" % (port,)}
            radio = match[0]
        if self.bridge.ptt_active:
            return {"ok": False, "error": "not during WSJT-X transmission"}
        macros = self.router.rtty_macros
        source = text if text is not None else macros[slot - 1]["text"] if 1 <= slot <= len(macros) else ""
        return self._control_send(req, source, radio, macros, lambda values:
                                  self.router.play_rtty(slot, radio, rx, values=values) if text is None else
                                  self.router.play_rtty(slot, radio, rx, values=values, text=text))

    def _control_values(self, req, text):
        """(makrovärden, None) med motstationen ur "call", eller (None, felsvar). Ett makro med [CALL] utan anrop
        sänds inte, samma regel som i makrofönstret."""
        call = str(req.get("call") or "").strip().upper()[:20]
        values = {"mycall": self._qso_cfg["mycall"], "call": call, "nr": self._qso_cfg["nr"]}
        if not call and qso.fill(text, **values)[3] and not self.router.voice_keyer.active:
            return None, {"ok": False, "error": "no call: the macro needs the other station's call sign"}
        return values, None

    def _control_sync(self):
        return {"on": bool(self.station.sync_mode), "vfo": bool(self.sync.sync_vfo), "mod": bool(self.sync.sync_mod),
                "vfob": bool(self.sync.sync_vfob), "rit": bool(self.sync.sync_rit),
                "filter": bool(self.sync.sync_filter)}

    def _control_set_sync(self, req):
        """{"cmd": "set_sync", "key": "on"|"vfo"|"mod"|"vfob"|"rit"|"filter", "value": bool}: synkraden."""
        key, value = req.get("key"), req.get("value")
        if not isinstance(value, bool) or key not in ("on", "vfo", "mod", "vfob", "rit", "filter"):
            return {"ok": False, "error": "unknown sync setting"}
        if key == "on":
            if value != self.station.sync_mode:
                self._on_sync_toggle()
        else:
            setattr(self.sync, "sync_" + key, value)
            box = getattr(self, "_sync_checks", {}).get(key)
            if box is not None:
                box.setChecked(value)
        return {"ok": True, "sync": self._control_sync()}

    def _control_copy_freq(self, req):
        """{"cmd": "copy_freq", "from": "ramnas", "to": "blecket"}: knapparna Freq."""
        src, dst = req.get("from"), req.get("to")
        if self.bridge.ptt_active:
            return {"ok": False, "error": "not during transmission"}
        cells = self._bridge_cells()
        if src == dst or src not in cells or dst not in cells:
            return {"ok": False, "error": "unknown place"}
        ok, text = self.bridge.copy_frequency(cells[src][0], cells[src][1], cells[dst][0], cells[dst][1])
        return {"ok": True} if ok else {"ok": False, "error": text}

    def _control_macros(self):
        """{"cmd": "macros"}: etikett och text för CW/röst- och RTTY-makrona, för fjärrsidans knappar."""
        def slots(macros):
            return [{"n": i + 1, "label": m["label"], "text": m["text"], "voice": bool(m["voice"])}
                    for i, m in enumerate(macros) if m["label"] or m["text"] or m["voice"]]
        return {"ok": True, "cw": slots(self.router.macros), "rtty": slots(self.router.rtty_macros)}

    def _control_set_macro(self, req):
        """{"cmd": "set_macro", "kind": "cw"|"rtty", "n": 1.., "label": "", "text": ""}: etikett och text i en
        makroplats; röstfilen lämnas orörd."""
        kind, n, label, text = req.get("kind"), req.get("n"), req.get("label"), req.get("text")
        macros = [dict(m) for m in (self.router.rtty_macros if kind == "rtty" else self.router.macros)]
        if kind not in ("cw", "rtty") or not isinstance(n, int) or not 1 <= n <= len(macros):
            return {"ok": False, "error": "bad macro slot"}
        if not isinstance(label, str) or not isinstance(text, str) or len(label) > 20 or len(text) > 120:
            return {"ok": False, "error": "label up to 20 and text up to 120 characters"}
        macros[n - 1].update(label=label, text=text)
        (self._save_rtty_macros if kind == "rtty" else self._save_macros)(macros)
        for win in self._macro_wins.values():
            win.refresh()
        return {"ok": True}

    CONTROL_SETTINGS = {"dot_pct": (50, 150), "dash_pct": (200, 500), "gap_pct": (50, 200), "debounce_ms": (0, 100),
                        "break_in_ms": (50, 2000), "ptt_cw_delay_ms": (0, 500), "volume_pct": (0, 100)}

    def _control_get_settings(self):
        cw = dict(DEFAULT_CW_SETTINGS)
        cw.update(load_settings().get("cw", {}))
        return {"ok": True, "cw": {k: int(cw.get(k, 35 if k == "volume_pct" else 0)) for k in self.CONTROL_SETTINGS},
                "qso": {k: str(self._qso_cfg.get(k, "")) for k in ("mycall", "grid", "nr")}}

    def _control_set_setting(self, req):
        """{"cmd": "set_setting", "key": ..., "value": "text"}: CW-nyckelns tider, volym och QSO-fälten."""
        key, value = req.get("key"), str(req.get("value", ""))
        if key in self.CONTROL_SETTINGS:
            low, high = self.CONTROL_SETTINGS[key]
            if not value.isdigit() or not low <= int(value) <= high:
                return {"ok": False, "error": "%s must be %d-%d" % (key, low, high)}
            d = load_settings()
            d["cw"] = dict(d.get("cw", {}), **{key: int(value)})
            save_settings(d)
            keyer = self.router.keyer
            if key == "volume_pct":
                self.router.sidetone.reconfigure(volume=int(value) / 100.0)
            elif hasattr(keyer, key):
                setattr(keyer, key, int(value))
            return {"ok": True}
        if key in ("mycall", "grid", "nr"):
            value = value.strip().upper()[:12]
            if key == "mycall" and not value:
                return {"ok": False, "error": "call is required"}
            self._qso_cfg[key] = value
            if key == "mycall":
                self.router.qso_values = {"mycall": value}
            d = load_settings()
            d["qso"] = dict(d.get("qso", {}), **{key: value})
            save_settings(d)
            return {"ok": True}
        return {"ok": False, "error": "unknown setting"}

    def _control_mic(self, req):
        """{"cmd": "mic", "action": "start"|"audio"|"stop", "pcm": base64}: microphone to the TX cell. Disabled unless
        "mic_tx": true stands in the settings file; there is no way to set it over the interface."""
        keyer, action = self.router.voice_keyer, req.get("action")
        if action == "stop":
            if keyer.live:
                keyer.abort()
            return {"ok": True}
        if load_settings().get("mic_tx") is not True:
            return {"ok": False, "error": "microphone transmission is disabled"}
        if action == "start":
            if self.bridge.ptt_active or keyer.active:
                return {"ok": False, "error": "already transmitting"}
            if not keyer.start_live(self.router._voice_target()):
                return {"ok": False, "error": "not allowed to transmit now"}
            return {"ok": True}
        if action == "audio":
            try:
                raw = base64.b64decode(str(req.get("pcm", "")), validate=True)
                x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            except ValueError:
                return {"ok": False, "error": "bad audio"}
            return {"ok": True} if keyer.feed_live(x) else {"ok": False, "error": "microphone is not transmitting"}
        return {"ok": False, "error": "unknown action"}

    def _radio_connected(self, radio):
        return self.links[radio.key].is_connected

    def _control_exec(self, req):
        """GUI-tråden. status | macros | set_place | set_rx | set_dial | play_macro | play_rtty | stop_macro."""
        cmd = req.get("cmd")
        if cmd == "status":
            comp = self._control_companion("ramnas")
            return {**tx_cells.status(self.station, self._radio_connected), "ok": True, "version": VERSION, "bridge_running": self.bridge.running,
                    "client_connected": self.bridge.client_connected, "ptt": self.bridge.ptt_active,
                    "rx": self._bridge_rx, "tx": self._bridge_tx, "dial_hz": self.bridge.rx_dial(),
                    "ramnas_rx1_hz": self.bridge.cell_dial(*comp) if comp else None,
                    "switch_audio_ms": self.bridge.switch_stats(),
                    "serial": {"cw": self._serial(self.router.macros), "rtty": self._serial(self.router.rtty_macros)},
                    "log_status": self.qso_log.status,
                    "radios": [{"name": r.name, "port": r.port, "connected": self.links[r.key].is_connected}
                               for r in self.station.radios],
                    "places": sorted(self._bridge_cells()),
                    "sync": self._control_sync(),
                    "mic_enabled": load_settings().get("mic_tx") is True,
                    "mic_live": self.router.voice_keyer.live}
        if cmd in ("set_tx", "set_ear"):
            reply = tx_cells.move(self.station, self.router, self.bridge, self._radio_connected, cmd[4:], req)
            if reply["ok"]:
                self._refresh()
            return reply
        if cmd == "play_macro":
            return self._control_play_macro(req)
        if cmd == "play_rtty":
            return self._control_play_rtty(req)
        if cmd == "log_qso":
            return self._control_log_qso(req)
        if cmd == "set_sync":
            return self._control_set_sync(req)
        if cmd == "copy_freq":
            return self._control_copy_freq(req)
        if cmd == "macros":
            return self._control_macros()
        if cmd == "set_macro":
            return self._control_set_macro(req)
        if cmd == "get_settings":
            return self._control_get_settings()
        if cmd == "set_setting":
            return self._control_set_setting(req)
        if cmd == "mic":
            return self._control_mic(req)
        if cmd == "bridge":
            if self.bridge.ptt_active:
                return {"ok": False, "error": "not during transmission"}
            (self._bridge_start if req.get("on") else self._bridge_stop)()
            return {"ok": self.bridge.running == bool(req.get("on"))}
        if cmd == "reconnect":
            if self.bridge.ptt_active:
                return {"ok": False, "error": "not during transmission"}
            match = [r for r in self.station.radios if r.port == req.get("port")]
            if not match:
                return {"ok": False, "error": "no radio on TCI port %r" % (req.get("port"),)}
            self.links[match[0].key].start()          # stop + start
            return {"ok": True}
        if cmd == "stop_macro":
            self._macro_stop()
            return {"ok": True}
        if not self.bridge.running:
            return {"ok": False, "error": "WSJT bridge is not running"}
        if self.bridge.ptt_active:
            return {"ok": False, "error": "not during transmission"}
        if cmd in ("set_place", "set_rx"):
            place = req.get("place")
            if place not in self._bridge_cells():
                return {"ok": False, "error": "unknown place %r" % (place,)}
            hz = req.get("hz")
            if hz is not None and (not isinstance(hz, int) or isinstance(hz, bool)
                                   or not 100000 <= hz <= 60000000):
                return {"ok": False, "error": "hz must be an integer between 100000 and 60000000"}
            # set_place: RX och TX till platsen. set_rx: bara RX, TX-platsen lämnas orörd.
            self._on_bridge_mode(place, place if cmd == "set_place" else self._bridge_tx)
            if hz is not None:
                self.bridge.set_dial(hz)          # nya RX-cellen, direkt efter bytet (ingen kapplöpning mot ekot)
            note = self._control_follow_companion(place, hz if hz is not None else self.bridge.wsjt_dial())
            if note or hz is not None:
                self._bridge_log("Control interface: %s %s%s%s" % (
                    cmd, place, " %d Hz" % hz if hz is not None else "", note))
            return {"ok": True, "rx": self._bridge_rx, "tx": self._bridge_tx}
        if cmd == "set_dial":
            hz = req.get("hz")
            if not isinstance(hz, int) or isinstance(hz, bool) or not 100000 <= hz <= 60000000:
                return {"ok": False, "error": "hz must be an integer between 100000 and 60000000"}
            ok, text = self.bridge.set_dial(hz)
            if ok:
                text += self._control_follow_companion(self._bridge_rx, hz)
            self._bridge_log("Control interface: set dial %s: %s%s" % (
                self._bridge_station_name(self._bridge_rx), "" if ok else "refused, ", text))
            return {"ok": ok, "text": text} if ok else {"ok": False, "error": text}
        return {"ok": False, "error": "unknown cmd %r" % (cmd,)}

    # ----- ontop, synk ----------------------------------------------------------
    def _paint_ontop_btn(self):
        if self.ontop:
            self.ontop_btn.setStyleSheet(_btn_qss(th.color("btn_idle_bg"), th.color("accent_blue_bright")))
        else:
            self.ontop_btn.setStyleSheet(_btn_qss(th.color("accent_blue"), th.color("accent_blue_bright")))

    def _apply_ontop(self):
        set_topmost(self, self.ontop)
        for win in self._macro_wins.values():
            set_topmost(win, self.ontop)
        self._paint_ontop_btn()

    def _on_ontop_toggle(self):
        self.ontop = not self.ontop
        self._apply_ontop()
        d = load_settings()
        d["ontop"] = self.ontop
        save_settings(d)

    def _on_sync_toggle(self):
        self.station.sync_mode = not self.station.sync_mode
        on = self.station.sync_mode
        self.sync_btn.setText("Sync on" if on else "Sync off")
        if on:
            self.sync_btn.setStyleSheet(_btn_qss(th.color("accent_blue"), th.color("accent_blue_bright")))
        else:
            self.sync_btn.setStyleSheet(_btn_qss(th.color("btn_idle_bg"), th.color("btn_hover_bg")))
        self._log("Sync %s" % ("on" if on else "off"))
        if on:
            self.sync.align()          # snäpp remoten till RX1 direkt vid påslag

    # ----- trim-läge -----------------------------------------------------------
    def _tweak_bar(self):
        bar = QFrame()
        bar.setObjectName("tweakbar")
        bar.setStyleSheet("QFrame#tweakbar{background:%s;border-radius:%dpx}" % (
            th.color("bg_control"), M["radius"]))
        lay = QVBoxLayout(bar)
        lay.setContentsMargins(8, 4, 8, 6)
        lay.setSpacing(2)
        self._sl_val = {}

        def add(key, label, lo, hi, val, cb, factor):
            row = QHBoxLayout()
            name = QLabel(label)
            name.setFixedWidth(90)
            s = QSlider(Qt.Horizontal)
            s.setRange(int(round(lo * factor)), int(round(hi * factor)))
            s.setValue(int(round(val * factor)))
            v = QLabel("")
            v.setFixedWidth(60)
            v.setStyleSheet("color:%s" % th.color("accent_green_bright"))
            s.valueChanged.connect(lambda x, c=cb, f=factor: c(x / float(f)))
            row.addWidget(name)
            row.addWidget(s, 1)
            row.addWidget(v)
            lay.addLayout(row)
            self._sl_val[key] = v

        add("freq", "Frequency", 0.4, 1.6, self.scales["freq"], lambda v: self._on_font("freq", v), 100)
        add("head", "Panel title", 0.4, 1.6, self.scales["head"], lambda v: self._on_font("head", v), 100)
        add("status", "Status", 0.4, 1.6, self.scales["status"], lambda v: self._on_font("status", v), 100)
        add("cw", "Cell width", 70, 260, self.cell_w, self._on_cw, 1)
        add("ch", "Cell height", 22, 80, self.cell_h, self._on_ch, 1)

        row = QHBoxLayout()
        copy_btn = QPushButton("Copy values")
        copy_btn.setFixedWidth(120)
        copy_btn.clicked.connect(self._copy_values)
        self.copy_lbl = QLabel("")
        self.copy_lbl.setStyleSheet("color:%s" % th.color("text_secondary"))
        row.addWidget(copy_btn)
        row.addWidget(self.copy_lbl, 1)
        lay.addLayout(row)
        self._update_tweak_labels()
        return bar

    def _resize_cells(self):
        for cell in self.cells.values():
            cell.set_cell_size(self.cell_w, self.cell_h)
        self.adjustSize()

    def _update_tweak_labels(self):
        for g in ("freq", "head", "status"):
            self._sl_val[g].setText("%.2f" % self.scales[g])
        self._sl_val["cw"].setText("%d px" % self.cell_w)
        self._sl_val["ch"].setText("%d px" % self.cell_h)

    def _on_font(self, group, v):
        self.scales[group] = round(float(v), 2)
        self._rescale_fonts(group)
        self._update_tweak_labels()

    def _on_cw(self, v):
        self.cell_w = int(round(float(v)))
        self._resize_cells()
        self._update_tweak_labels()

    def _on_ch(self, v):
        self.cell_h = int(round(float(v)))
        self._resize_cells()
        self._update_tweak_labels()

    def _copy_values(self):
        s = self.scales
        txt = ("FREQ_SCALE = %.2f   HEAD_SCALE = %.2f   STATUS_SCALE = %.2f   "
               "CELL_W = %d   CELL_H = %d") % (
            s["freq"], s["head"], s["status"], self.cell_w, self.cell_h)
        QGuiApplication.clipboard().setText(txt)
        print(txt, flush=True)
        self.copy_lbl.setText("Copied: " + txt)

    # ----- händelsepump --------------------------------------------------------
    def _pump(self):
        dirty = False
        try:
            while True:
                ev = self.events.get_nowait()
                if ev.get("src") == "panel":
                    if self.router.handle_panel(ev["key"], ev["kind"], ev["value"]):
                        dirty = True
                elif ev.get("kind") == "status":
                    self._on_status(ev)
                    dirty = True
                elif ev.get("kind") == "cmd":
                    if self.router.handle_tci(ev):
                        dirty = True
                    self.sync.relay(ev)
                elif ev.get("kind") == "log":
                    self._log(ev.get("text", ""))
        except queue.Empty:
            pass
        if self.router.flush():
            dirty = True
        audible = self._audible_key()
        if audible != self._last_audible:
            self._last_audible = audible
            self.audio.apply()
        if self.leds:
            left, right, center = self.router.led_states()
            self.leds.set(left=left, right=right, center=center,
                          backlight=self.router.backlight_on)
        if dirty:
            self._refresh()

    def _on_status(self, ev):
        radio = self.station.by_key(ev["radio"])
        if radio is None:
            return
        radio.connected = ev["connected"]
        if ev["connected"]:
            self.router.prime(radio.key)
            self.router.apply_tx()          # sätt split efter TX-VFO:n
            self.audio.apply()
        self._refresh_status()

    def _refresh(self):
        for key, cell in self.cells.items():
            rk, rxi, vfo = key
            cell.set_text(fmt_freq(self.station.by_key(rk).rx[rxi].freq[vfo]))
        for (rk, rxi), btn in self.split_btns.items():
            fr = self.station.by_key(rk).rx[rxi].freq
            txt = fmt_split(fr[0], fr[1])
            if self._split_text.get((rk, rxi)) != txt:
                self._split_text[(rk, rxi)] = txt
                btn.setText(txt)
        self._refresh_markers()

    def _refresh_markers(self):
        st = self.station
        ear_key = self._key(st.ear)
        tx_key = self._key(st.tx)
        enc = st.encoder_on
        tx_tuning = st.tx_radio().tune
        audible = set(self._key(c) for c in st.audible_cells())
        inv = self._c_inv
        for key, cell in self.cells.items():
            if key == ear_key:
                outer = self._c_green_b if enc == "ear" else self._c_green
            else:
                outer = inv
            if key == tx_key:
                inner = self._c_txred if tx_tuning else (
                    self._c_orange_b if enc == "tx" else self._c_orange)
            else:
                inner = inv
            cell.set_rings(outer, inner, self._c_heard if key in audible else inv)
        self._refresh_status()

    def _refresh_status(self):
        # Anslutning visas av panelprickarna, encoder öra/TX av den ljusare ringen,
        # hör-läge av "hörs nu"-fyllningen.
        for dot, rk in self.dots:
            col = self._c_conn if self.station.by_key(rk).connected else self._c_disc
            if self._dot_col.get(dot) != col:
                self._dot_col[dot] = col
                dot.setStyleSheet("color:%s" % col)

    # ----- ramlöst fönster: flytt + meny ---------------------------------------
    def mousePressEvent(self, event):
        # Bara i ramlöst normalläge (Compact). Classic och trim-läget har OS-ram.
        if event.button() == Qt.LeftButton and not (self.tweak or self.classic):
            self._drag = (event.globalPosition().toPoint(), self.pos())
            self._moved = False
        event.accept()

    def mouseMoveEvent(self, event):
        if self._drag is None or not (event.buttons() & Qt.LeftButton):
            return
        start, origin = self._drag
        delta = event.globalPosition().toPoint() - start
        if abs(delta.x()) > 5 or abs(delta.y()) > 5:
            self._moved = True
        if self._moved:
            x, y = origin.x() + delta.x(), origin.y() + delta.y()
            # Magnetisk snapping mot andra cockpitfönster är kopplad till ontop.
            if self.ontop:
                x, y = win_snap.snap(self.windowTitle(), x, y, self.width(), self.height())
            self.move(x, y)

    def mouseReleaseEvent(self, _event):
        if self._drag is not None and self._moved:
            d = load_settings()
            d["x"] = self.x()
            d["y"] = self.y()
            save_settings(d)
        self._drag = None

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        for text, cb in (("Macros RX1...", lambda: self._open_macro_window(0)),
                         ("Macros RX2...", lambda: self._open_macro_window(1)),
                         ("Macros (TX cell)...", lambda: self._open_macro_window(None)),
                         ("CW settings...", self._open_cw_settings),
                         ("Button mapping...", self._open_panel_map),
                         ("LEDs...", self._open_led_settings),
                         ("Receivers...", self._open_receivers),
                         ("View...", self._open_ui_mode_settings),
                         ("Station names...", self._open_station_names),
                         ("WSJT bridge...", self._open_bridge_settings),
                         ("TCI proxy...", self._open_proxy_settings)):
            menu.addAction(text, cb)
        keys = menu.addAction("F1-F3 macro keys")
        keys.setCheckable(True)
        keys.setChecked(self.hotkeys.running)
        keys.toggled.connect(self._set_macro_keys)
        menu.addSeparator()
        menu.addAction("About...", self._open_about)
        menu.addSeparator()
        menu.addAction("Help / ExpertSDR3 setup", lambda: webbrowser.open(HELP_URL))
        menu.addAction("Support this project (PayPal)", lambda: webbrowser.open(DONATE_URL))
        menu.addSeparator()
        menu.addAction("Exit", self.close)
        menu.exec(event.globalPos())

    # ----- makrofönstren (macro_window.py) --------------------------------------------
    # rx None = rutan för TX-cellen (som före 0.33.0), 0/1 = lokala radions RX1/RX2: knapparna sänder
    # på rutans egen RX och texten följer den mottagarens mode.
    @staticmethod
    def _macro_key(rx):
        return "macro_window" if rx is None else "macro_window_rx%d" % (rx + 1)

    def _open_macro_window(self, rx=None):
        """Öppnar (eller tar fram) ett makrofönster. Position och öppet/stängt sparas per ruta."""
        win = self._macro_wins.get(rx)
        if win is not None:
            win.show()
            win.raise_()
            return
        state = load_settings().get(self._macro_key(rx), {})
        win = MacroWindow(self, play=lambda n: self._macro_play(n, rx), stop=self._macro_stop,
                          tx_line=lambda text: self._tx_line(rx).merge(text),
                          get_macros=lambda: self._window_macros(rx), save_macros=self._save_macros,
                          is_rtty=lambda: self._macro_rtty(rx), save_rtty=self._save_rtty_macros,
                          on_close=lambda: self._macro_win_closed(rx), snap=lambda *a: self._macro_snap(rx, *a),
                          on_moved=lambda: self._save_macro_win_state(rx, True),
                          border_color=th.color("accent_blue"), cw_line=lambda: self._macro_line(rx),
                          wf=lambda width: self._macro_wf(rx, width), dim_color=th.color("text_secondary"),
                          wf_on=state.get("wf", False), on_state=lambda: self._save_macro_win_state(rx, True),
                          title=self._macro_title(rx), info=lambda: self._macro_info(rx),
                          on_skimmer=self._skimmer_opener(),
                          qso_row=QsoRow(self._qso(rx), lambda: self._qso_cfg["nr"], self._set_nr,
                                         lambda: self._qso_note(rx)))
        self._macro_wins[rx] = win
        win.adjustSize()
        if state.get("w") and state.get("h"):
            win.resize(max(480, int(state["w"])), max(80, int(state["h"])))
        if "x" in state and "y" in state:
            pt = QPoint(int(state["x"]), int(state["y"]))
            if QGuiApplication.screenAt(pt) is not None:
                win.move(pt)
        win.show()
        set_topmost(win, self.ontop)
        self._save_macro_win_state(rx, True)

    def _restore_macro_windows(self):
        """Öppnar de rutor som var öppna. Första starten med RX-rutor: den gamla rutan blir RX2 (samma plats),
        och RX1 läggs under den."""
        d = load_settings()
        old = d.get("macro_window", {})
        if old.get("open") and "macro_window_rx1" not in d and "macro_window_rx2" not in d:
            d["macro_window_rx2"] = dict(old)
            d["macro_window_rx1"] = dict(old)
            if "y" in old:
                d["macro_window_rx1"]["y"] = old["y"] + old.get("h", 150) + 4
            d["macro_window"] = dict(old, open=False)
            save_settings(d)
        for rx in (0, 1, None):
            if load_settings().get(self._macro_key(rx), {}).get("open"):
                self._open_macro_window(rx)

    def _local_radio(self):
        return next((r for r in self.station.radios if r.place == "local"), None)

    def _local_receiver(self, rx):
        radio = self._local_radio()
        return radio.rx[rx] if radio is not None and rx < len(radio.rx) else None

    def _macro_title(self, rx):
        return "Macros TX" if rx is None else "Macros RX%d" % (rx + 1)

    def _macro_info(self, rx):
        """Rubriken i rutan: vilken mottagare F-knapparna sänder på och dess mode."""
        if rx is None:
            return "TX: %s RX%d" % (self.station.tx_radio().name, self.station.tx[1] + 1)
        receiver = self._local_receiver(rx)
        if receiver is None:
            return "RX%d: not available" % (rx + 1)
        return "%s RX%d  %s" % (self._local_radio().name, rx + 1, (receiver.mode or "?").upper())

    def _macro_rtty(self, rx):
        """True while the window's receiver (rx None: the TX cell) is in DIGL or DIGU: RTTY macros."""
        if rx is None:
            receiver = self.station.tx_radio().rx[self.station.tx[1]]
        else:
            receiver = self._local_receiver(rx)
        return receiver is not None and (receiver.mode or "").upper() in ("DIGL", "DIGU")

    def _window_macros(self, rx):
        return self.router.rtty_macros if self._macro_rtty(rx) else self.router.macros

    def _tx_line(self, rx):
        return self._tx_lines.setdefault(rx, qso.TxLog())

    def _macro_stop(self):
        self.router.stop_macros()
        for line in self._tx_lines.values():
            line.stop(qso.now())

    def _qso(self, rx):
        return self._qsos.setdefault(rx, qso.Qso())

    def _window_cell(self, rx):
        """(receiver, rx index) the window's macros are sent on, or (None, index)."""
        if rx is None:
            radio, index = self.station.tx_radio(), self.station.tx[1]
            return (radio.rx[index] if index < len(radio.rx) else None), index
        return self._local_receiver(rx), rx

    def _qso_frequency(self, rx):
        """(transmit frequency in Hz of the signal, ADIF mode) or (None, mode)."""
        return self._signal_frequency(self._window_cell(rx)[0])

    def _signal_frequency(self, receiver):
        if receiver is None:
            return None, ""
        mode = (receiver.mode or "").upper()
        vfo = receiver.freq[1] if receiver.split else receiver.freq[0]
        if mode in ("DIGL", "DIGU"):
            return (rtty_gen.signal_khz(vfo, mode) * 1000.0 if vfo else None), "RTTY"
        return vfo, "CW" if mode == "CW" else mode

    def _qso_update(self, rx):
        receiver, index = self._window_cell(rx)
        if receiver is None or (rx is None and self.station.tx_radio().place != "local"):
            return                              # the skimmers only listen on the local radio
        call, nrs = macro_text.station(index, receiver.mode, self.cwskim_text, self.rtty_text)
        self._qso(rx).update(receiver.freq[0], call, nrs, qso.now())

    def _qso_note(self, rx):
        q = self._qso(rx)
        hz, mode = self._qso_frequency(rx)
        if q.call and hz and self.qso_log.worked(q.call, hz, mode) and "press again" not in self.qso_log.status:
            return "B4", True
        status = self.qso_log.status
        if not self._qso_cfg["nr"] and any("[EXCH]" in m.get("text", "")
                                           for m in self._window_macros(rx) if isinstance(m, dict)):
            return (status + ", " if status else "") + qso.NO_SERIAL, True
        return status, "NOT" in status

    def _set_nr(self, nr):
        self._qso_cfg["nr"] = nr
        d = load_settings()
        d["qso"] = dict(d.get("qso", {}), nr=nr)
        save_settings(d)

    def _qso_save(self, rx):
        q = self._qso(rx)
        if self._log_contact(self._window_cell(rx)[0], q.call, q.rcvd, self._window_macros(rx)):
            q.done(qso.now())

    def _serial(self, macros):
        """The own serial number these macros send, or "" (none set, or no [EXCH] in them)."""
        sends = any("[EXCH]" in m.get("text", "") for m in macros if isinstance(m, dict))
        return self._qso_cfg["nr"] if sends else ""

    def _log_contact(self, receiver, call, rcvd, macros, rst_sent="", rst_rcvd=""):
        """Logs one QSO, the same for the macro window and the control interface. True when it was logged."""
        hz, mode = self._signal_frequency(receiver)
        nr = self._serial(macros)
        try:
            if mode not in ("CW", "RTTY") or not hz:
                raise ValueError("no frequency or mode to log")
            adif = qso.build_adif(call, qso.utc_now(), hz, mode, self._qso_cfg["mycall"], self._qso_cfg["grid"],
                                  stx=nr, srx=rcvd, rst_sent=rst_sent, rst_rcvd=rst_rcvd)
        except ValueError as e:
            self.qso_log.status = "NOT logged: %s" % e
            return False
        if self.qso_log.save(adif, call + (" nr %s" % nr if nr else "")) is None:
            return False
        self._log("QSO %s %s logged" % (call, mode))
        if nr:
            self._set_nr(qso.next_nr(nr))
        return True

    def _control_log(self, req, radio_key, macros):
        """Logs the QSO of a remote request ("call", "rx", "rst_sent", "rst_rcvd") on that receiver. The received
        number is the one the macro window of the same receiver has heard for the same call."""
        call = str(req.get("call") or "").strip().upper()[:20]
        radio = self.station.by_key(radio_key) if radio_key else self.station.tx_radio()
        index = self.station.tx[1] if req.get("rx") is None else req["rx"]
        receiver = radio.rx[index] if radio is not None and 0 <= index < len(radio.rx) else None
        local = self._local_radio()
        q = self._qsos.get(index) if local is not None and radio is local else None
        heard = q is not None and q.call == call
        ok = self._log_contact(receiver, call, q.rcvd if heard else "", macros,
                               str(req.get("rst_sent") or "").strip().upper()[:6],
                               str(req.get("rst_rcvd") or "").strip().upper()[:6])
        if ok and heard:
            q.done(qso.now())
        return {"ok": True, "logged": ok, "log_status": self.qso_log.status, "nr": self._qso_cfg["nr"]}

    def _control_log_qso(self, req):
        """{"cmd": "log_qso", "call": "SM0XYZ", "port": 40001, "rx": 0, "rst_sent": "", "rst_rcvd": ""}: log
        like [SAVE] in a macro window, with the own serial counting up."""
        radio_key, error = self._control_radio(req)
        if error:
            return error
        rtty = self._signal_frequency_mode(req, radio_key) == "RTTY"
        return self._control_log(req, radio_key, self.router.rtty_macros if rtty else self.router.macros)

    def _signal_frequency_mode(self, req, radio_key):
        radio = self.station.by_key(radio_key) if radio_key else self.station.tx_radio()
        index = self.station.tx[1] if req.get("rx") is None else req["rx"]
        receiver = radio.rx[index] if radio is not None and 0 <= index < len(radio.rx) else None
        return self._signal_frequency(receiver)[1]

    def _control_radio(self, req):
        """(radio key or None, None) from "port", or (None, error reply). "rx" must be an integer or missing."""
        rx, port = req.get("rx"), req.get("port")
        if rx is not None and (not isinstance(rx, int) or isinstance(rx, bool)):
            return None, {"ok": False, "error": "rx must be an integer"}
        if port is None:
            return None, None
        match = [r.key for r in self.station.radios if r.port == port]
        if not match:
            return None, {"ok": False, "error": "no radio on TCI port %r" % (port,)}
        return match[0], None

    def _macro_line(self, rx):
        self._qso_update(rx)
        receiver, _index = self._window_cell(rx)
        if receiver is not None:
            self._tx_line(rx).tune(receiver.freq[0])
        if rx is None:
            return self._macro_cw_line()
        receiver = self._local_receiver(rx)
        if receiver is None:
            return "", "no local receiver RX%d" % (rx + 1)
        return macro_text.line(rx, receiver.mode, receiver.freq[0], self.cwskim_text, self.rtty_text)

    def _macro_cw_line(self):
        """TX-rutans CW-textrad: texten från cwskims VFO-ruta (CWK-kedjan). Följer INTE TX-cellen utan den mottagare
        rutan lyssnar på (Ramnäs lokala radio, index `rx` i rutans svar, RX2 = 1), eftersom CW står på RX2 medan TX-cellen
        kan stå på RX1 (FT8). Raden visas medan den mottagaren står i CW."""
        self.cwskim_text.start()
        listens = self.cwskim_text.rx()
        listens = 1 if listens is None else listens
        radio = self._local_radio()
        if radio is None or listens >= len(radio.rx):
            return "", "CW text: no local radio receiver RX%d" % (listens + 1)
        if (radio.rx[listens].mode or "").upper() != "CW":
            return "", "CW text: RX%d is not in CW" % (listens + 1)
        text, status = self.cwskim_text.status()
        return text, ("CW text: %s" % status) if status else None

    def _macro_wf(self, rx, width):
        """Vattenfallet finns för den mottagare avkodaren lyssnar på; bredden är den största någon ruta vill ha."""
        listens = self.cwskim_text.rx()
        mine = rx is None or rx == (1 if listens is None else listens)
        self._wf_widths[rx] = width if mine else 0
        self.cwskim_text.wf_w = max(self._wf_widths.values())
        return self.cwskim_text.wf() if mine else None

    def _macro_snap(self, rx, x, y, w, h):
        """Samma magnetiska snapping som huvudfönstret (kopplad till ontop)."""
        return win_snap.snap(self._macro_title(rx), x, y, w, h) if self.ontop else (x, y)

    def _save_macro_win_state(self, rx, is_open):
        d = load_settings()
        state = {"open": is_open}
        win = self._macro_wins.get(rx)
        if win is not None:
            state.update(x=win.x(), y=win.y(), w=win.width(), h=win.height(), wf=win.wf_on)
        d[self._macro_key(rx)] = state
        save_settings(d)

    def _macro_win_closed(self, rx):
        """Fönstret stängs av användaren (öppet = nej) eller av att programmet avslutas
        (öppet = ja, så att det öppnas igen vid nästa start)."""
        self._save_macro_win_state(rx, self._closed)
        self._macro_wins.pop(rx, None)
        self._wf_widths.pop(rx, None)

    def _macro_play(self, n, rx=None):
        rtty = self._macro_rtty(rx)
        radio = self._local_radio() if rx is not None else None
        if rx is not None and radio is None:
            self._log("F%d: no local radio" % n)
            return
        if (rx is not None or rtty) and self.bridge.ptt_active:
            self._log("F%d: not during WSJT-X transmission" % n)
            return
        q = self._qso(rx)
        macros = self._window_macros(rx)
        raw = macros[n - 1]["text"] if 0 < n <= len(macros) and isinstance(macros[n - 1], dict) else ""
        values = {"mycall": self._qso_cfg["mycall"], "call": q.call, "nr": self._qso_cfg["nr"]}
        text, save, clear, needs_call = qso.fill(raw, **values)
        if needs_call and not q.call and not (self.router.voice_keyer.active and not rtty):   # voice: press = stop
            self.qso_log.status = "F%d NOT sent: no call" % n
            return
        # an auto-filled call is logged only after something else was sent to it, or on a second press
        confirmed = q.locked is not None or q.typed_call or not q.call
        held = "F%d: %s NOT logged, press again to log" % (n, q.call)
        if raw and not text:                    # only actions, nothing to send
            if save and not confirmed:
                q.lock(qso.now())
                self.qso_log.status = held
                return
            if save:
                self._qso_save(rx)
            if clear:
                q.clear()
            return
        if not text.upper().startswith("CQ"):   # calling CQ starts no QSO
            q.lock(qso.now())
        play = self.router.play_rtty if rtty else self.router.play_slot
        r = play(n, values=values) if rx is None else play(n, radio.key, rx, values=values)
        if r["kind"] == "none":
            self._log("F%d: %s" % (n, r["text"]))
            self.qso_log.status = "F%d NOT sent: %s" % (n, r["text"])
            return
        if r["kind"] == "stopped":
            self._tx_line(rx).stop(qso.now())
        else:
            sent = "voice: %s" % os.path.basename(r["text"]) if r["kind"] == "voice" else r.get("text", text)
            self._tx_line(rx).sent(sent, r.get("seconds", 0.0), qso.utc_now(), qso.now())
        if save and r["kind"] in ("cw", "rtty"):
            if confirmed:
                self._qso_save(rx)
            else:
                self.qso_log.status = held
        if clear:
            q.clear()

    def _save_rtty_macros(self, macros):
        self.router.rtty_macros = normalize_macros(macros)
        d = load_settings()
        d["rtty_macros"] = self.router.rtty_macros
        save_settings(d)
        self._log("RTTY macros saved")

    def _save_macros(self, macros):
        self.router.macros = normalize_macros(macros)
        d = load_settings()
        d["macros"] = self.router.macros
        save_settings(d)
        self._log("Macros saved")

    # ----- F1-F3 (hotkeys.py) ---------------------------------------------------------
    def _set_macro_keys(self, on):
        if on:
            self.hotkeys.start()
        else:
            self.hotkeys.stop()
        d = load_settings()
        d["macro_keys"] = bool(on)
        save_settings(d)

    def _on_macro_key(self, n):
        """Hotkey-tråden: F<n> spelar makroplats n mot TX-cellen (samma som E-Coder-knappen)."""
        r = self.router.play_slot(n)
        if r["kind"] == "none":
            self._log("F%d: %s" % (n, r["text"]))

    # ----- dialoger -------------------------------------------------------------
    def _open_cw_settings(self):
        """Liveinställningar för keyer/sidoton. 'Apply' och 'Save' tillämpar båda direkt i
        router.keyer/router.sidetone (inget omstartskrav, även byte av Key type); 'Save' skriver
        dessutom till tcisync_settings.json och döljer fönstret. Dialogen återanvänds."""
        if self._cw_win is not None:
            self._cw_win.show()
            self._cw_win.raise_()
            return
        keyer, sidetone = self.router.keyer, self.router.sidetone
        cw_cfg = dict(DEFAULT_CW_SETTINGS)
        cw_cfg.update(load_settings().get("cw", {}))
        win = _dialog(self, "CW settings")
        self._cw_win = win
        form = QFormLayout()

        key_type = QComboBox()
        key_type.addItems(["paddle", "straight"])
        key_type.setCurrentText(self.router.key_type)
        form.addRow("Key type", key_type)

        def gv(name):
            # dot_pct/dash_pct/ptt_cw_delay_ms finns bara på IambicKeyer - om StraightKeyer är
            # aktiv visas ändå sparade/default-värden, så de finns kvar om man byter tillbaka.
            return getattr(keyer, name, cw_cfg[name])

        fields = [
            ("Pitch (Hz)", "pitch_hz", sidetone.freq_hz),
            ("Ramp (ms)", "ramp_ms", sidetone.ramp_ms),
            ("Dot (%)", "dot_pct", gv("dot_pct")),
            ("Dash (%)", "dash_pct", gv("dash_pct")),
            ("Gap (%)", "gap_pct", gv("gap_pct")),
            ("Debounce (ms)", "debounce_ms", keyer.debounce_ms),
            ("Break-in (ms)", "break_in_ms", keyer.break_in_ms),
            ("Ptt-CW delay (ms)", "ptt_cw_delay_ms", gv("ptt_cw_delay_ms")),
        ]
        entries = {}
        for label, key, val in fields:
            e = QLineEdit(str(val))
            e.setFixedWidth(80)
            form.addRow(label, e)
            entries[key] = e

        # Sidetone-volym: slider som verkar omedelbart, inte bakom Apply/Save.
        vol = QSlider(Qt.Horizontal)
        vol.setRange(0, 100)
        vol.setValue(int(cw_cfg.get("volume_pct", 35)))
        vol.setFixedWidth(110)
        vol_lbl = QLabel(str(vol.value()))
        vol_lbl.setFixedWidth(30)

        def on_volume(v):
            vol_lbl.setText(str(v))
            sidetone.reconfigure(volume=v / 100.0)

        vol.valueChanged.connect(on_volume)
        vrow = QHBoxLayout()
        vrow.addWidget(vol)
        vrow.addWidget(vol_lbl)
        form.addRow("Sidetone volume (%)", vrow)

        def read_values():
            try:
                vals = {k: int(float(e.text())) for k, e in entries.items()}
                vals["volume_pct"] = vol.value()
                return vals
            except ValueError:
                self._log("CW settings: invalid value, nothing changed")
                return None

        def apply_live():
            vals = read_values()
            if vals is None:
                return None
            sidetone.reconfigure(freq_hz=vals["pitch_hz"], ramp_ms=vals["ramp_ms"],
                                 volume=vals["volume_pct"] / 100.0)
            new_type = key_type.currentText()
            if new_type != self.router.key_type:
                self.router.set_key_type(new_type, vals)
            else:
                k = self.router.keyer
                k.debounce_ms = vals["debounce_ms"]
                k.break_in_ms = vals["break_in_ms"]
                if hasattr(k, "dot_pct"):    # bara IambicKeyer - se gv()
                    k.dot_pct = vals["dot_pct"]
                    k.dash_pct = vals["dash_pct"]
                    k.gap_pct = vals["gap_pct"]
                    k.ptt_cw_delay_ms = vals["ptt_cw_delay_ms"]
            m = self.router.macro_keyer
            for name in ("dot_pct", "dash_pct", "gap_pct", "break_in_ms", "ptt_cw_delay_ms"):
                if name in vals:
                    setattr(m, name, vals[name])
            self._log("CW settings: applied (live)")
            return vals

        def do_save():
            vals = apply_live()
            if vals is None:
                return
            vals["key_type"] = key_type.currentText()
            d = load_settings()
            d["cw"] = vals
            save_settings(d)
            self._log("CW settings: saved to tcisync_settings.json")
            win.hide()

        outer = QVBoxLayout(win)
        outer.addLayout(form)
        outer.addLayout(_button_row([("Apply", apply_live), ("Save", do_save)]))
        win.show()

    # (rad, kolumn) för varje knapp i panelbilden - samma fysiska placering som ESDR3:s egen
    # E-Coder-konfigurationsbild. Huvudvredet upptar den tomma mitten av rad 1-2, kolumn 1-2.
    _PANEL_POSITIONS = {
        "zoom_up": (0, 0), "split": (0, 1), "switch_rx": (0, 2),
        "rit_reset": (0, 3), "listen_ab": (0, 4),
        "zoom_down": (1, 0), "step_down": (1, 1), "step_up": (1, 2),
        "if_as_rit": (1, 3), "listen_a": (1, 4),
        "tune": (2, 0), "listen_b": (2, 4),
        "change_vfo": (3, 0), "vfob_onoff": (3, 4),
    }

    def _open_panel_map(self):
        """Grafisk knappmappning: en klickbar panelbild i samma fysiska layout som ESDR3:s egen
        E-Coder-konfiguration. Klick på en knapp öppnar en popup med funktionsval (TCISyncs egna,
        se panel_functions.FUNCTION_CATALOG) och en valfri parameter. Ändringen tillämpas live på
        router.panel_map och sparas direkt. Knapparna märks bara med fysiskt nummer."""
        if self._panel_win is not None:
            self._panel_win.show()
            self._panel_win.raise_()
            return
        from panel_functions import BUTTON_LAYOUT, KNOB_PRESS_LAYOUT

        win = _dialog(self, "Button mapping")
        self._panel_win = win
        self._panel_buttons = {}   # key -> QPushButton (för att uppdatera etiketten efter ändring)

        def label_for(key, display_name):
            return "%s\n%s" % (display_name, _func_text(self.router.panel_map.get(key, {})))

        outer = QVBoxLayout(win)
        knob_row = QHBoxLayout()
        knob_row.addStretch(1)
        knob_row.addWidget(QLabel("Knob press:"))
        for key, display_name in KNOB_PRESS_LAYOUT:
            btn = QPushButton(label_for(key, display_name))
            btn.setFixedSize(140, 40)
            btn.clicked.connect(lambda _=False, k=key, n=display_name: self._open_function_popup(k, n))
            knob_row.addWidget(btn)
            self._panel_buttons[key] = btn
        knob_row.addStretch(1)
        outer.addLayout(knob_row)

        grid = QGridLayout()
        for num, key in BUTTON_LAYOUT:
            display_name = "Button %d" % num
            r, c = self._PANEL_POSITIONS[key]
            btn = QPushButton(label_for(key, display_name))
            btn.setFixedSize(120, 50)
            btn.clicked.connect(lambda _=False, k=key, n=display_name: self._open_function_popup(k, n))
            grid.addWidget(btn, r, c)
            self._panel_buttons[key] = btn
        outer.addLayout(grid)
        win.show()

    def _open_function_popup(self, key, name):
        """Popup för EN knapp: funktionsval + parameter. OK skriver till router.panel_map (live)
        och tcisync_settings.json direkt och uppdaterar knappens etikett."""
        from panel_functions import FUNCTION_CATALOG

        func_ids = list(FUNCTION_CATALOG.keys())
        func_labels = [FUNCTION_CATALOG[f]["label"] for f in func_ids]
        label_to_id = dict(zip(func_labels, func_ids))
        id_to_label = dict(zip(func_ids, func_labels))

        entry = self.router.panel_map.get(key, {"func": "unused"})
        cur_func = entry.get("func", "unused")
        cur_param = entry.get("param", "")

        pop = _dialog(self._panel_win or self, name)
        pop.setWindowModality(Qt.WindowModal)
        form = QFormLayout()
        combo = QComboBox()
        combo.addItems(func_labels)
        combo.setCurrentText(id_to_label.get(cur_func, id_to_label["unused"]))
        combo.setMinimumWidth(210)
        form.addRow("Function", combo)
        param = QLineEdit("" if cur_param in (None, "") else str(cur_param))
        param.setFixedWidth(120)
        form.addRow("Parameter", param)
        def sync_param_hint():
            is_macro = label_to_id.get(combo.currentText()) == "macro"
            param.setPlaceholderText("1-%d" % MACRO_COUNT if is_macro else "")
        combo.currentTextChanged.connect(lambda _t: sync_param_hint())
        sync_param_hint()

        def on_ok():
            func = label_to_id.get(combo.currentText(), "unused")
            item = {"func": func}
            param_raw = param.text().strip()
            if func == "macro":
                slot = int(param_raw) if param_raw.isdigit() else 0
                if not 1 <= slot <= MACRO_COUNT:
                    param.setFocus()
                    param.selectAll()
                    return
                item["param"] = slot
            elif param_raw:
                item["param"] = param_raw
            self.router.panel_map[key] = item
            d = load_settings()
            pm = d.get("panel_map", {})
            pm[key] = item
            d["panel_map"] = pm
            save_settings(d)
            self._log("Button mapping: %s -> %s" % (name, _func_text(item)))
            self._panel_buttons[key].setText("%s\n%s" % (name, _func_text(item)))
            pop.accept()

        outer = QVBoxLayout(pop)
        outer.addLayout(form)
        outer.addLayout(_button_row([("OK", on_ok), ("Cancel", pop.reject)]))
        pop.exec()

    def _open_led_settings(self):
        """De tre status-LED:erna (vänster/höger/mitten) kan var och en spegla ON/OFF-läget för
        valfri knapps funktion (se panel_functions.LED_TARGETS / EncoderRouter.led_states).
        Huvudvredets ljus och tangentbordets bakgrundsbelysning delar en enda av/på."""
        from panel_functions import LED_TARGETS

        win = _dialog(self, "LEDs")
        win.setAttribute(Qt.WA_DeleteOnClose)
        target_labels = [label for _key, label in LED_TARGETS]
        key_to_label = dict(LED_TARGETS)
        label_to_key = {label: key for key, label in LED_TARGETS}

        form = QFormLayout()
        combos = {}
        for slot, disp in (("left", "Left knob LED"), ("right", "Right knob LED"),
                           ("center", "Center knob LED")):
            c = QComboBox()
            c.addItems(target_labels)
            c.setCurrentText(key_to_label.get(self.router.led_map.get(slot, "none"), "None"))
            c.setMinimumWidth(200)
            form.addRow(disp, c)
            combos[slot] = c
        backlight = QCheckBox("Backlight (main knob + keypad)")
        backlight.setChecked(bool(self.router.backlight_on))

        def on_ok():
            new_map = {slot: label_to_key.get(c.currentText(), "none") for slot, c in combos.items()}
            self.router.led_map = new_map
            self.router.backlight_on = backlight.isChecked()
            d = load_settings()
            d["leds"] = {"map": new_map, "backlight": self.router.backlight_on}
            save_settings(d)
            self._log("LEDs: saved")
            win.accept()

        outer = QVBoxLayout(win)
        outer.addLayout(form)
        outer.addWidget(backlight)
        outer.addLayout(_button_row([("OK", on_ok), ("Cancel", win.reject)]))
        win.show()

    def _open_ui_mode_settings(self):
        """Compact (ramlöst, flytt med musen) eller Classic (vanlig fönsterram). Gäller efter
        omstart, ramflaggor sätts när fönstret skapas. Alltid överst slår igenom direkt."""
        win = _dialog(self, "View")
        win.setAttribute(Qt.WA_DeleteOnClose)
        form = QFormLayout()
        mode = QComboBox()
        mode.addItems(["compact", "classic"])
        mode.setCurrentText("classic" if self.classic else "compact")
        mode.setMinimumWidth(160)
        form.addRow("UI mode", mode)
        ontop = QCheckBox("Always on top")
        ontop.setChecked(self.ontop)

        def on_ok():
            d = load_settings()
            d["ui_mode"] = mode.currentText()
            self.ontop = ontop.isChecked()
            self._apply_ontop()
            d["ontop"] = self.ontop
            save_settings(d)
            self._log("UI mode: saved (%s) - restart to apply" % mode.currentText())
            win.accept()

        outer = QVBoxLayout(win)
        outer.addLayout(form)
        outer.addWidget(_note("Takes effect after restart."))
        outer.addWidget(ontop)
        outer.addLayout(_button_row([("OK", on_ok), ("Cancel", win.reject)]))
        # Andra ingången till Help/Support, utöver högerklicksmenyn.
        outer.addWidget(LinkLabel("Help / ExpertSDR3 setup", HELP_URL))
        outer.addWidget(LinkLabel("Support this project (PayPal)", DONATE_URL))
        win.show()

    def _open_station_names(self):
        """Eget namn per radio i stället för auto-detekterade 'Local'/'Remote'. Sparas under
        station_names (nyckel = radio.key); rollen kan rättas om profilfilerna är inaktuella."""
        win = _dialog(self, "Station names")
        win.setAttribute(Qt.WA_DeleteOnClose)
        grid = QGridLayout()
        names, roles = {}, {}
        for i, r in enumerate(self.station.radios):
            grid.addWidget(QLabel("%s (%s)" % (r.place, r.key)), i, 0)
            e = QLineEdit(r.name)
            e.setFixedWidth(160)
            grid.addWidget(e, i, 1)
            names[r.key] = e
            c = QComboBox()
            c.addItems(["local", "remote"])
            c.setCurrentText(r.place)
            grid.addWidget(c, i, 2)
            roles[r.key] = c

        def on_ok():
            d = load_settings()
            saved_names = d.get("station_names", {})
            overrides = d.get("role_overrides", {})
            for key, e in names.items():
                val = e.text().strip()
                if val:
                    saved_names[key] = val
            for key, c in roles.items():
                overrides[key] = c.currentText()
            d["station_names"] = saved_names
            d["role_overrides"] = overrides
            save_settings(d)
            self._log("Station names/roles: saved - restart to apply")
            win.accept()

        outer = QVBoxLayout(win)
        outer.addLayout(grid)
        outer.addWidget(_note("Role: fix a wrong auto-detected Local/Remote (happens if "
                              "ExpertSDR3's profile files are stale, see README). Takes effect "
                              "after restart."))
        outer.addLayout(_button_row([("OK", on_ok), ("Cancel", win.reject)]))
        win.show()

    def _open_bridge_settings(self):
        """WSJT-bron: en lokal TCI-server som WSJT-X ansluter till (TCI Client RX1, localhost:<port>).
        Platsknapparna i synk-stripan väljer vilken radio som hörs och vilken som sänder. Sparas
        under wsjt_bridge. Här sätts också portarna och styrgränssnittet för andra program."""
        win = _dialog(self, "WSJT bridge")
        win.setAttribute(Qt.WA_DeleteOnClose)
        cfg = load_settings().get("wsjt_bridge", {})
        en = QCheckBox("Enable WSJT bridge")
        en.setChecked(self.bridge.running)
        port = QLineEdit(str(self.bridge.port))
        port.setFixedWidth(80)
        ctl = QCheckBox("Enable control interface (localhost, for other programs)")
        ctl.setChecked(self.control.running)
        cport = QLineEdit(str(self.control.port))
        cport.setFixedWidth(80)

        def on_ok():
            try:
                p = int(port.text())
            except ValueError:
                p = int(cfg.get("port", BRIDGE_DEFAULT_PORT))
            try:
                cp = int(cport.text())
            except ValueError:
                cp = int(cfg.get("control_port", CONTROL_DEFAULT_PORT))
            want = en.isChecked()
            if self.bridge.running and (not want or p != self.bridge.port):
                self._bridge_stop()
            self.bridge.port = p
            if want and not self.bridge.running:
                self._bridge_start()
            want_ctl = ctl.isChecked()
            if self.control.running and (not want_ctl or cp != self.control.port):
                self.control.stop()
            self.control.port = cp
            if want_ctl and not self.control.running:
                self._control_start()
            d = load_settings()
            saved = d.get("wsjt_bridge", {})
            saved.update({"enabled": self.bridge.running, "port": p,
                          "control": self.control.running, "control_port": cp})
            d["wsjt_bridge"] = saved
            save_settings(d)
            win.accept()

        form = QFormLayout()
        form.addRow("Port", port)
        form2 = QFormLayout()
        form2.addRow("Control port", cport)
        outer = QVBoxLayout(win)
        outer.addWidget(en)
        outer.addLayout(form)
        outer.addWidget(_note("In WSJT-X: Settings > Radio > Rig = TCI Client RX1, network address "
                              "localhost:<port>. The place buttons in the sync strip choose which "
                              "radio you hear and which one transmits."))
        outer.addWidget(ctl)
        outer.addLayout(form2)
        outer.addLayout(_button_row([("OK", on_ok), ("Cancel", win.reject)]))
        win.show()

    def _open_proxy_settings(self):
        """TCI-proxyn: en port som skickar allt oförändrat till en radio och håller klientens
        anslutning öppen när radion försvinner. Sparas i tcisync_settings.json under tci_proxy."""
        win = _dialog(self, "TCI proxy")
        win.setAttribute(Qt.WA_DeleteOnClose)
        cfg = load_settings().get("tci_proxy", {})
        radios = list(self.station.radios)
        labels = ["%s (port %d)" % (r.name, r.port) for r in radios]
        cur = self._proxy_radio(cfg)
        en = QCheckBox("Enable TCI proxy")
        en.setChecked(self.proxy is not None)
        port = QLineEdit(str(cfg.get("port", PROXY_DEFAULT_PORT)))
        port.setFixedWidth(80)
        radio = QComboBox()
        radio.addItems(labels)
        if cur in radios:
            radio.setCurrentIndex(radios.index(cur))
        log_traffic = QCheckBox("Log traffic (tcisync_proxy_traffic.log)")
        log_traffic.setChecked(bool(cfg.get("log_traffic")))
        rx1 = QCheckBox("Show only RX1 to the client (hides RX2)")
        rx1.setChecked(bool(cfg.get("only_rx1")))

        def on_ok():
            try:
                p = int(port.text())
            except ValueError:
                p = int(cfg.get("port", PROXY_DEFAULT_PORT))
            idx = radio.currentIndex()
            r = radios[idx] if 0 <= idx < len(radios) else cur
            wanted = {"port": p, "radio": r.key if r else None,
                      "log_traffic": log_traffic.isChecked(), "only_rx1": rx1.isChecked()}
            before = {"port": int(cfg.get("port", PROXY_DEFAULT_PORT)),
                      "radio": cur.key if cur else None, "log_traffic": bool(cfg.get("log_traffic")),
                      "only_rx1": bool(cfg.get("only_rx1"))}
            d = load_settings()
            d["tci_proxy"] = dict(d.get("tci_proxy", {}), **wanted)
            save_settings(d)
            # En omstart kopplar bort anslutna klienter, så den görs bara när något faktiskt ändrats.
            if self.proxy is not None and (not en.isChecked() or wanted != before):
                self._proxy_stop()
            if en.isChecked() and self.proxy is None:
                self._proxy_start()
            d["tci_proxy"]["enabled"] = self.proxy is not None
            save_settings(d)
            win.accept()

        form = QFormLayout()
        form.addRow("Port", port)
        form.addRow("Radio", radio)
        outer = QVBoxLayout(win)
        outer.addWidget(en)
        outer.addLayout(form)
        outer.addWidget(log_traffic)
        outer.addWidget(rx1)
        outer.addWidget(_note("For programs such as Log4OM: connect to localhost:<port> instead of "
                              "the radio's own TCI port. Everything is passed through, and the "
                              "connection stays open when ExpertSDR3 restarts. Changing a setting "
                              "disconnects the client, restart its CAT afterwards."))
        outer.addLayout(_button_row([("OK", on_ok), ("Cancel", win.reject)]))
        win.show()

    def _open_about(self):
        """Enda platsen där versionsnumret syns i Compact-läge (ingen titelrad där)."""
        if self._about_win is not None:
            self._about_win.show()
            self._about_win.raise_()
            return
        win = _dialog(self, "About")
        self._about_win = win
        outer = QVBoxLayout(win)
        title = QLabel("TCISync (by SM5K)")
        title.setAlignment(Qt.AlignCenter)
        f = title.font()
        f.setBold(True)
        title.setFont(f)
        outer.addWidget(title)
        ver = QLabel("Version %s" % VERSION)
        ver.setAlignment(Qt.AlignCenter)
        ver.setStyleSheet("color:%s" % th.color("text_secondary"))
        outer.addWidget(ver)
        outer.addWidget(LinkLabel("github.com/sm5tog/TCISync", "https://github.com/%s" % UPDATE_REPO))
        outer.addWidget(LinkLabel("Help / ExpertSDR3 setup", HELP_URL))
        outer.addWidget(LinkLabel("Support this project (PayPal)", DONATE_URL))
        outer.addLayout(_button_row([("Close", win.hide)]))
        win.show()

    # ----- avslut ---------------------------------------------------------------
    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            self._pump_timer.stop()
            self._bridge_timer.stop()
            self._update_timer.stop()
            self.stop_flag.set()
            self.hotkeys.stop()
            self.cw_text.stop()
            self.cwskim_text.stop()
            self.rtty_text.stop()
            self.router.stop()
            self.control.stop()
            self.bridge.stop()
            self._proxy_stop()
            for link in self.links.values():
                link.stop()
            if self.leds:
                self.leds.off()
            if self.hid:
                try:
                    self.hid.close()
                except Exception:
                    pass
            for w in (self._cw_win, self._panel_win, self._about_win, *list(self._macro_wins.values())):
                if w is not None:
                    w.close()
        event.accept()
        QApplication.quit()

    # ----- start ----------------------------------------------------------------
    def present(self):
        """Visar fönstret: sparad position om den ligger på en skärm, trim-läget med eget mått."""
        self.adjustSize()
        if self.tweak:
            self.resize(680, 400)
        elif self.classic:
            self.resize(self.width(), WINDOW_H + 30)     # + OS-titelraden
            self.setMinimumHeight(WINDOW_H + 30)
        else:
            # Fast höjd som linjerar med rotorfönstret och de andra programmen på skärmen.
            self.setFixedHeight(WINDOW_H)
        cfg = load_settings()
        if "x" in cfg and "y" in cfg and not self.tweak:
            pt = QPoint(int(cfg["x"]), int(cfg["y"]))
            if QGuiApplication.screenAt(pt) is not None:
                self.move(pt)
        if self.tweak:
            self.setMinimumSize(self.minimumSizeHint())
        self.show()
        set_topmost(self, self.ontop)
        self._restore_macro_windows()


def run():
    tweak = "--tweak" in sys.argv[1:]
    cfg = load_settings()
    app = QApplication(sys.argv)
    apply_theme(app)
    set_app_icon(app)
    win = Cockpit(tweak=tweak, classic=cfg.get("ui_mode") == "classic", ontop=cfg.get("ontop", True))
    win.present()
    sys.exit(app.exec())
