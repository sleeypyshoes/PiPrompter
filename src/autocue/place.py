"""
Finds the reader's place in the script, live, however far ahead or back they went.

Every spoken word is either on script word j, or off the script while waiting at word j. The cheapest story
so far wins. Going off costs a little, staying off costs little per word, and coming back may land anywhere:
near and forward is cheap, the start of a line just read is cheap (it is being read again), far or back needs
more matching words first. Nothing is judged here: it only says where, or 'off the script'.

The words come from a recogniser that changes its mind: hear() takes everything it has heard of the stretch in
progress, each time, and only the words that changed are worked out again.
"""
from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

import numpy as np
from rapidfuzz import fuzz

SMALL = frozenset(["a", "an", "the", "of", "to", "in", "on", "and", "or", "but", "is", "it", "its", "that", "this", "for", "with", "as", "at", "by", "be", "been", "has", "have", "had", "are", "was", "were", "you", "i", "we", "they", "so", "now", "if", "from", "their", "there", "he", "she", "not", "do", "no", "what"])
OFF = 0.9           # a word off the script
MISS = 2.4          # a word that should be script word j and isn't
LEAVE = 2.0         # leaving the script
BACK = 1.0          # coming back to it
JUMP = 5.0          # going elsewhere in it without leaving
FAR = 0.3           # for each doubling of the distance
BACKWARD = 2.0      # going back rather than on
DISTANT = 1.5       # and further on than this many words:
DISTANT_FROM = 25
LINE_START = 2.0    # taken off a move that lands on the first word of a line
AGAIN = 1.5         # and off one that goes back to the start of a line just read
AGAIN_WITHIN = 45   # words
SKIP = 0.8          # each script word left out
TWICE = 1.5         # a word said twice, or split in two
ANY = 0.3           # any word at all, where the script is in another language (other_language.py): neither proof nor a miss
PAST_ANY = 0.5      # going on from anywhere in such a stretch to what comes after it
INTO_ANY = 20.0     # and landing in one from afar: never, as anything would match there
MORE_ANY = 0.6      # more words than are written there: no cheaper than being off the script, or it would hold on to any talk
BEFORE_ANY = 5      # the place shown goes into one only from so many words before it
KEEP = 24           # how many of the best places so far a far move may start from
NEVER = 1e6
TRAIL = 400         # words back that the way here is remembered

# The live place moves to somewhere else in the script only on this much better proof than staying near
NEAR = 14           # words on that are not "somewhere else"
PROOF, PROOF_FAR = 0.5, 0.2     # and for each doubling of the distance
SURE_WORDS = 4      # matching words needed there first
AWAY_WORDS = 4      # words in a row off the script before it is called an ad lib


def norm(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def same(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) <= 3:
        return False
    return fuzz.ratio(a, b) >= 80 or (min(len(a), len(b)) >= 5 and (a.startswith(b) or b.startswith(a)))


@dataclass
class Node:
    """One thing to be said: a word, or a number or sign with every way of reading it."""
    raw: int                        # its place among the words on the screen
    words: frozenset[str]
    line: int = 0                   # the line (sentence) it is in
    first: bool = False             # the first of its line
    long: bool = False              # takes several spoken words
    any: bool = False               # in another language: whatever is heard there may be it


@dataclass
class Said:
    """A word that was heard, and where the finder has it."""
    word: str
    start: float = 0.0
    end: float = 0.0
    node: int = -1
    on: bool = False                # on the script at all
    hit: bool = False               # and it is that word
    passed: bool = False            # not a word at all, but where the reader was taken to have got to


@dataclass
class Place:
    node: int                       # the script word last said (-1: none yet)
    on: bool                        # the last words were the script
    away: bool = False              # an ad lib or talk: several words in a row that are not the script
    moved: bool = False             # just went somewhere else in the script


@dataclass
class _Step:
    word: str
    on: np.ndarray
    off: np.ndarray
    from_on: np.ndarray             # where each came from: a node, or node + n when it was off the script
    from_off: np.ndarray            # True: was on the script the word before
    hit: np.ndarray
    start: float = 0.0
    end: float = 0.0
    shown: int = -1                 # the live place after this word
    parts: list[Any] = field(default_factory=list)
    passed: bool = False            # not a word: the reader was taken to have got here (pass_to)


def nodes_of(sentences: Iterable[Any], headers: bool = False, others: Collection[int] = ()) -> list[Node]:
    """
    The script as the finder wants it, from judge.split_sentences. Headings only if they are to be read out.
    others: the words on the screen that are in another language.
    """
    out: list[Node] = []
    for sentence in sentences:
        if sentence.header and not headers:
            continue
        first = True
        for slot in sentence.slots:
            if slot.optional:
                continue
            ways = [[n for n in (norm(w) for w in way) if n] for way in slot.alternatives]
            ways = [w for w in ways if w]
            if len(ways) == 1 and len(ways[0]) == 1 and re.search(r"\w[-–—/]\w", slot.text):
                ways = [[p] for p in (norm(p) for p in re.split(r"[-–—/]", slot.text)) if p]     # late-night: two words
                for p in ways:
                    out.append(Node(slot.raw_index, frozenset(p), sentence.index, first))
                    first = False
                continue
            if not ways:
                continue
            out.append(Node(slot.raw_index, frozenset(w for way in ways for w in way), sentence.index, first,
                            min(len(w) for w in ways) > 1))
            first = False
    for node in out:
        node.any = node.raw in others
    return out


class PlaceFinder:
    """
    Args:
        script: the words to be said, as Nodes, or as plain normalised words with `starts`, the first of each line
        at: the word about to be read
    """

    def __init__(self, script: Sequence[Node] | Sequence[str], starts: Sequence[int] = (), at: int = 0) -> None:
        if script and isinstance(script[0], str):
            begins, line, nodes = set(starts), -1, []
            for j, w in enumerate(script):
                line += j in begins
                nodes.append(Node(j, frozenset([str(w)]), max(0, line), j in begins))
            script = nodes
        self.nodes: list[Node] = list(script)       # type: ignore[arg-type]
        n = self.n = len(self.nodes)
        self.where: dict[str, list[int]] = {}
        for j, node in enumerate(self.nodes):
            for w in node.words:
                self.where.setdefault(w, []).append(j)
        self.hits: dict[str, np.ndarray] = {}
        light = [all(w in SMALL or len(w) <= 2 for w in node.words) for node in self.nodes]
        self.worth = np.array([0.55 if x else 1.0 for x in light], np.float32)
        self.first = np.array([node.first for node in self.nodes], bool)
        self.any = np.array([node.any for node in self.nodes], bool)
        self.long = np.array([node.long for node in self.nodes], bool)
        self.worth[self.any] = (1.0 - ANY) / 1.6
        # Each stretch in another language: its first word, and the one after its last
        edges = np.flatnonzero(np.diff(np.concatenate(([0], self.any.astype(np.int8), [0]))))
        self.others = [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2], strict=True)]
        # What the recogniser may put together or take apart: "data set" for "dataset", and the other way round
        self.joined: dict[str, tuple[str, str]] = {}
        for one, two in pairwise(self.nodes):
            if not one.long and not two.long and one.line == two.line:
                for a in one.words:
                    for b in two.words:
                        self.joined.setdefault(a + b, (a, b))
        self.index = np.arange(n)
        self.steps: list[_Step] = []
        self.settled = 0            # so many of the steps are words the recogniser will not change any more
        self.shown = -1
        self.jump_to(at)

    # ------------------------------------------------------------------ words

    def jump_to(self, at: int) -> None:
        """Someone put the reader here: waiting for word `at`. What was heard before no longer counts."""
        n = self.n
        self.on0, self.off0 = np.full(n, NEVER, np.float32), np.full(n, NEVER, np.float32)
        if n:
            # Off the script, waiting for `at`: from just before it, so that nothing has been read yet
            self.off0[max(0, min(n - 1, at - 1))] = 0.0
            if at <= 0:
                self.off0[0] = 0.0
        self.steps, self.settled = [], 0
        self.shown = self.base = min(n, max(0, at)) - 1

    def _hit(self, word: str) -> np.ndarray:
        h = self.hits.get(word)
        if h is None:
            h = self.any.copy()
            for s, js in self.where.items():
                if s and word and same(s, word):
                    h[js] = True
            self.hits[word] = h
        return h

    def _step(self, on: np.ndarray, off: np.ndarray, word: str) -> _Step:
        n, index = self.n, self.index
        hit = self._hit(word)
        best = np.full(n, NEVER, np.float32)
        came = np.zeros(n, np.int32)

        def offer(cost: np.ndarray, source: np.ndarray, at: slice | np.ndarray = slice(None)) -> None:
            better = cost < best[at]
            best[at] = np.where(better, cost, best[at])
            came[at] = np.where(better, source, came[at])

        for k in range(1, min(6, n)):                               # the next word, or up to four left out
            offer(on[:-k] + SKIP * (k - 1), index[:-k], slice(k, None))
        offer(on + np.where(self.any, MORE_ANY, np.where(self.long & hit, 0.1, TWICE)), index)
        for a, b in self.others:
            if b < n:
                j = a + int(on[a:b].argmin())
                offer(on[j:j + 1] + PAST_ANY, index[j:j + 1], slice(b, b + 1))
        for src, is_off in ((on, False), (off, True)):
            js = np.argpartition(src, KEEP)[:KEEP] if n > KEEP else index
            js = js[src[js] < NEVER / 2]
            if not len(js):
                continue
            d = index[None, :] - js[:, None]
            far = FAR * np.log2(1 + np.abs(d - 1)) + np.where(d <= 0, BACKWARD, 0)
            far += np.where(d > DISTANT_FROM, DISTANT, 0)
            begins = self.first[None, :]
            again = begins & (d <= 0) & (d > -AGAIN_WITHIN)
            if is_off:
                cost = BACK + far - np.where(begins, 0.35 * LINE_START, 0) - np.where(again, AGAIN, 0)
                cost = np.where((d == 0) | (d == 1), BACK, np.maximum(cost, BACK))
            else:
                cost = JUMP + far - np.where(begins, LINE_START, 0) - np.where(again, AGAIN, 0)
            total = src[js][:, None] + cost + np.where(self.any[None, :] & ((d < 0) | (d > 5)), INTO_ANY, 0)
            which = total.argmin(0)
            offer(total[which, index].astype(np.float32), js[which] + (n if is_off else 0))
        new_on = (best + np.where(hit, 1.0 - 1.6 * self.worth, MISS)).astype(np.float32)
        leaving = on + LEAVE < off
        new_off = (np.where(leaving, on + LEAVE, off) + OFF).astype(np.float32)
        low = min(new_on.min(), new_off.min())
        return _Step(word, new_on - low, new_off - low, came, leaving, hit)

    def hear(self, words: Sequence[tuple[str, float, float]] | Sequence[str], final: bool = False) -> Place:
        """
        Everything heard since the last final result (words, or words with their start and end). `final`: the
        recogniser is done with these, and what comes next is new.
        """
        heard = [(w, 0.0, 0.0) if isinstance(w, str) else w for w in words]
        clean = [(k, a, b) for k, a, b in ((norm(w), a, b) for w, a, b in heard) if k]
        clean = self._mended(clean)
        if not self.n:
            return Place(-1, False)
        i, before = self.settled, self.shown
        for k, (word, a, b) in enumerate(clean):                    # what it still says is kept
            if self.settled + k >= len(self.steps) or self.steps[self.settled + k].word != word:
                break
            self.steps[i].start, self.steps[i].end = a, b
            i += 1
        del self.steps[i:]
        for word, a, b in clean[i - self.settled:]:
            on, off = (self.steps[-1].on, self.steps[-1].off) if self.steps else (self.on0, self.off0)
            step = self._step(on, off, word)
            step.start, step.end = a, b
            step.shown = self._shown(step, self.steps[-1].shown if self.steps else self.base)
            self.steps.append(step)
        if final:
            self.settled = len(self.steps)
            if len(self.steps) > 2 * TRAIL:
                gone = self.steps[:-TRAIL]
                self.on0, self.off0, self.base = gone[-1].on, gone[-1].off, gone[-1].shown
                self.steps, self.settled = self.steps[-TRAIL:], TRAIL
        if not self.steps:
            return Place(self.shown, False)
        self.shown = self.steps[-1].shown
        away = self._away()
        d = self.shown - before
        if away and -NEAR <= d < 0:
            self.shown, d = before, 0       # the recogniser thought again, during talk: that never takes the script back
        return Place(self.shown, away == 0, away >= AWAY_WORDS, d > NEAR or d < 0)

    def _mended(self, heard: list[tuple[str, float, float]]) -> list[tuple[str, float, float]]:
        """Words that the script writes as one put together, and one that it writes as two taken apart."""
        out: list[tuple[str, float, float]] = []
        for word, a, b in heard:
            if out and out[-1][0] + word in self.where and (out[-1][0], word) != self.joined.get(out[-1][0] + word):
                out[-1] = (out[-1][0] + word, out[-1][1], b)
            elif word in self.joined and word not in self.where:
                one, two = self.joined[word]
                middle = a + (b - a) * len(one) / len(word)
                out += [(one, a, middle), (two, middle, b)]
            else:
                out.append((word, a, b))
        return out

    def pass_to(self, node: int, at: float) -> Place:
        """
        The reader has said what there is up to `node`, though it wasn't made out. Only between stretches of speech (nothing
        heard is still being thought about), so that nothing takes it back.
        """
        last = self.steps[-1]
        n = self.n
        on, off = np.full(n, NEVER, np.float32), np.full(n, NEVER, np.float32)
        on[node] = 0.0
        is_on = bool(last.on.min() <= last.off.min())
        came = np.full(n, int((last.on if is_on else last.off).argmin()) + (0 if is_on else n), np.int32)
        self.steps.append(_Step("", on, off, came, np.zeros(n, bool), np.ones(n, bool), at, at, node, passed=True))
        self.settled = len(self.steps)
        self.shown = node
        return Place(node, True)

    def _shown(self, step: _Step, held: int) -> int:
        """The place to show: near the one shown before, unless there is good proof that the reader is elsewhere."""
        on, off = step.on, step.off
        j = int(on.argmin()) if on.min() <= off.min() else int(off.argmin())
        d = j - held
        if self.any[j] and held < next(a for a, b in self.others if a <= j < b) - BEFORE_ANY:
            return held         # talk, and anything matches there
        if 0 <= d <= NEAR:
            return j
        a, b = max(0, held), min(self.n, held + NEAR + 1)
        stay = min(on[a:b].min(), off[a:b].min()) if b > a else 0.0
        if stay < PROOF + PROOF_FAR * np.log2(1 + abs(d)) or self._run(step, j) < (SURE_WORDS if d > 0 or not self.first[j] else 2):
            return held
        return j

    def _run(self, step: _Step, j: int) -> int:
        """How many of the last words match the script where they are now, without a move elsewhere between them."""
        found, at, is_on = 0, j, step.on.min() <= step.off.min()
        for s in [step, *reversed(self.steps[-12:])]:
            if not is_on:
                break
            found += bool(s.hit[at]) and not self.any[at]
            came = int(s.from_on[at])
            is_on = came < self.n
            came %= self.n
            if not 0 <= at - came <= 5:
                break
            at = came
        return found

    def _away(self) -> int:
        """How many words in a row, up to the last, are off the script."""
        last, count = self.steps[-1], 0
        if last.on.min() <= last.off.min():
            return 0
        j = int(last.off.argmin())
        for s in reversed(self.steps):
            count += 1
            if s.from_off[j]:
                break
        return count

    def path(self) -> list[Said]:
        """Every word still remembered, each in its best place now that the words after it are known."""
        if not self.steps:
            return []
        last = self.steps[-1]
        is_on = bool(last.on.min() <= last.off.min())
        j = int((last.on if is_on else last.off).argmin())
        out: list[Said] = []
        for s in reversed(self.steps):
            out.append(Said(s.word, s.start, s.end, j, is_on, is_on and bool(s.hit[j]), s.passed))
            if is_on:
                came = int(s.from_on[j])
                is_on, j = came < self.n, came % self.n
            else:
                is_on = bool(s.from_off[j])
        out.reverse()
        return out

    # ------------------------------------------------- word by word, for the trial's tools and tests

    def feed(self, words: list[str]) -> tuple[int, bool]:
        """Returns (script word, on the script?)."""
        place = self.hear(words, final=True)
        return max(0, place.node), place.on
