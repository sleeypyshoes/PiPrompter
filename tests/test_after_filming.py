"""
What the prompter does by itself after filming, at any time of day: the edit is made and sent with nobody there. Its clips lie in its shoot folder and are never cleared with the edit, its folder is there from the moment the
session ends, one bad clip never stops the rest, nothing heavy runs while a camera records, clips filmed without the
prompter are a shoot too, and AnySync lines up what the prompter doesn't.
"""

import asyncio
import errno
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from autocue import ingest, jobslist, multicam_link, shootfolder, storage, suite, syncing
from autocue.conform import apart, cameras, cli
from autocue.ingest import Footage
from autocue.pipeline import STAGES, NotYet, Pipeline, Skip
from autocue.safefile import free_stamp

from .test_deliver import FAKE_RCLONE, signed_in
from .test_conform import RATE, make_mp4, session, write_wav  # noqa: F401 - forty seconds of a camera's sound with four takes in it
from .test_ingest import FakeVolumes, make_card, settle, volume

STAMP, SHOT = "2026-12-04_10-00-00", 1_796_378_400.0
OTHER = "2026-12-04_11-00-00"


def put(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def recorded(media: Path, stamp: str = STAMP, name: str = "Show", at: float = SHOT, **about) -> None:
    """A session as it lies on the prompter once it has ended: its takes and its sound, no camera's clips yet."""
    media.mkdir(parents=True, exist_ok=True)
    (media / f"session_{stamp}.json").write_text(json.dumps({"name": name, "takes": 4, "events": [], "text": "SECRET WORDS", **about}), encoding="utf-8")
    (media / f"lines_{stamp}.jsonl").write_text("".join(json.dumps({"id": n, "at": at + 30 * n}) + "\n" for n in range(1, 5)), encoding="utf-8")
    put(media / f"audio_{stamp}" / "run_01.wav", bytes(3000))


def edited(media: Path) -> Path:
    """The same with its clips brought in, an edit made by us and one by AnySync, and things of the editor's own."""
    recorded(media)
    root = shootfolder.make(media, STAMP)
    for inside, n in (("Footage/Wide/C0001.MP4", 50_000), ("XML/Show - Premiere.xml", 700), ("XML/Show synced.fcpxml", 300), ("Misc/Subtitles/C0001.srt", 20),
                      ("Misc/AnySync/sync.json", 40), ("Misc/Report.txt", 60), ("READ ME FIRST.txt", 80), ("Audio/Show - Sound 1 Original.wav", 3000),
                      ("Audio/Lav/ZOOM0001.WAV", 9000), ("Premiere/Show.prproj", 500), ("DaVinci Resolve/HOW TO OPEN IN RESOLVE.txt", 30),
                      ("My notes/ideas.txt", 11), ("jobs.json", 2)):
        put(root / inside, bytes(n))
    return root


# ---------------------------------------------------------------- the footage is protected

class TestClearingTheEditNeverTakesTheFootage:
    def test_the_edit_goes_and_the_shoot_stays(self, tmp_path):
        """The clips are the only copy once a card is used again: clearing an edit used to delete the folder they are now in."""
        root = edited(tmp_path)
        freed = storage.clear(tmp_path, STAMP, "edit")
        left = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        assert left == {"Footage/Wide/C0001.MP4", "Audio/Lav/ZOOM0001.WAV", "Premiere/Show.prproj", "My notes/ideas.txt", "jobs.json", "shoot.json",
                        "shoot.json.lock", f"Misc/Session/session_{STAMP}.json", f"Misc/Session/lines_{STAMP}.jsonl"}
        assert freed == 700 + 300 + 20 + 40 + 60 + 80 + 3000 + 30
        assert storage.edit_folder(tmp_path, STAMP) == root

    def test_sound_that_is_nowhere_else_is_kept(self, tmp_path):
        """With the prompter's own recording cleared, the edit's copy of it is the last there is."""
        root = edited(tmp_path)
        storage.clear(tmp_path, STAMP, "sound")
        storage.clear(tmp_path, STAMP, "edit")
        assert (root / "Audio/Show - Sound 1 Original.wav").stat().st_size == 3000

    def test_clearing_the_footage_leaves_the_edit_and_a_place_for_clips(self, tmp_path):
        root = edited(tmp_path)
        assert storage.clear(tmp_path, STAMP, "footage") == 50_000
        assert (root / "Footage").is_dir() and not any((root / "Footage").iterdir()) and (root / "XML/Show - Premiere.xml").is_file()

    def test_the_clips_are_counted_once(self, tmp_path):
        root = edited(tmp_path)
        (kept,) = storage.kept(tmp_path)
        whole = storage.size(root)
        assert kept["footage"] == 50_000 and kept["edit"] == whole - 50_000 and kept["total"] == whole + 3000

    def test_deleting_the_session_takes_all_of_it(self, tmp_path):
        root = edited(tmp_path)
        storage.clear(tmp_path, STAMP, "all")
        assert not root.exists() and storage.kept(tmp_path) == []

    def test_an_edits_folder_from_before_goes_whole_and_its_clips_beside_it_stay(self, tmp_path):
        recorded(tmp_path)
        put(tmp_path / f"footage_{STAMP}" / "C0001.MP4", bytes(500))
        root = tmp_path / "sessions" / "2026-12-04 1000 Show"
        put(root / "Session" / f"session_{STAMP}.json", b"{}")
        put(root / "Show - Premiere.xml")
        storage.clear(tmp_path, STAMP, "edit")
        assert not root.exists() and (tmp_path / f"footage_{STAMP}" / "C0001.MP4").is_file()

    def test_a_recorders_sound_put_there_before_any_clip_is_kept(self, tmp_path):
        """The folder is there from the session's end: a lav's files may be in it before a camera's card has been read."""
        recorded(tmp_path)
        root = shootfolder.make(tmp_path, STAMP)
        put(root / "Audio" / "Lav" / "ZOOM0001.WAV", bytes(900))
        put(root / "XML" / "Show - Premiere.xml")
        storage.clear(tmp_path, STAMP, "edit")
        assert (root / "Audio" / "Lav" / "ZOOM0001.WAV").is_file() and not (root / "XML" / "Show - Premiere.xml").exists()

    @pytest.mark.parametrize("own", ["Video", "clips"])
    def test_a_templates_own_name_for_the_footage_is_protected_too(self, tmp_path, own):
        recorded(tmp_path)
        (tmp_path / "template" / own).mkdir(parents=True)
        root = shootfolder.make(tmp_path, STAMP, tmp_path / "template")
        put(root / own / "C0001.MP4", bytes(900))
        put(root / "XML" / "Show - Premiere.xml")
        assert storage.clips_in(tmp_path, STAMP) == root / own
        storage.clear(tmp_path, STAMP, "edit")
        assert (root / own / "C0001.MP4").is_file() and not (root / "XML" / "Show - Premiere.xml").exists()


class TestGoingBackToAnOlderVersion:
    def test_the_clips_go_where_it_looks_and_out_of_what_it_clears(self, tmp_path):
        """Up to 0.11.15 the clips were beside the recordings, and clearing an edit deleted its whole folder."""
        from autocue import goback
        root = edited(tmp_path)
        (root / "Audio" / "Lav" / "ZOOM0001.WAV").unlink()
        put(root / "Footage" / "Wide" / "Proxy" / "C0001S03.MP4")
        said = []
        assert goback.go_back(tmp_path, False, said.append) and (root / "Footage/Wide/C0001.MP4").is_file()         # only said
        assert goback.go_back(tmp_path, True, said.append)
        beside = tmp_path / f"footage_{STAMP}"
        assert {p.relative_to(beside).as_posix(): p.stat().st_size for p in beside.rglob("*") if p.is_file()} == {"Wide/C0001.MP4": 50_000, "Wide/Proxy/C0001S03.MP4": 1}
        assert goback.go_back(tmp_path, True, said.append) and said[-1] == "No clips to move"
        assert storage.clips_in(tmp_path, STAMP) == beside      # this version finds them there too
        shutil.rmtree(root)
        assert (beside / "Wide" / "C0001.MP4").is_file()

    def test_nothing_is_written_over_and_what_someone_put_there_is_said(self, tmp_path):
        from autocue import goback
        root = edited(tmp_path)
        put(tmp_path / f"footage_{STAMP}" / "Wide" / "C0001.MP4", b"another")
        said = []
        assert not goback.go_back(tmp_path, True, said.append)
        assert (root / "Footage/Wide/C0001.MP4").stat().st_size == 50_000 and (tmp_path / f"footage_{STAMP}/Wide/C0001.MP4").read_bytes() == b"another"
        assert any(s.startswith("LEFT:") for s in said) and any("ZOOM0001.WAV" in s for s in said)


# ---------------------------------------------------------------- the shoot folder

class TestTheShootFolder:
    def test_it_is_laid_out_as_the_apps_agree(self, tmp_path):
        recorded(tmp_path, masters=[{"file": "x", "started": SHOT}])
        root = shootfolder.make(tmp_path, STAMP)
        assert root == tmp_path / "sessions" / "2026-12-04 1000 Show" and (root / "Footage").is_dir()
        said = json.loads((root / "shoot.json").read_text(encoding="utf-8"))
        assert said["name"] == "Show" and said["sessions"] == [f"Misc/Session/session_{STAMP}.json"] and said["started"]["ts"] == round(SHOT * 1000)
        assert "SECRET" not in (root / "shoot.json").read_text(encoding="utf-8")
        assert not list(root.rglob("*.part")) and (tmp_path / f"session_{STAMP}.json").is_file()

    def test_made_again_it_is_the_same_one_with_the_session_as_it_is_now(self, tmp_path):
        recorded(tmp_path)
        root = shootfolder.make(tmp_path, STAMP)
        ident = json.loads((root / "shoot.json").read_text())["id"]
        (tmp_path / f"session_{STAMP}.json").write_text(json.dumps({"name": "Show", "takes": 9}))
        assert shootfolder.make(tmp_path, STAMP) == root and len(list((tmp_path / "sessions").iterdir())) == 1
        assert json.loads((root / f"Misc/Session/session_{STAMP}.json").read_text())["takes"] == 9
        assert json.loads((root / "shoot.json").read_text())["id"] == ident

    def test_renamed_before_anything_is_in_it_the_folder_is_renamed_too(self, tmp_path):
        recorded(tmp_path)
        first = shootfolder.make(tmp_path, STAMP)
        recorded(tmp_path, name="Better name")
        root = shootfolder.make(tmp_path, STAMP)
        assert root.name == "2026-12-04 1000 Better name" and not first.exists()
        assert json.loads((root / "shoot.json").read_text())["name"] == "Better name"

    def test_renamed_with_clips_in_it_the_folder_stays_where_it_is(self, tmp_path):
        """Another folder would leave the clips behind in the first."""
        recorded(tmp_path)
        first = shootfolder.make(tmp_path, STAMP)
        put(first / "Footage" / "C0001.MP4")
        recorded(tmp_path, name="Better name")
        assert shootfolder.make(tmp_path, STAMP) == first and len(list((tmp_path / "sessions").iterdir())) == 1

    def test_two_sessions_of_one_minute_have_a_folder_each(self, tmp_path):
        later = STAMP[:-2] + "40"
        recorded(tmp_path)
        recorded(tmp_path, later)
        assert shootfolder.make(tmp_path, STAMP) != shootfolder.make(tmp_path, later)
        assert storage.edit_folder(tmp_path, later).name == "2026-12-04 100040 Show"

    def test_a_new_recording_never_has_the_name_of_a_shoot_that_is_there(self, tmp_path):
        """The clock can go back: its clips would have gone in with the other's."""
        at = datetime(2026, 12, 4, 10, 0, 0).timestamp()
        put(tmp_path / "sessions" / "2026-12-04 1000 Show" / "Misc" / "Session" / f"session_{STAMP}.json", b"{}")
        assert free_stamp(tmp_path, at) == STAMP[:-1] + "1"

    def test_with_no_session_there_is_no_folder(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            shootfolder.make(tmp_path, STAMP)
        assert not (tmp_path / "sessions").exists()

    def test_the_index_says_which_folder_is_which_camera(self, tmp_path):
        recorded(tmp_path)
        root = shootfolder.make(tmp_path, STAMP)
        for name, multicam in (("Wide", "a1b2"), ("Top", "")):
            put(root / "Footage" / name / "C0001.MP4", name.encode() * 5000)
            cameras.note(root / "Footage", name, {"id": name, "name": name, "model": "", "multicam": multicam})
        shootfolder.footage_in(root)
        shootfolder.footage_in(root)
        said = json.loads((root / "shoot.json").read_text())["devices"]
        assert {(d["name"], d["folder"]) for d in said} == {("Wide", "Footage/Wide"), ("Top", "Footage/Top")} and len(said) == 2
        assert next(d for d in said if d["name"] == "Wide")["id"] == "a1b2" and len({d["id"] for d in said}) == 2

    def test_working_copies_of_the_sound_go_after_an_edit_unless_it_uses_them(self, tmp_path):
        """Left there they are taken for one more recorder by whatever syncs the folder, and take the room twice."""
        recorded(tmp_path)
        put(tmp_path / f"audio_{STAMP}" / "run_02.wav")
        root = shootfolder.make(tmp_path, STAMP)
        for name in ("run_01.wav", "run_02.wav", "run_09.wav", "take_0001.wav"):
            put(root / "Misc/Session" / name)
        put(root / "XML/Show - Premiere.xml", b"<pathurl>file://localhost/x/Session/run_02.wav</pathurl>")
        shootfolder.tidy(root, tmp_path, STAMP)
        assert {p.name for p in (root / "Misc/Session").glob("*.wav")} == {"run_02.wav", "run_09.wav", "take_0001.wav"}      # 09 is nowhere else


# ---------------------------------------------------------------- the clips come in

@pytest.fixture
async def rig(tmp_path):
    media, card = tmp_path / "media", tmp_path / "card"
    recorded(media)
    make_card(card, {"C0001": SHOT + 60, "C0002": SHOT + 100, "C0003": SHOT + 200}, proxies=False)
    queue = Pipeline(media)
    queue.poll = 0.01
    queue.sync([{"stamp": STAMP, "name": "Show"}])
    volumes = FakeVolumes(volume("/dev/sda1", label="CARD"))
    volumes.where["/dev/sda1"] = str(card)
    shoots = shootfolder.Shoots(queue.jobs, media)
    footage = Footage(queue, media, None, volumes, home=shoots.clips)
    queue.start()
    yield footage, queue, volumes, media, card, shoots
    await queue.stop()


def stage(queue, name="ingest", stamp=STAMP):
    return queue.jobs[stamp]["stages"][name]


def failing(monkeypatch, bad, error=None, first_only=False):
    """copy_checked, but for the files named, which can't be read."""
    real, tried = ingest.copy_checked, []

    async def copy(source, target, between):
        tried.append(source.name)
        if source.name in bad and not (first_only and tried.count(source.name) > 1):
            raise error or OSError(errno.EIO, "Input/output error")
        return await real(source, target, between)
    monkeypatch.setattr(ingest, "copy_checked", copy)
    return tried


class TestClipsGoInTheShootFolder:
    async def test_they_are_copied_straight_into_it(self, rig):
        footage, queue, _volumes, media, _card, shoots = rig
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "done")
        root = media / "sessions" / "2026-12-04 1000 Show"
        assert {p.name for p in (root / "Footage").rglob("*.MP4")} == {"C0001.MP4", "C0002.MP4", "C0003.MP4"}
        assert not (media / f"footage_{STAMP}").exists() and shoots.root(STAMP) == root
        assert footage.wanted(STAMP, next(iter(footage.cards.values()))) == []

    async def test_a_session_whose_clips_are_beside_it_keeps_them_there(self, rig):
        """From before: some there and some in the shoot folder would be two halves of one shoot."""
        footage, queue, _volumes, media, _card, _shoots = rig
        put(media / f"footage_{STAMP}" / "C0000.MP4")
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "done")
        assert (media / f"footage_{STAMP}" / "C0002.MP4").is_file() and not (media / "sessions").exists()

    async def test_a_clip_is_moved_to_a_session_with_no_folder_yet(self, rig):
        footage, queue, _volumes, media, _card, shoots = rig
        recorded(media, OTHER, "Second", SHOT + 40_000)
        queue.sync([{"stamp": STAMP, "name": "Show"}, {"stamp": OTHER, "name": "Second"}])
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "done")
        key = next(k for k in queue.jobs[STAMP]["facts"]["footage"] if k.endswith("C0002.MP4"))
        assert footage.move(STAMP, key, OTHER) == ""
        assert shoots.root(OTHER).name == "2026-12-04 1100 Second" and [p.name for p in shoots.clips(OTHER).rglob("*.MP4")] == ["C0002.MP4"]
        assert not list(shoots.clips(STAMP).rglob("C0002.MP4"))


class TestOneBadClip:
    async def test_it_is_left_out_and_said_and_the_rest_come_in(self, rig, monkeypatch):
        footage, queue, *_rest, shoots = rig
        tried = failing(monkeypatch, {"C0002.MP4"})
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "done")
        assert {p.name for p in shoots.clips(STAMP).rglob("*.MP4")} == {"C0001.MP4", "C0003.MP4"}
        assert "1 could not be read" in stage(queue)["message"]
        assert queue.jobs[STAMP]["notes"]["ingest"] == ["C0002.MP4 (CARD) could not be read and was left out"]
        assert tried.count("C0002.MP4") == 2                    # a reader can stumble once
        # It is not tried for ever: only when it is asked for again
        for _ in range(3):
            await footage.scan()
        assert tried.count("C0002.MP4") == 2 and stage(queue)["state"] == "done"
        monkeypatch.undo()
        footage.try_again(STAMP)
        queue.ask(STAMP, "ingest")
        await settle(lambda: stage(queue)["state"] == "done" and not stage(queue)["asked"])
        assert (shoots.clips(STAMP) / "C0002.MP4").is_file() and not queue.jobs[STAMP]["notes"].get("ingest")

    async def test_a_stumble_is_not_a_bad_clip(self, rig, monkeypatch):
        footage, queue, *_rest, shoots = rig
        failing(monkeypatch, {"C0002.MP4"}, first_only=True)
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "done")
        assert (shoots.clips(STAMP) / "C0002.MP4").is_file() and not queue.jobs[STAMP]["notes"].get("ingest")

    async def test_nothing_readable_at_all_is_a_failure(self, rig, monkeypatch):
        footage, queue, *_rest = rig
        failing(monkeypatch, {f"C000{n}{end}" for n in (1, 2, 3) for end in (".MP4", "M01.XML")})
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "failed")
        assert "None of the clips could be read" in stage(queue)["message"]

    async def test_a_card_pulled_out_carries_on_when_it_is_back(self, rig, monkeypatch):
        footage, queue, volumes, _media, card, shoots = rig
        real = ingest.copy_checked

        async def pulled(source, target, between):
            if source.name == "C0002.MP4":
                card.rename(card.with_name("gone"))
            return await real(source, target, between)
        monkeypatch.setattr(ingest, "copy_checked", pulled)
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "failed")
        assert "unplugged" in stage(queue)["message"] and (shoots.clips(STAMP) / "C0001.MP4").is_file()
        monkeypatch.undo()
        there, volumes.volumes = volumes.volumes, []
        await footage.scan()
        card.with_name("gone").rename(card)
        volumes.volumes = [{**there[0], "mount": ""}]
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "done")
        assert len(list(shoots.clips(STAMP).rglob("*.MP4"))) == 3

    async def test_a_full_drive_stops_it_and_says_so(self, rig, monkeypatch):
        footage, queue, *_rest = rig
        tried = failing(monkeypatch, {"C0002.MP4"}, OSError(errno.ENOSPC, "No space left on device"))
        await footage.scan()
        await settle(lambda: stage(queue)["state"] == "failed")
        assert "drive is full" in stage(queue)["message"] and "C0003.MP4" not in tried


# ---------------------------------------------------------------- filmed without the prompter

@pytest.fixture
async def loose(tmp_path, monkeypatch):
    """A card with two clips of this evening, one of this morning and one of a month ago, and no session at all."""
    media, card, now = tmp_path / "media", tmp_path / "card", time.time()
    media.mkdir()
    make_card(card, {"C0001": now - 30 * 86400, "C0002": now - 9 * 3600, "C0003": now - 3600, "C0004": now - 3000}, proxies=False)
    queue = Pipeline(media)
    queue.poll = 0.01

    def refresh():
        return queue.sync([{"stamp": p.stem[len("session_"):], "name": json.loads(p.read_text())["name"]} for p in media.glob("session_*.json")])
    volumes = FakeVolumes(volume("/dev/sda1", label="CARD"))
    volumes.where["/dev/sda1"] = str(card)
    footage = Footage(queue, media, None, volumes, refresh=refresh, home=shootfolder.Shoots(queue.jobs, media).clips)
    footage.wait = lambda: monkeypatch.setattr(ingest, "LOOSE_WAIT", 0.0)
    queue.start()
    yield footage, queue, media, card
    await queue.stop()


class TestFilmedWithoutThePrompter:
    async def test_the_latest_clips_are_a_shoot_of_their_own(self, loose):
        footage, queue, media, _card = loose
        await footage.scan()
        assert not queue.jobs and len(footage.unmatched) == 3       # left for the person to place, for ten minutes
        footage.wait()
        await footage.scan()
        (stamp, job), = queue.jobs.items()
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        root = next((media / "sessions").iterdir())
        assert job["name"].startswith("Shoot ") and {p.name for p in (root / "Footage").rglob("*.MP4")} == {"C0003.MP4", "C0004.MP4"}
        assert (root / "shoot.json").is_file() and json.loads((root / "shoot.json").read_text())["name"] == job["name"]

    async def test_with_a_session_they_could_belong_to_they_wait_longer(self, loose, monkeypatch):
        """Ten minutes for the person to say whose they are. With none of the last day there is nothing to say: a minute, for another card."""
        footage, queue, media, _card = loose
        monkeypatch.setattr(ingest, "LOOSE_WAIT", 600.0)
        monkeypatch.setattr(ingest, "LOOSE_SOON", 0.0)
        recorded(media, datetime.fromtimestamp(time.time() - 20 * 3600).strftime("%Y-%m-%d_%H-%M-%S"), at=time.time() - 20 * 3600)
        footage.refresh()
        await footage.scan()
        assert len(queue.jobs) == 1 and not next(iter(queue.jobs.values()))["facts"].get("loose")
        storage.clear(media, next(iter(queue.jobs)), "all")
        recorded(media, at=SHOT)                                # one of long ago (or far ahead) is no reason to wait
        footage.refresh()
        await footage.scan()
        assert [bool(j["facts"].get("loose")) for j in queue.jobs.values()].count(True) == 1

    async def test_deleted_it_is_not_brought_in_again(self, loose):
        footage, queue, media, _card = loose
        footage.wait()
        await footage.scan()
        (stamp,) = queue.jobs
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        storage.clear(media, stamp, "all")
        footage.refresh()
        for _ in range(4):
            await footage.scan()
            await asyncio.sleep(0.05)
        # This morning's clip, a pause of hours before, is the next shoot; this evening's stay deleted
        assert stamp not in queue.jobs and [p.name for p in media.glob("sessions/*/Footage/*.MP4")] == ["C0002.MP4"]

    async def test_another_card_of_the_same_evening_joins_it(self, loose, tmp_path):
        footage, queue, _media, _card = loose
        footage.wait()
        await footage.scan()
        (stamp,) = queue.jobs
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        make_card(tmp_path / "second", {"C0003": time.time() - 3500}, proxies=False)
        footage.volumes.volumes.append(volume("/dev/sdb1", str(tmp_path / "second"), "SECOND"))
        await footage.scan()
        await settle(lambda: len(queue.jobs[stamp]["facts"]["footage"]) == 6)
        assert stamp in queue.jobs and sum(1 for j in queue.jobs.values() if "C0003.MP4" in json.dumps(j["facts"].get("footage") or {})) == 1

    async def test_filmed_before_it_was_set_they_are_left_for_the_person(self, loose, tmp_path):
        """Else choosing Automatic with yesterday's card in the reader would make, and send, a shoot of it."""
        footage, queue, _media, _card = loose
        footage.wait()
        footage.configure({"since": time.time() - 60})
        for _ in range(3):
            await footage.scan()
        assert not queue.jobs and len(footage.unmatched) == 3
        make_card(tmp_path / "new", {"C0007": time.time() - 5}, proxies=False)
        footage.volumes.volumes.append(volume("/dev/sdb1", str(tmp_path / "new"), "NEW"))
        footage.configure({"since": time.time() - 3000 + 30})           # (between the two cards)
        await footage.scan()
        (stamp, job), = queue.jobs.items()
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        assert [k for k in job["facts"]["footage"] if k.endswith(".MP4")] == ["C0007.MP4"] and not footage.old(job)

    async def test_switched_off_or_with_no_room_they_are_left_on_the_card(self, loose, monkeypatch):
        footage, queue, _media, _card = loose
        footage.wait()
        footage.configure({"loose": False})
        await footage.scan()
        assert not queue.jobs
        footage.configure({})
        monkeypatch.setattr(ingest.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(1e10, 9e9, 1e9))
        await footage.scan()
        assert not queue.jobs and "Not enough room" in footage.problem


# ---------------------------------------------------------------- the queue

@pytest.fixture
async def queue(tmp_path):
    q = Pipeline(tmp_path)
    q.poll = 0.01
    q.sync([{"stamp": STAMP, "name": "First"}, {"stamp": OTHER, "name": "Second"}])
    q.start()
    yield q
    await q.stop()


def says(words="", error=None, order=None, name=""):
    async def work(job, q):
        if order is not None:
            order.append((job["stamp"], name))
        if error is not None:
            raise error
        return words
    return work


def all_do(q, order, **errors):
    for name in ("ingest", "conform", "sync", "deliver"):
        q.register(name, says(name, errors.get(name), order, name))
    q.auto = {"conform", "sync", "deliver"}


class TestTheQueue:
    async def test_each_step_follows_by_itself(self, queue):
        order = []
        all_do(queue, order)
        queue.ask(STAMP, "ingest")
        await settle(lambda: stage(queue, "deliver")["state"] == "done")
        assert [n for _s, n in order] == ["ingest", "conform", "sync", "deliver"]

    @pytest.mark.parametrize("why", [Skip("No reads with sound"), RuntimeError("None of the reads was heard")])
    async def test_with_no_edit_the_cameras_are_still_synced_and_sent(self, queue, why):
        order = []
        all_do(queue, order, conform=why)
        queue.ask(STAMP, "ingest")
        await settle(lambda: stage(queue, "deliver")["state"] == "done")
        assert [n for _s, n in order] == ["ingest", "conform", "sync", "deliver"]

    async def test_with_no_sync_the_edit_is_still_sent(self, queue):
        order = []
        all_do(queue, order, sync=RuntimeError("AnySync: no"))
        queue.ask(STAMP, "ingest")
        await settle(lambda: stage(queue, "deliver")["state"] == "done")
        assert stage(queue, "sync")["state"] == "failed" and jobslist.outcome(queue.jobs[STAMP], STAGES) == "stopped"

    async def test_an_edit_someone_asked_for_and_that_failed_is_not_sent_without_it(self, queue):
        """They are there to be told, and may ask for it again another way."""
        order = []
        all_do(queue, order, conform=RuntimeError("The A7III's clips don't line up"))
        stage(queue)["state"] = "done"
        queue.ask(STAMP, "conform")
        await settle(lambda: stage(queue, "sync")["state"] == "done")
        await asyncio.sleep(0.05)
        assert "deliver" not in [n for _s, n in order]

    async def test_without_anysync_the_edit_goes_straight_to_be_sent(self, queue):
        order = []
        all_do(queue, order)
        queue.auto.discard("sync")
        queue.ask(STAMP, "ingest")
        await settle(lambda: stage(queue, "deliver")["state"] == "done")
        assert [n for _s, n in order] == ["ingest", "conform", "deliver"]

    async def test_a_session_not_ready_yet_is_passed_over_and_the_others_go_on(self, queue):
        """A freestyle whose lines are still being made (at most ten minutes: TestInThePrompter)."""
        order, held = [], [True]
        all_do(queue, order)
        queue.held = lambda job: held[0] and job["stamp"] == STAMP
        queue.ask(STAMP, "ingest")
        queue.ask(OTHER, "ingest")
        await settle(lambda: stage(queue, "deliver", OTHER)["state"] == "done")
        assert not [s for s, _n in order if s == STAMP]
        held[0] = False
        queue._wake.set()
        await settle(lambda: stage(queue, "deliver")["state"] == "done")

    async def test_one_shoot_failing_never_stops_the_next(self, queue):
        async def ingest_(job, q):
            if job["stamp"] == STAMP:
                raise RuntimeError("The card is broken")
        queue.register("ingest", ingest_)
        queue.ask(STAMP, "ingest")
        queue.ask(OTHER, "ingest")
        await settle(lambda: stage(queue, stamp=OTHER)["state"] == "done")
        assert stage(queue)["state"] == "failed"

    async def test_what_a_clip_was_waited_for_it_goes_without_in_the_end(self, queue):
        now, tries = [1000.0], []
        queue.clock = lambda: now[0]

        async def conform(job, q):
            tries.append(1)
            if now[0] < 2000:
                raise NotYet("Waiting for the A7III's clip", ["A7III"], until=2000.0)
            return "Made without"
        queue.register("conform", conform)
        stage(queue)["state"] = "done"
        queue.ask(STAMP, "conform")
        await settle(lambda: stage(queue, "conform").get("until"))
        queue._wake.set()
        await asyncio.sleep(0.05)
        assert len(tries) == 1
        # The power goes while it waits: it still waits after
        queue.save()
        again = Pipeline(queue.file.parent)
        assert stage(again, "conform")["waits"] == ["A7III"] and stage(again, "conform")["until"] == 2000.0
        now[0] = 2001.0
        queue._wake.set()
        await settle(lambda: stage(queue, "conform")["state"] == "done")

    def test_shoots_edited_before_there_was_a_sync_are_left_as_they_were(self, tmp_path):
        """Else an update would set a year of shoots to be synced, one after another."""
        old = {"state": "done", "asked": False, "progress": 1.0, "message": ""}
        (tmp_path / "jobs.json").write_text(json.dumps({"jobs": {STAMP: {"stamp": STAMP, "name": "x", "stages": {"ingest": old, "conform": old}}}}))
        assert stage(Pipeline(tmp_path), "sync")["state"] == "skipped"


class TestThePauseWhileCamerasRoll:
    async def test_a_step_is_not_begun_and_its_program_is_held_still(self, queue, tmp_path):
        """Not slowed: stopped where it is, with whatever it started, and let go again."""
        rolling, ticks = [True], tmp_path / "ticks"
        queue.busy = lambda: rolling[0]
        ticking = f"import time\nfor _ in range(2000):\n open({str(ticks)!r}, 'a').write('x'); time.sleep(.01)"
        code = f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {ticking!r}])"

        async def work(job, q):
            child = await asyncio.create_subprocess_exec(sys.executable, "-c", code, start_new_session=True)
            holder = asyncio.ensure_future(apart.held_while(child, q.busy, 0.01))
            try:
                await settle(lambda: ticks.exists() and ticks.stat().st_size > 5, 10)
                rolling[0] = True
                await asyncio.sleep(0.2)
                was = ticks.stat().st_size
                await asyncio.sleep(0.3)
                assert ticks.stat().st_size == was
                rolling[0] = False
                await settle(lambda: ticks.stat().st_size > was)
            finally:
                holder.cancel()
                apart.signalled(child, "SIGKILL")
                await child.wait()
        queue.register("ingest", work)
        queue.ask(STAMP, "ingest")
        await asyncio.sleep(0.1)
        assert stage(queue)["state"] == "waiting" and queue.state()["paused"]
        rolling[0] = False
        await settle(lambda: stage(queue)["state"] in ("done", "failed"), 15)
        assert stage(queue)["state"] == "done", stage(queue)["message"]

    async def test_a_held_program_is_let_go_when_its_keeper_ends(self, tmp_path):
        """Never left standing still: if the holding is called off, the program goes on, and ending it ends what it started."""
        ticks = tmp_path / "ticks"
        ticking = f"import time\nfor _ in range(2000):\n open({str(ticks)!r}, 'a').write('x'); time.sleep(.01)"
        child = await asyncio.create_subprocess_exec(sys.executable, "-c", f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {ticking!r}])",
                                                     start_new_session=True)
        await settle(lambda: ticks.exists() and ticks.stat().st_size > 5, 10)
        holder = asyncio.ensure_future(apart.held_while(child, lambda: True, 0.01))
        await asyncio.sleep(0.2)
        was = ticks.stat().st_size
        await asyncio.sleep(0.2)
        assert ticks.stat().st_size == was
        holder.cancel()
        await settle(lambda: ticks.stat().st_size > was)
        apart.signalled(child, "SIGKILL")
        await child.wait()
        await asyncio.sleep(0.2)
        was = ticks.stat().st_size
        await asyncio.sleep(0.2)
        assert ticks.stat().st_size == was


# ---------------------------------------------------------------- jobs.json in the shoot

class TestTheListInTheShootFolder:
    def read(self, queue, root):
        queue.lists.settled()
        return json.loads((root / "jobs.json").read_text(encoding="utf-8"))

    async def test_it_says_what_the_contract_says(self, queue, tmp_path):
        root = tmp_path / "shoot"
        root.mkdir()
        queue.jobs[STAMP]["facts"]["shoot"] = str(root)
        going = asyncio.Event()

        async def ingest_(job, q):
            q.note(job, "ingest", "C0012.MP4 could not be read and was left out")
            q.report(job, "ingest", 0.4)
            await going.wait()
        queue.register("ingest", ingest_)
        queue.register("conform", says("Made"))
        queue.auto = {"conform"}
        queue.beat = 0.02
        queue.lists.settled()
        assert not (root / "jobs.json").exists()                # nothing was asked yet: there is nothing to say
        queue.save()
        assert not (root / "jobs.json").exists()
        queue.ask(STAMP, "ingest")
        await settle(lambda: (root / "jobs.json").exists() and self.read(queue, root)["notes"])
        said = self.read(queue, root)
        assert (said["format"], said["version"], said["machine"]) == ("jobs", 1, suite.machine())
        assert said["run_by"] == {"app": "piprompter", "machine": suite.machine(), "pid": os.getpid(), "start": jobslist.START}
        assert said["steps"][0]["state"] == "running" and said["steps"][1] == {"step": "conform", "app": "piprompter", "state": "waiting"}
        going.set()
        await settle(lambda: stage(queue, "conform")["state"] == "done")
        said = self.read(queue, root)
        assert said["steps"] == [{"step": "ingest", "app": "piprompter", "state": "done"}, {"step": "conform", "app": "piprompter", "state": "done"}]
        assert said["notes"] == ["C0012.MP4 could not be read and was left out"] and jobslist.outcome(queue.jobs[STAMP], STAGES) == "check"

    async def test_it_is_saved_again_while_something_runs_and_not_after(self, tmp_path):
        """Whoever reads it takes work not heard of for five minutes for cut off by the power."""
        job = {"stages": {"sync": {"state": "running", "asked": True, "progress": 0.5, "message": ""}}, "facts": {"shoot": str(tmp_path)}}
        lists = jobslist.Lists(STAGES)
        lists.put(job, set())
        lists.settled()
        one = json.loads((tmp_path / "jobs.json").read_text())
        assert one["steps"] == [{"step": "sync", "app": "anysync", "state": "running", "progress": 0.5}]
        await asyncio.sleep(0.01)
        lists.put(job, set(), beat=60)
        lists.settled()
        assert json.loads((tmp_path / "jobs.json").read_text())["updated"] == one["updated"]
        lists.put(job, set(), beat=0)
        lists.settled()
        assert json.loads((tmp_path / "jobs.json").read_text())["updated"] > one["updated"]
        job["stages"]["sync"].update(state="done", asked=False)
        lists.put(job, set(), beat=0)
        lists.settled()
        done = (tmp_path / "jobs.json").read_bytes()
        lists.put(job, set(), beat=0)
        jobslist.Lists(STAGES).put(job, set(), beat=0)          # nor at the next start
        lists.settled()
        await asyncio.sleep(0.05)
        assert (tmp_path / "jobs.json").read_bytes() == done

    def test_whether_all_of_it_is_in_the_drive_is_said(self, tmp_path):
        """Studio shows a recording as backed up only while nothing in it has changed since it was looked for there."""
        job = {"stages": {"deliver": {"state": "done", "asked": False}}, "facts": {"shoot": str(tmp_path)}}
        lists = jobslist.Lists(STAGES)

        def said():
            lists.put(job, set())
            lists.settled()
            return json.loads((tmp_path / "jobs.json").read_text())["backed_up"]

        assert said() == 0
        job["facts"].update(backed_up=1700000100, changed=1700000000.5)
        assert said() == 1700000100000
        job["facts"]["changed"] = 1700000200.5
        assert said() == 0

    async def test_a_change_after_it_was_backed_up_is_noticed(self, queue):
        """The queue keeps when a backed up recording last changed, and nothing of one that isn't."""
        queue.sync([{"stamp": STAMP, "name": "One", "updated": 5}])
        assert "changed" not in queue.jobs[STAMP]["facts"]
        queue.jobs[STAMP]["facts"]["backed_up"] = 10
        queue.sync([{"stamp": STAMP, "name": "One", "updated": 20}])
        assert queue.jobs[STAMP]["facts"]["changed"] == 20

    def test_why_it_stopped_is_among_the_notes(self):
        job = {"stages": {"ingest": {"state": "failed", "asked": True, "progress": None, "message": "The card was unplugged"}}, "notes": {}}
        assert jobslist.notes(job, STAGES) == ["The card was unplugged"] and jobslist.outcome(job, STAGES) == "stopped"

    def listed(self, manual=(), expected=("conform", "sync", "deliver"), **states):
        """The steps said of a job, as step: state (or "held"). A state with "!" was asked for."""
        job = {"stages": {n: {"state": (s := states.get(n, "waiting")).strip("!"), "asked": s.endswith("!")} for n in STAGES}}
        return {s["step"]: "held" if s.get("held") else s["state"] for s in jobslist.steps(job, STAGES, set(expected), set(manual))}

    def test_a_step_that_waits_for_the_person_is_said_to(self):
        """Else it looks as if it were waiting its turn."""
        assert self.listed(["deliver"], ["conform", "sync"], ingest="done", conform="done", sync="done")["deliver"] == "held"
        assert self.listed(["deliver"], ["conform", "sync"], ingest="done", conform="done", sync="running") == {"ingest": "done", "conform": "done", "sync": "running"}
        everything = ["ingest", "conform", "deliver"]
        assert self.listed(everything, ["sync"]) == {"ingest": "held"}
        assert self.listed(everything, ["sync"], ingest="waiting!") == {"ingest": "waiting", "sync": "waiting"}
        assert self.listed(everything, ["sync"], ingest="done") == {"ingest": "done", "conform": "held"}
        assert self.listed() == {}                                          # it goes by itself once there are clips

    def test_a_step_that_will_not_be_done_is_not_said_to_be_waiting(self):
        assert self.listed(ingest="failed!", conform="waiting!", deliver="waiting!") == {"ingest": "failed", "conform": "skipped", "sync": "skipped", "deliver": "skipped"}
        assert self.listed(ingest="done", conform="failed!", sync="waiting!") == {"ingest": "done", "conform": "failed", "sync": "waiting", "deliver": "waiting"}
        assert self.listed(ingest="done", conform="failed!", sync="failed!") == {"ingest": "done", "conform": "failed", "sync": "failed", "deliver": "skipped"}
        assert self.listed(["deliver"], ["sync"], ingest="done", conform="failed!", sync="failed!") == {"ingest": "done", "conform": "failed", "sync": "failed"}
        # Tried again, they wait again
        assert self.listed(ingest="done", conform="waiting!", sync="failed!")["deliver"] == "waiting"

    def test_a_newer_versions_is_left_alone(self, tmp_path):
        put(tmp_path / "jobs.json", b'{"format": "jobs", "version": 2}')
        lists = jobslist.Lists(STAGES)
        lists.put({"stages": {"sync": {"state": "done", "asked": False}}, "facts": {"shoot": str(tmp_path)}}, set())
        lists.settled()
        assert (tmp_path / "jobs.json").read_bytes() == b'{"format": "jobs", "version": 2}'


# ---------------------------------------------------------------- the edit with nobody there

class TestTheEditWithNobodyThere:
    def made(self, folder, clips, **more):
        said = []
        root = cli.make(folder, cameras=clips, say=said.append, **more)
        return root, said

    def test_a_clip_that_cannot_be_read_is_left_out_and_said(self, session):  # noqa: F811
        folder, *_ = session
        (folder / "C0002.MP4").write_bytes(os.urandom(4000))
        root, said = self.made(folder, [f"A={folder / 'C0001.MP4'}", f"A={folder / 'C0002.MP4'}"], without=[])
        assert any("C0002.MP4" in line and "left out" in line for line in said)
        assert "C0001.MP4" in next(cli.places(root)["xml"].glob("*Premiere.xml")).read_text(encoding="utf-8")

    def test_when_none_can_be_read_there_is_no_edit(self, session):  # noqa: F811
        folder, *_ = session
        (folder / "C0001.MP4").write_bytes(b"no film at all")
        with pytest.raises(RuntimeError, match="C0001.MP4 could not be read"):
            self.made(folder, [f"A={folder / 'C0001.MP4'}"], without=[])

    def test_a_camera_that_does_not_line_up_is_gone_on_without(self, session):  # noqa: F811
        """A person is asked. Nobody is there to ask, so it is left out and said."""
        folder, *_ = session
        make_mp4(folder / "C0009.MP4", np.random.default_rng(99).normal(0, 4000, 30 * RATE))
        clips = [f"A={folder / 'C0001.MP4'}", f"B={folder / 'C0009.MP4'}"]
        with pytest.raises(cli.Missing):
            self.made(folder, clips, without=[])
        root, said = self.made(folder, clips, without=[], alone="lost")
        assert any(line.startswith("LEFT OUT: made without") and "line up" in line for line in said)
        assert next(cli.places(root)["xml"].glob("*Premiere.xml")).is_file() and not list(root.rglob("*.part"))


# ---------------------------------------------------------------- AnySync

FAKE = r'''
import json, os, signal, sys, time
from pathlib import Path
here = Path(__file__).parent
(here / "asked.json").write_text(json.dumps(sys.argv[1:]))
def say(**what): print(json.dumps(what), flush=True)
def stop(*_):
    say(result="stopped", notes=["Stopped before it finished."]); (here / "stopped").write_text("x"); os._exit(1)
signal.signal(signal.SIGTERM, stop)
how = (here / "how").read_text() if (here / "how").exists() else "ready"
say(step="sync", progress=0.5)
if how == "wait": time.sleep(30)
if how == "crash": print("oh no", file=sys.stderr); sys.exit(3)
say(step="conform", progress=1)
if how in ("ready", "check"):
    root = Path(sys.argv[2])
    (root / "XML").mkdir(exist_ok=True)
    (root / "XML" / "All synced.xml").write_text("<xmeml>" + "".join(f"<file><name>{p.name}</name><pathurl>file://localhost{p}</pathurl></file>" for p in sorted((root / "Footage").rglob("*.MP4"))) + "</xmeml>")
say(result=how, notes=[] if how == "ready" else ["Lav: 1 clip could not be synced"])
sys.exit(1 if how == "stopped" else 0)
'''


@pytest.fixture
def anysync(tmp_path, monkeypatch):
    """A stand-in for AnySync, installed as it says it is."""
    tool = tmp_path / "tool"
    tool.mkdir()
    (tool / "fake.py").write_text(FAKE)
    launcher = tool / "anysync"
    launcher.write_text(f"#!/bin/sh\nexec {sys.executable} {tool / 'fake.py'} \"$@\"\n")
    launcher.chmod(0o755)
    monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
    put(tmp_path / "studio" / "apps" / "anysync.json", json.dumps({"id": "anysync", "launch": [str(launcher)], "provides": {"shoot.sync": 1}}).encode())
    return tool


@pytest.mark.skipif(os.name != "posix", reason="AnySync's launcher here is a shell script")
class TestTheSyncStep:
    @pytest.fixture
    async def shoot(self, tmp_path, anysync, monkeypatch):
        media = tmp_path / "media"
        recorded(media)
        queue = Pipeline(media)
        queue.poll = 0.01
        queue.sync([{"stamp": STAMP, "name": "Show"}])
        shoots = shootfolder.Shoots(queue.jobs, media)
        work = syncing.Syncing(queue, shoots.root, shoots.clips)
        root = shoots.ready(STAMP)
        put(root / "Footage" / "C0001.MP4")
        stage(queue)["state"] = stage(queue, "conform")["state"] = "done"
        queue.start()
        yield queue, work, root, anysync
        await queue.stop()

    async def over(self, queue, *states):
        await settle(lambda: stage(queue, "sync")["state"] in states, 10)
        return stage(queue, "sync")

    async def test_it_is_found_by_what_it_can_do_and_given_the_shoot(self, shoot, monkeypatch):
        queue, work, root, tool = shoot
        assert queue.ask(STAMP, "sync") == "" and "sync" in queue.state()["available"]
        await self.over(queue, "done")
        assert json.loads((tool / "asked.json").read_text()) == ["--sync", str(root)]
        # That one is from before it cut between the cameras: neither offered, nor asked for
        assert work.state()["cut"] and not work.state()["cuts"]

    async def test_one_that_can_cut_between_the_cameras_is_asked_to(self, shoot, tmp_path):
        """From AnySync 0.22.0 it is offered, on unless turned off, whatever was saved while it was hidden."""
        queue, work, root, tool = shoot
        card = tmp_path / "studio" / "apps" / "anysync.json"
        card.write_text(json.dumps({**json.loads(card.read_text()), "provides": {"shoot.sync": 2}}))
        work.configure({"on": True, "auto_cut": False})
        assert work.state()["cuts"] and work.state()["cut"]
        queue.ask(STAMP, "sync")
        await self.over(queue, "done")
        assert json.loads((tool / "asked.json").read_text()) == ["--sync", str(root), "--auto-cut"]
        work.configure({"cut": False})
        (tool / "asked.json").unlink()
        queue.ask(STAMP, "sync")
        await settle(lambda: (tool / "asked.json").exists() and json.loads((tool / "asked.json").read_text() or "[]") == ["--sync", str(root)], 10)
        await self.over(queue, "done")

    async def test_what_it_has_to_say_is_noted(self, shoot):
        queue, _work, _root, tool = shoot
        (tool / "how").write_text("check")
        queue.ask(STAMP, "sync")
        await self.over(queue, "done")
        assert queue.jobs[STAMP]["notes"]["sync"] == ["AnySync: Lav: 1 clip could not be synced"]

    @pytest.mark.parametrize("how, words", [("stopped", "1 clip could not be synced"), ("crash", "ended without finishing")])
    async def test_stopped_or_crashed_it_says_why(self, shoot, how, words):
        queue, _work, _root, tool = shoot
        (tool / "how").write_text(how)
        queue.ask(STAMP, "sync")
        assert words in (await self.over(queue, "failed"))["message"]

    async def test_closing_the_prompter_stops_it_as_it_asks_to_be(self, shoot):
        queue, _work, _root, tool = shoot
        (tool / "how").write_text("wait")
        queue.ask(STAMP, "sync")
        await settle(lambda: stage(queue, "sync")["progress"], 10)
        await queue.stop()
        assert (tool / "stopped").exists() and stage(queue, "sync")["asked"]         # and it goes again at the next start

    async def test_stuck_it_is_stopped_in_the_end(self, shoot):
        queue, work, _root, tool = shoot
        (tool / "how").write_text("wait")
        work.quiet = 0.3
        queue.ask(STAMP, "sync")
        assert "stopped answering" in (await self.over(queue, "failed"))["message"]

    async def test_where_there_is_none_it_is_passed_over(self, shoot, tmp_path):
        queue, work, _root, _tool = shoot
        (tmp_path / "studio" / "apps" / "anysync.json").unlink()
        work._found = None
        assert "sync" not in queue.state()["available"] and not work.state()["installed"]
        queue.ask(STAMP, "sync")
        assert "not on this machine" in (await self.over(queue, "skipped"))["message"]


# ---------------------------------------------------------------- all of it, in the prompter

def clip_of(path: Path, sound: np.ndarray, model: str, written: float, real: bool) -> None:
    """A camera's clip with that sound: a real film if ffmpeg is wanted (for the real AnySync), else the small one the other tests use."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if real:
        write_wav(path.with_suffix(".wav"), sound, RATE)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=s=320x180:r=25:d={len(sound) / RATE}", "-i", str(path.with_suffix(".wav")),
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "pcm_s16be", "-ac", "2", "-shortest", "-f", "mov", str(path)], check=True)
        path.with_suffix(".wav").unlink()
    else:
        make_mp4(path, sound)
    side = path.with_name(path.stem + "M01.XML")
    side.write_text(f'<NonRealTimeMeta><Device manufacturer="Sony" modelName="{model}" serialNo="7"/></NonRealTimeMeta>')
    with open(path, "ab") as f:
        f.write(f'<Device manufacturer="Sony" modelName="{model}" serialNo="7"/>'.encode())
    for p in (path, side):
        os.utime(p, (written, written))


def evening(media: Path, cards: Path, real: bool = False) -> float:
    """
    What is there when someone comes home: a session read off the prompter an hour ago (four lines each time the cameras
    rolled), two cameras' cards with a clip each of every roll, one more clip that is ruined, and one filmed afterwards
    without the prompter. For the real AnySync they roll three times, for longer: it wants more than one place to agree.
    """
    rng, rolled = np.random.default_rng(11), float(int(time.time()) - 3600)
    rolls = [(0.0, 80.0), (200.0, 95.0), (420.0, 70.0)] if real else [(0.0, 50.0)]
    stamp = datetime.fromtimestamp(rolled).strftime("%Y-%m-%d_%H-%M-%S")
    folder = f"audio_{stamp}"
    (media / folder).mkdir(parents=True)
    one, two = cards / "one" / "PRIVATE" / "M4ROOT" / "CLIP", cards / "two" / "PRIVATE" / "M4ROOT" / "CLIP"
    says = ["Bread needs time", "Milk makes it soft", "Sugar feeds the yeast", "Butter goes in last"]
    lines, masters, events = [], [], []
    for roll, (began, long) in enumerate(rolls):
        start, n = rolled + began, round(long * RATE)
        voice = rng.normal(0, 6000, n) * np.repeat(rng.random(round(long * 20)) ** 3, RATE // 20)
        run = f"run_{roll + 1:02d}_{datetime.fromtimestamp(start + 2).strftime('%H-%M-%S')}.wav"
        sound = voice[2 * RATE:-2 * RATE][::3] * 0.5
        write_wav(media / folder / run, sound, 16000)
        if real:
            write_wav(media / folder / f"clean_{run}", sound * 0.8, 16000)
        masters.append({"file": f"{folder}/{run}", "rate": 16000, "bits": 16, "seconds": long - 4.0, "started": start + 2.0})
        for k, words in enumerate(says):
            at, dur, each = 4.0 + k * (long - 8.0) / 4, 5.0, words.split()
            lines.append({"id": len(lines) + 1, "time": "", "at": start + at + dur, "sentence": k, "take": roll + 1, "firstWord": 0, "lastWord": len(each) - 1,
                          "text": words + ".", "duration": dur, "heard": words, "words": [[w, 200 + 400 * i, 550 + 400 * i] for i, w in enumerate(each)],
                          "online": "done", "audio": f"{folder}/{run}", "audioLead": 0.0, "audioLength": dur, "audioRate": 16000, "falseStart": False,
                          "retired": False, "restarts": 0, "rating": "", "ratedAt": 0.0, "master": f"{folder}/{run}", "masterAt": at - 2.0,
                          "startTimecode": "", "timecode": ""})
        events += [{"t": start + d, "camera": c, "event": e} for c in ("A7IV", "A7III") for d, e in ((0.0, "recording"), (long, "stopped"))]
        clip_of(one / f"C000{roll + 1}.MP4", voice + rng.normal(0, 300, n), "ILCE-7M4", start + long, real)
        clip_of(two / f"C000{roll + 1}.MP4", (voice + rng.normal(0, 300, n))[:-RATE], "ILCE-7M3", start + long, real)
    (media / f"lines_{stamp}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    ended = rolled + sum(rolls[-1])
    (media / f"session_{stamp}.json").write_text(json.dumps({
        "version": 1, "name": "Shelves test", "named": True, "script": None, "mode": "video", "text": ". ".join(says) + ".", "updated": ended,
        "takes": len(lines), "lines": 4, "fps": 25, "events": events, "masters": masters, "files": {}}), encoding="utf-8")
    long = 150 if real else 20
    after = rng.normal(0, 5000, long * RATE) * np.repeat(rng.random(long * 20) ** 3, RATE // 20)
    clip_of(one / "C0011.MP4", after, "ILCE-7M4", rolled + 1500, real)
    clip_of(two / "C0011.MP4", after + rng.normal(0, 200, len(after)), "ILCE-7M3", rolled + 1501, real)
    ruined = put(one / "C0012.MP4", os.urandom(30_000))
    os.utime(ruined, (rolled + 1503, rolled + 1503))
    return rolled


class TestInThePrompter:
    @pytest.fixture
    def server(self, tmp_path, monkeypatch):
        import autocue.server as srv
        monkeypatch.setattr(srv, "load_config", lambda: {})
        monkeypatch.setattr(srv, "save_config", lambda config: True)
        monkeypatch.setattr(ingest, "LOOSE_WAIT", 0.3)
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        self.real = os.environ.get("ANYSYNC_CLI", "")               # its src/cli.js: the same night with the real one (needs node and ffmpeg)
        self.rolled = evening(tmp_path / "ssd", tmp_path / "cards", bool(self.real))
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "ssd"))
        server.cleaning.settings["auto"] = False
        server.sent = []

        async def capture(message):
            server.sent.append(message)
        server.broadcast = capture
        server.footage.volumes = FakeVolumes(volume("/dev/sda1", str(tmp_path / "cards/one"), "ONE"), volume("/dev/sdb1", str(tmp_path / "cards/two"), "TWO"))
        return server

    async def left_alone(self, server, last):
        """Everything until the last stage of both shoots is over, with nobody there."""
        server.pipeline.poll = 0.01
        server.pipeline.start()
        try:
            end = time.monotonic() + (170 if self.real else 60)
            while True:
                assert time.monotonic() < end, json.dumps(server.pipeline.state()["jobs"], indent=1)
                await server.footage.scan()
                await asyncio.sleep(0.1)
                jobs = server.pipeline.jobs
                if len(jobs) == 2 and all(j["stages"][last]["state"] in ("done", "failed", "skipped") for j in jobs.values()):
                    break
        finally:
            await server.pipeline.stop()
        return jobs

    @pytest.mark.skipif(os.name != "posix", reason="AnySync's launcher here is a shell script")
    async def test_from_the_cards_to_the_edit_with_nobody_there(self, server, anysync, tmp_path):
        """No session is open and nothing is pressed: there is an edit, a sync, and a note of what was left out."""
        if self.real:
            (anysync / "anysync").write_text(f'#!/bin/sh\nexec node "{self.real}" "$@"\n')
        before = {p: (p.stat().st_mtime, p.read_bytes()) for p in (tmp_path / "cards").rglob("*") if p.is_file()}
        jobs = await self.left_alone(server, "sync")
        server.pipeline.lists.settled()
        assert {p: (p.stat().st_mtime, p.read_bytes()) for p in (tmp_path / "cards").rglob("*") if p.is_file()} == before     # only ever read
        read, filmed = (jobs[s] for s in sorted(jobs))
        state = {j["name"]: j for j in server.pipeline.state()["jobs"]}

        # What was read off the prompter: both cameras, the edit, and AnySync's own timelines beside it
        assert read["stages"]["conform"]["state"] == read["stages"]["sync"]["state"] == "done", state
        rolls = 3 if self.real else 1
        assert f"{4 * rolls} of {4 * rolls} takes found by sound in {2 * rolls} clips from 2 cameras" in read["stages"]["conform"]["message"]
        root = Path(read["facts"]["shoot"])
        assert Path(read["facts"]["session"]) == root and len(list((root / "Footage").rglob("*.MP4"))) == 2 * rolls
        # Its sound is as old as the moment it was recorded, not written: AnySync goes by it, and used none of the cameras when it was not
        first = min((root / "Audio").glob("* Original*.wav"))
        assert abs(first.stat().st_mtime - (self.rolled + (78 if self.real else 48))) < 0.5
        assert (root / "XML" / "Shelves test - Premiere.xml").is_file() and not list((root / "Misc" / "Session").glob("*.wav"))
        said = json.loads((root / "jobs.json").read_text())
        assert [(s["step"], s["app"], s["state"]) for s in said["steps"]] == [("ingest", "piprompter", "done"), ("conform", "piprompter", "done"), ("sync", "anysync", "done")]
        kinds = {d["kind"]: d["folder"] for d in json.loads((root / "shoot.json").read_text())["devices"]}
        assert set(kinds) == {"camera", "recorder"} and all((root / f).is_dir() for f in kinds.values())
        assert server.line_check.results == []                  # nothing was put on screen

        # What was filmed after it, without the prompter
        assert filmed["name"].startswith("Shoot ") and filmed["stages"]["conform"]["state"] == "skipped"
        assert len(list((Path(filmed["facts"]["shoot"]) / "Footage").rglob("*.MP4"))) == 3
        if self.real:
            print(json.dumps(state, indent=1))
            for shoot in (root, Path(filmed["facts"]["shoot"])):
                print("\n".join(sorted(str(p.relative_to(shoot)) for p in shoot.rglob("*") if p.is_file())))
            assert any("C0012.MP4" in n for n in state[filmed["name"]]["told"])

    def no_edit_but_a_drive(self, server, tmp_path, monkeypatch):
        """Every edit fails, and there is a stand-in for Google Drive. Returns its folder, and what is asked to be shared."""
        from autocue.conform import apart as making

        async def no_edit(*_a, **_k):
            raise RuntimeError("None of the reads was heard in the clips")
        monkeypatch.setattr(making, "make", no_edit)
        delivery, tool, asked = server.delivery, tmp_path / "drive tool", []
        put(tool / "rclone.py", FAKE_RCLONE.encode())
        delivery.rclone, delivery.config, delivery.client = [sys.executable, str(tool / "rclone.py")], tmp_path / "rclone.conf", tmp_path / "client.json"

        async def online():
            return True

        async def share(job, folder):
            asked.append((job["name"], folder, list(delivery.settings["emails"])))
            return []
        delivery.online, delivery._share = online, share
        signed_in(delivery)
        return tool, asked

    @pytest.mark.skipif(os.name != "posix", reason="AnySync's launcher here is a shell script")
    @pytest.mark.parametrize("clips", [True, False])
    async def test_with_the_edit_failed_the_sync_and_the_footage_are_still_sent(self, server, anysync, tmp_path, monkeypatch, clips):
        """An edit that can't be made must not mean that nothing is in the Drive. Who it is shared with stays as set."""
        if self.real:
            (anysync / "anysync").write_text(f'#!/bin/sh\nexec node "{self.real}" "$@"\n')
        tool, asked = self.no_edit_but_a_drive(server, tmp_path, monkeypatch)
        server.delivery.configure({"destination": "drive", "clips": clips, "by_script": False, "emails": ["editor@example.com"]})
        jobs = await self.left_alone(server, "deliver")
        read = jobs[min(jobs)]
        assert read["stages"]["conform"]["state"] == "failed" and read["stages"]["sync"]["state"] == "done"
        assert any("None of the reads was heard" in n for n in jobslist.notes(read, STAGES))
        if not clips:                                       # as with an edit: the timelines are no use without them, so it is said and waits
            assert "sending clips is off" in read["stages"]["deliver"]["message"] and not (tool / "drive").exists()
            return
        for job in jobs.values():
            assert job["stages"]["deliver"]["state"] == "done", job["stages"]["deliver"]["message"]
            root = Path(job["facts"]["shoot"])
            (there,) = (tool / "drive").rglob(root.name)
            sent, kept = ({p.relative_to(at).as_posix() for p in at.rglob("*") if p.is_file()} for at in (there, root))
            assert any(p.startswith("XML/") and "synced" in p for p in sent) and any(p.startswith("Footage/") and p.endswith(".MP4") for p in sent)
            assert kept - sent <= {"jobs.json", "shoot.json.lock", "Footage/cameras.json"} and not sent - kept
        assert sorted(asked) == sorted((j["name"], "id-of-" + Path(j["facts"]["shoot"]).name, ["editor@example.com"]) for j in jobs.values())

    async def test_with_no_edit_and_no_sync_the_footage_goes_up_and_is_shared_later(self, server, tmp_path, monkeypatch):
        """Without AnySync, a failed edit left nothing in the Drive. The editors hear of it once there is something to open."""
        monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))        # and no AnySync in it
        tool, asked = self.no_edit_but_a_drive(server, tmp_path, monkeypatch)
        server.delivery.configure({"destination": "drive", "by_script": False, "emails": ["editor@example.com"]})
        jobs = await self.left_alone(server, "deliver")
        for job in jobs.values():
            assert job["stages"]["deliver"]["state"] == "done" and "the footage only, not shared yet" in job["stages"]["deliver"]["message"]
            root = Path(job["facts"]["shoot"])
            (there,) = (tool / "drive").rglob(root.name)
            assert {p.name for p in there.rglob("*.MP4")} == {p.name for p in root.rglob("*.MP4")} != set() and (there / "shoot.json").is_file()
            (note,) = job["notes"]["deliver"]
            assert "only the footage was sent" in note and note in json.loads((root / "jobs.json").read_text())["notes"]
        assert asked == []
        # Someone makes the edit later: it follows by itself, and now it is shared
        stamp, root = min(jobs), Path(jobs[min(jobs)]["facts"]["shoot"])

        async def made(job, _q):
            put(root / "XML" / "Shelves test - Premiere.xml", b"<xmeml/>")
            job["facts"]["session"] = str(root)
            return "Made"
        server.pipeline.workers["conform"] = made
        assert server.pipeline.ask(stamp, "conform") == ""
        server.pipeline.start()
        await settle(lambda: asked, 10)
        await settle(lambda: jobs[stamp]["stages"]["deliver"]["state"] == "done", 10)
        await server.pipeline.stop()
        assert [name for name, *_ in asked] == ["Shelves test"] and "deliver" not in jobs[stamp]["notes"]
        assert next((tool / "drive").rglob("Shelves test - Premiere.xml")).is_file()

    @pytest.mark.parametrize("off", ["clips", "auto"])
    async def test_nothing_goes_up_that_the_settings_would_not_send(self, server, tmp_path, monkeypatch, off):
        monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
        tool, asked = self.no_edit_but_a_drive(server, tmp_path, monkeypatch)
        server.delivery.configure({"destination": "drive", off: False, "emails": ["editor@example.com"]})
        jobs = await self.left_alone(server, "sync")
        assert not (tool / "drive").exists() and not asked and all(not j["stages"]["deliver"]["asked"] for j in jobs.values())
        # Nor is a Send that someone presses taken for it: they are told what is missing, as before
        server.delivery.configure({"destination": "drive"})
        job = jobs[min(jobs)]
        job["stages"]["deliver"].pop("by_itself", None)
        with pytest.raises(RuntimeError, match="Make the edit first"):
            await server.delivery.work(job, server.pipeline)

    async def test_an_edit_someone_asked_for_and_that_failed_does_not_send_the_clips(self, queue):
        order = []
        all_do(queue, order, conform=RuntimeError("no"), sync=RuntimeError("no"))
        queue.unmade = True
        stage(queue)["state"] = "done"
        queue.ask(STAMP, "conform")
        await settle(lambda: stage(queue, "sync")["state"] == "failed")
        await asyncio.sleep(0.05)
        assert "deliver" not in [n for _s, n in order]

    @pytest.mark.parametrize("after, goes", [("auto", True), ("manual", False)])
    async def test_one_setting_says_when_it_starts(self, server, monkeypatch, after, goes):
        """All of it by itself, or all of it when Start is pressed: it was three switches in three places."""
        import autocue.server as srv
        kept = {}
        monkeypatch.setattr(srv, "save_config", lambda config: kept.update(config) or True)

        class Asked:
            async def json(self):
                return {"after": after}
        server.delivery.configure({"destination": "drive", "folder": "Clients", "emails": ["editor@example.com"]})
        assert server._footage_state()["after"] == "auto"                    # as it comes
        assert (await server._handle_footage_save(Asked())).status == 200
        assert server._footage_state()["after"] == after
        assert (server.footage.settings["auto"], "conform" in server.pipeline.auto, "deliver" in server.pipeline.auto) == (goes, goes, goes)
        assert kept["delivery"]["folder"] == "Clients" and kept["delivery"]["emails"] == ["editor@example.com"] and kept["delivery"]["auto"] is goes

    @pytest.mark.parametrize("copies, edits, uploads, now", [
        (True, False, True, "Now: copying by itself, the edit when you press it, the upload by itself. Older shoots wait for you."),
        (False, True, False, "Now: copying when you press it, the edit by itself, the upload when you press it. Older shoots wait for you.")])
    async def test_saved_switches_that_match_neither_choice_are_told_and_not_changed(self, server, copies, edits, uploads, now):
        """An older version's switches stay as they were until the person chooses, and what they do is said."""
        server.footage.configure({"auto": copies, "edit": edits})
        server.delivery.configure({"destination": "drive", "auto": uploads})
        said = server._footage_state()
        assert (said["after"], said["after_now"]) == ("mix", now)
        assert (server.footage.settings["auto"], server.footage.settings["edit"], server.delivery.settings["auto"]) == (copies, edits, uploads)

    @pytest.mark.parametrize("sends", [True, False])
    async def test_start_does_everything_the_upload_too(self, queue, sends):
        """Manual: nothing goes until Start, which then does the lot, and is not offered again after."""
        order = []
        all_do(queue, order)
        queue.auto, queue.manual = {"sync"}, {"ingest", "conform"} | ({"deliver"} if sends else set())
        queue._wake.set()
        await asyncio.sleep(0.05)
        assert order == [] and all(j["start"] for j in queue.state()["jobs"])
        assert queue.ask(STAMP, "all") == ""
        assert not queue.to_start(queue.jobs[STAMP])                       # under way
        last = "deliver" if sends else "sync"
        await settle(lambda: stage(queue, last)["state"] == "done")
        await asyncio.sleep(0.05)
        assert [n for _s, n in order] == ["ingest", "conform", "sync"] + (["deliver"] if sends else [])
        assert {s for s, _n in order} == {STAMP}                           # the other session still waits
        assert not queue.to_start(queue.jobs[STAMP]) and queue.ask(STAMP, "all") == "There is nothing to start"

    async def test_start_does_what_is_left_and_gives_way_to_try_again(self, queue):
        """With the edit made by hand it only syncs what is new and uploads; after a failure the button is Try again."""
        order = []
        all_do(queue, order, deliver=RuntimeError("No internet"))
        queue.auto, queue.manual = set(), {"ingest", "conform", "deliver"}
        queue.ask(STAMP, "conform")
        await settle(lambda: stage(queue, "conform")["state"] == "done")
        assert queue.to_start(queue.jobs[STAMP]) == "deliver"
        queue.ask(STAMP, "all")
        await settle(lambda: stage(queue, "deliver")["state"] == "failed")
        assert [n for _s, n in order] == ["ingest", "conform", "deliver"] and not queue.to_start(queue.jobs[STAMP])

    async def test_there_is_no_start_unless_everything_waits(self, queue):
        """Automatic, and older switches that match neither choice, keep the buttons they have."""
        all_do(queue, [])
        for auto, manual in (({"conform", "sync", "deliver"}, set()), ({"deliver"}, {"conform"}), ({"deliver"}, {"ingest", "conform"}),
                             ({"conform"}, {"deliver"})):
            queue.auto, queue.manual = auto, manual
            assert not any(j["start"] for j in queue.state()["jobs"])
            assert queue.ask(STAMP, "all") == "There is nothing to start"

    def test_both_screens_offer_the_two_choices_and_start(self):
        static = Path(ingest.__file__).parent / "static"
        remote, prompter = (static / "remote.html").read_text("utf-8"), (static / "index.html").read_text("utf-8")
        assert '<option value="auto">Automatic</option><option value="manual">Manual</option>' in remote
        assert "['auto', 'Automatic'], ['manual', 'Manual']" in prompter
        assert 'data-job="all"' in remote and 'data-act="all"' in prompter and 'id="sb-ft-start"' in prompter
        for page in (remote, prompter):
            assert "Choose one" in page and "Wait for me" not in page and "after_now" in page

    @pytest.mark.parametrize("pressed, goes", [("conform", ["ingest", "conform", "sync"]), ("deliver", ["ingest", "conform", "sync", "deliver"])])
    async def test_waiting_to_be_asked_one_press_does_every_step_before_it(self, queue, pressed, goes):
        """Make edit never uploads, and Send does the whole of it."""
        order = []
        all_do(queue, order)
        queue.auto = {"sync"}
        queue._wake.set()
        await asyncio.sleep(0.05)
        assert order == []
        queue.ask(STAMP, pressed)
        await settle(lambda: stage(queue, goes[-1])["state"] == "done")
        await asyncio.sleep(0.05)
        assert [n for _s, n in order] == goes

    @pytest.mark.parametrize("copies, edits", [(True, True), (True, False)])
    async def test_an_old_card_starts_nothing_until_the_person_does(self, server, tmp_path, monkeypatch, copies, edits):
        """Automatic, and the older switches that match neither choice: what was filmed before is not copied, made, sent or shared."""
        monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
        tool, asked = self.no_edit_but_a_drive(server, tmp_path, monkeypatch)
        server.footage.configure({"auto": copies, "edit": edits, "since": time.time()})
        server.delivery.configure({"destination": "drive", "by_script": False, "emails": ["editor@example.com"]})
        monkeypatch.setattr(ingest, "LOOSE_WAIT", 0.0)
        server.pipeline.poll = 0.01
        server.pipeline.start()
        for _ in range(6):
            await server.footage.scan()
            await asyncio.sleep(0.05)
        (job,) = server.pipeline.jobs.values()
        assert all(st["state"] == "waiting" and not st["asked"] for st in job["stages"].values())
        assert not list((tmp_path / "ssd").rglob("*.MP4")) and not (tool / "drive").exists() and asked == []
        assert {c["state"] for c in server.footage.cards.values()} == {"found"}         # not "safe to unplug"
        assert server.pipeline.state()["jobs"][0]["start"] is edits                     # one press does it all, where the rest is automatic

        async def made(job, _q):
            root = Path(job["facts"]["shoot"])
            put(root / "XML" / "Shelves test - Premiere.xml", b"<xmeml/>")
            job["facts"]["session"] = str(root)
        server.pipeline.workers["conform"] = made
        # Its clips asked for by hand: they are copied, and that is all
        server.pipeline.ask(job["stamp"], "ingest")
        await settle(lambda: job["stages"]["ingest"]["state"] == "done", 10)
        server.pipeline.ask(job["stamp"], "conform")
        await settle(lambda: job["stages"]["conform"]["state"] == "done", 10)
        await asyncio.sleep(0.1)
        assert not job["stages"]["deliver"]["asked"] and job["stages"]["deliver"]["state"] == "waiting" and not (tool / "drive").exists()
        assert server.pipeline.ask(job["stamp"], "all" if edits else "deliver") == ""
        await settle(lambda: job["stages"]["deliver"]["state"] == "done", 10)
        await server.pipeline.stop()
        assert [name for name, *_ in asked] == ["Shelves test"] and len(server.pipeline.jobs) == 1

    async def test_half_sent_clips_of_yesterday_start_nothing_even_once_whole(self, server, tmp_path, monkeypatch):
        """Two clips cut off in the Camera Wi-Fi inbox, then sent again whole, with one that can't say when it was filmed."""
        from .test_ftpin import clip
        yesterday = time.time() - 24 * 3600
        monkeypatch.setattr(ingest, "LOOSE_WAIT", 0.0)
        box = server.footage.inbox = ingest.ftpin.Inbox(tmp_path / "ssd" / "ftp_inbox", tmp_path / "secret", port=0, passive=None)
        server.footage.volumes = FakeVolumes()
        server.footage.configure({"ftp": True, "since": time.time()})
        try:
            whole = {f"C20261223_{n:04d}.MP4": clip(yesterday + 60 * n, 30.0) for n in (14, 15)}
            for name, data in whole.items():
                path = put(box.incoming / "DCIM" / name, data[:12_000])
                os.utime(path, (yesterday, yesterday))
            for _ in range(3):
                await server.footage.scan()
            assert box.incomplete() == sorted(whole) and not server.footage.unmatched
            for name, data in {**whole, "C20261223_0016.MP4": clip(-2082844800, 30.0)}.items():       # (no date in its header)
                assert box.file(put(box.incoming / "DCIM" / name, data)) is not None
            for _ in range(3):
                await server.footage.scan()
            assert [c["name"] for c in server.footage.unmatched] == ["C20261223_0015.MP4", "C20261223_0014.MP4"] and len(server.pipeline.jobs) == 1
            assert [c["name"] for c in server.footage.waiting] == ["C20261223_0016.MP4"]        # dated as it came: it looks like the old session's
            storage.clear(tmp_path / "ssd", next(iter(server.pipeline.jobs)), "all")        # with that gone, it matches none, and is still not taken for a new shoot
            server.footage.since = time.time() - 60
            for _ in range(3):
                await server.footage.scan()
            assert len(server.footage.unmatched) == 3 and not server.pipeline.jobs
            assert not any(st["asked"] for j in server.pipeline.jobs.values() for st in j["stages"].values())
            put(box.incoming / "DCIM" / "C20261224_0001.MP4", clip(time.time() + 1, 1.0))      # filmed since: a shoot of its own
            box.file(box.incoming / "DCIM" / "C20261224_0001.MP4")
            for _ in range(2):
                await server.footage.scan()
            new = [j for j in server.pipeline.jobs.values() if j["facts"].get("loose")]
            assert len(new) == 1 and len(new[0]["facts"]["picked"]) == 1 and new[0]["stages"]["ingest"]["asked"]
        finally:
            box.stop()

    async def test_it_counts_from_when_it_was_set(self, server, monkeypatch):
        """Set by the choice, by the older switches or at the first start of this version; not moved by any other setting."""
        import autocue.server as srv
        config, now = {}, [1000.0]
        monkeypatch.setattr(srv, "load_config", lambda: json.loads(json.dumps(config)))
        monkeypatch.setattr(srv, "save_config", lambda c: config.update(json.loads(json.dumps(c))) or True)
        monkeypatch.setattr(srv.time, "time", lambda: now[0])

        async def save(handler, **data):
            class Asked:
                async def json(self):
                    return data
            now[0] += 100
            assert (await handler(Asked())).status == 200
            assert config["footage"]["since"] == server.footage.since
            return server.footage.since
        footage, delivery = server._handle_footage_save, server._handle_delivery_save
        server._first_of_this_kind()
        assert config["footage"]["since"] == server.footage.since == 1000.0
        server._first_of_this_kind()                                    # the next start leaves it
        assert await save(footage, proxies=False) == await save(delivery, folder="Clients") == await save(footage, after="auto") == 1000.0
        assert await save(footage, after="manual") == 1000.0
        assert await save(footage, after="auto") == 1500.0
        assert await save(footage, after="auto") == 1500.0
        assert await save(footage, edit=False) == 1500.0
        assert await save(footage, edit=True) == 1800.0
        assert await save(delivery, auto=False) == 1800.0
        assert await save(delivery, auto=True) == 2000.0

    async def test_a_session_begun_before_is_old_and_one_begun_after_is_not(self, server):
        (job,) = [j for j in (server.pipeline.sync(server._recordings_into()), server.pipeline.jobs)[1].values()]
        server.footage.since = self.rolled - 60
        assert not server.footage.old(job)
        server.footage.since = self.rolled + 30                         # in the middle of it: the person starts it
        assert server.footage.old(job)
        empty = {"stamp": "2026-12-01_10-00-00", "facts": {}}            # nothing read in it: by when it was made
        assert server.footage.old(empty)
        server.footage.since = 0.0
        assert not server.footage.old(empty) and not server.footage.old(job)

    async def test_a_session_that_is_not_open_is_read_from_the_drive_and_not_written(self, server, tmp_path):
        stamp = next((tmp_path / "ssd").glob("session_*.json")).stem[len("session_"):]
        before = {p.name: p.read_bytes() for p in (tmp_path / "ssd").glob("*_2*.json*")}
        check = await server._check_of(stamp)
        assert len(check.results) == 4 and check is not server.line_check and len(check.edit_pieces()) >= 1
        check._save()
        assert {p.name: p.read_bytes() for p in (tmp_path / "ssd").glob("*_2*.json*")} == before and not list((tmp_path / "ssd").glob("cutlist*"))

    async def test_the_folder_is_there_as_soon_as_a_session_ends(self, server, tmp_path, monkeypatch):
        stamp = next((tmp_path / "ssd").glob("session_*.json")).stem[len("session_"):]
        monkeypatch.setattr(type(server.line_check), "stamp", property(lambda self: stamp))
        server._master_kept()
        await settle(lambda: server.pipeline.jobs[stamp]["facts"].get("shoot"))
        root = Path(server.pipeline.jobs[stamp]["facts"]["shoot"])
        assert (root / "shoot.json").is_file() and (root / "Footage").is_dir() and not (root / "jobs.json").exists()

    async def test_what_must_not_be_disturbed_and_what_may_wait(self, server, monkeypatch):
        """The queue waits for a camera, and says so to others. It never says that it is itself at work: they would wait for each other."""
        assert not server.pipeline.busy() and server._busy_with() == []
        monkeypatch.setattr(server.recorder, "state", lambda: {"rolling": 2, "cameras": []})
        assert server.pipeline.busy() and server._busy_with() == ["recording"]
        monkeypatch.setattr(server.recorder, "state", lambda: {"rolling": 0, "cameras": []})
        server.free.on = True
        assert server.pipeline.busy() and server._busy_with() == ["recording"]
        server.free.on, server.is_prompting = False, True
        assert server._busy_with() == ["prompting"]
        server.is_prompting, server.others_recording = False, "multicam"
        assert server.pipeline.busy() and server._busy_with() == []
        assert suite.ping(True, ["recording"])["busy"] == ["recording"] and suite.ping()["busy"] == []

    async def test_a_freestyles_lines_are_waited_for_ten_minutes_at_most(self, server, monkeypatch):
        import autocue.server as srv
        monkeypatch.setattr(type(server.line_check), "stamp", property(lambda self: STAMP))
        now = [100.0]
        monkeypatch.setattr(srv.time, "monotonic", lambda: now[0])
        server.free.phase = "tidying"
        assert server._not_ready({"stamp": STAMP}) and not server._not_ready({"stamp": OTHER})
        now[0] += 599
        assert not server._not_ready({"stamp": OTHER}) and server._not_ready({"stamp": STAMP})
        now[0] += 2
        assert not server._not_ready({"stamp": STAMP})
        server.free.phase = "done"
        assert not server._not_ready({"stamp": STAMP}) and server._lines_since is None

    async def test_another_app_that_records_is_heard(self, tmp_path, monkeypatch):
        from aiohttp import web
        monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
        busy = [["recording"]]
        app = web.Application()

        async def ping(_request):
            return web.json_response({"app": "multicam-viewer", "busy": busy[0]})
        app.router.add_get("/api/ping", ping)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        put(tmp_path / "studio/running/multicam.json", json.dumps({"port": site._server.sockets[0].getsockname()[1]}).encode())
        put(tmp_path / "studio/running/gone.json", b'{"port": 9}')
        assert await suite.recording_elsewhere() == "multicam"
        busy[0] = ["syncing"]                   # work of its own that may wait: ours goes on
        assert await suite.recording_elsewhere() == ""
        await runner.cleanup()

    async def test_an_app_that_stopped_answering_is_not_believed_for_ever(self, server, monkeypatch):
        """Slow is not stopped, but one that hangs in the middle of a recording holds the work for a minute at most."""
        import autocue.server as srv
        now, says, asked = [1000.0], [True], []
        monkeypatch.setattr(srv.time, "monotonic", lambda: now[0])

        async def nobody(before=""):
            return ""

        async def recording(_url, before=False):
            asked.append(before)
            return True if says[0] else before      # else too slow to answer
        monkeypatch.setattr(srv.suite, "recording_elsewhere", nobody)
        monkeypatch.setattr(srv.multicam_link, "recording", recording)
        server.others_recording = await server._who_records()
        assert server.others_recording == "multicam" and asked == [False]
        says[0] = False
        for later, heard in ((30, "multicam"), (29, "multicam"), (2, "")):
            now[0] += later
            server.others_recording = await server._who_records()
            assert server.others_recording == heard

    async def test_one_that_does_not_take_the_call_is_gone(self, tmp_path, monkeypatch):
        """A closed port on Windows is refused so late that it looked like an app too slow to answer."""
        import aiohttp

        async def never(self, *_args, **_kwargs):
            raise aiohttp.ServerTimeoutError("Connection timeout")
        monkeypatch.setattr(aiohttp.TCPConnector, "connect", never)
        monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
        put(tmp_path / "studio/running/multicam.json", b'{"port": 9}')
        assert not await multicam_link.recording("http://127.0.0.1:9", True)
        assert await suite.recording_elsewhere("multicam") == ""

    async def test_a_multicam_that_only_its_cameras_tell_of_is_heard(self, server, monkeypatch):
        """Multicam 0.15.3 and 0.16.0 don't say in their ping that they record: its cameras' own state does."""
        from aiohttp import web
        rolls, late, status = [True], [0.0], [200]

        async def state(_request):
            await asyncio.sleep(late[0])
            return web.json_response({"cameras": [{"id": "a", "state": {"connected": True, "recording": False}},
                                                  {"id": "b", "state": {"connected": True, "recording": rolls[0]}}]}, status=status[0])
        app = web.Application()
        app.router.add_get("/api/state", state)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = server.multicam_url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        real = multicam_link.recording
        assert await server._who_records() == "multicam"
        late[0] = 0.4                           # too slow to answer: as it was
        assert await real(url, True, 0.1) and not await real(url, False, 0.1)
        late[0], status[0] = 0.0, 401
        assert not await real(url)
        rolls[0], status[0] = False, 200
        assert await server._who_records() == ""
        rolls[0] = True
        assert not await real(url.replace("127.0.0.1", "192.0.2.7"))        # another computer's: nothing here slows it
        await runner.cleanup()
        assert not await real(url, True)        # gone: nothing is held for it

    async def test_the_edit_cleared_over_the_web_can_be_made_again(self, server, tmp_path):
        class Asked:
            def __init__(self, body):
                self.body = body

            async def json(self):
                return self.body
        server.pipeline.sync(server._recordings_into())
        (stamp,) = server.pipeline.jobs
        root = server.shoots.ready(stamp)
        put(root / "Footage" / "C0001.MP4")
        put(root / "XML" / "Shelves test - Premiere.xml")
        job = server.pipeline.jobs[stamp]
        job["facts"]["session"] = str(root)
        job["stages"]["conform"]["state"] = "done"
        assert server._handover_folders(stamp) == (root, root / "Footage")
        server._places = lambda: [{"path": "ssd", "folder": str(tmp_path / "ssd"), "active": True, "name": "SSD"}]
        r = await server._handle_storage_clear(Asked({"place": "ssd", "stamp": stamp, "part": "edit"}))
        assert r.status == 200 and (root / "Footage" / "C0001.MP4").is_file()
        assert job["stages"]["conform"]["state"] == "waiting" and server._handover_folders(stamp) is None


# ---------------------------------------------------------------- sent on

class TestSentOn:
    def test_a_computer_is_given_the_clips_once_and_last_where_they_lie(self, tmp_path):
        from autocue import handover
        root = edited(tmp_path)
        put(root / "Footage/Wide/Proxy/C0001S03.MP4")
        found = [inside for inside, _path in handover.files(root, root / "Footage")]
        assert found[-2:] == ["Footage/Wide/Proxy/C0001S03.MP4", "Footage/Wide/C0001.MP4"] and len(found) == len(set(found))
        assert "jobs.json" not in found and "shoot.json" in found
        assert not [f for f, _p in handover.files(root, root / "Footage", clips=False, proxies=False) if f.startswith("Footage/")]

    async def test_drive_is_sent_the_same(self, tmp_path):
        from autocue.deliver import Delivery
        root = edited(tmp_path / "media")
        queue = Pipeline(tmp_path / "media")
        queue.sync([{"stamp": STAMP, "name": "Show"}])
        delivery = Delivery(queue, lambda stamp: root / "Footage", None, tmp_path / "conf", tmp_path / "client", ["rclone"])
        delivery.configure({"destination": "drive", "by_script": False})
        put(tmp_path / "conf", b"refresh_token")
        sent = []

        async def online():
            return True

        async def copy(command, folder, to, extra, progress, q):
            sent.append((folder, to, extra))

        async def link(*_a):
            return ""
        delivery.online, delivery._copy, delivery._link = online, copy, link
        job = queue.jobs[STAMP]
        job["facts"]["shoot"] = str(root)
        with pytest.raises(RuntimeError, match="Make the edit first"):
            await delivery.work(job, queue)
        job["stages"]["sync"]["state"] = "done"                 # only synced, with no edit: it is sent all the same
        await delivery.work(job, queue)
        (first, to, extra), (clips, there, only) = sent
        assert first == root and "/Footage/**" in extra and "/jobs.json" in extra
        assert clips == root / "Footage/Wide" and there == f"{to}/Footage/Wide" and only == ["--include", "/C0001.MP4"]
