"""
Finding things in a recording before it is cleaned: steady tones in the
noise (mains hum, a fan) and plosives (the thump of a P or a B on the
mic). Each finder is a function of its own, so a better one (a small
trained classifier, say) can take its place later.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from .shaping import Spans, merge
from .wavs import read_wav

BLOCK_S = 60
PIECE = 400         # windows worked on at a time: a minute at once took 640 MB on the Pi, inside the prompter's own process


def _blocks(path: Path, rate: int, overlap: int):
    """The recording a minute at a time, each block with `overlap` samples of the next: (first sample, samples)."""
    at = 0
    while True:
        _, x = read_wav(path, at / rate, BLOCK_S + overlap / rate)
        if len(x) == 0:
            return
        yield at, x
        if len(x) < BLOCK_S * rate + overlap:
            return
        at += BLOCK_S * rate


# ---------------------------------------------------------------------- tones

TONE_LOW, TONE_HIGH = 40.0, 1000.0      # Hz: where a hum or a fan's note is looked for
TONE_STANDS_OUT = 8.0                   # dB above the noise around it
TONES_AT_MOST = 6


def find_tones(path: Path, look: dict[str, Any]) -> list[float]:
    """
    Steady tones in the noise, in Hz: up to six, strongest first, each at
    least 8 dB above the spectrum around it. Learnt from the quiet half
    seconds (within 6 dB of the noise floor), where only the noise is.
    """
    rate, floor = look.get("rate"), look.get("floor")
    if not rate or floor is None:
        return []
    win = rate // 2
    hop = win // 2
    hann = np.hanning(win)
    total, count = None, 0
    for _, x in _blocks(path, rate, win):
        if len(x) < win:
            continue
        frames = np.lib.stride_tricks.sliding_window_view(x, win)[::hop]
        level = 10 * np.log10(np.array([float(np.mean(f.astype(np.float64) ** 2)) for f in frames]) + 1e-20)
        quiet = np.flatnonzero((level <= floor + 6) & (level > -120))
        for at in range(0, len(quiet), PIECE // 10):
            power = (np.abs(np.fft.rfft(frames[quiet[at:at + PIECE // 10]] * hann, axis=1)) ** 2).sum(axis=0)
            total = power if total is None else total + power
        count += len(quiet)
    if total is None or count < 4:
        return []
    db = 10 * np.log10(total / count + 1e-30)
    hz = np.fft.rfftfreq(win, 1 / rate)
    width = hz[1]
    near = max(3, round(20 / width))        # the spectrum around a bin: 20 Hz either side
    skip = max(2, round(4 / width))         # less the bins of the peak itself
    found: list[tuple[float, float]] = []
    for k in range(near, len(db) - near):
        if not TONE_LOW <= hz[k] <= TONE_HIGH:
            continue
        if db[k] < max(db[k - 1], db[k + 1]):       # the top of its own peak (notes 6 Hz apart are 3 bins apart)
            continue
        around = np.concatenate([db[k - near:k - skip], db[k + skip + 1:k + near + 1]])
        # A low share of the spectrum around it: a neighbouring note (47 Hz beside 41) must not hide it
        stands = db[k] - float(np.percentile(around, 30))
        if stands >= TONE_STANDS_OUT:
            # Between bins: the top of a parabola through the peak and its neighbours
            a, b, c = db[k - 1], db[k], db[k + 1]
            shift = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) else 0.0
            found.append((stands, float(hz[k] + shift * width)))
    chosen: list[float] = []
    for _, f in sorted(found, reverse=True):
        if all(abs(f - g) > 4 for g in chosen):
            chosen.append(round(f, 1))
        if len(chosen) == TONES_AT_MOST:
            break
    return chosen


def notch_width(hz: float) -> float:
    """How wide a notch takes out a tone at this frequency, in Hz: narrow, so the voice is left alone."""
    return round(max(2.0, hz * 0.02), 1)


# ------------------------------------------------------------------- plosives

PLOSIVE_HZ = 80.0       # a plosive's thump is under this (a man's voice itself goes down to about 100 Hz)
PLOSIVE_JUMP = 15.0     # dB more of it than just before
PLOSIVE_FALLS = 6.0     # dB it has died away by 50 to 100 ms later (a voiced word's own low notes carry on)
PLOSIVE_LONG = 0.08     # seconds treated after it starts
PLOSIVE_CUT = 100.0     # Hz: what the treatment takes off under
# Measured on Test 6 run 1 (2026-12-21): a burst under 150 Hz counted 101 "plosives" in 4 minutes,
# most of them the start of voiced words; under 80 Hz, 8, the same with or without the fall.


def find_plosives(path: Path, look: dict[str, Any], starts: list[int] | None = None) -> Spans:
    """
    Plosives: a sudden burst under 80 Hz at the start of a word, louder
    there than the rest of the sound, that dies away while the word goes
    on. Each is given as the stretch to
    treat: from just before it to 80 ms after. `starts` are where words
    begin (samples), if anybody knows; if not, a burst counts only where
    the sound before it was quiet.
    """
    rate, floor, speech = look.get("rate"), look.get("floor"), look.get("speech")
    if not rate or floor is None or speech is None:
        return []
    win, hop = round(0.04 * rate), round(0.01 * rate)
    hann = np.hanning(win)
    norm = 2.0 / (win * float((hann ** 2).sum()))     # band power as a mean square, as `speech` is
    hz = np.fft.rfftfreq(win, 1 / rate)
    low = (hz > 20) & (hz <= PLOSIVE_HZ)
    lows, alls = [], []
    for _, x in _blocks(path, rate, win):
        if len(x) < win:
            continue
        frames = np.lib.stride_tricks.sliding_window_view(x, win)[::hop]
        keep = min(len(frames), (BLOCK_S * rate) // hop) if len(x) >= BLOCK_S * rate + win else len(frames)
        for at in range(0, keep, PIECE):
            power = np.abs(np.fft.rfft(frames[at:min(keep, at + PIECE)] * hann, axis=1)) ** 2 * norm
            lows.append(power[:, low].sum(axis=1))
            alls.append(power.sum(axis=1))
    if not lows:
        return []
    low_db = 10 * np.log10(np.concatenate(lows) + 1e-20)
    all_db = 10 * np.log10(np.concatenate(alls) + 1e-20)
    ratio = low_db - all_db
    begun = np.asarray(sorted(starts), dtype=np.int64) if starts else None
    out: list[tuple[int, int]] = []
    last = -10 ** 12
    for i in range(12, len(low_db) - 10):
        here = i * hop + win // 2
        if here - last < 0.1 * rate:
            continue
        before = float(np.median(low_db[i - 12:i - 2]))
        if low_db[i] - before < PLOSIVE_JUMP or low_db[i] < speech - 20 or ratio[i] < -3:
            continue
        if low_db[i] - float(np.median(low_db[i + 5:i + 11])) < PLOSIVE_FALLS:
            continue
        if begun is not None:
            j = np.searchsorted(begun, here + round(0.03 * rate))
            if j == 0 or here - begun[j - 1] > 0.12 * rate:
                continue
        elif float(np.median(all_db[i - 12:i - 2])) > floor + 12:
            continue
        # The thump begins within the window: treat from the window's start
        first = max(0, i * hop - round(0.01 * rate))
        out.append((first, first + round((PLOSIVE_LONG + 0.03) * rate)))
        last = here
    return merge(out)


# --------------------------------------------------------------------- breaths

BREATH_SHORTEST, BREATH_LONGEST = 0.15, 0.8     # seconds
BREATH_UNDER_SPEECH = 15.0                      # dB: a breath is well under the speech (a soft "s" is about 10 under)
BREATH_CLEAR = 0.03                             # seconds: a breath ends this much before the voice comes in


def find_breaths(path: Path, look: dict[str, Any], allowed: Spans) -> Spans:
    """
    Breaths, as stretches of the recording (samples). Looked for only
    inside `allowed` (the gaps between words): 150 to 800 ms of sound
    above the noise (the noise's own spectrum taken off first), mostly
    between 1 and 6 kHz, noise-like rather than voiced, rising and
    falling, and well under the speech. Rules for now: a small trained
    classifier can take this function's place later.
    """
    rate, floor, speech = look.get("rate"), look.get("floor"), look.get("speech")
    if not rate or floor is None or speech is None or not allowed:
        return []
    win, hop = round(0.03 * rate), round(0.01 * rate)
    hann = np.hanning(win)
    norm = 2.0 / (win * float((hann ** 2).sum()))
    hz = np.fft.rfftfreq(win, 1 / rate)
    band, low, flat = (hz >= 1000) & (hz <= 6000), (hz >= 80) & (hz < 500), (hz >= 500) & (hz <= min(8000, rate / 2))

    def spectra():
        for _, x in _blocks(path, rate, win):
            if len(x) < win:
                continue
            frames = np.lib.stride_tricks.sliding_window_view(x, win)[::hop]
            keep = min(len(frames), (BLOCK_S * rate) // hop) if len(x) >= BLOCK_S * rate + win else len(frames)
            for at in range(0, keep, PIECE):
                yield np.abs(np.fft.rfft(frames[at:min(keep, at + PIECE)] * hann, axis=1)) ** 2 * norm

    # The noise's own spectrum: the frames as quiet as the floor
    noise, quiet = np.zeros(len(hz)), 0
    for power in spectra():
        level = 10 * np.log10(power.sum(axis=1) + 1e-20)
        still = power[level < floor + 3]
        noise += still.sum(axis=0)
        quiet += len(still)
    noise = noise / quiet if quiet else np.zeros(len(hz))
    # What is above it, frame by frame
    level, share_band, share_low, flatness = [], [], [], []
    for power in spectra():
        extra = np.maximum(power - noise, 0.0)
        total = extra.sum(axis=1) + 1e-20
        level.append(10 * np.log10(total))
        share_band.append(extra[:, band].sum(axis=1) / total)
        share_low.append(extra[:, low].sum(axis=1) / total)
        f = power[:, flat] + 1e-20          # the sound as it is: taking the noise off leaves holes that read as tones
        flatness.append(np.exp(np.log(f).mean(axis=1)) / f.mean(axis=1))
    if not level:
        return []
    lv, sb, sl, fl = (np.concatenate(v) for v in (level, share_band, share_low, flatness))
    near = (lv >= floor) & (lv <= speech - BREATH_UNDER_SPEECH) & (sb >= 0.45) & (sl <= 0.25) & (fl >= 0.15)
    # Frames inside the gaps
    centre = np.arange(len(lv)) * hop + win // 2
    ok = np.zeros(len(lv), dtype=bool)
    for a, b in allowed:
        ok[np.searchsorted(centre, a):np.searchsorted(centre, b)] = True
    near &= ok
    # The voice: low and loud. A soft consonant runs straight into it; a breath stops just short
    voiced = (sl >= 0.5) & (lv >= speech - 15)
    clear = max(1, round(BREATH_CLEAR * rate / hop))
    out: list[tuple[int, int]] = []
    i, n = 0, len(near)
    while i < n:
        if not near[i]:
            i += 1
            continue
        j, last = i, i
        while j < n and (near[j] or (j - last <= 2)):       # a frame or two missing does not end it
            if near[j]:
                last = j
            j += 1
        first_s, end_s = i * hop, last * hop + win
        seconds = (end_s - first_s) / rate
        if voiced[last + 1:last + 1 + clear].any() or voiced[max(0, i - clear):i].any():
            i = last + 1
            continue
        if BREATH_SHORTEST <= seconds <= BREATH_LONGEST:
            shape = np.convolve(lv[i:last + 1], np.ones(3) / 3, "same") if last - i >= 2 else lv[i:last + 1]
            edges = max(float(shape[:2].mean()), float(shape[-2:].mean()))
            if float(shape.max()) >= edges + 3:                # it rises and falls
                out.append((first_s, end_s))
        i = last + 1
    return merge(out)
