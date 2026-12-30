"""
Speech that was read and would be lost. A presenter who tells the script in
their own words is taken for one who never finished a line, so every go at it
was a false start, and nothing of it was in the edit or the subtitles.

Once a run has ended (`after_run`), and when an old recording is corrected to
fit the words heard (`all_of`):

- a line with no take that can be used is given its best go, as a take;
- what was said where a line that has no take at all should have been, between
  the lines either side of it, is that line's take;
- the end of a sentence said on the way into the next line, and cut from that
  one's take for not being its own, is put back (`runs_on`).

Such a take is marked `unfinished` and flagged to be read again: it is there
unless something better is read. Talk with no line missing round it is left
out as before: nothing tells it from talk that was never meant to be heard.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_left
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import pairwise
from statistics import median
from typing import TYPE_CHECKING, Any

import numpy as np

from . import bestwords
from .judge import Heard, Sentence, choose_words, same_word
from .script_parser import normalize_word
from .wavs import read_wav

if TYPE_CHECKING:
    from .linecheck import LineCheck

ENOUGH, ENOUGH_WORDS = 0.3, 3       # so much of a line made out, and so many of its words: a go at it, not a word or two in passing
TALK = 4                            # fewer words than this between two takes are nobody's line
MOST_TALK = 80                      # nor more: that is a conversation
MISSING = 3                         # and more lines than this missing there were skipped, not told another way
BEFORE, AFTER = 0.2, 0.3            # seconds of room either side, where the words beside leave it
GOES_ON = 1.5                       # seconds: speech after the last go of a run, with no longer pause, is the rest of it
MOST_ON = 30.0                      # for at most so long
STEP = 25                           # loudness readings a second, for that
DRIFT = 0.8                         # seconds the words noted live can be out, against the recording
NEAR = 15                           # by so many of the words near them it is told how much
STRAIGHT_ON = 1.0                   # seconds: words this close after a line's last can be the same sentence
HEAD = 8                            # and at most so many of them
FRAYED = 3                          # words cut from the end of the line before: it was only tidied, not left off


@dataclass
class _Place:
    """Where a take's words are in a run, in seconds into it."""
    begins: float
    ends: float
    take: dict[str, Any]


def heard(check: LineCheck) -> dict[str, list[Heard]]:
    """The words noted while each run was read, whichever line they were for (run_log.jsonl), in seconds into the run."""
    out: dict[str, list[Heard]] = {}
    if check.audio_dir is None:
        return out
    try:
        lines = (check.audio_dir / "run_log.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    runs = [(str(m["file"]), float(m["started"]), float(m.get("seconds") or 0)) for m in check.masters if m.get("started") is not None]
    for line in lines:
        try:
            entry = json.loads(line)
            at, words = float(entry["at"]), [(str(w), float(a), float(b)) for w, a, b in entry.get("heard") or []]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue                    # a line the power cut short
        for run, started, seconds in runs:
            if 0 <= at - started <= seconds:
                out.setdefault(run, []).extend(Heard(w, at - started + a, at - started + b) for w, a, b in words)
    for run, said in out.items():
        said.sort(key=lambda h: h.start)
        _in_time(said, _accurate(check, run))
    return out


def _accurate(check: LineCheck, run: str) -> list[Heard]:
    """The accurate words of the takes cut from a run while it was read: timed by its sound."""
    return [w for _a, _b, words in bestwords.stretches(check).get(run, []) for w in words]


def _in_time(said: list[Heard], sure: list[Heard]) -> None:
    """
    The words noted live are timed by what the recogniser was given, and it can have missed some of the sound (a busy machine): they
    are moved to where the accurate words near them were.
    """
    a, b = [normalize_word(h.word) for h in said], [normalize_word(h.word) for h in sure]
    off = [(said[i + k].start, sure[j + k].start - said[i + k].start)
           for i, j, n in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks() if n >= 3 for k in range(n)]
    off = [x for x in off if abs(x[1]) <= DRIFT]
    if len(off) < NEAR:
        return
    begins = [x[0] for x in off]
    for h in said:
        at = min(max(0, bisect_left(begins, h.start) - NEAR // 2), len(off) - NEAR)
        by = median(x[1] for x in off[at:at + NEAR])
        h.start, h.end = max(0.0, h.start + by), max(0.0, h.end + by)


def made_out(line: Sentence, said: list[str]) -> int:
    """How many of a line's words are among those said, in its order."""
    keys = [k for k in map(normalize_word, said) if k]
    before = [0] * (len(keys) + 1)
    for word, _slot in choose_words(line, keys):
        now = [0]
        for j, key in enumerate(keys):
            now.append(before[j] + 1 if same_word(word, key) else max(before[j + 1], now[j]))
        before = now
    return before[-1]


def _score(line: Sentence, take: dict[str, Any]) -> int:
    """How much of its line a go has: 0 when it is too little to be one."""
    found, of = made_out(line, [str(w[0]) for w in take.get("words") or []]), max(1, len(line.slots))
    return found if found >= min(ENOUGH_WORDS, of) and found >= ENOUGH * of else 0


def _settled(takes: list[dict[str, Any]]) -> bool:
    """Has a person said what is to become of this line? Then it is left as it is."""
    return any(t.get("out") or t.get("rating") or t.get("madeGood") or t.get("freestyle") for t in takes)


def _run_of(check: LineCheck, take: dict[str, Any]) -> tuple[str, float] | None:
    """The run a take was said in, and where its in-point is in it. A false start has no sound of its own to say so: its time of day does."""
    if take.get("master") and take.get("masterAt") is not None:
        return str(take["master"]), float(take["masterAt"]) + float(take.get("audioLead") or 0.0)
    began = float(take.get("at") or 0.0) - float(take.get("duration") or 0.0)
    for m in check.masters:
        if m.get("started") is not None and -0.5 <= began - float(m["started"]) <= float(m.get("seconds") or 0):
            return str(m["file"]), max(0.0, began - float(m["started"]))
    return None


def _places(check: LineCheck, run: str) -> list[_Place]:
    """Every take and false start of a run, in the order they were said."""
    out = []
    for take in check.results:
        where, words = _run_of(check, take), [*(take.get("earlier") or []), *(take.get("words") or [])]
        if where is not None and where[0] == run and words:
            begins = where[1] + words[0][1] / 1000
            if take.get("cutGoes") and not take.get("earlier"):
                begins = min(begins, float(take.get("masterAt") or begins))     # its first go was dropped, and its words with it
            out.append(_Place(begins, where[1] + words[-1][2] / 1000, take))
    return sorted(out, key=lambda p: p.begins)


def _in_the_edit(check: LineCheck, run: str) -> list[tuple[float, float]]:
    """From when until when each word of a run is that the edit has already."""
    out = []
    for line in check.lines():
        take = line["best"]
        if take is None or line["retired"] or take.get("master") != run or take.get("masterAt") is None:
            continue
        zero, gone = float(take["masterAt"]) + float(take.get("audioLead") or 0.0), set(take.get("cut") or [])
        out += [(zero + w[1] / 1000, zero + w[2] / 1000) for i, w in enumerate(take.get("words") or []) if i not in gone]
    return sorted(out)


def _goes_on(check: LineCheck, run: str, ends: float) -> float:
    """
    Until when the reader went on after the last go of a run: they were
    stopped before the prompter had made it out. By loudness, up to the
    first long pause.
    """
    try:
        rate, sound = read_wav(check.out_dir / run, max(0.0, ends - 3.0), MOST_ON + 3.0)
    except (OSError, ValueError):
        return ends
    step = max(1, rate // STEP)
    sound = sound[:len(sound) // step * step].reshape(-1, step)
    if not len(sound):
        return ends
    level = np.sqrt(np.mean(np.square(sound, dtype=np.float64), axis=1))
    first = round(min(ends, 3.0) * STEP)
    speech = float(np.percentile(level[:first], 90)) if first else 0.0
    if speech <= 1e-4:
        return ends
    last = first
    for i in range(first, len(level)):
        if level[i] > 0.3 * speech:
            last = i + 1
        elif i - last > GOES_ON * STEP:
            break
    return max(ends, ends + (last - first) / STEP)


def _give_sound(check: LineCheck, take: dict[str, Any], run: str, words: list[Heard], begins: float, ends: float, low: float, high: float) -> bool:
    """A take cut from its run: these words (in seconds into it), between these moments, with a little room if what is beside it leaves any."""
    a, b = max(0.0, begins - BEFORE, min(begins, low)), min(ends + AFTER, max(ends, high))
    try:
        rate, sound = read_wav(check.out_dir / run, a, b - a)
    except (OSError, ValueError) as e:
        print(f"[TAKE] couldn't read a run's sound: {e}")
        return False
    check._keep_audio(take, (np.clip(sound, -1.0, 1.0) * 32767).astype("<i2").tobytes(), rate, begins - a)
    if not take.get("audio"):
        return False
    take.update(master=run, masterAt=round(a, 4), duration=round(ends - begins, 3), heard=" ".join(h.word for h in words),
                words=[[h.word, round((h.start - begins) * 1000), round((h.end - begins) * 1000)] for h in words])
    take["online"] = "done" if all(isinstance(h, bestwords.Sure) for h in words) else ""
    started = next((m.get("started") for m in check.masters if m.get("file") == run), None)
    if started is not None:
        check.set_times(take, float(started) + begins, float(started) + ends)
    return True


def _best_goes(check: LineCheck, words: dict[str, list[Heard]], goes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lines with nothing to use, each given the best of these goes at it."""
    done = []
    has = {line["sentence"]: line for line in check.lines()}
    for index in sorted({t["sentence"] for t in goes if t.get("falseStart")}):
        entry = has.get(index)
        if entry is None or entry["retired"] or not 0 <= index < len(check.sentences) or _settled(entry["takes"]):
            continue
        line, best = check.sentences[index], entry["best"]
        if best is not None and not best.get("unfinished"):
            continue
        found = [(_score(line, t), n, t) for n, t in enumerate(goes) if t["sentence"] == index and t.get("falseStart")]
        score, _n, take = max(found, key=lambda f: f[:2])
        if not score or (best is not None and score < _score(line, best)):
            continue
        where = _run_of(check, take)
        if where is not None and (check.out_dir / where[0]).is_file():
            run, zero = where
            own = [Heard(str(w), zero + a / 1000, zero + b / 1000) for w, a, b in take["words"]]
            has_it, middle = _in_the_edit(check, run), (own[0].start + own[-1].end) / 2
            low = max((b for a, b in has_it if a + b < 2 * middle), default=0.0)
            high = min((a for a, b in has_it if a + b >= 2 * middle), default=float("inf"))
            # What the run's own words say of the same stretch is as good or better: all of it was heard again, or accurately
            said = [h for h in words.get(run, []) if h.end > own[0].start - DRIFT and h.start < own[-1].end + DRIFT]
            # Never a word that is heard in the edit already
            said = [h for h in (said if len(said) >= len(own) / 2 else own) if low <= (h.start + h.end) / 2 <= high]
            if not said:
                continue
            begins, ends = said[0].start, said[-1].end
            last = not any(p.begins > own[0].start for p in _places(check, run) if p.take is not take)
            if last:
                for h in words.get(run, []):
                    if h.start >= ends - 0.05 and h.start - ends <= GOES_ON and h.end - own[-1].end <= MOST_ON:
                        said.append(h)
                        ends = h.end
                ends = _goes_on(check, run, ends)
            _give_sound(check, take, run, said, begins, ends, low, high)
        take.update(falseStart=False, unfinished=True, redo=True)
        done.append(take)
    return done


def _told_freely(check: LineCheck, words: dict[str, list[Heard]], runs: list[str]) -> list[dict[str, Any]]:
    """What was said between two lines where the ones between them in the script have no take: it is theirs, in other words."""
    done = []
    has = {r["sentence"] for r in check.results}
    unread = {s.index for s in check.unread_lines()}
    for run in runs:
        said = words.get(run) or []
        if not said or not (check.out_dir / run).is_file():
            continue
        places = [p for p in _places(check, run) if p.take["sentence"] >= 0]
        upto = 0.0
        for before, after in pairwise(places):
            upto = max(upto, before.ends)
            between = [s for s in check.sentences[before.take["sentence"] + 1:max(0, after.take["sentence"])] if not s.header and s.slots]
            if not between or len(between) > MISSING or any(s.index in has or s.index not in unread for s in between):
                continue
            its = [h for h in said if h.start >= upto - 0.05 and h.end <= after.begins + 0.05]
            if not TALK <= len(its) <= MOST_TALK:
                continue
            started = float(next((m.get("started") for m in check.masters if m.get("file") == run), None) or 0.0)
            take = check.made_by_hand(between[0], started + its[0].start, started + its[-1].end, [])
            take.pop("byHand")
            if not _give_sound(check, take, run, its, its[0].start, its[-1].end, upto, after.begins):
                check.results.remove(take)
                continue
            take.update(unfinished=True, redo=True)
            has.add(between[0].index)
            done.append(take)
    return done


def _closes(word: str) -> bool:
    return bool(re.search(r"[.?!][\"'”’)]*$", word))


def _letters(words: list[str]) -> str:
    return re.sub(r"[\W_]+", "", "".join(words)).lower()


def runs_on(before: dict[str, Any] | None, take: dict[str, Any], cut: list[int]) -> list[int]:
    """
    Which of the words to be cut from the head of a take are the end of the
    sentence before it, and stay. They were said straight on from the take
    before, whose sound was cut a word or two too soon. Its accurate words
    then stop part way, or have a full stop where the sound ended, and these
    go on in the middle of a sentence, up to its end. Words begun and broken
    off, and any the take before or this one says anyway, are let go.
    """
    if before is None or not before.get("words") or not take.get("words") or not take.get("master") or before.get("master") != take["master"]:
        return []
    gone, theirs = set(cut), set(before.get("cut") or [])
    words, was = take["words"], before["words"]
    kept = [i for i in range(len(was)) if i not in theirs]
    if not kept or len(was) - 1 - kept[-1] > FRAYED:
        return []
    said = [str(was[i][0]) for i in kept]
    n = next((i for i in range(len(words)) if i not in gone), len(words))
    upto = next((i + 1 for i in range(n) if _closes(str(words[i][0]))), 0)
    head = [str(w[0]) for w in words[:upto or n]]
    if not head or len(head) > HEAD or any(w.endswith("-") for w in head):
        return []
    zero, theirs_zero = (float(t["masterAt"]) + float(t.get("audioLead") or 0.0) for t in (take, before))
    if zero + words[0][1] / 1000 - (theirs_zero + was[-1][2] / 1000) > STRAIGHT_ON:
        return []
    if _closes(said[-1]) and not (upto and (head[0][:1].islower() or _letters(head[:1]).upper() == re.sub(r"[\W_]+", "", head[0]) != "" and len(head[0]) > 2)):
        return []
    after = [str(w[0]) for i, w in enumerate(words) if i not in gone and i >= len(head)][:len(head) + 3]
    if not upto and _letters(head) in _letters(after):
        return []
    # A word the cut went through is in both
    ends = theirs_zero + was[kept[-1]][2] / 1000
    twice = next((k for k in range(min(len(head), len(said)), 0, -1) if _letters(head[:k]) == _letters(said[-k:])), 0)
    return [i for i in range(twice, len(head)) if zero + (words[i][1] + words[i][2]) / 2000 > ends]


def _endings(check: LineCheck) -> list[dict[str, Any]]:
    """The takes Claude tidied that lost the end of the line before them: those words are put back."""
    done, before = [], None
    for line in check.lines():
        take = line["best"]
        if take is None or line["retired"]:
            continue
        if take.get("tidied") and take.get("cut"):
            back = set(runs_on(before, take, take["cut"]))
            if back:
                for key in ("cut", "cutByHand"):
                    if isinstance(take.get(key), list):
                        take[key] = [i for i in take[key] if i not in back]
                done.append(take)
        before = take
    return done


def after_run(check: LineCheck, since: int, runs: list[str]) -> list[dict[str, Any]]:
    """A read has ended: what would be lost of it. `since`: the id its takes began at; `runs`: its recordings. Returns the takes made or changed."""
    if check.stale or check.steady:
        return []
    words = heard(check) if runs else {}
    return (_best_goes(check, words, [r for r in check.results if r["id"] >= since])
            + _told_freely(check, words, runs))


def all_of(check: LineCheck, words: dict[str, list[Heard]]) -> list[dict[str, Any]]:
    """The same for a whole recording, by the words made out in it since (assist.py, "fit")."""
    if check.stale:
        return []
    return (_best_goes(check, words, list(check.results)) + _told_freely(check, words, [str(m["file"]) for m in check.masters])
            + _endings(check))
