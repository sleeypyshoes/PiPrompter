"""
A camera that recorded no sound: its clips go by the camera's own clock, as
the nearest clip with sound on the same side of any jump says, and by the
picture. On 23 December 2026 a camera's clock went on by a second between two
clips, and the silent ones before it were put 26 frames out.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from autocue.conform import cli, clocks, media, sync
from autocue.conform.clocks import Witness

NOON = 12 * 3600.0


def clip(began, name, *, sound=True, jumped=0.0, seconds=60.0, camera="A"):
    """A clip that truly began then; its camera's clock is 5 s ahead, and `jumped` more."""
    item = cli.Placed(camera, SimpleNamespace(timecode=began + 5 + jumped, seconds=seconds, fps=25.0, path=SimpleNamespace(name=name)))
    if sound:
        item.started, item.by_sound = began, {1: True, 2: True, 3: True}
    return item


@pytest.fixture(autouse=True)
def no_models(monkeypatch):
    monkeypatch.setattr(cli, "whose", lambda item: f"camera {item.camera}")


@pytest.fixture
def no_picture(monkeypatch):
    monkeypatch.setattr(clocks, "by_picture", lambda *a: None)


class TestTheClock:
    def test_clips_that_agree_either_side_say_when(self):
        one, = clocks.guesses(200, [Witness(100, -5.0, "before"), Witness(400, -5.02, "after")])
        assert (one.started, one.by, one.between) == (195.0, "before", True)

    def test_a_jump_between_them_gives_both_and_chooses_neither(self):
        found = clocks.guesses(200, [Witness(100, -5.0, "before"), Witness(210, -6.0, "after")])
        assert [g.started for g in found] == [195.0, 194.0] and not any(g.between for g in found)

    def test_the_nearest_on_its_own_side_and_not_the_far_side_of_the_jump(self):
        known = [Witness(100, -5.0, "a"), Witness(300, -5.01, "b"), Witness(320, -6.0, "c"), Witness(900, -6.0, "d")]
        assert [g.by for g in clocks.guesses(290, known)] == ["b"]
        assert [g.by for g in clocks.guesses(400, known)] == ["c"]

    def test_nothing_known_says_nothing(self):
        assert clocks.guesses(200, []) == []

    def test_what_other_recordings_noted_is_of_that_camera_and_that_day(self, tmp_path):
        rows = [{"camera": c, "clip": n, "timecode": t, "started": s} for c, n, t, s in
                (("one", "right", 105.0, 100.0), ("two", "other camera", 105.0, 100.0), ("one", "other day", 105.0, 900000.0))]
        clocks.keep(tmp_path, rows)
        (tmp_path / "broken.json").write_text("{", encoding="utf-8")
        found = clocks.beside([tmp_path / clocks.NOTE, tmp_path / "broken.json", tmp_path / "none.json"], "one", 200.0)
        assert [(w.clip, w.offset) for w in found] == [("right", -5.0)]
        assert clocks.beside([tmp_path / clocks.NOTE], "", 200.0) == []


class TestWithoutSound:
    def place(self, *items, notes=()):
        cli.without_sound(list(items), (NOON, NOON + 3000), list(notes), say=lambda line: None)

    def test_it_is_placed_from_the_nearest_clip_and_said_to_be_by_timecode_alone(self, no_picture):
        silent = clip(NOON + 200, "silent", sound=False)
        self.place(clip(NOON, "before"), silent, clip(NOON + 900, "after"))
        assert abs(silent.started - (NOON + 200)) < 1e-6 and silent.alone and "timecode alone" in silent.how and "did not jump" not in silent.how

    def test_across_a_jump_of_a_second_it_is_not_placed(self, no_picture):
        silent = clip(NOON + 200, "silent", sound=False)
        self.place(clip(NOON, "before"), silent, clip(NOON + 900, "after", jumped=1.0))
        assert silent.started is None and "jumped somewhere between before and after" in silent.how

    def test_the_picture_chooses_the_side_of_the_jump(self, monkeypatch):
        truth = NOON + 200
        monkeypatch.setattr(clocks, "by_picture", lambda path, s, other, o, began, guess, fps: (truth, 0.9) if abs(guess - truth) < 2.5 else None)
        for jumped in (0.0, 1.0):
            silent = clip(truth, "silent", sound=False, jumped=jumped)
            self.place(clip(NOON, "before"), silent, clip(NOON + 900, "after", jumped=1.0), clip(NOON + 150, "other", camera="B", seconds=300))
            assert silent.started == truth and not silent.alone and "by its picture, against other" in silent.how

    def test_one_side_only_says_that_a_jump_cannot_be_ruled_out(self, no_picture):
        silent = clip(NOON + 200, "silent", sound=False)
        self.place(silent, clip(NOON + 900, "after"))
        assert silent.alone and "nothing shows that its clock did not jump" in silent.how

    def test_another_recordings_clips_are_asked(self, no_picture, tmp_path):
        clocks.keep(tmp_path, [{"camera": "camera A", "clip": "earlier", "timecode": NOON - 595.0, "started": NOON - 600.0}])
        silent = clip(NOON + 200, "silent", sound=False)
        self.place(silent, notes=[tmp_path / clocks.NOTE])
        assert abs(silent.started - (NOON + 200)) < 1e-6 and "as earlier says" in silent.how

    def test_a_clip_found_by_its_sound_is_left_as_it_is(self, no_picture):
        heard = clip(NOON + 200, "heard", jumped=3.0)
        self.place(clip(NOON, "before"), heard, clip(NOON + 900, "after"))
        assert heard.started == NOON + 200 and not heard.how

    def test_one_placed_by_its_picture_says_how_the_clock_stood_for_the_others(self, monkeypatch):
        """As on 23 December: only clips from after the jump were heard, and one before it could be told by its picture."""
        monkeypatch.setattr(clocks, "by_picture", lambda path, s, other, o, began, guess, fps: (NOON + 300, 0.9) if path.name == "long" else None)
        short, long = clip(NOON + 100, "short", sound=False), clip(NOON + 300, "long", sound=False, seconds=300)
        after = clip(NOON + 900, "after", jumped=1.0)
        self.place(short, long, after, clip(NOON + 290, "other", camera="B", seconds=300), clip(NOON + 90, "other short", camera="B"))
        assert long.pictured and abs(short.started - (NOON + 100)) < 1e-6 and short.alone and "as long says" in short.how

    def test_a_timecode_that_stands_still_between_clips_places_nothing(self, no_picture, tmp_path):
        """The A7 III's went on from clip to clip to the frame, though minutes lay between them."""
        one, two, silent = clip(NOON, "one"), clip(NOON + 200, "two"), clip(NOON + 400, "silent", sound=False)
        for n, item in enumerate((one, two, silent)):
            item.clip.timecode = 1000.0 + 60 * n
        self.place(one, two, silent)
        assert silent.started is None and "stands still" in silent.how
        clocks.keep(tmp_path, [{"camera": "camera A", "clip": str(n), "timecode": 1000.0 + 60 * n, "started": NOON + 200 * n, "seconds": 60.0} for n in range(2)])
        assert clocks.beside([tmp_path / clocks.NOTE], "camera A", NOON) == []

    def test_one_line_found_is_no_witness(self, no_picture):
        weak, silent = clip(NOON, "weak"), clip(NOON + 200, "silent", sound=False)
        weak.by_sound = {1: True}
        self.place(weak, silent)
        assert silent.started is None


class TestOneClipAtATime:
    def test_a_clip_matched_by_chance_inside_another_is_settled_again_or_not_at_all(self):
        long, short = clip(NOON, "long", seconds=400), clip(NOON + 480, "short", seconds=13)
        short.started, short.by_sound, short.takes = NOON + 360, {44: True}, {44: 3.0}
        matches = [{}, {44: (NOON + 363, sync.Match(3.0, 2.4))}]
        cli.one_at_a_time([long, short], matches)
        assert short.started is None and not short.takes and long.started == NOON
        short.started, short.by_sound, short.takes = NOON + 360, {44: True}, {44: 3.0}
        matches[1][50] = (NOON + 484, sync.Match(4.0, 2.1))
        cli.one_at_a_time([long, short], matches)
        assert short.started == NOON + 480 and short.takes == {50: 4.0} and 44 in matches[1]

    def test_a_clip_with_no_whole_line_in_it_is_found_in_the_run(self, tmp_path, monkeypatch):
        rng = np.random.default_rng(5)
        run = (rng.normal(size=60 * media.RATE) * np.repeat(rng.random(60 * 20) ** 3, media.RATE // 20)).astype(np.float32) * 0.1
        monkeypatch.setattr(media, "wav_audio", lambda path: run)
        monkeypatch.setattr(media, "clip_audio", lambda c: run[20 * media.RATE:33 * media.RATE] * 0.4)
        item = clip(NOON, "short", sound=False, seconds=13)
        item.clip.channels = 2
        cli.heard_by_the_run([item], {"masters": [{"file": "run_01.wav", "started": NOON}]}, lambda name: tmp_path, say=lambda line: None)
        assert abs(item.started - (NOON + 20)) < 0.01 and item.heard and cli.witnesses([item]) == [item]


class TestThePicture:
    FPS = 25.0

    def scene(self, seconds=120):
        return np.random.default_rng(3).normal(size=round(seconds * self.FPS)) + 0.0

    def films(self, monkeypatch, scene, began):
        def movement(path, start, seconds, fps):
            first = round((began[path] + start) * fps)
            cut = scene[max(0, first):first + round(seconds * fps)]
            return cut + np.random.default_rng(len(path)).normal(size=len(cut)) * 0.3
        monkeypatch.setattr(clocks, "movement", movement)

    def test_a_guess_a_second_out_is_put_right_to_a_frame(self, monkeypatch):
        self.films(monkeypatch, self.scene(), {"silent": 10.0, "other": 4.0})
        for wrong in (-1.0, 0.0, 1.04):
            began, much = clocks.by_picture("silent", 80, "other", 100, 1004.0, 1010.0 + wrong, self.FPS)
            assert abs(began - 1010.0) < 1.01 / self.FPS and much > clocks.MATCH

    def test_pictures_of_different_things_say_nothing(self, monkeypatch):
        rng = np.random.default_rng(9)
        monkeypatch.setattr(clocks, "movement", lambda path, start, seconds, fps: rng.normal(size=round(seconds * fps)))
        assert clocks.by_picture("silent", 80, "other", 100, 1004.0, 1010.0, self.FPS) is None

    def test_too_little_together_or_no_ffmpeg_says_nothing(self, monkeypatch):
        assert clocks.by_picture("silent", 9, "other", 100, 1004.0, 1010.0, self.FPS) is None
        monkeypatch.setattr(clocks.shutil, "which", lambda name: None)
        assert clocks.movement("silent", 0, 5, self.FPS) is None

    def test_the_cards_own_small_copy_is_read(self, tmp_path):
        (tmp_path / "CLIP").mkdir()
        (tmp_path / "SUB").mkdir()
        film = tmp_path / "CLIP" / "C0001.MP4"
        film.touch()
        assert clocks.small(film) == film
        (tmp_path / "SUB" / "C0001S03.MP4").touch()
        assert clocks.small(film).name == "C0001S03.MP4"


def test_a_name_that_is_only_a_date_is_known_for_one():
    assert all(cli.DATED.fullmatch(n) for n in ("Freestyle 22 Dec 2026 01.20", "Recording 22 Dec 2026 16.12", "Untitled", "autocue_2026-12-22_16-12-54"))
    assert not any(cli.DATED.fullmatch(n) for n in ("Freestyle about ducks", "Script 1", "Recording day"))


def test_a_take_almost_as_long_as_the_clip_is_not_taken_on_trust():
    """It fits in one place only, right or wrong. On 23 December 2026 two short clips were put a second out that way."""
    rng = np.random.default_rng(6)
    sound = rng.normal(size=14 * media.RATE).astype(np.float32)
    assert sync.find(sound[:round(12.6 * media.RATE)], sound[media.RATE:]) is None
    found = sync.find(sound[2 * media.RATE:9 * media.RATE], sound)
    assert found is not None and abs(found.seconds - 2) < 0.01 and found.strength >= sync.SURE
