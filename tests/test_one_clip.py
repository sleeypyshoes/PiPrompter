"""The edit is cut only where the live camera changed or something was taken out: no moment twice, no holes."""

import json
import re
import shutil
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from autocue import linecheck
from autocue.conform import check as cuts_check
from autocue.conform import cli
from autocue.wavs import wav_header

from . import test_conform, test_live_cuts

session = test_conform.session      # the made-up session, as a fixture
CLOSE, WIDE = test_live_cuts.CLOSE, test_live_cuts.WIDE
LEAD = 0.25
AFTER = 0.35


async def quiet(_message):
    pass


def opened(folder, lines, rate=48000, seconds=40.0, loud=(), name="run_01_01-00-00.wav", freestyle=True):
    """
    A recording with a run and its takes: lines is (first word, last word,
    more) in seconds into the run, two words a second. Each take's own
    sound reaches past both ends, as the prompter keeps it.
    """
    check = linecheck.LineCheck(folder, quiet)
    (folder / "audio_x").mkdir(exist_ok=True)
    sound = np.zeros(int(seconds * rate), dtype="<f4")
    for a, b in [(a, b) for a, b, *_ in lines] + list(loud):
        part = sound[int(a * rate):int(b * rate)]
        part[:] = 0.3 * np.sin(np.arange(len(part)) * 0.05)
    path = folder / "audio_x" / name
    path.write_bytes(wav_header(rate, len(sound)) + sound.tobytes())
    check.masters.append({"file": f"audio_x/{name}", "rate": rate, "seconds": seconds, "started": 1000.0})
    first = len(check.results) + 1
    for n, (a, b, *more) in enumerate(lines, start=first):
        count = max(1, round((b - a) * 2))
        step = (b - a) / count
        take = {"id": n, "sentence": n, "take": 1, "text": f"Line {n}.", "heard": f"Line {n}.", "at": 1000.0 + b, "duration": b - a,
                "audioLead": LEAD, "audioLength": round(b - a + LEAD + AFTER, 3), "audio": f"audio_x/take_{n:04d}.wav", "audioRate": 16000,
                "master": f"audio_x/{name}", "masterAt": round(a - LEAD, 4), "falseStart": False, "rating": "", "freestyle": freestyle,
                "words": [[f"w{n}.{i}", round(i * step * 1000), round((i + 1) * step * 1000)] for i in range(count)]}
        take.update(more[0] if more else {})
        check.results.append(take)
    return check


def in_run(check):
    """The edit's pieces as (from, until) in the run, and why each begins."""
    zero = {t["id"]: t["masterAt"] for t in check.results}
    return [(round(zero[p["take"]] + p["start"], 2), round(zero[p["take"]] + p["start"] + p["seconds"], 2)) for p in check.edit_pieces()], \
        [p["why"] for p in check.edit_pieces()]


def sound_cut(check):
    """The first track of the edit's own XML: (start, end, in, out) in frames."""
    return [tuple(int(re.search(rf"<{k}>(-?\d+)</{k}>", item).group(1)) for k in ("start", "end", "in", "out"))
            for item in re.findall(r"<clipitem .*?</clipitem>", check.edit_xml(), re.S)]


class TestWhereTheSoundIsCut:
    @pytest.mark.parametrize("rate", [44100, 48000, 96000])
    def test_lines_read_straight_on_are_one_clip(self, tmp_path, rate):
        """A breath, no pause at all, and a long pause between them: all kept, and nothing twice."""
        check = opened(tmp_path, [(1, 4), (4.3, 7), (7, 10), (13.5, 16)], rate)
        assert in_run(check) == ([(0.76, 16.36)], [""]) or in_run(check) == ([(0.76, 16.35)], [""])
        assert check.edit_pieces()[0]["name"] == "Lines 1 to 4" and len(check.edit_pieces()[0]["parts"]) == 4
        assert len(sound_cut(check)) == 1

    def test_two_lines_run_together_are_not_heard_twice_where_one_is_taken_out(self, tmp_path):
        """Line 2 was deleted. Its neighbours touch it, so neither may bring any of its words along."""
        check = opened(tmp_path, [(1, 4), (4, 7, {"out": True}), (7, 10)])
        spans, why = in_run(check)
        assert spans == [(0.76, 4.0), (7.0, 10.36)] and why == ["", "a deleted line"]

    def test_a_deleted_line_at_the_start_and_the_end(self, tmp_path):
        check = opened(tmp_path, [(1, 3, {"out": True}), (3, 6), (6.4, 9), (9.1, 11, {"out": True})])
        spans, why = in_run(check)
        assert why == [""] and spans[0][0] == 3.0 and 9.0 <= spans[0][1] <= 9.08

    def test_the_go_before_is_cut_and_the_last_one_kept(self, tmp_path):
        check = opened(tmp_path, [(1, 4), (4.5, 7, {"sentence": 2}), (7.2, 10, {"sentence": 2, "take": 2}), (10.5, 12)])
        spans, why = in_run(check)
        assert why == ["", "another go at the line"] and [p["name"] for p in check.edit_pieces()] == ["Line 1 take 1", "Lines 2 to 4"]
        assert spans[0][1] <= 4.5 and 7.0 <= spans[1][0] <= 7.2

    def test_a_line_read_again_at_the_end_goes_in_its_place(self, tmp_path):
        """A pickup: the edit goes to it and back, and no moment is used twice."""
        check = opened(tmp_path, [(1, 3), (3.2, 5, {"sentence": 2}), (5.2, 8), (12, 14, {"sentence": 2, "take": 2})])
        spans, why = in_run(check)
        assert len(spans) == 3 and why[1:] == ["another go at the line", "read at another time"]
        assert spans[1][0] > 8 and spans[2][0] >= 5.0

    def test_words_cut_from_a_line(self, tmp_path):
        """In the middle, at its end and at its beginning; the parts either side of a cut are the words that stay."""
        check = opened(tmp_path, [(1, 5, {"cut": [3, 4]}), (5.2, 8, {"cut": [0]}), (8.1, 10)])
        spans, why = in_run(check)
        assert why == ["", "words cut from the line", "words cut from the line"]
        assert spans[0][1] <= 2.54 and 3.46 <= spans[1][0] <= 3.52
        assert spans[1][1] <= 5.24 and spans[2][0] >= 5.6

    def test_silence_is_left_alone_unless_asked(self, tmp_path):
        check = opened(tmp_path, [(1, 6)])
        check.results[0]["words"] = [["a", 0, 500], ["b", 4000, 5000]]
        assert len(check.edit_pieces()) == 1
        check.configure({"shorten_pauses": 2.0})
        assert in_run(check)[1] == ["", "a long pause cut short"]

    def test_the_sound_crosses_over_words_run_together_but_never_with_words_that_are_kept(self, tmp_path):
        """Cut end on end, loud words click. The frame borrowed is of what was taken out, never one the edit plays."""
        check = opened(tmp_path, [(1, 4), (4, 7, {"out": True}), (7, 10)])
        assert [p["fade"] for p in check.edit_pieces()] == [False, True]
        # Line 2's good go is at the end: line 1 is followed at once by line 3 in the recording, which the edit plays later
        check = opened(tmp_path, [(1, 3), (3, 6, {"sentence": 3}), (12, 14, {"sentence": 2})])
        spans, _ = in_run(check)
        assert spans[0][1] == 3.0 and [p["fade"] for p in check.edit_pieces()] == [False, False, False]

    def test_two_runs_are_cut_between(self, tmp_path):
        check = opened(tmp_path, [(1, 4), (4.2, 6)])
        more = opened(tmp_path, [(1, 3)], name="run_02_01-10-00.wav")
        check.masters += more.masters
        check.results += [{**more.results[0], "id": 3, "sentence": 3}]
        assert in_run(check)[1] == ["", "another session"]

    def test_something_said_between_scripted_lines_is_still_left_out(self, tmp_path):
        """An aside is in no take. A quiet pause of the same length stays, and so does anything between a freestyle's lines."""
        assert in_run(opened(tmp_path, [(1, 4), (8, 10)], loud=[(5, 6.5)], freestyle=False))[1] == ["", "something said between the lines"]
        assert in_run(opened(tmp_path, [(1, 4), (8, 10)], freestyle=False))[1] == [""]
        assert in_run(opened(tmp_path, [(1, 4), (8, 10)], loud=[(5, 6.5)]))[1] == [""]

    def test_a_go_with_no_words_noted_is_still_a_go(self, tmp_path):
        assert in_run(opened(tmp_path, [(1, 4), (5, 7, {"falseStart": True, "words": []}), (8, 10)]))[1] == ["", "another go at the line"]

    def test_the_subtitles_fit_the_new_cuts(self, tmp_path):
        """Each word is where it is said in the edit, with the pauses in it; a line begins a title of its own."""
        check = opened(tmp_path, [(1, 3), (5, 7), (7, 9, {"out": True}), (9, 11)])
        srt = check.edit_subtitles()
        starts = [sum(float(x) * s for x, s in zip(m.replace(",", ".").split(":"), (3600, 60, 1), strict=True))
                  for m in re.findall(r"(\S+) -->", srt)]
        at = {p["parts"][0]["line"]: p["at"] for p in check.edit_pieces()}
        assert starts == [pytest.approx(0.24, abs=0.03), pytest.approx(4.24, abs=0.03), pytest.approx(at[4], abs=0.03)]
        assert "w3" not in srt

    def test_the_sound_edit_has_the_same_cuts(self, tmp_path):
        check = opened(tmp_path, [(1, 4), (4, 7), (7, 8, {"out": True}), (8, 10)])
        cuts, _runs, missing = check.voiceover_plan()
        assert missing == 0 and [c["name"] for c in cuts] == ["Lines 1 to 2", "Line 4 take 1"]
        assert [round(c["seconds"], 4) for c in cuts] == [p["seconds"] for p in check.edit_pieces()]


class TestThePremiereFiles:
    """Two cameras and a run: lines at 3 to 7, 9.52 to 12.52, 15.2 to 20.2 and 30.04 to 32.54 seconds after they rolled."""

    def make(self, session, events=(), rate=48000, **changed):
        folder, rolled, takes = session
        test_conform.TestMasters().with_master(folder, rolled, takes)
        if rate != 48000:
            from autocue.wavs import read_wav
            run = folder / "run_01_01-00-00.wav"
            _, whole = read_wav(run)
            n = round(len(whole) * rate / 48000)
            sound = np.interp(np.arange(n) / rate, np.arange(len(whole)) / 48000, whole).astype("<f4")
            run.write_bytes(wav_header(rate, n) + sound.tobytes())
        check = linecheck.LineCheck(folder, quiet)
        (folder / "audio_x").mkdir(exist_ok=True)
        shutil.copyfile(folder / "run_01_01-00-00.wav", folder / "audio_x" / "run_01_01-00-00.wav")
        for n, take in enumerate(takes):
            count = round(take["duration"] * 2)
            take.update(words=[[f"w{i}", i * 500, i * 500 + 450] for i in range(count)], freestyle=True, **changed.get(f"line{n + 1}", {}))
        check.results = takes
        check.masters = [{"file": "audio_x/run_01_01-00-00.wav", "rate": rate, "seconds": 41.0, "started": rolled - 1}]
        pieces = check.edit_pieces()
        (folder / "edit_2026-12-04_01-00-00.json").write_text(json.dumps({"fps": 25, "pieces": pieces}), encoding="utf-8")
        test_live_cuts.TestTheEditFollows().make(session, list(events))
        text = (folder / "Show - Premiere.xml").read_text(encoding="utf-8")
        assert cuts_check.faults(text) == []
        tree = ET.fromstring(text.split("<!DOCTYPE xmeml>")[1])
        cutdown = next(s for s in tree.iter("sequence") if s.findtext("name") in ("Show - Auto cut", "Show - Auto cut (live switches)"))
        return pieces, {(k, n): cuts_check.items(t) for k in ("video", "audio") for n, t in enumerate(cutdown.findall(f"media/{k}/track"), 1)}, \
            (folder / "Report.txt").read_text(encoding="utf-8")

    @pytest.mark.parametrize("rate", [44100, 48000])
    def test_nothing_taken_out_and_no_switches_is_one_clip(self, session, rate):
        pieces, tracks, report = self.make(session, rate=rate)
        assert len(pieces) == 1 and all(len(t) == 1 for t in tracks.values())
        assert "one piece from beginning to end" in report

    def test_a_switch_cuts_the_picture_and_its_sound_runs_on(self, session):
        r = session[1]
        _, tracks, _ = self.make(session, [test_live_cuts.switch(r + 1, CLOSE), test_live_cuts.switch(r + 8, WIDE), test_live_cuts.switch(r + 16, CLOSE)])
        assert ("video", 2) not in tracks
        shots = tracks[("video", 1)]
        for side in (1, 2):
            sound = tracks[("audio", side)]
            assert [(c.start, c.end) for c in sound] == [(c.start, c.end) for c in shots]
            assert all(b.first == a.last for a, b in zip(sound, sound[1:], strict=False))
        assert len(shots) == 3 and all(b.start == a.end for a, b in zip(shots, shots[1:], strict=False))
        # The mic and both cameras are still at the same moment of the read at every cut
        assert len({c.first - c.start for c in shots}) == 1 and shots[0].start == 0

    def test_a_removal_cuts_picture_and_sound_at_the_same_frame(self, session):
        pieces, tracks, report = self.make(session, line2={"out": True})
        assert [p["why"] for p in pieces] == ["", "a deleted line"]
        assert [c.start for c in tracks[("audio", 1)]] == [c.start for c in tracks[("video", 1)]] and len(tracks[("audio", 1)]) == 2
        assert "cut 1 time: 1 for a deleted line" in report

    def test_a_switch_in_the_middle_of_a_deleted_line(self, session):
        """The camera changes at the join, once: there is no shot of a frame or two, and no extra cut."""
        r = session[1]
        _, tracks, _ = self.make(session, [test_live_cuts.switch(r + 1, CLOSE), test_live_cuts.switch(r + 11, WIDE)], line2={"out": True})
        assert [c.start for c in tracks[("video", 1)]] == [c.start for c in tracks[("audio", 1)]]
        assert len({c.source for c in tracks[("video", 1)]}) == 2

    def test_a_switch_close_to_a_removal(self, session):
        r = session[1]
        _, tracks, _ = self.make(session, [test_live_cuts.switch(r + 1, CLOSE), test_live_cuts.switch(r + 15.6, WIDE)], line2={"out": True})
        assert len(tracks[("audio", 1)]) == len(tracks[("video", 1)]) == 3

    def test_the_sound_crosses_over_a_cut_with_room_either_side(self, session):
        """As Premiere writes it: the clips' own edges are -1 there, and each reaches a frame across."""
        folder = session[0]
        self.make(session, line2={"out": True})
        text = (folder / "Show - Cutdown.xml").read_text(encoding="utf-8")
        assert text.count("<transitionitem>") == text.count("KGAudioTransCrossFade0dB") > 0
        assert text.count("<end>-1</end>") == text.count("<start>-1</start>") == text.count("<transitionitem>")
        assert "<transitionitem>" not in text[:text.index("<audio>", text.index("</video>"))]

    def test_a_camera_that_stopped_part_way_keeps_its_picture_until_then(self, session):
        """The one long piece runs on past the end of a clip: only what the clip lacks goes without, and the sound is whole."""
        folder, rolled, takes = session
        half = test_conform.TestARecordingCutIntoFiles()
        half.cut_up(folder, 24.0)
        (folder / "GX020001.MP4").unlink()
        test_conform.TestMasters().with_master(folder, rolled, takes)
        base = min(t["masterAt"] for t in takes)
        piece = {"take": 1, "name": "Lines 0 to 3", "at": 0.0, "start": 0.2, "seconds": 29.0, "why": "", "fade": False,
                 "parts": [{"take": t["id"], "line": t["sentence"], "start": round(base + 0.2 - t["masterAt"], 4)} for t in takes]}
        (folder / "edit_2026-12-04_01-00-00.json").write_text(json.dumps({"fps": 25, "pieces": [piece]}), encoding="utf-8")
        cli.make(folder, say=lambda line: None)
        tree = ET.fromstring((folder / "Show - Cutdown.xml").read_text(encoding="utf-8").split("<!DOCTYPE xmeml>")[1])
        picture = cuts_check.items(tree.findall("sequence/media/video/track")[0])
        mic = [cuts_check.items(t) for t in tree.findall("sequence/media/audio/track")][-1]
        assert len(picture) == 1 and 520 <= picture[0].end <= 526
        assert mic[-1].end == 725 and all(b.start == a.end for a, b in zip(mic, mic[1:], strict=False))


class TestTheCheck:
    """Whatever puts a fault in the cuts, the finished file is read back and it is found."""

    def xml(self, *clips):
        body = "".join(f'<clipitem><duration>1000</duration><start>{a}</start><end>{b}</end><in>{c}</in><out>{d}</out><file id="f"/></clipitem>'
                       for a, b, c, d in clips)
        return ('<sequence id="s"><name>X - Cutdown</name><rate><timebase>25</timebase></rate><media><audio><track>'
                f'{body}</track></audio></media></sequence>')

    def test_a_good_one_passes(self):
        assert cuts_check.faults(self.xml((0, 50, 0, 50), (50, 100, 80, 130))) == []

    @pytest.mark.parametrize("clips, said", [
        (((0, 50, 0, 50), (50, 100, 40, 90)), "10 frames are played twice"),
        (((0, 50, 0, 50), (45, 95, 80, 130)), "overlap by 5 frames"),
        (((0, 50, 0, 50), (55, 105, 80, 130)), "a gap of 5 frames"),
        (((0, 50, 0, 50), (50, 100, 50, 100)), "a cut where nothing changes"),
        (((0, 50, 0, 40),), "not as long as its place"),
        (((0, 50, 990, 1040),), "past the end of its file")])
    def test_each_fault_is_said(self, clips, said):
        assert any(said in f for f in cuts_check.faults(self.xml(*clips)))

    def test_an_edit_with_a_fault_is_not_made_and_the_last_one_stands(self, session, monkeypatch):
        folder = session[0]
        both = TestThePremiereFiles()
        both.make(session)
        before = (folder / "Show - Premiere.xml").read_bytes()
        pieces = json.loads((folder / "edit_2026-12-04_01-00-00.json").read_text(encoding="utf-8"))
        one = pieces["pieces"][0]
        pieces["pieces"] = [{**one, "seconds": 10.0}, {**one, "at": 10.0, "seconds": 5.0}]          # the same moment again
        (folder / "edit_2026-12-04_01-00-00.json").write_text(json.dumps(pieces), encoding="utf-8")
        with pytest.raises(RuntimeError, match="didn't pass the check.*played twice"):
            cli.make(folder, say=lambda line: None)
        assert (folder / "Show - Premiere.xml").read_bytes() == before


def test_the_pause_setting_is_never_unless_chosen():
    """It was on at 1.5 seconds out of the box, so a saved one says nothing about what was wanted: it goes by a new name."""
    from autocue.conform.launcher import __file__ as here
    static = __import__("pathlib").Path(here).parents[1] / "static"
    assert linecheck.DEFAULTS["shorten_pauses"] == 0 and "trim_pauses" not in linecheck.DEFAULTS
    assert '"shorten_pauses": 0' in (static.parent / "config.py").read_text(encoding="utf-8")
    for page in ("index.html", "remote.html"):
        text = (static / page).read_text(encoding="utf-8")
        assert "trim_pauses" not in text and "shorten_pauses == null ? 0" in text


class TestTheMulticamClip:
    """As Final Cut writes a multiclip, which Premiere documents as a multi-camera sequence."""

    def test_it_is_written_once_with_each_camera_in_step_and_the_live_one_marked(self, tmp_path):
        from autocue.conform.xml import Multi, Piece, Source, Timeline, project
        films = [Source(tmp_path / f"{n}.mp4", 20 - n, video=(1920, 1080), fps=25) for n in range(3)]
        multi = Multi("All", 20, [(f, float(n)) for n, f in enumerate(films)])
        text = project("X", 25, (1920, 1080), [Timeline("X - Cutdown", [
            Piece(multi, at, start, 2, "", video=1, angle=angle) for at, start, angle in ((0, 1, 0), (2, 3, 2), (4, 9, 2))])])
        root = ET.fromstring(text.split("<!DOCTYPE xmeml>")[1])
        made = root.findall(".//sequence//track/clipitem/multiclip")
        assert [[a.findtext("activevideoangle") for a in m].index("TRUE") for m in ([*m.findall("angle")] for m in made)] == [0, 2, 2]
        assert {m.get("id") for m in made} == {"multiclip-1"} and all(m.findtext("collapsed") == "FALSE" for m in made)
        assert [d.text for d in root.iter("mediadelay")] == ["0", "25", "50"]             # said once, where it is written in full
        assert len(root.findall(".//bin/children/clip")) == 3                              # and every camera is in the project
        ids = [c.get("id") for c in root.iter("clipitem")]
        assert len(ids) == len(set(ids))
