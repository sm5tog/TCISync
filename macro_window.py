#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""macro_window.py - litet makrofönster (som SDC:s "Macro"-fönster): 12 knappar i två rader,
ESC-knapp, ett kugghjul som öppnar redigeringen av makrolistan och en stängknapp.
Ramlöst: flyttas genom att dra i en tom yta (med snapping via callbacken snap).

Fönstret äger inga makron själv. Det får callbacks från Cockpit:
  play(n)          -> EncoderRouter.play_slot(n) (CW-text i CW, wav i SSB/AM/FM)
  stop()           -> EncoderRouter.stop_macros()
  get_macros()     -> lista med MACRO_COUNT dicts {"label","text","voice"}
  save_macros(lst) -> tillämpar live och sparar i tcisync_settings.json
  snap(x, y, w, h) -> (x, y) efter snapping mot andra fönster
  on_moved()       -> sparar positionen efter en flytt
  cw_line()        -> (text, status eller None) för CW-textraden, frågas var 200:e ms
Ett klick skickar bara ett TCI-kommando eller startar wav-uppspelningen (egen tråd i
VoiceKeyer), så inget blockerar GUI-tråden.
"""

import os

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QSizeGrip, QSizePolicy, QVBoxLayout, QWidget)

from panel_functions import MACRO_COUNT

PER_ROW = 6
WF_H, WF_STRIP = 48, 18      # vattenfallets höjd och teckenremsan under (som cwskims VFO-ruta)
VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice")


def button_text(n, macro):
    """Knapptexten, samma form som SDC: "F4-5NA". Tom plats: bara "F4"."""
    name = macro["label"] or macro["text"] or os.path.splitext(os.path.basename(macro["voice"]))[0]
    return "F%d-%s" % (n, name) if name else "F%d" % n


class MacroWindow(QWidget):
    def __init__(self, parent, play, stop, get_macros, save_macros, on_close=None,
                 snap=None, on_moved=None, border_color="#555555", cw_line=None,
                 dim_color="#888888", wf=None, wf_on=False, on_state=None, title="Macros", info=None, is_rtty=None, save_rtty=None, qso_row=None, tx_line=None, on_skimmer=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint)
        self.setWindowTitle(title)
        self._info = info
        self._is_rtty = is_rtty or (lambda: False)
        self._save_rtty = save_rtty
        self._shown_macros = None
        self.setObjectName("macroWindow")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#macroWindow{border:1px solid %s}" % border_color)
        self._snap = snap or (lambda x, y, _w, _h: (x, y))
        self._on_moved = on_moved
        self._drag = None
        self._play = play
        self._stop = stop
        self._get_macros = get_macros
        self._save_macros = save_macros
        self._on_close = on_close
        self._buttons = []
        self._editor = None
        self._cw_line = cw_line
        self._cw_shown = None
        self._dim_color = dim_color

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(4)

        top = QHBoxLayout()
        esc = QPushButton("ESC")
        esc.setFixedWidth(50)
        esc.setToolTip("Stop the macro that is playing (Esc)")
        esc.clicked.connect(lambda: self._stop())
        top.addWidget(esc)
        self._head = QLabel()
        self._head.setStyleSheet("font-weight:bold")
        top.addWidget(self._head)
        top.addStretch(1)
        if on_skimmer is not None:                  # only when "skimmer_dir" points at cwskim
            sk = QPushButton("SK")
            sk.setFixedWidth(34)
            sk.setToolTip("Open the skimmer window")
            sk.clicked.connect(lambda _=False, b=sk: on_skimmer(b))
            top.addWidget(sk)
        self._wf_btn = QPushButton("WF")
        self._wf_btn.setCheckable(True)
        self._wf_btn.setChecked(bool(wf_on) and wf is not None)
        self._wf_btn.setVisible(wf is not None)
        self._wf_btn.setFixedWidth(34)
        self._wf_btn.setToolTip("Waterfall of the CW receiver")
        self._wf_btn.toggled.connect(self._wf_toggled)
        top.addWidget(self._wf_btn)
        gear = QPushButton("⚙")
        gear.setFixedWidth(30)
        gear.setToolTip("Edit macros")
        gear.clicked.connect(self._open_editor)
        top.addWidget(gear)
        close = QPushButton("×")
        close.setFixedWidth(30)
        close.setToolTip("Close")
        close.clicked.connect(self.close)
        top.addWidget(close)
        outer.addLayout(top)

        grid = QGridLayout()
        grid.setSpacing(4)
        for i in range(MACRO_COUNT):
            b = QPushButton()
            b.setMinimumWidth(78)
            b.clicked.connect(lambda _=False, n=i + 1: self._play(n))
            grid.addWidget(b, i // PER_ROW, i % PER_ROW)
            self._buttons.append(b)
        outer.addLayout(grid)
        self._qso_row = qso_row
        if qso_row is not None:
            outer.addWidget(qso_row)
        self._tx_merge = tx_line                    # tx_line(received text) -> the text with own transmissions in it

        self._on_state = on_state
        self._wf_src = wf                           # wf(width) -> (ppm, [(tecken, x, cc)]) eller None
        self._wf_lbl = QLabel()
        self._wf_lbl.setFixedHeight(WF_H + WF_STRIP)
        self._wf_lbl.setVisible(False)
        outer.addWidget(self._wf_lbl)

        # CW-text: skrivskyddad, radbrytande, scrollbar; tar all höjd som fönstret ger (1 rad till hela sidan).
        self._cw = QPlainTextEdit()
        font = QFont("Consolas")
        font.setPointSize(11)
        self._cw.setFont(font)
        self._cw.setReadOnly(True)
        self._cw.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self._cw.setFrameShape(QFrame.NoFrame)
        self._cw.setStyleSheet("background:transparent")
        line = QFontMetrics(font).lineSpacing()
        self._cw.setMinimumHeight(line + 6)
        self._cw.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._cw.setVisible(cw_line is not None)
        self._cw.sizeHint = lambda h=2 * line + 10: QSize(100, h)     # startstorlek: två rader
        outer.addWidget(self._cw, 1)
        self._grip = QSizeGrip(self)
        self._grip.setFixedSize(14, 14)
        self.setMinimumWidth(480)
        self._cw_timer = QTimer(self)
        self._cw_timer.setInterval(200)
        self._cw_timer.timeout.connect(self._update_cw)
        self._size_timer = QTimer(self)             # sparar storleken en kort stund efter sista dragningen
        self._size_timer.setSingleShot(True)
        self._size_timer.setInterval(600)
        self._size_timer.timeout.connect(lambda: self._on_state and self._on_state())

        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=lambda: self._stop())
        self.refresh()

    def refresh(self):
        self._shown_macros = [dict(m) for m in self._get_macros()]
        rtty = self._is_rtty()
        for i, (b, m) in enumerate(zip(self._buttons, self._shown_macros)):
            b.setText(button_text(i + 1, m))
            b.setEnabled(bool(m["text"] or m["voice"]))
            tip = []
            if m["text"]:
                tip.append("%s: %s" % ("RTTY" if rtty else "CW", m["text"]))
            if m["voice"]:
                tip.append("Voice: %s" % os.path.basename(m["voice"]))
            b.setToolTip("\n".join(tip))

    # ----- flytt (ramlöst fönster) ----------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag = (event.globalPosition().toPoint(), self.pos())

    def mouseMoveEvent(self, event):
        if self._drag is None:
            return
        start, origin = self._drag
        delta = event.globalPosition().toPoint() - start
        x, y = self._snap(origin.x() + delta.x(), origin.y() + delta.y(),
                          self.width(), self.height())
        self.move(x, y)

    def mouseReleaseEvent(self, _event):
        if self._drag is not None and self.pos() != self._drag[1] and self._on_moved:
            self._on_moved()
        self._drag = None

    def _update_wf(self, active):
        if self._wf_src is None:
            return
        if not active:
            self._wf_src(0)                          # 0 = inget vattenfall behövs, läsaren slutar hämta
            self._wf_lbl.setVisible(False)
            return
        r = self._wf_src(max(100, self._wf_lbl.width()))
        if r is None:
            self._wf_lbl.setVisible(False)
            return
        ppm, letters = r
        img = QImage.fromData(ppm, "PPM")
        if img.isNull():
            self._wf_lbl.setVisible(False)
            return
        pm = QPixmap(img.width(), img.height() + WF_STRIP)
        pm.fill(QColor("#0b0d10"))
        p = QPainter(pm)
        p.drawImage(0, 0, img)
        f = QFont("Consolas")
        f.setPointSize(11)
        f.setBold(True)
        p.setFont(f)
        for ch, x, cc in letters:
            low = cc[:1].isdigit() and int(cc[:1]) <= 2
            p.setPen(QColor("#e6c229" if low else "#ffffff"))
            p.drawText(int(x) - 6, img.height(), 12, WF_STRIP, Qt.AlignCenter, ch)
        p.end()
        self._wf_lbl.setPixmap(pm)
        if not self._wf_lbl.isVisible():
            self._wf_lbl.setVisible(True)

    def _wf_toggled(self, on):
        if not on:
            self._wf_lbl.setVisible(False)
            self._update_cw()
        if self._on_state:
            self._on_state()

    @property
    def wf_on(self):
        return self._wf_btn.isChecked()

    def resizeEvent(self, event):
        self._grip.move(self.width() - self._grip.width() - 1, self.height() - self._grip.height() - 1)
        super().resizeEvent(event)
        if self._on_state and self.isVisible():
            self._size_timer.start()

    def _update_cw(self):
        if self._info is not None:
            self._head.setText(self._info())
        if self._get_macros() != self._shown_macros:      # the mode changed between CW and RTTY
            self.refresh()
        text, status = self._cw_line()
        if self._qso_row is not None:
            self._qso_row.refresh()               # after cw_line, which updates the QSO
        if self._tx_merge is not None:
            text = self._tx_merge(text)
        self._update_wf(self._wf_btn.isChecked() and (status is None or "audio" in (status or "")))
        shown = (text, status)
        if shown == self._cw_shown:
            return
        self._cw_shown = shown
        sb = self._cw.verticalScrollBar()
        at_end = sb.value() >= sb.maximum() - 2
        pos = sb.value()                           # setPlainText hoppar till toppen
        if status:
            self._cw.setStyleSheet("background:transparent;color:%s" % self._dim_color)
            self._cw.setPlainText(status if not text else "%s\n%s" % (text, status))
        else:
            self._cw.setStyleSheet("background:transparent")
            self._cw.setPlainText(text)
        sb.setValue(sb.maximum() if at_end else pos)   # följer senaste texten, stannar kvar om du scrollat upp

    def showEvent(self, event):
        if self._cw_line is not None:
            self._cw_timer.start()
        super().showEvent(event)

    def closeEvent(self, event):
        self._cw_timer.stop()
        if self._editor is not None:
            self._editor.close()
        if self._on_close:
            self._on_close()
        super().closeEvent(event)

    # ----- redigering -----------------------------------------------------------
    def _open_editor(self):
        if self._editor is not None:
            self._editor.show()
            self._editor.raise_()
            return
        dlg = QDialog(self, Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.WindowCloseButtonHint)
        rtty = self._is_rtty()                      # the list that is shown now is the one edited
        dlg.setWindowTitle("Edit RTTY macros" if rtty else "Edit macros")
        self._editor = dlg
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        columns = [(1, "Label"), (2, "RTTY text" if rtty else "CW text")]
        for col, text in columns + ([] if rtty else [(3, "Voice file (wav, SSB/AM/FM)")]):
            grid.addWidget(QLabel(text), 0, col)
        rows = []
        for i, m in enumerate(self._get_macros()):
            r = i + 1
            grid.addWidget(QLabel("F%d" % r), r, 0)
            label = QLineEdit(m["label"])
            label.setFixedWidth(110)
            text = QLineEdit(m["text"])
            text.setMinimumWidth(170)
            voice = QLineEdit(m["voice"])
            voice.setMinimumWidth(220)
            browse = QPushButton("...")
            browse.setFixedWidth(30)
            browse.clicked.connect(lambda _=False, v=voice: self._browse(dlg, v))
            grid.addWidget(label, r, 1)
            grid.addWidget(text, r, 2)
            if rtty:
                voice.hide()
                browse.hide()
            else:
                grid.addWidget(voice, r, 3)
                grid.addWidget(browse, r, 4)
            rows.append((label, text, voice))

        def on_ok():
            save = self._save_rtty if rtty else self._save_macros
            save([{"label": l.text().strip(), "text": t.text().strip(), "voice": v.text().strip()} for l, t, v in rows])
            self.refresh()
            dlg.close()

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for caption, cb in (("OK", on_ok), ("Cancel", dlg.close)):
            b = QPushButton(caption)
            b.setFixedWidth(90)
            b.clicked.connect(lambda _=False, c=cb: c())
            buttons.addWidget(b)
        buttons.addStretch(1)

        outer = QVBoxLayout(dlg)
        outer.addLayout(grid)
        outer.addLayout(buttons)
        dlg.finished.connect(self._editor_closed)
        dlg.destroyed.connect(self._editor_closed)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()

    def _editor_closed(self, *_args):
        self._editor = None

    @staticmethod
    def _browse(parent, field):
        start = field.text().strip() or VOICE_DIR
        path, _ = QFileDialog.getOpenFileName(parent, "Voice file", start, "Wav files (*.wav)")
        if path:
            field.setText(path)
