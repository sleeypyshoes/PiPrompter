"""
Whether somebody is speaking, from how loud the microphone is.

Multicam's Auto (live switching that chooses the camera by itself) has
no sound of its own to go by, so the prompter tells it. No words are
needed for that, and none are sent: only speaking or not, and for how
long it has been quiet.
"""

from __future__ import annotations

import time
from collections import deque

KEEP = 30.0         # seconds of loudness to tell speech from the room by
ENOUGH = 3.0        # and at least this many before anything is said
APART = 8.0         # dB between the quiet and the loud: less is a hum, or nobody there
LINE = 0.4          # speech is above this much of the way from quiet to loud
HOLD = 0.2          # seconds: the gaps inside words and between them are no pause
FAINT = 0.25        # after the last word of a script somebody may talk more quietly, or turned away: speech is above this much
BESIDE = 0.4        # seconds: how far out the times of a word can be
STALE = 1.0         # with no sound from the microphone for this long nothing is known


class Pauses:
    def __init__(self) -> None:
        self._levels: deque[tuple[float, float]] = deque()      # (when, dB) of each chunk lately
        self._spoke = 0.0                                       # when somebody last did
        self._heard = False

    def note(self, chunk: bytes, now: float | None = None) -> None:
        """A chunk of the microphone's sound (16-bit mono)."""
        import numpy as np
        samples = np.frombuffer(chunk[:len(chunk) - len(chunk) % 2], dtype="<i2").astype(np.float32) / 32768.0
        if not len(samples):
            return
        now = time.monotonic() if now is None else now
        if self._levels and now - self._levels[-1][0] > STALE:
            self._levels.clear()            # the microphone was off: it may be another one, or another room
            self._heard = False
        level = 10 * float(np.log10(np.mean(samples * samples) + 1e-10))
        self._levels.append((now, level))
        while now - self._levels[0][0] > KEEP:
            self._levels.popleft()
        quiet, loud = np.percentile([db for _, db in self._levels], (5, 95))
        if now - self._levels[0][0] >= ENOUGH and loud - quiet >= APART and level > quiet + LINE * (loud - quiet):
            self._spoke, self._heard = now, True

    @property
    def last(self) -> float | None:
        """When there was last any sound from the microphone, loud or not."""
        return self._levels[-1][0] if self._levels else None

    def loud(self, start: float, end: float) -> float | bool | None:
        """
        When it was last loud enough for speech between two moments (give or take), or False. None where that can't be told:
        nothing was measured then, or the place is about as loud as anybody in it.
        """
        import numpy as np
        near = [(at, db) for at, db in self._levels if start - BESIDE <= at <= end + BESIDE]
        if not near or self._levels[-1][0] - self._levels[0][0] < ENOUGH:
            return None
        quiet, loud = np.percentile([db for _, db in self._levels], (5, 95))
        if loud - quiet < APART:
            return None
        return max((at for at, db in near if db > quiet + FAINT * (loud - quiet)), default=False)

    def says(self, now: float | None = None) -> tuple[bool, float] | None:
        """(speaking, seconds it has been quiet), or None while that isn't known."""
        now = time.monotonic() if now is None else now
        if not self._heard or now - self._levels[-1][0] > STALE:
            return None
        quiet = now - self._spoke
        return (True, 0.0) if quiet < HOLD else (False, quiet)
