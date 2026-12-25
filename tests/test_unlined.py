"""Runs with no line made out are recordings too: kept, listed, given their clips and edited whole (unlined.py)."""
from __future__ import annotations

import json
from datetime import datetime

import numpy as np

from autocue import unlined
from autocue.linecheck import LineCheck
from autocue.wavs import wav_header
from tests.test_freestyle_run import shoot
from tests.test_recorder import server as server  # noqa: F401 - the fixture

RATE = 16000


def sound(path, seconds):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (np.random.default_rng(3).standard_normal(int(seconds * RATE)) * 0.05).astype("<f4")
    path.write_bytes(wav_header(RATE, len(data), 1, 32) + data.tobytes())


class TestLeftBefore:
    """What earlier versions left on the disk: his three of 22 Dec 2026, 16:02 to 16:14."""

    def test_each_is_listed_once_with_its_time_and_length(self, tmp_path):
        for stamp, clock, seconds in (("2026-12-22_16-02-21", "16-02-21", 25.2), ("2026-12-22_16-12-54", "16-12-54", 35.0)):
            sound(tmp_path / f"audio_{stamp}" / f"run_01_{clock}.wav", seconds)
        sound(tmp_path / "audio_2026-12-22_16-30-00" / "run_01_16-30-00.wav", 2)        # pressed by mistake
        (tmp_path / "audio_2026-12-22_16-11-39").mkdir()                                # nothing in it
        (tmp_path / "audio_2026-12-22_16-11-39" / "roomtone.wav").write_bytes(b"")
        check = LineCheck(tmp_path, None)
        found = check.recordings()
        assert [(r["stamp"], r["takes"], r["sound"]) for r in found] == [
            ("2026-12-22_16-12-54", 1, True), ("2026-12-22_16-02-21", 1, True)]
        assert found[0]["name"] == "Session 22 Dec 2026 16.12"
        take = json.loads((tmp_path / "lines_2026-12-22_16-12-54.jsonl").read_text(encoding="utf-8"))
        assert take["duration"] == 35.0 and take["at"] == datetime(2026, 12, 22, 16, 13, 29).timestamp()
        assert LineCheck(tmp_path, None).recordings() == found and check.adopt("2026-12-22_16-12-54")
        assert [r["whole"] for r in check.results] == [True] and check.audio_file(1).name == "run_01_16-12-54.wav"

    def test_a_deleted_one_stays_deleted_and_one_with_lines_is_left_alone(self, tmp_path):
        sound(tmp_path / "audio_2026-12-22_16-02-21" / "run_01_16-02-21.wav", 25)
        (tmp_path / "lines_2026-12-22_16-02-21.jsonl").write_text('{"id": 1}\n')
        assert unlined.look(tmp_path) == [] and not (tmp_path / "session_2026-12-22_16-02-21.json").exists()
        sound(tmp_path / "audio_2026-12-22_16-14-19" / "run_01_16-14-19.wav", 25)
        check = LineCheck(tmp_path, None)
        assert check.recordings() and check.delete_recording("2026-12-22_16-14-19")
        assert unlined.look(tmp_path) == [] and check.recordings() == []


class TestFromNowOn:
    async def test_a_freestyle_with_nothing_heard_is_kept_whole(self, server):
        free, check = await shoot(server, [])
        assert free.phase == "failed" and "kept, and listed" in free.detail
        listed = check.recordings()
        assert len(listed) == 1 and listed[0]["takes"] == 1 and "nothing heard" in listed[0]["name"]
        assert check.adopt(listed[0]["stamp"]) and check.edit_files()[0].name == "run_01_10-00-00.wav"
        assert round(sum(p["seconds"] for p in check.edit_pieces())) == 14

    def run(self, check, seconds, events):
        class Tape:
            def __init__(self):
                self.path, self.began, self.rate, self.bits, self.seconds = check.audio_dir / "run_01_10-00-00.wav", check.clock(), RATE, 32, seconds
                sound(self.path, seconds)
        check.start_session(fresh=True)
        check.events = [{"t": check.wall(), "camera": "A7IV", "event": e} for e in events]
        check.master = tape = Tape()
        check.end_master()
        return tape.path

    def test_a_read_the_cameras_recorded_keeps_its_sound_with_no_line_found(self, tmp_path):
        """16:11:39 that day: 25 s read, the mic nearly silent, and the only sound of it was deleted."""
        check = LineCheck(tmp_path, None)
        path = self.run(check, 25, ["roll_sent", "recording"])
        assert path.is_file() and [r["takes"] for r in check.recordings()] == [1]
        about = check.read_recording(check.stamp)
        assert about["script"] is None and len(about["events"]) == 2        # the script itself is not opened with it

    def test_a_practice_with_no_camera_and_a_short_one_are_kept_too_for_him_to_delete(self, tmp_path):
        """The sound of a run is never deleted for having no words in it, or no camera seen to roll."""
        check = LineCheck(tmp_path, None)
        one, two = self.run(check, 25, []), self.run(check, 3, ["recording"])
        assert one.is_file() and two.is_file() and one.parent != two.parent
        assert ["nothing heard" in r["name"] for r in check.recordings()] == [True, True]
        assert check.delete_recording(check.recordings()[0]["stamp"]) and len(check.recordings()) == 1

    def test_only_a_file_with_no_sound_in_it_at_all_goes(self, tmp_path):
        check = LineCheck(tmp_path, None)
        assert not self.run(check, 0, ["recording"]).exists() and check.recordings() == []
