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
