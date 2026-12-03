#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hotkeys.py - global F1-F3 macro keys (Windows RegisterHotKey).

One responsibility: while enabled, F1, F2 and F3 are registered system-wide and each
press calls on_key(1|2|3), whichever program has focus. Registration and the message
loop live in an own thread (RegisterHotKey binds to the registering thread), so the
GUI thread never waits for it. While enabled, F1-F3 no longer reach other programs.
"""

import ctypes
import threading
from ctypes import wintypes

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_NOREPEAT = 0x4000
VK_F1 = 0x70
KEYS = (1, 2, 3)            # F1-F3 -> macro slots 1-3


class MacroHotkeys:
    def __init__(self, on_key, log=None):
        self._on_key = on_key
        self._log = log or (lambda _t: None)
        self._thread = None
        self._thread_id = None
        self._ready = threading.Event()

    @property
    def running(self):
        return self._thread is not None

    def start(self):
        if self._thread is not None:
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(1.0)

    def stop(self):
        t, tid = self._thread, self._thread_id
        self._thread = None
        if t is not None and tid:
            ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            t.join(1.0)

    def _run(self):
        user32 = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        registered = []
        for n in KEYS:
            if user32.RegisterHotKey(None, n, MOD_NOREPEAT, VK_F1 + n - 1):
                registered.append(n)
            else:
                self._log("Macro keys: F%d is taken by another program" % n)
        if registered:
            self._log("Macro keys: %s active" % ", ".join("F%d" % n for n in registered))
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in registered:
                    try:
                        self._on_key(int(msg.wParam))
                    except Exception as e:
                        self._log("Macro keys: F%d failed: %s" % (msg.wParam, e))
        finally:
            for n in registered:
                user32.UnregisterHotKey(None, n)
            self._thread_id = None
            if registered:
                self._log("Macro keys: off")
