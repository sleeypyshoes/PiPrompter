"""Clips sent by the camera over Wi-Fi: the FTP inbox, and its clips filed under their recordings."""

import ftplib
import io
import json
import os
import stat
import struct
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("pyftpdlib")

from autocue import ftpin
from autocue.ftpin import Inbox
from autocue.ingest import INBOX, Footage
from autocue.pipeline import Pipeline

sys.path.insert(0, str(Path(__file__).parent))
from test_ingest import FakeVolumes, make_recording, settle  # noqa: E402

STAMP, SHOT = "2026-12-04_10-00-00", 1_796_378_400.0


def clip(made: float, seconds: float, size: int = 20_000) -> bytes:
    """An MP4 as a camera writes it, as far as its header goes: when it was begun and how long it runs."""
    mvhd = struct.pack(">IIIII", 0, int(made) + 2082844800, int(made) + 2082844800, 1000, int(seconds * 1000)) + bytes(80)
    moov = struct.pack(">I4s", 8 + 8 + len(mvhd), b"moov") + struct.pack(">I4s", 8 + len(mvhd), b"mvhd") + mvhd
    return struct.pack(">I4s", 16, b"ftyp") + b"XAVC\0\0\0\0" + struct.pack(">I4s", 8 + size, b"mdat") + os.urandom(size) + moov


@pytest.fixture
def inbox(tmp_path):
    box = Inbox(tmp_path / "media" / "ftp_inbox", tmp_path / "secret", port=0, passive=None)
    assert box.start() is True
    yield box
    box.stop()


def camera(box, password=None):
    ftp = ftplib.FTP()
    ftp.connect("127.0.0.1", box.port, timeout=10)
    ftp.login(ftpin.USER, password or box.password())
    return ftp


class TestInbox:
    def test_the_password_is_made_once_and_kept_private(self, tmp_path):
        box = Inbox(tmp_path / "in", tmp_path / "secret")
        first = box.password()
        assert len(first) == 10 and box.password() == first and Inbox(tmp_path / "in", tmp_path / "secret").password() == first
        if not sys.platform.startswith("win"):
            assert stat.S_IMODE((tmp_path / "secret").stat().st_mode) == 0o600
        assert box.new_password() != first
        assert box.state()["on"] is False and box.state()["password"] == ""     # shown only while it is listening

    def test_a_clip_is_dated_by_its_own_header(self, tmp_path):
        path = tmp_path / "C0001.MP4"
        path.write_bytes(clip(SHOT, 67.5))
        assert ftpin.written(path) == pytest.approx(SHOT + 67.5, abs=0.01)
        (tmp_path / "junk.MP4").write_bytes(b"not a film at all")
        assert ftpin.written(tmp_path / "junk.MP4") is None

    def test_what_the_camera_sends_is_laid_out_as_a_card(self, inbox):
        ftp = camera(inbox)
        ftp.mkd("DCIM")
        ftp.cwd("DCIM")
        ftp.storbinary("STOR C0001.MP4", io.BytesIO(clip(SHOT + 100, 60)))
        ftp.storbinary("STOR C0001S03.MP4", io.BytesIO(clip(SHOT + 100, 60, 2000)))
        ftp.storbinary("STOR C0001M01.XML", io.BytesIO(b"<x/>"))
        ftp.storbinary("STOR notes.txt", io.BytesIO(b"hello"))
        ftp.quit()
        for _ in range(100):
            if inbox.waiting() == 2:
                break
            time.sleep(0.02)
        assert sorted(p.name for p in inbox.clips.iterdir()) == ["C0001.MP4", "C0001M01.XML"]
        assert [p.name for p in inbox.proxies.iterdir()] == ["C0001S03.MP4"]
        assert (inbox.clips / "C0001.MP4").stat().st_mtime == pytest.approx(SHOT + 160, abs=1)
        state = inbox.state()
        assert state["on"] and state["waiting"] == 2 and state["user"] == "camera" and state["password"] == inbox.password()

    def test_the_account_can_only_add(self, inbox):
        with pytest.raises(ftplib.error_perm):
            camera(inbox, "wrong-password")
        ftp = camera(inbox)
        ftp.storbinary("STOR keep.txt", io.BytesIO(b"hello"))
        with pytest.raises(ftplib.error_perm):
            ftp.retrbinary("RETR keep.txt", lambda data: None)
        with pytest.raises(ftplib.error_perm):
            ftp.delete("keep.txt")
        ftp.storbinary("STOR ../../escaped.txt", io.BytesIO(b"x"))      # held inside its own folder
        assert (inbox.incoming / "from 127.0.0.1" / "escaped.txt").is_file()
        assert not (inbox.folder.parent / "escaped.txt").exists() and not (inbox.folder / "escaped.txt").exists()
        ftp.quit()

    def test_a_file_the_camera_never_announced_is_swept_up_once_it_has_settled(self, inbox):
        late = inbox.incoming / "A" / "C0002.MP4"
        late.parent.mkdir(parents=True)
        late.write_bytes(clip(SHOT, 10))
        assert inbox.sweep() == 0                       # only just written: it may not be whole
        os.utime(late, (time.time() - 60, time.time() - 60))
        assert inbox.sweep() == 1 and (inbox.clips / "C0002.MP4").is_file() and not (inbox.incoming / "A").exists()
        assert inbox.clear() > 0 and inbox.waiting() == 0


class TestFiledUnderTheirRecordings:
    @pytest.fixture
    async def rig(self, tmp_path):
        media = tmp_path / "media"
        make_recording(media, STAMP, SHOT)
        queue = Pipeline(media)
        queue.poll = 0.01
        queue.sync([{"stamp": STAMP, "name": "Morning"}])
        box = Inbox(media / "ftp_inbox", tmp_path / "secret", port=0, passive=None)
        footage = Footage(queue, media, None, FakeVolumes(), inbox=box)
        footage.configure({"card": False, "ftp": True})
        queue.start()
        yield footage, queue, box, media
        await queue.stop()
        await footage.stop()

    def put(self, box, name, made, seconds=30.0, proxy=False):
        folder = box.proxies if proxy else box.clips
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(clip(made, seconds, 3000))
        os.utime(folder / name, (made + seconds, made + seconds))

    async def test_clips_that_arrive_are_filed_and_leave_the_inbox(self, rig):
        footage, queue, box, media = rig
        assert box.running and footage.state()["wifi"]["on"] is True
        self.put(box, "C0001.MP4", SHOT + 40)
        self.put(box, "C0009.MP4", SHOT - 3 * 86400)            # another day's: not this recording's
        await footage.scan()
        assert footage.cards[INBOX]["clips"] == 2
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        assert [p.name for p in (media / f"footage_{STAMP}").iterdir()] == ["C0001.MP4"]
        assert [p.name for p in box.clips.iterdir()] == ["C0009.MP4"]
        assert queue.jobs[STAMP]["facts"]["footage"]["C0001.MP4"]["from"] == "Over Wi-Fi"

    async def test_a_proxy_stands_for_its_clip_until_the_clip_comes(self, rig):
        footage, queue, box, media = rig
        self.put(box, "C0001S03.MP4", SHOT + 40, proxy=True)
        await footage.scan()
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        target = media / f"footage_{STAMP}"
        assert [p.name for p in target.iterdir()] == ["C0001S03.MP4"]      # the edit can be made from it
        self.put(box, "C0001.MP4", SHOT + 40)
        await footage.scan()
        await settle(lambda: (target / "C0001.MP4").is_file() and queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        assert sorted(p.name for p in target.iterdir()) == ["C0001.MP4", "Proxy"]
        assert [p.name for p in (target / "Proxy").iterdir()] == ["C0001S03.MP4"]
        assert queue.jobs[STAMP]["facts"]["footage"]["C0001S03.MP4"]["proxy"] is True

    async def test_nothing_arrived_yet_is_not_a_failure(self, rig):
        footage, queue, box, media = rig
        await footage.scan()
        queue.ask(STAMP, "ingest")                              # "Ingest now", before the camera has sent anything
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "skipped")
        assert "Nothing has arrived" in queue.jobs[STAMP]["stages"]["ingest"]["message"]
        self.put(box, "C0001.MP4", SHOT + 40)                   # then it comes: filed without being asked
        await footage.scan()
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")

    async def test_a_clip_of_the_wrong_length_is_not_taken_for_a_runs(self, rig):
        """
        A half-second clip from before the recording, lying in the inbox,
        happens to be dated two minutes off where a clip of the long run
        would be: within what a camera's clock may be out. It is no
        ninety-second clip, so it is not this recording's.
        """
        footage, queue, box, media = rig
        (media / f"session_{STAMP}.json").write_text(json.dumps({"events": [
            {"t": SHOT, "camera": "A", "event": "recording"}, {"t": SHOT + 91, "camera": "A", "event": "stopped"}]}))
        self.put(box, "C0002.MP4", SHOT + 91 - 3736, seconds=0.5)      # an hour behind, and 136 s more
        await footage.scan()
        assert footage.wanted(STAMP, footage.cards[INBOX]) == []
        self.put(box, "C0003.MP4", SHOT + 0.5 - 3565, seconds=90.4)    # the run's own clip, by a clock an hour behind
        await footage.scan()
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        assert [p.name for p in (media / f"footage_{STAMP}").iterdir()] == ["C0003.MP4"]
        assert [p.name for p in box.clips.iterdir()] == ["C0002.MP4"]

    async def test_switched_off_it_stops_listening(self, rig):
        footage, queue, box, media = rig
        footage.configure({"card": False, "ftp": False})
        assert box.running is False and INBOX not in footage.cards and await footage.scan() is False

    def test_the_remote_has_the_wifi_settings(self):
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        for needle in ('id="ft-ftp"', "/footage/wifi", "line('Password', w.password)", "passive mode on"):
            assert needle in page


class TestTwoInOneProcess:
    def test_stopping_one_leaves_the_other_receiving(self, tmp_path):
        """The library shares one loop between every server in a process: stopping one closed the other's connections,
        and two threads took each other's clips. One that is slow to stop can still be there when the next begins."""
        first, second = (Inbox(tmp_path / n / "ftp_inbox", tmp_path / n / "secret", port=0, passive=None) for n in ("one", "two"))
        try:
            assert first.start() and second.start()
            ftp = camera(second)
            first.stop()
            ftp.storbinary("STOR C0001.MP4", io.BytesIO(clip(SHOT + 100, 60)))
            ftp.quit()
            assert second.running and (second.clips / "C0001.MP4").exists()
        finally:
            first.stop()
            second.stop()
