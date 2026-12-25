"""
The Pi has no clock of its own: with no internet and no battery board it starts with the wrong time, which is put
right in the middle of whatever is going on when internet comes. A recording keeps one clock, loses nothing, and
never takes another's name or place.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest

from autocue import linecheck, storage
from autocue.linecheck import LineCheck, prune_audio
from autocue.recorder import UsbCapture
from autocue.safefile import free_path, free_stamp
from autocue.script_parser import parse_script
from autocue.takes import TakeLog
from autocue.wavs import wav_header
from tests.test_freestyle_run import Tape as FreeTape
from tests.test_recorder import server as server  # noqa: F401 - the fixture

RATE = 16000
BEGAN = datetime(2026, 12, 22, 22, 0, 0).timestamp()
JUMPS = [3.0, 20.0, 600.0, 3 * 86400.0, -3.0, -20.0, -600.0, -3 * 86400.0]
SCRIPT = "One two three four five. Six seven eight nine ten. Eleven twelve thirteen fourteen."


class Clock:
    def __init__(self):
        self.mono, self.out = 1000.0, 0.0

    def clock(self):
        return self.mono

    def wall(self):
        return BEGAN + self.mono - 1000.0 + self.out


def sound(path, seconds):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (np.random.default_rng(3).standard_normal(int(seconds * RATE)) * 0.05).astype("<f4")
    path.write_bytes(wav_header(RATE, len(data), 1, 32) + data.tobytes())


def tape(check, seconds, path=None):
    path = path or check.master_path()
    sound(path, seconds)
    return SimpleNamespace(path=path, began=check.clock(), rate=RATE, bits=32, seconds=seconds)


def read(folder, jump, server=None):
    """A read of three lines with cuts, the clock moved by `jump` after the first: what is on the disk of it."""
    time = Clock()
    check = LineCheck(folder, None, clock=time.clock, wall=time.wall)
    check.set_script(parse_script(SCRIPT), SCRIPT)
    check.start_session(fresh=True)
    log = lambda camera, event, **more: type(server)._recorder_log(SimpleNamespace(line_check=check), camera, event, **more)  # noqa: E731
    log("A7IV", "recording")
    log("multicam", "take_started", ts=round(time.wall() * 1000), live="A7IV")
    check.master = tape(check, 25)
    for n, line in enumerate(check.sentences):
        time.mono += 5
        check._record(line, [], time.mono - 4, time.mono)
        log("A7III" if n % 2 == 0 else "A7IV", "switch", ts=round(time.wall() * 1000) - 5, take="t")
        if n == 0:
            time.out += jump
    time.mono += 5
    log("A7IV", "stopped")
    check.end_master()
    check._save()
    about = json.loads((folder / f"session_{check.stamp}.json").read_text(encoding="utf-8"))
    lines = [json.loads(x) for x in check.file.read_text(encoding="utf-8").splitlines()]
    return check, about, lines


class TestAReadOfAScript:
    @pytest.mark.parametrize("jump", JUMPS)
    def test_everything_is_written_as_if_the_clock_had_not_moved(self, tmp_path, server, jump):
        """So the edit made of it is the same too: takes, camera events, live cuts and the mic track, to the millisecond."""
        _, still, lines = read(tmp_path / "still", 0, server)
        _, about, moved = read(tmp_path / "moved", jump, server)
        assert moved == lines and about["events"] == still["events"] and about["masters"] == still["masters"]
        assert about["clockMoved"] == jump and "clockMoved" not in still and "clockSure" not in still

    def test_a_small_put_right_every_so_often_is_not_worth_a_word(self, tmp_path, server):
        assert "clockMoved" not in read(tmp_path, 0.3, server)[1]

    @pytest.mark.parametrize("jump", JUMPS)
    def test_a_read_with_no_words_and_no_cameras_keeps_its_sound(self, tmp_path, jump):
        """The clock moving made the cameras look as if they had not rolled, and the only sound of the read was deleted."""
        time = Clock()
        check = LineCheck(tmp_path, None, clock=time.clock, wall=time.wall)
        check.start_session(fresh=True)
        check.master = mine = tape(check, 20)
        time.mono, time.out = time.mono + 20, jump
        check.end_master()
        assert mine.path.is_file() and [("nothing heard" in r["name"], r["takes"]) for r in check.recordings()] == [(True, 1)]

    def test_a_second_run_with_nothing_heard_joins_the_first(self, tmp_path):
        time = Clock()
        check = LineCheck(tmp_path, None, clock=time.clock, wall=time.wall)
        for _ in range(2):
            check.start_session()
            check.master = tape(check, 20)
            time.mono += 25
            check.end_master()
        assert [r["takes"] for r in check.recordings()] == [2] and len(check.read_recording(check.stamp)["masters"]) == 2

    def test_the_take_log_counts_on_too(self, tmp_path, monkeypatch):
        log = TakeLog(out_dir=tmp_path)
        log.start_session()
        before = log.clock()
        import time as clock
        real = clock.time
        monkeypatch.setattr(clock, "time", lambda: real() + 600)
        assert abs(log.clock() - before) < 5

    def test_a_recording_put_away_before_its_sound_ended_gets_it(self, tmp_path, server):
        """Another begun within two seconds of Stop: the last run of the first was taken for a run of the second, and deleted."""
        check, about, _ = read(tmp_path, 0, server)
        first, second = check.stamp, tape(check, 8)
        check.master = second
        check.clock.__self__.mono += 60
        check.start_session(fresh=True)
        check.end_master()
        kept = check.read_recording(first)
        assert second.path.is_file() and check.masters == [] and len(kept["masters"]) == len(about["masters"]) + 1


class TestAFreestyle:
    @pytest.mark.parametrize("jump", JUMPS)
    async def test_marks_and_the_start_stay_where_they_were_made(self, server, jump):
        import time as real
        free, check, out = server.free, server.line_check, [0.0]
        check.master_kept = None
        check.wall = lambda: real.time() + out[0]
        assert await free.start()
        check.master = FreeTape(check.audio_dir / "run_01_10-00-00.wav", free.mono)
        free.wall, began = check.wall, free.started
        out[0] = jump
        free.mono -= 30                                 # thirty seconds in
        await free.mark_wall(check.wall() - 0.2)        # Mark pressed in multicam, told a moment later
        assert abs(free.marks[0] - free.mono - 29.8) < 0.5 and free.started == began
        server._recorder_log("multicam", "take_ended")
        assert abs(check.events[-1]["t"] - began) < 5
        await free.stop()

    async def test_rec_all_pressed_in_multicam_keeps_the_start_of_its_take(self, server):
        """An earlier recording is open with the old, wrong time: the take's start is put on the new one's clock."""
        free, check = server.free, server.line_check
        check.start_session(fresh=True)
        check._began = (check._began[0] - 600, check._began[1])         # begun before the clock was put right
        server._recorder_log("multicam", "take_started", live="A7IV")
        assert await free.start("multicam")
        event = next(e for e in check.events if e["event"] == "take_started")
        assert abs(event["t"] - check.now()) < 2 and event["live"] == "A7IV"
        await free.stop()


class TestNames:
    def test_a_name_is_never_used_twice(self, tmp_path, server):
        """The clock went back, or the Pi started at the same saved time: the second took the first one's place."""
        one, _, lines = read(tmp_path, 0, server)
        two, _, _ = read(tmp_path, 0, server)
        three = LineCheck(tmp_path, None, clock=Clock().clock, wall=Clock().wall)
        three.start_session(fresh=True)
        assert len({one.stamp, two.stamp, three.stamp}) == 3 and len(three.recordings()) == 2
        assert [json.loads(x) for x in one.file.read_text(encoding="utf-8").splitlines()] == lines

    @pytest.mark.parametrize("there", ["session_{}.json", "lines_{}.jsonl", "audio_{}", "footage_{}"])
    def test_whatever_is_left_of_a_recording_keeps_its_name_taken(self, tmp_path, there):
        (tmp_path / there.format("2026-12-22_22-00-00")).mkdir()
        assert free_stamp(tmp_path, BEGAN) == "2026-12-22_22-00-01"

    def test_runs_and_files_get_names_of_their_own(self, tmp_path):
        time = Clock()
        check = LineCheck(tmp_path, None, clock=time.clock, wall=time.wall)
        check.start_session(fresh=True)
        first = check.master_path()
        sound(first, 1)
        assert first.name == "run_01_22-00-00.wav" and check.master_path().name == "run_02_22-00-00.wav"
        (tmp_path / "takes_1.csv").write_text("")
        assert free_path(tmp_path / "takes_1.csv").name == "takes_1_2.csv" and free_path(tmp_path / "x").name == "x"

    def test_a_clip_on_usb_never_takes_the_place_of_one(self, tmp_path):
        import inspect
        assert "exists()" in inspect.getsource(UsbCapture.roll).split("usb_%Y")[1][:200]

    def test_two_edits_of_the_same_minute_have_a_folder_each(self, tmp_path):
        edits, name = tmp_path / "sessions", "2026-12-22 2200 Shelves"
        stamps = ["2026-12-22_22-00-05", "2026-12-22_22-00-40", "2026-12-22_22-00-51"]
        made = []
        for stamp in stamps:
            root = storage.own_folder(edits, name, stamp)
            (root / "Session").mkdir(parents=True)
            (root / "Session" / f"session_{stamp}.json").write_text("{}")
            made.append(root)
            assert storage.own_folder(edits, name, stamp) == root       # made again: in its own place
        assert [m.name for m in made] == [name, "2026-12-22 220040 Shelves", "2026-12-22 220051 Shelves"]
        assert [storage.edit_folder(tmp_path, s) for s in stamps] == made
        storage.clear(tmp_path, stamps[1], "edit")
        assert made[0].is_dir() and not made[1].exists() and made[2].is_dir()

    def test_a_folder_from_before_with_no_session_file_is_still_found(self, tmp_path):
        old = tmp_path / "sessions" / "2026-12-01 1000 Old"
        old.mkdir(parents=True)
        assert storage.edit_folder(tmp_path, "2026-12-01_10-00-00") == old
        assert storage.edit_folder(tmp_path, "2026-12-01_10-01-00") is None


class TestMakingRoom:
    def folder(self, root, stamp, made=None, sure=True):
        where = root / f"audio_{stamp}"
        where.mkdir()
        (where / "run_01.wav").write_bytes(bytes(1_000_000))
        at = made or datetime.strptime(stamp, "%Y-%m-%d_%H-%M-%S").timestamp()
        os.utime(where / "run_01.wav", (at, at))
        (root / f"session_{stamp}.json").write_text(json.dumps({} if sure else {"clockSure": False}))
        return where

    def went(self, root, sent, **more):
        return [p.name[6:] for p in prune_audio(root, 0.5, sent=dict.fromkeys(sent, BEGAN), now=more.pop("now", BEGAN), **more)]

    def test_only_what_was_sent_goes_oldest_first(self, tmp_path):
        old, older = "2026-12-10_10-00-00", "2026-12-05_10-00-00"
        self.folder(tmp_path, old)
        self.folder(tmp_path, older)
        assert self.went(tmp_path, []) == [] and self.went(tmp_path, [old, older], held=[older]) == [old]
        assert self.went(tmp_path, [older]) == [older]

    def test_nothing_of_the_last_day_goes_whatever_its_name_says(self, tmp_path):
        self.folder(tmp_path, "2026-12-22_10-00-00")                                    # today
        self.folder(tmp_path, "2026-12-01_10-00-00", made=BEGAN - 3600)                  # an old name, an hour old
        self.folder(tmp_path, "2026-12-25_10-00-00")                                    # from the future
        assert self.went(tmp_path, ["2026-12-22_10-00-00", "2026-12-01_10-00-00", "2026-12-25_10-00-00"]) == []

    def test_nothing_goes_while_the_clock_is_not_to_be_trusted(self, tmp_path):
        self.folder(tmp_path, "2026-12-01_10-00-00")
        self.folder(tmp_path, "2026-12-02_10-00-00", sure=False)            # made with a clock that was not
        both = ["2026-12-01_10-00-00", "2026-12-02_10-00-00"]
        assert self.went(tmp_path, both, sure=False) == [] and self.went(tmp_path, both) == both[:1]

    def test_one_added_to_since_it_was_sent_stays(self, tmp_path):
        self.folder(tmp_path, "2026-12-01_10-00-00")
        sent = {"2026-12-01_10-00-00": datetime(2026, 12, 1, 9, 59).timestamp()}
        assert prune_audio(tmp_path, 0.5, sent=sent, now=BEGAN) == []

    def test_he_is_told_when_the_drive_is_nearly_full(self, tmp_path, monkeypatch):
        check, told = LineCheck(tmp_path, None), []
        check.nearly_full, check.clock_sure = told.append, lambda: False
        monkeypatch.setattr(linecheck.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1e9))
        check.start_session(fresh=True)
        assert told == [1e9]
        check._note_moved()
        assert check._clock_note() == {"clockSure": False}

    async def test_what_counts_as_sent(self, server):
        def job(state, **facts):
            return {"stages": {"deliver": {"state": state}}, "facts": facts}
        server.pipeline.jobs = {"a": job("done", sent_at=5), "b": job("failed", sent_at=5), "c": job("done")}
        server._versions_for = lambda _stamp: "all"
        assert server._sent_whole() == {"a": 5.0}
        server._versions_for = lambda _stamp: "processed"               # the raw sound is only here
        assert server._sent_whole() == {}
