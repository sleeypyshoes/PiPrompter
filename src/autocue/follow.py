"""
Follows a read live: what the open recogniser hears goes to the place finder
(place.py), and out come the place to show and, for the log, every word with
the line it was said on.

The words arrive on the listener's own thread; everything else is asked from
the main loop. A pause, a jump or an edit of the script never loses what was
heard before it: that is kept, with the lines as they were then.
"""
from __future__ import annotations

import math
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from itertools import pairwise
from typing import Any

from .judge import Heard, Sentence, normalize_word, same_word, split_sentences
from .other_language import other_words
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
SPREAD = 1.4            # so many words may be heard for each of a line's that was not made out ("wants to have" for "once the ham")
APART = 0.8             # a pause this long is not inside what was badly heard
BREATH = 0.35           # and this much ends it, once about half of what is missing has been said
OPENING = 6             # a line begun again is known by its first two words, or by a first one of this many letters
GO = 6                  # and by so many words sounding something like it
ASKED_LIKE = 0.7        # a short line that was asked for again was read if what was said sounds this much like it
SHORT = 3               # a line of so few words is looked for word by word
# When what is said can't be made out, the place would stand still for ever
PAST = 0.8              # seconds of quiet, after which words in another language are over...
SPOKEN = 0.6            # ...if they were spoken for so much of the time they should take
WORD_TAKES = 0.36       # seconds each, about 165 words a minute
END_NEAR, END_HEARD, END_QUIET = 3, 0.6, 1.0        # the last line is over: so few words from its end, so much of it heard, so long a quiet
END_SPOKEN, END_LONG_QUIET = 0.7, 3.0               # or it was spoken for so much of its time, whatever was made of it, and a longer one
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
    others: int = 0         # so many of the line's words are in another language, which anything matches,
    loose: bool = False     # and this is on one of them, in a line that has English too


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
    own: list[Word] = field(default_factory=list)       # what was said of the line itself, its badly heard ends too
    whole: bool = False     # all of the line, by how what was said sounds
    given_up: bool = False  # a go at the line that was left for the next one

    @property
    def hits(self) -> int:
        return len({w.k for w in self.words if w.hit})

    @property
    def share(self) -> float:
        return self.hits / max(1, self.words[0].of) if self.words else 0.0

    @property
    def read(self) -> bool:
        """The line was read out, as far as can be heard live."""
        if self.given_up:
            return False
        if self.words[0].others and any(w.loose for w in self.words) and \
                len({w.k for w in self.words if w.hit and not w.loose}) < STRAY * (self.words[0].of - self.words[0].others):
            return False                # hardly any of its English: that was talk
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

    @property
    def begins(self) -> float:
        """Where the line's own first word was said, made out or not."""
        return min(self.start, self.own[0].start) if self.own else self.start

    @property
    def ends(self) -> float:
        """And where its last one had been."""
        return max(self.end, self.own[-1].end) if self.own else self.end


class Follower:
    def __init__(self, parsed: Any, headers: bool = True, at: int = 0, clock: Callable[[], float] = time.monotonic,
                 before: Follower | None = None, knows: Callable[[str], bool] | None = None) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self.sentences: list[Sentence] = split_sentences(parsed, False)
        self.nodes = nodes_of(self.sentences, headers, other_words(parsed, knows))
        self._others = Counter(node.line for node in self.nodes if node.any)    # words in another language, in each line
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

    def quiet(self, line: int | None = None) -> None:
        """
        Asked again and again from the main loop: goes on where the words can't be made out. Past words in another language once
        they were spoken for about long enough and the reader has stopped for breath; and to the end of the script (or of `line`,
        when only that is being read again) when most of its last line was heard, or the reader spoke for about as long as it
        takes, and has gone quiet.
        """
        with self._lock:
            f, now = self._finder, self.clock()
            if self.paused or not f.steps or f.settled < len(f.steps) or f.steps[-1].passed or now - f.steps[-1].end < PAST:
                return
            quiet, at = now - f.steps[-1].end, f.shown
            to = self._past_others(at)
            if to is None and quiet >= END_QUIET:
                to = self._past_end(at, quiet, line)
            if to is not None:
                place = f.pass_to(to, f.steps[-1].end)
                self.place = self._new = Place(self._raw(place.node), True, False, False, now)

    def still_saying(self, within: float) -> bool:
        """Is the script's end in another language, and was anything heard in the last `within` seconds?"""
        with self._lock:
            steps = self._finder.steps
            return bool(self.nodes and self.nodes[-1].any and steps and self.clock() - steps[-1].end < within)

    def _spoken(self, first: int, last: int) -> tuple[float, int]:
        """For how long words `first` to `last` were being said, up to now and without a break, and how many were made out."""
        said, hits = [], set()
        for s in reversed(self._finder.path()):
            if not first <= s.node <= last:
                break
            said.append(s)
            if s.hit:
                hits.add(s.node)
        return (said[0].end - said[-1].start, len(hits)) if said else (0.0, 0)

    def _past_others(self, at: int) -> int | None:
        for a, b in self._finder.others:
            if a <= at < b - 1:
                return b - 1 if self._spoken(a, b - 1)[0] >= SPOKEN * WORD_TAKES * (b - a) else None
        return None

    def _past_end(self, at: int, quiet: float, line: int | None) -> int | None:
        last = max((j for j, node in enumerate(self.nodes) if line is None or node.line == line), default=-1)
        if at >= last or at < 0 or self.nodes[at].line != self.nodes[last].line:
            return None
        k, of = self._offset[at]
        seconds, hits = self._spoken(at - k, last)
        if of - 1 - k <= END_NEAR and hits >= END_HEARD * of:
            return last
        return last if quiet >= END_LONG_QUIET and hits >= 2 and seconds >= END_SPOKEN * WORD_TAKES * of else None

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
            if s.passed:
                if out and out[-1].line == line:        # nothing was said there: the word before it was the end
                    out[-1].k, out[-1].on, out[-1].hit = k, True, True
                continue
            out.append(Word(s.word, s.start, s.end, 1.0 if i < settled else -1.0, line, k, of, s.on, s.hit,
                            self.sentences[line].text, final=i < settled,
                            others=self._others[line], loose=self.nodes[s.node].any and self._others[line] < of))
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


@dataclass
class Asked:
    """A line the reader was asked to read again, and when it was the one in hand."""
    line: int
    text: str
    since: float
    until: float = math.inf


def _asked_for(v: Visit, words: list[Word], asked: list[Asked], lines: dict[int, str]) -> bool:
    """
    A line of two or three words with only one of them made out is a chance match, unless it is the line that was asked for
    just then, all that was said in that breath sounds like it, and no other line about as short is as near.
    """
    last = v.words[-1]
    if last.of > SHORT or not any(a.line == v.line and a.text == v.text and a.since <= v.start <= a.until for a in asked):
        return False
    i = next(n for n, w in enumerate(words) if w is v.words[0])
    j = next(n for n, w in enumerate(words) if w is last) + 1
    while i > 0 and not words[i - 1].cut and words[i].start - words[i - 1].end < APART:
        i -= 1
    while j < len(words) and not words[j - 1].cut and words[j].start - words[j - 1].end < APART:
        j += 1
    said = words[i:j]
    like = _like(v.text, said)
    return (last.of - 1 <= len(said) <= last.of + 1 and like >= ASKED_LIKE
            and all(_like(text, said) < like for line, text in lines.items()
                    if line != v.line and text != v.text and len(text.split()) <= len(said) + 1))


def visits(words: list[Word], lines: dict[int, str] | None = None, asked: list[Asked] | None = None) -> list[Visit]:
    """
    The words put together into reads of lines, in the order they were read. A
    line begun afresh is a read of its own. `lines`: the script's lines, to
    find ones that were read between two others and hardly made out. `asked`:
    the lines asked for again, of which less need be made out.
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
            elif w.k <= AFRESH and w.k < last.words[-1].k and (
                    max(x.k for x in last.words) >= AFRESH_FROM or w.k == 0 and w.hit and last.words[-1] is not words[i - 1]) \
                    or w.k == last.words[-1].k == 0 and w.hit and w.start - words[i - 1].end >= BREATH:     # its first word, and again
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
        if v.words and asked and v.share < STRAY and _asked_for(v, words, asked, lines or {}):
            v.guessed = True
        if not v.words or (not v.guessed and v.hits < STRAY_HITS and v.share < STRAY) or all(w.loose for w in v.words if w.hit):
            continue
        last = kept[-1] if kept else None
        if (last is not None and last.line == v.line and last.text == v.text and not last.again and not last.closed
                and v.words[0].k > last.words[-1].k):
            last.words += v.words
            last.closed, last.again = v.closed, v.again
        else:
            kept.append(v)
    place = {id(w): i for i, w in enumerate(words)}
    kept = _goes(words, kept, place)
    for v, after in pairwise(kept):
        v.surely = v.words[-1].cut or after.words[0].final
        v.closed = True
    owned = _owned(words, kept, place)
    out: list[Visit] = []
    upto = 0                        # words before this are spoken for
    for n, v in enumerate(kept):
        a, b = place[id(v.words[0])], place[id(v.words[-1])] + 1
        began = _began(words, upto, a)
        if lines and began is not None:
            # Where the reader was put, before anything was made out: a line there may have been badly heard too
            for g in _breaths(words[began[0]:a], range(began[1], v.line), lines):
                out.append(g)
                upto = place[id(g.said[-1])] + 1
        elif lines and out and not out[-1].again and v.line - out[-1].line > 1:
            for g in _between(words, upto, a, out[-1].line, v.line, lines):
                out.append(g)
                upto = place[id(g.said[-1])] + 1
        ending = place[id(kept[n + 1].words[0])] if n + 1 < len(kept) else len(words)
        a = _lead(words, max(upto, 0), a)
        b = _tail(words, b, ending)
        if not v.read and not v.again:
            a, b = _misheard(v, words, upto, a, b, ending)
            if v.guessed:
                owned[n] = max(owned[n][0], a), max(owned[n][1], b)
        first, last = max(owned[n][0], upto), owned[n][1]
        a, b = min(a, first), max(b, last)
        v.own, v.said = words[first:last], words[a:b]
        out.append(v)
        upto = b
    if lines and upto < len(words):
        # And after the last one made out, or with none at all: the line that comes next
        began = _began(words, upto, len(words))
        line = began[1] if began is not None else out[-1].line + 1 if out and out[-1].read and not out[-1].again else None
        if line is not None:
            for g in _breaths(words[began[0] if began is not None else upto:], range(line, line + 1), lines):
                g.closed = g.said[-1].cut
                out.append(g)
    return out


def _began(words: list[Word], low: int, high: int) -> tuple[int, int] | None:
    """Did the reader start, or get put somewhere, among these words? The first word said there, and the first line that can have been read."""
    if low >= high:
        return None
    at = next((i for i in range(high - 1, low - 1, -1) if i and words[i - 1].cut), 0 if low == 0 else None)
    if at is None:
        return None
    w = words[at]
    # Waiting at the last word of a line: for the one after it
    return at, w.line if w.k == 0 and (w.of > 1 or w.line == 0) else w.line + 1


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
    short = _short(talk, missed, lines)
    if short:
        return short
    whole = " ".join(lines[n] for n in missed)
    if _like(whole, talk) < MISHEARD:
        return _breaths(talk, missed, lines)
    out, i = [], 0
    share = len(talk) / max(1, len(whole.split()))
    for n in missed:
        count = len(talk) - i if n == missed[-1] else max(1, round(share * len(lines[n].split())))
        part = talk[i:i + count]
        if part:
            out.append(Visit(n, lines[n], part, part, closed=True, guessed=True))
        i += count
    return out


def _breaths(talk: list[Word], missed: Iterable[int], lines: dict[int, str]) -> list[Visit]:
    """
    Lines said in a breath of their own, or a few, with a name or so in them that was not made out ("this is go willingly a studio"
    for "This is GORILLAGEAR Studio"). At least half of a line's words are there in their order, and the whole sounds like it.
    """
    missed = [n for n in missed if n in lines]
    if not talk or not missed or len(missed) > 3:
        return []
    starts = [i for i, w in enumerate(talk) if i == 0 or talk[i - 1].cut or w.start - talk[i - 1].end >= BREATH]
    out, low = [], 0
    for n in missed:
        want = [w for w in (normalize_word(x) for x in lines[n].split()) if w]
        found: tuple[float, int, int] | None = None
        for x, a in enumerate(starts):
            for b in [*starts[x + 1:], len(talk)]:
                part = talk[a:b]
                if a < low or len(part) > SPREAD * len(want) + 2 or any(w.cut for w in part[:-1]):
                    continue
                if _in_order(want, part) < READ * len(want):
                    continue
                like = _like(lines[n], part)
                if like >= MISHEARD and (found is None or like >= found[0] - 0.05):      # said twice: the last go, unless it is worse
                    found = (like, a, b)
        if found is not None:
            part = talk[found[1]:found[2]]
            out.append(Visit(n, lines[n], part, part, closed=True, guessed=True, own=part, whole=True))
            low = found[2]
    return out


def _in_order(want: list[str], said: list[Word]) -> int:
    """How many of a line's words were said, one after the other."""
    best = [0] * (len(want) + 1)
    for w in said:
        heard, last = normalize_word(w.word), 0
        for k, x in enumerate(want, 1):
            last, best[k] = best[k], max(best[k], best[k - 1], last + 1 if same_word(x, heard) else 0)
    return best[-1]


def _short(talk: list[Word], missed: list[int], lines: dict[int, str]) -> list[Visit]:
    """Lines of a word or two that were said as they are written, among whatever else was said there."""
    out, i = [], 0
    for n in missed:
        want = [w for w in (normalize_word(x) for x in lines[n].split()) if w]
        if not want or len(want) > SHORT:
            continue
        for at in range(i, len(talk) - len(want) + 1):
            part = talk[at:at + len(want)]
            if all(normalize_word(w.word) == x for w, x in zip(part, want, strict=True)):
                out.append(Visit(n, lines[n], part, part, closed=True, guessed=True, own=part))
                i = at + len(want)
                break
    return out


def _opens(words: list[Word], i: int, text: str) -> bool:
    """Is a line begun at this word?"""
    want = [w for w in (normalize_word(x) for x in text.split()) if w]
    said = [normalize_word(w.word) for w in words[i:i + 2]]
    if len(want) < 4 or not said or not same_word(want[0], said[0]):
        return False
    return len(want[0]) >= OPENING or len(said) > 1 and not words[i].cut and same_word(want[1], said[1])


def _goes(words: list[Word], kept: list[Visit], place: dict[int, int]) -> list[Visit]:
    """
    A line begun again is lost to the place finder, which waits where it was for the words that come next. It is found by
    its opening words: a go that was left for another is a visit of its own, and the last one is the read.
    """
    out: list[Visit] = []
    for n, v in enumerate(kept):
        first, last = place[id(v.words[0])], place[id(v.words[-1])] + 1
        low = place[id(kept[n - 1].words[-1])] + 1 if n else 0
        high = place[id(kept[n + 1].words[0])] if n + 1 < len(kept) else len(words)

        def go(a: int, b: int, v: Visit = v) -> Visit:
            of = v.words[0].of
            part = [replace(w, line=v.line, text=v.text, k=min(k, of - 1), of=of, on=True, hit=False) for k, w in enumerate(words[a:b])]
            for w, w_was in zip(part, words[a:b], strict=True):
                place[id(w)] = place[id(w_was)]
            return Visit(v.line, v.text, part, closed=True)
        # Gone at before the read that was made out: the same opening words, just before it
        if v.words[0].k == 0:
            starts = [i for i in range(low, first) if _opens(words, i, v.text)
                      and _like(" ".join(v.text.split()[:min(GO, first - i)]), words[i:min(first, i + GO)]) >= REST_LIKE]
            if starts and not (out and out[-1].line == v.line):
                for a, b in zip(starts, [*starts[1:], first], strict=True):
                    given = go(a, b)
                    given.given_up = given.again = True
                    out.append(given)
        out.append(v)
        if v.again and v.share >= WHOLE or v.words[-1].cut:
            continue
        # And after it: the read that was made out is then the go that was left
        of, again = v.words[0].of, None
        for i in range(last, high):
            if words[i - 1].cut:
                break
            if _opens(words, i, v.text):
                b = i + 1
                while b < high and b - i < SPREAD * of and not words[b - 1].cut and words[b].start - words[b - 1].end < APART:
                    b += 1
                if _like(v.text, words[i:b]) >= MISHEARD:
                    again = (i, b)
        if again is not None:
            if v.share < WHOLE:
                out[-1] = v = go(first, again[0])
                v.given_up = v.surely = True
            v.again = v.closed = True
            fresh = go(*again)
            fresh.guessed = True
            fresh.closed = n + 1 < len(kept)
            out.append(fresh)
    return out


def _owned(words: list[Word], kept: list[Visit], place: dict[int, int]) -> list[tuple[int, int]]:
    """
    Which words are each read's own: from its first that was made out to its last, with the ones beside them that stand for
    those of the line that were not. Without these a take began or ended in the middle of its line.
    """
    ranges = [[place[id(v.words[0])], place[id(v.words[-1])] + 1] for v in kept]

    def gap(i: int) -> float:
        """The pause before word i; as good as endless at a jump, a stop or either end."""
        return words[i].start - words[i - 1].end if 0 < i < len(words) and not words[i - 1].cut else math.inf

    def reach(i: int, step: int, missing: int, stop: int) -> int:
        """From i on (or back), over what may stand for so many missing words."""
        n = 0
        while i != stop and n < math.ceil(SPREAD * missing):
            pause = gap(i)
            if pause >= APART or (pause >= BREATH and n >= missing / 2):
                break
            i, n = i + step, n + 1
        return i
    for n in range(len(kept) + 1):
        before, after = kept[n - 1] if n else None, kept[n] if n < len(kept) else None
        low, high = ranges[n - 1][1] if n else 0, ranges[n][0] if after is not None else len(words)
        left = before.words[-1].of - 1 - before.words[-1].k if before is not None and not before.again else 0
        missing = after.words[0].k if after is not None else 0
        if low >= high:
            continue
        middle = max(range(low, high + 1), key=gap) if left and missing else high if left else low
        if left:
            to = reach(low, 1, left, middle)
            if to > low and gap(to) >= gap(low):      # else they lead into what comes next
                ranges[n - 1][1] = to
        if missing:
            to = reach(high, -1, missing, middle)
            if to < high and gap(to) >= gap(high):
                ranges[n][0] = to
    return [(a, b) for a, b in ranges]
