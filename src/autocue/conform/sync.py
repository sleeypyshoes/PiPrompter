"""Finding a take's sound inside a clip's sound."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .media import RATE

SURE = 2.0          # the best match must stand this far above the next best to be believed
NEAR = 0.2          # seconds: a take's own match must sit this close to what the others say
FAINT = 1.2         # a match this far above the rest is believed if it agrees with the sure ones


@dataclass
class Match:
    seconds: float      # where in the clip the take's WAV starts
    strength: float     # how far the best match stands above the next best elsewhere (1 = no better than chance)


def _sharpen(x: np.ndarray) -> np.ndarray:
    """Flatten the spectrum a little (a first difference), so the match is by detail, not by rumble."""
    return np.diff(x, prepend=x[:1]) if len(x) else x


def find(take: np.ndarray, clip: np.ndarray, spectrum: np.ndarray | None = None,
         size: int | None = None) -> Match | None:
    """Where `take` best fits in `clip` (both mono at RATE), by cross-correlation."""
    if len(take) < RATE // 2 or len(clip) < len(take):
        return None
    take = _sharpen(take)
    size = size or clip_size(len(clip))
    if spectrum is None:
        spectrum = clip_spectrum(clip, size)
    match = np.fft.irfft(spectrum * np.conj(np.fft.rfft(take, size)), size)[:len(clip) - len(take) + 1]
    # Loud passages of the clip would win by loudness alone: divide by the clip's energy under the take
    sharp = _sharpen(clip).astype(np.float64)
    energy = np.cumsum(np.concatenate(([0.0], sharp * sharp)))
    under = np.sqrt(np.maximum(energy[len(take):] - energy[:-len(take)], 1e-9))
    score = match / (under[:len(match)] + 0.05 * float(np.median(under)) + 1e-9)
    best = int(np.argmax(score))
    guard = RATE // 2
    rest = np.concatenate((score[:max(0, best - guard)], score[best + guard:]))
    if not len(rest):       # a take almost as long as the clip fits in one place only, right or wrong: that says nothing
        return None
    floor = float(np.max(rest))
    peak = float(score[best])
    strength = peak / floor if floor > 0 else (10.0 if peak > 0 else 0.0)
    return Match(best / RATE, strength)


def clip_size(samples: int) -> int:
    return 1 << int(np.ceil(np.log2(max(2, samples * 2))))


def clip_spectrum(clip: np.ndarray, size: int) -> np.ndarray:
    return np.fft.rfft(_sharpen(clip), size)


def settle(found: dict[int, tuple[float, Match]], about: float | None = None,
           within: float = 5.0) -> tuple[float | None, dict[int, bool]]:
    """
    One clip, many takes: each take's match says when the clip started on
    the Pi's clock (the take's own time minus where it was found). The
    clock does not move between takes, so true matches agree with each
    other and false ones are scattered: the clip started where the
    weightiest group of believable matches says, and every take whose
    match agrees with that (even a faint one) is placed by its own sound.
    found: take id -> (when the take's WAV started on the Pi's clock, its match).
    about: when the camera said it rolled, if known: matches far from it are not believed.
    Returns when the clip started on the Pi's clock, and for each take
    whether its own match is to be used.
    """
    starts = {k: wall - m.seconds for k, (wall, m) in found.items()}
    if about is not None:
        starts = {k: s for k, s in starts.items() if abs(s - about) <= within}
    seeds = [k for k in starts if found[k][1].strength >= SURE]
    if not seeds:
        return None, dict.fromkeys(found, False)

    def weight(seed: int) -> float:
        return sum(found[k][1].strength for k in seeds if abs(starts[k] - starts[seed]) <= NEAR)
    best = max(seeds, key=weight)
    group = [starts[k] for k in seeds if abs(starts[k] - starts[best]) <= NEAR]
    middle = float(np.median(group))
    return middle, {k: k in starts and abs(starts[k] - middle) <= NEAR and found[k][1].strength >= FAINT
                    for k in found}
