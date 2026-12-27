"""
Putting a recording's takes right by hand, or by the words heard: where a
take begins and ends, one take that is really two, two that are really
one, and a stretch of the recording that belongs to a line.

The recording of a run (`run_*.wav`) and the takes cut from it are never
changed. A correction cuts a new take from the run and has the edit use
it, and how the takes stood before it is kept beside the sound, so that
it can be undone (`undo`), the newest first.
"""

from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import follow
from .judge import Heard, Sentence
from .linecheck import LineCheck, public
from .safefile import write_safely
from .wavs import read_wav

BEFORE, AFTER = 0.2, 0.3    # seconds of room kept either side of a line's words, where the words beside them leave it
SHORTEST = 0.3              # seconds: no take is shorter
SAME_BREATH = 0.5           # a pause under this is one stretch of talk, as the live recogniser hears it
LOST = 0.5                  # so much of a word outside a take, and the take has lost it
KEPT = "before_correction_"


class Wrong(ValueError):
    """It can't be done, in words for the person."""


@dataclass
class Go:
    """A line read out in a run: where its own words begin and end, and whether it was left for another go."""
    run: str
    line: int
    begins: float
    ends: float
    whole: bool
    words: list[Heard]
    low: float = 0.0            # the words beside it end and begin here
    high: float = math.inf

    @property
    def cut(self) -> tuple[float, float]:
        """Where to cut it: a little room either side, and never into the words beside it."""
        return (round(max(0.0, self.begins - BEFORE, min(self.begins, (self.low + self.begins) / 2)), 3),
                round(min(self.ends + AFTER, max(self.ends, (self.ends + self.high) / 2)), 3))


def goes(check: LineCheck, words: dict[str, list[Heard]]) -> list[Go]:
    """Every go at every line, in the order they were said, by the words made out in the whole of each run."""
    out: list[Go] = []
    from .server import render_script_with_word_indices
    parsed = render_script_with_word_indices(check._text)[2]
    for run, said in words.items():
        first = min((r["firstWord"] for r in check.results if r.get("master") == run), default=0)
        reader = follow.Follower(parsed, at=first, clock=lambda: 0.0)
        reader._from = -1.0
        lines = {s.index: s.text for s in reader.sentences if not s.header and s.slots}
        stretch: list[Heard] = []
        for i, word in enumerate(said):
            stretch.append(word)
            if i + 1 == len(said) or said[i + 1].start - word.end > SAME_BREATH:
                reader.hear(stretch, True)
                stretch = []
        for visit in follow.visits(reader.words(), lines):
            begins, ends = visit.begins, visit.ends
            own = [h for h in said if begins - 0.001 <= h.start < ends]
            out.append(Go(run, visit.line, begins, ends, visit.read, own,
                          max((h.end for h in said if h.start < begins - 0.001), default=0.0),
                          min((h.start for h in said if h.start >= ends - 0.001), default=math.inf)))
    return out


def played(check: LineCheck) -> dict[int, tuple[str, float, float]]:
    """What the edit plays of each take it uses: take id: (its run, from, until), in seconds into the run."""
    out: dict[int, tuple[str, float, float]] = {}
    for take, start, end, *_ in check._kept_audio():
        if not take.get("master") or take.get("masterAt") is None:
            continue
        a, b = take["masterAt"] + start, take["masterAt"] + end
        was = out.get(take["id"])
        out[take["id"]] = (str(take["master"]), min(a, was[1]) if was else a, max(b, was[2]) if was else b)
    return out


def span_of(take: dict[str, Any]) -> tuple[str, float, float]:
    """Where a take plays, in its run, whether the edit uses it or not."""
    if not take.get("master") or take.get("masterAt") is None or not take.get("audio"):
        raise Wrong("There's no recording kept to cut that read from")
    at = float(take["masterAt"])
    return str(take["master"]), at + float(public(take)["audioFrom"]), at + float(take.get("audioLength") or 0)


def last_whole(found: list[Go], line: int, run: str = "", near: tuple[float, float] | None = None) -> Go | None:
    """The go to use of a line: in this run, the one lying most in this stretch of it; else the last that was whole."""
    whole = [g for g in found if g.line == line and g.whole and (not run or g.run == run)]
    if near is not None:
        within = [g for g in whole if min(g.ends, near[1]) - max(g.begins, near[0]) > 0]
        if within:
            return max(within, key=lambda g: (min(g.ends, near[1]) - max(g.begins, near[0]), g.begins))
    return whole[-1] if whole else None


def faults(check: LineCheck, found: list[Go], line: int, take: dict[str, Any] | None,
           where: dict[int, tuple[str, float, float]]) -> dict[str, Any] | None:
    """What is wrong with where a line's take was cut, by the words heard: None, or {lost, begun_again, at, ends}."""
    if take is None:
        go = last_whole(found, line)
        return {"kept": False, "at": go.cut[0], "ends": go.cut[1], "run": go.run} if go else None
    place = where.get(take["id"])
    if place is None or take.get("exact") or take.get("cut"):
        return None                     # put there by hand, or words were cut from it on purpose
    run, a, b = place
    go = last_whole(found, line, run, (a, b))
    if go is None or min(go.ends, b) <= max(go.begins, a):
        return None
    lost = [h.word for h in go.words if min(h.end, b) - max(h.start, a) < LOST * (h.end - h.start)]
    again = [g for g in found if g.line == line and g.run == run and g is not go and not g.whole and g.ends <= go.begins and g.begins >= a - 0.05]
    if not lost and not again:
        return None
    return {"kept": True, "lost": lost, "begun_again": len(again), "at": go.cut[0], "ends": go.cut[1], "run": run}


# ------------------------------------------------------------------ changing


def _files(check: LineCheck) -> list[Path]:
    return sorted(check.audio_dir.glob(f"{KEPT}*.json")) if check.audio_dir is not None and check.audio_dir.is_dir() else []


class Correction:
    """One change to a recording's takes, however many lines it touches: `keep()` at its end returns what undoes it."""

    def __init__(self, check: LineCheck, words: dict[str, list[Heard]] | None) -> None:
        if check.audio_dir is None or not check.results:
            raise Wrong("There is no sound kept of this recording")
        self.check, self.words = check, words or {}
        self.was = {"results": copy.deepcopy(check.results), "passed": list(check.passed)}
        self.made: list[int] = []

    def run(self, name: str = "") -> str:
        """A run by its file, or its number counted from 1. With only one there is no need to say."""
        runs = [str(m["file"]) for m in self.check.masters if (self.check.out_dir / str(m["file"])).is_file()]
        if not runs:
            raise Wrong("The full recording isn't on this machine")
        if not name:
            if len(runs) > 1:
                raise Wrong(f"This recording has {len(runs)} runs: say which, 1 to {len(runs)}")
            return runs[0]
        if name.isdigit() and 1 <= int(name) <= len(runs):
            return runs[int(name) - 1]
        there = next((r for r in runs if Path(r).name == Path(name).name), "")
        if not there:
            raise Wrong("There's no run with that name in this recording")
        return there

    def cut(self, line: Sentence, run: str, start: float, end: float, by_hand: bool = True) -> dict[str, Any]:
        """
        A new take of a line, cut from a run at exactly these seconds, for the edit to use. `by_hand`: somebody chose these
        ends, so the edit cuts at them. By the words alone, lines read straight on still run on in it, pauses and all.
        """
        check = self.check
        path = check.out_dir / run
        master = next((m for m in check.masters if m.get("file") == run), {})
        if not path.is_file():
            raise Wrong("The full recording isn't on this machine")
        try:
            rate, sound = read_wav(path, max(0.0, start), max(0.0, end - max(0.0, start)))
        except (OSError, ValueError) as e:
            raise Wrong("The full recording couldn't be read") from e
        start, seconds = max(0.0, start), len(sound) / rate if rate else 0.0
        if seconds < SHORTEST:
            raise Wrong("There's nothing there: check the start and the end")
        end = start + seconds
        heard = [h for h in self.words.get(run, []) if start <= (h.start + h.end) / 2 <= end]
        old = next((x["best"] for x in check.lines() if x["sentence"] == line.index), None)
        lead = max(0.0, heard[0].start - start) if heard else 0.0
        length = (heard[-1].end if heard else end) - start - lead
        ended = lead + length
        began = float(master["started"]) if master.get("started") is not None else check.now() - end
        record = check.made_by_hand(line, began + start + lead, began + start + ended,
                                    [Heard(h.word, h.start - start - lead, h.end - start - lead, h.conf) for h in heard])
        if old is not None:
            record["text"] = old["text"]        # reworded since it was read: moving its ends doesn't change that
            if old.get("redo"):
                record["redo"] = True
        check._keep_audio(record, (np.clip(sound, -1.0, 1.0) * 32767).astype("<i2").tobytes(), rate, lead)
        if not record["audio"]:
            raise Wrong("The new take couldn't be saved")
        record.update(master=run, masterAt=round(start, 4), exact="set" if by_hand else "words")
        for other in check.results:
            if other["sentence"] == line.index:
                other.pop("out", None)
                if other.get("rating") == "good":
                    other["rating"], other["ratedAt"] = "", 0.0
        record["rating"], record["ratedAt"] = "good", round(check.now(), 3)
        self.made.append(record["id"])
        return record

    def back(self) -> None:
        """Nothing was changed after all."""
        self.check.results[:] = self.was["results"]
        self.check.passed = self.was["passed"]

    def keep(self) -> str:
        """It is saved. Returns the code that undoes it."""
        check = self.check
        assert check.audio_dir is not None
        there = _files(check)
        number = int(there[-1].stem.removeprefix(KEPT)) + 1 if there else 1
        write_safely(check.audio_dir / f"{KEPT}{number:04d}.json", json.dumps({**self.was, "made": self.made}, ensure_ascii=False), "utf-8", None)
        check._save()
        return f"{number:04d}"


def undo(check: LineCheck, code: str = "") -> None:
    """The takes as they were before the newest correction. What was read since stays."""
    there = _files(check)
    if not there:
        raise Wrong("There's no correction to undo in this recording")
    newest = there[-1]
    if code and newest.stem != f"{KEPT}{code}":
        if any(f.stem == f"{KEPT}{code}" for f in there):
            raise Wrong("Something was corrected after that. Undo the newest first")
        raise Wrong("That was undone already, or is of another recording")
    try:
        was = json.loads(newest.read_text(encoding="utf-8"))
        old, made, passed = list(was["results"]), set(was["made"]), list(was["passed"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Wrong("What was kept of it can't be read") from e
    known = {r["id"] for r in old} | made
    check.results[:] = old + [r for r in check.results if r["id"] not in known]
    check.passed = passed
    check._save()
    newest.unlink(missing_ok=True)
