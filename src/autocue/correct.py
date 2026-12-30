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

from . import bestwords, follow, rescue
from .judge import Heard, Sentence, choose_words, same_word
from .linecheck import LineCheck, public
from .safefile import write_safely
from .script_parser import normalize_word
from .wavs import read_wav

BEFORE, AFTER = 0.2, 0.3    # seconds of room kept either side of a line's words, where the words beside them leave it
SHORTEST = 0.3              # seconds: no take is shorter
SAME_BREATH = 0.5           # a pause under this is one stretch of talk, as the live recogniser hears it
TWICE = 3                   # so many words said again are a second go at them. Two are, if they come straight after each other
RESTED = 2.0                # seconds of quiet that end a line whose words can't be made out, once most of its length was spoken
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
    known = bestwords.words_of(check.sentences)
    for run, said in words.items():
        first = min((r["firstWord"] for r in check.results if r.get("master") == run), default=0)
        reader = follow.Follower(parsed, at=first, clock=lambda: 0.0)
        reader._from = -1.0
        lines = {s.index: s.text for s in reader.sentences if not s.header and s.slots}
        stretch: list[Heard] = []
        aloud = bestwords.spoken(said, known)
        for i, word in enumerate(aloud):
            stretch.append(word)
            if i + 1 == len(aloud) or aloud[i + 1].start - word.end > SAME_BREATH:
                reader.hear(stretch, True)
                stretch = []
        for visit in follow.visits(reader.words(), lines):
            begins, ends = visit.begins, visit.ends
            own = [h for h in said if begins - 0.001 <= h.start < ends or h.start < begins < h.end - 0.001]
            if own:         # a number is one word, though only some of it was made out
                begins, ends = min(begins, own[0].start), max(ends, own[-1].end)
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
    if place is None or take.get("exact") or take.get("cut") or take.get("madeGood") or take.get("unfinished"):
        return None                     # put there by hand, words were cut from it on purpose, somebody said it is good, or it is all there is
    run, a, b = place
    go = last_whole(found, line, run, (a, b))
    if go is None or min(go.ends, b) <= max(go.begins, a):
        return None
    lost = [h.word for h in go.words if min(h.end, b) - max(h.start, a) < LOST * (h.end - h.start)]
    again = [g for g in found if g.line == line and g.run == run and g is not go and not g.whole and g.ends <= go.begins and g.begins >= a - 0.05]
    if not lost and not again:
        return None
    return {"kept": True, "lost": lost, "begun_again": len(again), "at": go.cut[0], "ends": go.cut[1], "run": run}


def said_in(take: dict[str, Any], words: dict[str, list[Heard]], where: dict[int, tuple[str, float, float]]) -> list[Heard]:
    """The words the edit plays of a take, in seconds into its run: those cut from it left out."""
    if take["id"] not in where:
        return []
    run, a, b = where[take["id"]]
    if take.get("cut"):
        gone, zero = set(take["cut"]), float(take["masterAt"]) + float(take.get("audioLead") or 0.0)
        return [Heard(str(w[0]), zero + w[1] / 1000, zero + w[2] / 1000, 1.0) for i, w in enumerate(take.get("words") or []) if i not in gone]
    return [h for h in words.get(run, []) if a <= (h.start + h.end) / 2 <= b]


def said_twice(line: Sentence, said: list[Heard]) -> list[dict[str, Any]]:
    """
    Words said again within a take, where the script has them once: [{words, at, until}], the first go at them, from where it begins
    until the second does. What lies between the two goes with the first: it is the reader stopping, and finding the place again.
    """
    said = bestwords.spoken(said, bestwords.words_of([line]))
    keys = [normalize_word(h.word) for h in said]
    script = [w for w, _slot in choose_words(line, keys)]

    def times(phrase: list[str]) -> int:
        return sum(all(same_word(a, b) for a, b in zip(script[i:], phrase, strict=False)) for i in range(len(script) - len(phrase) + 1))

    def again(i: int, j: int) -> tuple[int, int] | None:
        """The words from i on are said again from j on: (where the first go begins, where the second does)."""
        n = 0
        while i + n < j and j + n < len(keys) and keys[i + n] and same_word(keys[i + n], keys[j + n]):
            n += 1
        if not n or times(keys[i:i + n]) > 1:
            return None
        a, b, same = i, j, n
        while a > start and b - 1 >= i + n:         # back to where it began, over a word that was only heard in one of the two
            step = next(((x, y) for x, y in ((1, 1), (1, 2), (2, 1)) if a - x >= start and b - y >= i + n and same_word(keys[a - x], keys[b - y])), None)
            if step is None:
                break
            a, b, same = a - step[0], b - step[1], same + 1
        near = b - i - n <= (1 if same > 1 else 0) and (same > 1 or min(said[a].conf, said[b].conf) >= 0.5)
        return (a, b) if same >= TWICE or near or both(i, j) else None

    def both(i: int, j: int) -> bool:
        """Heard too badly to match word for word, two longer words the script has once are each in both goes, in the same order."""
        mine = [k for k in range(i, j) if len(keys[k]) >= 4 and times([keys[k]]) == 1]
        if not mine or mine[0] != i:
            return False
        at, found = j, 0
        for k in mine:
            there = next((m for m in range(at, len(keys)) if same_word(keys[k], keys[m])), None)
            if there is not None:
                at, found = there + 1, found + 1
        return found >= 2

    out: list[dict[str, Any]] = []
    i = start = 0
    while i < len(keys):
        found = next((x for j in range(len(keys) - 1, i, -1) if (x := again(i, j)) is not None), None)
        if found is None:
            i += 1
            continue
        a, b = found
        out.append({"words": " ".join(h.word for h in said[a:b]), "at": round(said[a].start, 2), "until": round(said[b].start, 2)})
        i = start = b
    return out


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
        if heard and all(isinstance(h, bestwords.Sure) for h in heard):
            record["online"] = "done"
        if (old or next((r for r in check.results if r["sentence"] == line.index and r is not record), {})).get("freestyle"):
            record["freestyle"] = True          # what was said is all the line there is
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

    def take_out(self, line: Sentence, take: dict[str, Any], stretches: list[tuple[float, float]]) -> list[str]:
        """
        Words left out of a take, between these seconds of its run. It is cut again from the run by the accurate words, so that each is
        cut where it was said; what was left out of it before stays out. Returns the words that went.
        """
        where = played(self.check)
        if take["id"] not in where:
            raise Wrong("There's no recording kept to cut that read from")
        run, a, b = where[take["id"]]
        if not self.words.get(run):
            raise Wrong("The words of the recording haven't been made out, so there's nothing to cut it by")
        kept = [(h.start, h.end) for h in said_in(take, self.words, where)] if take.get("cut") else None
        record = self.cut(line, run, a, b, by_hand=take.get("exact") == "set")
        zero, gone = record["masterAt"] + record["audioLead"], set()
        lost = []
        for i, (word, begins, ends) in enumerate(record["words"]):
            middle = zero + (begins + ends) / 2000
            if any(x <= middle < y for x, y in stretches):
                lost.append(str(word))
            elif kept is None or any(x <= middle <= y for x, y in kept):
                continue
            gone.add(i)
        if not lost:
            raise Wrong(f"No words were heard there. The read runs from {a:.2f} to {b:.2f} seconds")
        if len(gone) == len(record["words"]):
            raise Wrong("That is all of the line. Leave the line out of the edit instead (leave_out), or read it again")
        record["cut"] = record["cutByHand"] = sorted(gone)
        return lost

    def keep_lost(self) -> list[int]:
        """What was read and is in no take the edit uses is given one (rescue.py). Returns the lines."""
        there = {r["id"] for r in self.check.results}
        found = rescue.all_of(self.check, self.words)
        self.made += [r["id"] for r in found if r["id"] not in there]
        self.check.send_for_words(found)
        return [r["sentence"] for r in found]

    def leave_out(self, line: Sentence, out: bool) -> None:
        """A whole line out of the edit, or back in it. Its takes, the recording and the script stay as they are."""
        has = next((x for x in self.check.lines() if x["sentence"] == line.index), None)
        gone = has["out"] if has else any(x.index == line.index for x in self.check.unread_lines(passed=True))
        if gone == out:
            raise Wrong("That line is out of the edit already" if out else "That line hasn't been left out of the edit")
        self.check.set_out(line.index, out)

    def make_good(self, line: Sentence) -> None:
        """
        Somebody says a line is good as it was read, whatever the prompter made of it: a take that is flagged or was reworded since, a go
        taken for unfinished, or one nothing was kept of (in words it couldn't make out), which is cut from the run between its neighbours.
        """
        check = self.check
        entry = next((x for x in check.lines() if x["sentence"] == line.index), None)
        best = entry and entry["best"]
        if entry and not best:
            best = next((t for t in reversed(entry["takes"]) if t.get("audio") and not t.get("out")), None)
        if best is None:
            self.cut(line, *self._between(line))["madeGood"] = {"cut": True}
            return
        best["madeGood"] = {k: best.get(k) for k in ("falseStart", "redo", "text", "rating", "ratedAt")}
        best.pop("redo", None)
        best.update(falseStart=False, text=line.text, rating="good", ratedAt=round(check.now(), 3))

    def _between(self, line: Sentence) -> tuple[str, float, float]:
        """Where a line with no take must be: what was said between the line before it and the line after it."""
        check, where = self.check, played(self.check)
        placed = [(x["sentence"], *where[x["best"]["id"]]) for x in check.lines() if x["best"] and x["best"]["id"] in where]
        before = max((p for p in placed if p[0] < line.index), default=None)
        after = min((p for p in placed if p[0] > line.index), default=None)
        run = before[1] if before else after[1] if after else self.run()
        low, high = before[3] if before else 0.0, after[2] if after and after[1] == run and (not before or after[2] > before[3]) else math.inf
        said = [h for h in self.words.get(run, []) if h.start >= low - 0.05 and h.end <= high + 0.05]
        if not said:
            raise Wrong("Nothing was heard between the lines beside it. Read it again, or give the times it is at")
        wanted, own = len(line.slots), said[:1]
        for h in said[1:]:
            if h.start - own[-1].end > RESTED and len(own) >= 0.6 * wanted:
                break               # what comes after that is somebody talking
            own.append(h)
        return run, max(low, own[0].start - BEFORE), min(high, own[-1].end + AFTER)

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


def not_good(check: LineCheck, line: int) -> bool:
    """The line as it was before somebody said it is good (`make_good`). Was it?"""
    take = next((r for r in reversed(check.results) if r["sentence"] == line and r.get("madeGood")), None)
    if take is None:
        return False
    was = take.pop("madeGood")
    if was.get("cut"):
        check.results.remove(take)
    else:
        for key, value in was.items():
            if value is None:
                take.pop(key, None)
            else:
                take[key] = value
    check._save()
    return True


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
