# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
Keep the reading position when the script is edited live.

The old and new scripts are compared word by word. The word the presenter is
on is carried to the same word in the new script, so edits ahead of or
behind the reader don't move the prompter, and edits to the current sentence
land on the nearest surviving word.
"""

from collections.abc import Sequence
from difflib import SequenceMatcher

from .script_parser import SCRIPT_MARK


def _key(word: str) -> str:
    """Compare words without case or surrounding punctuation."""
    return word.strip(".,;:!?\"'“”‘’()[]").lower()


def remap_index(old_words: Sequence[str], new_words: Sequence[str], index: int) -> int:
    """
    Map a word index in old_words to the matching index in new_words.

    Args:
        old_words: Script words before the edit
        new_words: Script words after the edit
        index: Position in old_words

    Returns:
        Position in new_words (0 if the new script is empty)
    """
    if not new_words:
        return 0
    if not old_words:
        return 0
    index = max(0, min(index, len(old_words) - 1))

    matcher = SequenceMatcher(
        None, [_key(w) for w in old_words], [_key(w) for w in new_words], autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if not i1 <= index < i2:
            continue
        if tag == "equal":
            mapped = j1 + (index - i1)
        elif tag == "replace":
            # Same relative place within the rewritten stretch
            mapped = j1 + min(index - i1, max(0, j2 - j1 - 1))
        else:  # "delete": the reader's word is gone, continue from what follows
            mapped = j1
        return max(0, min(mapped, len(new_words) - 1))
    return min(index, len(new_words) - 1)


_CAMERA = rf"(?i:{SCRIPT_MARK.pattern})"       # goes with the line it stands before


def insert_before_line(markdown: str, line: str, block: str, near: float = 0.5) -> str | None:
    """
    The script's Markdown with `block` (paragraphs of Markdown) put in just
    before one line (sentence), found as `remove_line` finds it. A paragraph
    the line is in the middle of is split there; a list or quote mark in
    front of the line stays with it. None if the line is not found.
    """
    import re
    words = line.split()
    if not words:
        return None
    marks = rf"(?:{_CAMERA}|[\s*_~`\[\]])*"        # a camera mark can stand between two words
    pattern = re.compile(rf"(?:{_CAMERA}[ \t]*)*[*_~`\[]*" + marks.join(re.escape(w) for w in words))
    found = list(pattern.finditer(markdown))
    if not found:
        return None
    guess = near * len(markdown)
    hit = min(found, key=lambda m: abs(m.start() - guess))
    before, after = markdown[:hit.start()], markdown[hit.start():]
    # A list item's or quote's mark goes with its line
    mark = re.search(r"(?m)^[ \t]*(?:[-*+]|\d+[.)]|>)[ \t]+$", before)
    if mark is not None and mark.end() == len(before):
        before, after = before[:mark.start()], before[mark.start():] + after
    head = before.rstrip()
    return (head + "\n\n" if head else "") + block.strip("\n") + "\n\n" + after.lstrip(" \t\n")


def remove_line(markdown: str, line: str, near: float = 0.5) -> str | None:
    """
    The script's Markdown with one line (sentence) taken out: found by its
    words as they read, with any Markdown marks between or around them
    (bold, italic, a link's brackets), at the place nearest `near` (how far
    down the script it is, 0 to 1) if it is there more than once. A
    paragraph, list item or heading left empty goes too. None if the line
    is not found.
    """
    import re
    words = line.split()
    if not words:
        return None
    marks = rf"(?:{_CAMERA}|[\s*_~`\[\]])*"        # a camera mark can stand between two words
    pattern = re.compile(rf"(?:{_CAMERA}[ \t]*)*[*_~`\[]*" + marks.join(re.escape(w) for w in words) + r"[*_~`\]]*(?:\([^)\s]*\))?")
    found = list(pattern.finditer(markdown))
    if not found:
        return None
    guess = near * len(markdown)
    hit = min(found, key=lambda m: abs(m.start() - guess))
    before, after = markdown[:hit.start()], markdown[hit.end():]
    # The space it leaves: one side's, so the sentences either side stay apart by one
    if before.endswith((" ", "\t")):
        before = before.rstrip(" \t")
        after = (" " if after[:1] not in ("", "\n") and before[-1:] not in ("", "\n") else "") + after.lstrip(" \t")
    else:
        after = after.lstrip(" \t")
    text = before + after
    # A line left with nothing but a list or heading mark goes, then runs of empty lines close up
    text = re.sub(r"(?m)^[ \t]*(?:[-*+]|\d+[.)]|#{1,6}|>)[ \t]*$\n?", "", text)
    text = re.sub(r"(?m)^[ \t]+$", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip("\n") + ("\n" if markdown.endswith("\n") else "")
