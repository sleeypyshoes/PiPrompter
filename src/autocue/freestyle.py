"""
Freestyle: an unscripted shoot. The cameras roll through multicam and the
prompter records the microphone whole, with no script on screen. Afterwards
the transcript of what was said (AssemblyAI's words, or the Pi's rough ones
without it) is cut into lines here, and the lines become a script of their
own: one take each, sitting in the recording's mic track. From there it is
a recording like any other: the Said view, the scissors, Tidy, cleaning,
subtitles and the edit.

Marks: the presenter (X on the controller), anyone on the remote, or the
remote's live captions ("that went wrong") mark a moment. A mark ends the
line it falls in; that line is left out of the edit (rated no good) until
someone says otherwise, and Tidy is told about it.

Everything here works on plain numbers (seconds into the mic track), so it
can be tested without a microphone.
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np
import numpy.typing as npt

from .judge import _ends_sentence

Word = tuple[str, float, float]     # text, start and end in seconds of the mic track

PAUSE = 0.8         # seconds of silence that end a line
LONG = 2.0          # a line this far from the next is never joined to it
MOST = 30           # words a line at most (the script's sentences stop at 60)
SOFT = 16           # from this many words, a comma ends a line too
LEAST = 3           # a line with fewer words joins the next one
LEAD = 0.25         # seconds of sound kept before a line's first word, in its take
TAIL = 0.35         # and after its last


def shape(words: list[Word], marks: list[float] | tuple[float, ...] = (),
          pause: float = PAUSE) -> list[dict[str, Any]]:
    """
    Cut the words said into lines: at the end of a sentence, a pause, a
    mark, or when a line runs long. Each line is {"words", "start", "end",
    "marked"}; a marked line is the one a mark fell in (or just after).
    """
    words = [w for w in words if str(w[0]).strip()]
    marks = sorted(m for m in marks if m is not None)
    lines: list[dict[str, Any]] = []
    current: list[Word] = []
    m = 0

    def close() -> None:
        if current:
            lines.append({"words": list(current), "start": current[0][1], "end": current[-1][2], "marked": False})
            current.clear()

    for word in words:
        while m < len(marks) and marks[m] <= word[1]:
            close()     # the words before the mark are the attempt that went wrong
            if lines:
                lines[-1]["marked"] = True
            m += 1
        if current and word[1] - current[-1][2] >= pause:
            close()
        current.append(word)
        text = str(word[0])
        if (_ends_sentence(text) or len(current) >= MOST
                or (len(current) >= SOFT and text.endswith((",", ";", ":")))):
            close()
    close()
    if m < len(marks) and lines:
        lines[-1]["marked"] = True
    return _join_short(lines)


def _join_short(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A line of a word or two ("Right.", "So") goes with the line after it, if that follows straight on."""
    out: list[dict[str, Any]] = []
    held: dict[str, Any] | None = None
    for line in lines:
        if held is not None:
            if line["start"] - held["end"] < LONG and len(held["words"]) + len(line["words"]) <= MOST:
                line = {"words": held["words"] + line["words"], "start": held["start"], "end": line["end"],
                        "marked": line["marked"]}
            else:
                out.append(held)
            held = None
        if len(line["words"]) < LEAST and not line["marked"]:
            held = line
        else:
            out.append(line)
    if held is not None:
        if out and held["start"] - out[-1]["end"] < LONG and not out[-1]["marked"] \
                and len(out[-1]["words"]) + len(held["words"]) <= MOST:
            last = out[-1]
            out[-1] = {"words": last["words"] + held["words"], "start": last["start"], "end": held["end"],
                       "marked": held["marked"]}
        else:
            out.append(held)
    return out


_MARKDOWN = re.compile(r"([\\`*_{}\[\]<>#|~])")


def line_text(words: list[Word]) -> str:
    """
    A line as it goes in the script: the words as said, a capital to start,
    and a full stop at the end if it has none (the script's sentences end
    only there). Nothing inside it may end a sentence or be read as Markdown.
    """
    said = [str(w[0]).strip() for w in words if str(w[0]).strip()]
    if not said:
        return ""
    for i, word in enumerate(said[:-1]):
        while _ends_sentence(word) and len(word) > 1:
            word = word[:-1]
        said[i] = word
    said[0] = said[0][:1].upper() + said[0][1:]
    if not _ends_sentence(said[-1]):
        said[-1] = said[-1].rstrip(",;:-") + "."
    text = _MARKDOWN.sub(r"\\\1", " ".join(said))
    # A line that starts like a list ("1." or "-") would be one
    return re.sub(r"^(\d+)\.", r"\1\\.", text) if not text.startswith("-") else "\\" + text


def body_of(lines: list[dict[str, Any]]) -> str:
    """Each line as a paragraph of its own (no heading)."""
    return "\n\n".join(t for t in (line_text(line["words"]) for line in lines) if t)


def script_of(lines: list[dict[str, Any]], title: str) -> str:
    """The lines as a script: a heading, then each line as a paragraph of its own."""
    return f"# {title}\n\n" + body_of(lines) + "\n"


def sentences_for(lines: list[dict[str, Any]], sentences: list[Any]) -> list[int | None]:
    """Which of the script's sentences each line became (None for a line that left no words)."""
    spoken = [s for s in sentences if not getattr(s, "header", False)]
    kept = [i for i, line in enumerate(lines) if line_text(line["words"])]
    out: list[int | None] = [None] * len(lines)
    if len(spoken) == len(kept):
        for i, sentence in zip(kept, spoken, strict=True):
            out[i] = sentence.index
        return out
    # Not one for one (it should be): by order, as far as they go
    for i, sentence in zip(kept, spoken, strict=False):
        out[i] = sentence.index
    return out


def to_16k(rate: int, samples: npt.NDArray[np.float32]) -> bytes:
    """A mic track (float, any rate) as 16-bit at 16 kHz, mono: what the online transcript is sent."""
    if not len(samples):
        return b""
    if rate % 16000 == 0:
        step = rate // 16000
        usable = len(samples) // step * step
        out = samples[:usable].reshape(-1, step).mean(axis=1)
    else:
        at = np.arange(0, len(samples) / rate, 1 / 16000)
        out = np.interp(at, np.arange(len(samples)) / rate, samples)
    return (np.clip(out, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def captions(words: list[Word], now: float, keep: float = 30.0, pause: float = PAUSE) -> list[dict[str, Any]]:
    """
    The words heard lately, in phrases (cut at pauses), for the live captions:
    [{"at": seconds, "end": seconds, "text"}], oldest first.
    """
    recent = [w for w in words if w[2] >= now - keep]
    out: list[dict[str, Any]] = []
    for word in recent:
        if out and word[1] - out[-1]["end"] < pause and len(out[-1]["text"].split()) < 14:
            out[-1]["text"] += " " + str(word[0])
            out[-1]["end"] = word[2]
        else:
            out.append({"at": round(word[1], 2), "end": word[2], "text": str(word[0])})
    for phrase in out:
        phrase["end"] = round(phrase["end"], 2)
    return out
