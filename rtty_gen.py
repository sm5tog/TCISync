#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rtty_gen.py - RTTY transmit audio: macro text -> Baudot (ITA2, US figures) -> AFSK samples, and the check
that the transmit frequency is in the RTTY part of a band. Pure functions, no TCI.

45.45 baud, 170 Hz shift, tones centred on 2210 Hz. Mark is the higher radio frequency: in DIGU that is the
higher audio tone (2295), in DIGL the lower one (2125)."""

import numpy as np

RATE = 48000
BAUD = 45.45
CENTER_HZ = 2210.0
SHIFT_HZ = 170.0
STOP_BITS = 1.5
IDLE_S = 0.25              # steady mark before the first and after the last character
AMPLITUDE = 0.8

LTRS, FIGS, SPACE, CR, LF = 0x1F, 0x1B, 0x04, 0x08, 0x02
_LETTERS = dict(zip("EASIUDRJNFCKTZLWHYPQOBGMXV",
                    (0x01, 0x03, 0x05, 0x06, 0x07, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11, 0x12,
                     0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x1C, 0x1D, 0x1E)))
_FIGURES = dict(zip("3-87$4',!:(5\")2#6019?&./;",
                    (0x01, 0x03, 0x06, 0x07, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11, 0x12, 0x13,
                     0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x1C, 0x1D, 0x1E)))

# RTTY parts of the bands, kHz (same as cwskim's RTTY decoder).
SEGMENTS_KHZ = ((3578, 3600), (7035, 7060), (10130, 10150), (14078, 14125), (18100, 18110), (21078, 21130),
                (24920, 24930), (28078, 28150))


def codes(text):
    """Baudot codes for text, with CR LF first and a space last. Unknown characters are skipped. FIGS is sent
    again after a space, so a receiver that unshifts on space still gets digits."""
    out = [LTRS, CR, LF, LTRS]
    figures = False
    for ch in text.upper() + " ":
        if ch == " ":
            out.append(SPACE)
            figures = False
        elif ch in _LETTERS:
            if figures:
                out.append(LTRS)
                figures = False
            out.append(_LETTERS[ch])
        elif ch in _FIGURES:
            if not figures:
                out.append(FIGS)
                figures = True
            out.append(_FIGURES[ch])
    return out


def audio(text, mode, rate=RATE):
    """(float32 samples, rate) for text in mode "DIGU" or "DIGL", continuous phase."""
    mark = CENTER_HZ + SHIFT_HZ / 2 if mode.upper() == "DIGU" else CENTER_HZ - SHIFT_HZ / 2
    space = 2 * CENTER_HZ - mark
    bits = [(1, IDLE_S * BAUD)]                                  # (level, length in bit times)
    for c in codes(text):
        bits.append((0, 1.0))
        bits.extend(((c >> i) & 1, 1.0) for i in range(5))
        bits.append((1, STOP_BITS))
    bits.append((1, IDLE_S * BAUD))
    edges = np.round(np.cumsum([n for _, n in bits]) * rate / BAUD).astype(int)
    tone = np.empty(edges[-1])
    start = 0
    for (level, _), end in zip(bits, edges):
        tone[start:end] = mark if level else space
        start = end
    x = AMPLITUDE * np.sin(2 * np.pi * np.cumsum(tone) / rate)
    ramp = int(0.005 * rate)
    x[:ramp] *= np.linspace(0.0, 1.0, ramp)
    x[-ramp:] *= np.linspace(1.0, 0.0, ramp)
    return x.astype(np.float32), rate


def signal_khz(vfo_hz, mode):
    """Radio frequency (kHz) of the signal sent with the dial at vfo_hz."""
    return (vfo_hz + (CENTER_HZ if mode.upper() == "DIGU" else -CENTER_HZ)) / 1000.0


def in_rtty_segment(khz):
    return any(lo <= khz <= hi for lo, hi in SEGMENTS_KHZ)
