# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""Tests for keeping the reading position across live script edits."""

from autocue.script_diff import remap_index

OLD = ["Welcome", "back", "to", "the", "show.", "Today", "we", "look", "at", "drones", "over", "London."]


def test_unchanged_script_keeps_index():
    assert remap_index(OLD, OLD, 7) == 7


def test_edit_ahead_does_not_move_reader():
    new = ["Welcome", "back", "to", "the", "show.", "Today", "we", "look", "at", "fast", "new", "drones", "over", "Paris."]
    assert remap_index(OLD, new, 3) == 3  # "the"


def test_insert_behind_shifts_reader_forward():
    new = ["Hello", "and", "welcome", "back", "to", "the", "show.", "Today", "we", "look", "at", "drones", "over", "London."]
    i = OLD.index("Today")
    assert new[remap_index(OLD, new, i)] == "Today"


def test_delete_behind_shifts_reader_back():
    new = ["Today", "we", "look", "at", "drones", "over", "London."]
    i = OLD.index("drones")
    assert new[remap_index(OLD, new, i)] == "drones"


def test_reader_word_deleted_goes_to_next_word():
    new = ["Welcome", "back", "to", "the", "show.", "Today", "we", "at", "drones", "over", "London."]
    i = OLD.index("look")
    assert new[remap_index(OLD, new, i)] == "at"


def test_reader_word_rewritten_stays_in_place():
    new = ["Welcome", "back", "to", "the", "show.", "Today", "we", "examine", "drones", "over", "London."]
    i = OLD.index("look")
    assert new[remap_index(OLD, new, i)] in ("examine",)


def test_case_and_punctuation_changes_still_match():
    new = ["welcome", "back", "to", "the", "show!", "today,", "we", "look", "at", "drones", "over", "london"]
    i = OLD.index("drones")
    assert new[remap_index(OLD, new, i)] == "drones"


def test_out_of_range_and_empty():
    assert remap_index(OLD, [], 4) == 0
    assert remap_index([], OLD, 4) == 0
    assert remap_index(OLD, OLD, 999) == len(OLD) - 1
    assert remap_index(OLD, OLD[:3], 10) == 2


def test_large_script_is_fast():
    import time
    words = [f"w{i % 400}" for i in range(4000)]
    edited = words[:2000] + ["new", "sentence", "here"] + words[2000:]
    t = time.time()
    assert remap_index(words, edited, 3000) == 3003
    assert time.time() - t < 1.0
