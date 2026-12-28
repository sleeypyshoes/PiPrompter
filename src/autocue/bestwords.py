"""
The best words there are for a recording. The prompter makes a recording's
words out by itself (assist.py, `heard.json`), and makes mistakes. Where a
read or a freestyle has its accurate transcript, those are the words that were
said: they are laid over the prompter's own, which only fill what they leave.
Nothing kept is changed by it, so it can be done again whenever they are read.

The accurate words are written as they are read, "24%" and "2027". `spoken`
says them as the script's own words are said, to set the two beside each other.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .judge import Heard, Sentence, same_word
from .script_parser import get_all_expansions, normalize_word, strip_surrounding_punctuation

if TYPE_CHECKING:
    from .linecheck import LineCheck

SPLIT = 0.05        # seconds a word has to stick out of a take's sound on both sides of its edge to have been split by it
LONGEST = 3.0       # and no word lasts longer: how far back to look for one

Stretch = tuple[float, float, list[Heard]]


@dataclass
class _Bit:
    """A stretch as it is being fitted between those beside it."""
    a: float
    b: float
    words: list[Heard]


class Sure(Heard):
    """A word of the accurate transcript."""


def stretches(check: LineCheck) -> dict[str, list[Stretch]]:
    """Where in each run there is an accurate transcript, and its words, in seconds into the run."""
    out: dict[str, list[Stretch]] = {}
    free: dict[str, list[Stretch]] = {}
    for take in check.results:
        if take.get("online") != "done" or take.get("byHand") or not take.get("master") or take.get("masterAt") is None or not take.get("audioLength"):
            continue
        at = float(take["masterAt"])
        zero, ends = at + float(take.get("audioLead") or 0.0), at + float(take["audioLength"])
        earlier = take.get("earlier") or []
        words: list[Heard] = [Sure(str(w), zero + a / 1000, zero + b / 1000, 1.0) for w, a, b in [*earlier, *(take.get("words") or [])]]
        begins = zero if take.get("cutGoes") and not earlier else at        # its first go was dropped, and its words with it
        (free if take.get("freestyle") else out).setdefault(str(take["master"]), []).append((begins, ends, words))
    for run, found in free.items():     # a freestyle is made out whole: where it has no words, none were said
        out.setdefault(run, []).append((min(f[0] for f in found), max(f[1] for f in found), sorted((w for f in found for w in f[2]), key=lambda w: w.start)))
    return out


def lay_over(rough: list[Heard], sure: list[Stretch]) -> list[Heard]:
    """
    One list of words from both. A word the edge of a take's sound went through is the prompter's, which heard all of it.
    Where the two have the same word, it lasts as long as either says, so that nothing cut by it loses its sound.
    """
    rough = sorted(rough, key=lambda h: h.start)
    begins = [h.start for h in rough]

    def split_at(edge: float) -> Heard | None:
        for h in reversed(rough[bisect_left(begins, edge - LONGEST):bisect_left(begins, edge)]):
            if h.start < edge - SPLIT and h.end > edge + SPLIT:
                return h
        return None

    edges = sorted((_Bit(a, b, words) for a, b, words in sure if b > a), key=lambda x: x.a)
    for i, stretch in enumerate(edges):
        before = edges[i - 1] if i else None
        if before is not None and before.b > stretch.a:       # both heard this bit: each is best away from its own edge
            before.b = stretch.a = (before.b + stretch.a) / 2
        elif (word := split_at(stretch.a)) is not None:
            stretch.a = word.end
    for stretch, after in zip(edges, [*edges[1:], None], strict=False):
        if (after is None or after.a > stretch.b) and (word := split_at(stretch.b)) is not None:
            stretch.b = max(stretch.a, word.start)
    out: list[Heard] = []
    at = 0
    for a, b, words in ((x.a, x.b, x.words) for x in edges):
        while at < len(rough) and (rough[at].start + rough[at].end) / 2 < a:
            out.append(rough[at])
            at += 1
        while at < len(rough) and (rough[at].start + rough[at].end) / 2 <= b:
            at += 1
        out += [Sure(w.word, w.start, w.end, 1.0) for w in words if a <= (w.start + w.end) / 2 <= b]
    out += rough[at:]
    for i, word in enumerate(out):
        if not isinstance(word, Sure):
            continue
        low = out[i - 1].end if i else 0.0
        high = out[i + 1].start if i + 1 < len(out) else float("inf")
        key = normalize_word(word.word)
        for h in rough[bisect_left(begins, word.start - LONGEST):bisect_left(begins, word.end)]:
            if min(h.end, word.end) - max(h.start, word.start) > 0.5 * min(h.end - h.start, word.end - word.start) and same_word(key, normalize_word(h.word)):
                word.start, word.end = min(word.start, max(low, h.start)), max(word.end, min(high, h.end))
    return out


def best(check: LineCheck, words: dict[str, list[Heard]]) -> dict[str, list[Heard]]:
    """The words of each run, the accurate ones wherever there are any."""
    sure = stretches(check)
    return {run: lay_over(said, sure[run]) if run in sure else said for run, said in words.items()}


def mend(check: LineCheck) -> int:
    """
    A take cut again from its run used to go back to the prompter's own words. Those that can have their accurate ones are given
    them. One that had words cut from it is left: its cuts go by the words it has. Returns how many were put right.
    """
    sure, done = stretches(check), 0
    for take in check.results:
        if (not take.get("byHand") or take.get("online") or take.get("cut") or take.get("cutByHand") or not take.get("words")
                or take.get("master") not in sure or take.get("masterAt") is None):
            continue
        at = float(take["masterAt"])
        zero, ends = at + float(take.get("audioLead") or 0.0), at + float(take.get("audioLength") or 0.0)
        its: list[Heard] = [Heard(str(w), zero + a / 1000, zero + b / 1000) for w, a, b in take["words"]]
        words = [h for h in lay_over(its, sure[take["master"]]) if at <= (h.start + h.end) / 2 <= ends]
        if not words or not all(isinstance(h, Sure) for h in words):
            continue
        take.update(heardRough=take.get("heard") or "", heard=" ".join(h.word for h in words), online="done",
                    words=[[h.word, round((h.start - zero) * 1000), round((h.end - zero) * 1000)] for h in words])
        done += 1
    return done


def words_of(sentences: list[Sentence]) -> set[str]:
    """Every word these lines may be read out with."""
    return {w for s in sentences for slot in s.slots for alternative in slot.alternatives for w in alternative}


def _likeliest(ways: Sequence[Sequence[str]], known: set[str]) -> Sequence[str]:
    return max(ways, key=lambda way: sum(w in known for w in way) / max(1, len(way)))


def spoken(said: list[Heard], known: set[str]) -> list[Heard]:
    """
    Words as they are said, one by one: "24%" is twenty four percent. A number that can be said several ways is said the way that has
    most of the `known` words, the script's. A word the script writes just so, and one there is nothing to be done with, stays.
    """
    out: list[Heard] = []
    for h in said:
        key = normalize_word(h.word)
        if not key and not get_all_expansions(h.word):
            continue
        if key in known or not re.search(r"[\d&%$£€+=@/-]", h.word):
            out.append(h)
            continue
        whole = strip_surrounding_punctuation(h.word)
        parts = [whole] if get_all_expansions(whole) else [p for p in re.split(r"[-/:\u2013\u2014]", whole) if normalize_word(p)]
        plain: list[str] = []
        for part in parts:
            ways = get_all_expansions(part) or [[part]]
            plain += _likeliest(ways, known)
        if len(parts) > 1 and not any(c.isdigit() for c in whole) and not any(normalize_word(w) in known for w in plain):
            plain = []
        if not plain:
            out.append(h)
            continue
        step = (h.end - h.start) / len(plain)
        out += [type(h)(w, h.start + i * step, h.start + (i + 1) * step, h.conf) for i, w in enumerate(plain)]
    return out
