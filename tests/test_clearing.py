"""
Clearing sessions off the prompter once Google Drive has every file of them (clearing.py), and backing a project up.
The shoots and the Drive are made up: what matters is that nothing goes unless it is really there, that the Drive never
loses anything, and that a cleared session's card brings nothing back.
"""

import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from autocue import clearing, shootfolder, storage
from autocue.clearing import Clearing, holds
from autocue.deliver import Delivery
from autocue.ingest import Footage
from autocue.pipeline import CLEARED, Pipeline
from autocue.shootfolder import Shoots
from autocue.wavs import pad_wav, wav_header

from .test_after_filming import OTHER, SHOT, STAMP, evening, put, recorded
from .test_conform import session  # noqa: F401
from .test_deliver import signed_in
from .test_ingest import FakeVolumes, make_card, settle, volume
from .test_remote_tabs import browser, look

# A stand-in for rclone and the Drive behind it: a folder, whose own folders are known by their paths in hex
DRIVE = r'''
import fnmatch, hashlib, json, shutil, sys
from pathlib import Path
here, args = Path(__file__).parent, sys.argv[1:]
with open(here / "calls.jsonl", "a") as f:
    f.write(json.dumps(args) + "\n")
if (here / "fail").exists():
    print("quota exceeded", file=sys.stderr)
    sys.exit(3)
drive = here / "drive"
top = drive / bytes.fromhex(args[args.index("--drive-root-folder-id") + 1]).decode() if "--drive-root-folder-id" in args else drive
if "lsjson" in args:
    at = top / args[-1].split(":", 1)[1]
    if not at.is_dir():
        print("directory not found", file=sys.stderr)
        sys.exit(3)
    if "--dirs-only" in args:
        print(json.dumps([{"Name": p.name, "ID": p.relative_to(drive).as_posix().encode().hex(), "IsDir": True} for p in at.iterdir() if p.is_dir()]))
    else:
        print(json.dumps([{"Path": p.relative_to(at).as_posix(), "Name": p.name, "Size": p.stat().st_size,
                           "Hashes": {"md5": hashlib.md5(p.read_bytes()).hexdigest()}} for p in at.rglob("*") if p.is_file()]))
    sys.exit(0)
at = args.index("copy")
source, target = Path(args[at + 1]), top / args[at + 2].split(":", 1)[1]
skip = [args[i + 1] for i, a in enumerate(args) if a == "--exclude"]
only = [args[i + 1].replace("\\", "") for i, a in enumerate(args) if a == "--include"]
for path in sorted(source.rglob("*")):
    rel = path.relative_to(source).as_posix()
    if path.is_dir() or any(fnmatch.fnmatch("/" + rel if s[0] == "/" else rel, s) or (s.endswith("/**") and ("/" + rel).startswith(s[:-2].replace("\\", ""))) for s in skip):
        continue
    if only and "/" + rel not in only:
        continue
    (target / rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, target / rel)
'''


def a_drive(tmp: Path) -> Path:
    tool = tmp / "tool"
    tool.mkdir()
    (tool / "rclone.py").write_text(DRIVE, encoding="utf-8")
    (tool / "drive").mkdir()
    return tool


def files_in(folder: Path) -> dict[str, bytes]:
    """Every file, but for the lists the queue goes on writing by itself."""
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file() and not p.name.startswith(("jobs.json", "sums.json", ".jobs"))}


def a_run(path: Path, seed: int = 1, n: int = 48_000) -> Path:
    """A run as the prompter keeps it: 32-bit float, at 48 kHz."""
    sound = np.random.default_rng(seed).normal(0, 0.1, n).astype("<f4").tobytes()
    return put(path, wav_header(48_000, n) + sound)


def in_the_drive(tool: Path, part: str) -> Path:
    """The one file in the Drive whose path has this in it."""
    found = [p for p in (tool / "drive").rglob("*") if p.is_file() and part in p.as_posix()]
    assert len(found) == 1, (part, found)
    return found[0]


class Rig:
    """A prompter's folder with one shoot in it, edited and sent."""

    def __init__(self, tmp: Path) -> None:
        self.media, self.tool = tmp / "media", a_drive(tmp)
        recorded(self.media)
        audio = self.media / f"audio_{STAMP}"
        self.run = a_run(audio / "run_01.wav")
        put(audio / "take_0001.wav", b"RIFF a short piece")
        put(audio / "run_01.json", b"{}")
        self.root = shootfolder.make(self.media, STAMP)
        put(self.root / "Footage" / "Wide" / "C0001.MP4", os.urandom(300_000))
        put(self.root / "Footage" / "Wide" / "C0001M01.XML", b"<xml/>")
        put(self.root / "Footage" / "Wide" / "Proxy" / "C0001S03.MP4", os.urandom(9000))
        put(self.root / "Footage" / "cameras.json", b'{"Wide": {"id": "w", "name": "Wide"}}')
        put(self.root / "XML" / "Show - Premiere.xml", b"<xmeml/>")
        put(self.root / "Premiere" / "Show.prproj", b"an editor's work")
        (self.root / "Audio").mkdir(exist_ok=True)
        pad_wav(self.run, self.root / "Audio" / "Show - Sound 1 Original.wav", 0.013)
        self.queue = Pipeline(self.media)
        self.queue.poll = 0.01
        self.queue.sync([{"stamp": STAMP, "name": "Show"}])
        self.job = self.queue.jobs[STAMP]
        self.job["facts"].update(session=str(self.root), shoot=str(self.root))
        for name in ("ingest", "conform"):
            self.job["stages"][name]["state"] = "done"
        self.shoots = Shoots(self.queue.jobs, self.media)
        self.delivery = Delivery(self.queue, self.shoots.clips, None, tmp / "rclone.conf", tmp / "client.json", [sys.executable, str(self.tool / "rclone.py")])
        self.net = True

        async def online():
            return self.net
        self.delivery.online = online
        self.delivery.configure({"destination": "drive"})
        signed_in(self.delivery)
        self.why = ""
        self.clearing = Clearing(self.queue, self.shoots, self.delivery, self.media, lambda stamp: self.why)

    async def sent(self) -> "Rig":
        self.job["stages"]["deliver"]["message"] = await self.delivery.work(self.job, self.queue)
        self.job["stages"]["deliver"].update(state="done", asked=False)
        self.queue.save()
        return self

    async def check(self) -> clearing.Look:
        self.clearing.ask("check", [STAMP])
        await self.clearing.settled()
        return self.clearing.looks[STAMP]


@pytest.fixture
async def rig(tmp_path):
    return await Rig(tmp_path).sent()


class TestWhatIsSafe:
    async def test_everything_there_is_safe_and_goes_with_the_small_files_kept(self, rig):
        """The big files go. The session, its reads, the edit's small files and an editor's project stay, and the Drive is untouched."""
        drive, small = files_in(rig.tool / "drive"), {k: v for k, v in files_in(rig.media).items() if k.endswith((".json", ".jsonl", ".xml", ".prproj")) or "take_" in k}
        big = rig.clearing.bytes_of(STAMP)
        look = await rig.check()
        assert (look.state, look.why) == ("safe", "")
        assert files_in(rig.tool / "drive") == drive and rig.run.is_file()            # a check only looks
        freed, why = await rig.clearing.clear(STAMP)
        assert why == "" and freed == big > 300_000
        left = files_in(rig.media)
        assert not [k for k in left if k.lower().endswith((".mp4", ".wav")) and "take_" not in k]
        assert {k: left.get(k) for k in small} == small
        assert files_in(rig.tool / "drive") == drive
        note = json.loads(next(rig.media.rglob("cleared.json")).read_text())
        assert {f["file"] for f in note["files"]} >= {"Footage/Wide/C0001.MP4", "Original sound/run_01.wav"} and note["in"] == rig.job["link"]

    async def test_the_drive_is_never_asked_to_delete_or_to_match_what_is_here(self, rig):
        """Sending, checking and clearing only ever list and copy."""
        await rig.check()
        await rig.clearing.clear(STAMP)
        calls = [json.loads(line) for line in (rig.tool / "calls.jsonl").read_text().splitlines()]
        assert calls and all(c[2] in ("copy", "lsjson") and not any("delete" in a for a in c) for c in calls)

    @pytest.mark.parametrize("part", ["C0001.MP4", "C0001M01.XML", "Proxy/C0001S03.MP4", "Sound 1 Original.wav"])
    async def test_one_file_gone_from_the_drive_and_nothing_goes(self, rig, part):
        """Whatever the "uploaded" mark says: the file missing is named, and every file here stays."""
        in_the_drive(rig.tool, part).unlink()
        before = files_in(rig.media / "sessions")
        look = await rig.check()
        assert look.state == "not" and look.sendable and Path(part).name in look.why and "not on Google Drive" in look.why
        assert await rig.clearing.clear(STAMP) == (0, "It has not been checked")
        assert files_in(rig.media / "sessions") == before and rig.run.is_file()

    async def test_the_same_name_and_size_with_other_contents_is_not_it(self, rig):
        """A file damaged on its way has its name and its size: only the sum tells."""
        there = in_the_drive(rig.tool, "C0001.MP4")
        was = there.read_bytes()        # random: one in 256 begins with any byte we might put there
        there.write_bytes(bytes([was[0] ^ 1]) + was[1:])
        assert (await rig.check()).missing == ["Footage/Wide/C0001.MP4"]

    async def test_gone_from_the_drive_between_the_check_and_the_press(self, rig):
        """The Drive is asked again at the press, however lately it was checked."""
        assert (await rig.check()).state == "safe"
        in_the_drive(rig.tool, "C0001.MP4").unlink()
        assert await rig.clearing.clear(STAMP) == (0, "It is not all on Google Drive any more")
        assert (rig.root / "Footage" / "Wide" / "C0001.MP4").is_file() and "cleared" not in rig.job["facts"]

    async def test_a_file_that_came_or_changed_after_the_check_stops_it(self, rig):
        """What goes is exactly what was checked."""
        await rig.check()
        put(rig.root / "Footage" / "Wide" / "C0002.MP4", b"new")
        assert (await rig.clearing.clear(STAMP))[1].startswith("Its files have changed")
        (rig.root / "Footage" / "Wide" / "C0002.MP4").unlink()
        await rig.check()
        put(rig.root / "Footage" / "Wide" / "C0001.MP4", b"another clip")
        await rig.clearing.clear(STAMP)
        assert (rig.root / "Footage" / "Wide" / "C0001.MP4").read_bytes() == b"another clip"

    async def test_with_no_internet_or_no_answer_nothing_is_safe(self, rig):
        """What can't be checked is not safe."""
        rig.net = False
        assert "No internet" in (await rig.check()).why
        rig.net = True
        (rig.tool / "fail").touch()
        look = await rig.check()
        assert look.state == "not" and look.why == "Google Drive couldn't say what it has"
        (rig.tool / "fail").unlink()
        assert (await rig.check()).state == "safe"
        rig.net = False
        assert "No internet" in (await rig.clearing.clear(STAMP))[1] and rig.run.is_file()

    async def test_work_under_way_a_clip_unread_and_half_a_clip_are_not_safe(self, rig):
        """Each is said in words."""
        rig.job["stages"]["conform"].update(state="waiting", asked=True)
        assert (await rig.check()).why == "Still being worked on"
        rig.job["stages"]["conform"].update(state="done", asked=False)
        rig.job["facts"]["unread"] = {"C0009.MP4 5": "C0009.MP4"}
        assert "C0009.MP4 could not be read from the card" in (await rig.check()).why
        del rig.job["facts"]["unread"]
        rig.why = "Clips are still arriving over Wi-Fi"
        assert (await rig.check()).why == rig.why
        rig.why = ""
        half = put(rig.root / "Footage" / "Wide" / "C0003.MP4.part", b"half")
        assert (await rig.check()).why == "C0003.MP4 is only partly copied"
        half.unlink()
        rig.job["stages"]["deliver"].update(state="waiting", message="Its clips have changed since it was sent")
        assert (await rig.check()).why == "Its clips have changed since it was sent"

    async def test_no_clearing_while_the_prompter_runs(self, rig):
        """Start pressed between the check and the press: nothing goes."""
        await rig.check()
        rig.queue.busy = lambda: True
        assert await rig.clearing.clear(STAMP) == (0, "The prompter is running")
        assert rig.run.is_file()

    async def test_if_it_cannot_be_noted_nothing_goes(self, rig, monkeypatch):
        """The note that it was cleared is on the disk before the first file goes."""
        await rig.check()
        monkeypatch.setattr(rig.queue, "save", lambda sure=False: False)
        assert "nothing was cleared" in (await rig.clearing.clear(STAMP))[1]
        assert rig.run.is_file() and "cleared" not in rig.job["facts"]

    async def test_cut_off_half_way_it_can_be_finished(self, rig, monkeypatch):
        """The power goes after the first file: it is still known as cleared, and the rest can go."""
        await rig.check()
        real, went = Path.unlink, []

        def unlink(path, missing_ok=False):
            if path.suffix.lower() in (".mp4", ".wav") and went:
                raise OSError(5, "gone")
            went.append(path)
            real(path, missing_ok=missing_ok)
        monkeypatch.setattr(Path, "unlink", unlink)
        assert "could not be cleared" in (await rig.clearing.clear(STAMP))[1]
        monkeypatch.undo()
        again = Pipeline(rig.media)
        assert again.jobs[STAMP]["facts"]["cleared"]["prints"]
        assert (await rig.check()).state == "safe"
        assert (await rig.clearing.clear(STAMP))[1] == "" and rig.clearing.bytes_of(STAMP) == 0

    async def test_a_file_is_read_once(self, rig, monkeypatch):
        """A second look at a session reads nothing again, after a restart too."""
        await rig.check()
        monkeypatch.setattr(clearing.hashlib, "md5", lambda *_a: pytest.fail("read again"))
        rig.clearing = Clearing(rig.queue, rig.shoots, rig.delivery, rig.media)
        assert (await rig.check()).state == "safe"


class TestTheSoundAsRecorded:
    async def test_a_run_whose_copy_only_begins_with_silence_is_there(self, tmp_path):
        """The copy holds every byte of it. With one sample different, or another run's, it does not."""
        run, copy = a_run(tmp_path / "run.wav"), tmp_path / "copy.wav"
        pad_wav(run, copy, 0.03)
        assert holds(copy, run) and holds(run, run) and not holds(run, copy)
        whole = bytearray(copy.read_bytes())
        whole[-3] ^= 1
        copy.write_bytes(whole)
        assert not holds(copy, run) and not holds(a_run(tmp_path / "other.wav", 2), run)
        pad_wav(run, copy, 3.0)
        assert not holds(copy, run)
        assert not holds(put(tmp_path / "not.wav", b"no"), run)

    async def test_a_run_nothing_was_made_of_is_missed_and_can_be_sent(self, rig):
        """Not in the edit, so never sent: it is said, and one press sends it, after which it is safe."""
        a_run(rig.media / f"audio_{STAMP}" / "run_02.wav", 7)
        look = await rig.check()
        assert look.why == "run_02.wav is not on Google Drive" and look.sendable
        before = files_in(rig.tool / "drive")
        rig.clearing.ask("send", [STAMP])
        await rig.clearing.settled()
        assert rig.clearing.looks[STAMP].state == "safe"
        new = files_in(rig.tool / "drive")
        assert {k.rsplit("/", 2)[-2] + "/" + k.rsplit("/", 1)[-1] for k in new.keys() - before.keys()} == {"Original sound/run_02.wav"}


class TestAfterwards:
    @pytest.fixture
    async def with_card(self, tmp_path):
        """A shoot whose clips came off a card that is still plugged in, sent and cleared."""
        async for rig in self.a_card(tmp_path):
            yield rig

    async def a_card(self, tmp_path, by_hand=False):
        rig = Rig(tmp_path)
        shutil.rmtree(rig.root / "Footage")
        rig.job["stages"]["ingest"]["state"] = "waiting"
        card = tmp_path / "card"
        make_card(card, {"C0001": SHOT + 60})
        rig.footage = Footage(rig.queue, rig.media, volumes=FakeVolumes(volume("/dev/sda1", str(card))), home=rig.shoots.clips)
        rig.footage.configure({"auto": True, "edit": False, "card": True})
        rig.queue.start()
        await rig.footage.scan()
        await settle(lambda: rig.queue.jobs[STAMP]["stages"]["ingest"]["state"] in ("done", "failed"), 20)
        assert rig.job["facts"]["footage"]
        await rig.sent()
        if by_hand:
            for path in [p for p in (rig.root / "Footage").rglob("*") if p.is_file() and p.name != "cameras.json"]:
                path.unlink()
        assert (await rig.check()).state == "safe", rig.clearing.looks
        assert (await rig.clearing.clear(STAMP))[1] == ""
        yield rig
        await rig.queue.stop()

    async def test_its_card_put_in_again_brings_nothing_back(self, with_card):
        """Not copied, not asked for, not taken for clips of no session, and the card is safe to pull."""
        rig = with_card
        rig.queue.sync([{"stamp": STAMP, "name": "Show"}, {"stamp": OTHER, "name": "Later"}])
        for fresh in (rig.footage, Footage(rig.queue, rig.media, volumes=rig.footage.volumes, home=rig.shoots.clips)):
            fresh.configure({"auto": True, "edit": True, "card": True})
            for _ in range(3):
                await fresh.scan()
                await asyncio.sleep(0.03)
            assert not rig.queue.at_work(STAMP) and not list((rig.root / "Footage").rglob("*.MP4"))
            its = {f["name"] for f in fresh.unmatched} & {Path(k).name for k in rig.job["facts"]["footage"]}
            assert not its and not [w for w in fresh.waiting if w["stamp"] == STAMP]
            assert [c["state"] for c in fresh.cards.values()] == ["safe"]

    async def test_a_clip_that_never_came_in_is_nobodys_and_is_said(self, with_card):
        """A second card of the shoot, put in afterwards: its clip isn't on Google Drive, so it is not passed over."""
        rig = with_card
        clip = next(Path(c["mount"]) for c in rig.footage.cards.values())
        clip = next(clip.rglob("C*.MP4"))
        late = put(clip.with_name("C0777.MP4"), os.urandom(5000))
        os.utime(late, (SHOT + 60, SHOT + 60))
        await rig.footage.scan()
        assert "C0777.MP4" in {f["name"] for f in rig.footage.unmatched}
        row = next(f for f in rig.footage.unmatched if f["name"] == "C0777.MP4")
        assert rig.footage.pick(row["dev"], row["id"], STAMP) == CLEARED

    async def test_a_clip_removed_by_hand_first_is_not_brought_back(self, tmp_path):
        """Its footage was deleted here after it was sent, then the rest was cleared: only the Drive can say the clip was its."""
        async for rig in self.a_card(tmp_path, by_hand=True):
            assert rig.job["facts"]["cleared"]["prints"] == [] and any(t.startswith("C0001.MP4 ") for t in rig.job["facts"]["cleared"]["there"])
            await rig.footage.scan()
            assert not rig.footage.unmatched and not rig.queue.at_work(STAMP) and not list((rig.root / "Footage").rglob("*.MP4"))
            clip = next(Path(next(iter(rig.footage.cards.values()))["mount"]).rglob("C0001.MP4"))
            put(clip, os.urandom(300_001))                      # another clip of that name, not on the Drive: said, not passed over
            os.utime(clip, (SHOT + 60, SHOT + 60))
            await rig.footage.scan()
            assert "C0001.MP4" in {f["name"] for f in rig.footage.unmatched}

    async def test_no_work_can_be_asked_for_it(self, with_card):
        """An edit made now would be empty, and be sent over the good one."""
        rig, before = with_card, files_in(with_card.tool / "drive")
        for stage in ("clean", "ingest", "conform", "sync", "deliver", "all"):
            assert rig.queue.ask(STAMP, stage) == CLEARED
        for stage in rig.job["stages"].values():
            stage.update(state="waiting", asked=True)
        await asyncio.sleep(0.1)
        assert rig.queue._next() == () and files_in(rig.tool / "drive") == before


class TestTheMark:
    async def test_the_drive_has_the_mark_before_a_file_goes(self, rig, monkeypatch):
        """A power cut must never leave the files gone and nothing to say why."""
        order, sync, unlink, partial = [], os.fsync, Path.unlink, rig.queue.file.with_suffix(".json.part")
        monkeypatch.setattr(os, "fsync", lambda fd: (order.append("the mark" if partial.exists() and os.fstat(fd).st_ino == partial.stat().st_ino else "another"), sync(fd))[1])
        monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: (order.append(self.name) if self.suffix in (".MP4", ".wav") else None, unlink(self, *a, **k))[1])
        assert (await rig.check()).state == "safe"
        order.clear()
        assert (await rig.clearing.clear(STAMP))[1] == ""
        assert order[0] == "the mark" and "C0001.MP4" in order

    async def test_a_list_another_prompter_wrote_is_never_written_over(self, rig):
        """A drive that has been in another prompter since it was read here: nothing is cleared, and its list stays theirs."""
        rig.queue.visiting = True
        assert rig.queue.save() and not rig.queue.stale() and (await rig.check()).state == "safe"
        theirs = json.dumps({"jobs": {}, "by": "another prompter"})
        rig.queue.file.write_text(theirs)
        freed, why = await rig.clearing.clear(STAMP)
        assert freed == 0 and why and rig.run.is_file()
        assert rig.queue.file.read_text() == theirs and "cleared" not in rig.job["facts"]


class TestTheOffer:
    async def test_what_was_just_sent_is_checked_and_asked_about_once(self, rig):
        """It is checked by itself and never cleared by itself. "Not now" is an answer, a restart later too."""
        rig.clearing.look_out()
        await rig.clearing.settled()
        assert rig.clearing.offer() == [STAMP] and rig.run.is_file()
        rig.clearing.later()
        assert rig.clearing.offer() == []
        fresh = Clearing(Pipeline(rig.media), rig.shoots, rig.delivery, rig.media)
        fresh.look_out()
        assert not fresh.looks

    async def test_not_with_something_to_look_at_first_nor_long_after(self, rig):
        """A shoot with a camera left out of its edit, or sent last week, is not asked about."""
        rig.queue.note(rig.job, "conform", "The edit was made without the A7IV")
        rig.clearing.look_out()
        assert not rig.clearing.looks
        rig.job["notes"].clear()
        rig.job["facts"]["sent_at"] = time.time() - 5 * 86400
        rig.clearing.look_out()
        assert not rig.clearing.looks

    async def test_what_only_stood_in_the_way_for_a_moment_is_looked_at_again(self, rig):
        """No internet at the first look."""
        rig.net = False
        rig.clearing.look_out()
        await rig.clearing.settled()
        rig.net = True
        rig.clearing.look_out()
        await rig.clearing.settled()
        assert rig.clearing.offer() == [STAMP]


class TestABackup:
    async def test_every_file_goes_up_with_no_edit_made(self, tmp_path):
        """A session never edited: its clips, its sound as recorded, its reads and its records are all there afterwards."""
        rig = Rig(tmp_path)
        rig.job["stages"]["conform"]["state"] = "waiting"
        rig.clearing.ask("backup", [STAMP])
        await rig.clearing.settled()
        assert rig.job["facts"]["backed_up"], rig.clearing.looks
        there = {Path(k).name: v for k, v in files_in(rig.tool / "drive").items()}
        for name in ("C0001.MP4", "run_01.wav", "take_0001.wav", "Show.prproj", f"lines_{STAMP}.jsonl"):
            assert there[name] == next(rig.media.rglob(name)).read_bytes()
        assert rig.run.is_file()


@pytest.mark.skipif(shutil.which("rclone") is None, reason="needs rclone")
async def test_with_the_real_rclone(tmp_path):
    """The same through rclone itself, with a folder on this disk for the Drive."""
    rig = Rig(tmp_path)
    (tmp_path / "far").mkdir()
    rig.delivery.rclone = [shutil.which("rclone")]
    (tmp_path / "rclone.conf").write_text(f"# refresh_token\n[drive]\ntype = alias\nremote = {tmp_path / 'far'}\n")
    await rig.sent()
    look = await rig.check()
    assert (look.state, look.why) == ("safe", "")
    far = files_in(tmp_path / "far")
    next((tmp_path / "far").rglob("C0001.MP4")).write_bytes(b"cut")
    assert (await rig.clearing.clear(STAMP))[1] == "It is not all on Google Drive any more"
    a_run(rig.media / f"audio_{STAMP}" / "run_02.wav", 7)
    rig.clearing.ask("send", [STAMP])
    await rig.clearing.settled()
    assert rig.clearing.looks[STAMP].state == "safe"
    assert (await rig.clearing.clear(STAMP))[1] == ""
    assert far.items() <= files_in(tmp_path / "far").items()


class TestInThePrompter:
    @pytest.fixture
    async def night(self, tmp_path, monkeypatch, session):  # noqa: F811
        """An evening's shoot, copied, edited and sent by the prompter itself, with a page open on it."""
        import autocue.server as srv
        monkeypatch.setattr(srv, "load_config", lambda: {})
        monkeypatch.setattr(srv, "save_config", lambda config: True)
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        evening(tmp_path / "ssd", tmp_path / "cards")
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "ssd"))
        server.cleaning.settings["auto"] = False
        server.footage.volumes = FakeVolumes(volume("/dev/sda1", str(tmp_path / "cards/one"), "ONE"), volume("/dev/sdb1", str(tmp_path / "cards/two"), "TWO"))
        server.footage.settings["loose"] = False
        server.tool = a_drive(tmp_path)
        d = server.delivery
        d.rclone, d.config, d.client = [sys.executable, str(server.tool / "rclone.py")], tmp_path / "rclone.conf", tmp_path / "client.json"

        async def online():
            return True
        d.online = online
        d.configure({"destination": "drive"})
        signed_in(d)
        server.pipeline.poll = 0.01
        server.pipeline.start()
        await server.footage.scan()
        stamp = next(iter(server.pipeline.jobs))
        await settle(lambda: server.pipeline.jobs[stamp]["stages"]["deliver"]["state"] in ("done", "failed"), 20)
        await server.footage.scan()                     # as it looks every few seconds: nothing of it is waiting now
        client = TestClient(TestServer(server.app))
        await client.start_server()
        yield server, client, stamp
        await client.close()
        await server.clearing_page.stop()
        await server.pipeline.stop()

    async def test_from_the_upload_to_an_empty_prompter(self, night, tmp_path):
        """Sent, asked about, cleared with one request; the cards bring nothing back, and the script opens for a new session."""
        server, client, stamp = night
        job = server.pipeline.jobs[stamp]
        assert job["stages"]["deliver"]["state"] == "done", job["stages"]
        drive = files_in(server.tool / "drive")
        server.clearing_page.here.look_out()
        await server.clearing_page.here.settled()
        state = await (await client.get("/clearing")).json()
        row = next(s for s in state["shoots"] if s["stamp"] == stamp)
        # The clip that is ruined was never this session's: the edit may still have something to say, which is shown
        assert row["state"] in ("safe", ""), row
        if not row["state"]:
            state = await (await client.post("/clearing", json={"do": "check"})).json()
            await server.clearing_page.here.settled()
            state = await (await client.get("/clearing")).json()
            row = next(s for s in state["shoots"] if s["stamp"] == stamp)
        assert row["state"] == "safe", row
        await server._on_open_recording_message(None, {"stamp": stamp})
        assert server.line_check.stamp == stamp
        assert (await client.post("/clearing", json={"do": "clear", "shoots": [{"place": "/etc", "stamp": stamp}]})).status == 404
        done = await (await client.post("/clearing", json={"do": "clear", "shoots": [{"place": row["place"], "stamp": stamp}]})).json()
        # It goes in the recycle bin: out of every list, and not a file is touched
        assert (done["cleared"], done["binned"], done["freed"], done["kept"]) == (1, 1, 0, []), done
        assert not [s for s in done["shoots"] if s["stamp"] == stamp] and list((tmp_path / "ssd").rglob("C00*.MP4"))
        assert server.line_check.stamp is None and files_in(server.tool / "drive") == drive and server.bin.gone(stamp)
        await server.bin.restore_recording(stamp)
        # What makes the room itself looks at the Drive once more, and removes only what is there
        server.clearing_page.here.ask("check", [stamp])
        await server.clearing_page.here.settled()
        assert await server.clearing_page.here.clear(stamp) == (row["bytes"], "")
        assert not list((tmp_path / "ssd").rglob("C00*.MP4"))
        for _ in range(3):
            await server.footage.scan()
            await asyncio.sleep(0.05)
        assert not list((tmp_path / "ssd").rglob("C0001.MP4")) and not server.pipeline.at_work(stamp)
        listed = next(r for r in (await (await client.get("/recordings")).json())["recordings"] if r["stamp"] == stamp)
        assert listed["cleared"] and listed["drive"] and not listed["sound"]
        await server._on_open_recording_message(None, {"stamp": stamp})
        assert server.line_check.stamp is None and server.script_text            # never carried on with
        assert server._handover_folders(stamp) is None                          # nor half of it given to a computer

    async def test_what_is_on_a_card_or_arriving_blocks_it(self, night):
        """The other camera's clip still on its card, a file on its way in, a computer copying, a read under way."""
        server, client, stamp = night
        page = server.clearing_page
        assert page.blocked(stamp) == ""
        server.footage.waiting = [{"stamp": stamp, "name": "C1.MP4"}]
        assert "card has not been copied" in page.blocked(stamp)
        server.footage.waiting, server.footage.receiving = [], [{"name": "C2.MP4"}]
        assert "arriving" in page.blocked(stamp)
        server.footage.receiving = []
        server.copying_out[stamp] = 1
        assert "computer" in page.blocked(stamp)
        server.copying_out.clear()
        server.is_prompting = True
        assert page.blocked(stamp) == "Stop the prompter first"
        assert (await client.post("/clearing", json={"do": "clear", "shoots": []})).status == 409
        server.is_prompting = False

    async def test_a_project_backed_up(self, night):
        """Its scripts, and its sessions, those with no edit too."""
        server, client, stamp = night
        pid = server.projects.make("Christmas")
        server.projects.put_recording(stamp, pid)
        server.saved_dir.mkdir(parents=True, exist_ok=True)
        (server.saved_dir / "Bread.md").write_text("# Bread", encoding="utf-8")
        server.projects.put_script({"filename": "Bread.md", "source": "saved"}, pid)
        assert (await client.post("/clearing", json={"do": "backup", "project": "nope"})).status == 404
        assert (await client.post("/clearing", json={"do": "backup", "project": pid})).status == 200
        for _ in range(400):
            await asyncio.sleep(0.02)
            if server.clearing_page.backups[pid]["state"] != "working":
                break
        assert server.clearing_page.backups[pid] == {"state": "done", "said": "1 session and 1 script backed up to Google Drive"}
        assert "Autocue/Christmas/Scripts/Bread.md" in files_in(server.tool / "drive")

    async def test_the_card_recordings_were_kept_on_before(self, night, tmp_path, monkeypatch):
        """After moving to a hard drive, what is left on the Pi's own card is offered from there, by its own list of jobs."""
        server, client, _stamp = night
        old = Rig(tmp_path / "before" if (tmp_path / "before").mkdir() is None else tmp_path)
        shutil.copytree(old.media, server.takes_dir, dirs_exist_ok=True)
        jobs = json.loads((Path(server.takes_dir) / "jobs.json").read_text())
        jobs["jobs"][STAMP]["stages"]["deliver"]["state"] = "done"
        jobs["jobs"][STAMP]["facts"].update(sent_at=1, under="")
        for k in ("shoot", "session"):
            jobs["jobs"][STAMP]["facts"].pop(k, None)
        (Path(server.takes_dir) / "jobs.json").write_text(json.dumps(jobs))
        await old.sent()
        shutil.copytree(old.tool / "drive", server.tool / "drive", dirs_exist_ok=True)
        await client.post("/clearing", json={"do": "check"})
        place = str(Path(server.takes_dir).resolve())
        await server.clearing_page.elsewhere[place].settled()
        row = next(s for s in (await (await client.get("/clearing")).json())["shoots"] if s["stamp"] == STAMP)
        assert row["state"] == "safe" and row["where"] == "The Pi's own card", row
        done = await (await client.post("/clearing", json={"do": "clear", "shoots": [{"place": place, "stamp": STAMP}]})).json()
        assert done["cleared"] == 1 and not list(Path(server.takes_dir).rglob("*.MP4"))
        kept = server.clearing_page.elsewhere[place]
        server.clearing_page._places()
        assert server.clearing_page.elsewhere[place] is kept                    # its own saving is not another's
        jobs = json.loads((Path(server.takes_dir) / "jobs.json").read_text())
        jobs["jobs"][STAMP]["name"] = "Renamed in another prompter"
        (Path(server.takes_dir) / "jobs.json").write_text(json.dumps(jobs))
        server.clearing_page._places()
        assert server.clearing_page.elsewhere[place].queue.jobs[STAMP]["name"] == "Renamed in another prompter"
        assert json.loads((Path(server.takes_dir) / "jobs.json").read_text())["jobs"][STAMP]["facts"]["cleared"]


def test_the_media_a_clearing_knows_of_is_what_a_card_can_hold():
    """RAW and the small copies too: a kind left out would be left behind, never lost."""
    assert {".crm", ".nev", ".r3d", ".lrv", ".mp4", ".wav", ".mkv"} <= clearing.MEDIA and storage.FILMED <= clearing.MEDIA


STATIC = Path(clearing.__file__).parent / "static"
# Both parts of clearing.js on a bare page, with a prompter made up in it. "set-nav" is what look() waits for
BARE = """<!doctype html><body><div id="box" hidden></div><div id="host"></div><script src="/clearing.js"></script><script>
const asked = [], said = [], seen = {}, soon = () => new Promise(r => setTimeout(r, 40)), at = q => document.querySelector(q);
const one = (stamp, name, state, more) => ({ stamp, name, state, place: '/m', where: 'Here', bytes: 2e9, sent: true, missing: [], notes: [], sendable: false, why: '', progress: null, ...more });
let shoots = [one('2026-12-01_10-00-00', '<b>Bread</b>', 'safe'), one('2026-12-02_10-00-00', 'Milk', 'safe'),
    one('2026-12-03_10-00-00', 'Sugar', 'not', { why: 'C1.MP4 is not on Google Drive', missing: ['Footage/C1.MP4'], sendable: true }), one('2026-12-04_10-00-00', 'Salt', '', { sent: false, why: 'Not uploaded yet' })];
window.fetch = async (_url, how) => {
    const body = how && how.body ? JSON.parse(how.body) : null;
    if (body) asked.push(body);
    const cleared = body && body.do === 'clear' ? body.shoots.length : 0;
    if (cleared) shoots = shoots.filter(s => !body.shoots.some(x => x.stamp === s.stamp));
    return { ok: true, json: async () => ({ shoots: shoots.map(s => ({ ...s })), drive: true, freed: 2e9 * cleared, cleared, kept: [] }) };
};
(async () => {
    let reading = false;
    const pick = ClearPick(at('#box'), { pre: 'cl', button: 'b', toast: t => said.push(t), busy: () => reading, closed() {} });
    await pick.open(); await soon();
    seen.go = at('#cl-go').textContent; seen.ticks = [...document.querySelectorAll('[role=checkbox]')].map(b => b.getAttribute('aria-checked') + b.disabled);
    seen.name = at('.cl-row .n').firstChild.textContent; seen.text = at('.cl-list').textContent;
    at('#cl-row-2026-12-02_10-00-00').click(); seen.one = at('#cl-go').textContent;
    pick.close(); await pick.open('2026-12-02_10-00-00'); await soon();
    seen.only = [...document.querySelectorAll('[aria-checked=true]')].map(b => b.id); seen.untouched = !asked.some(a => a.do === 'clear');
    at('[data-cl=send]').click(); await soon(); at('#cl-go').click(); await soon(); seen.after = document.querySelectorAll('.cl-row').length;
    reading = true; pick.fresh(); await new Promise(r => setTimeout(r, 300)); pick.close(); reading = false; await pick.open(); await soon();
    reading = true; pick.close();
    const offer = ClearOffer(at('#host'), { reading: () => reading, changed() {}, toast: t => said.push(t) });
    offer.set({ stamps: ['2026-12-01_10-00-00'], names: ['Bread'], bytes: 2e9 }); seen.overARead = offer.card.hidden;
    reading = false; offer.show(); seen.offered = [offer.card.hidden, offer.card.querySelector('span').textContent];
    at('#cl-said-no').click(); await soon(); seen.no = [offer.card.hidden, asked[asked.length - 1]];
    offer.set({ stamps: ['2026-12-01_10-00-00'], names: ['Bread'], bytes: 2e9 }); at('#cl-said-go').click(); await soon(); seen.yes = asked[asked.length - 1];
    Object.assign(seen, { asked, said });
    document.body.insertAdjacentHTML('beforeend', '<i id="set-nav"></i>');
})();
</script></body>"""


class TestTheScreens:
    @pytest.mark.skipif(not browser(), reason="no browser to open it in")
    async def test_the_list_and_the_question(self):
        """What is safe is ticked and nothing else can be; nothing is cleared but by a press; the question keeps out of a read."""
        seen = await look(1000, 700, html=BARE, script="JSON.stringify(seen)")
        assert seen["go"] == "Delete 2 sessions, 4.0 GB" and seen["one"] == "Delete 1 session, 2.0 GB"
        assert seen["ticks"] == ["truefalse", "truefalse", "falsetrue", "falsetrue"]
        assert seen["name"] in ("Milk", "<b>Bread</b>") and "<b>Bread</b>" in seen["text"]        # a name is only ever words
        assert "Not there: Footage/C1.MP4" in seen["text"] and "Not uploaded yet" in seen["text"]
        assert seen["only"] == ["cl-row-2026-12-02_10-00-00"] and seen["untouched"] and seen["after"] == 3
        assert {"do": "send", "shoots": [{"place": "/m", "stamp": "2026-12-03_10-00-00"}]} in seen["asked"]
        assert [a["shoots"] for a in seen["asked"] if a["do"] == "clear"] == [[{"place": "/m", "stamp": "2026-12-02_10-00-00"}], [{"stamp": "2026-12-01_10-00-00"}]]
        assert seen["overARead"] and seen["offered"][0] is False and "Everything's uploaded: Bread" in seen["offered"][1] and "2.0 GB" in seen["offered"][1]
        assert seen["no"] == [True, {"do": "later"}] and seen["yes"]["do"] == "clear"
        assert seen["said"][0] == "Cleared. 2.0 GB freed. Google Drive still has everything."

    def test_both_screens_have_it_with_the_same_words(self):
        """The list, the question and a project's own actions, on the prompter's full screen and on the remote."""
        pages = [(STATIC / name).read_text(encoding="utf-8") for name in ("index.html", "remote.html")]
        for words in ('<script src="/clearing.js"></script>', 'id="clr-pop"', "ClearPick(", "ClearOffer(", "clearArrived(data.clearing)", "Clear space…",
                      "Back up to Google Drive", "Delete this project…", "<b>What is in it goes with it: ", "Delete the project", "You can restore it from the recycle bin.",
                      "On Google Drive, cleared from here"):
            assert all(words in page for page in pages), words
