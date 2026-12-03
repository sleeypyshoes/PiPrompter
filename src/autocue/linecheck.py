"""
Line check: watches the prompter's position, and as each sentence is
finished has the judge score it, asks the Director about borderline ones,
logs the verdict and tells the screens.

For now it only watches. Nothing changes on the prompter display: the
verdicts go to the take log and the remote, so the thresholds can be tuned
on real takes before any PICKUP banner is switched on.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .director import Director
from .judge import (PICKUP, Decision, Heard, Metrics, Sentence, decide, measure,
                    sentence_at, split_sentences)
from .script_parser import ParsedScript
from .takes import timecode

SETTLE = 0.9        # seconds after a sentence ends before judging it
TAIL = 0.6          # heard words this long after the end still belong to it
LEAD = 4.0          # and this long before the prompter entered it
UNSEEN = 20.0       # how far back to look for a sentence nobody saw begin
JUMP_SETTLE = 1.5   # seconds after a manual move before sentences count again
STRICTNESS = ("strict", "normal", "loose")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "strictness": "normal",
    "critical_numbers": True,
    "director": False,
    "director_model": "claude-haiku-5-5",
}


class LineCheck:
    """
    Args:
        out_dir: where the per-session line logs go (beside the take logs)
        notify: sends a message to every screen
        director: the optional second opinion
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
        self.file: Path | None = None
        self.take_number: Callable[[], int | None] = lambda: None
        self.listening = False        # main.py: the second recogniser is running
        self.unavailable = ""         # why it can't run, if it can't
        self._tasks: set[asyncio.Task[None]] = set()
        self._clear_progress()

    def _clear_progress(self) -> None:
        self._active: int | None = None       # sentence being read
        self._entered: dict[int, float] = {}  # when this attempt at it began
        self._restarts: dict[int, int] = {}
        self._attempts: dict[int, int] = {}
        self._pending: list[tuple[int, float]] = []   # (sentence, when it ended)
        self._last_raw: int | None = None
        self._last_here: int | None = None    # sentence at the last position
        self._unseen: set[int] = set()        # judged only if they were clearly read
        self._jump_until = 0.0                # ignore movement until a manual jump settles
        self._cursor = 0.0                    # heard words before this are spoken for

    # --------------------------------------------------------------- settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled"))

    def configure(self, settings: dict[str, Any] | None) -> None:
        merged = dict(DEFAULTS)
        merged.update({k: v for k, v in (settings or {}).items() if k in DEFAULTS})
        if merged["strictness"] not in STRICTNESS:
            merged["strictness"] = "normal"
        self.settings = merged
        self.director.configure(bool(merged["enabled"] and merged["director"]),
                                merged["director_model"])
        self.director.warm_up()

    def state(self) -> dict[str, Any]:
        """For the settings screen. Never includes the key."""
        from .director import MODELS, key_saved
        return {
            **self.settings,
            "listening": self.listening,
            "unavailable": self.unavailable,
            "keySaved": key_saved(self.director.key_file),
            "directorStatus": self.director.status,
            "directorDetail": self.director.detail,
            "directorModels": list(MODELS),
            "results": self.results[-200:],
            "file": str(self.file) if self.file else None,
        }

    # ----------------------------------------------------------------- script

    def set_script(self, parsed: ParsedScript | None, text: str = "") -> None:
        self.sentences = split_sentences(
            parsed, bool(self.settings["critical_numbers"])) if parsed else []
        self.director.set_script(text)
        self._clear_progress()

    # --------------------------------------------------------------- sessions

    def start_session(self) -> None:
        self.results = []
        self._clear_progress()
        self._cursor = self.clock()
        self.file = None
        if self.enabled:
            stamp = datetime.fromtimestamp(self.wall()).strftime("%Y-%m-%d_%H-%M-%S")
            self.out_dir.mkdir(parents=True, exist_ok=True)
            self.file = self.out_dir / f"lines_{stamp}.jsonl"

    async def end_session(self, words: Callable[[float, float | None], list[Heard]] | None) -> None:
        """Judge anything still waiting, then close the log."""
        if (self._active is not None and self._last_raw is not None
                and self._active < len(self.sentences)):
            sentence = self.sentences[self._active]
            # Stopped part-way through a sentence: only count it if on its last word
            if self._last_raw >= sentence.last_raw:
                self._pending.append((self._active, self.clock()))
        self._active = None
        if words is not None:
            await self.tick(words, flush=True)
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=6)
        self._pending = []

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
        if not self.enabled or not self.sentences:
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
            if here < count:
                self._begin(here, now)
            else:
                self._active = None
            return

        if here == self._last_here:
            if (active == here and is_jump and previous is not None
                    and raw_index < previous):
                self._restarts[here] = self._restarts.get(here, 0) + 1
            return
        self._last_here = here

        if active is not None and here < active:
            # Gone back to an earlier sentence to read it again: whatever was
            # waiting from there onwards is being redone
            waiting = any(i == here for i, _ in self._pending)
            self._pending = [(i, t) for i, t in self._pending if i < here]
            if waiting:
                # Not judged yet, so this is still the same attempt (often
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
        self._attempts[index] = self._attempts.get(index, 0) + 1

    # ---------------------------------------------------------------- judging

    async def tick(self, words: Callable[[float, float | None], list[Heard]],
                   flush: bool = False) -> None:
        """Judge the sentences whose time has come. `words(since, until)` gives
        what the open recogniser heard."""
        if not self._pending:
            return
        now = self.clock()
        due = [(i, t) for i, t in self._pending if flush or now >= t + SETTLE]
        if not due:
            return
        self._pending = [p for p in self._pending if p not in due]
        for index, ended in due:
            sentence = self.sentences[index] if index < len(self.sentences) else None
            if sentence is None or sentence.header:
                continue
            since = max(self._cursor, self._entered.get(index, ended) - LEAD)
            heard = words(since, ended + TAIL)
            metrics = measure(sentence, heard, self._restarts.get(index, 0))
            if index in self._unseen:
                self._unseen.discard(index)
                if metrics.word_accuracy < 0.5:
                    continue    # no sign it was read: the prompter just started here
            if metrics.span_end is not None:
                self._cursor = max(self._cursor, metrics.span_end)
            decision = decide(metrics, self.settings["strictness"])
            record = self._record(sentence, metrics, decision, ended)
            if decision.grey and self.director.status in ("ready", "offline", "error"):
                task = asyncio.ensure_future(self._ask(record, sentence, metrics, decision))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            else:
                await self._publish(record)

    def _record(self, sentence: Sentence, metrics: Metrics, decision: Decision,
                ended: float) -> dict[str, Any]:
        wall = self.wall() - (self.clock() - ended)
        return {
            "time": datetime.fromtimestamp(wall).isoformat(timespec="milliseconds"),
            "timecode": timecode(wall, self.fps),
            "take": self.take_number(),
            "sentence": sentence.index,
            "attempt": self._attempts.get(sentence.index, 1),
            "firstWord": sentence.first_raw,
            "lastWord": sentence.last_raw,
            "text": sentence.text,
            "heard": metrics.heard,
            "metrics": metrics.as_dict(),
            "verdict": decision.verdict,
            "reason": decision.reason,
            "rulesVerdict": decision.verdict,
            "rulesReason": decision.reason,
            "grey": decision.grey,
            "source": "rules",
        }

    async def _ask(self, record: dict[str, Any], sentence: Sentence, metrics: Metrics,
                   decision: Decision) -> None:
        answer = await self.director.judge(
            sentence.text, metrics.heard, metrics.as_dict(), self.settings["strictness"],
            decision.verdict, [s.text for s in sentence.slots if s.critical])
        if answer is None:
            record["source"] = "rules (Claude unavailable)"
        else:
            record.update(verdict=answer["verdict"], reason=answer["reason"],
                          meaningPreserved=answer["meaning_preserved"], source="claude")
        await self._publish(record)

    async def _publish(self, record: dict[str, Any]) -> None:
        self.results.append(record)
        mark = {"PASS": "ok", "NOTE": "note", PICKUP: "PICKUP"}.get(record["verdict"], "?")
        print(f"[LINE] {mark:6} {record['metrics']['wordAccuracy']:.0%} "
              f"({record['source']}) {record['text'][:60]!r}: {record['reason']}")
        if self.file is not None:
            try:
                with open(self.file, "a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError as e:
                print(f"[LINE] couldn't write the log: {e}")
        await self.notify({"type": "line_verdict", "line": record,
                           "directorStatus": self.director.status,
                           "directorDetail": self.director.detail})
