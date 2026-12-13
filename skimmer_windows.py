#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""skimmer_windows.py - open or raise the cwskim CW and RTTY windows. No Qt.

The folder of cwskim comes from "skimmer_dir" in tcisync_settings.json. Without it (or without
cwskim_gui.py in it) available() is False and the main window shows no skimmer buttons.
The windows are cwskim's own processes: closing TCISync does not close them."""

import os
import subprocess

# (button text, window title, arguments to Skimmer.cmd)
WINDOWS = (("CW", "CWSkim", ()), ("RTTY", "CWSkim RTTY", ("--rtty",)))
SW_RESTORE = 9


def available(folder):
    return bool(folder) and all(os.path.isfile(os.path.join(folder, n))
                                for n in ("cwskim_gui.py", "Skimmer.cmd"))


def exists(title):
    import win32gui
    return bool(win32gui.FindWindow(None, title))


def _raise_window(title):
    """True if a window with exactly this title exists; it is brought to the front."""
    import win32gui
    hwnd = win32gui.FindWindow(None, title)
    if not hwnd:
        return False
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass                       # Windows may refuse the focus change, the window still exists
    return True


def _launch(folder, args):
    subprocess.Popen(["cmd", "/c", os.path.join(folder, "Skimmer.cmd"), *args], cwd=folder,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def open_window(folder, title, args, raise_window=_raise_window, launch=_launch):
    """"raised" if the window was already open, else "started"."""
    if raise_window(title):
        return "raised"
    launch(folder, args)
    return "started"
