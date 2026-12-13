#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""panel_functions.py - catalog of the E-Coder buttons' possible functions,
plus the default button mapping (Jonny's current sunsync setup).

The panel image (14 rectangular buttons) uses the same physical layout as
ExpertSDR3's own E-Coder configuration screen, but the CHOICES in the
dropdown are TCISync's/sunsync's own functions, not ESDR3's built-in ones -
ESDR3's panel control is disabled, TCISync reads the panel itself via HID
(see ecoder_hid.py/ecoder_decode.py).

Buttons are identified only by physical number in the UI (no invented
"friendly" names) - a button with no function assigned is just "unused",
not labeled with a name that happens to describe something else.
"""

FUNCTION_CATALOG = {
    "unused":              {"label": "Unused"},
    # Plays macro slot N (1-12) from the macro list (settings "macros", see the macro
    # window): CW text in CW, the wav file in SSB/AM/FM (EncoderRouter.play_macro).
    "macro":               {"label": "Macro", "param": "slot", "param_default": 1},
    "tune":                {"label": "TUNE (toggle transmit)"},
    "toggle_listen_both":  {"label": "Toggle TX+RX listening"},
    "toggle_listen_tx":    {"label": "Temporary TX listening (on/off)"},
    "change_vfo":          {"label": "Switch encoder ear/TX"},
    "wpm_preset":          {"label": "Set WPM", "param": "wpm", "param_default": 20},
    "toggle_rit":          {"label": "RIT on/off"},
    "split_offset":        {"label": "Split"},
    "toggle_volume_mute":  {"label": "Volume mute/unmute"},
}

# (physical number, panel key). No display name beyond the number - see
# module docstring.
BUTTON_LAYOUT = [
    (1, "zoom_up"),
    (2, "split"),
    (3, "switch_rx"),
    (4, "rit_reset"),
    (5, "listen_ab"),
    (6, "zoom_down"),
    (7, "step_down"),
    (8, "step_up"),
    (9, "if_as_rit"),
    (10, "listen_a"),
    (11, "tune"),
    (12, "listen_b"),
    (13, "change_vfo"),
    (14, "vfob_onoff"),
]

# The three knob-press buttons (on top of the WPM/DRIVE/RIT knobs).
KNOB_PRESS_LAYOUT = [
    ("custom_vred_v_tryck", "Left knob press"),
    ("custom_vred_m_tryck", "Center knob press"),
    ("custom_vred_h_tryck", "Right knob press"),
]

# Assignment targets for the 3 status LEDs: "none" plus every button/knob-press
# key, shown by physical number/name. An LED mirrors the ON/OFF state of
# WHATEVER function currently sits on the chosen button (see
# EncoderRouter._button_active_state) - not a fixed function of its own, so
# it stays correct if the button's assignment is changed later.
LED_TARGETS = [("none", "None")]
LED_TARGETS += [(key, "Button %d" % num) for num, key in BUTTON_LAYOUT]
LED_TARGETS += list(KNOB_PRESS_LAYOUT)

DEFAULT_LED_MAP = {"left": "none", "right": "none", "center": "none"}
DEFAULT_BACKLIGHT = True   # big-knob light + keypad backlight, shared on/off

DEFAULT_PANEL_MAP = {
    "zoom_up":              {"func": "macro", "param": 1},
    "split":                {"func": "unused"},
    "switch_rx":            {"func": "tune"},
    "rit_reset":            {"func": "unused"},
    "listen_ab":            {"func": "unused"},
    "zoom_down":            {"func": "macro", "param": 2},
    "step_down":            {"func": "unused"},
    "step_up":              {"func": "unused"},
    "if_as_rit":            {"func": "unused"},
    "listen_a":             {"func": "unused"},
    "tune":                 {"func": "macro", "param": 3},
    "listen_b":             {"func": "toggle_listen_both"},
    "change_vfo":           {"func": "change_vfo"},
    "vfob_onoff":           {"func": "toggle_listen_tx"},
    "custom_vred_v_tryck":  {"func": "wpm_preset", "param": 20},
    "custom_vred_m_tryck":  {"func": "toggle_volume_mute"},
    "custom_vred_h_tryck":  {"func": "toggle_rit"},
}


# ----- macro list (the macro window, F1-F3, E-Coder "Macro" buttons, control interface) -----
MACRO_COUNT = 12


def _macro(label="", text="", voice=""):
    return {"label": label, "text": text, "voice": voice}


DEFAULT_MACROS = ([_macro("SM5K", "SM5K"), _macro("UR 5NN", "UR 5NN"), _macro("TU", "TU [SAVE]")]
                  + [_macro() for _ in range(MACRO_COUNT - 3)])


# RTTY has its own macro texts (the macro windows use them while the receiver is in DIGL or DIGU): SDC's S&P set.
# Placeholders: [MYCALL] [CALL] [EXCH] (599 or 599-<nr>) [SAVE] (log the QSO) [CLEAR] (empty the QSO row).
DEFAULT_RTTY_MACROS = [_macro(label, text) for label, text in (
    ("My Call", "[MYCALL]"), ("Exch", "[CALL] [EXCH]-[EXCH]-[MYCALL]"), ("Tu", "TU [SAVE]"), ("GA", "GA"),
    ("His Call", "[CALL]"), ("hej", "hej"), ("Repeat", "NR-[EXCH]-[EXCH]-[EXCH]"), ("Agn ?", "AGN ?"),
    ("NR ?", "NR?"), ("Call ?", "CALL?"), ("CQ", "CQ [MYCALL] [MYCALL] TEST"), ("Clear", "[CLEAR]"))]


def normalize_macros(macros):
    """Always exactly MACRO_COUNT dicts with label/text/voice as strings."""
    out = []
    for i in range(MACRO_COUNT):
        m = macros[i] if macros and i < len(macros) and isinstance(macros[i], dict) else {}
        out.append(_macro(str(m.get("label") or ""), str(m.get("text") or ""),
                          str(m.get("voice") or "")))
    return out


_LEGACY_MACRO_DEFAULTS = {
    "zoom_up":   {"func": "cw_macro", "param": "SM5K"},
    "zoom_down": {"func": "cw_macro", "param": "UR 5NN"},
    "tune":      {"func": "cw_macro", "param": "TU"},
}


def migrate_macros(settings):
    """Before 0.29.0 the macro text and wav file sat on each E-Coder button ("cw_macro").
    Moves them, in panel order, to slots 1.. of settings["macros"] and points the buttons
    at their slot ("macro"). Returns True if settings changed."""
    if "macros" in settings:
        return False
    saved = settings.get("panel_map", {})
    effective = dict(DEFAULT_PANEL_MAP)
    effective.update(_LEGACY_MACRO_DEFAULTS)   # the defaults before 0.29.0
    effective.update(saved)
    keys = [k for _n, k in BUTTON_LAYOUT] + [k for k, _l in KNOB_PRESS_LAYOUT]
    macros = []
    new_map = dict(saved)
    for key in keys:
        entry = effective.get(key, {})
        if entry.get("func") != "cw_macro" or len(macros) >= MACRO_COUNT:
            continue
        text = str(entry.get("param") or "")
        macros.append(_macro(text, text, str(entry.get("voice") or "")))
        new_map[key] = {"func": "macro", "param": len(macros)}
    settings["macros"] = normalize_macros(macros)
    settings["panel_map"] = new_map
    return True
