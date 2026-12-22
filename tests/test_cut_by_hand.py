"""
A freestyle's cuts were saved as cutByHand: true where a list of words is meant, and the prompter could
not start while such a recording was the last one open (found on the Pi, 2026-12-21).
"""

import re
from pathlib import Path

from autocue import linecheck

SRC = Path(linecheck.__file__).parent


def test_an_old_recording_that_says_only_true_keeps_its_cuts():
    assert linecheck.by_hand({"cut": [2, 3], "cutByHand": True}) == [2, 3]
    assert linecheck.by_hand({"cutByHand": True}) == []


def test_a_list_nothing_and_false():
    assert linecheck.by_hand({"cut": [1, 2], "cutByHand": [1]}) == [1]
    assert linecheck.by_hand({"cut": [1]}) == [] and linecheck.by_hand({"cutByHand": False}) == []


def test_freestyle_saves_the_words_and_nothing_reads_the_value_raw():
    assert not re.search(r'cutByHand"\], .*= sorted\(cut\), True', (SRC / "freestyle_run.py").read_text(encoding="utf-8"))
    assert (SRC / "linecheck.py").read_text(encoding="utf-8").count('take.get("cutByHand")') == 1
