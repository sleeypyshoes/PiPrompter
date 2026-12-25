"""The edit follows the cuts made live in multicam (`switch` events in the session file)."""

import json
import shutil
import xml.etree.ElementTree as ET

import pytest

from autocue.conform import cli, live

from . import test_conform

session = test_conform.session      # the made-up session, as a fixture

WIDE, CLOSE = "A7 III", "OsmoNano-A123"
MODELS = {"A": "ILCE-7M3", "B": ""}


def switch(t, camera, take="t1", **more):
    return {"t": t + 0.02, "ts": round(t * 1000), "camera": camera, "event": "switch", "countdown": False, "take": take, **more}


class TestWhenEachCameraWasLive:
    def test_a_cut_holds_until_the_next_and_the_end_of_its_take(self):
        """What was live after a take ended was not logged, so nothing carries over to the next take."""
        events = [{"t": 100.0, "camera": "multicam", "event": "take_started", "id": "t1"},
                  switch(110.0, CLOSE), switch(120.0, WIDE),
                  {"t": 130.0, "camera": "multicam", "event": "take_ended", "id": "t1"},
                  {"t": 140.0, "camera": "multicam", "event": "take_started", "id": "t2"}, switch(150.0, CLOSE, "t2")]
        assert live.spans({"events": events}) == [(110.0, 120.0, CLOSE), (120.0, 130.0, WIDE), (150.0, float("inf"), CLOSE)]

    def test_the_start_of_a_take_says_who_was_live(self):
        events = [{"t": 100.02, "ts": 100_000, "camera": "multicam", "event": "take_started", "id": "t1", "live": WIDE},
                  switch(110.0, CLOSE), {"t": 130.0, "camera": "multicam", "event": "take_ended", "id": "t1"}]
        assert live.spans({"events": events}) == [(100.0, 110.0, WIDE), (110.0, 130.0, CLOSE)]
        assert live.who({"events": events[:1]}, MODELS) == {WIDE: "A"}

    def test_a_countdown_is_already_in_the_time_of_the_cut(self):
        """multicam stamps the cut, not the press: the same time with or without a countdown."""
        assert live.moment(switch(110.0, CLOSE, countdown=True)) == live.moment(switch(110.0, CLOSE)) == 110.0

    def test_a_multicam_with_its_clock_out_goes_by_when_it_was_heard(self):
        assert live.moment({"t": 110.0, "ts": 50_000}) == 110.0
        assert live.moment({"t": 110.0}) == 110.0 and live.moment({"t": 110.0, "ts": "x"}) == 110.0
        assert live.moment({"ts": None}) is None

    def test_no_events_no_cuts(self):
        assert live.spans({}) == [] and live.spans({"events": [{"t": 1.0, "camera": WIDE, "event": "recording"}]}) == []


class TestWhichCameraIsWhich:
    @pytest.mark.parametrize("name, model, same", [
        ("A7 III", "ILCE-7M3", True), ("a7iii", "ILCE-7M3", True), ("Sony A7 III wide", "ILCE-7M3", True),
        ("A7M3", "ILCE-7M3", True), ("A7 IV", "ILCE-7M4", True), ("A7S III", "ILCE-7SM3", True), ("FX3", "ILME-FX3", True),
        ("A7 III", "ILCE-7M4", False), ("A7 IV", "ILCE-7", False), ("A7", "ILCE-7M3", False),
        ("A7 III", "ILCE-7SM3", False), ("Close", "ILCE-7M3", False), ("A7 III", "", False)])
    def test_a_name_says_a_model(self, name, model, same):
        assert live.is_model(name, model) is same

    def test_by_model_then_the_one_left_over(self):
        assert live.who({"events": [switch(1, WIDE), switch(2, CLOSE)]}, MODELS) == {WIDE: "A", CLOSE: "B"}

    def test_what_cannot_be_told_is_left_out(self):
        """Two cameras whose clips do not say, or two bodies of one model: no guess."""
        events = [switch(1, WIDE), switch(2, CLOSE), {"t": 0, "camera": "OsmoAction", "event": "recording"}]
        assert live.who({"events": events}, MODELS) == {WIDE: "A"}
        assert live.who({"events": [switch(1, "Wide"), switch(2, "Close")]}, MODELS) == {}
        assert live.who({"events": [switch(1, "A7 III left"), switch(2, "A7 III right")]}, {"A": "ILCE-7M3"}) == {}

    def test_the_same_name_is_the_same_camera(self):
        assert live.who({"events": [switch(1, "Close"), switch(2, "Wide")]}, {"Wide": "", "Close": ""}) == {"Close": "Close", "Wide": "Wide"}

    def test_the_pis_own_recording_is_nobodys_left_over(self):
        assert live.who({"events": [switch(1, CLOSE)]}, {"USB": ""}) == {}


class TestTheEditFollows:
    """Lines at 3 to 7, 9.52 to 12.52, 15.2 to 20.2 and 30.04 to 32.54 seconds after the cameras rolled."""

    def make(self, session, events, second=True):
        folder, rolled, _ = session
        note = folder / "C0001M01.XML"
        text = note.read_text(encoding="utf-8")
        if "modelName" not in text:
            note.write_text(text.replace("<VideoFormat>", '<Device manufacturer="Sony" modelName="ILCE-7M3"/><VideoFormat>'), encoding="utf-8")
        cameras = [f"A={folder / 'C0001.MP4'}"]
        if second:
            shutil.copyfile(folder / "C0001.MP4", folder / "DJI_0051.MP4")
            cameras.append(f"B={folder / 'DJI_0051.MP4'}")
        about = folder / "session_2026-12-04_01-00-00.json"
        told = json.loads(about.read_text(encoding="utf-8"))
        told["events"] = [{"t": rolled + 0.6, "camera": c, "event": "recording"} for c in (WIDE, CLOSE)] + events
        about.write_text(json.dumps(told), encoding="utf-8")
        for made in folder.glob("Show - *.xml"):        # made again, it would take its own last edit for the prompter's
            made.unlink()
        cli.make(folder, cameras=cameras, say=lambda line: None)
        return folder

    def flat(self, folder):
        return ET.fromstring((folder / "Show - Cutdown.xml").read_text(encoding="utf-8").split("<!DOCTYPE xmeml>")[1]).find("sequence")

    def cut(self, folder):
        tree = ET.fromstring((folder / "Show - Premiere.xml").read_text(encoding="utf-8").split("<!DOCTYPE xmeml>")[1])
        return next(s for s in tree.iter("sequence") if (s.findtext("name") or "").startswith("Show - Auto cut"))

    def clips(self, sequence, kind="video"):
        """Each track's clips as (start, end, in), in frames."""
        return [[tuple(int(c.findtext(k)) for k in ("start", "end", "in")) for c in t.findall("clipitem")]
                for t in sequence.findall(f"media/{kind}/track")]

    def test_the_picture_goes_to_the_live_camera_and_back(self, session):
        rolled = session[1]
        folder = self.make(session, [switch(rolled + 1, CLOSE), switch(rolled + 5, WIDE), switch(rolled + 11, CLOSE, countdown=True)])
        a, b = self.clips(self.flat(folder))
        # Line 1 is frames 0 to 100: two seconds of Close, then Wide. Line 2 changes back 1.48 s in
        assert [c[:2] for c in a] == [(50, 100), (100, 137)]
        assert [c[:2] for c in b] == [(0, 50), (137, 175), (175, 300), (300, 363)]
        assert self.clips(self.flat(folder), "audio")[0][-1][1] == 363           # where the sound, which is not cut, ends too
        # Each shot carries on in the clip from the frame the last left off
        assert a[0][2] == b[0][2] + 50 and b[1][2] == a[1][2] + 37
        assert abs(b[0][2] - 75) <= 1
        report = (folder / "Report.txt").read_text(encoding="utf-8")
        assert f"follows the live cuts in 4 of its 4 pieces: {WIDE} is camera A, {CLOSE} is camera B." in report

    def test_the_sound_runs_on_under_a_switch(self, session):
        """The auto cut gives each shot its own piece of the sound, for it to be moved with: the next carries on at the very frame."""
        rolled = session[1]
        folder = self.make(session, [])
        flat, cut = self.clips(self.flat(folder), "audio"), self.clips(self.cut(folder), "audio")
        self.make(session, [switch(rolled + 5, CLOSE)])
        assert self.clips(self.flat(folder), "audio") == flat
        after = self.clips(self.cut(folder), "audio")
        assert len(after) == len(cut) == 2 and after[0] == after[1] and len(after[0]) == len(cut[0]) + 1

        def moments(track):
            return {start + n: into + n for start, end, into in track for n in range(end - start)}
        assert moments(after[0]) == moments(cut[0])

    def test_each_piece_of_the_one_track_is_the_camera_that_was_live(self, session):
        rolled = session[1]
        folder = self.make(session, [switch(rolled + 1, CLOSE), switch(rolled + 5, WIDE)])
        assert len(self.cut(folder).findall("media/video/track")) == 1
        from autocue.conform import check
        seen = check.pictures((folder / "Show - Premiere.xml").read_text(encoding="utf-8"))
        assert [s.file.rsplit("/", 1)[1] for s in seen["Show - Auto cut (live switches)"]] == ["DJI_0051.MP4"] + ["C0001.MP4"] * 4

    def test_before_the_first_cut_and_after_the_take_it_is_as_today(self, session):
        rolled = session[1]
        folder = self.make(session, [switch(rolled + 5, CLOSE), {"t": rolled + 14, "camera": "multicam", "event": "take_ended", "id": "t1"}])
        a, b = self.clips(self.flat(folder))
        assert [c[:2] for c in a] == [(0, 50), (175, 300), (300, 363)]           # both angles there, but for the live part
        assert [c[:2] for c in b] == [(0, 100), (100, 175), (175, 300), (300, 363)]     # no cut in it where nothing changes

    def test_a_take_with_no_cuts_stays_on_the_camera_live_at_its_start(self, session):
        rolled = session[1]
        folder = self.make(session, [{"t": rolled + 1, "ts": round((rolled + 1) * 1000), "camera": "multicam",
                                      "event": "take_started", "id": "t1", "live": WIDE}])
        assert [[c[:2] for c in t] for t in self.clips(self.flat(folder))] == [[(0, 100), (100, 175), (175, 300), (300, 363)]]

    def test_the_live_camera_at_the_start_holds_until_the_first_cut(self, session):
        rolled = session[1]
        folder = self.make(session, [{"t": rolled + 1, "ts": round((rolled + 1) * 1000), "camera": "multicam",
                                      "event": "take_started", "id": "t1", "live": WIDE}, switch(rolled + 5, CLOSE)])
        a, b = self.clips(self.flat(folder))
        assert [c[:2] for c in a] == [(0, 50)]
        assert [c[:2] for c in b] == [(50, 100), (100, 175), (175, 300), (300, 363)]

    @pytest.mark.parametrize("events", [
        lambda r: [{"t": r + 1, "camera": "multicam", "event": "take_started", "id": "t1"}],
        lambda r: [switch(r + 8, CLOSE), switch(r + 9, CLOSE), {"t": r + 9.1, "camera": "multicam", "event": "take_ended", "id": "t1"}],
        lambda r: [switch(r + 5, "Somebody else")]], ids=["no cuts", "cuts between lines", "a camera with no clips"])
    def test_with_nothing_to_follow_the_edit_is_the_same_to_the_letter(self, session, events):
        folder = self.make(session, [])
        names = ("Show - Synced.xml", "Show - Cutdown.xml", "Show - Premiere.xml")
        before = [(folder / n).read_bytes() for n in names]
        self.make(session, events(session[1]))
        assert [(folder / n).read_bytes() for n in names] == before

    def test_one_camera_is_never_cut(self, session):
        folder = self.make(session, [], second=False)
        before = (folder / "Show - Premiere.xml").read_bytes()
        self.make(session, [switch(session[1] + 5, CLOSE)], second=False)
        assert (folder / "Show - Premiere.xml").read_bytes() == before


class TestShots:
    """A live camera whose clip has only part of a line."""

    def placed(self, camera, started, seconds, takes=None):
        from pathlib import Path

        from autocue.conform.media import Clip
        return cli.Placed(camera, Clip(Path(f"{camera}{started}.MP4"), seconds), started, takes=takes or {})

    def test_what_its_clip_lacks_is_left_as_today(self):
        """The live camera rolled two seconds into the line: found by the clock, from the frame it has."""
        main, late = self.placed("A", 100.0, 60.0, {1: 10.0}), self.placed("B", 112.0, 30.0)
        got = cli.shots({"take": 1, "at": 4.0, "start": 0.0, "seconds": 5.0}, 110.0, 25, [(100.0, 200.0, "B")], [main, late])
        assert [(s.at, s.seconds, s.item, s.start) for s in got] == [(4.0, 2.0, None, 0.0), (6.0, 3.0, late, 0.0)]

    def test_no_clip_of_the_moment_no_shots(self):
        main, other = self.placed("A", 100.0, 60.0, {1: 10.0}), self.placed("B", 300.0, 30.0)
        assert cli.shots({"take": 1, "at": 0.0, "start": 0.0, "seconds": 5.0}, 110.0, 25, [(100.0, 200.0, "B")], [main, other]) == []

    def test_the_shots_fill_the_piece_with_no_gap_or_overlap(self):
        main, other = self.placed("A", 100.0, 60.0, {1: 10.013}), self.placed("B", 100.0, 60.0, {1: 10.013})
        spans = [(110.51, 111.33, "B"), (111.33, 113.017, "A"), (113.017, 113.02, "B"), (113.02, 400.0, "A")]
        got = cli.shots({"take": 1, "at": 7.123, "start": 0.0, "seconds": 5.01}, 110.013, 25, spans, [main, other])
        edges = [(round(s.at * 25), round((s.at + s.seconds) * 25)) for s in got]
        assert edges[0][0] == round(7.123 * 25) and edges[-1][1] == round(12.133 * 25)
        assert all(x[1] == y[0] for x, y in zip(edges, edges[1:], strict=False)) and all(y > x for x, y in edges)
