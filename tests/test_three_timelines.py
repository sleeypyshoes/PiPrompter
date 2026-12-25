"""
The one import for Premiere: Everything in sync, and the Auto cut made of
it. One picture track, each shot a multicam clip set to the camera that
was live, with its own sound linked to it: a piece of Everything in sync.
The user chose this form in Premiere on 24 December 2026 ("test 6"), over
the three versions of the cut there were before.
"""

import json
import re
import shutil
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from autocue.conform import check, cli, media
from tests import test_conform
from tests.test_conform import RATE, make_mp4, session  # noqa: F401
from tests.test_live_cuts import switch

CUT, WHOLE = "Auto cut (live switches)", "Everything in sync"


def sound_of(folder):
    whole = media.probe(folder / "C0001.MP4")
    raw = (folder / "C0001.MP4").read_bytes()
    start = raw.index(b"mdat") + 4
    return np.frombuffer(raw[start:start + int(whole.seconds * RATE) * 4], dtype=">i2")[::2]


def make(made, films, events, master=True):
    """films: camera -> [(file, from, until)] in seconds of the forty; events in the same seconds, by camera."""
    folder, rolled, takes = made
    if master:
        test_conform.TestMasters().with_master(folder, rolled, takes)
    sound = sound_of(folder)
    (folder / "C0001.MP4").unlink()
    (folder / "C0001M01.XML").unlink()
    specs = []
    for camera, files in films.items():
        for name, a, b in files:
            make_mp4(folder / name, sound[round(a * RATE):round(b * RATE)])
            specs.append(f"{camera}={folder / name}")
    about = folder / "session_2026-12-04_01-00-00.json"
    told = json.loads(about.read_text(encoding="utf-8"))
    told["events"] = [{"t": rolled + films[c][0][1] + 0.6, "camera": c, "event": "recording"} for c in films] + [
        switch(rolled + at, camera) for at, camera in events]
    about.write_text(json.dumps(told), encoding="utf-8")
    cli.make(folder, cameras=specs, say=lambda line: None)
    text = (folder / "Show - Premiere.xml").read_text(encoding="utf-8")
    return text, (folder / "Report.txt").read_text(encoding="utf-8")


def cut(text, kind):
    root = ET.fromstring(text.split("<!DOCTYPE xmeml>")[1])
    return next((s for s in root.iter("sequence") if s.findtext("name") == f"Show - {kind}"), None)


def files(text, kind=CUT):
    return [s.file.rsplit("/", 1)[1] for s in check.pictures(text)[f"Show - {kind}"]]


class TestTheTwo:
    def test_one_track_of_shots_with_their_sound(self, session):  # noqa: F811
        """Three cameras that begin and end at different times, one of them between two frames."""
        text, report = make(session, {"A": [("A1.MP4", 0, 40)], "B": [("B1.MP4", 1.21, 38)], "C": [("C1.MP4", 2.4, 39)]},
                            [(1, "A"), (5, "B"), (11, "C"), (17, "A")])
        assert list(check.pictures(text)) == [f"Show - {CUT}"]
        assert check.links(text) == check.in_step(text) == check.faults(text) == []
        assert [len(cut(text, k).findall("media/video/track")) for k in (WHOLE, CUT)] == [3, 1]
        assert list(dict.fromkeys(files(text))) == ["A1.MP4", "B1.MP4", "C1.MP4"] and files(text)[-1] == "A1.MP4"
        assert "In its multicam clips, A is Camera 1, B is Camera 2, C is Camera 3" in report and "WARNING" not in report

    def test_every_piece_can_be_any_camera_at_the_same_moment(self, session):  # noqa: F811
        """What Premiere does when another camera is chosen: each angle there is at the same moment of the read, to a frame."""
        text, _ = make(session, {"A": [("A1.MP4", 0, 40)], "B": [("B1.MP4", 1.2, 38)], "C": [("C1.MP4", 2.4, 39)]}, [(1, "A"), (5, "B"), (11, "C")])
        began = {"A1.MP4": 0, "B1.MP4": 30, "C1.MP4": 60}
        flipped = []
        for n in range(3):
            root = ET.fromstring(text.split("<!DOCTYPE xmeml>")[1])
            for multi in root.iter("multiclip"):
                for i, angle in enumerate(multi.findall("angle")):
                    angle.find("activevideoangle").text = "TRUE" if i == n else "FALSE"
            seen = check.pictures(ET.tostring(root, encoding="unicode"))[f"Show - {CUT}"]
            flipped.append({f: s.first + f - s.start + began[s.file.rsplit("/", 1)[1]] for s in seen for f in range(s.start, s.end)})
            assert {s.file.rsplit("/", 1)[1] for s in seen} == {["A1.MP4", "B1.MP4", "C1.MP4"][n]}
        assert flipped[0].keys() == flipped[1].keys() == flipped[2].keys()
        assert all(abs(flipped[0][f] - other[f]) <= 1 for other in flipped[1:] for f in flipped[0])

    def test_one_import_with_one_set_of_clips(self, session):  # noqa: F811
        text, _ = make(session, {"A": [("A1.MP4", 0, 40)], "B": [("B1.MP4", 1, 38)]}, [(1, "A"), (5, "B")])
        assert len(re.findall(r"<pathurl>", text)) == len(set(re.findall(r"<pathurl>[^<]*", text))) == 3       # two films and the mic
        root = ET.fromstring(text.split("<!DOCTYPE xmeml>")[1])
        bins = {b.findtext("name"): b for b in root.iter("bin")}
        assert [s.findtext("name") for s in bins["01 Show"].findall("children/sequence")] == [f"Show - {WHOLE}", f"Show - {CUT}"]
        assert list(bins) == ["Footage", "Camera A", "Camera B", "Audio", "Sequences", "01 Show"]
        assert {m.findtext("name") for m in root.iter("multiclip")} == {"Show - multicam, recording 1 (used by Auto cut)"}
        ids = [e.get("id") for tag in ("sequence", "clipitem") for e in root.iter(tag) if e.find("name") is not None]
        assert len(ids) == len(set(ids))

    def test_four_cameras_have_a_multicam_and_five_do_not(self, session):  # noqa: F811
        folder = session[0]
        copy = folder.parent / "again"
        shutil.copytree(folder, copy)
        films = {c: [(f"{c}1.MP4", n * 0.4, 40)] for n, c in enumerate("ABCD")}
        text, report = make(session, films, [(1, "A"), (5, "D")])
        assert cut(text, CUT).find(".//multiclip") is not None and files(text)[-1] == "D1.MP4" and "D is Camera 4" in report
        text, report = make((copy, session[1], session[2]), {**films, "E": [("E1.MP4", 1.6, 40)]}, [(1, "A"), (5, "E")])
        assert cut(text, CUT).find(".//multiclip") is None and "more than 4 cameras" in report and files(text)[-1] == "E1.MP4"
        assert check.links(text) == check.in_step(text) == []

    def test_a_camera_that_splits_its_files_has_a_multicam_for_each_and_no_cut_for_it(self, session):  # noqa: F811
        """An angle is one file. The join is in the middle of line 3, while the other camera is live: that shot stays whole."""
        text, _ = make(session, {"A": [("A1.MP4", 0, 40)], "B": [("GX010001.MP4", 0, 17.36), ("GX020001.MP4", 17.36, 40)]}, [(1, "B"), (12, "A"), (25, "B")])
        assert list(dict.fromkeys(files(text))) == ["GX010001.MP4", "A1.MP4", "GX020001.MP4"]
        clips = cut(text, CUT).findall("media/video/track/clipitem")
        assert len({c.find("multiclip").get("id") for c in clips}) == 2
        join = 175 + round((17.36 - 15.2) * 25)
        assert not any(abs(i.start - join) <= 2 for i in check.items(cut(text, CUT).find("media/video/track")))
        assert check.faults(text) == check.links(text) == check.in_step(text) == []

    def test_a_live_camera_that_was_not_recording_is_said_and_never_black(self, session):  # noqa: F811
        """B was live from 9 seconds and stopped at 14: line 3 is shown from A, and the report says where."""
        text, report = make(session, {"A": [("A1.MP4", 0, 40)], "B": [("B1.MP4", 0, 14)]}, [(1, "A"), (9, "B")])
        seen = check.pictures(text)[f"Show - {CUT}"]
        assert all(b.start == a.end for a, b in zip(seen, seen[1:], strict=False)) and files(text)[-1] == "A1.MP4" and "B1.MP4" in files(text)
        assert "WARNING: the B was live but not recording at 00:07" in report

    def test_a_camera_not_live_that_was_not_recording_is_said_too(self, session):  # noqa: F811
        _, report = make(session, {"A": [("A1.MP4", 0, 40)], "B": [("B1.MP4", 0, 14)]}, [(1, "A")])
        assert "WARNING" not in report and "The B was not recording at 00:07" in report and "it is black" in report

    def test_one_camera_has_one_plain_cut(self, session):  # noqa: F811
        folder = session[0]
        cli.make(folder, say=lambda line: None)
        names = re.findall(r"<sequence id=\"[^\"]*\"><name>([^<]*)", (folder / "Show - Premiere.xml").read_text(encoding="utf-8"))
        assert names == ["Show - Everything in sync", "Show - Auto cut"]


class TestTheChecks:
    def text(self, made):
        return make(made, {"A": [("A1.MP4", 0, 40)], "B": [("B1.MP4", 1, 38)]}, [(1, "A"), (5, "B"), (16, "A")])[0]

    def test_a_wrong_angle_and_a_wrong_frame_are_found(self, session):  # noqa: F811
        text = self.text(session)
        assert check.faults(text) == check.in_step(text) == []
        wrong = text.replace("<activevideoangle>TRUE</activevideoangle><activeaudioangle>FALSE</activeaudioangle><clip id=\"multiclip-1-angle-2\"/>",
                             "<activevideoangle>FALSE</activevideoangle><activeaudioangle>FALSE</activeaudioangle><clip id=\"multiclip-1-angle-2\"/>", 1)
        assert wrong != text and any("no moment" in w or "not from the same" in w or "picture" in w for w in check.in_step(wrong) + check.faults(wrong))
        assert any("not from the same moment" in w for w in check.in_step(text.replace("<mediadelay>25<", "<mediadelay>26<")))

    def test_a_picture_that_is_not_the_live_camera_stops_the_edit_and_the_last_one_stands(self, session, monkeypatch):  # noqa: F811
        self.text(session)
        folder = session[0]
        before = (folder / "Show - Premiere.xml").read_bytes()
        real = cli.live.spans
        calls = []

        def late(told):         # the log the picture is made from is two seconds out from the one it is held against
            calls.append(1)
            return [(a - 2, b - 2, c) for a, b, c in real(told)]
        honest = cli.against_the_log
        monkeypatch.setattr(cli.live, "spans", late)
        monkeypatch.setattr(cli, "against_the_log", lambda seen, known, followed, fps: honest(
            seen, known, [(a + 2, b + 2, c) for a, b, c in followed], fps))
        for old in ("Show - Synced.xml", "Show - Cutdown.xml"):
            (folder / old).unlink()
        edit = {"fps": 25, "pieces": [{"take": 1, "name": "Line 1", "at": 0.0, "start": 0.2, "seconds": 4.0, "why": "", "fade": False,
                                       "parts": [{"take": 1, "line": 0, "start": 0.2}]}]}
        (folder / "edit_2026-12-04_01-00-00.json").write_text(json.dumps(edit), encoding="utf-8")
        with pytest.raises(RuntimeError, match="was live"):
            cli.make(folder, cameras=[f"A={folder / 'A1.MP4'}", f"B={folder / 'B1.MP4'}"], say=lambda line: None)
        assert calls and (folder / "Show - Premiere.xml").read_bytes() == before


def test_a_piece_whose_first_line_is_not_in_the_clip_keeps_its_sound_in_step(session):  # noqa: F811
    """
    The camera was started in the middle of line 1, so the clip has the
    piece from line 2 on. The mic was then cut from where line 2 is, by
    line 1's own start: seconds out.
    """
    folder, rolled, takes = session
    test_conform.TestMasters().with_master(folder, rolled, takes)
    sound = sound_of(folder)
    make_mp4(folder / "C0001.MP4", sound[:round(9 * RATE)])
    (folder / "C0001M01.XML").unlink()
    make_mp4(folder / "C0009.MP4", sound[round(9.2 * RATE):])
    base = takes[0]["masterAt"]
    piece = {"take": 1, "name": "Lines 1 to 3", "at": 0.0, "start": 0.2, "seconds": 17.0, "why": "", "fade": False,
             "parts": [{"take": t["id"], "line": t["sentence"], "start": round(base + 0.2 - t["masterAt"], 4)} for t in takes[:3]]}
    (folder / "edit_2026-12-04_01-00-00.json").write_text(json.dumps({"fps": 25, "pieces": [piece]}), encoding="utf-8")
    cli.make(folder, say=lambda line: None)
    root = ET.fromstring((folder / "Show - Cutdown.xml").read_text(encoding="utf-8").split("<!DOCTYPE xmeml>")[1])
    mic = check.items(root.findall("sequence/media/audio/track")[-1])
    # One moment of the read after another, from line 1 to the end: never a jump
    assert mic[0].start == 0 and mic[-1].end == 425
    assert all(b.start == a.end and abs(b.first - a.last) <= 1 for a, b in zip(mic, mic[1:], strict=False))


def test_a_line_no_camera_has_all_of_shows_what_there_is(session):  # noqa: F811
    """The one camera was started in the middle of the line: its sound is whole, and the picture is there from where it begins."""
    folder, rolled, takes = session
    test_conform.TestMasters().with_master(folder, rolled, takes)
    sound = sound_of(folder)
    make_mp4(folder / "C0001.MP4", sound[round(5 * RATE):])
    (folder / "C0001M01.XML").unlink()
    piece = {"take": 1, "name": "Line 1", "at": 0.0, "start": 0.2, "seconds": 4.0, "why": "", "fade": False, "parts": [{"take": 1, "line": 0, "start": 0.2}]}
    (folder / "edit_2026-12-04_01-00-00.json").write_text(json.dumps({"fps": 25, "pieces": [piece]}), encoding="utf-8")
    cli.make(folder, say=lambda line: None)
    text = (folder / "Show - Premiere.xml").read_text(encoding="utf-8")
    assert check.links(text) == check.in_step(text) == []
    shot, = check.pictures(text)["Show - Auto cut"]
    assert 0 < shot.start < 100 and shot.end == 100 and shot.first == 0
    heard = check.items(cut(text, "Auto cut").find("media/audio/track"))
    assert heard[0].start == 0 and heard[-1].end == 100 and all(a.end == b.start for a, b in zip(heard, heard[1:], strict=False))
