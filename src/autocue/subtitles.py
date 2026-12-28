"""
Subtitles (SRT) from the words of the takes to use.

Each take carries its words with times measured from the take's in-point.
The subtitles are timed for those takes cut back to back in script order,
at the in and out points the cut list gives: build the edit from the cut
list and they line up.
"""

from __future__ import annotations

from typing import Any

FILLERS = frozenset({"um", "uh", "er", "erm", "ah", "mm", "hmm", "uhm"})
LINE = 42           # characters on a line
MAX_CHARS = 2 * LINE
GAP = 0.7           # seconds of silence that end a subtitle
LINGER = 0.25       # seconds a subtitle stays after its last word
EDGE = 0.3          # seconds outside the in and out points a word may sit

Cue = tuple[float, float, str]      # start, end (seconds), text


def without_fillers(text: str) -> str:
    """What was said, its ums and uhs left out: nobody wants to read those."""
    return " ".join(w for w in text.split() if _bare(w) not in FILLERS)


def _bare(word: str) -> str:
    return "".join(c for c in word.lower() if c.isalnum())


def cues(words: list[tuple[str, float, float]]) -> list[Cue]:
    """Group timed words (text, start, end in seconds) into subtitles."""
    out: list[Cue] = []
    current: list[tuple[str, float, float]] = []

    def close() -> None:
        if current:
            out.append((current[0][1], current[-1][2] + LINGER,
                        " ".join(w for w, _, _ in current)))
            current.clear()

    for word, start, end in words:
        if _bare(word) in FILLERS or not _bare(word):
            continue
        if current:
            length = sum(len(w) + 1 for w, _, _ in current)
            ended = current[-1][0][-1:] in ".?!"
            if (start - current[-1][2] > GAP or length + len(word) > MAX_CHARS
                    or (ended and length >= LINE // 2)):
                close()
        current.append((word, start, max(end, start)))
    close()
    # A subtitle never runs into the next one
    return [(s, min(e, out[i + 1][0]) if i + 1 < len(out) else e, t)
            for i, (s, e, t) in enumerate(out)]


def two_lines(text: str) -> str:
    """Break a long subtitle near its middle."""
    if len(text) <= LINE:
        return text
    spaces = [i for i, c in enumerate(text) if c == " "]
    if not spaces:
        return text
    middle = min(spaces, key=lambda i: abs(i - len(text) / 2))
    return text[:middle] + "\n" + text[middle + 1:]


def stamp(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def srt(takes: list[dict[str, Any]]) -> str:
    """
    The takes to use, in order. Each needs `duration` (seconds) and `words`
    ([text, start ms, end ms] from the in-point); words said outside the in
    and out points (an ad-lib on the way in) are left out, as the cut is.
    """
    rows: list[Cue] = []
    offset = 0.0
    for take in takes:
        duration = float(take.get("duration") or 0.0)
        inside = [(str(w), s / 1000, e / 1000) for w, s, e in take.get("words") or []
                  if s / 1000 >= -EDGE and s / 1000 <= duration]
        for start, end, text in cues(inside):
            start, end = max(0.0, start), min(end, duration + EDGE)
            if end <= start:
                continue
            rows.append((offset + start, offset + end, text))
        offset += duration
    blocks = []
    for i, (start, end, text) in enumerate(rows):
        if i + 1 < len(rows):
            end = min(end, rows[i + 1][0])      # nor into the first of the next take
        if end > start:
            blocks.append(f"{len(blocks) + 1}\n{stamp(start)} --> {stamp(end)}\n{two_lines(text)}\n")
    return "\n".join(blocks)
