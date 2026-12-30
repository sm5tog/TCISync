# -*- coding: utf-8 -*-
"""The drag gesture (vfo_drag.py) without a screen: cells and events are stand-ins."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

import vfo_drag

app = QApplication.instance() or QApplication([])


class Cell:
    is_vfo_cell = True

    def __init__(self, key, text):
        self.key, self.text, self.drop = key, text, False

    def set_drop(self, on):
        self.drop = on


class Ev:
    def __init__(self, x, y):
        self._p = QPointF(x, y)

    def globalPosition(self):
        return self._p


@pytest.fixture
def rig(monkeypatch):
    a, b = Cell(("local", 0, 0), "14.025.000"), Cell(("remote", 0, 0), "7.074.000")
    where = {"cell": None}
    monkeypatch.setattr(vfo_drag, "cell_at", lambda pos: where["cell"])
    log = {"copies": [], "clicks": []}
    result = {"value": (True, "ok")}
    drag = vfo_drag.VfoDrag(lambda s, d: log["copies"].append((s, d)) or result["value"], log["clicks"].append)
    return a, b, where, log, drag, result


def test_a_click_without_movement_is_the_ordinary_ear_click(rig):
    a, b, where, log, drag, _ = rig
    drag.press(a, Ev(100, 100))
    drag.move(Ev(110, 105))                          # under 24 px: still a click
    drag.release(Ev(110, 105))
    assert log == {"copies": [], "clicks": [a.key]}


def test_a_long_move_onto_another_cell_copies_and_does_not_click(rig):
    a, b, where, log, drag, _ = rig
    drag.press(a, Ev(100, 100))
    where["cell"] = b
    drag.move(Ev(160, 110))
    assert b.drop and drag._ghost is not None and drag._ghost.text() == "14.025.000"
    drag.release(Ev(160, 110))
    assert log == {"copies": [(a.key, b.key)], "clicks": []}
    assert not b.drop and drag._ghost is None


def test_dropping_on_itself_or_on_nothing_changes_nothing(rig):
    a, b, where, log, drag, _ = rig
    for target in (a, None):
        where["cell"] = target
        drag.press(a, Ev(100, 100))
        drag.move(Ev(100, 200))                      # any direction counts
        drag.release(Ev(100, 200))
    assert log == {"copies": [], "clicks": []}


def test_a_refused_copy_shows_a_note_that_goes_away(rig):
    a, b, where, log, drag, result = rig
    result["value"] = (False, "not during transmission")
    where["cell"] = b
    drag.press(a, Ev(0, 0))
    drag.move(Ev(60, 0))
    drag.release(Ev(60, 0))
    assert drag._note is not None and "not during transmission" in drag._note.text()
    note = drag._note
    drag._drop_note(note)
    assert drag._note is None
