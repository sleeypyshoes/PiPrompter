"""
Work on sound sample by sample, for the cleaning: where the gaps between
words are, a gain that follows them, a steep high-pass over a short
stretch, and passes over files a minute at a time.

The files in between are bare 32-bit float samples (one channel, no
header), so a stretch of one is read or written at its place in the
file. Nothing here moves sound in time: every pass gives back exactly as
many samples as it was given.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Callable, Iterable
from pathlib import Path

import numpy as np
import numpy.typing as npt

from .wavs import read_wav, wav_header

Spans = list[tuple[int, int]]       # stretches of a recording, in samples: start, end (not included)
CHUNK_S = 60                        # seconds of sound in memory at a time
Floats = npt.NDArray[np.float32]


# ------------------------------------------------------------------ stretches

def merge(spans: Iterable[tuple[int, int]]) -> Spans:
    """Stretches in order, those that touch or overlap made one, empty ones left out."""
    out: Spans = []
    for a, b in sorted((int(a), int(b)) for a, b in spans if b > a):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def gaps_from_words(words: Iterable[tuple[float, float]], frames: int, rate: int,
                    least: float = 0.25, edge: float = 0.06) -> Spans:
    """
    The gaps between words, from when each word was said (seconds into
    the recording). A gap shorter than `least` is left out; `edge` is
    taken off each side next to a word, where its first and last sounds
    still are. The stretch before the first word and after the last count
    too, to the ends of the recording.
    """
    said = merge((max(0, round(s * rate)), min(frames, round(e * rate))) for s, e in words)
    if not said:
        return []
    trim, out = round(edge * rate), []
    ends = [(0, 0), *said, (frames, frames)]
    for (_, start), (end, _) in zip(ends, ends[1:], strict=False):
        if end - start < least * rate:
            continue
        lo = start if start == 0 else start + trim
        hi = end if end == frames else end - trim
        if hi > lo:
            out.append((lo, hi))
    return out


def gaps_from_level(power: np.ndarray, step: int, frames: int, floor: float, speech: float) -> Spans:
    """
    The gaps between words when nobody wrote down when the words were
    said: from the level in tenths of a second. A stretch of three tenths
    or more well under the speech is a gap, less a tenth at each side
    (where a word may be fading in or out).
    """
    if not len(power):
        return []
    db = 10 * np.log10(np.asarray(power, dtype=np.float64) + 1e-12)
    quiet = db < min(floor + 15, (floor + speech) / 2)
    out, i, n = [], 0, len(quiet)
    while i < n:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < n and quiet[j]:
            j += 1
        if j - i >= 3:
            lo = 0 if i == 0 else (i + 1) * step
            hi = frames if j == n else (j - 1) * step
            if hi > lo:
                out.append((lo, min(frames, hi)))
        i = j
    return out


def inside(spans: Spans, step: int, count: int) -> np.ndarray:
    """Which of `count` stretches of `step` samples lie wholly inside the spans."""
    out = np.zeros(count, dtype=bool)
    for a, b in spans:
        first, last = -(-a // step), b // step
        out[first:min(count, last)] = True
    return out


def weights(start: int, n: int, spans: Spans, fade: int) -> Floats:
    """
    For samples start to start+n: 1 inside the spans and 0 outside, with
    a smooth turn of `fade` samples just inside each end (less for a span
    too short for two).
    """
    w = np.zeros(n, dtype=np.float32)
    end = start + n
    first = bisect.bisect_right([b for _, b in spans], start)      # spans are merged, so their ends are in order too
    for a, b in spans[first:]:
        if a >= end:
            break
        if b <= start:
            continue
        f = max(0, min(fade, (b - a) // 2))
        lo, hi = max(a, start), min(b, end)
        w[lo - start:hi - start] = 1.0
        if f:
            ramp = (0.5 - 0.5 * np.cos(np.pi * (np.arange(f) + 0.5) / f)).astype(np.float32)
            for at, r in ((a, ramp), (b - f, ramp[::-1])):
                s, e = max(at, start), min(at + f, end)
                if e > s:
                    w[s - start:e - start] = r[s - at:e - at]
    return w


def gain_curve(start: int, n: int, spans: Spans, db: float, fade: int) -> Floats:
    """1 outside the spans; `db` lower inside them, turned smoothly."""
    return (1.0 - weights(start, n, spans, fade) * (1.0 - 10 ** (-abs(db) / 20))).astype(np.float32)


# ------------------------------------------------------------ bare float files

def read_raw(path: Path, start: int, n: int) -> Floats:
    """n samples of a bare float file from `start`; silence past its end."""
    out = np.zeros(n, dtype=np.float32)
    got = np.fromfile(path, dtype="<f4", count=n, offset=start * 4) if start * 4 < path.stat().st_size else np.zeros(0)
    out[:len(got)] = got
    return out


def rewrite(dst: Path, frames: int, rate: int, make: Callable[[int, int], np.ndarray]) -> None:
    """A bare float file of exactly `frames` samples, made a minute at a time by make(start, count)."""
    step = max(1, CHUNK_S * rate)
    with open(dst, "wb") as f:
        for start in range(0, frames, step):
            n = min(step, frames - start)
            f.write(np.asarray(make(start, n), dtype="<f4")[:n].tobytes())


def peak(path: Path, frames: int, rate: int) -> float:
    """The highest sample, either way, in a bare float file."""
    step, top = max(1, CHUNK_S * rate), 0.0
    for start in range(0, frames, step):
        x = read_raw(path, start, min(step, frames - start))
        if len(x):
            top = max(top, float(np.abs(x).max()))
    return top


def wav_to_raw(src: Path, dst: Path, frames: int, scale: float = 1.0) -> None:
    """A WAV as a bare float file of exactly `frames` samples: cut, or with silence after it."""
    rate = _rate(src)

    def piece(start: int, n: int) -> np.ndarray:
        x = np.zeros(n, dtype=np.float32)
        got = read_wav(src, start / rate, n / rate)[1][:n]
        x[:len(got)] = got * scale
        return x
    rewrite(dst, frames, rate, piece)


def _rate(path: Path) -> int:
    rate, _ = read_wav(path, 0.0, 0.0)
    return rate


def raw_to_wav(src: Path, dst: Path, frames: int, rate: int, bits: int,
               shape: Callable[[int, int, np.ndarray], np.ndarray] | None = None) -> None:
    """
    A bare float file as a WAV: 32-bit float, or 24 or 16-bit whole
    numbers, after `shape(start, count, samples)` if one is given.
    """
    step = max(1, CHUNK_S * rate)
    with open(dst, "wb") as f:
        f.write(wav_header(rate, frames, 1, bits))
        for start in range(0, frames, step):
            n = min(step, frames - start)
            x = read_raw(src, start, n)
            if shape is not None:
                x = np.asarray(shape(start, n, x), dtype=np.float32)
            f.write(_pcm(x, bits))


def _pcm(x: np.ndarray, bits: int) -> bytes:
    if bits == 32:
        return np.asarray(x, dtype="<f4").tobytes()
    top = (1 << (bits - 1)) - 1
    whole = np.clip(np.round(np.asarray(x, dtype=np.float64) * top), -top - 1, top)
    if bits == 16:
        return whole.astype("<i2").tobytes()
    return whole.astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()


# ------------------------------------------------------------------- filters

def highpass(x: np.ndarray, rate: int, hz: float, order: int = 8) -> Floats:
    """
    A steep high-pass with no delay at all (it works on the stretch as a
    whole, by its spectrum): for a short stretch, its ends to be faded.
    """
    n = len(x)
    if not n:
        return np.zeros(0, dtype=np.float32)
    size = 1 << max(1, math.ceil(math.log2(2 * n)))
    spectrum = np.fft.rfft(np.asarray(x, dtype=np.float64), size)
    f = np.fft.rfftfreq(size, 1 / rate)
    with np.errstate(divide="ignore"):
        keep = 1 / np.sqrt(1 + (hz / np.maximum(f, 1e-9)) ** (2 * order))
    keep[0] = 0.0
    return np.fft.irfft(spectrum * keep, size)[:n].astype(np.float32)


def treat_stretches(path: Path, spans: Spans, rate: int, hz: float, fade: float = 0.005, pad: float = 0.05) -> int:
    """
    A bare float file changed in place: each span high-passed at `hz`,
    faded in and out over `fade` seconds. Returns how many were done.
    """
    frames = path.stat().st_size // 4
    f, extra, done = round(fade * rate), round(pad * rate), 0
    with open(path, "r+b") as out:
        for a, b in merge(spans):
            a, b = max(0, a), min(frames, b)
            if b <= a:
                continue
            lo, hi = max(0, a - extra - f), min(frames, b + extra + f)
            x = read_raw(path, lo, hi - lo)
            w = weights(lo, hi - lo, [(max(lo, a - f), min(hi, b + f))], f)
            y = x * (1 - w) + highpass(x, rate, hz) * w
            out.seek(lo * 4)
            out.write(y.astype("<f4").tobytes())
            done += 1
    return done
