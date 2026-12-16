"""app_icon.py - programmets ikon. Ett ansvar: ge fönstren och aktivitetsfältet TCISyncs egen ikon."""
import ctypes
import sys
from pathlib import Path

from PySide6.QtGui import QIcon

ICON_FILE = Path(__file__).resolve().parent / "tcisync.ico"
APP_ID = "SM5K.TCISync"


def set_app_icon(app):
    """Without its own app id Windows groups the windows under pythonw and shows the Python icon."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass
    if ICON_FILE.exists():
        app.setWindowIcon(QIcon(str(ICON_FILE)))
