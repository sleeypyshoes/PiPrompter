"""
When a read is over: once the last word of the script was reached AND nobody has said anything for a while.

A presenter often goes on in their own words after the script's last one, so reaching it only starts the wait. Any speech,
from the script or not, starts it again.

Speech is a word heard by the recogniser that hears everything (listener.py) while the microphone was louder than the place is.
Words alone won't do: it makes a word of a gust of wind now and then. Nor will loudness: a door or a car would keep the
recording going. Where one of the two isn't known the other is gone by.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from .pauses import Pauses

if TYPE_CHECKING:
    from .judge import Heard

QUIET, CHOICES = 7, (3, 5, 7, 10, 15)     # seconds with nothing said that end a read: as it comes, and what it may be set to
LOOK_BACK = 5.0         # seconds more than that are looked through for words
BEHIND = 2.0            # seconds the recogniser may be behind before loudness stands in for what it hasn't heard yet
NO_SOUND = 1.5          # seconds with nothing from the microphone: it was unplugged, so nobody knows if it is quiet


class Ending:
    def __init__(self, pauses: Pauses, clock: Callable[[], float] = time.monotonic) -> None:
        self.pauses, self.clock = pauses, clock
        self.words: Callable[[float], list[Heard]] | None = None    # main.py: what was heard since a moment
        self.heard_to: Callable[[], float | None] = lambda: None    # and up to when the sound has been listened to
        self._began = self._since = 0.0

    def begin(self) -> None:
        """A read begins."""
        self._began = self.clock()

    def wait(self) -> None:
        """The quiet is counted from now."""
        self._since = self.clock()

    def quiet(self, enough: float) -> bool:
        """Has nothing been said for so many seconds?"""
        now = self.clock()
        sound = self.pauses.last
        if sound is not None and self._began <= sound < now - NO_SOUND:
            self._since = now
            return False
        self._since = max(self._since, self._spoke(now - enough - LOOK_BACK))
        return now - self._since >= enough

    def _spoke(self, since: float) -> float:
        """When something was last said, if it was since then."""
        if self.words is None:
            return self.pauses.loud(since, self.clock()) or since
        last = max((h.end for h in self.words(since) if self.pauses.loud(h.start, h.end) is not False), default=since)
        heard_to = self.heard_to()
        if heard_to is not None and self.clock() - heard_to > BEHIND:
            last = max(last, self.pauses.loud(max(since, heard_to), self.clock()) or since)
        return last
