"""
The names and product words somebody has given, to be spelt their way in
every transcript: "PiPrompter Pro", where a recogniser writes "Pi Prompter
Pro". The online one is told them before it listens; whatever comes back from
any of them is then put right here, where it sounds just the same.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

MOST = 60               # of them
LONGEST = 60            # letters in one
WORDS = 6               # and words, which is as long as AssemblyAI takes


def parse(given: object) -> list[str]:
    """What was typed, with commas or on lines of their own, as a list. Raises ValueError, in words, for more than fits."""
    if isinstance(given, str):
        given = re.split(r"[,;\n]", given)
    if not isinstance(given, (list, tuple)):
        raise ValueError("Give the names with commas between them")
    out: list[str] = []
    for one in given:
        name = " ".join(str(one).split())
        if not key(name) or any(key(name) == key(x) for x in out):
            continue
        if len(name) > LONGEST or len(name.split()) > WORDS:
            raise ValueError(f"“{name[:30]}…” is too long: a name is {WORDS} words at most")
        out.append(name)
    if len(out) > MOST:
        raise ValueError(f"That is {len(out)} names: {MOST} fit")
    return out


def key(text: str) -> str:
    """Letters and figures only, so that spaces, capitals and hyphens make no difference."""
    return "".join(c for c in text.lower() if c.isalnum())


def spelt(words: Sequence[Sequence[Any]], names: Iterable[str]) -> list[tuple[Any, ...]]:
    """
    The words, [text, from, until, ...] each, with the names among them as they are to be written. A name takes the time of the words
    it stands for, and keeps the comma or full stop after them, and the 's.
    """
    known = {key(n): n.split() for n in names}
    out: list[tuple[Any, ...]] = [tuple(w) for w in words]
    if not known:
        return out
    longest = max(map(len, known))
    i = 0
    while i < len(out):
        best, said = 0, ""
        for j in range(i, len(out)):
            said += key(_bare(str(out[j][0])))
            if len(said) > longest:
                break
            if said in known:
                best, name = j + 1, known[said]
            if re.search(r"[.!?,;:]$", str(out[j][0])):
                break               # a name doesn't go on over the end of a sentence
        if not best:
            i += 1
            continue
        first, last = out[i], out[best - 1]
        before = re.match(r"^\W*", str(first[0]))
        after = str(last[0])[len(_bare(str(last[0]))):]
        texts = list(name)
        texts[0], texts[-1] = (before[0] if before else "") + texts[0], texts[-1] + after
        if len(texts) == best - i:
            out[i:best] = [(t, *w[1:]) for t, w in zip(texts, out[i:best], strict=True)]
        else:
            step = (last[2] - first[1]) / len(texts)
            whole = isinstance(first[1], int)
            at = [first[1] + n * step for n in range(len(texts))] + [last[2]]
            at = [round(x) for x in at] if whole else [round(x, 3) for x in at]
            out[i:best] = [(t, at[n], at[n + 1], *first[3:]) for n, t in enumerate(texts)]
        i += len(texts)
    return out


def _bare(word: str) -> str:
    """Without what follows the name itself: punctuation, and the 's."""
    return re.sub(r"(?:['\u2019]s)?\W*$", "", word)
