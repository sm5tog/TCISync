#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qso_row.py - the Call / Rcvd / Nr row of a macro window. Shows the window's qso.Qso and writes typed text
back to it; decides nothing."""

from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QWidget

from qso import NO_SERIAL


class QsoRow(QWidget):
    def __init__(self, qso, get_nr, set_nr, note):
        """qso: qso.Qso. get_nr() / set_nr(text): own serial. note() -> (text, warning) for the right side."""
        super().__init__()
        self.qso, self._get_nr, self._note = qso, get_nr, note
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.call = self._field(row, "Call", 110, "Filled from the skimmer on the VFO frequency. Locked at your first macro.")
        self.rcvd = self._field(row, "Rcvd", 56, "Number received, read from the decoded text. Empty if none.")
        self.nr = self._field(row, "Nr", 56, "Your serial number. Empty: send only 599. Counts up after each logged QSO.")
        self.note = QLabel()
        row.addWidget(self.note, 1)
        self.call.textEdited.connect(self.qso.type_call)
        self.rcvd.textEdited.connect(self.qso.type_rcvd)
        self.nr.textEdited.connect(lambda t: set_nr(t.strip()))
        self.refresh()

    @staticmethod
    def _field(row, label, width, tip):
        row.addWidget(QLabel(label))
        edit = QLineEdit()
        edit.setFixedWidth(width)
        edit.setToolTip(tip)
        row.addWidget(edit)
        return edit

    def refresh(self):
        for edit, value in ((self.call, self.qso.call), (self.rcvd, self.qso.rcvd), (self.nr, self._get_nr())):
            if edit.text().strip().upper() != value and not (edit.hasFocus() and not edit.text()):
                edit.setText(value)
        text, warning = self._note()
        self.note.setText(text)
        self.nr.setStyleSheet("border:1px solid #ffc24a" if NO_SERIAL in text else "")
        self.note.setStyleSheet("color:#ffc24a;font-weight:bold" if warning else "")
