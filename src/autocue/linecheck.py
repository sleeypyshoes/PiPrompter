"""
The take log: every time a sentence is read, that read is logged as a take
of that line. Nobody presses anything. Go back and read a line again and it
is take 2 of that line. Stumble and start the line again from the top, and
the stumble is logged as a false start and the fresh read as the next take.

Nothing here judges a take: whether it is good is for the reader to say, by
rating it good or no good (a first version scored each take and asked Claude
about borderline ones; on a real voice it flagged retakes and restarts as
faults, and the user asked for it to go, 2026-12-03).

With "note what was said" switched on, a second recogniser hears what was
really said, ad-libs included, and each take carries those words. They also
give truer in and out times for the line. It is rough, and it works offline.

The cut list (one row per line: which take to use and where it is) is
rewritten after every take, so nothing is lost if the power goes.
"""

from __future__ import annotations

import csv
import json
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .director import Director
from .judge import Heard, Sentence, measure, sentence_at, split_sentences
from .script_parser import ParsedScript
from .takes import timecode

SETTLE = 0.9        # seconds after a sentence ends before logging it
TAIL = 0.6          # heard words this long after the end still belong to it
LEAD = 10.0         # and this long before the prompter entered it (after an
                    # ad-lib the prompter can be late finding its place)
UNSEEN = 20.0       # how far back to look for a sentence nobody saw begin
JUMP_SETTLE = 1.5   # seconds after a manual move before sentences count again
SAID = 60.0         # words said this long before a line are kept with its take
RESTART_MIN = 3     # words into a line before going back counts as a restart
RESTART_NEAR = 4    # the tracker finds its place this many words into the reread
WORD_TIME = 0.35    # seconds a word takes, for working back to when a reread began
RATINGS = ("good", "ng")
KEPT = 1000         # takes kept in memory and sent to the screens

DEFAULTS: dict[str, Any] = {
    "enabled": False,   # note what was said (the second recogniser)
}


def usable(take: dict[str, Any]) -> bool:
    """Can this take go in the edit? The reader's rating decides; a false start can't."""
    if take.get("rating"):
        return take["rating"] == "good"
    return not take.get("falseStart")


def best_take(takes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    The take of a line to use: the last one rated good, else the last one
    not ruled out (a line is read again because the earlier reads weren't
    right, so later is better).
    """
    rated = [t for t in takes if t.get("rating") == "good"]
    if rated:
        return rated[-1]
    good = [t for t in takes if usable(t)]
    return good[-1] if good else None


class LineCheck:
    """
    Args:
        out_dir: where the per-session logs and cut lists go
        notify: sends a message to every screen
        director: only still here to look after a saved Claude key
        clock: monotonic seconds, the same clock the heard words are timed by
    """

    def __init__(self, out_dir: Path | str, notify: Callable[[dict[str, Any]], Awaitable[None]],
                 director: Director | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, fps: int = 25) -> None:
        self.out_dir = Path(out_dir)
        self.notify = notify
        self.director = director or Director()
        self.clock = clock
        self.wall = wall
        self.fps = fps
        self.settings: dict[str, Any] = dict(DEFAULTS)
        self.sentences: list[Sentence] = []
        self.results: list[dict[str, Any]] = []
        self.file: Path | None = None           # every take, in detail (JSON lines)
        self.cutlist: Path | None = None        # one row per line, for the edit (CSV)
        self.in_session = False
        self._next_id = 1
        self.listening = False        # main.py: the second recogniser is running
        self.unavailable = ""         # why it can't run, if it can't
        self._clear_progress()

    def _clear_progress(self) -> None:
        self._active: int | None = None       # sentence being read
        self._entered: dict[int, float] = {}  # when this attempt at it began
        self._restarts: dict[int, int] = {}
        self._pending: list[tuple[int, float]] = []   # (sentence, when it ended)
        self._false: dict[tuple[int, float], float] = {}  # pending false starts: when they began
        self._last_raw: int | None = None
        self._last_here: int | None = None    # sentence at the last position
        self._unseen: set[int] = set()        # logged only if they were clearly read
        self._jump_until = 0.0                # ignore movement until a manual jump settles
        self._cursor = 0.0                    # heard words before this are spoken for
        self._ratings: dict[int, str] = {}    # rated before the take was logged

    # --------------------------------------------------------------- settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled"))

    def configure(self, settings: dict[str, Any] | None) -> None:
        merged = dict(DEFAULTS)
        merged.update({k: v for k, v in (settings or {}).items() if k in DEFAULTS})
        self.settings = merged

    def state(self) -> dict[str, Any]:
        """For the screens. Never includes the key."""
        from .director import key_saved
        return {
            **self.settings,
            "listening": self.listening,
            "unavailable": self.unavailable,
            "keySaved": key_saved(self.director.key_file),
            "results": self.results[-KEPT:],
            "inSession": self.in_session,
            "file": str(self.file) if self.file else None,
            "cutlist": str(self.cutlist) if self.cutlist else None,
        }

    # ----------------------------------------------------------------- script

    def set_script(self, parsed: ParsedScript | None, text: str = "") -> None:
        self.sentences = split_sentences(parsed, False) if parsed else []
        self._clear_progress()

    # --------------------------------------------------------------- sessions

    def start_session(self) -> None:
        """Prompting started. The files are made when the first take is logged."""
        self.results = []
        self._next_id = 1
        self._clear_progress()
        self._cursor = self.clock()
        stamp = datetime.fromtimestamp(self.wall()).strftime("%Y-%m-%d_%H-%M-%S")
        self.file = self.out_dir / f"lines_{stamp}.jsonl"
        self.cutlist = self.out_dir / f"cutlist_{stamp}.csv"
        self.in_session = True

    async def end_session(self, words: Callable[[float, float | None], list[Heard]] | None) -> None:
        """Log anything still waiting, then close the log."""
        if (self._active is not None and self._last_raw is not None
                and self._active < len(self.sentences)):
            sentence = self.sentences[self._active]
            # Stopped part-way through a sentence: only count it if on its last word
            if self._last_raw >= sentence.last_raw:
                self._pending.append((self._active, self.clock()))
        self._active = None
        await self.tick(words, flush=True)
        self._pending = []
        self._false = {}
        self.in_session = False

    # --------------------------------------------------------------- position

    def on_manual_jump(self) -> None:
        """Someone moved the prompter by hand: the sentence in hand is abandoned."""
        self._active = None
        self._last_raw = None
        self._last_here = None
        self._jump_until = self.clock() + JUMP_SETTLE

    def on_position(self, raw_index: int, is_jump: bool = False) -> None:
        """
        The prompter's position moved (called on every change). The position
        is the next word to be read, so a sentence is finished when the
        position passes its last word.
        """
        if not self.in_session or not self.sentences:
            return
        now = self.clock()
        count = len(self.sentences)
        if raw_index > self.sentences[-1].last_raw:
            here = count                    # past the end of the script
        else:
            found = sentence_at(self.sentences, raw_index)
            here = found.index if found else 0
        previous, self._last_raw = self._last_raw, raw_index
        active = self._active

        if now < self._jump_until:
            # Still settling after a manual move: just note where we are
            self._pending = [(i, t) for i, t in self._pending if i < here]
            self._last_here = here
            if here >= count:
                self._active = None
            elif self._active != here:
                self._begin(here, now)      # once: this is the next take of it
            return

        if here == self._last_here:
            if (active == here and is_jump and previous is not None
                    and raw_index < previous and here < count):
                first = self.sentences[here].first_raw
                if previous - first >= RESTART_MIN and raw_index - first <= RESTART_NEAR:
                    # Back to the top of the line after a stumble: what was
                    # read so far is a false start, and this is a fresh take.
                    # The tracker only finds its place a few words into the
                    # reread, so work back to when that began.
                    began = self._entered.get(here, now)
                    restart = max(began, now - (raw_index - first) * WORD_TIME)
                    self._false[(here, restart)] = began
                    self._pending.append((here, restart))
                    self._begin(here, restart)
                else:
                    # Went back a few words mid-line: the same take
                    self._restarts[here] = self._restarts.get(here, 0) + 1
            return
        self._last_here = here

        if active is not None and here < active:
            # Gone back to an earlier sentence to read it again: whatever was
            # waiting from there onwards is being redone
            waiting = any(i == here for i, _ in self._pending)
            self._pending = [(i, t) for i, t in self._pending if i < here]
            if waiting:
                # Not logged yet, so this is still the same attempt (often
                # just the tracker settling at a sentence boundary)
                self._active = here
                if is_jump:
                    self._restarts[here] = self._restarts.get(here, 0) + 1
            else:
                self._begin(here, now)
            return

        if active is not None:
            self._pending.append((active, now))     # moved on: it's finished
        before = here - 1
        at_start = here == count or raw_index == self.sentences[here].first_raw
        if before >= 0 and before != active and at_start:
            # Arrived at the start of a sentence without being seen in the
            # one before (the tracker caught up in one step): reaching here
            # means that one was just read to its end
            self._begin(before, now - UNSEEN)
            self._unseen.add(before)
            self._pending.append((before, now))
        if here < count:
            self._begin(here, now)
        else:
            self._active = None

    def _begin(self, index: int, now: float) -> None:
        self._active = index
        self._entered[index] = now
        self._restarts[index] = 0

    # ---------------------------------------------------------------- logging

    async def tick(self, words: Callable[[float, float | None], list[Heard]] | None,
                   flush: bool = False) -> None:
        """
        Log the sentences whose time has come. `words(since, until)` gives
        what the open recogniser heard; without it the take is logged with
        its times only.
        """
        if not self._pending:
            return
        now = self.clock()
        due = [(i, t) for i, t in self._pending if flush or now >= t + SETTLE]
        if not due:
            return
        self._pending = [p for p in self._pending if p not in due]
        listening = words is not None and self.enabled
        for index, ended in due:
            false_from = self._false.pop((index, ended), None)
            sentence = self.sentences[index] if index < len(self.sentences) else None
            if sentence is None or sentence.header:
                continue
            unseen = index in self._unseen and false_from is None
            if unseen:
                self._unseen.discard(index)
            entered = false_from if false_from is not None else self._entered.get(index, ended)
            started, finished, said = entered, ended, ""
            if listening and words is not None:
                # Everything said since the last take belongs to this one,
                # so an ad-lib on the way into a line is kept with it
                said_words = words(max(self._cursor, entered - SAID), ended + TAIL)
                if false_from is not None:
                    said_words = [h for h in said_words if h.start < ended]
                    self._cursor = max(self._cursor, ended)
                else:
                    near = [h for h in said_words if h.start >= entered - LEAD]
                    metrics = measure(sentence, near, 0)
                    if unseen and metrics.word_accuracy < 0.5:
                        continue    # no sign it was read: the prompter just started here
                    if metrics.span_start is not None and metrics.span_end is not None:
                        # The position passes the last word a moment after it
                        # was said: the heard words give truer in and out points
                        finished = metrics.span_end
                        started = min(metrics.span_start, finished)
                        said_words = [h for h in said_words if h.start < finished]
                    self._cursor = max(self._cursor, finished)
                said = " ".join(h.word for h in said_words)
            elif unseen:
                continue    # can't tell whether it was read
            restarts = 0 if false_from is not None else self._restarts.get(index, 0)
            await self._publish(self._record(sentence, said, started, finished,
                                             false_from is not None, restarts))

    def _wall(self, at: float) -> float:
        """Time of day for a moment on the monotonic clock."""
        return self.wall() - (self.clock() - at)

    def _record(self, sentence: Sentence, said: str, started: float, ended: float,
                false_start: bool = False, restarts: int = 0) -> dict[str, Any]:
        """One take of one line. It joins the list straight away."""
        end_wall = self._wall(ended)
        record: dict[str, Any] = {
            "id": self._next_id,
            "time": datetime.fromtimestamp(end_wall).isoformat(timespec="milliseconds"),
            "startTimecode": timecode(self._wall(started), self.fps),
            "timecode": timecode(end_wall, self.fps),
            "sentence": sentence.index,
            # Counted from the takes logged, false starts included
            "take": 1 + sum(1 for r in self.results if r["sentence"] == sentence.index),
            "firstWord": sentence.first_raw,
            "lastWord": sentence.last_raw,
            "text": sentence.text,
            "heard": said,
            "falseStart": false_start,
            "restarts": restarts,
            "rating": "" if false_start else self._ratings.pop(sentence.index, ""),
        }
        self._next_id += 1
        self.results.append(record)
        del self.results[:-KEPT]
        return record

    async def _publish(self, record: dict[str, Any]) -> None:
        kind = "false start" if record["falseStart"] else "take"
        print(f"[TAKE] {kind} {record['take']} {record['text'][:60]!r}"
              + (f" said: {record['heard'][:80]!r}" if record["heard"] else ""))
        self._save()
        await self.notify({"type": "line_verdict", "line": record, "action": "log"})

    # ----------------------------------------------------------------- rating

    async def rate(self, rating: str, record_id: int | None = None) -> dict[str, Any] | None:
        """
        Rate a take good or no good: the given take, else the line just read. Rating it the same again
        clears the rating. Returns the take, or None if there was nothing
        to rate (or the line just read hasn't been logged yet: the rating
        waits for it).
        """
        if rating not in RATINGS:
            return None
        if record_id is None:
            if self._pending:
                index = self._pending[-1][0]
                self._ratings[index] = "" if self._ratings.get(index) == rating else rating
                return None
            record = self.results[-1] if self.results else None
        else:
            record = next((r for r in self.results if r["id"] == record_id), None)
        if record is None:
            return None
        record["rating"] = "" if record["rating"] == rating else rating
        self._save()
        await self.notify({"type": "line_rated", "line": record})
        return record

    # ------------------------------------------------------------------ files

    def lines(self) -> list[dict[str, Any]]:
        """One entry per line read, in script order: its takes and the one to use."""
        by_line: dict[int, list[dict[str, Any]]] = {}
        for record in self.results:
            by_line.setdefault(record["sentence"], []).append(record)
        out = []
        for index in sorted(by_line):
            takes = by_line[index]
            out.append({"sentence": index, "text": takes[-1]["text"], "takes": takes,
                        "best": best_take(takes)})
        return out

    def cutlist_rows(self) -> list[list[Any]]:
        rows: list[list[Any]] = [["Line", "Script", "Takes", "Use take", "Start TC", "End TC",
                                  "Rating", "Said", "FPS"]]
        for number, line in enumerate(self.lines(), start=1):
            best = line["best"]
            if best is None:
                rows.append([number, line["text"], len(line["takes"]), "", "", "",
                             "NO GOOD TAKE", "", self.fps])
                continue
            rows.append([number, line["text"], len(line["takes"]), best["take"],
                         best["startTimecode"], best["timecode"],
                         "GOOD" if best["rating"] == "good" else "not rated",
                         best["heard"], self.fps])
        return rows

    def _save(self) -> None:
        """Rewrite both files: they are small, and a rating can change any row."""
        if self.file is None or self.cutlist is None or not self.results:
            return
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            with open(self.file, "w", encoding="utf-8", newline="\n") as f:
                for record in self.results:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
            with open(self.cutlist, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerows(self.cutlist_rows())
        except OSError as e:
            print(f"[LINE] couldn't write the log: {e}")
