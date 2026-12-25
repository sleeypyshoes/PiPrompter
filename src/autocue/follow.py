"""
Follows a read live: what the open recogniser hears goes to the place finder
(place.py), and out come the place to show and, for the log, every word with
the line it was said on.

The words arrive on the listener's own thread; everything else is asked from
the main loop. A pause, a jump or an edit of the script never loses what was
heard before it: that is kept, with the lines as they were then.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from itertools import pairwise
from typing import Any

from .judge import Heard, Sentence, normalize_word, split_sentences
from .place import PlaceFinder, nodes_of

HELD_SLACK = 0.15       # seconds: a word that began this little before a jump or resume is not from before it
KEEP_WORDS = 6000       # words kept for the log (about 40 minutes)
STRAY_HITS = 3          # fewer matching words than this, and less than STRAY of the line, is a chance match
STRAY = 0.34
READ = 0.5              # this much of a line heard: it was read
WHOLE = 0.9             # and this much: it was finished, though it was then read again
QUICK = 0.15            # seconds a word: nobody reads faster than this
THROUGH = 0.2           # less will do when it was said from its first words to its last, and only badly heard
MISHEARD = 0.6          # or its words as a whole sound this much like it
REST_LIKE = 0.5         # and the part of a line that was not made out, this much like what the script has there
AFRESH = 2              # going back to within so many words of a line's start begins it afresh
AFRESH_FROM = 3         # when it was at least this many words in
ASIDE_WORDS, ASIDE_GAP = 30, 1.5    # an ad lib that runs on into a line, at most so long, is kept with its take
SETTLED = 0.9           # seconds after a line ends before it is logged


@dataclass
class Place:
    """What the screens are told."""
    raw: int                # the next word to read, among the words on the screen
    on: bool                # the reader is on the script
    away: bool              # talking, but not from the script
    moved: bool             # went somewhere else in the script
    at: float               # when it was heard


@dataclass
class Word(Heard):
    line: int = -1          # the line it is on (or was waiting at)
    k: int = 0              # which word of the line
    of: int = 1             # of so many
    on: bool = False
    hit: bool = False
    text: str = ""          # the line, as it was then
    cut: bool = False       # the last word before a jump, a pause or an edit
    final: bool = False     # the recogniser will not change it


@dataclass
class Visit:
    """A stretch of reading on one line."""
    line: int
    text: str
    words: list[Word] = field(default_factory=list)
    said: list[Word] = field(default_factory=list)      # with what was said around it that belongs to it
    again: bool = False     # the line was begun afresh after this
    closed: bool = False    # the reader has gone on
    surely: bool = False    # and the recogniser will not take that back
    guessed: bool = False   # read between two others, and badly heard

    @property
    def hits(self) -> int:
        return len({w.k for w in self.words if w.hit})

    @property
    def share(self) -> float:
        return self.hits / max(1, self.words[0].of) if self.words else 0.0

    @property
    def read(self) -> bool:
        """The line was read out, as far as can be heard live."""
        if self.guessed or self.share >= READ:
            return True
        a, b = self.words[0], self.words[-1]
        near = max(1, a.of // 6)        # its first and last words may be among those not made out
        return (self.share >= THROUGH and self.hits >= 2 and a.k <= near and b.k >= b.of - 1 - near
                and b.end - a.start >= QUICK * a.of)

    @property
    def start(self) -> float:
        return self.words[0].start

    @property
    def end(self) -> float:
        return self.words[-1].end


class Follower:
    def __init__(self, parsed: Any, headers: bool = True, at: int = 0, clock: Callable[[], float] = time.monotonic,
                 before: Follower | None = None) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self.sentences: list[Sentence] = split_sentences(parsed, False)
        self.nodes = nodes_of(self.sentences, headers)
        self.last_raw = self.sentences[-1].last_raw if self.sentences else 0
        self._offset: list[tuple[int, int]] = []        # node: (which word of its line, of how many)
        count: dict[int, int] = {}
        for node in self.nodes:
            count[node.line] = count.get(node.line, 0) + 1
        seen: dict[int, int] = {}
        for node in self.nodes:
            seen[node.line] = seen.get(node.line, -1) + 1
            self._offset.append((seen[node.line], count[node.line]))
        self._finder = PlaceFinder(self.nodes, at=self._node(at))
        self._kept: list[Word] = before.words() if before is not None else []
        if self._kept:
            self._kept[-1].cut = True
        self._from = before._from if before is not None else 0.0      # words that began before this do not count
        self.paused = before.paused if before is not None else False
        self._new: Place | None = None
        self.place = Place(at, False, False, False, self.clock())
        self.spent = 0.0            # seconds of thinking, and how often: for the log
        self.heard = 0

    def _node(self, raw: int) -> int:
        """The first word to be said at or after a word on the screen."""
        for j, node in enumerate(self.nodes):
            if node.raw >= raw:
                return j
        return len(self.nodes)

    def _raw(self, node: int) -> int:
        """The word on the screen to read next, once `node` has been said."""
        return self.nodes[node + 1].raw if node + 1 < len(self.nodes) else self.last_raw

    # ------------------------------------------------------------ the listener

    def hear(self, words: list[Heard], final: bool) -> None:
        """Everything heard of the stretch in progress (on the listener's thread)."""
        with self._lock:
            if self.paused or not self.nodes:
                return
            fresh = [(h.word, h.start, h.end) for h in words if h.start >= self._from]
            if not fresh and not final:
                return
            began = time.perf_counter()
            place = self._finder.hear(fresh, final)
            self.spent += time.perf_counter() - began
            self.heard += 1
            if fresh:
                self.place = self._new = Place(self._raw(place.node), place.on, place.away,
                                               place.moved or bool(self._new and self._new.moved), self.clock())

    # ----------------------------------------------------------- the main loop

    def news(self) -> Place | None:
        """The place, if anything was heard since the last time this was asked."""
        with self._lock:
            new, self._new = self._new, None
            return new

    def _keep(self) -> None:
        self._kept += [replace(w, final=True) for w in self._now()]
        if self._kept:
            self._kept[-1].cut = True
        del self._kept[:-KEEP_WORDS]

    def jump(self, raw: int) -> None:
        """Someone put the reader at this word: what was being said before no longer counts."""
        with self._lock:
            self._keep()
            self._finder.jump_to(self._node(raw))
            self._from = self.clock() - HELD_SLACK
            self._new = None
            self.place = Place(raw, False, False, False, self.clock())

    def pause(self) -> None:
        with self._lock:
            if not self.paused:
                self._keep()
                self._finder.jump_to(self._finder.shown + 1)
                self.paused, self._new = True, None

    def resume(self) -> None:
        with self._lock:
            if self.paused:
                self.paused, self._from = False, self.clock() - HELD_SLACK

    def _now(self) -> list[Word]:
        out = []
        settled = self._finder.settled
        for i, s in enumerate(self._finder.path()):
            k, of = self._offset[s.node]
            line = self.nodes[s.node].line
            out.append(Word(s.word, s.start, s.end, 1.0 if i < settled else -1.0, line, k, of, s.on, s.hit,
                            self.sentences[line].text, final=i < settled))
        return out

    def pace(self) -> float | None:
        """The reader's own pace, words a minute: over the words read from the script, thinking pauses left out."""
        words = [w for w in self.words() if w.on and w.hit]
        spans = [(b.start - a.start) / (b.k - a.k) for a, b in pairwise(words)
                 if a.line == b.line and 0 < b.k - a.k <= 3 and 0 < b.start - a.start < 1.5 and not a.cut]
        return 60 * len(spans) / sum(spans) if len(spans) >= 40 else None

    def words(self, since: float = 0.0) -> list[Word]:
        """Every word heard while reading, on its line, as well as is known by now."""
        with self._lock:
            return [replace(w) for w in self._kept if w.start >= since] + [w for w in self._now() if w.start >= since]


def _like(visit_text: str, words: list[Word]) -> float:
    script = "".join(normalize_word(w) for w in visit_text.split())
    said = "".join(normalize_word(w.word) for w in words)
    return SequenceMatcher(None, script, said, autojunk=False).ratio() if script and said else 0.0


def visits(words: list[Word], lines: dict[int, str] | None = None) -> list[Visit]:
    """
    The words put together into reads of lines, in the order they were read. A
    line begun afresh is a read of its own. `lines`: the script's lines, to
    find ones that were read between two others and hardly made out.
    """
    runs: list[Visit] = []
    at: list[int] = []              # where in `words` each began
    ended = True
    for i, w in enumerate(words):
        if w.on:
            last = runs[-1] if runs and not ended else None
            if last is None or last.line != w.line or last.text != w.text:
                runs.append(Visit(w.line, w.text))
                at.append(i)
            elif w.k <= AFRESH and w.k < last.words[-1].k and max(x.k for x in last.words) >= AFRESH_FROM:
                last.again = True
                runs.append(Visit(w.line, w.text))
                at.append(i)
            runs[-1].words.append(w)
            ended = False
        if w.cut:
            ended = True
            if runs:
                runs[-1].closed = True
    # A chance match in passing is not a visit, and what it interrupted is one
    kept: list[Visit] = []
    for v in runs:
        while v.words and not v.words[-1].hit:
            v.words.pop()           # a word that should have been the script's and wasn't: not an end
        while v.words and not v.words[0].hit:
            v.words.pop(0)
        if not v.words or (v.hits < STRAY_HITS and v.share < STRAY):
            continue
        last = kept[-1] if kept else None
        if (last is not None and last.line == v.line and last.text == v.text and not last.again and not last.closed
                and v.words[0].k > last.words[-1].k):
            last.words += v.words
            last.closed, last.again = v.closed, v.again
        else:
            kept.append(v)
    for v, after in pairwise(kept):
        v.surely = v.words[-1].cut or after.words[0].final
        v.closed = True
    place = {id(w): i for i, w in enumerate(words)}
    out: list[Visit] = []
    upto = 0                        # words before this are spoken for
    for n, v in enumerate(kept):
        a, b = place[id(v.words[0])], place[id(v.words[-1])] + 1
        if lines and out and not out[-1].again and v.line - out[-1].line > 1:
            for g in _between(words, upto, a, out[-1].line, v.line, lines):
                out.append(g)
                upto = place[id(g.said[-1])] + 1
        ending = place[id(kept[n + 1].words[0])] if n + 1 < len(kept) else len(words)
        a = _lead(words, max(upto, 0), a)
        b = _tail(words, b, ending)
        if not v.read and not v.again:
            a, b = _misheard(v, words, upto, a, b, ending)
        v.said = words[a:b]
        out.append(v)
        upto = b
    return out


def _lead(words: list[Word], low: int, first: int) -> int:
    """Where a take begins: at its line, or at the ad lib that ran on into it."""
    i = first
    while i > low and first - i < ASIDE_WORDS and not words[i - 1].cut and words[i].start - words[i - 1].end < ASIDE_GAP:
        i -= 1
    # A longer talk than that is no part of the line: only what stands for the line's own first words
    if i > low and first - i >= ASIDE_WORDS:
        i = max(low, first - words[first].k)
    return i


def _tail(words: list[Word], b: int, high: int) -> int:
    """Where it ends: an ending said differently from the script is still the line's, up to the pause after it."""
    from .linecheck import said_on
    last = words[b - 1]
    left = last.of - 1 - last.k
    if left <= 0 or last.cut:
        return b
    after = words[b:min(high, b + left + 3)]
    for n, w in enumerate(after):
        if w.cut:
            after = after[:n + 1]
            break
    more = said_on(after, last.end)
    if not more and after and high >= len(words) and after[0].start - last.end < ASIDE_GAP / 2:
        more = min(left, len(after))        # nothing after it: the read stopped here
    return b + more


def _misheard(v: Visit, words: list[Word], low: int, a: int, b: int, high: int) -> tuple[int, int]:
    """A line half made out: were the words around that half the rest of it, badly heard? Then it was read, all of it."""
    where = {id(w): i for i, w in enumerate(words)}
    first, last = where[id(v.words[0])], where[id(v.words[-1])]
    script = v.text.split()
    if v.words[0].of < 4 or v.hits < 2:
        return a, b
    head, tail = v.words[0].k, v.words[-1].of - 1 - v.words[-1].k
    i, j = first, last + 1
    while i > low and first - i < 1.4 * head + 1 and not words[i - 1].cut:
        i -= 1
    while j < high and j - last - 1 < 1.4 * tail + 1 and not words[j - 1].cut:
        j += 1
    if head <= 1:
        i = first
    if tail <= 1:
        j = last + 1
    if head > 1 and _like(" ".join(script[:head]), words[i:first]) < REST_LIKE:
        return a, b
    if tail > 1 and _like(" ".join(script[len(script) - tail:]), words[last + 1:j]) < REST_LIKE:
        return a, b
    if _like(v.text, words[i:j]) < MISHEARD:
        return a, b
    v.guessed = True
    return min(a, i), max(b, j)


def _between(words: list[Word], low: int, high: int, before: int, after: int, lines: dict[int, str]) -> list[Visit]:
    """Lines between two that were read, which nothing matched, though something like them was said there."""
    talk = words[low:high]
    missed = [n for n in range(before + 1, after) if n in lines]
    if not talk or not missed or len(missed) > 3 or any(w.cut for w in talk[:-1]):
        return []
    whole = " ".join(lines[n] for n in missed)
    if _like(whole, talk) < MISHEARD:
        return []
    out, i = [], 0
    share = len(talk) / max(1, len(whole.split()))
    for n in missed:
        count = len(talk) - i if n == missed[-1] else max(1, round(share * len(lines[n].split())))
        part = talk[i:i + count]
        if part:
            out.append(Visit(n, lines[n], part, part, closed=True, guessed=True))
        i += count
    return out
