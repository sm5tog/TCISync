#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cw_decoder.py - lätt, klassisk CW-avkodare för en signal (makrofönstrets textrad).

Ingen AI-modell: tonen letas upp med FFT nära CW-pitchen (stationen man står på),
amplituden mäts med en blandare (komplex nedblandning till 0 Hz) i steg om 5 ms med ett
fönster på ungefär en halv punkt, av/på avgörs med anpassad tröskel mellan brusgolv och
toppnivå bakom en brusspärr, och längderna på tecken och mellanrum tolkas mot en anpassad
punktlängd. Ensamma brustecken (ett tecken mellan mellanslag utanför löpande text) visas
inte. Ren logik, ingen nätverkskod; CwDecoder.feed(samples, sr) matas med mono float32.
"""

import collections
import time

import numpy as np

MORSE = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F", "--.": "G",
    "....": "H", "..": "I", ".---": "J", "-.-": "K", ".-..": "L", "--": "M", "-.": "N",
    "---": "O", ".--.": "P", "--.-": "Q", ".-.": "R", "...": "S", "-": "T", "..-": "U",
    "...-": "V", ".--": "W", "-..-": "X", "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4", ".....": "5",
    "-....": "6", "--...": "7", "---..": "8", "----.": "9",
    ".-.-.-": ".", "--..--": ",", "..--..": "?", "-..-.": "/", "-...-": "=", ".-.-.": "+",
    "-....-": "-", "---...": ":", ".--.-.": "@", "-.--.": "(", "-.--.-": ")",
    "...-.-": "<SK>", ".-...": "<AS>", "-.-.-": "<KA>", "...-.": "<SN>",
}

HOP_S = 0.005             # amplituden mäts var 5:e ms
PITCH_SPAN = 50.0         # tonen söks inom center ± så här många Hz
PITCH_EVERY_S = 0.5       # tonsökning så här ofta
FFT_N = 4096
MAX_TEXT = 300
SQUELCH_OPEN = 5.0        # topp/brusgolv (amplitud) för att spärren ska öppna, ca 14 dB
SQUELCH_CLOSE = 3.5       # och stänga, ca 11 dB
WIN_MIN, WIN_MAX = 2, 8   # fönstret i 5 ms-steg: 10-40 ms (ca en halv punkt)
RUN_S = 4.0               # ett ord inom så här lång tid efter förra ordet = löpande text


class CwDecoder:
    def __init__(self, wpm=20, center=600.0, clock=time.monotonic):
        self.center = center      # CW-pitchen (Hz): stationen man står på hörs här
        self.text = ""            # visad text: godkända ord + ordet som pågår
        self._done = ""           # godkända ord
        self.version = 0          # ökar vid varje ändring av texten (GUI ritar bara om då)
        self.pitch = None
        self._clock = clock
        self._good_dit = 1.2 / wpm
        self.reset(wpm)

    def reset(self, wpm=None):
        """Nollställer mätningen men inte texten (ny mottagare, egen sändning).
        Punktlängden behålls (senaste säkra värdet) om ingen ny fart anges."""
        self.dit = 1.2 / wpm if wpm else self._good_dit
        self._sr = None
        self._phase = 0.0
        self._pending = np.zeros(0, dtype=np.complex64)
        self._hist = np.zeros(0, dtype=np.float32)
        self._since_pitch = 0.0
        self._hops = collections.deque(maxlen=WIN_MAX)
        self._noise = None
        self._peak = 0.0
        self._open = False
        self._on = False
        self._cand = None
        self._run = 0.0
        self._symbol = ""
        self._space_done = True
        self._word = ""
        self._last_word_t = -1e9
        self.pitch = None

    # ----- matning ----------------------------------------------------------------
    def feed(self, x, sr):
        if sr != self._sr:
            self.reset()
            self._sr = sr
        self._track_pitch(x, sr)
        if self.pitch is None:
            return
        n = len(x)
        w = 2 * np.pi * self.pitch / sr
        ph = self._phase + w * np.arange(n)
        self._phase = float((self._phase + w * n) % (2 * np.pi))
        y = np.concatenate((self._pending, (x * np.exp(-1j * ph)).astype(np.complex64)))
        hop = max(1, int(round(HOP_S * sr)))
        k = len(y) // hop
        self._pending = y[k * hop:]
        if k == 0:
            return
        for s in y[:k * hop].reshape(k, hop).sum(axis=1):
            self._hops.append(s)
            # Fönster på ungefär en halv punkt: smalare bandbredd vid låg fart, mindre brus.
            nwin = min(max(int(round(self.dit / 2 / HOP_S)), WIN_MIN), WIN_MAX, len(self._hops))
            acc = 0j
            for i in range(1, nwin + 1):
                acc += self._hops[-i]
            self._step(abs(acc) / (nwin * hop))

    def _track_pitch(self, x, sr):
        self._hist = np.concatenate((self._hist, x.astype(np.float32)))[-FFT_N:]
        self._since_pitch += len(x) / sr
        if self._since_pitch < PITCH_EVERY_S or len(self._hist) < FFT_N:
            return
        self._since_pitch = 0.0
        spec = np.abs(np.fft.rfft(self._hist * np.hanning(FFT_N)))
        freqs = np.fft.rfftfreq(FFT_N, 1.0 / sr)
        band = (freqs >= self.center - PITCH_SPAN) & (freqs <= self.center + PITCH_SPAN)
        wide = (freqs >= 200) & (freqs <= 2000)
        sb, fb = spec[band], freqs[band]
        if len(sb) == 0:
            return
        i = int(np.argmax(sb))
        if sb[i] < 6 * (np.median(spec[wide]) + 1e-12):
            return                # ingen tydlig ton vid VFO:n, behåll tonen
        f = float(fb[i])
        if self.pitch is None or abs(f - self.pitch) > 20:
            self.pitch = f
            self._noise = None    # ny ton: mät nivåerna på nytt
            self._peak = 0.0

    # ----- av/på ------------------------------------------------------------------
    def _step(self, m):
        if self._noise is None:
            self._noise, self._peak = m, m
        if m < self._noise:
            self._noise += 0.3 * (m - self._noise)
        else:
            self._noise += 0.002 * (m - self._noise)
        if m > self._peak:
            self._peak += 0.5 * (m - self._peak)
        else:
            self._peak += 0.0015 * (m - self._peak)
        ratio = self._peak / (self._noise + 1e-12)
        if self._open and ratio < SQUELCH_CLOSE:
            self._squelch_closed()
        elif not self._open and ratio > SQUELCH_OPEN:
            self._open = True
        span = self._peak - self._noise
        if not self._open:
            state = False
        elif self._on:
            state = m > self._noise + 0.35 * span
        else:
            state = m > self._noise + 0.55 * span
        if state != self._on:
            # Avstudsning: ett nytt tillstånd måste hålla i två steg (10 ms).
            if self._cand and self._cand[0] == state:
                self._cand = (state, self._cand[1] + 1)
            else:
                self._cand = (state, 1)
            if self._cand[1] >= 2:
                if state:
                    self._check_gap(self._run)
                else:
                    self._mark(self._run)
                self._run = HOP_S * self._cand[1]
                self._on = state
                self._cand = None
                return
        else:
            self._cand = None
        self._run += HOP_S
        if not self._on:
            self._check_gap(self._run)

    def _squelch_closed(self):
        """Signalen borta: tecknet som pågick och ett ensamt brustecken kastas."""
        self._open = False
        self._on = False
        self._cand = None
        self._symbol = ""
        self._end_word()
        self._space_done = True

    def _mark(self, length):
        if length < 0.3 * self.dit:
            return
        if length < 2.0 * self.dit:
            self._symbol += "."
            if 0.5 * self.dit <= length <= 1.5 * self.dit:     # bara tydliga punkter styr farten
                self.dit = 0.8 * self.dit + 0.2 * length
        else:
            self._symbol += "-"
            if 2.2 * self.dit <= length <= 4.0 * self.dit:     # och tydliga streck
                self.dit = 0.8 * self.dit + 0.2 * (length / 3.0)
        self.dit = min(max(self.dit, 0.02), 0.2)    # 60-6 WPM
        if len(self._symbol) > 7:
            self._symbol = ""
            self._add_char("*")

    def _check_gap(self, length):
        if self._symbol and length >= 2.0 * self.dit:
            self._add_char(MORSE.get(self._symbol, "*"))
            self._symbol = ""
            self._space_done = False
        if not self._space_done and not self._symbol and length >= 5.0 * self.dit:
            self._end_word()
            self._space_done = True

    # ----- text -------------------------------------------------------------------
    def _add_char(self, ch):
        self._word += ch
        self._show()

    def _end_word(self):
        """Ordet klart: ett ensamt tecken (eller bara *) utanför löpande text är brus och tas bort."""
        word, self._word = self._word, ""
        if word:
            now = self._clock()
            noise = word.strip("*") == "" or (len(word) == 1 and now - self._last_word_t >= RUN_S)
            if not noise:
                self._last_word_t = now
                self._good_dit = self.dit
                self._done = (self._done + word + " ")[-MAX_TEXT:]
        self._show()

    def _show(self):
        text = (self._done + self._word)[-MAX_TEXT:]
        if text != self.text:
            self.text = text
            self.version += 1

    @property
    def wpm(self):
        return 1.2 / self.dit


# ----- syntetiskt prov (tester och mätning) -----------------------------------------
def synth(text, wpm=20, pitch=600.0, sr=48000, snr_db=None, seed=1):
    """CW-ljud för text (för tester): PARIS-tider, 5 ms ramper."""
    rev = {v: k for k, v in MORSE.items()}
    dit = 1.2 / wpm
    parts = [np.zeros(int(sr * 0.5))]
    ramp = int(sr * 0.005)

    def tone(sec):
        t = np.arange(int(sr * sec)) / sr
        y = np.sin(2 * np.pi * pitch * t)
        env = np.ones_like(y)
        env[:ramp] = np.linspace(0, 1, ramp)
        env[-ramp:] = np.linspace(1, 0, ramp)
        return y * env

    for wi, word in enumerate(text.upper().split()):
        if wi:
            parts.append(np.zeros(int(sr * dit * 6)))      # 1 efter tecknet + 6 = 7
        for ci, ch in enumerate(word):
            if ci:
                parts.append(np.zeros(int(sr * dit * 2)))  # 1 + 2 = 3
            for ei, el in enumerate(rev[ch]):
                if ei:
                    parts.append(np.zeros(int(sr * dit)))
                parts.append(tone(dit if el == "." else 3 * dit))
            parts.append(np.zeros(int(sr * dit)))
    parts.append(np.zeros(int(sr * dit * 10)))
    x = np.concatenate(parts).astype(np.float32) * 0.3
    if snr_db is not None:
        rng = np.random.default_rng(seed)
        # Brus i 500 Hz bandbredd: total effekt skalad mot signalen (0,045 effekt för 0,3 amplitud).
        noise_power = 0.045 / (10 ** (snr_db / 10)) * (sr / 2 / 500)
        x = x + rng.normal(0, np.sqrt(noise_power), len(x)).astype(np.float32)
    return x
