# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
Take logging.

A session starts when prompting starts and ends when it stops. Within a
session, each take covers the stretch of script read between take markers
(new take, redo, reset to the top). For every take we record:

* time-of-day timecode for its start and end, so takes can be found on a
  recorder or camera running time-of-day timecode
* the script it covered (where it started and the furthest point reached)
* a rating: good, no good, or unrated
* a note (e.g. "redo") and the words the recogniser heard

The log is rewritten to a CSV file after every change, so nothing is lost if
the app is closed mid-session. Open it in Excel or Numbers, or use it as a
shot log in the edit.
"""

from __future__ import annotations

import csv
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .safefile import free_path

RATINGS = ("", "good", "ng")


def timecode(epoch_seconds: float, fps: int = 25) -> str:
    """Time-of-day timecode HH:MM:SS:FF in local time (non-drop-frame)."""
    dt = datetime.fromtimestamp(epoch_seconds)
    frame = int((epoch_seconds % 1) * fps + 1e-6)  # guard float error at frame edges
    return f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}:{min(frame, fps - 1):02d}"


def duration(seconds: float) -> str:
    """Duration as M:SS."""
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60}:{seconds % 60:02d}"


@dataclass
class Take:
    """One take."""
    number: int
    start_time: float
    start_word: int
    end_time: float | None = None
    last_word: int | None = None  # furthest word reached
    rating: str = ""
    note: str = ""
    heard: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.end_time is None

    def covered(self) -> tuple[int, int]:
        """(first, last) word index covered."""
        last = self.last_word if self.last_word is not None else self.start_word
        return self.start_word, max(self.start_word, last)


class TakeLog:
    """
    Records takes for a prompting session.

    Args:
        out_dir: Folder for CSV logs (created if missing)
        words: Display words of the script, indexed like the prompter's word
            indices, used to show which part of the script a take covered
        fps: Frame rate for time-of-day timecode
        clock: Time source (seconds since epoch), replaceable for tests
    """

    def __init__(
        self,
        out_dir: Path | str = "takes",
        words: Sequence[str] = (),
        fps: int = 25,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.out_dir = Path(out_dir)
        self.words: list[str] = list(words)
        self.fps = fps
        self._clock = clock
        # Counted on from the start of the session by the steady clock, as the recording's own times are (linecheck.py)
        self._began: tuple[float, float] | None = None
        self.takes: list[Take] = []
        self.file: Path | None = None
        self.script_name = ""
        self.position = 0  # latest prompter position
        # After a redo, updates already in flight still carry the old
        # position for a moment; ignore them so they don't count as covered.
        self._ignore_positions_until = 0.0

    # ----------------------------------------------------------------- state

    @property
    def current(self) -> Take | None:
        """The active take, if any."""
        if self.takes and self.takes[-1].active:
            return self.takes[-1]
        return None

    @property
    def in_session(self) -> bool:
        return self.file is not None

    def clock(self) -> float:
        return self._clock() if self._began is None else self._began[0] + time.monotonic() - self._began[1]

    def set_script(self, words: Sequence[str], name: str = "") -> None:
        """
        Set the script words used for excerpts. A session in progress carries
        on (e.g. when the script is edited and reloaded mid-session); sessions
        follow start and stop prompting.
        """
        self.words = list(words)
        self.script_name = name

    # -------------------------------------------------------------- sessions

    def start_session(self, position: int = 0) -> Take:
        """Start a new session (new CSV file) with take 1 at position."""
        if self.in_session:
            self.end_session()
        self.takes = []
        self.position = position
        self._began = (self._clock(), time.monotonic()) if self._clock is time.time else None
        stamp = datetime.fromtimestamp(self.clock()).strftime("%Y-%m-%d_%H-%M-%S")
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.file = free_path(self.out_dir / f"takes_{stamp}.csv")
        take = self._begin(position, "")
        self.save()
        return take

    def end_session(self) -> None:
        """End the active take and close the session."""
        self._end_current()
        self.save()
        self.file = None

    # ----------------------------------------------------------------- takes

    def _begin(self, position: int, note: str) -> Take:
        take = Take(
            number=len(self.takes) + 1,
            start_time=self.clock(),
            start_word=max(0, position),
            note=note,
        )
        self.takes.append(take)
        return take

    def _end_current(self, note: str = "") -> None:
        take = self.current
        if take is None:
            return
        take.end_time = self.clock()
        if note:
            take.note = f"{take.note}; {note}" if take.note else note

    def new_take(self, position: int | None = None, note: str = "") -> Take:
        """End the current take and start the next one at position."""
        if not self.in_session:
            return self.start_session(self.position if position is None else position)
        start = self.position if position is None else position
        self._end_current()
        take = self._begin(start, note)
        self.position = start
        self.save()
        return take

    def redo(self, position: int) -> Take:
        """
        Abandon the current take and start again from position (usually the
        start of the sentence being read).
        """
        if not self.in_session:
            return self.start_session(position)
        self._end_current("stopped for redo")
        take = self._begin(position, f"redo from: {self.excerpt(position, position + 6)}")
        self.position = position
        self._ignore_positions_until = self.clock() + 0.4
        self.save()
        return take

    def mark(self, rating: str, number: int | None = None) -> Take | None:
        """
        Rate a take: the given take number, else the active take, else the
        most recent take. Marking with the take's current rating clears it.
        """
        if rating not in RATINGS:
            raise ValueError(f"Unknown rating: {rating!r}")
        take: Take | None
        if number is not None:
            take = next((t for t in self.takes if t.number == number), None)
        else:
            take = self.current or (self.takes[-1] if self.takes else None)
        if take is None:
            return None
        take.rating = "" if take.rating == rating else rating
        self.save()
        return take

    def note(self, text: str) -> None:
        """Add a note to the active take (once per distinct note)."""
        take = self.current
        if take is None or not text:
            return
        parts = [n for n in take.note.split("; ") if n]
        if text not in parts:
            take.note = "; ".join(parts + [text])
            self.save()

    # ------------------------------------------------------------ live feeds

    def on_position(self, word_index: int) -> None:
        """Record the prompter's position."""
        if self.clock() < self._ignore_positions_until:
            return
        self.position = word_index
        take = self.current
        if take is not None and word_index >= take.start_word and (
                take.last_word is None or word_index > take.last_word):
            take.last_word = word_index

    def on_heard(self, text: str) -> None:
        """Record a final (not partial) recognition result."""
        take = self.current
        text = text.strip()
        if take is not None and text:
            take.heard.append(text)

    # ---------------------------------------------------------------- output

    def excerpt(self, first: int, last: int, edge: int = 6) -> str:
        """Script text from first to last word, shortened in the middle."""
        if not self.words:
            return ""
        first = max(0, min(first, len(self.words) - 1))
        last = max(first, min(last, len(self.words) - 1))
        span = self.words[first:last + 1]
        if len(span) <= edge * 2 + 1:
            return " ".join(span)
        return " ".join(span[:edge]) + " … " + " ".join(span[-edge:])

    def take_dict(self, take: Take) -> dict[str, Any]:
        first, last = take.covered()
        end = take.end_time if take.end_time is not None else self.clock()
        return {
            "number": take.number,
            "rating": take.rating,
            "active": take.active,
            "startTc": timecode(take.start_time, self.fps),
            "endTc": timecode(take.end_time, self.fps) if take.end_time is not None else "",
            "duration": duration(end - take.start_time),
            "firstWord": first,
            "lastWord": last,
            "script": self.excerpt(first, last),
            "note": take.note,
        }

    def state(self) -> dict[str, Any]:
        """Summary for the UI."""
        current = self.current
        return {
            "inSession": self.in_session,
            "current": current.number if current else None,
            "file": str(self.file) if self.file else None,
            "takes": [self.take_dict(t) for t in self.takes],
        }

    def save(self) -> None:
        """Rewrite the CSV for the session."""
        if self.file is None:
            return
        rating_text = {"": "", "good": "GOOD", "ng": "NG"}
        with open(self.file, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow([
                "Take", "Rating", "Start TC", "End TC", "Duration",
                "Script covered", "Note", "Heard", "Script", "FPS",
            ])
            for take in self.takes:
                d = self.take_dict(take)
                writer.writerow([
                    take.number, rating_text[take.rating], d["startTc"], d["endTc"],
                    d["duration"], d["script"], take.note, " ".join(take.heard),
                    self.script_name, self.fps,
                ])
