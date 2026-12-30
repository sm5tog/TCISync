# -*- coding: utf-8 -*-
"""FreqCell calls into its owner (Cockpit) by attribute name. Building a real Cockpit in a test would connect to the
radios, so this checks the source instead: every attribute a cell reaches through `self.owner` must exist in Cockpit,
and the objects among them (not methods) must be assigned in one place only. 0.52.0 shipped with `_drag` assigned
twice (the drag copy and the window move), so the second assignment wiped the first and cells failed silently."""
import ast
import os

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tcisync_qt.py")
tree = ast.parse(open(SRC, encoding="utf-8").read())
classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}


def owner_attrs(cls):
    """Names reached as self.owner.<name> inside the class."""
    return {n.attr for n in ast.walk(cls) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Attribute)
            and n.value.attr == "owner" and isinstance(n.value.value, ast.Name) and n.value.value.id == "self"}


def assignments(cls, name):
    return [n for n in ast.walk(cls) if isinstance(n, ast.Attribute) and n.attr == name
            and isinstance(n.value, ast.Name) and n.value.id == "self" and isinstance(n.ctx, ast.Store)]


def methods(cls):
    return {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}


def test_everything_a_cell_asks_of_its_owner_exists_and_is_not_overwritten():
    cockpit = classes["Cockpit"]
    for name in owner_attrs(classes["FreqCell"]):
        if name in methods(cockpit):
            continue
        stores = assignments(cockpit, name)
        assert stores, "Cockpit has no %s" % name
        assert len(stores) == 1, "Cockpit assigns self.%s %d times (lines %s)" % (
            name, len(stores), [s.lineno for s in stores])
