# -*- coding: utf-8 -*-
"""vfo_drag.py - copy a frequency by dragging one VFO cell onto another.

One responsibility: the mouse gesture. Press the left button on a frequency cell, move at least DRAG_PX in any
direction and release on another cell. While dragging, a small frameless window with the frequency follows the pointer
and the cell under it gets a frame. Without a drag the release counts as a plain click (the ear). What the copy does to
the radio is freq_copy.copy_cell, not decided here. Model: stationhub's radio/vfocopy.js (there only a sideways drag
copies, because up and down step the frequency; here only the wheel steps, so every direction copies).
Cells hand over their mouse events and carry `is_vfo_cell`, `key`, `text`, `set_drop(bool)`.
"""
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel

DRAG_PX = 24                  # as far as the pointer must move before it is a copy
GHOST_DX, GHOST_DY = 14, -34  # where the frequency window sits relative to the pointer
NOTE_MS = 2500                # how long a refusal stays on screen


def cell_at(global_pos):
    """The frequency cell under a global position, or None."""
    w = QApplication.widgetAt(global_pos)
    while w is not None and not getattr(w, "is_vfo_cell", False):
        w = w.parentWidget()
    return w


class VfoDrag:
    def __init__(self, on_copy, on_click, style=""):
        self._on_copy = on_copy          # on_copy(src_key, dst_key) -> (ok, text)
        self._on_click = on_click        # on_click(key): the ordinary left click
        self._style = style
        self._cell = None                # the cell the left button was pressed on
        self._start = None
        self._dragging = False
        self._over = None
        self._ghost = None
        self._note = None

    # --- events handed over by the cell ---------------------------------------------------------
    def press(self, cell, event):
        self._finish()
        self._cell, self._start = cell, event.globalPosition().toPoint()

    def move(self, event):
        if self._cell is None:
            return
        pos = event.globalPosition().toPoint()
        if not self._dragging:
            if (pos - self._start).manhattanLength() < DRAG_PX:
                return
            self._dragging = True
        self._show_ghost(pos, self._cell.text)
        over = cell_at(pos)
        over = None if over is self._cell else over
        if over is not self._over:
            if self._over is not None:
                self._over.set_drop(False)
            if over is not None:
                over.set_drop(True)
            self._over = over

    def release(self, event):
        cell, dragging, over = self._cell, self._dragging, None
        if cell is None:
            return
        if dragging:
            over = cell_at(event.globalPosition().toPoint())
        self._finish()
        if not dragging:
            self._on_click(cell.key)
        elif over is not None and over is not cell:
            ok, text = self._on_copy(cell.key, over.key)
            if not ok:
                self._flash(event.globalPosition().toPoint(), "refused: " + text)

    # --- the windows ------------------------------------------------------------------------------
    def _floating(self):
        w = QLabel()
        w.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput)
        w.setAttribute(Qt.WA_ShowWithoutActivating)
        w.setAttribute(Qt.WA_TransparentForMouseEvents)
        w.setStyleSheet(self._style or "background:#1c2430;color:#fff;border:2px solid #28b487;border-radius:6px;"
                                       "padding:2px 10px;font-weight:bold;font-size:16px")
        return w

    def _show_ghost(self, pos, text):
        if self._ghost is None:
            self._ghost = self._floating()
        self._ghost.setText(text)
        self._ghost.adjustSize()
        self._ghost.move(pos + QPoint(GHOST_DX, GHOST_DY))
        self._ghost.show()

    def _flash(self, pos, text):
        if self._note is not None:
            self._note.deleteLater()
        note = self._note = self._floating()
        note.setText(text)
        note.adjustSize()
        note.move(pos + QPoint(GHOST_DX, GHOST_DY))
        note.show()
        QTimer.singleShot(NOTE_MS, lambda n=note: self._drop_note(n))

    def _drop_note(self, note):
        if self._note is note:
            self._note = None
        note.deleteLater()

    def _finish(self):
        if self._over is not None:
            self._over.set_drop(False)
        if self._ghost is not None:
            self._ghost.deleteLater()
        self._cell = self._start = self._over = self._ghost = None
        self._dragging = False
