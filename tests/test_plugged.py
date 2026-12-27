"""
Cards plugged into a Windows PC or a Mac: "Pi or laptop can do the copying" (25 Dec 2026). The drives are found and ejected
as the computer has them, clips that match no session can be asked for however old they are, and a card is never changed.
"""

import asyncio
import hashlib
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from autocue import ingest, plugged
from autocue.ingest import Footage
from autocue.pipeline import Pipeline
from tests.test_ingest import SHOT, STAMP, FakeVolumes, make_card, make_recording, volume

DAY = 86400


def everything(card: Path) -> dict:
    """All there is on a card: every file's content and time."""
    return {str(p.relative_to(card)): (hashlib.md5(p.read_bytes()).hexdigest(), p.stat().st_mtime) for p in card.rglob("*") if p.is_file()}


async def until(true, seconds=20.0):
    for _ in range(int(seconds / 0.05)):
        if true():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("it never came")


class Rig:
    def __init__(self, tmp_path, clips, volumes=None, card=None):
        self.media, self.card = tmp_path / "media", card or tmp_path / "card"
        make_recording(self.media, STAMP, SHOT)
        if clips:
            make_card(self.card, clips)
        self.queue = Pipeline(self.media)
        self.queue.poll = 0.01
        if volumes is None:
            volumes = FakeVolumes(volume("E:1234ABCD", mount=str(self.card), label="CARD"))
        self.footage = Footage(self.queue, self.media, None, volumes, refresh=self.refresh)
        self.refresh()

    def refresh(self):
        self.queue.sync([{"stamp": p.stem[6:], "name": p.stem} for p in sorted(self.media.glob("lines_*.jsonl"))])


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    """On a computer: a session, and a card with a clip of it and two earlier days of filming without the prompter."""
    monkeypatch.setattr(ingest, "on_computer", lambda: True)
    made = Rig(tmp_path, {"C0001": SHOT - 5 * DAY, "C0002": SHOT - 5 * DAY + 600, "C0003": SHOT - 3 * DAY, "C0004": SHOT + 200})
    made.queue.start()
    yield made
    await made.queue.stop()


class TestClipsThatMatchNoSession:
    async def test_each_time_of_filming_is_offered_however_old(self, rig):
        await rig.footage.scan()
        older = rig.footage.state()["older"]
        assert [o["clips"] for o in older] == [1, 2] and older[0]["ended"] > older[1]["ended"]
        assert "2 clips" in older[1]["about"] and "CARD" in older[1]["about"]

    async def test_one_asked_for_is_a_shoot_of_its_own_with_its_times_kept_and_the_card_as_it_was(self, rig):
        before = everything(rig.card)
        await rig.footage.scan()
        key = rig.footage.older[1]["key"]
        assert rig.footage.bring(key) == ""
        made = next(s for s in rig.queue.jobs if s != STAMP)
        await until(lambda: rig.queue.jobs[made]["stages"]["ingest"]["state"] == "done")
        came = {p.name: p.stat().st_mtime for p in rig.footage.target(made).rglob("*.MP4")}
        assert {"C0001.MP4", "C0002.MP4"} <= set(came) and "C0003.MP4" not in came
        assert abs(came["C0001.MP4"] - (SHOT - 5 * DAY)) < 2
        assert everything(rig.card) == before
        await rig.footage.scan()
        assert [o["clips"] for o in rig.footage.older] == [1]         # it is in now: not offered again
        assert rig.footage.bring(key) == "Those clips are not there any more"

    async def test_too_little_room_is_said_before_anything_is_made(self, rig, monkeypatch):
        await rig.footage.scan()
        monkeypatch.setattr(ingest.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1000))
        assert rig.footage.bring(rig.footage.older[0]["key"]).startswith("Not enough room")
        assert list(rig.queue.jobs) == [STAMP]

    async def test_a_computer_copies_them_only_when_asked_and_a_pi_by_itself(self, tmp_path, monkeypatch):
        """Any camera's card may be put in somebody's own computer, for anything."""
        monkeypatch.setattr(ingest, "LOOSE_WAIT", 0.0)
        now = time.time()
        for computer in (True, False):
            monkeypatch.setattr(ingest, "on_computer", lambda is_one=computer: is_one)
            made = Rig(tmp_path / str(computer), {"C0009": now - 3600})
            made.footage.configure({})
            await made.footage.scan()
            await made.footage.scan()
            assert (len(made.queue.jobs) == 1) is computer
            assert len(made.footage.older) == (1 if computer else 0)

    async def test_with_no_card_there_is_nothing_to_offer(self, rig):
        rig.footage.volumes.volumes = []
        await rig.footage.scan()
        assert rig.footage.older == []


class TestWhatIsSaidOfThem:
    async def test_what_is_settled_brings_up_nothing_from_before_it(self, rig):
        """The card's newest clip is of a session: the days before are offered, not asked about one after another."""
        await rig.footage.scan()
        await until(lambda: rig.queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        await rig.footage.scan()
        assert rig.footage.unmatched == [] and [o["clips"] for o in rig.footage.older] == [1, 2]

    async def test_never_all_copied_while_some_are_not(self, rig):
        """Somebody may empty the card because of that line."""
        await rig.footage.scan()
        await until(lambda: rig.queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        await rig.footage.scan()
        assert rig.footage.coming()["line"] == "Your sessions are copied. 3 clips on the card are in no session"
        for _ in range(2):
            there = set(rig.queue.jobs)
            assert rig.footage.bring(rig.footage.older[0]["key"]) == ""
            made = next(iter(set(rig.queue.jobs) - there))
            await until(lambda made=made: rig.queue.jobs[made]["stages"]["ingest"]["state"] == "done")
            await rig.footage.scan()
        assert rig.footage.coming()["line"] == "All copied, safe to take the card out"


class TestOnAMac:
    SAID = {"USB CARD": {"DeviceNode": "/dev/disk4s1", "BusProtocol": "USB", "Internal": False, "VolumeName": "USB CARD", "FilesystemType": "exfat",
                         "TotalSize": 64, "MediaName": "Reader", "VolumeUUID": "A"},
            "SLOT": {"DeviceNode": "/dev/disk5s1", "BusProtocol": "Secure Digital", "Internal": True, "RemovableMedia": True, "VolumeName": "SLOT"},
            "INSTALLER": {"DeviceNode": "/dev/disk6s1", "BusProtocol": "Disk Image", "Internal": False, "VolumeName": "INSTALLER"},
            "SECOND SSD": {"DeviceNode": "/dev/disk7s1", "BusProtocol": "PCI-Express", "Internal": True, "RemovableMedia": False}}

    async def test_only_what_was_plugged_in_is_listed_and_each_asked_about_once(self, tmp_path, monkeypatch):
        for name in self.SAID:
            (tmp_path / name).mkdir()
        asked = []

        def run(command, **_kw):
            asked.append(command)
            return SimpleNamespace(returncode=0, stdout=plistlib.dumps(self.SAID[Path(command[-1]).name]))
        monkeypatch.setattr(plugged.MacVolumes, "ROOT", tmp_path)
        monkeypatch.setattr(plugged.os.path, "ismount", lambda _p: True)
        monkeypatch.setattr(plugged.subprocess, "run", run)
        mac = plugged.MacVolumes()
        for _ in range(2):
            assert [v["label"] for v in await mac.list()] == ["SLOT", "USB CARD"]
        assert len(asked) == 4 and all(c[:3] == ["diskutil", "info", "-plist"] for c in asked)
        assert await mac.mount("/dev/disk4s1", True) == str(tmp_path / "USB CARD")

    async def test_why_it_was_not_ejected_is_said(self, monkeypatch):
        monkeypatch.setattr(plugged.subprocess, "run", lambda *_a, **_k: SimpleNamespace(returncode=1, stdout="", stderr="busy: in use by Finder\n"))
        mac = plugged.MacVolumes()
        mac.mounts = {"/dev/disk4s1": "/Volumes/CARD"}
        with pytest.raises(OSError, match="in use by Finder"):
            await mac.unmount("/dev/disk4s1")


@pytest.fixture
def real_drive(tmp_path, monkeypatch):
    """A real drive made in a file, on the build machines: its folder. Taken for one plugged in, which it can't be."""
    if not os.environ.get("CI"):
        pytest.skip("makes a drive: on the build machines only")
    file = tmp_path / ("card.vhd" if sys.platform == "win32" else "card.dmg")
    if sys.platform == "win32":
        script = tmp_path / "make.txt"
        script.write_text(f'create vdisk file="{file}" maximum=256 type=fixed\nselect vdisk file="{file}"\nattach vdisk\ncreate partition primary\n'
                          "format fs=exfat label=AUTOCARD quick\nassign letter=X\n")
        subprocess.run(["diskpart", "/s", str(script)], check=True, capture_output=True)
        monkeypatch.setattr(plugged, "WINDOWS_BUSES", {*range(1, 20)})
        yield Path("X:\\")
        script.write_text(f'select vdisk file="{file}"\ndetach vdisk\n')
        subprocess.run(["diskpart", "/s", str(script)], capture_output=True)
    elif sys.platform == "darwin":
        subprocess.run(["hdiutil", "create", "-size", "64m", "-fs", "ExFAT", "-volname", "AUTOCARD", str(file)], check=True, capture_output=True)
        subprocess.run(["hdiutil", "attach", str(file)], check=True, capture_output=True)
        monkeypatch.setattr(plugged, "NOT_PLUGGED_IN", set())
        yield Path("/Volumes/AUTOCARD")
        subprocess.run(["hdiutil", "detach", "/Volumes/AUTOCARD", "-force"], capture_output=True)
    else:
        pytest.skip("for Windows and Mac")


class TestARealDrive:
    async def test_found_copied_from_left_as_it_was_and_ejected(self, real_drive, tmp_path, monkeypatch):
        """Everything but the plug: a card's worth of clips on an exFAT drive the computer itself has opened."""
        make_card(real_drive, {"C0001": SHOT - 5 * DAY, "C0002": SHOT + 200})
        before = {k: v for k, v in everything(real_drive).items() if not k.startswith(".fseventsd/")}
        rig = Rig(tmp_path, {}, plugged.volumes(), real_drive)
        rig.queue.start()
        try:
            await rig.footage.scan()
            card = next(c for c in rig.footage.cards.values() if c["name"] == "AUTOCARD")
            await until(lambda: rig.queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
            assert (rig.footage.target(STAMP) / "C0002.MP4").is_file() or list(rig.footage.target(STAMP).rglob("C0002.MP4"))
            await rig.footage.scan()
            assert rig.footage.bring(rig.footage.older[0]["key"]) == ""
            made = next(s for s in rig.queue.jobs if s != STAMP)
            await until(lambda: rig.queue.jobs[made]["stages"]["ingest"]["state"] == "done")
            # macOS keeps a log of its own on any drive it has open, and may start it at any moment. Everything else is as it was
            assert {k: v for k, v in everything(real_drive).items() if not k.startswith(".fseventsd/")} == before
            assert await rig.footage.eject(card["dev"]) == ""
            assert card["dev"] not in rig.footage.cards
            if sys.platform == "darwin":
                assert not real_drive.exists()
        finally:
            await rig.queue.stop()

    async def test_the_computers_own_drives_are_not_listed(self):
        if sys.platform not in ("win32", "darwin"):
            pytest.skip("for Windows and Mac")
        for v in await plugged.volumes().list():
            assert v["mount"].upper() not in ("C:\\", "/")
