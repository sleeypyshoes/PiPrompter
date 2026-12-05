"""
Line judge: scores each sentence the presenter reads.

The prompter follows speech with a recogniser limited to the script's words,
which is what makes tracking accurate but also means it can't hear mistakes.
A second recogniser with the full vocabulary (listener.py) hears what was
really said. This module lines its words up against the script, sentence by
sentence, measures the read and gives a verdict:

    PASS    clean
    NOTE    usable, with a small issue worth logging
    PICKUP  the line needs reading again

Everything here is plain arithmetic on words and times, so it can be tested
and tuned without a microphone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from rapidfuzz import fuzz

from .script_parser import ParsedScript, normalize_word

PASS, NOTE, PICKUP = "PASS", "NOTE", "PICKUP"

FILLERS = frozenset({"um", "uh", "er", "erm", "ah", "hmm", "uhm", "mm", "eh"})
LEAD_GAP = 0.8    # seconds: words closer than this before a line belong to it
# Endings the recogniser drops or adds: "you'll"/"you", "we're"/"we", "topics"/"topic"
CONTRACTIONS = frozenset({"ll", "ve", "re", "s"})
EDIT = 1000       # alignment: the cost of one edit, against 1 for a matched word

# Sentence ends at one of these, allowing closing quotes or brackets after
_SENTENCE_END = re.compile(r"[.!?…][\"'”’)\]]*$")
_ABBREVIATIONS = frozenset({
    "mr.", "mrs.", "ms.", "dr.", "prof.", "st.", "vs.", "etc.", "e.g.", "i.e.", "no."})
MAX_SENTENCE_TOKENS = 60

# Thresholds for each strictness setting:
# accuracy at or above `good` passes, below `bad` is a pickup, and the
# stretch between is the grey zone, which `grey` settles when Claude isn't asked
PRESETS: dict[str, dict[str, Any]] = {
    "strict": {"good": 0.97, "bad": 0.80, "grey": PICKUP},
    "normal": {"good": 0.92, "bad": 0.70, "grey": NOTE},
    "loose": {"good": 0.85, "bad": 0.55, "grey": NOTE},
}


@dataclass
class Slot:
    """One spoken unit of the script: a word, or a number with its readings."""
    raw_index: int
    alternatives: list[list[str]]   # each a list of normalised words
    critical: bool = False
    text: str = ""
    optional: bool = False          # only counts if it was said (a dash in prose)


@dataclass
class Sentence:
    index: int
    first_raw: int
    last_raw: int
    text: str
    slots: list[Slot] = field(default_factory=list)
    header: bool = False


@dataclass
class Heard:
    """
    A word from the open recogniser, with times in seconds. conf is the
    recogniser's confidence, or -1 while the word is still provisional
    (its times are then estimates).
    """
    word: str
    start: float
    end: float
    conf: float = 1.0


@dataclass
class Metrics:
    words: int = 0                 # script words in the sentence
    matched: int = 0
    word_accuracy: float = 0.0
    missed: list[str] = field(default_factory=list)       # "script→heard" or "script"
    extra: list[str] = field(default_factory=list)        # said but not in the script
    critical_missed: list[str] = field(default_factory=list)
    fillers: int = 0
    restarts: int = 0
    max_pause_ms: int = 0
    wpm: int = 0
    confidence: float = 0.0        # the recogniser's own, 0 to 1
    heard: str = ""                # what was said, as the recogniser heard it
    span_start: float | None = None
    span_end: float | None = None

    @property
    def critical_mismatch(self) -> bool:
        return bool(self.critical_missed)

    def as_dict(self) -> dict[str, Any]:
        return {
            "words": self.words, "matched": self.matched,
            "wordAccuracy": round(self.word_accuracy, 3),
            "missed": self.missed, "extra": self.extra,
            "criticalMissed": self.critical_missed,
            "fillers": self.fillers, "restarts": self.restarts,
            "maxPauseMs": self.max_pause_ms, "wpm": self.wpm,
            "confidence": round(self.confidence, 2),
        }


@dataclass
class Decision:
    verdict: str
    reason: str
    grey: bool = False      # the rules can't call it: worth asking Claude


# ------------------------------------------------------------------ sentences

def _ends_sentence(token: str) -> bool:
    return bool(_SENTENCE_END.search(token)) and token.lower() not in _ABBREVIATIONS


def split_sentences(parsed: ParsedScript, critical_numbers: bool = True) -> list[Sentence]:
    """
    Cut the script into sentences by its punctuation. Headings are their own
    sentences, and a run with no full stop is cut at MAX_SENTENCE_TOKENS.
    """
    sentences: list[Sentence] = []
    current: list[int] = []
    current_header = False

    def close() -> None:
        nonlocal current
        if not current:
            return
        slots: list[Slot] = []
        for raw in current:
            for sp in parsed.raw_to_speakable.get(raw, []):
                word = parsed.speakable_words[sp]
                token = parsed.raw_tokens[raw].text
                if word.is_expansion and word.all_expansions:
                    alts: list[list[str]] = []
                    for expansion in word.all_expansions:
                        alt = [n for n in (normalize_word(w) for w in expansion) if n]
                        if alt and alt not in alts:
                            alts.append(alt)
                else:
                    single = normalize_word(word.text)
                    alts = [[single]] if single else []
                if alts:
                    slots.append(Slot(
                        raw_index=raw, alternatives=alts, text=token,
                        critical=critical_numbers and any(c.isdigit() for c in token),
                        # "before - by the end": nobody says "minus" there
                        optional=token.strip() == "-"))
        if slots:
            sentences.append(Sentence(
                index=len(sentences), first_raw=current[0], last_raw=current[-1],
                text=" ".join(parsed.raw_tokens[r].text for r in current),
                slots=slots, header=current_header))
        current = []

    for token in parsed.raw_tokens:
        speakable = parsed.raw_to_speakable.get(token.index, [])
        is_header = any(parsed.speakable_words[s].is_header for s in speakable)
        if current and is_header != current_header:
            close()
        if not current:
            current_header = is_header
        current.append(token.index)
        if _ends_sentence(token.text) or len(current) >= MAX_SENTENCE_TOKENS:
            close()
    close()
    return sentences


def sentence_at(sentences: list[Sentence], raw_index: int) -> Sentence | None:
    """The sentence containing a raw token (or the nearest one before it)."""
    found: Sentence | None = None
    for sentence in sentences:
        if sentence.first_raw > raw_index:
            break
        found = sentence
    return found


# ------------------------------------------------------------------ alignment

def same_word(script: str, heard: str) -> bool:
    """Equal, or close enough to be the recogniser's spelling of the same sound."""
    if script == heard:
        return True
    # "you'll" heard as "you", "topics" as "topic": the recogniser drops endings
    short, long = sorted((script, heard), key=len)
    if len(short) >= 2 and long.startswith(short) and long[len(short):] in CONTRACTIONS:
        return True
    if min(len(script), len(heard)) <= 2:
        return False
    if script.endswith("nt") != heard.endswith("nt"):
        return False    # "can" and "can't" sound alike and mean the opposite
    return fuzz.ratio(script, heard) >= 80


def choose_words(sentence: Sentence, heard: list[str]) -> list[tuple[str, Slot]]:
    """
    The sentence as a flat list of words. A number can be read several ways
    ("four ninety nine", "four pounds ninety nine"): take the reading that
    best fits what was heard.
    """
    pool = set(heard)
    words: list[tuple[str, Slot]] = []
    for slot in sentence.slots:
        best = slot.alternatives[0]
        if len(slot.alternatives) > 1:
            best_score = -1.0
            for alt in slot.alternatives:
                hits = sum(1 for w in alt if w in pool)
                score = hits / len(alt) + hits * 0.001
                if score > best_score:
                    best, best_score = alt, score
        if slot.optional and not any(w in pool for w in best):
            continue
        words.extend((w, slot) for w in best)
    return words


def align(script: list[str], heard: list[str]) -> tuple[list[tuple[int | None, int | None]], int]:
    """
    Line the script's words up against the heard words. The heard list may
    have unrelated words before and after (the previous and next sentences),
    which cost nothing. Returns pairs (script index, heard index), where None
    on one side is a missed script word or an extra heard word, and the cost.
    Given two equally good places, the later one wins: after a restart, the
    last attempt is the one that counts. Of two alignments with the same
    number of edits, the one that matches more words wins.
    """
    m, n = len(script), len(heard)
    same = [[same_word(s, h) for h in heard] for s in script]
    # An edit costs EDIT; each matched word takes 1 off, to break ties
    cost = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        cost[i][0] = i * EDIT
        row, above = cost[i], cost[i - 1]
        for j in range(1, n + 1):
            row[j] = min(
                above[j - 1] + (-1 if same[i - 1][j - 1] else EDIT),
                above[j] + EDIT,
                row[j - 1] + EDIT)
    end = max(range(n + 1), key=lambda j: (-cost[m][j], j))
    pairs: list[tuple[int | None, int | None]] = []
    i, j = m, end
    while i > 0:
        if j > 0 and cost[i][j] == cost[i - 1][j - 1] + (-1 if same[i - 1][j - 1] else EDIT):
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif cost[i][j] == cost[i - 1][j] + EDIT:
            pairs.append((i - 1, None))
            i -= 1
        else:
            pairs.append((None, j - 1))
            j -= 1
    pairs.reverse()
    return pairs, (cost[m][end] + EDIT - 1) // EDIT


# -------------------------------------------------------------------- metrics

def measure(sentence: Sentence, heard: list[Heard], restarts: int = 0) -> Metrics:
    """Score one sentence against the words heard around the time it was read."""
    heard_words = [normalize_word(h.word) for h in heard]
    script = choose_words(sentence, heard_words)
    metrics = Metrics(words=len(script), restarts=restarts)
    if not script:
        return metrics
    pairs, _ = align([w for w, _ in script], heard_words)

    used = [j for i, j in pairs if i is not None and j is not None
            and same_word(script[i][0], heard_words[j])]
    first = min(used) if used else None
    last = max(used) if used else None

    for i, j in pairs:
        if i is None:
            if first is not None and last is not None and j is not None and first < j < last:
                metrics.extra.append(heard_words[j])
            continue
        word, slot = script[i]
        if j is not None and same_word(word, heard_words[j]):
            metrics.matched += 1
            continue
        metrics.missed.append(f"{word}→{heard_words[j]}" if j is not None else word)
        if slot.critical and slot.text not in metrics.critical_missed:
            metrics.critical_missed.append(slot.text)
    metrics.word_accuracy = metrics.matched / metrics.words

    if first is None or last is None:
        metrics.heard = " ".join(h.word for h in heard[-40:])
        metrics.fillers = sum(1 for w in heard_words if w in FILLERS)
        return metrics

    span = heard[first:last + 1]
    metrics.span_start, metrics.span_end = span[0].start, span[-1].end
    # Words run straight into the line from before it (an ad-lib, a filler,
    # a false start) count against it too
    lead: list[Heard] = []
    for h in reversed(heard[max(0, first - 12):first]):
        if (lead[0] if lead else span[0]).start - h.end > LEAD_GAP:
            break
        lead.insert(0, h)
    metrics.extra = [normalize_word(h.word) for h in lead] + metrics.extra
    metrics.fillers = sum(1 for w in metrics.extra if w in FILLERS)
    metrics.extra = [w for w in metrics.extra if w and w not in FILLERS]
    metrics.heard = " ".join(h.word for h in (lead + span)[-80:])
    sure = [h.conf for h in span if h.conf >= 0]
    metrics.confidence = sum(sure) / len(sure) if sure else 0.0
    pauses = [b.start - a.end for a, b in pairwise(span)]
    metrics.max_pause_ms = max(0, round(max(pauses, default=0.0) * 1000))
    seconds = span[-1].end - span[0].start
    if seconds >= 1.0:
        metrics.wpm = round(len(span) / seconds * 60)
    return metrics


# -------------------------------------------------------------------- verdict

def decide(metrics: Metrics, strictness: str = "normal") -> Decision:
    """The rules' verdict. `grey` marks the calls a second opinion could change."""
    preset = PRESETS.get(strictness, PRESETS["normal"])
    percent = f"{round(metrics.word_accuracy * 100)}% of words heard"
    # What was missed says more to the presenter than a percentage
    missed = [m.split("→")[0] for m in metrics.missed]
    lost = ("didn't hear: " + ", ".join(missed)) if 0 < len(missed) <= 5 else percent
    if metrics.critical_mismatch:
        # A number or tagged word didn't come through. That is always a
        # pickup, but the recogniser mishears numbers, so it is worth checking
        return Decision(PICKUP, "didn't hear: " + ", ".join(metrics.critical_missed),
                        grey=True)
    if metrics.word_accuracy >= preset["good"] and metrics.restarts == 0:
        if metrics.extra:
            # Every scripted word was there, with more besides: an ad-lib,
            # or the recogniser hearing things
            return Decision(preset["grey"], "extra words: " + " ".join(metrics.extra[:6]),
                            grey=True)
        if metrics.fillers:
            return Decision(NOTE, "filler word" + ("s" if metrics.fillers > 1 else ""))
        return Decision(PASS, percent)
    if metrics.word_accuracy < preset["bad"]:
        # Grey because the small recogniser can lose half a clean line on a
        # real voice: with the Director on, Claude gets to look before a
        # pickup is called
        return Decision(PICKUP, lost, grey=True)
    if metrics.restarts and metrics.word_accuracy >= preset["good"]:
        reason = "restarted " + ("once" if metrics.restarts == 1 else f"{metrics.restarts} times")
    else:
        reason = lost
    return Decision(preset["grey"], reason, grey=True)
