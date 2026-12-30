"""Footage from a camera or card plugged into the prompter."""

import asyncio
import json
import time
import os
from pathlib import Path

import pytest

from autocue import ingest
from autocue.ingest import Footage, card_at, choose, copy_checked, window
from autocue.pipeline import Pipeline

STAMP, OTHER = "2026-12-04_10-00-00", "2026-12-04_15-00-00"
SHOT = 1_796_378_400.0              # when the first recording was shot


def make_card(root: Path, clips: dict[str, float], proxies: bool = True) -> Path:
    """A Sony card: clips by name and the time each was written."""
    folder = root / "PRIVATE" / "M4ROOT" / "CLIP"
    folder.mkdir(parents=True)
    (root / "PRIVATE" / "M4ROOT" / "SUB").mkdir()
    for name, written in clips.items():
        for path, size in ((folder / f"{name}.MP4", 300_000), (folder / f"{name}M01.XML", 2_000),
                           (root / "PRIVATE" / "M4ROOT" / "SUB" / f"{name}S03.MP4", 40_000)):
            if "SUB" in path.parts and not proxies:
                continue
            path.write_bytes(os.urandom(size))
            os.utime(path, (written, written))
    return folder


def make_recording(folder: Path, stamp: str, at: float) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"lines_{stamp}.jsonl").write_text(
        "".join(json.dumps({"id": n, "at": at + 30 * n}) + "\n" for n in range(1, 5)), encoding="utf-8")


class FakeVolumes:
    def __init__(self, *volumes):
        self.volumes, self.did = [dict(v) for v in volumes], []
        self.where: dict[str, str] = {}

    async def list(self):
        return [dict(v) for v in self.volumes]

    async def mount(self, dev, readonly):
        self.did.append(("mount", dev, "ro" if readonly else "rw"))
        volume = next(v for v in self.volumes if v["dev"] == dev)
        if volume.get("refuse"):
            raise OSError("Not authorized to perform operation")
        volume["mount"] = self.where[dev]
        return self.where[dev]

    async def unmount(self, dev):
        self.did.append(("unmount", dev))
        next(v for v in self.volumes if v["dev"] == dev)["mount"] = ""


def volume(dev, mount="", label="", model="ILCE-7M4"):
    return {"dev": dev, "kind": "exfat", "label": label, "mount": mount, "size": 64e9, "model": model}


async def settle(check, seconds=3.0):
    end = asyncio.get_event_loop().time() + seconds
    while not check():
        assert asyncio.get_event_loop().time() < end, "it never happened"
        await asyncio.sleep(0.01)


class TestChoosing:
    def test_a_card_is_known_by_its_folders(self, tmp_path):
        assert card_at(tmp_path) is None
        folder = make_card(tmp_path, {})
        assert card_at(tmp_path) == folder
        # An exFAT card has the folder at its top
        (tmp_path / "x" / "M4ROOT" / "CLIP").mkdir(parents=True)
        assert card_at(tmp_path / "x") == tmp_path / "x" / "M4ROOT" / "CLIP"

    def test_when_a_recording_was_shot(self, tmp_path):
        make_recording(tmp_path, STAMP, SHOT)
        assert window(tmp_path / f"lines_{STAMP}.jsonl") == (SHOT + 30 - 60, SHOT + 120 + 60)
        assert window(tmp_path / "lines_none.jsonl") is None

    def test_the_clips_shot_then_with_their_sidecars_and_proxies(self, tmp_path):
        folder = make_card(tmp_path, {"C0001": SHOT - 86400, "C0002": SHOT + 200, "C0003": SHOT + 3600 + 300,
                                      "C0004": SHOT + 5 * 3600})
        found = choose(folder, (SHOT, SHOT + 120))
        assert [(p.name, sub) for p, sub in found] == [
            ("C0002.MP4", ""), ("C0002M01.XML", ""), ("C0002S03.MP4", "Proxy"),
            ("C0003.MP4", ""), ("C0003M01.XML", ""), ("C0003S03.MP4", "Proxy")]      # C0003: a clock an hour ahead
        assert [p.name for p, _ in choose(folder, (SHOT, SHOT + 120), proxies=False)] == [
            "C0002.MP4", "C0002M01.XML", "C0003.MP4", "C0003M01.XML"]

    def test_the_cameras_clock_is_worked_out_from_the_card(self):
        stops = [SHOT + 11, SHOT + 26, SHOT + 257]
        written = [SHOT - 40000, SHOT + 3647 - 900, SHOT + 3658, SHOT + 3673, SHOT + 3904]     # an hour and 47 s ahead
        assert ingest.clock_offset(stops, written) == pytest.approx(3647, abs=1)
        assert ingest.clock_offset(stops, [w - 3647 + 12 for w in written]) == pytest.approx(12, abs=1)
        assert ingest.clock_offset(stops, []) is None
        # A clip far too short for the run it seems to end has no say in what the clock is out by
        assert ingest.clock_offset([(SHOT, SHOT + 91)], [SHOT + 91 - 3736], [0.5]) is None
        assert ingest.clock_offset([(SHOT, SHOT + 91)], [SHOT + 91 - 3565], [90.4]) == pytest.approx(-3565, abs=1)
        assert ingest.fits((SHOT, SHOT + 4), 0.5) and ingest.fits((None, SHOT), 0.5) and ingest.fits((SHOT, SHOT + 91), None)
        assert ingest.clock_offset(stops, [SHOT + 100000]) is None          # nothing a clock would be out by
        # One stop, and a clip an hour before as well as the right one: either could be it
        assert ingest.clock_offset([SHOT], [SHOT + 5, SHOT + 3605]) is None

    def test_one_clip_of_about_the_right_length_is_no_reason_to_think_the_clock_many_hours_out(self):
        """A clip of the afternoon went with a freestyle of the night before (22 Dec 2026)."""
        night = [(SHOT, SHOT + 27), (SHOT + 1, SHOT + 27.4), (SHOT + 1, SHOT + 28)]       # three cameras, one stop
        later = SHOT + 27 + 14 * 3600 - 120
        assert ingest.clock_offset(night, [later], [25.0]) is None
        assert ingest.clock_offset(night, [later, later + 600], [25.0, 25.0]) is None
        # Two clips that agree on it are: a camera set to another country's time
        both = [*night, (SHOT + 300, SHOT + 340)]
        assert ingest.clock_offset(both, [later, later + 313], [25.0, 40.0]) == pytest.approx(14 * 3600 - 120, abs=2)
        # An hour behind, one clip still tells it, whatever else the day held
        test = (SHOT + 50000, SHOT + 50093)
        assert ingest.clock_offset([*night, test], [later, test[1] - 3559], [25.0, 93.0]) == pytest.approx(-3559, abs=1)

    def test_with_the_clock_known_only_the_runs_own_clips_are_chosen(self, tmp_path):
        folder = make_card(tmp_path / "card", {"C0047": SHOT + 3647 - 290, "C0048": SHOT + 3658, "C0049": SHOT + 3673,
                                               "C0050": SHOT + 3904}, proxies=False)
        media = tmp_path / "media"
        media.mkdir()
        events = []
        for rolled, stopped in ((SHOT, SHOT + 11), (SHOT + 16, SHOT + 26), (SHOT + 189, SHOT + 257)):
            events += [{"t": rolled, "camera": "A", "event": "roll_sent"}, {"t": rolled + .05, "camera": "A", "event": "recording"},
                       {"t": stopped, "camera": "A", "event": "stop_sent"}, {"t": stopped + .03, "camera": "A", "event": "stopped"}]
        (media / f"session_{STAMP}.json").write_text(json.dumps({"events": events}), encoding="utf-8")
        (media / f"lines_{STAMP}.jsonl").write_text(
            json.dumps({"id": 1, "at": SHOT + 227}) + "\n" + json.dumps({"id": 2, "at": SHOT + 252}) + "\n", encoding="utf-8")
        ran = ingest.runs(media / f"session_{STAMP}.json", media / f"lines_{STAMP}.jsonl")
        assert ran == [(SHOT + 189, SHOT + 257)]                            # the two short runs have no takes in them
        footage = Footage(Pipeline(media), media, None, FakeVolumes())
        footage.pipeline.sync([{"stamp": STAMP, "name": "x"}])
        assert footage.offset(folder) == pytest.approx(3647, abs=1)
        wanted = footage.wanted(STAMP, {"mount": str(tmp_path / "card")})
        assert [p.name for p, _ in wanted] == ["C0050.MP4", "C0050M01.XML"]
        # The clock put right since: a later recording's clips are found by its own stops
        later = "2026-12-04_19-00-00"
        (media / f"session_{later}.json").write_text(json.dumps({"events": [
            {"t": SHOT + 9000, "camera": "A", "event": "roll_sent"}, {"t": SHOT + 9060, "camera": "A", "event": "stopped"},
            {"t": SHOT + 9100, "camera": "A", "event": "roll_sent"}, {"t": SHOT + 9160, "camera": "A", "event": "stopped"}]}), encoding="utf-8")
        (media / f"lines_{later}.jsonl").write_text(json.dumps({"id": 1, "at": SHOT + 9150}) + chr(10), encoding="utf-8")
        for name, written in (("C0051", SHOT + 9061), ("C0052", SHOT + 9161)):
            (folder / f"{name}.MP4").write_bytes(b"x")
            os.utime(folder / f"{name}.MP4", (written, written))
        footage.pipeline.sync([{"stamp": STAMP, "name": "x"}, {"stamp": later, "name": "y"}])
        assert footage.offset(folder, later) == pytest.approx(1, abs=1)
        assert [p.name for p, _ in footage.wanted(later, {"mount": str(tmp_path / "card")})] == ["C0052.MP4"]
        assert [p.name for p, _ in footage.wanted(STAMP, {"mount": str(tmp_path / "card")})] == ["C0050.MP4", "C0050M01.XML"]
        # A recording with no camera rolled by the prompter: by the times, loosely, as before
        (media / f"session_{STAMP}.json").write_text(json.dumps({"events": []}), encoding="utf-8")
        assert len(footage.wanted(STAMP, {"mount": str(tmp_path / "card")})) == 8

    @staticmethod
    def evening(tmp_path, mode):
        """28 Dec 2026, by its own times: an interview of two recordings, a sound-only freestyle, a filmed one. The camera is 41.7 s ahead."""
        folder = make_card(tmp_path / "card", {"C0008": SHOT + 28 + 41.7, "C0009": SHOT + 79 + 41.7, "C0010": SHOT + 1321 + 41.7}, proxies=False)
        media = tmp_path / "media"
        media.mkdir()

        def studio(began, ended):       # an interview's cameras: Studio rolls them, and only multicam tells of it
            return [{"t": began, "camera": "multicam", "event": "recording_started", "confirmed": {"4f": "then"}},
                    {"t": ended, "camera": "A7IV", "event": "stopped"}, {"t": ended, "camera": "multicam", "event": "recording_stopped"}]
        for stamp, how, events, takes in (
                ("2026-12-28_04-05-49", "video", studio(SHOT, SHOT + 28), (5, 26)), ("2026-12-28_04-06-21", "video", studio(SHOT + 32, SHOT + 79), (40, 75)),
                ("2026-12-28_04-22-49", mode, [], (1032, 1064)),
                ("2026-12-28_04-26-33", "video", [{"t": SHOT + 1245, "camera": "A7IV", "event": "roll_sent"}, {"t": SHOT + 1321, "camera": "A7IV", "event": "stopped"}], (1250, 1315))):
            (media / f"session_{stamp}.json").write_text(json.dumps({"mode": how, "events": events}), encoding="utf-8")
            (media / f"lines_{stamp}.jsonl").write_text("".join(json.dumps({"at": SHOT + t}) + "\n" for t in takes), encoding="utf-8")
        footage = Footage(Pipeline(media), media, None, FakeVolumes())
        footage.pipeline.sync([{"stamp": p.stem[8:], "name": "x"} for p in media.glob("session_*.json")])
        assert footage.offset(folder) == pytest.approx(41.7, abs=.5)
        return footage, {"mount": str(tmp_path / "card"), "dev": "sdb1", "name": "A7IV"}

    @pytest.mark.parametrize("mode", ["audio", "video"])
    def test_a_recording_no_camera_filmed_takes_no_other_recordings_clips(self, tmp_path, mode):
        """
        Three clips went with a sound-only freestyle, and its edit failed for them. Nor do they go with one that has the
        cameras on and none rolling; and each recording of an interview has its own clip alone.
        """
        footage, card = self.evening(tmp_path, mode)
        found = {stamp[11:16]: [p.stem for p, sub in footage.wanted(stamp, card) if p.suffix == ".MP4"] for stamp in footage.pipeline.jobs}
        assert found == {"04-05": ["C0008"], "04-06": ["C0009"], "04-22": [], "04-26": ["C0010"]}

    def test_a_camera_started_by_hand_still_has_its_clip_found(self, tmp_path):
        """The clip it was filming at the takes, by its clock as the other recordings tell it, and only that one."""
        footage, card = self.evening(tmp_path, "video")
        extra = tmp_path / "card" / "PRIVATE" / "M4ROOT" / "CLIP" / "C0011.MP4"
        extra.write_bytes(b"x")
        os.utime(extra, (SHOT + 1066 + 41.7,) * 2)
        assert [p.stem for p, _ in footage.wanted("2026-12-28_04-22-49", card)] == ["C0011"]

    def test_a_clip_is_not_put_with_a_sound_only_recording_by_hand(self, tmp_path):
        """It would never be copied: the footage of such a recording is left out."""
        footage, _card = self.evening(tmp_path, "audio")
        footage.unmatched = [{"dev": "sdb1", "id": "one", "name": "C0008.MP4", "written": SHOT, "seconds": 5}]
        assert "sound only" in footage.pick("sdb1", "one", "2026-12-28_04-22-49")

    def test_a_run_with_sound_and_no_take_keeps_its_clip(self, tmp_path):
        """A line read again, its words not made out: its clip was left on the card as nobody's (28 Dec 2026, the times are that shoot's)."""
        first, again = (SHOT, SHOT + 33.9), (SHOT + 45.6, SHOT + 53.2)
        folder = make_card(tmp_path / "card", {"C0005": first[1] + 41, "C0006": again[1] + 41}, proxies=False)
        media = tmp_path / "media"
        media.mkdir()
        events = [e for rolled, stopped in (first, again) for e in ({"t": rolled, "camera": "A", "event": "roll_sent"}, {"t": stopped, "camera": "A", "event": "stopped"})]

        def wanted(seconds):
            (media / f"session_{STAMP}.json").write_text(json.dumps({"events": events, "masters": [
                {"file": "run_01.wav", "started": first[0], "seconds": 33.2}, {"file": "run_02.wav", "started": again[0], "seconds": seconds}]}), encoding="utf-8")
            footage = Footage(Pipeline(media), media, None, FakeVolumes())
            footage.pipeline.sync([{"stamp": STAMP, "name": "x"}])
            return [p.name for p, _ in footage.wanted(STAMP, {"mount": str(tmp_path / "card")}) if p.suffix == ".MP4"]
        (media / f"lines_{STAMP}.jsonl").write_text(json.dumps({"id": 1, "at": SHOT + 30}) + "\n", encoding="utf-8")
        assert card_at(tmp_path / "card") == folder
        assert wanted(6.6) == ["C0005.MP4", "C0006.MP4"]
        assert wanted(2.0) == ["C0005.MP4"]                 # Start pressed by mistake: left for the person to say

    async def test_a_copy_is_read_back_and_keeps_its_time(self, tmp_path):
        source = tmp_path / "a.mp4"
        source.write_bytes(os.urandom(100_000))
        os.utime(source, (SHOT, SHOT))
        sizes = []

        async def between(n):
            sizes.append(n)
        check = await copy_checked(source, tmp_path / "out" / "a.mp4", between)
        assert (tmp_path / "out" / "a.mp4").read_bytes() == source.read_bytes() and len(check) >= 16
        assert (tmp_path / "out" / "a.mp4").stat().st_mtime == SHOT and sum(sizes) == 200_000         # copied, then read back
        assert not list((tmp_path / "out").glob("*.part"))

    async def test_a_copy_that_differs_is_refused_and_not_kept(self, tmp_path, monkeypatch):
        source = tmp_path / "a.mp4"
        source.write_bytes(os.urandom(50_000))
        real = ingest._read_block

        def flipped(back, digest):
            n = real(back, digest)
            digest.update(b"x")             # the disk gives back something else
            return n
        monkeypatch.setattr(ingest, "_read_block", flipped)

        async def between(n):
            pass
        with pytest.raises(OSError, match="faithfully"):
            await copy_checked(source, tmp_path / "out" / "a.mp4", between)
        assert not list((tmp_path / "out").iterdir())


class TestFootage:
    @pytest.fixture
    async def rig(self, tmp_path):
        media, card = tmp_path / "media", tmp_path / "card"
        make_recording(media, STAMP, SHOT)
        make_recording(media, OTHER, SHOT + 5 * 3600)
        make_card(card, {"C0001": SHOT - 86400, "C0002": SHOT + 200, "C0003": SHOT + 5 * 3600 + 100})
        queue = Pipeline(media)
        queue.poll = 0.01
        queue.sync([{"stamp": STAMP, "name": "Morning"}, {"stamp": OTHER, "name": "Afternoon"}])
        volumes = FakeVolumes(volume("/dev/sda1"))
        volumes.where["/dev/sda1"] = str(card)
        told = []

        async def changed():
            told.append(1)
        footage = Footage(queue, media, changed, volumes)
        queue.start()
        yield footage, queue, volumes, media, card
        await queue.stop()

    async def test_plugging_in_the_camera_copies_each_recordings_clips(self, rig):
        footage, queue, volumes, media, card = rig
        assert await footage.scan() is True
        assert volumes.did == [("mount", "/dev/sda1", "ro")]                    # only ever read
        assert footage.state()["cards"] == [{"dev": "/dev/sda1", "mount": str(card), "name": "ILCE-7M4",
                                             "state": "queued", "clips": 3}]
        await settle(lambda: all(queue.jobs[s]["stages"]["ingest"]["state"] == "done" for s in (STAMP, OTHER)))
        got = sorted(str(p.relative_to(media)).replace(os.sep, "/") for p in media.rglob("*") if "footage_" in str(p) and p.is_file())
        assert got == [f"footage_{STAMP}/C0002.MP4", f"footage_{STAMP}/C0002M01.XML", f"footage_{STAMP}/Proxy/C0002S03.MP4",
                       f"footage_{OTHER}/C0003.MP4", f"footage_{OTHER}/C0003M01.XML", f"footage_{OTHER}/Proxy/C0003S03.MP4"]
        assert (media / f"footage_{STAMP}" / "C0002.MP4").read_bytes() == (card / "PRIVATE/M4ROOT/CLIP/C0002.MP4").read_bytes()
        stage = queue.jobs[STAMP]["stages"]["ingest"]
        assert stage["message"] == "1 clip and 1 proxy, 0.0 GB, all checked"
        facts = queue.jobs[STAMP]["facts"]["footage"]["C0002.MP4"]
        assert facts["size"] == 300_000 and facts["from"] == "ILCE-7M4" and len(facts[ingest.CHECK]) >= 16
        assert footage.cards["/dev/sda1"]["state"] == "safe"
        # The card is as it was
        assert sorted(p.name for p in (card / "PRIVATE/M4ROOT/CLIP").iterdir()) == [
            "C0001.MP4", "C0001M01.XML", "C0002.MP4", "C0002M01.XML", "C0003.MP4", "C0003M01.XML"]

    async def test_plugged_in_again_nothing_is_copied_twice(self, rig):
        footage, queue, volumes, media, card = rig
        await footage.scan()
        await settle(lambda: all(queue.jobs[s]["stages"]["ingest"]["state"] == "done" for s in (STAMP, OTHER)))
        assert await footage.eject("/dev/sda1") == "" and footage.cards == {} and volumes.did[-1] == ("unmount", "/dev/sda1")
        await footage.scan()
        assert footage.cards == {}                              # ejected: left alone until it is pulled out
        volumes.volumes = []
        await footage.scan()
        volumes.volumes = [volume("/dev/sda1")]
        await footage.scan()
        assert footage.cards["/dev/sda1"]["state"] == "safe" and queue.unfinished() == set()

    async def test_a_recording_made_after_the_card_was_seen_is_picked_up(self, rig):
        footage, queue, volumes, media, card = rig
        del queue.jobs[OTHER]                                   # the queue has not heard of this one yet
        footage.refresh = lambda: queue.sync([{"stamp": STAMP, "name": "Morning"}, {"stamp": OTHER, "name": "Afternoon"}])
        footage.refresh = None
        await footage.scan()
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        assert OTHER not in queue.jobs and footage.cards["/dev/sda1"]["state"] == "safe"
        footage.refresh = lambda: queue.sync([{"stamp": STAMP, "name": "Morning"}, {"stamp": OTHER, "name": "Afternoon"}])
        await footage.scan()                                    # the same card, still plugged in
        await settle(lambda: OTHER in queue.jobs and queue.jobs[OTHER]["stages"]["ingest"]["state"] == "done")
        assert (media / f"footage_{OTHER}" / "C0003.MP4").is_file()

    async def test_a_failed_copy_is_not_tried_again_by_itself(self, rig, monkeypatch):
        footage, queue, volumes, media, card = rig
        tries = []

        async def broken(source, target, between):
            tries.append(source.name)
            raise OSError("The card went away")
        monkeypatch.setattr(ingest, "copy_checked", broken)
        await footage.scan()
        await settle(lambda: all(queue.jobs[s]["stages"]["ingest"]["state"] == "failed" for s in (STAMP, OTHER)))
        before = len(tries)
        for _ in range(3):
            await footage.scan()
        await asyncio.sleep(0.05)
        assert len(tries) == before and "could be read" in queue.jobs[STAMP]["stages"]["ingest"]["message"]

    async def test_it_waits_to_be_asked_when_not_set_to_begin_by_itself(self, rig):
        footage, queue, volumes, media, card = rig
        footage.configure({"auto": False, "proxies": False})
        await footage.scan()
        assert footage.cards["/dev/sda1"]["state"] == "found" and queue.unfinished() == set()
        assert queue.ask(STAMP, "ingest") == ""
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        assert sorted(p.name for p in (media / f"footage_{STAMP}").iterdir()) == ["C0002.MP4", "C0002M01.XML"]
        assert queue.jobs[OTHER]["stages"]["ingest"]["state"] == "waiting"

    async def test_asked_with_nothing_plugged_in_it_says_so(self, rig):
        footage, queue, volumes, media, card = rig
        volumes.volumes = []
        queue.ask(STAMP, "ingest")
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "failed")
        assert "Plug in the camera" in queue.jobs[STAMP]["stages"]["ingest"]["message"]

    @pytest.mark.parametrize("by_itself", [True, False])
    async def test_a_camera_pulled_out_mid_copy_is_carried_on_with_for_every_recording(self, rig, monkeypatch, by_itself):
        """The one being copied went on by itself, but those behind it in the queue waited for Retry (30 Dec 2026)."""
        footage, queue, volumes, media, card = rig
        footage.configure({"auto": by_itself, "edit": False})
        away, real = card.with_name("away"), ingest.copy_checked

        async def pulled(source, target, between):
            volumes.volumes = []
            card.rename(away)
            raise OSError("The device is not ready")
        monkeypatch.setattr(ingest, "copy_checked", pulled)
        await footage.scan()
        for stamp in () if by_itself else (STAMP, OTHER):
            queue.ask(stamp, "ingest")
        stages = [queue.jobs[s]["stages"]["ingest"] for s in (STAMP, OTHER)]
        await settle(lambda: all(st["state"] == "failed" for st in stages))
        assert "unplugged" in stages[0]["message"] and "by itself" in stages[1]["message"]
        monkeypatch.setattr(ingest, "copy_checked", real)
        away.rename(card)
        volumes.volumes = [volume("/dev/sda1")]
        await footage.scan()
        await settle(lambda: all(st["state"] == "done" for st in stages))
        assert (media / f"footage_{STAMP}" / "C0002.MP4").is_file() and (media / f"footage_{OTHER}" / "C0003.MP4").is_file()
        assert not any(queue.jobs[s]["facts"].get("cut_off") for s in (STAMP, OTHER))

    async def test_a_camera_pulled_out_while_it_is_looked_through_is_carried_on_with(self, rig, monkeypatch):
        """Gone after it was listed and before the first clip: its files can't be looked at, and that isn't a failure for Retry."""
        footage, queue, volumes, media, card = rig
        footage.configure({"auto": False, "edit": False})
        await footage.scan()
        real = footage.wanted
        monkeypatch.setattr(footage, "wanted", lambda stamp, of: [(card / "gone" / "C0002.MP4", "")])
        monkeypatch.setattr(footage, "_still_there", lambda of: False)
        queue.ask(STAMP, "ingest")
        stage = queue.jobs[STAMP]["stages"]["ingest"]
        await settle(lambda: stage["state"] == "failed")
        assert "was unplugged" in stage["message"]
        monkeypatch.undo()
        assert footage.wanted == real
        await footage.scan()
        await settle(lambda: stage["state"] == "done")

    async def test_what_an_earlier_version_left_for_retry_goes_by_itself(self, rig):
        """It marked nothing on them: they are known by what they say."""
        footage, queue, volumes, media, card = rig
        queue.jobs[STAMP]["stages"]["ingest"].update(state="failed", asked=True, message="Plug in the camera (USB, Mass Storage) or its card, then try again")
        await footage.scan()
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")

    @pytest.mark.parametrize("rolled,said", [
        (["A7 III", "A7 IV"], "The A7 III recorded too, and its clips aren't in yet"),
        (["A7 III", "A7 IV", "Action 5"], "The A7 III and the Action 5 recorded too, and their clips aren't in yet"),
        (["Wide", "Close"], "2 cameras recorded, and the clips of 1 of them aren't in yet"),
        (["A7 IV"], ""), (["Wide"], ""), ([], "")])
    async def test_a_camera_whose_clips_are_missing_is_said(self, rig, monkeypatch, rolled, said):
        """It said "all checked" with one camera's clips in and another's card out, and a card is formatted on that (30 Dec 2026)."""
        footage, queue, volumes, media, card = rig
        monkeypatch.setattr(ingest.cameras, "body", lambda path: ("ILCE-7M4", "123"))
        (media / f"session_{STAMP}.json").write_text(json.dumps({"events": [
            {"event": e, "camera": c, "t": SHOT + at} for c in rolled for e, at in (("recording", 0), ("stopped", 200))]}), encoding="utf-8")
        await footage.scan()
        stage = queue.jobs[STAMP]["stages"]["ingest"]
        await settle(lambda: stage["state"] == "done")
        told = next(j for j in queue.state()["jobs"] if j["stamp"] == STAMP)["told"]
        if said:
            assert said in stage["message"] and "all checked" not in stage["message"] and [t.startswith(said) for t in told] == [True]
        else:
            assert stage["message"].endswith("all checked") and told == []

    async def test_a_drive_that_is_not_a_card_is_mounted_to_write_to(self, tmp_path):
        ssd = tmp_path / "ssd"
        ssd.mkdir()
        volumes = FakeVolumes(volume("/dev/sdb1", label="T7"), {**volume("/dev/sdc1"), "refuse": True})
        volumes.where["/dev/sdb1"] = str(ssd)
        footage = Footage(Pipeline(tmp_path / "media"), tmp_path / "media", None, volumes)
        await footage.scan()
        assert volumes.did == [("mount", "/dev/sdb1", "ro"), ("unmount", "/dev/sdb1"), ("mount", "/dev/sdb1", "rw"),
                               ("mount", "/dev/sdc1", "ro")]
        assert footage.cards == {} and "Not authorized" in footage.state()["problem"]
        await footage.scan()
        assert len(volumes.did) == 4                            # neither is tried again

    async def test_copying_waits_while_the_prompter_runs(self, tmp_path):
        media, card = tmp_path / "media", tmp_path / "card"
        make_recording(media, STAMP, SHOT)
        make_card(card, {"C0002": SHOT + 200})
        prompting = [False]
        queue = Pipeline(media, None, lambda: prompting[0])
        queue.poll = 0.01
        queue.sync([{"stamp": STAMP, "name": "Morning"}])
        footage = Footage(queue, media, None, FakeVolumes(volume("/dev/sda1", mount=str(card))))
        await footage.scan()
        prompting[0] = True
        queue.start()
        await asyncio.sleep(0.1)
        assert not (media / f"footage_{STAMP}").exists()
        prompting[0] = False
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        await queue.stop()

    def test_the_drives_are_read_from_lsblk(self):
        # As the Pi's lsblk gives it: a flat list, each partition naming its drive
        tree = {"blockdevices": [
            {"name": "mmcblk0", "path": "/dev/mmcblk0", "pkname": None, "tran": "mmc"},
            {"name": "mmcblk0p2", "path": "/dev/mmcblk0p2", "pkname": "mmcblk0", "fstype": "ext4", "mountpoint": "/"},
            {"name": "sda", "path": "/dev/sda", "pkname": None, "tran": "usb", "model": "DSC"},
            {"name": "sda1", "path": "/dev/sda1", "pkname": "sda", "fstype": "exfat", "label": None,
             "mountpoint": None, "tran": None, "size": 64000000000, "model": None},
            {"name": "sdb", "path": "/dev/sdb", "pkname": None, "tran": "usb", "size": 0}]}

        class Canned(ingest.Volumes):
            async def _run(self, *command):
                return 0, json.dumps(tree)
        found = asyncio.get_event_loop_policy().new_event_loop().run_until_complete(Canned().list())
        assert found == [{"dev": "/dev/sda1", "kind": "exfat", "label": "", "mount": "", "size": 64000000000,
                          "model": "DSC"}]

    def test_the_remote_has_the_footage_settings(self):
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        for needle in ('id="ft-card"', "case 'footage':", "fetch('/footage'", "/footage/eject", "Mass Storage"):
            assert needle in page


class TestTheCopyIsReadBackFromTheDrive:
    async def test_linux_is_told_to_forget_the_copy_before_it_is_read_back(self, tmp_path, monkeypatch):
        """Otherwise the read back is answered from memory and proves nothing about the drive."""
        import autocue.ingest as ingest
        order = []
        real_sync = ingest.os.fsync
        monkeypatch.setattr(ingest.os, "fsync", lambda fd: (order.append("sync"), real_sync(fd))[1])
        monkeypatch.setattr(ingest.os, "POSIX_FADV_DONTNEED", 4, raising=False)
        monkeypatch.setattr(ingest.os, "posix_fadvise",
                            lambda fd, start, length, advice: order.append(("forget", start, length, advice)), raising=False)
        real_read = ingest._read_block
        monkeypatch.setattr(ingest, "_read_block", lambda back, read: (order.append("read"), real_read(back, read))[1])
        source = tmp_path / "C0001.MP4"
        source.write_bytes(b"clip" * 1000)

        async def between(n):
            return None
        await ingest.copy_checked(source, tmp_path / "out" / "C0001.MP4", between)
        assert order[:3] == ["sync", ("forget", 0, 0, 4), "read"]
        assert (tmp_path / "out" / "C0001.MP4").read_bytes() == source.read_bytes()

    async def test_where_it_cannot_be_asked_the_copy_goes_ahead(self, tmp_path, monkeypatch):
        """Windows has no such call, and a drive may refuse it: neither stops a copy."""
        import autocue.ingest as ingest
        source = tmp_path / "C0001.MP4"
        source.write_bytes(b"clip")

        async def between(n):
            return None
        monkeypatch.delattr(ingest.os, "posix_fadvise", raising=False)
        await ingest.copy_checked(source, tmp_path / "a" / "C0001.MP4", between)

        def refused(fd, start, length, advice):
            raise OSError("not on this drive")
        monkeypatch.setattr(ingest.os, "posix_fadvise", refused, raising=False)
        await ingest.copy_checked(source, tmp_path / "b" / "C0001.MP4", between)
        assert (tmp_path / "b" / "C0001.MP4").read_bytes() == b"clip"


class TestThisDevicesOwnCamera:
    """What the camera of the phone or tablet PiPrompter runs on filmed: the app puts it in a folder laid out as a card."""

    @staticmethod
    def _filmed(root: Path, name: str, ended: float) -> Path:
        folder = root / "M4ROOT" / "CLIP"
        folder.mkdir(parents=True, exist_ok=True)
        clip = folder / name
        clip.write_bytes(os.urandom(300_000))
        os.utime(clip, (ended, ended))
        return clip

    @pytest.fixture()
    def own(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GORILLAGEAR_OWN_CLIPS", str(tmp_path / "Camera"))
        monkeypatch.setenv("GORILLAGEAR_DEVICE", "iPad")
        lengths = {}
        monkeypatch.setattr(ingest, "clip_seconds", lambda path: lengths.get(path.name, 100.0))
        return tmp_path / "Camera", lengths

    @staticmethod
    def _footage(folder: Path, **settings):
        jobs = Pipeline(folder / "pipeline.json")
        footage = Footage(jobs, folder, volumes=FakeVolumes(), refresh=lambda: jobs.sync([{"stamp": s} for s in (STAMP, OTHER) if (folder / f"lines_{s}.jsonl").exists()]))
        footage.configure({"loose": False, **settings})
        footage.own_camera = lambda: "cam-7"
        jobs.start()
        return jobs, footage

    async def test_a_clip_goes_to_its_session_and_is_not_kept_twice(self, tmp_path, own):
        """It is filed by when it ran, under the camera's name, with looking for cards and Wi-Fi turned off."""
        where, _lengths = own
        folder = tmp_path / "recordings"
        make_recording(folder, STAMP, SHOT)
        make_recording(folder, OTHER, SHOT + 5 * 3600)
        clip = self._filmed(where, "iPad-1.mov", SHOT + 125)
        content, inode = clip.read_bytes(), clip.stat().st_ino
        jobs, footage = self._footage(folder, card=False, ftp=False)
        try:
            await footage.scan()
            await settle(lambda: jobs.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        finally:
            await jobs.stop()
        there = footage.target(STAMP) / "iPad" / "iPad-1.mov"
        assert there.read_bytes() == content and there.stat().st_ino == inode and there.stat().st_mtime == SHOT + 125
        assert not clip.exists()
        assert not jobs.jobs[OTHER]["facts"].get("footage")
        note = ingest.cameras.notes(footage.target(STAMP))["iPad"]
        assert (note["id"], note["name"], note["multicam"]) == ("own", "iPad", "cam-7")

    @pytest.mark.parametrize("another_drive", [False, True])
    async def test_where_a_file_cannot_have_two_places_it_is_moved_or_copied(self, tmp_path, own, monkeypatch, another_drive):
        """Android refuses links, so it is moved. From another drive the checked copy is made, and the first one goes."""
        def no(*_args):
            raise PermissionError(1, "Operation not permitted")
        monkeypatch.setattr(os, "link", no)
        if another_drive:
            monkeypatch.setattr(os, "rename", no)
        monkeypatch.setenv("GORILLAGEAR_DEVICE", "phone")
        folder = tmp_path / "recordings"
        make_recording(folder, STAMP, SHOT)
        clip = self._filmed(own[0], "phone-1.mp4", SHOT + 125)
        content, inode = clip.read_bytes(), clip.stat().st_ino
        jobs, footage = self._footage(folder)
        try:
            await footage.scan()
            await settle(lambda: jobs.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        finally:
            await jobs.stop()
        there = footage.target(STAMP) / "Phone" / "phone-1.mp4"
        assert there.read_bytes() == content and not clip.exists()
        assert (there.stat().st_ino == inode) is not another_drive

    def test_one_cut_short_is_still_the_sessions(self, tmp_path, own):
        """Leaving the app ends the clip long before the prompter stops: the stop says nothing, the takes do."""
        where, lengths = own
        make_recording(tmp_path, STAMP, SHOT)
        session, lines = tmp_path / f"session_{STAMP}.json", tmp_path / f"lines_{STAMP}.jsonl"
        early = self._filmed(where, "iPad-1.mov", SHOT + 35)
        after = self._filmed(where, "iPad-2.mov", SHOT + 400)
        lengths.update({"iPad-1.mov": 30.0, "iPad-2.mov": 60.0})
        assert ingest.of_this_clock([early], session, lines) and not ingest.of_this_clock([after], session, lines)

    async def test_it_is_never_said_to_have_come_over_wifi(self, tmp_path, own):
        """One of no session waits to be told whose it is, like a clip on a card."""
        folder = tmp_path / "recordings"
        make_recording(folder, STAMP, SHOT)
        self._filmed(own[0], "iPad-1.mov", SHOT + 9000)
        jobs, footage = self._footage(folder)
        try:
            await footage.scan()
        finally:
            await jobs.stop()
        [row] = footage.unmatched
        assert row["camera"] == "iPad" and "wifi" not in row and "undated" not in row
        assert await footage.eject("own") == "That card is not plugged in"

    async def test_without_the_app_there_is_none(self, tmp_path, monkeypatch):
        """On a Pi or a computer nothing is looked for."""
        monkeypatch.delenv("GORILLAGEAR_OWN_CLIPS", raising=False)
        jobs, footage = self._footage(tmp_path)
        try:
            await footage.scan()
        finally:
            await jobs.stop()
        assert footage.own is None and not footage.cards


class TestAWebcamOfThisComputer:
    """What Multicam filmed with webcams: a folder for each, which it notes in the suite's shared folder."""

    @staticmethod
    def _webcams(tmp_path, monkeypatch, *cameras):
        monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "suite"))
        (tmp_path / "suite").mkdir()
        said = {}
        for ident, name in cameras:
            where = tmp_path / "Videos" / name
            where.mkdir(parents=True)
            said[str(where)] = {"id": ident, "name": name, "folder": str(where)}
        (tmp_path / "suite" / "webcams.json").write_text(json.dumps({"cameras": said}), encoding="utf-8")
        monkeypatch.setattr(ingest, "clip_seconds", lambda path: 100.0)

    @staticmethod
    def _film(tmp_path, camera, name, ended):
        film = tmp_path / "Videos" / camera / name
        film.write_bytes(os.urandom(200_000))
        os.utime(film, (ended, ended))
        return film

    async def _filed(self, folder, **settings):
        jobs, footage = TestThisDevicesOwnCamera._footage(folder, **settings)
        try:
            await footage.scan()
            await settle(lambda: jobs.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        finally:
            await jobs.stop()
        return jobs, footage

    async def test_two_of_them_go_to_the_session_each_under_its_name(self, tmp_path, monkeypatch):
        """Both cameras' films of the session are filed by when they ran, with looking for cards and Wi-Fi turned off."""
        self._webcams(tmp_path, monkeypatch, ("cam-1", "Desk"), ("cam-2", "Overhead"))
        folder = tmp_path / "recordings"
        make_recording(folder, STAMP, SHOT)
        make_recording(folder, OTHER, SHOT + 5 * 3600)
        films = [self._film(tmp_path, "Desk", "a.mov", SHOT + 125), self._film(tmp_path, "Overhead", "a.mov", SHOT + 126)]
        contents = [film.read_bytes() for film in films]
        jobs, footage = await self._filed(folder, card=False, ftp=False)
        notes = ingest.cameras.notes(footage.target(STAMP))
        for name, ident, film, content in zip(("Desk", "Overhead"), ("cam-1", "cam-2"), films, contents, strict=True):
            assert (footage.target(STAMP) / name / "a.mov").read_bytes() == content and not film.exists()
            assert (notes[name]["id"], notes[name]["multicam"]) == (f"webcam:{ident}", ident)
        assert not jobs.jobs[OTHER]["facts"].get("footage")

    async def test_films_of_no_session_and_unfinished_ones_stay_where_they_are(self, tmp_path, monkeypatch):
        """A film made without the prompter is the person's own, and one still being written isn't touched."""
        self._webcams(tmp_path, monkeypatch, ("cam-1", "Desk"))
        folder = tmp_path / "recordings"
        make_recording(folder, STAMP, SHOT)
        self._film(tmp_path, "Desk", "a.mov", SHOT + 125)
        other, going = self._film(tmp_path, "Desk", "b.mov", SHOT + 9000), self._film(tmp_path, "Desk", "c.mov.part", SHOT + 125)
        _jobs, footage = await self._filed(folder)
        assert other.exists() and going.exists()
        assert [p.name for p in (footage.target(STAMP) / "Desk").iterdir() if p.suffix != ".json"] == ["a.mov"]
        await footage.scan()
        [row] = footage.unmatched
        assert (row["name"], row["camera"]) == ("b.mov", "Desk") and "wifi" not in row

    async def test_what_multicam_is_bringing_is_on_the_list(self, tmp_path, monkeypatch):
        """Its note in the shared folder becomes rows, though nothing else here takes clips in."""
        self._webcams(tmp_path, monkeypatch)
        clip = {"camera": "Webcam", "machine": "Pi", "name": "a.mkv", "size": 1000, "got": 500, "speed": 100, "state": "coming"}
        (tmp_path / "suite" / "clips-coming.json").write_text(json.dumps({"at": time.time(), "clips": [clip]}), encoding="utf-8")
        jobs, footage = TestThisDevicesOwnCamera._footage(tmp_path, card=False, ftp=False)
        await jobs.stop()
        assert [(r["name"], r["state"]) for r in footage.coming()["rows"]] == [("a.mkv", "arriving")]

    @pytest.mark.parametrize("said", ["", "[]", '{"cameras": 3}', '{"cameras": {"a": 1, "b": {"name": "x"}, "c": {"folder": "/nowhere"}}}'])
    async def test_a_note_that_says_nothing_useful_is_no_matter(self, tmp_path, monkeypatch, said):
        """A damaged note, or a folder that has gone, leaves everything else working."""
        self._webcams(tmp_path, monkeypatch)
        (tmp_path / "suite" / "webcams.json").write_text(said, encoding="utf-8")
        jobs, footage = TestThisDevicesOwnCamera._footage(tmp_path)
        try:
            await footage.scan()
        finally:
            await jobs.stop()
        assert not footage.cards


class TestALookIsLight:
    """
    With 80 recordings and a card in, each look for new clips held the prompter up for longer than the microphone's sound is
    kept, every three seconds (29 Dec 2026: "transcription fell behind" 99 times in five minutes, on the Pi).
    """

    @pytest.fixture
    async def many(self, tmp_path):
        """Thirty recordings, and a card with four clips that are none of theirs."""
        media, card = tmp_path / "media", tmp_path / "card"
        stamps = [f"2026-11-{n:02}_10-00-00" for n in range(1, 31)]
        for n, stamp in enumerate(stamps):
            make_recording(media, stamp, SHOT + n * 86400)
            events = [{"t": SHOT + n * 86400 + at, "camera": "A", "event": what} for at, what in ((0, "recording"), (90, "stopped"))]
            (media / f"session_{stamp}.json").write_text(json.dumps({"name": stamp, "events": events}))
        make_card(card, {f"C{n:04}": SHOT + n * 86400 + 6 * 3600 + 700 for n in range(4)})
        queue = Pipeline(media)
        queue.sync([{"stamp": stamp, "name": stamp} for stamp in stamps])
        volumes = FakeVolumes(volume("/dev/sda1"))
        volumes.where["/dev/sda1"] = str(card)

        async def changed():
            pass
        return Footage(queue, media, changed, volumes), media, stamps

    async def test_a_second_look_reads_no_recording_again(self, many, monkeypatch):
        """Nothing has changed since the first, so no recording's files are opened."""
        footage, _media, _stamps = many
        await footage.scan()
        opened, real = [], Path.read_text

        def read_text(self, *args, **kwargs):
            opened.append(self.name)
            return real(self, *args, **kwargs)
        monkeypatch.setattr(Path, "read_text", read_text)
        await footage.scan()
        assert [n for n in opened if n.startswith(("session_", "lines_"))] == []

    async def test_a_cards_clock_is_worked_out_once_in_a_look(self, many, monkeypatch):
        """Not once for each recording: by all of them it is the same. The next look works it out again."""
        footage, _media, stamps = many
        await footage.scan()
        asked, real = [], footage._offset

        def offset(clips, sessions, sure=False):
            if len(sessions) == len(stamps):
                asked.append(sure)
            return real(clips, sessions, sure)
        monkeypatch.setattr(footage, "_offset", offset)
        footage.queue("/dev/sda1")
        assert asked == [True, False]
        footage.queue("/dev/sda1")
        assert asked == [True, False] * 2

    def test_a_recording_that_changed_is_read_again(self, tmp_path):
        """A take added, the file gone: each is seen at the next look."""
        make_recording(tmp_path, STAMP, SHOT)
        lines = tmp_path / f"lines_{STAMP}.jsonl"
        first = ingest.window(lines)
        with lines.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"id": 9, "at": SHOT + 900}) + "\n")
        assert ingest.window(lines) == (first[0], SHOT + 960)
        lines.unlink()
        assert ingest.window(lines) is None

    def test_what_is_given_is_the_callers_own(self, tmp_path):
        """Adding to the list given changes nothing for the next to ask."""
        session = tmp_path / "session.json"
        session.write_text(json.dumps({"events": [{"t": 1.0, "camera": "A", "event": "recording"}, {"t": 9.0, "camera": "A", "event": "stopped"}]}))
        ingest.rolls(session).append((0.0, 0.0))
        assert ingest.rolls(session) == [(1.0, 9.0)]
