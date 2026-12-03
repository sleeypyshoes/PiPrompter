"""
The line log: every time a sentence is read, that read is logged as a take
of that line. Nobody presses anything. Go back and read a line again and it
is take 2 of that line.

With the line check switched on, a second recogniser hears what was really
said and each take gets a verdict (PASS, NOTE or PICKUP) from the judge, with
a second opinion from the Director on borderline ones. A PICKUP can be shown
on the prompter, and the prompter can go back to the line by itself. With
the line check off, takes are still logged with their timecodes, unjudged.

Anyone can overrule a verdict by rating a take good or no good. The cut list
(one row per line: which take to use and where it is) is rewritten after
every take, so nothing is lost if the power goes.
"""

from __future__ import annotations

import asyncio
import csv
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
LEAD = 10.0         # and this long before the prompter entered it (after an
                    # ad-lib the prompter can be late finding its place)
UNSEEN = 20.0       # how far back to look for a sentence nobody saw begin
JUMP_SETTLE = 1.5   # seconds after a manual move before sentences count again
STRICTNESS = ("strict", "normal", "loose")
ON_PICKUP = ("log", "show", "back")     # what the prompter does about a PICKUP
RATINGS = ("good", "ng")
KEPT = 1000         # takes kept in memory and sent to the screens

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "strictness": "normal",
    "critical_numbers": True,
    "director": False,
    "director_model": "claude-haiku-5-5",
    "on_pickup": "show",
}


def usable(take: dict[str, Any]) -> bool:
    """Can this take go in the edit? A rating by hand overrules the verdict."""
    if take.get("rating"):
        return take["rating"] == "good"
    return take.get("verdict") != PICKUP


def best_take(takes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    The take of a line to use: the last one rated good by hand, else the
    last usable one (a line is read again because the earlier reads weren't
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
        self.file: Path | None = None           # every take, in detail (JSON lines)
        self.cutlist: Path | None = None        # one row per line, for the edit (CSV)
        self.in_session = False
        # Set by the server: moves the prompter back to a word. Returns False
        # when it can't just now (paused, not prompting).
        self.go_back: Callable[[int], Awaitable[bool]] | None = None
        self._next_id = 1
        self.listening = False        # main.py: the second recogniser is running
        self.unavailable = ""         # why it can't run, if it can't
        self._tasks: set[asyncio.Task[None]] = set()
        self._clear_progress()

    def _clear_progress(self) -> None:
        self._active: int | None = None       # sentence being read
        self._entered: dict[int, float] = {}  # when this attempt at it began
        self._restarts: dict[int, int] = {}
        self._pending: list[tuple[int, float]] = []   # (sentence, when it ended)
        self._last_raw: int | None = None
        self._last_here: int | None = None    # sentence at the last position
        self._unseen: set[int] = set()        # judged only if they were clearly read
        self._jump_until = 0.0                # ignore movement until a manual jump settles
        self._cursor = 0.0                    # heard words before this are spoken for
        self._ratings: dict[int, str] = {}    # rated before the take was logged
        self._sent_back: set[int] = set()     # lines the prompter already went back to

    # --------------------------------------------------------------- settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled"))

    def configure(self, settings: dict[str, Any] | None) -> None:
        merged = dict(DEFAULTS)
        merged.update({k: v for k, v in (settings or {}).items() if k in DEFAULTS})
        if merged["strictness"] not in STRICTNESS:
            merged["strictness"] = "normal"
        if merged["on_pickup"] not in ON_PICKUP:
            merged["on_pickup"] = "show"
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
            "results": self.results[-KEPT:],
            "inSession": self.in_session,
            "file": str(self.file) if self.file else None,
            "cutlist": str(self.cutlist) if self.cutlist else None,
        }

    # ----------------------------------------------------------------- script

    def set_script(self, parsed: ParsedScript | None, text: str = "") -> None:
        self.sentences = split_sentences(
            parsed, bool(self.settings["critical_numbers"])) if parsed else []
        self.director.set_script(text)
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
        """Judge anything still waiting, then close the log."""
        if (self._active is not None and self._last_raw is not None
                and self._active < len(self.sentences)):
            sentence = self.sentences[self._active]
            # Stopped part-way through a sentence: only count it if on its last word
            if self._last_raw >= sentence.last_raw:
                self._pending.append((self._active, self.clock()))
        self._active = None
        await self.tick(words, flush=True)
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=6)
        self._pending = []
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

    # ---------------------------------------------------------------- judging

    async def tick(self, words: Callable[[float, float | None], list[Heard]] | None,
                   flush: bool = False) -> None:
        """
        Log the sentences whose time has come. `words(since, until)` gives
        what the open recogniser heard; without it (line check off) the take
        is logged unjudged.
        """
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
            unseen = index in self._unseen
            self._unseen.discard(index)
            if words is None or not self.enabled:
                if unseen:
                    continue    # can't tell whether it was read
                record = self._record(sentence, None, None,
                                      self._entered.get(index, ended), ended)
                await self._publish(record)
                continue
            since = max(self._cursor, self._entered.get(index, ended) - LEAD)
            heard = words(since, ended + TAIL)
            metrics = measure(sentence, heard, self._restarts.get(index, 0))
            if unseen and metrics.word_accuracy < 0.5:
                continue    # no sign it was read: the prompter just started here
            if metrics.span_end is not None:
                self._cursor = max(self._cursor, metrics.span_end)
            decision = decide(metrics, self.settings["strictness"])
            started = metrics.span_start if metrics.span_start is not None else (
                self._entered.get(index, ended))
            # The position passes the last word a moment after it was said:
            # the heard words give the truer out-point for the edit
            finished = metrics.span_end if metrics.span_end is not None else ended
            record = self._record(sentence, metrics, decision, min(started, finished), finished)
            if decision.grey and self.director.status in ("ready", "offline", "error"):
                task = asyncio.ensure_future(self._ask(record, sentence, metrics, decision))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            else:
                await self._publish(record)

    def _wall(self, at: float) -> float:
        """Time of day for a moment on the monotonic clock."""
        return self.wall() - (self.clock() - at)

    def _record(self, sentence: Sentence, metrics: Metrics | None, decision: Decision | None,
                started: float, ended: float) -> dict[str, Any]:
        """One take of one line. It joins the list straight away."""
        end_wall = self._wall(ended)
        record: dict[str, Any] = {
            "id": self._next_id,
            "time": datetime.fromtimestamp(end_wall).isoformat(timespec="milliseconds"),
            "startTimecode": timecode(self._wall(started), self.fps),
            "timecode": timecode(end_wall, self.fps),
            "sentence": sentence.index,
            # Counted from the takes logged, so a read that was abandoned
            # part-way doesn't use up a number
            "take": 1 + sum(1 for r in self.results if r["sentence"] == sentence.index),
            "firstWord": sentence.first_raw,
            "lastWord": sentence.last_raw,
            "text": sentence.text,
            "heard": metrics.heard if metrics else "",
            "metrics": metrics.as_dict() if metrics else {},
            "verdict": decision.verdict if decision else "",
            "reason": decision.reason if decision else "",
            "rulesVerdict": decision.verdict if decision else "",
            "rulesReason": decision.reason if decision else "",
            "grey": bool(decision and decision.grey),
            "source": "rules" if decision else "",
            "rating": self._ratings.pop(sentence.index, ""),
        }
        self._next_id += 1
        self.results.append(record)
        del self.results[:-KEPT]
        return record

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
        if record["verdict"]:
            mark = {"PASS": "ok", "NOTE": "note", PICKUP: "PICKUP"}.get(record["verdict"], "?")
            print(f"[LINE] {mark:6} {record['metrics']['wordAccuracy']:.0%} "
                  f"({record['source']}) take {record['take']} "
                  f"{record['text'][:60]!r}: {record['reason']}")
        else:
            print(f"[LINE] take {record['take']} {record['text'][:60]!r}")
        self._save()
        await self.notify({"type": "line_verdict", "line": record,
                           "action": await self._act_on(record),
                           "directorStatus": self.director.status,
                           "directorDetail": self.director.detail})

    async def _act_on(self, record: dict[str, Any]) -> str:
        """
        What the prompter does about this take: "log" (nothing), "show" (a
        banner) or "back" (a banner, and it has gone back to the line).
        """
        if usable(record) or not self.in_session:
            return "log"
        index = record["sentence"]
        if self._active == index or (self._last_here is not None and self._last_here < index):
            return "log"    # already back there, reading it again
        action = str(self.settings["on_pickup"])
        if action != "back":
            return action
        # Go back once per line, and only while the reader is still close by:
        # a recogniser that keeps mishearing one line mustn't trap them on it
        close = self._last_here is not None and self._last_here <= index + 1
        if index in self._sent_back or not close or self.go_back is None:
            return "show"
        self._sent_back.add(index)
        return "back" if await self.go_back(record["firstWord"]) else "show"

    # ----------------------------------------------------------------- rating

    async def rate(self, rating: str, record_id: int | None = None) -> dict[str, Any] | None:
        """
        Rate a take good or no good by hand, which overrules its verdict:
        the given take, else the line just read. Rating it the same again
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
                                  "Verdict", "Note", "FPS"]]
        for number, line in enumerate(self.lines(), start=1):
            best = line["best"]
            if best is None:
                last = line["takes"][-1]
                rows.append([number, line["text"], len(line["takes"]), "", "", "",
                             "NEEDS PICKUP", last["reason"], self.fps])
                continue
            verdict = {"good": "GOOD (by hand)"}.get(best["rating"]) or best["verdict"] or "LOGGED"
            rows.append([number, line["text"], len(line["takes"]), best["take"],
                         best["startTimecode"], best["timecode"], verdict,
                         "" if best["verdict"] == "PASS" else best["reason"], self.fps])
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
