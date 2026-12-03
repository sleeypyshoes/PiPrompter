# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""Tests for take logging."""

import csv
from datetime import datetime

import pytest

from autocue.takes import TakeLog, timecode

WORDS = ["Welcome", "back", "to", "the", "show.", "Today", "we", "look", "at", "drones", "over", "London,", "and", "why", "they", "matter.", "Let's", "begin."]


class Clock:
    def __init__(self, start: float):
        self.t = start

    def __call__(self) -> float:
        return self.t

    def tick(self, s: float) -> None:
        self.t += s


@pytest.fixture
def clock():
    return Clock(datetime(2026, 12, 2, 14, 30, 0).timestamp())


@pytest.fixture
def log(tmp_path, clock):
    return TakeLog(out_dir=tmp_path, words=WORDS, fps=25, clock=clock)


def read_csv(path):
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def test_timecode_frames():
    t = datetime(2026, 12, 2, 9, 5, 7).timestamp() + 0.52
    assert timecode(t, 25) == "09:05:07:13"
    assert timecode(t, 30) == "09:05:07:15"


def test_session_starts_take_one_and_writes_csv(log):
    take = log.start_session(0)
    assert take.number == 1 and take.active
    rows = read_csv(log.file)
    assert rows[0]["Take"] == "1"
    assert rows[0]["Start TC"] == "14:30:00:00"
    assert rows[0]["End TC"] == ""


def test_positions_track_furthest_point(log, clock):
    log.start_session(0)
    for i in (1, 2, 3, 2, 4):
        log.on_position(i)
    assert log.current.covered() == (0, 4)


def test_new_take_ends_previous(log, clock):
    log.start_session(0)
    log.on_position(4)
    clock.tick(12)
    t2 = log.new_take()
    assert t2.number == 2 and t2.start_word == 4
    t1 = log.takes[0]
    assert not t1.active and t1.end_time - t1.start_time == 12
    rows = read_csv(log.file)
    assert [r["Take"] for r in rows] == ["1", "2"]
    assert rows[0]["End TC"] == "14:30:12:00"
    assert rows[0]["Duration"] == "0:12"


def test_redo_notes_and_restarts_from_sentence(log, clock):
    log.start_session(0)
    for i in range(5, 9):
        log.on_position(i)
    t2 = log.redo(5)
    assert t2.start_word == 5
    assert t2.note.startswith("redo from: Today we look")
    assert "stopped for redo" in log.takes[0].note


def test_mark_current_then_last_and_toggle(log):
    log.start_session(0)
    log.mark("good")
    assert log.takes[0].rating == "good"
    log.mark("good")  # toggles off
    assert log.takes[0].rating == ""
    log.end_session()
    # No active take: marks the most recent one
    assert log.mark("ng").number == 1
    assert log.takes[0].rating == "ng"


def test_mark_specific_take(log):
    log.start_session(0)
    log.new_take(3)
    log.mark("good", number=1)
    assert log.takes[0].rating == "good" and log.takes[1].rating == ""


def test_mark_rejects_unknown_rating(log):
    log.start_session(0)
    with pytest.raises(ValueError):
        log.mark("maybe")


def test_heard_text_goes_to_active_take_only(log):
    log.start_session(0)
    log.on_heard("welcome back")
    log.on_heard("   ")
    log.end_session()
    log.on_heard("ignored")
    assert log.takes[0].heard == ["welcome back"]


def test_end_session_closes_file_and_new_session_new_file(log, clock):
    log.start_session(0)
    first = log.file
    log.end_session()
    assert log.file is None and not log.in_session
    assert read_csv(first)[0]["End TC"] != ""
    clock.tick(5)
    log.start_session(0)
    assert log.file != first
    assert log.takes[0].number == 1


def test_new_take_without_session_starts_one(log):
    take = log.new_take(2)
    assert log.in_session and take.number == 1 and take.start_word == 2


def test_excerpt_shortens_long_spans(log):
    assert log.excerpt(0, 2) == "Welcome back to"
    long = log.excerpt(0, len(WORDS) - 1)
    assert long.startswith("Welcome back to the show. Today")
    assert " … " in long and long.endswith("matter. Let's begin.")


def test_set_script_keeps_session(log):
    log.start_session(0)
    log.set_script(["new", "script"], "new.md")
    assert log.in_session and log.current.number == 1
    assert log.excerpt(0, 1) == "new script"


def test_state_for_ui(log):
    log.start_session(0)
    log.on_position(3)
    s = log.state()
    assert s["inSession"] and s["current"] == 1
    assert s["takes"][0]["script"] == "Welcome back to the"


def test_stale_position_after_redo_ignored(log, clock):
    log.start_session(0)
    log.on_position(9)
    log.redo(5)
    log.on_position(9)  # in-flight update from before the jump
    assert log.current.covered() == (5, 5)
    clock.tick(1)
    log.on_position(7)
    assert log.current.covered() == (5, 7)
