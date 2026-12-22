"""
The take log: every time a sentence is read, that read is logged as a take
of that line. Nobody presses anything. Go back and read a line again and it
is take 2 of that line. Stumble and start the line again from the top, and
the stumble is logged as a false start and the fresh read as the next take.

Nothing here judges a take: whether it is good is for the reader to say, by
rating it good or no good (a first version scored each take and asked Claude
about borderline ones; on a real voice it flagged retakes and restarts as
faults, and the user asked for it to go, 2026-12-03).

With "note what was said" switched on, a second recogniser hears what was
really said, ad-libs included, and each take carries those words. They also
give truer in and out times for the line. It is rough, and it works offline.

With the online transcript on as well (see online.py), each take's audio
goes to a speech-to-text service and its accurate words replace the rough
ones when they come back, a few seconds later.

Takes follow their line when the script is edited: the old and new scripts
are compared word by word, and each line's takes move to wherever most of
its words went. That is what lets reading and rewriting go back and forth
(say it a new way, pull those words into the script, read it again). Takes
of a line that was deleted are kept, marked as no longer in the script.

The cut list (one row per line: which take to use and where it is) is
rewritten after every take, so nothing is lost if the power goes. The words
of each take are kept with their times, for subtitles (see subtitles.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import json
import re
import shutil
import time
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from difflib import SequenceMatcher
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np

from . import edl, subtitles
from .director import Director
from .judge import (
    Heard,
    Sentence,
    choose_words,
    measure,
    normalize_word,
    same_word,
    sentence_at,
    split_sentences,
)
from .online import Online, Tape, wav_bytes
from .safefile import clear_parts, write_safely
from .script_diff import _key as word_key
from .script_parser import ParsedScript
from .takes import timecode

SETTLE = 0.9        # seconds after a sentence ends before logging it
TAIL = 0.6          # heard words this long after the end still belong to it
LEAD = 10.0         # and this long before the prompter entered it (after an
                    # ad-lib the prompter can be late finding its place)
UNSEEN = 20.0       # how far back to look for a sentence nobody saw begin
JUMP_SETTLE = 1.5   # seconds after a manual move before sentences count again
SAID = 60.0         # words said this long before a line are kept with its take
ENDING_PAUSE = 0.3  # seconds: a pause this long ends a line's ad-libbed ending
RESTART_MIN = 3     # words into a line before going back counts as a restart
RESTART_NEAR = 4    # the tracker finds its place this many words into the reread
WORD_TIME = 0.35    # seconds a word takes, for working back to when a reread began
CLIP_TAIL = 0.25    # seconds of audio after a take's last word sent with it,
                    # when no pause can be found to cut in
SAME_SCRIPT = 0.4   # less of the script than this in common: it is another script
CUT_FROM, CUT_TO = 0.15, 0.9    # seconds before and after a take's end to look for that pause
RATINGS = ("good", "ng")
KEPT = 1000         # takes kept in memory and sent to the screens

DEFAULTS: dict[str, Any] = {
    "enabled": False,   # note what was said (the second recogniser)
    "keep_audio": True,     # keep the sound of each take, to play back in the remote
    "auto_tidy": False,     # have Claude tidy each line as its accurate words arrive (needs a key)
    "trim_pauses": 1.5,     # seconds: a silence longer than this inside a take is cut short (0: never)
    "audio_bits": 32,       # each run's whole recording: 32 (float), 24 or 16 bits
    "gain_db": 0.0,         # the mic turned up or down by so many decibels, before it is recognised and recorded
    "audio_rate": 0,        # the sample rate asked of the mic (0: its own); it gives the nearest it can
    "audio_mb": 32000,       # most disk the kept sound may use; oldest sessions go first (0: no limit)
}
MIN_AUDIO = 0.3     # seconds: a clip shorter than this isn't worth keeping
PLAY_LEAD = 0.25    # seconds before the first word that playback starts
STAMP = re.compile(r"^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d$")    # a recording's name on disk
PAUSE_KEEP = 0.7    # seconds left of a silence that was cut short
QUIET = 0.12        # of a take's speech level: at or under this is silence
TRIM_PAD = 0.08     # seconds kept either side of the words left after a trim
PEAK_RATE = 25      # loudness readings a second, for the waveform in the remote


def usable(take: dict[str, Any]) -> bool:
    """Can this take go in the edit? The reader's rating decides; a false start can't."""
    if take.get("rating"):
        return take["rating"] == "good"
    return not take.get("falseStart")


def key_terms(sentences: list[Sentence], limit: int = 100) -> list[str]:
    """
    Names from the script, as hints for the online transcript ("Sony", not
    "sunny"): words with a capital that don't start a sentence.
    """
    found: list[str] = []
    for sentence in sentences:
        for token in sentence.text.split()[1:]:
            word = token.strip(".,;:!?()[]\"'’“”")
            if len(word) >= 3 and word[0].isupper() and word.isalpha() and word not in found:
                found.append(word)
    return found[:limit]


def public(take: dict[str, Any]) -> dict[str, Any]:
    """
    A take as the screens get it: without the per-word times, and with
    where in its sound to start playing (just before the first word).
    """
    out = {k: v for k, v in take.items() if k != "words"}
    out["wordCount"] = len(take.get("words") or [])
    if take.get("audio"):
        first = take["words"][0][1] / 1000 if take.get("words") else 0.0
        out["audioFrom"] = round(max(0.0, take.get("audioLead", 0.0) + first - PLAY_LEAD), 2)
    return out


def best_take(takes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    The take of a line to use. A line is read again because the earlier
    reads weren't right, so the latest take not ruled out wins; marking a
    take good picks it over those there at the time, until the line is
    read again.
    """
    good = [t for t in takes if usable(t)]
    if not good:
        return None
    rated = [t for t in good if t.get("rating") == "good"]
    if not rated:
        return good[-1]
    chosen = rated[-1]
    since = [t for t in good if t.get("at", 0.0) > chosen.get("ratedAt", float("inf"))]
    return since[-1] if since else chosen


def earlier_goes(sentence: Sentence, before: list[Heard]) -> list[int]:
    """
    Where, in the words heard before a line's in-point, the reader began
    the same line and gave up: each place its opening words are heard
    again. The tracker often just waits when a line is started afresh, so
    this is how most false starts are found.
    """
    words = [normalize_word(h.word) for h in before]
    opening = [w for w, _ in choose_words(sentence, words)][:RESTART_MIN]
    if len(opening) < 2:
        return []       # too short a line to tell a restart from an ad-lib
    found, i = [], 0
    while i + len(opening) <= len(words):
        if all(same_word(opening[k], words[i + k]) for k in range(len(opening))):
            found.append(i)
            i += len(opening)
        else:
            i += 1
    return found


def said_on(after: list[Heard], last_end: float) -> int:
    """
    How many of the words heard after a line's last script word still
    belong to it: an ending said differently from the script. They are the
    ones before the longest pause, when there is a clear one and it isn't
    straight after the line (then they lead into the next line instead).
    """
    if not after:
        return 0
    gaps = [after[0].start - last_end] + [b.start - a.end for a, b in pairwise(after)]
    longest = max(range(len(gaps)), key=lambda k: gaps[k])
    if longest == 0 or gaps[longest] < ENDING_PAUSE or gaps[longest] < 2 * gaps[0]:
        return 0
    return longest


def said_keys(text: str) -> list[str]:
    """The words of a line, without case or punctuation, to compare wording by."""
    return [k for k in (re.sub(r"[\W_]+", "", w.lower()) for w in text.split()) if k]


def kept_spans(take: dict[str, Any], pause: float = 0.0,
               silent: Callable[[float, float], bool] | None = None) -> list[tuple[float, float, list[int]]]:
    """
    The pieces of a take that stay: each (start, end, its words), in
    seconds from the in-point. Words cut from it (`cut`, word numbers) go,
    and with `pause` set so does the middle of any silence between two
    words longer than that (the reader working out how to go on), leaving
    PAUSE_KEEP of it; `silent` says whether a stretch really is quiet,
    where the take's sound is there to ask. A take with nothing to cut is
    one piece, from in to out.
    """
    words = take.get("words") or []
    cut = set(take.get("cut") or [])
    duration = float(take.get("duration") or 0.0)
    spans: list[tuple[float, float, list[int]]] = []
    n = len(words)

    def thinking(a: int) -> bool:
        """A silence too long to be the reader's cadence, after word a?"""
        if not pause or a + 1 >= n or a + 1 in cut:
            return False
        gap_from, gap_to = words[a][2] / 1000, words[a + 1][1] / 1000
        if gap_to - gap_from <= max(pause, PAUSE_KEEP):
            return False
        return silent is None or silent(gap_from + PAUSE_KEEP / 2, gap_to - PAUSE_KEEP / 2)

    i = 0
    while i < n:
        if i in cut:
            i += 1
            continue
        j = i
        while j + 1 < n and j + 1 not in cut and not thinking(j):
            j += 1
        start, end = words[i][1] / 1000 - TRIM_PAD, words[j][2] / 1000 + TRIM_PAD
        if i == 0:
            start = min(0.0, words[0][1] / 1000)
        elif i - 1 in cut:
            # Never into a word that was cut: at most half way across the gap to it
            start = max(start, (words[i - 1][2] + words[i][1]) / 2000)
        else:
            start = words[i][1] / 1000 - PAUSE_KEEP / 2     # after a silence cut short
        if j == n - 1:
            end = max(duration, end)
        elif j + 1 in cut:
            end = min(end, (words[j][2] + words[j + 1][1]) / 2000)
        else:
            end = words[j][2] / 1000 + PAUSE_KEEP / 2
        if end > start:
            spans.append((round(start, 3), round(end, 3), list(range(i, j + 1))))
        i = j + 1
    if not words or (not cut and len(spans) == 1):
        return [(0.0, duration, list(range(n)))]
    return spans


def by_hand(take: dict[str, Any]) -> list[int]:
    """The words cut from a take by hand. Freestyle recordings made before 2026-12-22 say only True: all its cuts."""
    hand = take.get("cutByHand")
    return list(take.get("cut") or []) if hand is True else list(hand or [])


def kept_words(take: dict[str, Any], cut: list[int] | None = None) -> list[str]:
    """The words of a take that have not been cut from it."""
    gone = set(take.get("cut") or [] if cut is None else cut)
    return [str(w[0]) for i, w in enumerate(take.get("words") or []) if i not in gone]


def fit_cut(take: dict[str, Any], text: str, held: list[int] | None = None) -> list[int] | None:
    """
    The words to cut from a take for it to say `text` (with those in `held`,
    cut already): None if cutting alone can't do it. A word said twice is
    kept where it was said last, as a correction has it.
    """
    words = take.get("words") or []
    keys = [re.sub(r"[\W_]+", "", str(w[0]).lower()) for w in words]
    want = said_keys(text)
    gone = set(held or [])
    keep: set[int] = set()
    k = len(want) - 1
    for i in range(len(words) - 1, -1, -1):
        if k >= 0 and i not in gone and keys[i] and keys[i] == want[k]:
            keep.add(i)
            k -= 1
    if k >= 0 or not want:
        return None
    for i in range(len(words)):
        # Punctuation heard on its own goes the way of the word before it
        if i not in keep and (keys[i] or i in gone or i - 1 in gone):
            gone.add(i)
    return sorted(gone)


def trimmed(take: dict[str, Any], spans: list[tuple[float, float, list[int]]] | None = None) -> dict[str, Any]:
    """A take as it plays once its cuts are closed up: fewer words, shorter."""
    if spans is None:
        spans = kept_spans(take)
    if not take.get("cut") and len(spans) == 1:
        return take
    words, at = [], 0.0
    for start, end, numbers in spans:
        for i in numbers:
            text, a, b = take["words"][i]
            words.append([text, round((a / 1000 - start + at) * 1000), round((b / 1000 - start + at) * 1000)])
        at += end - start
    return {**take, "words": words, "duration": round(at, 3)}


def last_go(line: str, words: list[str]) -> int:
    """
    Where, in the accurate words of a take, the last go at the line begins:
    the last place its opening words are said, when they are said more than
    once. 0 when the line was begun only once (words before it are then an
    ad-lib on the way in, and stay).
    """
    opening = said_keys(line)[:RESTART_MIN]
    keys = [re.sub(r"[\W_]+", "", w.lower()) for w in words]
    if len(opening) < 2:
        return 0
    found = [i for i in range(len(keys) - len(opening) + 1)
             if all(same_word(opening[k], keys[i + k]) for k in range(len(opening)))]
    return found[-1] if len(found) > 1 else 0


def needs_retake(now: str, take: dict[str, Any] | None) -> bool:
    """
    Has the line been reworded since this take of it? Not if it still reads
    as it did then, nor if it now reads as what was said on the take.
    """
    if take is None or not now:
        return False
    keys = said_keys(now)
    if keys == said_keys(take["text"]) or keys == said_keys(take.get("heard", "")):
        return False
    # Nor if it reads as what is left of the take once words were cut from it
    return not take.get("cut") or keys != said_keys(" ".join(kept_words(take)))


def peaks(pcm: bytes, sample_rate: int) -> list[int]:
    """How loud a clip is, PEAK_RATE times a second, 0 to 255: its waveform."""
    import numpy as np
    frame = max(1, sample_rate // PEAK_RATE)
    count = len(pcm) // 2 // frame
    if not count:
        return []
    samples = np.frombuffer(pcm, dtype="<i2", count=count * frame).astype(np.int32)
    loudest = np.abs(samples).reshape(count, frame).max(axis=1)
    return [int(v) for v in np.minimum(255, loudest * 255 // 32767)]


def prune_audio(out_dir: Path, limit_mb: float, keep: Path | None = None,
                held: Iterable[str] = ()) -> list[Path]:
    """
    Keep the takes' sound within its share of the disk: whole sessions are
    removed, oldest first, never the one in hand, and never one whose
    stamp is held (work on it, such as its delivery, is not finished).
    Returns what went.
    """
    held = {f"audio_{stamp}" for stamp in held}
    if limit_mb <= 0:
        return []
    try:
        folders = sorted(p for p in out_dir.glob("audio_*") if p.is_dir())
        sizes = {p: sum(f.stat().st_size for f in p.glob("*.wav")) for p in folders}
    except OSError:
        return []
    total, gone = sum(sizes.values()), []
    for folder in folders:
        if total <= limit_mb * 1_000_000:
            break
        if folder == keep or folder.name in held:
            continue
        shutil.rmtree(folder, ignore_errors=True)
        total -= sizes[folder]
        gone.append(folder)
    return gone


class LineCheck:
    """
    Args:
        out_dir: where the per-session logs and cut lists go
        notify: sends a message to every screen
        director: only still here to look after a saved Claude key
        clock: monotonic seconds, the same clock the heard words are timed by
    """

    def __init__(self, out_dir: Path | str, notify: Callable[[dict[str, Any]], Awaitable[None]],
                 director: Director | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, fps: int = 25) -> None:
        self.out_dir = Path(out_dir)
        self.notify = notify
        # The log is written so a power cut cannot lose it (see safefile),
        # which waits on the drive: 20 to 50 ms a take on the Pi's card.
        # The running prompter does that off the main loop, one write at a
        # time and in order; settle() waits for what is still to be written.
        self.write_in_thread = False
        self._writer: ThreadPoolExecutor | None = None
        self._written: Future[None] | None = None
        self.director = director or Director()
        self.clock = clock
        self.wall = wall
        self.fps = fps
        self.settings: dict[str, Any] = dict(DEFAULTS)
        self.sentences: list[Sentence] = []
        self.results: list[dict[str, Any]] = []
        self.file: Path | None = None           # every take, in detail (JSON lines)
        self.cutlist: Path | None = None        # one row per line, for the edit (CSV)
        self.audio_dir: Path | None = None      # the sound of each take (WAV)
        self._peaks: dict[int, list[int]] = {}  # each kept take's waveform, by take id
        self.in_session = False
        self._tidy_task: asyncio.Future[None] | None = None
        self.tidy_wait = 2.0                    # seconds after accurate words arrive before tidying by itself
        # What the recorder did, for syncing the cameras' clips with the takes
        self.events: list[dict[str, Any]] = []      # {"t": wall-clock seconds, "camera": name, "event": ...}
        self.held: Callable[[], Iterable[str]] = tuple       # recordings whose sound must not be cleared away yet
        self.clips_dir = self.out_dir / "clips"     # what the Pi itself records from a camera on USB
        # The mic, whole, from Start to Stop (audio.MasterTape): the takes are places in these
        self.master: Any = None
        self.masters: list[dict[str, Any]] = []     # {"file", "rate", "seconds", "started": time of day of its first sample}
        self.recorder: dict[str, Any] = {}          # backend, cameras and clock, as the server gives them
        self.mode = "video"                         # or audio (sound only): noted in the session file
        self.profile = "Default"                    # the sound profile in use (noted in the session file)
        self.master_changed: Callable[[], None] | None = None      # told when a run's recording begins or ends
        self.master_kept: Callable[[], None] | None = None         # told when a finished run's recording is kept
        self.script_ref: dict[str, str] | None = None   # the script file on screen (set by the server)
        self.script_name = ""                   # and what it is called
        self._text = ""                         # the script the takes in hand are of
        self._latest_text = ""                  # the script on screen
        self.online: Online | None = None       # set by the server
        self.terms: list[str] = []              # names in the script, for the online transcript
        self._words: list[str] = []             # the script's words, to follow edits with
        self.stale = False                      # the takes are of a script no longer loaded
        self._next_id = 1
        self.keep_master = False      # freestyle: the mic track is the recording, kept with no takes in it yet
        self.listening = False        # main.py: the second recogniser is running
        self.unavailable = ""         # why it can't run, if it can't
        self._clear_progress()

    def _clear_progress(self) -> None:
        self._active: int | None = None       # sentence being read
        self._entered: dict[int, float] = {}  # when this attempt at it began
        self._restarts: dict[int, int] = {}
        self._pending: list[tuple[int, float]] = []   # (sentence, when it ended)
        self._false: dict[tuple[int, float], float] = {}  # pending false starts: when they began
        self._last_raw: int | None = None
        self._last_here: int | None = None    # sentence at the last position
        self._unseen: set[int] = set()        # logged only if they were clearly read
        self._jump_until = 0.0                # ignore movement until a manual jump settles
        self._cursor = 0.0                    # heard words before this are spoken for
        self._ratings: dict[int, str] = {}    # rated before the take was logged
        self._clip_from = 0.0                 # audio before this has gone with an earlier take

    # --------------------------------------------------------------- settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled"))

    @property
    def tape(self) -> Tape | None:
        """The last few minutes of the microphone, to cut each take's sound from."""
        return self.online.tape if self.online is not None else None

    @property
    def wants_audio(self) -> bool:
        """Should the microphone be kept on the tape?"""
        return self.online is not None and (bool(self.settings["keep_audio"]) or self.online.active)

    def audio_file(self, record_id: int) -> Path | None:
        """The sound of a take of this session, if it was kept."""
        record = next((r for r in self.results if r["id"] == record_id), None)
        if record is None or not record.get("audio"):
            return None
        path = (self.out_dir / record["audio"]).resolve()
        inside = self.out_dir.resolve() in path.parents
        return path if inside and path.is_file() else None

    def configure(self, settings: dict[str, Any] | None) -> None:
        merged = dict(DEFAULTS)
        merged.update({k: v for k, v in (settings or {}).items() if k in DEFAULTS})
        self.settings = merged

    def state(self) -> dict[str, Any]:
        """For the screens. Never includes the key."""
        from .director import key_saved
        return {
            **self.settings,
            "listening": self.listening,
            "unavailable": self.unavailable,
            "keySaved": key_saved(self.director.key_file),
            "results": [public(r) for r in self.results[-KEPT:]],
            "inSession": self.in_session,
            "stale": self.stale,
            "recording": self.stamp if self.results else None,
            "unread": [{"sentence": s.index, "firstWord": s.first_raw, "lastWord": s.last_raw}
                       for s in self.unread_lines()],
            "file": str(self.file) if self.file else None,
            "cutlist": str(self.cutlist) if self.cutlist else None,
            "clips": self.clips(),
        }

    def clips(self, events: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """The clips the Pi recorded for this recording, and whether each is ready to download."""
        return [{"file": e["file"], "camera": e.get("camera"), "seconds": e.get("seconds"),
                 "ready": (self.clips_dir / str(e["file"])).is_file()}
                for e in (self.events if events is None else events)
                if e.get("event") == "clip" and isinstance(e.get("file"), str)]

    # ----------------------------------------------------------------- script

    def set_script(self, parsed: ParsedScript | None, text: str = "") -> bool:
        """
        A script was loaded or edited. Returns True if the takes already
        logged were affected (the screens then need the list again).
        """
        old_words, old_sentences = self._words, self.sentences
        self._latest_text = text
        self.sentences = split_sentences(parsed, False) if parsed else []
        self._words = [t.text for t in parsed.raw_tokens] if parsed else []
        self.terms = key_terms(self.sentences)
        if old_words == self._words:
            if not self.stale:
                self._text = text
            return False
        matcher = SequenceMatcher(None, [word_key(w) for w in old_words],
                                  [word_key(w) for w in self._words], autojunk=False)
        if self.stale or not old_words or not self._words or matcher.ratio() < SAME_SCRIPT:
            # Another script. Reading starts afresh, and the takes stay as
            # they were read
            heard_to, sent_to = self._cursor, self._clip_from
            self._clear_progress()
            self._cursor, self._clip_from = heard_to, sent_to
            self.stale = bool(self.results)
            if not self.stale:
                self._text = text
            return self.stale
        self._text = text
        self._follow_edit(matcher.get_opcodes(), old_sentences)
        if not self.results:
            return False
        self._fit_takes()
        self._save()
        return True

    def _fit_takes(self) -> None:
        """
        A line now reading as what was said on its take with words left
        out: those words are cut from the take, where a retake would have
        been asked for. Put the line back and the words come back. Words
        cut by hand (`cutByHand`, from the transcript) stay cut either way.
        """
        if self.stale:
            return
        for line in self.lines():
            take = line["best"]
            if take is None or line["retired"] or not take.get("words"):
                continue
            hand = by_hand(take)
            keys = said_keys(line["text"])
            if keys in (said_keys(take["text"]), said_keys(" ".join(kept_words(take, hand)))):
                cut: list[int] | None = hand
            else:
                cut = fit_cut(take, line["text"], hand)
            if cut is not None and cut != (take.get("cut") or []):
                take["cut"] = cut

    def _follow_edit(self, changes: list[tuple[str, int, int, int, int]],
                     old_sentences: list[Sentence]) -> None:
        """
        The script was edited. Each line, with its takes and any read of it
        still in hand, goes to where most of its words are now.
        """
        home: list[int | None] = [None] * len(self._words)
        for sentence in self.sentences:
            for i in range(sentence.first_raw, min(sentence.last_raw, len(home) - 1) + 1):
                home[i] = sentence.index

        def new_home(first: int, last: int) -> int | None:
            votes: dict[int, float] = {}
            for tag, i1, i2, j1, j2 in changes:
                if tag in ("delete", "insert"):
                    continue
                for i in range(max(i1, first), min(i2, last + 1)):
                    # A word that survived counts fully; one that was
                    # rewritten counts a little, for where it sat
                    j = j1 + (i - i1) if tag == "equal" else j1 + min(i - i1, j2 - j1 - 1)
                    found = home[j] if 0 <= j < len(home) else None
                    if found is not None:
                        votes[found] = votes.get(found, 0.0) + (1.0 if tag == "equal" else 0.25)
            return max(votes, key=lambda k: votes[k]) if votes else None

        moved = {s.index: new_home(s.first_raw, s.last_raw) for s in old_sentences}

        # The read in hand
        def kept(items: Any) -> list[tuple[int, Any]]:
            return [(moved[i], v) for i, v in items if moved.get(i) is not None]

        if self._last_here is not None:
            self._last_here = (len(self.sentences) if self._last_here >= len(old_sentences)
                               else moved.get(self._last_here))
        self._active = moved.get(self._active) if self._active is not None else None
        entered: dict[int, float] = {}
        for index, began in kept(self._entered.items()):
            entered[index] = min(began, entered.get(index, began))
        self._entered = entered
        self._restarts = dict(kept(self._restarts.items()))
        self._pending = kept(self._pending)
        self._false = {(moved[i], t): began for (i, t), began in self._false.items()
                       if moved.get(i) is not None}
        self._unseen = {moved[i] for i in self._unseen if moved.get(i) is not None}
        self._last_raw = None

        # The takes already logged
        by_line: dict[int, list[dict[str, Any]]] = {}
        for record in self.results:
            if not record.get("retired"):
                by_line.setdefault(record["sentence"], []).append(record)
        for index, takes in by_line.items():
            new = moved.get(index)
            for record in takes:
                if new is None:
                    # The line was deleted. Kept, under a number of its own
                    record.update(retired=True, sentence=-min(t["id"] for t in takes))
                else:
                    record.update(sentence=new, firstWord=self.sentences[new].first_raw,
                                  lastWord=self.sentences[new].last_raw)
        # Two lines joined into one share its takes: number them afresh
        counts: dict[int, int] = {}
        for record in self.results:
            counts[record["sentence"]] = record["take"] = counts.get(record["sentence"], 0) + 1

    # --------------------------------------------------------------- sessions

    def start_session(self, fresh: bool = False) -> None:
        """
        Prompting started. It carries on the recording in hand (stopping
        and starting again is still the same read of the same script);
        `fresh`, or another script, begins a new one. The files are made
        when the first take is logged.
        """
        if not fresh and self.file is not None and not self.stale:
            self._clear_progress()
            self._cursor = self.clock()
            self.in_session = True
            return
        self.results = []
        self.masters = []
        self._peaks = {}
        self.stale = False
        self._text = self._latest_text
        self._next_id = 1
        self._clear_progress()
        self._cursor = self.clock()
        stamp = datetime.fromtimestamp(self.wall()).strftime("%Y-%m-%d_%H-%M-%S")
        self.file = self.out_dir / f"lines_{stamp}.jsonl"
        self.cutlist = self.out_dir / f"cutlist_{stamp}.csv"
        self.audio_dir = self.out_dir / f"audio_{stamp}"
        for folder in prune_audio(self.out_dir, float(self.settings["audio_mb"]), self.audio_dir, self.held()):
            print(f"[TAKE] Made room: removed the sound of an old session ({folder.name})")
        self.in_session = True

    def finish_line(self) -> None:
        """
        The reader is about to be taken off the line in hand (prompting
        stops, or a redo moves on): it counts as read only if they were on
        its last word.
        """
        if (self._active is not None and self._last_raw is not None
                and self._active < len(self.sentences)):
            sentence = self.sentences[self._active]
            if self._last_raw >= sentence.last_raw:
                self._pending.append((self._active, self.clock()))
        self._active = None

    async def flag(self, record_id: object, redo: bool) -> dict[str, Any] | None:
        """
        Flag a take for redoing (or take the flag off). It stays the take
        to use until the line is read again; the new take then takes its
        place in the script, the playback and the edit.
        """
        record = next((r for r in self.results if r["id"] == record_id), None)
        if record is None:
            return None
        if redo:
            record["redo"] = True
        else:
            record.pop("redo", None)
        self._save()
        await self.notify({"type": "line_updated", "line": public(record)})
        return record

    def unread_lines(self) -> list[Sentence]:
        """
        Lines of the script with no take, above the last line that was
        read: added to the script since, or passed over. They want reading
        like any line to redo. (Lines below the last one read are simply
        not reached yet.) Headings are not lines to read.
        """
        if self.stale:
            return []
        read = {r["sentence"] for r in self.results if r["sentence"] >= 0}
        if not read:
            return []
        return [s for s in self.sentences[:max(read)] if not s.header and s.slots and s.index not in read]

    def redo_lines(self) -> list[int]:
        """
        The lines that want reading, in script order: flagged, reworded,
        with no good take, or never read though the lines after them were.
        """
        lines = [line["sentence"] for line in self.lines()
                 if not line["retired"] and 0 <= line["sentence"] < len(self.sentences)
                 and (line["best"] is None or line["retake"] or line["redo"])]
        return sorted(set(lines) | {s.index for s in self.unread_lines()})

    async def end_session(self, words: Callable[[float, float | None], list[Heard]] | None) -> None:
        """Log anything still waiting, then close the log."""
        self.finish_line()
        await self.tick(words, flush=True)
        self._pending = []
        self._false = {}
        self.in_session = False
        await self.settled()        # what follows a stop (the copy, the edit) reads the log from the drive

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
                    and raw_index < previous and here < count):
                first = self.sentences[here].first_raw
                if previous - first >= RESTART_MIN and raw_index - first <= RESTART_NEAR:
                    # Back to the top of the line after a stumble: what was
                    # read so far is a false start, and this is a fresh take.
                    # The tracker only finds its place a few words into the
                    # reread, so work back to when that began.
                    began = self._entered.get(here, now)
                    restart = max(began, now - (raw_index - first) * WORD_TIME)
                    self._false[(here, restart)] = began
                    self._pending.append((here, restart))
                    self._begin(here, restart)
                else:
                    # Went back a few words mid-line: the same take
                    self._restarts[here] = self._restarts.get(here, 0) + 1
            return
        self._last_here = here

        if active is not None and here < active:
            # Gone back to an earlier sentence to read it again: whatever was
            # waiting from there onwards is being redone
            waiting = any(i == here for i, _ in self._pending)
            self._pending = [(i, t) for i, t in self._pending if i < here]
            if waiting:
                # Not logged yet, so this is still the same attempt (often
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

    # ---------------------------------------------------------------- logging

    async def tick(self, words: Callable[[float, float | None], list[Heard]] | None,
                   flush: bool = False) -> None:
        """
        Log the sentences whose time has come. `words(since, until)` gives
        what the open recogniser heard; without it the take is logged with
        its times only.
        """
        if not self._pending:
            return
        now = self.clock()
        due = [(i, t) for i, t in self._pending if flush or now >= t + SETTLE]
        if not due:
            return
        self._pending = [p for p in self._pending if p not in due]
        listening = words is not None and self.enabled
        online = self.online if self.online is not None and self.online.active else None
        tape = self.tape if self.wants_audio else None
        for index, ended in due:
            false_from = self._false.pop((index, ended), None)
            sentence = self.sentences[index] if index < len(self.sentences) else None
            if sentence is None or sentence.header:
                continue
            unseen = index in self._unseen and false_from is None
            if unseen:
                self._unseen.discard(index)
            entered = false_from if false_from is not None else self._entered.get(index, ended)
            started, finished = entered, ended
            # Everything said since the last take belongs to this one, so an
            # ad-lib on the way into a line is kept with it
            since = max(self._cursor, entered - SAID)
            clip_since = since      # where this take's sound starts
            said: list[Heard] = []
            if listening and words is not None:
                said = words(since, ended + TAIL)
                if false_from is not None:
                    said = [h for h in said if h.start < ended]
                else:
                    near = [h for h in said if h.start >= entered - LEAD]
                    metrics = measure(sentence, near, 0)
                    if unseen and metrics.word_accuracy < 0.5:
                        continue    # no sign it was read: the prompter just started here
                    if metrics.span_start is not None and metrics.span_end is not None:
                        # The position passes the last word a moment after it
                        # was said: the heard words give truer in and out points
                        finished = metrics.span_end
                        started = min(metrics.span_start, finished)
                        # An ending said differently from the script is still this line's
                        after = [h for h in said if finished <= h.start <= ended]
                        more = said_on(after, finished)
                        if more:
                            finished = after[more - 1].end
                        # Earlier goes at the line, given up and begun again:
                        # each is a false start, and the take is the last go
                        before = [h for h in said if h.start < started]
                        goes = earlier_goes(sentence, before)
                        for n, at in enumerate(goes):
                            upto = goes[n + 1] if n + 1 < len(goes) else len(before)
                            words_said = before[0 if n == 0 else at:upto]
                            await self._publish(self._record(
                                sentence, words_said, before[at].start, words_said[-1].end, True, 0))
                        if goes:
                            since = before[-1].end
                            self._cursor = max(self._cursor, since)
                            if tape is not None:
                                # Cut in the gap before the go that counted
                                gap = tape.quiet(since - 0.15, started + 0.1)
                                clip_since = gap if gap is not None else max(since, started - 0.2)
                        said = [h for h in said if since <= h.start < finished]
            elif unseen:
                continue    # can't tell whether it was read
            self._cursor = max(self._cursor, finished)
            restarts = 0 if false_from is not None else self._restarts.get(index, 0)
            record = self._record(sentence, said, started, finished,
                                  false_from is not None, restarts)
            if tape is not None and false_from is None:
                # The take's end is only known to a few tenths of a second.
                # Cut in the pause after it, and start the next take's clip
                # there, so no word is split or sent twice.
                clip_to = tape.quiet(finished - CUT_FROM, finished + CUT_TO)
                if clip_to is None:
                    clip_to = finished + CLIP_TAIL
                pcm, clip_from = tape.cut(max(clip_since, self._clip_from), clip_to)
                self._clip_from = clip_to
                if self.settings["keep_audio"]:
                    self._keep_audio(record, pcm, tape.sample_rate, started - clip_from, clip_from)
                session = (self.results, self.file, self.cutlist)
                if online is not None and online.submit(
                        pcm, tape.sample_rate, self.terms,
                        lambda result, r=record, o=clip_from - started, s=session:
                        self._said_online(r, o, s, result)):
                    record["online"] = "waiting"
            await self._publish(record)

    # ---------------------------------------------------------- the master
    # One long recording of the mic for each run (Start to Stop), at full
    # quality. A take's own small file is for playing and looking at in the
    # remote; the edit cuts into the master, so every cut has room either side.

    def master_path(self) -> Path | None:
        """Where the next run's master goes."""
        if self.audio_dir is None:
            return None
        when = datetime.fromtimestamp(self.wall()).strftime("%H-%M-%S")
        return self.audio_dir / f"run_{len(self.masters) + 1:02d}_{when}.wav"

    def begin_master(self, tape: Any) -> None:
        self.master = tape
        if self.master_changed is not None:
            self.master_changed()

    def end_master(self) -> None:
        """The run's master is finished (closed by the audio side): note it, or drop it if no take is in it."""
        tape, self.master = self.master, None
        if tape is not None and self.master_changed is not None:
            self.master_changed()
        if tape is None or self.audio_dir is None:
            return
        name = f"{self.audio_dir.name}/{tape.path.name}"
        if not self.keep_master and not any(r.get("master") == name for r in self.results):
            with contextlib.suppress(OSError):
                tape.path.unlink(missing_ok=True)
            return
        started = self._wall(tape.began) if tape.began is not None else None
        self.masters = [m for m in self.masters if m.get("file") != name]
        self.masters.append({"file": name, "rate": tape.rate, "bits": getattr(tape, "bits", 32),
                             "seconds": round(tape.seconds, 3),
                             "started": round(started, 3) if started is not None else None})
        self._save()
        if self.master_kept is not None:
            self.master_kept()

    def add_free_takes(self, lines: list[dict[str, Any]], sentence_of: list[int | None],
                       master: dict[str, Any], accurate: bool) -> list[dict[str, Any]]:
        """
        Freestyle: each line of what was said becomes a take of the line it
        made in the script, cut from the mic track (`master`: an entry of
        `masters`, with "started", the time of day of its first sample). A
        marked line is rated no good. Returns the takes.
        """
        from . import freestyle
        from .wavs import read_wav
        path = self.out_dir / master["file"]
        added: list[dict[str, Any]] = []
        for line, index in zip(lines, sentence_of, strict=True):
            if index is None or index >= len(self.sentences):
                continue
            sentence = self.sentences[index]
            start, end = float(line["start"]), float(line["end"])
            began = max(0.0, start - freestyle.LEAD)
            record: dict[str, Any] = {
                "id": self._next_id,
                "time": datetime.fromtimestamp(master["started"] + end).isoformat(timespec="milliseconds"),
                "at": round(master["started"] + end, 3),
                "startTimecode": timecode(master["started"] + start, self.fps),
                "timecode": timecode(master["started"] + end, self.fps),
                "sentence": sentence.index,
                "take": 1 + sum(1 for r in self.results if r["sentence"] == sentence.index),
                "firstWord": sentence.first_raw,
                "lastWord": sentence.last_raw,
                "text": sentence.text,
                "duration": round(end - start, 3),
                "heard": " ".join(str(w[0]) for w in line["words"]),
                "words": [[str(w[0]), round((w[1] - start) * 1000), round((w[2] - start) * 1000)]
                          for w in line["words"]],
                "online": "done" if accurate else "",
                "audio": "",
                "falseStart": False,
                "retired": False,
                "restarts": 0,
                "rating": "bad" if line.get("marked") else "",
                "ratedAt": 0.0,
                "freestyle": True,
            }
            if line.get("marked"):
                record["marked"] = True
                record["ratedAt"] = record["at"]
            self._next_id += 1
            try:
                rate, samples = read_wav(path, began, end + freestyle.TAIL - began)
                pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                self._keep_audio(record, pcm, rate, start - began)
            except (OSError, ValueError) as e:
                print(f"[FREE] couldn't cut the sound of a line: {e}")
            record["master"] = master["file"]
            record["masterAt"] = round(began, 4)
            self.results.append(record)
            added.append(record)
        self._save()
        return added

    def _master_of(self, take: dict[str, Any]) -> dict[str, Any] | None:
        """The master a take is in, if it is still on the disk."""
        name = take.get("master")
        if not name or take.get("masterAt") is None:
            return None
        path = self.out_dir / name
        if not path.is_file():
            return None
        from .wavs import wav_seconds
        known = next((m for m in self.masters if m.get("file") == name), None)
        if known is None and self.master is not None and self.master.path == path:
            known = {"file": name, "rate": self.master.rate, "seconds": self.master.seconds, "started": None}
        if known is None:
            known = {"file": name, "rate": 48000, "seconds": wav_seconds(path), "started": None}
        if known.get("started") is None:
            # From the take itself: when its own file began, less where that is in the master
            known = {**known, "started": take.get("at", 0.0) - take["duration"] - take.get("audioLead", 0.0)
                     - take["masterAt"]}
        return {**known, "path": path}

    def _keep_audio(self, record: dict[str, Any], pcm: bytes, sample_rate: int, lead: float,
                    clip_from: float | None = None) -> None:
        """Save a take's sound beside the logs, for playing back in the remote."""
        if self.audio_dir is None or len(pcm) < MIN_AUDIO * sample_rate * 2:
            return
        try:
            self.audio_dir.mkdir(parents=True, exist_ok=True)
            path = self.audio_dir / f"take_{record['id']:04d}.wav"
            path.write_bytes(wav_bytes(pcm, sample_rate))
        except OSError as e:
            print(f"[TAKE] couldn't keep the sound of a take: {e}")
            return
        record["audio"] = f"{self.audio_dir.name}/{path.name}"
        record["audioLead"] = round(lead, 3)    # seconds from the start of the sound to the in-point
        record["audioLength"] = round(len(pcm) / 2 / sample_rate, 3)
        record["audioRate"] = sample_rate
        self._peaks[record["id"]] = peaks(pcm, sample_rate)
        if self.master is not None and clip_from is not None and not self.master.failed:
            at = self.master.position(clip_from)
            if at is not None:
                record["master"] = f"{self.audio_dir.name}/{self.master.path.name}"
                # Where this take's own file begins in the master (a little before it, for
                # a take that began as the run did: the tape was already listening)
                record["masterAt"] = round(at, 4)

    def file_wall(self, take: dict[str, Any]) -> float | None:
        """
        When a take's own sound file begins, as a time of day (seconds since
        1970): from its master's start where that is known, else from the
        take's own times. What lines a camera's pictures up with the sound.
        """
        try:
            name, at = take.get("master"), take.get("masterAt")
            if name and at is not None:
                known = next((m for m in self.masters if m.get("file") == name), None)
                started = known.get("started") if known else None
                if started is None and self.master is not None and self.master.path.name == Path(str(name)).name:
                    started = getattr(self.master, "started_wall", None)
                if started is not None:
                    return float(started) + float(at)
            return float(take["at"]) - float(take.get("duration") or 0) - float(take.get("audioLead") or 0)
        except (KeyError, TypeError, ValueError):
            return None

    def _wall(self, at: float) -> float:
        """Time of day for a moment on the monotonic clock."""
        return self.wall() - (self.clock() - at)

    def _record(self, sentence: Sentence, said: list[Heard], started: float, ended: float,
                false_start: bool = False, restarts: int = 0) -> dict[str, Any]:
        """One take of one line. It joins the list straight away."""
        end_wall = self._wall(ended)
        record: dict[str, Any] = {
            "id": self._next_id,
            "time": datetime.fromtimestamp(end_wall).isoformat(timespec="milliseconds"),
            "at": round(end_wall, 3),
            "startTimecode": timecode(self._wall(started), self.fps),
            "timecode": timecode(end_wall, self.fps),
            "sentence": sentence.index,
            # Counted from the takes logged, false starts included
            "take": 1 + sum(1 for r in self.results if r["sentence"] == sentence.index),
            "firstWord": sentence.first_raw,
            "lastWord": sentence.last_raw,
            "text": sentence.text,
            "duration": round(max(0.0, ended - started), 3),
            # What was said: by the Pi's rough recogniser until the online
            # transcript replaces it. Word times are ms from the in-point.
            "heard": " ".join(h.word for h in said),
            "words": [[h.word, round((h.start - started) * 1000), round((h.end - started) * 1000)]
                      for h in said],
            "online": "",       # "waiting", "done" or "failed"
            "audio": "",        # its sound, as a file under the takes folder
            "falseStart": false_start,
            "retired": False,   # True once its line has been deleted from the script
            "restarts": restarts,
            "rating": "" if false_start else self._ratings.pop(sentence.index, ""),
            "ratedAt": 0.0,
        }
        if record["rating"]:
            record["ratedAt"] = record["at"]
        self._next_id += 1
        self.results.append(record)
        del self.results[:-KEPT]
        return record

    async def _publish(self, record: dict[str, Any]) -> None:
        kind = "false start" if record["falseStart"] else "take"
        print(f"[TAKE] {kind} {record['take']} {record['text'][:60]!r}"
              + (f" said: {record['heard'][:80]!r}" if record["heard"] else ""))
        self._save()
        await self.notify({"type": "line_verdict", "line": public(record), "action": "log"})

    async def _said_online(self, record: dict[str, Any], offset: float,
                           session: tuple[list[dict[str, Any]], Path | None, Path | None],
                           result: tuple[str, list[tuple[str, int, int]]] | None) -> None:
        """The online transcript of a take has come back (or couldn't be had)."""
        if result is None:
            record["online"] = "failed"
        else:
            text, words = result
            shift = round(offset * 1000)    # the clip began this long after the in-point
            record["heardRough"] = record["heard"]
            record["heard"] = text
            record["words"] = [[w, shift + start, shift + end] for w, start, end in words]
            record["online"] = "done"
            # Cuts were by the number of the rough words: these are other words
            record.pop("cut", None)
            record.pop("cutByHand", None)
            record.pop("tidied", None)
            # The Pi's own recogniser can miss that a line was begun again.
            # The accurate words show it: keep the last go
            cut = last_go(record["text"], [w[0] for w in record["words"]])
            if cut:
                self._keep_last_go(record, cut)
        results, file, cutlist = session
        if results is self.results:
            self._fit_takes()
            if result is not None and self.settings.get("auto_tidy"):
                self._tidy_soon()
        self._save(results, file, cutlist)
        if results is self.results:     # else a new session has begun: the files are right
            await self.notify({"type": "line_updated", "line": public(record)})

    def _keep_last_go(self, record: dict[str, Any], cut: int) -> None:
        """Earlier goes at the line are in this take: start it at the last one."""
        ms = record["words"][cut][1]        # the last go began this long after the in-point
        record["cutGoes"] = " ".join(w[0] for w in record["words"][:cut])
        record["words"] = [[w, start - ms, end - ms] for w, start, end in record["words"][cut:]]
        record["heard"] = " ".join(w[0] for w in record["words"])
        record["duration"] = round(max(0.0, record["duration"] - ms / 1000), 3)
        if "at" in record:
            record["startTimecode"] = timecode(record["at"] - record["duration"], self.fps)
        if record.get("audio"):
            record["audioLead"] = round(record.get("audioLead", 0.0) + ms / 1000, 3)

    # ----------------------------------------------------------------- rating

    async def rate(self, rating: str, record_id: int | None = None) -> dict[str, Any] | None:
        """
        Rate a take good or no good: the given take, else the line just read. Rating it the same again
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
        record["ratedAt"] = round(self.wall(), 3) if record["rating"] else 0.0
        self._save()
        await self.notify({"type": "line_rated", "line": public(record)})
        return record

    # ------------------------------------------------------------------ files

    def lines(self, results: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """
        One entry per line read, in script order: its takes and the one to
        use. Lines since deleted from the script come last (`retired`).
        """
        current = (results is None or results is self.results) and not self.stale
        by_line: dict[int, list[dict[str, Any]]] = {}
        for record in self.results if results is None else results:
            by_line.setdefault(record["sentence"], []).append(record)
        out = []
        for index in sorted(k for k in by_line if k >= 0) + sorted((k for k in by_line if k < 0),
                                                                   reverse=True):
            takes = by_line[index]
            # The line as the script has it now; the takes keep it as it was read
            text = (self.sentences[index].text if current and 0 <= index < len(self.sentences)
                    else takes[-1]["text"])
            best = best_take(takes)
            out.append({"sentence": index, "text": text, "takes": takes, "best": best,
                        "retired": index < 0,
                        # Reworded since it was read: it wants a pickup
                        "retake": current and index >= 0 and needs_retake(text, best),
                        # Flagged in the review, to be read again
                        "redo": bool(best and best.get("redo"))})
        return out

    def cutlist_rows(self, results: list[dict[str, Any]] | None = None) -> list[list[Any]]:
        rows: list[list[Any]] = [["Line", "Script", "Takes", "Use take", "Start TC", "End TC",
                                  "Rating", "Said", "FPS", "Keep"]]
        for number, line in enumerate(self.lines(results), start=1):
            best = line["best"]
            if best is None:
                rows.append([number, line["text"], len(line["takes"]), "", "", "",
                             "REMOVED FROM SCRIPT" if line["retired"] else "NO GOOD TAKE",
                             "", self.fps])
                continue
            rating = "GOOD" if best["rating"] == "good" else "not rated"
            if line["redo"]:
                rating = "FLAGGED FOR REDO"
            if line["retake"]:
                rating = "RETAKE: SCRIPT CHANGED"
            rows.append([number, line["text"], len(line["takes"]), best["take"],
                         best["startTimecode"], best["timecode"],
                         "REMOVED FROM SCRIPT" if line["retired"] else rating,
                         " ".join(kept_words(best)) if best.get("cut") else best["heard"],
                         self.fps, self._keep_column(best)])
        return rows

    def timeline(self) -> dict[str, Any]:
        """
        The read as it stands, for playing back in the remote: the take to
        use of each line, in script order, end to end. Each piece starts
        just before its first word and runs to the cut after the line, with
        its waveform and when each word is said (seconds into the piece).
        """
        pieces = []
        for take, start, end, numbers, skip, total in self._kept_audio():
            lead = take.get("audioLead", 0.0)
            wall = self.file_wall(take)
            pieces.append({
                # When the piece's first moment was said, by the clock (a camera's pictures line up by it)
                "wall": round(wall + start, 3) if wall is not None else None,
                "id": take["id"], "sentence": take["sentence"], "take": take["take"],
                "audio": take["audio"], "from": start, "length": round(end - start, 2),
                "peaks": self._peaks.get(take["id"], [])[int(start * PEAK_RATE):int(end * PEAK_RATE) + 1],
                "words": [[round(lead + take["words"][i][1] / 1000 - start, 2),
                           round(lead + take["words"][i][2] / 1000 - start, 2)] for i in numbers],
                # Where its words sit among those of the take that are kept
                "skip": skip, "total": total,
            })
        return {"rate": PEAK_RATE, "segments": pieces}

    def _spans(self, take: dict[str, Any]) -> list[tuple[float, float, list[int]]]:
        """The pieces of a take that stay: its cuts, and long silences cut short."""
        levels = self._peaks.get(take.get("id"))
        silent = None
        if levels:
            # Quiet next to how loud this take's speech is
            lead = take.get("audioLead", 0.0)
            floor = max(2.0, sorted(levels)[int(len(levels) * 0.9)] * QUIET)

            def silent(a: float, b: float) -> bool:
                part = levels[max(0, int((lead + a) * PEAK_RATE)):int((lead + b) * PEAK_RATE) + 1]
                return bool(part) and sum(1 for v in part if v <= floor) >= 0.85 * len(part)
        try:
            pause = max(0.0, float(self.settings.get("trim_pauses") or 0))
        except (TypeError, ValueError):
            pause = 0.0
        return kept_spans(take, pause, silent)

    def _kept_audio(self) -> list[tuple[dict[str, Any], float, float, list[int], int, int]]:
        """
        What plays, in order: for the take to use of each line, each piece
        kept as (take, start, end in seconds into its sound, its words, how
        many kept words come before it, how many are kept in all).
        """
        out = []
        for line in self.lines():
            take = line["best"]
            if take is None or line["retired"] or not take.get("audio"):
                continue
            lead, length = take.get("audioLead", 0.0), take.get("audioLength", 0.0)
            spans = self._spans(take)
            if not take.get("cut") and len(spans) == 1:
                # Whole: from just before the first word to the cut after the line
                count = len(take["words"])
                out.append((take, public(take)["audioFrom"], length, list(range(count)), 0, count))
                continue
            total, skip, count = sum(len(s[2]) for s in spans), 0, len(take["words"])
            for start, end, numbers in spans:
                a, b = max(0.0, lead + start), min(length, lead + end)
                # Its two ends are where the whole take's would be
                if numbers[0] == 0:
                    a = public(take)["audioFrom"]
                if numbers[-1] == count - 1:
                    b = length
                if b > a:
                    out.append((take, round(a, 2), round(b, 2), numbers, skip, total))
                skip += len(numbers)
        return out

    def edit_xml(self) -> str:
        """The timeline as an edit (FCP7 XML) over the takes' sound files."""
        pieces = []
        for take, start, end, _numbers in self._edit_pieces():
            master = self._master_of(take)
            began = take.get("at", 0.0) - take["duration"] - take.get("audioLead", 0.0)
            piece = {"name": f"Line {take['sentence']} take {take['take']}",
                     "file": Path(take["audio"]).name, "file_seconds": take.get("audioLength", 0.0),
                     "sample_rate": take.get("audioRate", 48000), "start": start, "end": end}
            if master is not None:
                # A cut into the run's long recording: the same length, with room to pull either end out
                began = master["started"]
                first = max(0.0, round((take["masterAt"] + start) * self.fps) / self.fps)
                piece.update({"file": master["path"].name, "file_seconds": master["seconds"],
                              "sample_rate": master["rate"], "depth": master.get("bits", 32), "start": first, "end": first + end - start})
            clock = datetime.fromtimestamp(began)
            piece["file_tc"] = clock.hour * 3600 + clock.minute * 60 + clock.second + clock.microsecond / 1e6
            pieces.append(piece)
        name = self.cutlist.stem.replace("cutlist_", "autocue_") if self.cutlist else "autocue"
        return edl.xmeml(name, self.fps, pieces)

    def _edit_pieces(self) -> list[tuple[dict[str, Any], float, float, list[int]]]:
        """What plays, each piece cut on a frame, as an edit has it."""
        def on_frame(seconds: float) -> float:
            return round(seconds * self.fps) / self.fps
        return [(take, on_frame(start), on_frame(end), numbers)
                for take, start, end, numbers, _skip, _total in self._kept_audio()]

    def edit_subtitles(self) -> str:
        """SRT timed to the edit: the pieces end to end, as the XML lays them out."""
        pieces = []
        for take, start, end, numbers in self._edit_pieces():
            lead = take.get("audioLead", 0.0) - start
            pieces.append({"duration": end - start, "words": [
                [take["words"][i][0], round((lead + take["words"][i][1] / 1000) * 1000),
                 round((lead + take["words"][i][2] / 1000) * 1000)] for i in numbers]})
        return subtitles.srt(pieces)

    def edit_files(self) -> list[Path]:
        """The sound files the edit uses: the runs' masters, and a take's own file where it is in none."""
        files: list[Path] = []
        for take, *_ in self._kept_audio():
            master = self._master_of(take)
            path = master["path"] if master is not None else self.audio_file(take["id"])
            if path is not None and path not in files:
                files.append(path)
        # Every run with a take in it goes, used or not: the synced timeline lays them all out
        for record in self.results:
            master = self._master_of(record)
            if master is not None and master["path"] not in files:
                files.append(master["path"])
        return files

    def voiceover_plan(self) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], int]:
        """
        The audio-mode edit as voiceover.make takes it: the cuts into the
        runs (each on a frame of the run, as the video edit cuts them), the
        runs by file name with their clean files and a label for each take,
        and how many pieces had no run to cut into (left out).
        """
        from .cleaning import breaths_of, clean_path
        from .enhance import enhanced_path
        runs: dict[str, dict[str, Any]] = {}

        def run_of(take: dict[str, Any]) -> dict[str, Any] | None:
            master = self._master_of(take)
            if master is None:
                return None
            key = master["path"].name
            if key not in runs:
                clock = datetime.fromtimestamp(master["started"])
                clean, enhanced = clean_path(master["path"]), enhanced_path(master["path"])
                breaths, how = breaths_of(master["path"])
                runs[key] = {"path": master["path"], "clean": clean if clean.is_file() else None,
                             "enhanced": enhanced if enhanced.is_file() else None,
                             "breaths": breaths, "breaths_how": how,
                             "seconds": master["seconds"], "rate": master["rate"], "bits": master.get("bits", 32),
                             "tc": clock.hour * 3600 + clock.minute * 60 + clock.second + clock.microsecond / 1e6,
                             "takes": []}
            return runs[key]
        cuts, missing = [], 0
        for take, start, end, _numbers in self._edit_pieces():
            run = run_of(take)
            if run is None:
                missing += 1
                continue
            if round((end - start) * self.fps) <= 0:
                continue
            first = max(0.0, round((take["masterAt"] + start) * self.fps) / self.fps)
            cuts.append({"run": run["path"].name, "name": f"Line {take['sentence']} take {take['take']}",
                         "start": first, "seconds": end - start})
        # Every take of every run is marked on the Takes timeline, used or not
        for record in sorted(self.results, key=lambda r: r.get("id", 0)):
            run = run_of(record)
            if run is None or record.get("sentence", 0) < 0:
                continue
            how = (" false start" if record.get("falseStart") else " good" if record.get("rating") == "good"
                   else " no good" if record.get("rating") == "bad" else "")
            run["takes"].append({"label": f"L{record['sentence']} T{record['take']}{how}",
                                 "at": record["masterAt"] + record.get("audioLead", 0.0)})
        return cuts, runs, missing

    def edit_pieces(self) -> list[dict[str, Any]]:
        """The edit as numbers, for a tool that puts pictures to it: each piece by its take, in seconds."""
        out, at = [], 0.0
        for take, start, end, _numbers in self._edit_pieces():
            if round((end - start) * self.fps) <= 0:
                continue
            out.append({"take": take["id"], "name": f"Line {take['sentence']} take {take['take']}",
                        "at": round(at, 4), "start": round(start, 4), "seconds": round(end - start, 4)})
            at += end - start
        return out

    async def trim(self, record_id: int, cut: list[Any]) -> dict[str, Any] | None:
        """
        Cut words out of a take (by number; an empty list puts them all
        back). The take stays the take: its sound, the subtitles and the
        edit just leave those words out.
        """
        record = next((r for r in self.results if r["id"] == record_id), None)
        if record is None or not record.get("words"):
            return None
        count = len(record["words"])
        record["cut"] = sorted({i for i in cut if isinstance(i, int) and 0 <= i < count})
        record["cutByHand"] = list(record["cut"])
        self._fit_takes()       # words the script itself leaves out stay out
        self._save()
        await self.notify({"type": "line_updated", "line": public(record)})
        return record

    def _tidy_soon(self) -> None:
        """Tidy by itself, a moment after accurate words arrive (several lines' worth go in one pass)."""
        from .director import key_saved
        if self._tidy_task is not None or not (
                key_saved(self.director.key_file) or self.director._client is not None):
            return

        async def run() -> None:
            try:
                await asyncio.sleep(self.tidy_wait)
                self._tidy_task = None      # words arriving from here on get the next pass
                await self.tidy()
            finally:
                self._tidy_task = None
        self._tidy_task = asyncio.ensure_future(run())

    async def use(self, record_id: object) -> dict[str, Any] | None:
        """
        Use this take of its line, chosen by hand over the others (until
        the line is read again).
        """
        record = next((r for r in self.results if r["id"] == record_id), None)
        if record is None or record.get("falseStart"):
            return None
        for other in self.results:
            if other["sentence"] == record["sentence"] and other.get("rating") == "good":
                other["rating"], other["ratedAt"] = "", 0.0
        record["rating"], record["ratedAt"] = "good", round(self.wall(), 3)
        self._save()
        return record

    async def tidy(self) -> dict[str, Any]:
        """
        Have Claude go through the read: for the take to use of each line
        that was not said as written, the repeated starts and stumbles in
        its accurate transcript are cut, the last go kept. The cuts are as
        if made by hand in the transcript (the scissors tag puts them back).
        Each line is asked about once. Returns what was done.
        """
        todo, rough = [], 0
        for line in self.lines():
            take = line["best"]
            if take is None or line["retired"] or self.stale or take.get("tidied") or not take.get("words"):
                continue
            if take.get("online") != "done":
                rough += 1      # only the accurate words are sure enough to cut by
                continue
            gone = set(take.get("cut") or [])
            kept = [(i, str(w[0])) for i, w in enumerate(take["words"]) if i not in gone]
            if len(kept) < 3 or said_keys(" ".join(w for _, w in kept)) == said_keys(line["text"]):
                continue        # said as written: nothing to ask
            todo.append((line["text"], take, kept))
        done = {"asked": len(todo), "lines": 0, "words": 0, "failed": 0, "rough": rough, "error": ""}
        if not todo:
            return done
        self.director.set_script(self._text)
        gate = asyncio.Semaphore(4)

        async def ask(text: str, kept: list[tuple[int, str]]) -> list[int] | None:
            async with gate:
                return await self.director.tidy(text, [w for _, w in kept])
        answers = await asyncio.gather(*(ask(text, kept) for text, _take, kept in todo))
        changed: list[dict[str, Any]] = []
        for (_text, take, kept), answer in zip(todo, answers, strict=True):
            if answer is None:
                done["failed"] += 1
                done["error"] = done["error"] or self.director.detail
                continue
            if not any(take is r for r in self.results):
                continue        # another recording was opened meanwhile
            take["tidied"] = True
            if answer:
                new = {kept[k][0] for k in answer}
                take["cutByHand"] = sorted(set(by_hand(take)) | new)
                take["cut"] = sorted(set(take.get("cut") or []) | new)
                done["lines"] += 1
                done["words"] += len(new)
                changed.append(take)
        self._fit_takes()
        self._save()
        for take in changed:
            await self.notify({"type": "line_updated", "line": public(take)})
        return done

    def _keep_column(self, take: dict[str, Any]) -> str:
        """For a take with words cut out: the timecodes of the pieces to keep."""
        spans = self._spans(take)
        if not take.get("cut") and len(spans) == 1:
            return ""
        began = take.get("at", 0.0) - take["duration"]
        return "; ".join(f"{timecode(began + a, self.fps)}-{timecode(began + b, self.fps)}"
                         for a, b, _ in spans) or "NOTHING (all cut)"

    def subtitles(self) -> str:
        """SRT for the takes in the cut list, cut back to back in script order."""
        return subtitles.srt([trimmed(line["best"], self._spans(line["best"])) for line in self.lines()
                              if line["best"] and not line["retired"]])

    def _save(self, results: list[dict[str, Any]] | None = None, file: Path | None = None,
              cutlist: Path | None = None) -> None:
        """Rewrite both files: they are small, and a rating can change any row."""
        if results is None:
            results, file, cutlist = self.results, self.file, self.cutlist
        if file is None or cutlist is None or not results:
            return
        # What goes in each file is settled here and now; putting it on the drive may wait its turn
        table = io.StringIO(newline="")
        csv.writer(table).writerows(self.cutlist_rows(results))
        files: list[tuple[Path, str, str, str | None]] = [
            (file, "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in results), "utf-8", "\n"),
            (cutlist, table.getvalue(), "utf-8-sig", "")]
        if results is self.results and not self.stale:
            # What it is a recording of, so it can be opened again
            about = {"version": 1, "name": self.script_name or "Untitled", "script": self.script_ref,
                     "text": self._text, "updated": self.wall(), "takes": len(results),
                     "lines": len({r["sentence"] for r in results if r["sentence"] >= 0}),
                     "fps": 25, "mode": self.mode, "profile": self.profile, **self.recorder, "events": self.events, "masters": self.masters,
                     "files": {"lines": self.file.name if self.file else None,
                               "cutlist": self.cutlist.name if self.cutlist else None,
                               "audio": self.audio_dir.name + "/" if self.audio_dir else None}}
            files.append((self.out_dir / f"session_{self.stamp}.json",
                          json.dumps(about, ensure_ascii=False), "utf-8", None))
        self._write(files)

    def _write(self, files: list[tuple[Path, str, str, str | None]]) -> None:
        folder = self.out_dir

        def work() -> None:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                for path, text, encoding, newline in files:
                    write_safely(path, text, encoding, newline)
            except OSError as e:
                print(f"[TAKE] couldn't write the log: {e}")
        if not self.write_in_thread:
            work()
            return
        if self._writer is None:
            self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="takes-log")
        self._written = self._writer.submit(work)

    def settle(self) -> None:
        """Wait until everything saved so far is on the drive (at once, unless a write is in hand)."""
        written, self._written = self._written, None
        if written is not None:
            try:
                written.result(timeout=30)
            except Exception as e:  # noqa: BLE001 - the write has said what went wrong
                print(f"[TAKE] the log was not written: {e}")

    async def settled(self) -> None:
        """The same, without holding the main loop up."""
        if self._written is not None and not self._written.done():
            await asyncio.to_thread(self.settle)
        else:
            self.settle()

    # ------------------------------------------------------------- recordings
    # A recording is the takes of one script: lines_<stamp>.jsonl, the cut
    # list, the sound in audio_<stamp>/ and session_<stamp>.json (which
    # script, and its text). It stays open across Stop and Start, is put
    # away when another script is loaded and comes back with its script.

    @property
    def stamp(self) -> str | None:
        return self.file.stem[len("lines_"):] if self.file else None

    def read_recording(self, stamp: object) -> dict[str, Any] | None:
        """What a recording is of (with the script's text), or None if there is none."""
        if not isinstance(stamp, str) or not STAMP.match(stamp):
            return None
        self.settle()
        try:
            about = json.loads((self.out_dir / f"session_{stamp}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(about, dict) or not (self.out_dir / f"lines_{stamp}.jsonl").exists():
            return None
        return about

    def speech_in_runs(self, stamp: object) -> dict[str, list[tuple[float, float]]]:
        """
        When speech was heard in each run of a recording, in seconds into
        the run, by the run's file as the takes name it
        (`audio_<stamp>/run_...wav`): every word with its times, for the
        sound cleaning to find the gaps between words. A take with no
        words written down counts as speech from its in-point for as long
        as it lasted. A run none of whose takes has words is left out (the
        cleaning then goes by the level).
        """
        spans: dict[str, list[tuple[float, float]]] = {}
        worded: set[str] = set()
        for take in self._takes_of(stamp):
            run, at = take.get("master"), take.get("masterAt")
            if not isinstance(run, str) or not isinstance(at, (int, float)):
                continue
            base = float(at) + float(take.get("audioLead") or 0.0)
            said = [w for w in take.get("words") or [] if isinstance(w, (list, tuple)) and len(w) >= 3
                    and isinstance(w[1], (int, float)) and isinstance(w[2], (int, float))]
            if said:
                worded.add(run)
                spans.setdefault(run, []).extend((base + w[1] / 1000, base + w[2] / 1000) for w in said)
            elif isinstance(take.get("duration"), (int, float)) and take["duration"] > 0:
                spans.setdefault(run, []).append((base, base + float(take["duration"])))
        return {run: sorted(found) for run, found in spans.items() if run in worded}

    def _takes_of(self, stamp: object) -> list[dict[str, Any]]:
        """A recording's takes: those in hand if it is open, else from its take log (damaged lines left out)."""
        if not isinstance(stamp, str) or not STAMP.match(stamp):
            return []
        if stamp == self.stamp:
            self.settle()
            return list(self.results)
        if self.read_recording(stamp) is None:
            return []
        try:
            lines = (self.out_dir / f"lines_{stamp}.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        takes = []
        for line in lines:
            with contextlib.suppress(ValueError):
                take = json.loads(line)
                if isinstance(take, dict):
                    takes.append(take)
        return takes

    def lines_in_runs(self, stamp: object) -> dict[str, list[tuple[float, int]]]:
        """
        Where each take's line begins in its run (seconds) and how many
        words the line has, by run: for keeping the breath before a long
        line as it is.
        """
        out: dict[str, list[tuple[float, int]]] = {}
        for take in self._takes_of(stamp):
            run, at = take.get("master"), take.get("masterAt")
            if not isinstance(run, str) or not isinstance(at, (int, float)):
                continue
            words = len(str(take.get("text") or "").split()) or len(take.get("words") or [])
            out.setdefault(run, []).append((float(at) + float(take.get("audioLead") or 0.0), words))
        return {run: sorted(found) for run, found in out.items()}

    def note_breaths(self, stamp: object, run: str, breaths: list[list[float]], how: str = "") -> bool:
        """
        Keep where a run's breaths are (seconds) in its entry in the
        recording's session file, for the edit to mark them. Returns
        whether the run was found.
        """
        if not isinstance(stamp, str) or not STAMP.match(stamp):
            return False
        spans = [[float(a), float(b)] for a, b in breaths]
        if stamp == self.stamp:
            entry = next((m for m in self.masters if m.get("file") == run), None)
            if entry is None:
                return False
            entry["breaths"], entry["breathsHow"] = spans, how
            self._save()
            return True
        about = self.read_recording(stamp)
        if about is None:
            return False
        entry = next((m for m in about.get("masters") or [] if isinstance(m, dict) and m.get("file") == run), None)
        if entry is None:
            return False
        entry["breaths"], entry["breathsHow"] = spans, how
        try:
            write_safely(self.out_dir / f"session_{stamp}.json", json.dumps(about, ensure_ascii=False), "utf-8", None)
        except OSError as e:
            print(f"[TAKE] couldn't keep the breaths of {run}: {e}")
            return False
        return True

    def recordings(self) -> list[dict[str, Any]]:
        """Every recording that can be opened, the latest first."""
        self.settle()
        # What a write cut off by the power left behind: the file it was replacing is whole
        clear_parts(self.out_dir, ("session_*.json", "lines_*.jsonl", "cutlist_*.csv"))
        out = []
        for path in self.out_dir.glob("session_*.json"):
            stamp = path.stem[len("session_"):]
            about = self.read_recording(stamp)
            if about is None:
                continue
            out.append({"stamp": stamp, "name": str(about.get("name") or "Untitled"),
                        "script": about.get("script"), "updated": about.get("updated") or 0,
                        "lines": about.get("lines") or 0, "takes": about.get("takes") or 0,
                        "mode": "audio" if about.get("mode") in ("audio", "voiceover") else "video",
                        "sound": (self.out_dir / f"audio_{stamp}").is_dir(),
                        "current": bool(self.results) and stamp == self.stamp})
        return sorted(out, key=lambda r: r["updated"], reverse=True)

    def find_recording(self, ref: dict[str, str] | None) -> str | None:
        """The latest recording of a script file."""
        if not ref:
            return None
        return next((r["stamp"] for r in self.recordings() if r["script"] == ref), None)

    def close(self) -> None:
        """Put the recording in hand away (it is on disk): nothing is open."""
        heard_to, sent_to = self._cursor, self._clip_from
        self.results = []
        self.events = []
        self.masters = []
        self._peaks = {}
        self.file = self.cutlist = self.audio_dir = None
        self.stale = False
        self.in_session = False
        self._next_id = 1
        self._text = self._latest_text
        self._clear_progress()
        self._cursor, self._clip_from = heard_to, sent_to

    def adopt(self, stamp: str) -> bool:
        """
        Open a recording: its takes become the takes in hand. The script
        it was made of must be set first (read_recording has its text), so
        that the takes sit on their lines.
        """
        about = self.read_recording(stamp)
        if about is None:
            return False
        try:
            lines = (self.out_dir / f"lines_{stamp}.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return False
        # A line cut short (the power went while an older version wrote it) is left out: the rest is kept
        results = []
        for line in lines:
            if line.strip():
                try:
                    results.append(json.loads(line))
                except ValueError:
                    print(f"[TAKE] lines_{stamp}.jsonl: a damaged line was left out")
        self.close()
        self.events = [e for e in about.get("events") or [] if isinstance(e, dict)]
        self.masters = [m for m in about.get("masters") or [] if isinstance(m, dict) and m.get("file")]
        self.results = [r for r in results if isinstance(r, dict) and "id" in r and "sentence" in r]
        self.file = self.out_dir / f"lines_{stamp}.jsonl"
        self.cutlist = self.out_dir / f"cutlist_{stamp}.csv"
        self.audio_dir = self.out_dir / f"audio_{stamp}"
        self._next_id = max((r["id"] for r in self.results), default=0) + 1
        import wave
        for record in self.results:
            path = self.audio_file(record["id"])
            if path is None:
                continue
            try:
                with wave.open(str(path), "rb") as sound:
                    self._peaks[record["id"]] = peaks(sound.readframes(sound.getnframes()), sound.getframerate())
            except (OSError, EOFError, wave.Error):
                pass
        return True

    def delete_recording(self, stamp: object) -> bool:
        """Remove a recording from the disk: its takes, cut list and sound."""
        if self.read_recording(stamp) is None:
            return False
        try:
            about = json.loads((self.out_dir / f"session_{stamp}.json").read_text(encoding="utf-8"))
            events = [e for e in about.get("events") or [] if isinstance(e, dict)]
        except (OSError, ValueError, AttributeError):
            events = []
        if stamp == self.stamp:
            self.close()
        for clip in self.clips(events):         # the video the Pi recorded goes with it
            name = Path(clip["file"]).name
            if re.fullmatch(r"usb_[0-9_-]+[.]mov", name):
                (self.clips_dir / name).unlink(missing_ok=True)
                (self.clips_dir / name).with_suffix(".mkv").unlink(missing_ok=True)
        for name in (f"session_{stamp}.json", f"lines_{stamp}.jsonl", f"cutlist_{stamp}.csv",
                     f"autocue_{stamp}.zip"):
            (self.out_dir / name).unlink(missing_ok=True)
        shutil.rmtree(self.out_dir / f"audio_{stamp}", ignore_errors=True)
        return True

    def rename_ref(self, old: dict[str, str], new: dict[str, str], name: str) -> None:
        """A script file was renamed: its recordings go with it."""
        self.settle()
        for path in self.out_dir.glob("session_*.json"):
            try:
                about = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(about, dict) and about.get("script") == old:
                    about["script"], about["name"] = new, name
                    write_safely(path, json.dumps(about, ensure_ascii=False))
            except (OSError, ValueError):
                continue
