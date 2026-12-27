"""
Words in another language. The recogniser knows English only: it hears "el camino nunca termina" as whatever English sounds like it, so
the words themselves can't be looked for and the prompter used to stand still on them (27 December 2026, the end of an outro).

Which words those are is marked in the script, "[language: Spanish]" up to the end of the paragraph or "[language: English]",
or spotted: several words together that the recogniser doesn't have, or that are common ones of another language. The place
finder takes anything said there for them (place.py), and the follower goes on when they were spoken for long enough (follow.py).

One or two such words in an English sentence need nothing: the words around them are enough.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .script_parser import ParsedScript

LEAST = 3           # words together, before they are taken for another language
MOSTLY = 0.6        # so much of the stretch must be: the rest are names, or words that English has too
ENGLISH = ("english", "off", "end")
# Common words of Spanish, Portuguese, French, Italian, German, Dutch, Welsh, Turkish, Urdu, Hindi and Punjabi in Latin letters.
# None is an English word anybody would write three of
COMMON = frozenset(["el", "la", "los", "las", "del", "que", "es", "un", "una", "unos", "unas", "por", "para", "con", "en", "mi", "tu", "su", "al", "lo", "se", "yo", "ella", "nosotros", "muy", "pero", "como", "esta", "este", "hola", "gracias", "amigos", "todo", "todos", "eu", "ele", "ela", "voce", "nao", "sao", "uma", "dos", "das", "obrigado", "muito", "le", "les", "je", "il", "elle", "nous", "vous", "et", "est", "sont", "pas", "une", "du", "au", "aux", "ce", "cette", "dans", "sur", "avec", "pour", "mais", "ou", "qui", "ne", "bonjour", "merci", "tout", "tous", "monde", "suis", "gli", "che", "di", "della", "delle", "sono", "non", "per", "ciao", "grazie", "tutti", "buongiorno", "der", "das", "dem", "den", "ein", "eine", "einen", "ich", "bin", "ist", "sind", "und", "nicht", "wir", "sie", "zu", "mit", "auf", "von", "fur", "aber", "guten", "meine", "het", "een", "ik", "niet", "wij", "zijn", "van", "voor", "maar", "dank", "yn", "mae", "dw", "rwy", "diolch", "bore", "croeso", "cymru", "bir", "ve", "bu", "bana", "merhaba", "icin", "aap", "hum", "hai", "hain", "mein", "kya", "aur", "ko", "ka", "ki", "ke", "se", "nahi", "bhai", "dosto", "shukriya", "tusi", "assalamu", "alaikum", "salaam"])


def _bare(text: str) -> str:
    return re.sub(r"^[^\w]+|[^\w]+$", "", text.lower().replace("’", "'"))


def _kind(text: str, knows: Callable[[str], bool] | None) -> str:
    """"unknown" to the recogniser, "common" in another language, or "" for anything else."""
    word = _bare(text)
    if not word or any(c.isdigit() for c in word):
        return ""
    if word in COMMON:
        return "common"
    parts = [p for p in re.split(r"[-–—/]", word) if p]
    if knows is None:
        return "unknown" if any(ord(c) > 127 and c.isalpha() for c in word) else ""
    base = [p[:-2] if p.endswith("'s") else p for p in parts]
    return "unknown" if any(len(b) > 1 and not knows(p) and not knows(b) for p, b in zip(parts, base, strict=True)) else ""


def other_words(parsed: ParsedScript, knows: Callable[[str], bool] | None = None) -> set[int]:
    """
    The words on the screen (their numbers) that are in another language. knows: whether the recogniser has a word; without
    it only marks, accents and the common words can tell.
    """
    from .place import SMALL
    tokens: list[Any] = parsed.raw_tokens
    found: set[int] = set()
    english: set[int] = set()
    marks = sorted(parsed.languages)
    for n, (at, name) in enumerate(marks):
        to = marks[n + 1][0] if n + 1 < len(marks) else len(tokens)
        if name.strip().lower() in ENGLISH:
            english.update(range(at, to))           # said to be English: nothing is spotted there
        elif name:
            found.update(range(at, to))
    kinds = [_kind(t.text, knows) for t in tokens]
    start = 0
    while start < len(tokens):
        if not kinds[start] or start in found or start in english:
            start += 1
            continue
        last = at = start
        while at + 1 < len(tokens) and at + 1 - last <= 3 and at + 1 not in found and at + 1 not in english:
            at += 1
            if kinds[at]:
                last = at
            elif _bare(tokens[at].text) in SMALL - COMMON:
                break
        stretch = kinds[start:last + 1]
        there = sum(1 for k in stretch if k)
        if there >= LEAST and there >= MOSTLY * len(stretch):
            found.update(range(start, last + 1))
        start = last + 1
    return found
