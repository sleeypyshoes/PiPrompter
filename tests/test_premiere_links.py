"""
What the file for Premiere must hold to, written and read back as Premiere
reads it: a linked clip is found by its track and its place there, crossfades
counted (seen in saved projects, 24 December 2026).
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from autocue.conform import check
from autocue.conform.xml import Multi, Nest, Piece, Source, Timeline, project

FPS = 25


def edit(cuts, *, cameras=2, fps=FPS, takes=("Show",), off=()):
    """cuts: [(where in the take, seconds, camera, fade)], one after another. Every take has the same."""
    lines = []
    films = {}
    for n, take in enumerate(takes):
        mic = Source(Path(f"/m/{take} mic.wav"), 100.0)
        film = [Source(Path(f"/m/{take} {'ABCD'[c]}.MP4"), 100.0 - c, video=(1920, 1080), channels=2) for c in range(cameras)]
        films |= {f.path: f"Camera {'ABCD'[c]}" for c, f in enumerate(film)}
        whole = [Piece(f, c, 0.0, f.seconds, video=c + 1, audio=(2 + 2 * c, 3 + 2 * c), enabled=False) for c, f in enumerate(film)]
        whole.append(Piece(mic, 0.0, 0.0, 100.0, audio=(1,), enabled="mic" not in off))
        nest, multi = Nest(2 * n + 1, f"{take} - {check.WHOLE}", 100.0), Multi(f"{take} - multicam", 100.0, [(f, float(c)) for c, f in enumerate(film)])
        cut, at = [], 0.0
        for g, (start, seconds, camera, fade) in enumerate(cuts, start=1):
            cut += [Piece(nest, at, start, seconds, audio=(1, 2), fade=fade, group=g),
                    Piece(multi, at, start, seconds, video=1, angle=camera, group=g) if cameras > 1 else Piece(film[0], at, start, seconds, video=1, group=g)]
            at += seconds
        lines += [Timeline(f"{take} - {check.WHOLE}", whole, take=take), Timeline(f"{take} - {check.AUTO}", cut, take=take)]
    return project("Show", fps, (1920, 1080), lines, films)


def tree(text):
    return ET.fromstring(text.split("<!DOCTYPE xmeml>")[1])


NONE = [(5, 4, 0, False), (9, 4, 1, False), (13, 4, 0, False)]
ONE = [(5, 4, 0, False), (20, 4, 1, True), (24, 4, 0, False)]
MANY = [(5 + 6 * n, 4, n % 2, n > 0) for n in range(14)]


@pytest.mark.parametrize("cuts", [NONE, ONE, MANY], ids=["no crossfade", "one", "many"])
@pytest.mark.parametrize("cameras", [1, 2])
def test_every_picture_has_its_own_sound(cuts, cameras):
    if cameras == 1:            # with nobody to switch to, a cut is only where something was taken out
        cuts = [(start + n, *rest) for n, (start, *rest) in enumerate(cuts)][:9]
    text = edit(cuts, cameras=cameras)
    assert check.links(text) == check.in_step(text) == check.faults(text) == []
    cut = next(s for s in tree(text).iter("sequence") if s.findtext("name") == "Show - Auto cut")
    fades = [len(t.findall("transitionitem")) for t in cut.findall("media/audio/track")]
    assert fades == [sum(c[3] for c in cuts)] * 2
    assert all(len(c.findall("link")) == 3 for k in ("video", "audio") for c in cut.findall(f"media/{k}/track/clipitem"))


def test_links_that_count_only_the_clips_are_caught():
    """The fault there was: right by the id, and one clip behind in Premiere from the first crossfade on."""
    text = edit(MANY)
    root = tree(text)
    cut = next(s for s in root.iter("sequence") if s.findtext("name") == "Show - Auto cut")
    place = {c.get("id"): n for t in cut.findall("media/audio/track") for n, c in enumerate(t.findall("clipitem"), start=1)}
    for link in cut.iter("link"):
        if link.findtext("mediatype") == "audio":
            link.find("clipindex").text = str(place[link.findtext("linkclipref")])
    said = check.links("<!DOCTYPE xmeml>" + ET.tostring(root, encoding="unicode"))
    assert said and all("linked to" in s for s in said)


@pytest.mark.parametrize("fps", [23.976, 24, 25, 29.97, 30, 50, 59.94])
def test_whole_frames_at_other_rates(fps):
    text = edit([(5.013, 3.333, 0, False), (20.02, 2.777, 1, True), (30.1, 4.01, 0, True)], fps=fps)
    assert check.links(text) == check.in_step(text) == check.faults(text) == []


def test_ids_are_used_once_and_the_multicam_is_written_in_full_once():
    root = tree(edit(MANY, takes=("One", "Two")))
    for tag in ("clipitem", "sequence", "file", "multiclip", "clip"):
        full = [e.get("id") for e in root.iter(tag) if e.find("name") is not None and (tag != "multiclip" or e.find("angle/clip/media") is not None)]
        assert full and len(full) == len(set(full)), tag
    assert len({m.get("id") for m in root.iter("multiclip")}) == 2


def test_sound_is_off_clip_by_clip_and_never_by_the_track():
    text = edit(ONE)
    root = tree(text)
    assert not [t for t in root.iter("track") if t.find("enabled") is not None]
    whole = next(s for s in root.iter("sequence") if s.findtext("name") == "Show - Everything in sync")
    assert [[c.findtext("enabled") for c in t.findall("clipitem")] for t in whole.findall("media/audio/track")] == [["TRUE"]] + [["FALSE"]] * 4
    # Its picture stays on, and a track that is switched off is said to be a fault
    assert {c.findtext("enabled") for c in whole.findall("media/video/track/clipitem")} == {"TRUE"}
    assert any("track is switched" in s for s in check.links(re.sub(r"(<audio>.*?<track[^>]*>)", r"\1<enabled>FALSE</enabled>", text, count=0, flags=re.S)))


def test_each_take_has_a_folder_with_its_name_in_the_order_given():
    root = tree(edit(ONE, takes=("Zebra", "Ant & bee")))
    top = {b.findtext("name"): b for b in root.findall("project/children/bin")}
    assert list(top) == ["Footage", "Audio", "Sequences"]
    assert [(b.findtext("name"), [s.findtext("name") for s in b.findall("children/sequence")]) for b in top["Sequences"].findall("children/bin")] == [
        ("01 Zebra", ["Zebra - Everything in sync", "Zebra - Auto cut"]), ("02 Ant & bee", ["Ant & bee - Everything in sync", "Ant & bee - Auto cut"])]
