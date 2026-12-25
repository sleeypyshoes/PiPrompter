"""
Cards of every maker (asked for on 2026-12-21, HANDOVER-ingest-prompter.md step 2): known for what they are, read only,
small copies kept as proxies, RAW kept and said to be of no use to the edit, a long recording's parts taken together.
The folders and names are from the makers' own documents and other people's cards; none has met a real card yet.
"""

import os
import sys
from pathlib import Path

import pytest

from autocue.conform import cards
from autocue.conform.cards import card_at, films, kept_as, maker, raw_said, recordings, sorted_out

pytest.importorskip("pyftpdlib")
sys.path.insert(0, str(Path(__file__).parent))
from test_ftpin import clip  # noqa: E402
from test_ingest import settle, volume  # noqa: E402
from test_ingest_safe import SHOT, STAMP, rig  # noqa: E402


def put(root, *names, data=b"x", at=None):
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if at is not None:
            os.utime(path, (at, at))
    return root


CARDS = [("DJI", "DCIM/DJI_001/DJI_20261221230405_0001_D.MP4"), ("GoPro", "DCIM/100GOPRO/GX010012.MP4"),
         ("Canon", "DCIM/100CANON/MVI_0001.MP4"), ("Canon", "DCIM/100EOSR5/ABCD0001.MP4"), ("Nikon", "DCIM/100NIKON/DSC_0001.MOV"),
         ("Nikon", "DCIM/100NZ6_3/DSC_0001.NEV"), ("Panasonic", "DCIM/100_PANA/P1000001.MOV"), ("Sony", "M4ROOT/CLIP/C0001.MP4"),
         ("Sony", "PRIVATE/M4ROOT/CLIP/C0001.MP4")]


class TestWhatIsACard:
    @pytest.mark.parametrize(("who", "name"), CARDS)
    def test_each_makers(self, tmp_path, who, name):
        found = card_at(put(tmp_path, name))
        assert found is not None and maker(found) == who
        assert [p.relative_to(tmp_path).as_posix() for p in films(found)] == [name]

    @pytest.mark.parametrize("name", ["DCIM/100APPLE/IMG_0001.MOV", "DCIM/100ANDRO/VID_0001.mp4", "DCIM/Camera/20261221.mp4",
                                      "DCIM/Holiday/DJI_0001.MP4", "Films/film.mp4", "DCIM/film.mp4"])
    def test_a_phone_or_a_drive_of_films_is_not_one(self, tmp_path, name):
        assert card_at(put(tmp_path, name)) is None

    def test_the_drive_recordings_go_to_is_not_one(self, tmp_path):
        """Even with a card's folders copied onto it: it has to stay writable."""
        put(tmp_path, "DCIM/100GOPRO/GX010012.MP4", "Autocue/2026-12-21/notes.txt")
        assert card_at(tmp_path) is None

    def test_canons_reels_beside_dcim(self, tmp_path):
        put(tmp_path, "DCIM/100EOSR5/ABCD0001.MP4", "CRM/REEL_0001/A001C001.CRM")
        assert len(films(card_at(tmp_path))) == 2

    def test_finder_leftovers_are_no_clips(self, tmp_path):
        assert len(films(card_at(put(tmp_path, "DCIM/100GOPRO/GX010012.MP4", "DCIM/100GOPRO/._GX010012.MP4")))) == 1


class TestSmallCopies:
    @pytest.mark.parametrize(("folder", "whole", "small", "kept"), [
        ("DCIM/DJI_001", "DJI_20261221230405_0001_D.MP4", "DJI_20261221230405_0001_D.LRF", "DJI_20261221230405_0001_D_Proxy.MP4"),
        ("DCIM/100GOPRO", "GX010012.MP4", "GL010012.LRV", "GX010012_Proxy.MP4"),
        ("DCIM/100GOPRO", "GH010012.MP4", "GL010012.LRV", "GH010012_Proxy.MP4"),
        ("DCIM/100CANON", "ABCD0001.MP4", "ABCD0001_Proxy.MP4", "ABCD0001_Proxy.MP4"),
        ("DCIM/100NIKON", "DSC_0001.MOV", "DSC_0001.MP4", "DSC_0001_Proxy.MP4")])
    def test_is_known_for_one_and_called_one(self, tmp_path, folder, whole, small, kept):
        card = card_at(put(tmp_path, f"{folder}/{whole}", f"{folder}/{small}"))
        clips, copies, alone = sorted_out(card)
        assert [p.name for p in clips] == [whole] and [p.name for p in copies[clips[0]]] == [small] and not alone
        assert kept_as(copies[clips[0]][0]) == kept and kept_as(clips[0]) == whole

    def test_the_mp4_beside_a_raw_nev_is_what_the_edit_uses(self, tmp_path):
        """Not a proxy: a RAW clip the edit cannot open must not leave the recording with nothing."""
        clips, copies, _alone = sorted_out(card_at(put(tmp_path, "DCIM/100NIKON/DSC_0001.NEV", "DCIM/100NIKON/DSC_0001.MP4")))
        assert sorted(p.suffix for p in clips) == [".MP4", ".NEV"] and not copies

    def test_one_with_no_clip_is_said_to_be_alone(self, tmp_path):
        clips, _copies, alone = sorted_out(card_at(put(tmp_path, "DCIM/100GOPRO/GL010012.LRV")))
        assert not clips and [p.name for p in alone] == ["GL010012.LRV"]


class TestRaw:
    def test_what_is_said(self):
        assert raw_said([Path("a.MP4")]) == ""
        assert raw_said([Path("a.CRM")]) == ("1 RAW clip (CRM) kept and delivered, but the edit can't use RAW: "
                                             "set the camera to MP4 or MOV")
        assert raw_said([Path("a.NEV"), Path("a.MP4")]).endswith("it uses the MP4 the camera made of each")


class TestLongRecordings:
    def test_gopros_chapters_are_one(self, tmp_path):
        names = ["GX010007.MP4", "GX010008.MP4", "GX020007.MP4", "GX030007.MP4", "GOPR0009.MP4", "GP010009.MP4"]
        found = recordings(films(card_at(put(tmp_path, *(f"DCIM/100GOPRO/{n}" for n in names)))), lambda p: None)
        assert sorted([p.name for p in parts] for parts in found) == [
            ["GOPR0009.MP4", "GP010009.MP4"], ["GX010007.MP4", "GX020007.MP4", "GX030007.MP4"], ["GX010008.MP4"]]

    @pytest.mark.parametrize(("size", "gap", "parts"), [(4000, 0, [2]), (4000, 30, [1, 1]), (100, 0, [1, 1])])
    def test_others_by_size_and_time(self, tmp_path, monkeypatch, size, gap, parts):
        """The next file began as the last one, full, ended. A short one was stopped by somebody."""
        monkeypatch.setattr(cards, "SPLIT_AT", 3500)
        put(tmp_path, "DCIM/DJI_001/DJI_0001.MP4", data=b"x" * size, at=SHOT)
        put(tmp_path, "DCIM/DJI_001/DJI_0002.MP4", data=b"x" * 50, at=SHOT + 60 + gap)
        assert [len(p) for p in recordings(films(card_at(tmp_path)), lambda p: 60.0)] == parts


async def bring(tmp_path, card):
    media, queue, _fake, footage = rig(tmp_path, volume("/dev/sda1", mount=str(card), label="NO NAME"))
    queue.start()
    try:
        await footage.scan()
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] in ("done", "failed", "skipped"))
    finally:
        await queue.stop()
    target = footage.target(STAMP)
    return media, queue, footage, sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file() and p.name != "cameras.json")


class TestCopiedIn:
    async def test_a_dji_clip_with_its_small_copy(self, tmp_path):
        card = tmp_path / "card"
        put(card, "DCIM/DJI_001/DJI_0001.MP4", data=clip(SHOT + 10, 30), at=SHOT + 40)
        put(card, "DCIM/DJI_001/DJI_0001.LRF", data=clip(SHOT + 10, 30), at=SHOT + 40)
        _media, queue, footage, got = await bring(tmp_path, card)
        assert [n.split("/")[-1] for n in got] == ["DJI_0001.MP4", "DJI_0001_Proxy.MP4"]
        assert any(n.endswith("Proxy/DJI_0001_Proxy.MP4") for n in got)
        assert "1 clip and 1 proxy" in queue.jobs[STAMP]["stages"]["ingest"]["message"]
        assert footage.wanted(STAMP, next(iter(footage.cards.values()))) == []      # nothing is asked for twice

    async def test_the_same_number_in_two_folders(self, tmp_path):
        """A camera begins its numbers again after 9999, or in a new folder: two clips, both kept."""
        card = tmp_path / "card"
        one, two = clip(SHOT + 10, 30), clip(SHOT + 100, 40)
        put(card, "DCIM/100CANON/MVI_0001.MP4", data=one, at=SHOT + 40)
        put(card, "DCIM/101CANON/MVI_0001.MP4", data=two, at=SHOT + 140)
        media, _queue, footage, got = await bring(tmp_path, card)
        assert len(got) == 2 and {(footage.target(STAMP) / n).read_bytes() for n in got} == {one, two}

    async def test_raw_is_kept_and_said(self, tmp_path):
        card = put(tmp_path / "card", "DCIM/100NIKON/DSC_0001.NEV", data=b"raw" * 99, at=SHOT + 40)
        _media, queue, _footage, got = await bring(tmp_path, card)
        assert [n.split("/")[-1] for n in got] == ["DSC_0001.NEV"]
        assert "the edit can't use RAW: set the camera to MP4 or MOV" in queue.jobs[STAMP]["stages"]["ingest"]["message"]

    async def test_the_card_is_as_it_was(self, tmp_path):
        card = put(tmp_path / "card", "DCIM/100GOPRO/GX010001.MP4", "DCIM/100GOPRO/GL010001.LRV", data=clip(SHOT + 10, 30), at=SHOT + 40)
        before = {p: (p.stat().st_mtime, p.read_bytes()) for p in card.rglob("*") if p.is_file()}
        await bring(tmp_path, card)
        assert {p: (p.stat().st_mtime, p.read_bytes()) for p in card.rglob("*") if p.is_file()} == before

    async def test_a_long_recording_comes_whole(self, tmp_path):
        """GoPro's parts: only the last ends when the recording did, and the others are not left behind."""
        card = tmp_path / "card"
        put(card, "DCIM/100GOPRO/GX010001.MP4", data=clip(SHOT - 4000, 1800), at=SHOT - 2200)
        put(card, "DCIM/100GOPRO/GX020001.MP4", data=clip(SHOT - 2200, 2240), at=SHOT + 40)
        put(card, "DCIM/100GOPRO/GX010002.MP4", data=clip(SHOT - 9000, 60), at=SHOT - 8940)
        _media, _queue, _footage, got = await bring(tmp_path, card)
        assert sorted(n.split("/")[-1] for n in got) == ["GX010001.MP4", "GX020001.MP4"]


class TestAFreshCard:
    @pytest.mark.parametrize("folder", ["DCIM", "M4ROOT", "PRIVATE/M4ROOT", "M4ROOT/CLIP"])
    async def test_one_just_formatted_is_never_mounted_to_write_to(self, tmp_path, folder):
        card = tmp_path / "card"
        (card / folder).mkdir(parents=True)
        _media, _queue, fake, footage = rig(tmp_path, volume("/dev/sda1"))
        fake.where["/dev/sda1"] = str(card)
        await footage.scan()
        assert fake.did == [("mount", "/dev/sda1", "ro")] and footage.cards["/dev/sda1"]["clips"] == 0

    def test_a_drive_recordings_go_to_with_an_empty_dcim_is_not_one(self, tmp_path):
        (tmp_path / "DCIM").mkdir()
        (tmp_path / "Autocue").mkdir()
        assert card_at(tmp_path) is None


class TestOneCardIsOneCamera:
    async def test_one_number_in_two_folders_is_not_two_cameras(self, tmp_path):
        from autocue.conform import cameras, cli
        card = tmp_path / "card"
        one, two = clip(SHOT + 10, 30), clip(SHOT + 100, 40)
        put(card, "DCIM/100CANON/MVI_0001.MP4", data=one, at=SHOT + 40)
        put(card, "DCIM/101CANON/MVI_0001.MP4", data=two, at=SHOT + 140)
        _media, _queue, footage, _got = await bring(tmp_path, card)
        filed = cameras.layout(footage.target(STAMP))
        assert {f.camera for f in filed} == {"A"} and len({(f.into, f.path.name) for f in filed}) == 2
        # And where it is delivered, on the editor's computer, where nothing but the folders says so
        sent = tmp_path / "Footage"
        for f in filed:
            put(sent, f"{f.into}/{f.path.name}".lstrip("/"), data=f.path.read_bytes())
        assert {f.camera for f in cameras.layout(sent)} == {"A"}
        specs, named = cli.by_camera(sent)
        assert not named and len(specs) == 2 and all(s.startswith("A=") for s in specs)
