"""
Every camera's clips kept apart and never overwritten (asked for on 2026-12-21: "Make FTP safe for every camera"),
whether they come over Wi-Fi or on a card. HANDOVER-ingest-prompter.md, step 1 and 2.
"""

import ftplib
import io
import json
import os
import socket
import struct
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("pyftpdlib")

from autocue import ftpin
from autocue.ftpin import Inbox
from autocue.ingest import Footage, card_at
from autocue.pipeline import Pipeline

sys.path.insert(0, str(Path(__file__).parent))
from test_ftpin import clip  # noqa: E402
from test_ingest import FakeVolumes, make_recording, settle, volume  # noqa: E402

STAMP, SHOT = "2026-12-04_10-00-00", 1_796_378_400.0


def send(box, name, data, user=ftpin.USER, password=None):
    ftp = ftplib.FTP()
    ftp.connect("127.0.0.1", box.port, timeout=10)
    ftp.login(user, password or box.password())
    ftp.storbinary("STOR " + name, io.BytesIO(data))
    ftp.quit()


def until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


def sony_card(root: Path, name: str, data: bytes, written: float) -> None:
    folder = root / "M4ROOT" / "CLIP"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    os.utime(folder / name, (written, written))


def rig(tmp_path, *volumes, inbox=None):
    media = tmp_path / "media"
    make_recording(media, STAMP, SHOT)
    queue = Pipeline(media)
    queue.poll = 0.01
    queue.sync([{"stamp": STAMP, "name": "Morning"}])
    fake = FakeVolumes(*volumes)
    return media, queue, fake, Footage(queue, media, None, fake, inbox=inbox)


@pytest.fixture
def box(tmp_path):
    made = Inbox(tmp_path / "media" / "ftp_inbox", tmp_path / "secret", port=0, passive=None)
    assert made.start()
    yield made
    made.stop()


class TestTheReportedFaults:
    def test_two_clips_of_one_name_over_ftp_are_both_kept(self, box):
        one, two = clip(SHOT + 10, 30), clip(SHOT + 200, 40)
        send(box, "C0001.MP4", one)
        until(lambda: box.waiting() == 1)
        send(box, "C0001.MP4", two)
        until(lambda: box.arriving() == 0)
        kept = [p.read_bytes() for p in box.folder.rglob("C0001.MP4")]
        assert sorted(kept) == sorted([one, two])

    async def test_two_cards_with_one_clip_name_are_both_copied(self, tmp_path):
        a, b = clip(SHOT + 40, 60), clip(SHOT + 45, 60, 30_000)
        sony_card(tmp_path / "a", "C0001.MP4", a, SHOT + 100)
        sony_card(tmp_path / "b", "C0001.MP4", b, SHOT + 105)
        media, queue, fake, footage = rig(tmp_path, volume("/dev/sda1", mount=str(tmp_path / "a"), label="A"),
                                          volume("/dev/sdb1", mount=str(tmp_path / "b"), label="B"))
        queue.start()
        try:
            await footage.scan()
            await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        finally:
            await queue.stop()
        kept = [p.read_bytes() for p in (media / f"footage_{STAMP}").rglob("C0001.MP4")]
        assert sorted(kept) == sorted([a, b])

    @pytest.mark.parametrize("folder, name", [
        ("DCIM/DJI_001", "DJI_20261204100000_0001_D.MP4"), ("DCIM/100CANON", "MVI_0001.MP4"),
        ("DCIM/100GOPRO", "GX010001.MP4"), ("DCIM/100NIKON", "DSC_0001.MOV"), ("DCIM/100_PANA", "P1000001.MP4")])
    async def test_another_makers_card_is_known_and_never_mounted_to_write_to(self, tmp_path, folder, name):
        card = tmp_path / "card"
        (card / folder).mkdir(parents=True)
        (card / folder / name).write_bytes(clip(SHOT, 60))
        _media, _queue, fake, footage = rig(tmp_path, volume("/dev/sda1"))
        fake.where["/dev/sda1"] = str(card)
        await footage.scan()
        assert fake.did == [("mount", "/dev/sda1", "ro")] and "/dev/sda1" in footage.cards
        assert card_at(card) is not None


def sony(model: str, serial: str) -> bytes:
    return f'<Device manufacturer="Sony" modelName="{model}" serialNo="{serial}"/>'.encode()


async def filed(queue, footage, times=1):
    for _ in range(times):
        await footage.scan()
        await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] in ("done", "failed", "skipped"))
    return queue.jobs[STAMP]["stages"]["ingest"]


class TestALoginForEachCamera:
    def test_each_has_its_own_and_the_shared_one_stays(self, box):
        before = box.password()
        nano, action = box.add("Osmo Nano", "e5f6"), box.add("Action 5 Pro")
        assert box.password() == before and (nano, action) == ("osmonano", "action5pro")
        words = {before, *(about["password"] for about in box.accounts().values())}
        assert len(words) == 3
        one, two, three = clip(SHOT + 10, 30), clip(SHOT + 10, 30), clip(SHOT + 10, 30)
        send(box, "C0001.MP4", one, nano, box.accounts()[nano]["password"])       # added while it was listening
        send(box, "C0001.MP4", two, action, box.accounts()[action]["password"])
        send(box, "C0001.MP4", three)
        until(lambda: box.waiting_in_all() == 3)
        assert (box.tray(nano).clips / "C0001.MP4").read_bytes() == one
        assert (box.tray(action).clips / "C0001.MP4").read_bytes() == two and (box.clips / "C0001.MP4").read_bytes() == three
        with pytest.raises(ftplib.error_perm):
            send(box, "C0002.MP4", one, nano, box.accounts()[action]["password"])

    def test_two_cameras_on_the_shared_login_at_once_never_write_one_file(self, box, monkeypatch):
        one, two = clip(SHOT + 10, 30, 400_000), clip(SHOT + 12, 30, 400_000)
        first = ftplib.FTP()
        first.connect("127.0.0.1", box.port, timeout=10)
        first.login(ftpin.USER, box.password())
        first.voidcmd("TYPE I")
        line = first.transfercmd("STOR C0001.MP4")
        line.sendall(one[:200_000])
        until(lambda: box.open)
        second = ftplib.FTP(source_address=("127.0.0.2", 0))
        second.connect("127.0.0.1", box.port, timeout=10)
        second.login(ftpin.USER, box.password())
        second.storbinary("STOR C0001.MP4", io.BytesIO(two))
        line.sendall(one[200_000:])
        line.close()
        first.voidresp()
        until(lambda: box.waiting() == 2 and not box.open)
        assert sorted(p.read_bytes() for p in box.folder.rglob("C0001.MP4")) == sorted([one, two])

    @pytest.mark.parametrize("asks", [None, "TYPE A", "TYPE I"])
    def test_a_clip_is_kept_byte_for_byte_whatever_mode_the_camera_asks_for(self, box, monkeypatch, asks):
        """In FTP's text mode, which is how a session begins, the library drops bytes from what is sent, on Linux."""
        monkeypatch.setattr(os, "linesep", "\n")            # as it is there: the library goes by this
        data = clip(SHOT, 30) + b"\r\n\r\r\n" * 1000
        ftp = ftplib.FTP()
        ftp.connect("127.0.0.1", box.port, timeout=10)
        ftp.login(ftpin.USER, box.password())
        if asks:
            ftp.voidcmd(asks)
        line = ftp.transfercmd("STOR C0001.MP4")
        line.sendall(data)
        line.close()
        ftp.voidresp()
        until(lambda: box.waiting() == 1)
        assert (box.clips / "C0001.MP4").read_bytes() == data

    @pytest.mark.parametrize("mode", [None, "TYPE I"])
    @pytest.mark.parametrize("how", ["REST", "APPE"])
    def test_an_upload_that_was_cut_off_is_carried_on_with(self, box, monkeypatch, how, mode):
        monkeypatch.setattr(os, "linesep", "\n")
        data = clip(SHOT, 30, 300_000) + b"\r\n" * 500
        part = box.incoming / "from 127.0.0.1" / "C0001.MP4"
        part.parent.mkdir()
        part.write_bytes(data[:100_000])
        box.cut_off[str(part)] = time.time()
        ftp = ftplib.FTP()
        ftp.connect("127.0.0.1", box.port, timeout=10)
        ftp.login(ftpin.USER, box.password())
        if mode:
            ftp.voidcmd(mode)
        assert ftp.sendcmd("SIZE C0001.MP4") == "213 100000"
        line = ftp.transfercmd("STOR C0001.MP4", rest=100_000) if how == "REST" else ftp.transfercmd("APPE C0001.MP4")
        line.sendall(data[100_000:])
        line.close()
        ftp.voidresp()
        until(lambda: box.waiting() == 1)
        assert (box.clips / "C0001.MP4").read_bytes() == data

    def test_a_clip_sent_again_or_after_being_cut_short_is_one_clip(self, box, tmp_path):
        whole = clip(SHOT + 10, 30, 500_000)
        (tmp_path / "C0001.MP4").write_bytes(whole[:300_000])
        assert box.file(tmp_path / "C0001.MP4") is None and (tmp_path / "C0001.MP4").exists()      # not whole: held back
        for data in (whole, whole, whole[:1000]):
            (tmp_path / "C0001.MP4").write_bytes(data)
            assert box.file(tmp_path / "C0001.MP4") == (box.clips / "C0001.MP4" if data is whole else None)
        assert box.waiting() == 1 and (box.clips / "C0001.MP4").read_bytes() == whole and not (tmp_path / "C0001.MP4").exists()

    def test_a_sidecar_and_proxy_go_with_their_own_clip(self, box, tmp_path):
        a, b = sony("ILCE-7M4", "1"), sony("ILCE-7M4", "2")
        for name, data in (("C0001.MP4", clip(SHOT, 30) + a), ("C0001.MP4", clip(SHOT + 60, 30) + b),
                           ("C0001M01.XML", b), ("C0001S03.MP4", clip(SHOT + 60, 30, 900)), ("C0001M01.XML", a)):
            (tmp_path / name).write_bytes(data)
            assert box.file(tmp_path / name)
        other = box.folder / "more" / "2" / "M4ROOT"
        assert (box.clips / "C0001M01.XML").read_bytes() == a and (other / "CLIP" / "C0001M01.XML").read_bytes() == b
        assert (other / "SUB" / "C0001S03.MP4").is_file() and not (box.proxies / "C0001S03.MP4").exists()

    def test_a_file_still_coming_or_cut_off_is_left_for_the_camera(self, box):
        part = box.incoming / "C0005.MP4"
        part.write_bytes(clip(SHOT, 30)[:500])
        os.utime(part, (time.time() - 60, time.time() - 60))
        box.open.add(str(part))
        assert box.sweep() == 0 and part.exists()
        box.open.clear()
        box.cut_off[str(part)] = time.time() - 60
        assert box.sweep() == 0 and part.exists()
        box.cut_off[str(part)] = time.time() - 2 * ftpin.HELD
        assert box.sweep() == 0 and part.exists() and box.incomplete() == ["C0005.MP4"] and box.arriving() == 0

    def test_accounts_are_kept_named_linked_and_taken_away(self, box):
        ident = box.add("  A7   IV ", "cam1")
        again = Inbox(box.folder, box.secret)
        assert again.accounts()[ident]["name"] == "A7 IV" and again.password() == box.password()
        for name, link in (("a7 iv", ""), ("Other", "cam1"), ("  ", "")):
            with pytest.raises(ValueError):
                box.add(name, link)
        box.change(ident, multicam="")
        box.change(ident, name="Wide")
        assert box.accounts()[ident]["name"] == "Wide" and box.add("Camera") != ftpin.USER
        old = box.accounts()[ident]["password"]
        assert box.new_password(ident) != old
        with pytest.raises(ftplib.error_perm):
            send(box, "a.txt", b"x", ident, old)
        send(box, "C0001.MP4", clip(SHOT, 10), ident, box.accounts()[ident]["password"])
        until(lambda: box.tray(ident).waiting() == 1)
        with pytest.raises(ValueError, match="not filed"):
            box.remove(ident)
        assert box.clear_all() > 0
        box.remove(ident)
        assert ident not in box.accounts()
        with pytest.raises(ftplib.error_perm):
            send(box, "a.txt", b"x", ident, "anything")

    def test_an_accounts_file_from_before_still_opens(self, tmp_path):
        (tmp_path / "secret").write_text(json.dumps({"password": "abcdefgh23"}), encoding="utf-8")
        box = Inbox(tmp_path / "in", tmp_path / "secret")
        box.add("Nano")
        assert box.password() == "abcdefgh23" and json.loads((tmp_path / "secret").read_text())["password"] == "abcdefgh23"

    def test_no_password_is_said_in_the_log(self, box, capsys):
        ident = box.add("Nano")
        send(box, "C0001.MP4", clip(SHOT, 10), ident, box.accounts()[ident]["password"])
        until(lambda: box.waiting_in_all() == 1)
        said = capsys.readouterr().out
        assert "Nano signed in" in said and box.accounts()[ident]["password"] not in said and box.password() not in said


class Camera:
    """A camera on the network, that can drop off it without a word."""

    def __init__(self, box, address="127.0.0.1", user=ftpin.USER, password=None):
        self.ftp = ftplib.FTP(source_address=(address, 0))
        self.ftp.connect("127.0.0.1", box.port, timeout=10)
        self.ftp.login(user, password or box.password())
        self.ftp.voidcmd("TYPE I")

    def begin(self, name, data, rest=None):
        self.line = self.ftp.transfercmd("STOR " + name, rest)
        self.line.sendall(data)
        return self

    def end(self, data=b""):
        self.line.sendall(data)
        self.line.close()
        return self.ftp.voidresp()

    def reset(self):
        self.line.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
        self.line.close()


def holds(box, name, size):
    return any(p.stat().st_size == size for p in box.incoming.rglob(name))


class TestACameraThatDropsOffTheNetwork:
    """Found on 22 Dec 2026: the camera, back after losing the Wi-Fi, was refused for five minutes."""

    @pytest.fixture(autouse=True)
    def quick(self, monkeypatch):
        monkeypatch.setattr(ftpin, "STALLED", 0.6)

    def test_it_is_let_back_in_and_carries_on(self, box):
        data = clip(SHOT, 30, 300_000)
        gone = Camera(box).begin("C0001.MP4", data[:100_000])
        until(lambda: box.open)
        time.sleep(0.9)
        back = Camera(box)
        until(lambda: not box.open)
        assert back.ftp.sendcmd("SIZE C0001.MP4") == "213 100000" and gone
        back.begin("C0001.MP4", data[100_000:], rest=100_000).end()
        until(lambda: box.waiting() == 1 and box.incomplete() == [])
        assert (box.clips / "C0001.MP4").read_bytes() == data and box.incomplete() == []

    def test_one_back_at_once_is_let_in_when_the_old_one_has_been_quiet_long_enough(self, box):
        data = clip(SHOT, 30, 300_000)
        gone = Camera(box).begin("C0001.MP4", data[:100_000])
        until(lambda: box.open)
        back = Camera(box)
        with pytest.raises(ftplib.error_temp, match="450"):
            back.begin("C0001.MP4", b"")
        until(lambda: not box.open)
        back.begin("C0001.MP4", data).end()
        until(lambda: box.waiting() == 1 and box.incomplete() == [])
        assert gone and (box.clips / "C0001.MP4").read_bytes() == data and box.incomplete() == []

    def test_a_second_connection_does_not_cut_off_a_live_one(self, box):
        """Bytes still come on the first, slowly, for much longer than a quiet one is given."""
        one, two = clip(SHOT, 30, 300_000), clip(SHOT + 60, 30, 200_000)
        first = Camera(box).begin("C0001.MP4", one[:1000])
        second = Camera(box)
        for n in range(8):
            first.line.sendall(one[1000 + n * 1000:2000 + n * 1000])
            time.sleep(0.25)
            if n == 4:
                second.begin("C0002.MP4", two).end()
                third = Camera(box)
        first.end(one[9000:])
        until(lambda: box.waiting() == 2)
        assert (box.clips / "C0001.MP4").read_bytes() == one and (box.clips / "C0002.MP4").read_bytes() == two and third

    def test_another_camera_signing_in_leaves_a_quiet_one_alone(self, box):
        data = clip(SHOT, 30, 300_000)
        quiet = Camera(box).begin("C0001.MP4", data[:100_000])
        until(lambda: box.open)
        time.sleep(0.9)
        other = Camera(box, "127.0.0.2")
        time.sleep(0.9)
        quiet.end(data[100_000:])
        until(lambda: box.waiting() == 1)
        assert other and (box.clips / "C0001.MP4").read_bytes() == data

    def test_a_cameras_own_login_is_its_own_at_a_new_address(self, box):
        ident = box.add("A7 IV")
        password, tray = box.accounts()[ident]["password"], box.tray(ident)
        data = clip(SHOT, 30, 300_000)
        gone = Camera(box, "127.0.0.1", ident, password).begin("C0001.MP4", data[:100_000])
        until(lambda: tray.open)
        time.sleep(0.9)
        back = Camera(box, "127.0.0.3", ident, password)
        assert gone and back.ftp.sendcmd("SIZE C0001.MP4") == "213 100000"
        back.begin("C0001.MP4", data[100_000:], rest=100_000).end()
        until(lambda: tray.waiting() == 1)
        assert (tray.clips / "C0001.MP4").read_bytes() == data


class TestAClipThatWasCutOff:
    def test_a_lost_data_connection_is_not_a_whole_clip(self, box):
        data = clip(SHOT, 30, 300_000)
        camera = Camera(box).begin("C0001.MP4", data[:100_000])
        until(lambda: holds(box, "C0001.MP4", 100_000) or box.open)
        time.sleep(0.3)
        camera.reset()
        with pytest.raises(ftplib.error_temp, match="426"):
            camera.ftp.voidresp()
        until(lambda: box.incomplete() == ["C0001.MP4"])
        assert box.waiting() == 0 and box.state()["incomplete"] == ["C0001.MP4"] and box.state()["arriving"] == 0
        size = int(camera.ftp.sendcmd("SIZE C0001.MP4").split()[1])
        camera.begin("C0001.MP4", data[size:], rest=size).end()
        until(lambda: box.waiting() == 1 and box.incomplete() == [])
        assert (box.clips / "C0001.MP4").read_bytes() == data and box.incomplete() == []

    def test_one_closed_early_is_held_back(self, box):
        """The camera (or a router) closes the connection as if it were done."""
        Camera(box).begin("C0001.MP4", clip(SHOT, 30, 300_000)[:100_000]).end()
        until(lambda: box.incomplete() == ["C0001.MP4"])
        assert box.waiting() == 0 and box.sweep() == 0

    def test_the_prompter_restarted_in_the_middle(self, box, tmp_path):
        data = clip(SHOT, 30, 300_000)
        part = box.incoming / "from 127.0.0.1" / "C0001.MP4"
        part.parent.mkdir()
        part.write_bytes(data[:100_000])
        os.utime(part, (time.time() - 60, time.time() - 60))
        assert box.sweep() == 0 and part.exists() and box.incomplete() == ["C0001.MP4"]
        camera = Camera(box)
        assert camera.ftp.sendcmd("SIZE C0001.MP4") == "213 100000"
        camera.begin("C0001.MP4", data[100_000:], rest=100_000).end()
        until(lambda: box.waiting() == 1 and box.incomplete() == [])
        assert box.incomplete() == []

    def test_begun_again_from_the_start_nothing_is_lost(self, box):
        """The new one is the same clip, whole: the start is not wanted. Or it is another of that name: both are kept."""
        one, two = clip(SHOT, 30, 300_000), clip(SHOT + 600, 30, 200_000)
        Camera(box).begin("C0001.MP4", one[:100_000]).end()
        until(lambda: box.incomplete())
        Camera(box).begin("C0001.MP4", two).end()
        until(lambda: box.waiting() == 1)
        assert box.incomplete() == ["C0001.MP4"]
        assert [p.read_bytes() for p in box.aside.rglob("C0001.MP4")] == [one[:100_000]]
        Camera(box).begin("C0001.MP4", one).end()
        until(lambda: box.waiting() == 2 and box.incomplete() == [])       # its start goes just after it is filed
        assert sorted(p.read_bytes() for p in box.folder.rglob("C0001.MP4")) == sorted([one, two])

    def test_two_cameras_cut_off_on_one_name_never_carry_on_with_each_others(self, box):
        one, two = clip(SHOT, 30, 300_000), clip(SHOT + 5, 30, 310_000)
        a, b = Camera(box, "127.0.0.1").begin("C0001.MP4", one[:100_000]), Camera(box, "127.0.0.2").begin("C0001.MP4", two[:150_000])
        a.end()
        b.end()
        until(lambda: not box.open and len(list(box.incoming.rglob("C0001.MP4"))) == 2)
        back = Camera(box, "127.0.0.1")
        assert back.ftp.sendcmd("SIZE C0001.MP4") == "213 100000"
        back.begin("C0001.MP4", one[100_000:], rest=100_000).end()
        back = Camera(box, "127.0.0.2")
        back.begin("C0001.MP4", two[150_000:], rest=150_000).end()
        until(lambda: box.waiting() == 2)
        assert sorted(p.read_bytes() for p in box.folder.rglob("C0001.MP4")) == sorted([one, two])

    def test_back_at_a_new_address_it_sends_the_whole_clip(self, box):
        data = clip(SHOT, 30, 300_000)
        Camera(box, "127.0.0.1").begin("C0001.MP4", data[:100_000]).end()
        until(lambda: not box.open)
        back = Camera(box, "127.0.0.4")
        with pytest.raises(ftplib.error_perm, match="550"):
            back.ftp.sendcmd("SIZE C0001.MP4")
        with pytest.raises(ftplib.error_perm, match="55"):
            back.begin("C0001.MP4", data[100_000:], rest=100_000)
        Camera(box, "127.0.0.4").begin("C0001.MP4", data).end()
        until(lambda: box.waiting() == 1)
        for part in box.incoming.rglob("C0001.MP4"):
            os.utime(part, (time.time() - 60, time.time() - 60))
        box.cut_off.clear()
        box.sweep()
        assert box.incomplete() == [] and (box.clips / "C0001.MP4").read_bytes() == data

    def test_a_folder_is_not_cleared_away_under_a_camera(self, box):
        camera = Camera(box)
        camera.ftp.mkd("DCIM")
        box.sweep()
        camera.begin("DCIM/C0001.MP4", clip(SHOT, 30)).end()
        until(lambda: box.waiting() == 1)
        camera.ftp.close()
        until(lambda: not box.signed_in)
        box.sweep()
        assert list(box.incoming.iterdir()) == []


class TestFiledUnderTheRightCamera:
    async def test_two_logins_with_one_clip_name_end_up_as_two_cameras_in_the_edit(self, tmp_path, box):
        from autocue.conform import cameras, cli, live
        media, queue, fake, footage = rig(tmp_path, inbox=box)
        footage.configure({"card": False, "ftp": True})
        idents = [box.add("Osmo Nano", "e5f6"), box.add("Action 5", "a1b2")]
        datas = [clip(SHOT + 40, 60, 30_000), clip(SHOT + 40, 60)]
        for ident, data in zip(idents, datas, strict=True):
            send(box, "C0001.MP4", data, ident, box.accounts()[ident]["password"])
        until(lambda: box.waiting_in_all() == 2)
        queue.start()
        try:
            assert (await filed(queue, footage))["message"].startswith("2 clips")
            await footage.scan()
        finally:
            await queue.stop()
        target = media / f"footage_{STAMP}"
        assert (target / "Osmo Nano" / "C0001.MP4").read_bytes() == datas[0]
        assert (target / "Action 5" / "C0001.MP4").read_bytes() == datas[1]
        assert box.waiting_in_all() == 0 and set(queue.jobs[STAMP]["facts"]["footage"]) == {"Osmo Nano/C0001.MP4", "Action 5/C0001.MP4"}
        specs, named = cli.by_camera(target)
        assert named == {"A": "Osmo Nano", "B": "Action 5"}
        assert list(cli.clips_for(target, specs)) == ["A", "B"]
        # A live cut to either is followed by which camera it is in multicam, whatever it is called there
        events = [{"event": "take_started", "live": "Cam one", "live_id": "a1b2"}, {"event": "switch", "camera": "Cam two", "camera_id": "e5f6"}]
        assert live.who({"events": events}, {"A": "", "B": ""},
                        {"A": cameras.about(target / "Osmo Nano" / "C0001.MP4"), "B": cameras.about(target / "Action 5" / "C0001.MP4")}
                        ) == {"Cam one": "B", "Cam two": "A"}

    async def test_a_cameras_card_is_known_for_the_one_that_sent_by_wifi(self, tmp_path, box):
        media, queue, fake, footage = rig(tmp_path, inbox=box)
        footage.configure({"card": True, "ftp": True})
        ident, note = box.add("Wide"), sony("ILCE-7M4", "77")
        send(box, "C0001.MP4", clip(SHOT + 40, 60) + note, ident, box.accounts()[ident]["password"])
        until(lambda: box.waiting_in_all() == 1)
        queue.start()
        try:
            await filed(queue, footage)
            sony_card(tmp_path / "a", "C0002.MP4", clip(SHOT + 45, 60) + note, SHOT + 105)
            fake.volumes = [volume("/dev/sda1", mount=str(tmp_path / "a"))]
            await footage.scan()
            await settle(lambda: (media / f"footage_{STAMP}" / "Wide" / "C0002.MP4").is_file())
        finally:
            await queue.stop()

    async def test_a_recording_from_before_is_not_copied_again_nor_written_over(self, tmp_path):
        """Clips at the top of the footage folder, with facts that name no camera, as every recording has until now."""
        old, note = clip(SHOT + 40, 60), sony("ILCE-7M4", "1")
        media, queue, fake, footage = rig(tmp_path)
        target = media / f"footage_{STAMP}"
        target.mkdir()
        (target / "C0001.MP4").write_bytes(old + note)
        queue.jobs[STAMP]["facts"]["footage"] = {"C0001.MP4": {"size": len(old + note), "from": "Sony", "folder": "", "proxy": False}}
        sony_card(tmp_path / "a", "C0001.MP4", old + note, SHOT + 100)
        fake.volumes = [volume("/dev/sda1", mount=str(tmp_path / "a"))]
        await footage.scan()
        assert footage.cards["/dev/sda1"]["state"] == "safe"            # the very clip: here already
        other = clip(SHOT + 41, 60) + sony("ILCE-7M3", "9")
        sony_card(tmp_path / "b", "C0001.MP4", other, SHOT + 101)
        fake.volumes.append(volume("/dev/sdb1", mount=str(tmp_path / "b")))
        await footage.scan()
        assert footage.cards["/dev/sdb1"]["state"] == "queued"          # one of its name: not safe to pull out yet
        queue.start()
        try:
            await settle(lambda: queue.jobs[STAMP]["stages"]["ingest"]["state"] == "done")
        finally:
            await queue.stop()
        assert (target / "C0001.MP4").read_bytes() == old + note and (target / "ILCE-7M3" / "C0001.MP4").read_bytes() == other
        assert footage.cards["/dev/sdb1"]["state"] == "safe"

    async def test_one_cameras_two_cards_with_one_clip_name(self, tmp_path):
        from autocue.conform import cameras, cli
        note = sony("ILCE-7M4", "1")
        a, b = clip(SHOT + 40, 60) + note, clip(SHOT + 80, 60) + note
        sony_card(tmp_path / "a", "C0001.MP4", a, SHOT + 100)
        sony_card(tmp_path / "b", "C0001.MP4", b, SHOT + 140)
        media, queue, fake, footage = rig(tmp_path, volume("/dev/sda1", mount=str(tmp_path / "a")), volume("/dev/sdb1", mount=str(tmp_path / "b")))
        queue.start()
        try:
            await filed(queue, footage)
        finally:
            await queue.stop()
        target = media / f"footage_{STAMP}"
        assert sorted(p.read_bytes() for p in target.rglob("C0001.MP4")) == sorted([a, b])
        assert cli.by_camera(target)[1] == {}                           # one camera, not two
        assert len({(f.into, f.path.name) for f in cameras.layout(target)}) == 2      # and delivered to two places


class TestTheEditorsFolder:
    def test_a_timeline_finds_each_cameras_clip_by_its_folder(self, tmp_path):
        from autocue.conform import launcher
        lay = {"Footage/Camera A (Osmo Nano)/C0001.MP4": b"n", "Footage/Camera B (Action 5)/C0001.MP4": b"a",
               "Footage/Camera B (Action 5)/Proxy/C0001S03.MP4": b"p"}
        for name, data in lay.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_bytes(data)
        urls = [f"file://localhost/media/footage_{STAMP}/{p}" for p in ("Osmo%20Nano/C0001.MP4", "Action%205/C0001.MP4", "Action%205/Proxy/C0001S03.MP4")]
        (tmp_path / "Show.xml").write_text("<xmeml>" + "".join(f"<pathurl>{u}</pathurl>" for u in urls) + "</xmeml>", encoding="utf-8")
        assert launcher.point(tmp_path) == (1, set(), {})
        text = (tmp_path / "Show.xml").read_text(encoding="utf-8")
        found = [text.index(launcher.url((tmp_path / name).resolve())) for name in lay]
        assert found == sorted(found)
        assert launcher.point(tmp_path) == (0, set(), {})                   # done again, nothing moves

    @pytest.mark.skipif(not sys.platform.startswith("win"), reason="needs PowerShell")
    def test_the_launcher_on_the_editors_computer_does_the_same(self, tmp_path):
        import subprocess

        from autocue.conform import launcher
        for name in ("Camera A (Osmo Nano)", "Camera B (Action 5)"):
            (tmp_path / "Footage" / name).mkdir(parents=True)
            (tmp_path / "Footage" / name / "C0001.MP4").write_bytes(b"x")
        (tmp_path / "Show.xml").write_text("<xmeml>" + "".join(
            f"<pathurl>file://localhost/media/footage_x/{p}/C0001.MP4</pathurl>" for p in ("Action%205", "Osmo%20Nano")) + "</xmeml>", encoding="utf-8")
        # Nothing is opened on the desktop of whoever runs the tests
        script = "function Start-Process { }\n" + launcher._POINT.replace("@APP@", "Premiere Pro").split("#POWERSHELL#")[-1]
        (tmp_path / "run.ps1").write_text(script, encoding="utf-8")
        done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "run.ps1")],
                              env={**os.environ, "AUTOCUE_SELF": str(tmp_path / "x.bat")}, capture_output=True, text=True, timeout=60)
        text = (tmp_path / "Show.xml").read_text(encoding="utf-8")
        assert done.returncode == 0 and 0 < text.index("Camera%20B%20(Action%205)") < text.index("Camera%20A%20(Osmo%20Nano)")

    @pytest.mark.parametrize("how", ["python", pytest.param("launcher", marks=pytest.mark.skipif(not sys.platform.startswith("win"), reason="needs PowerShell"))])
    def test_two_clips_of_one_name_that_nothing_tells_apart_are_listed_and_neither_is_guessed(self, tmp_path, how):
        import subprocess

        from autocue.conform import launcher
        root = tmp_path / "Show & tell"
        lay = {"Footage/Camera A (One)/C0001.MP4": b"n" * 90_000, "Footage/Camera B (Two)/C0001.MP4": b"n" * 50_000 + b"a" + b"n" * 39_999,
               "Footage/Camera A (One)/C0002.MP4": b"same", "Footage/Camera B (Two)/C0002.MP4": b"same",      # copies of one clip: either will do
               "Audio/run_01.wav": b"edit's", "Misc/Session/run_01.wav": b"prompter's own"}
        for name, data in lay.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(data)
        was = f"file://localhost/media/footage_{STAMP}/C0001.MP4"
        (root / "Show.xml").write_text("<xmeml>" + "".join(f"<pathurl>{u}</pathurl>" for u in (
            was, was.replace("0001", "0002"), "file://localhost/media/x/run_01.wav", was.replace("0001", "0009"))) + "</xmeml>", encoding="utf-8")
        both = ["Footage/Camera A (One)/C0001.MP4", "Footage/Camera B (Two)/C0001.MP4"]
        if how == "python":
            assert launcher.point(root) == (1, {"C0009.MP4"}, {"C0001.MP4": both})
        else:
            script = "function Start-Process { }\n" + launcher._POINT.replace("@APP@", "Premiere Pro").split("#POWERSHELL#")[-1]
            (tmp_path / "run.ps1").write_text(script, encoding="utf-8")
            done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "run.ps1")],
                                  env={**os.environ, "AUTOCUE_SELF": str(root / "x.bat")}, capture_output=True, text=True, timeout=60)
            assert done.returncode == 0 and "MORE THAN ONE FILE" in done.stdout and "C0002.MP4" not in done.stdout, done.stderr
            assert all(p.replace("/", "\\") in done.stdout for p in both)
        text = (root / "Show.xml").read_text(encoding="utf-8")
        assert f"<pathurl>{was}</pathurl>" in text                      # left as it was
        assert was.replace("0001", "0002") not in text and text.count("/C0002.MP4") == 1 and "/Audio/run_01.wav" in text

    def test_cards_in_the_pc_never_write_over_another_cameras_clip(self, tmp_path):
        from autocue.conform import cli
        for card, data in (("a", clip(SHOT + 40, 60)), ("b", clip(SHOT + 41, 60))):
            sony_card(tmp_path / card, "C0001.MP4", data, SHOT + 100)
        takes = [{"at": SHOT + 60}]
        folders = [tmp_path / c / "M4ROOT" / "CLIP" for c in "ab"]
        (tmp_path / "s" / "Footage").mkdir(parents=True)
        for _ in range(2):
            cli.gather(tmp_path / "s", takes, lambda line: None, folders)
        assert len(list((tmp_path / "s" / "Footage").rglob("C0001.MP4"))) == 2


class TestTheScreens:
    async def test_a_camera_is_added_linked_and_removed_from_the_remote(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from autocue import config
        from autocue import server as srv
        monkeypatch.setattr(config, "get_config_path", lambda: tmp_path / "autocue.yaml")
        s = srv.WebServer(samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))
        s.footage.inbox = Inbox(tmp_path / "in", tmp_path / "secret", port=0, passive=None)

        async def post(**data):
            async def read():
                return data
            r = await s._handle_footage_wifi(SimpleNamespace(json=read))
            return r.status, json.loads(r.text)
        status, state = await post(do="add", name="Nano")
        assert status == 200 and [(c["name"], c["user"], c["password"]) for c in state["wifi"]["cameras"]] == [("Nano", "nano", "")]
        assert (await post(do="add", name="nano"))[0] == 409
        assert (await post(do="change", id="nano", multicam="e5f6"))[1]["wifi"]["cameras"][0]["multicam"] == "e5f6"
        assert (await post(do="password", id="nobody"))[0] == 409 and (await post(do="password", id="nano"))[0] == 200
        assert (await post(do="remove", id="nano"))[1]["wifi"]["cameras"] == []


class TestSentAgainUnderANewName:
    """
    An A7 IV puts "_1" on the name of what it sends again after losing the network, even when told to overwrite
    (Sony's FTP Help Guide for the ILCE-7M4, "About image transfer").
    """

    def test_the_rest_of_a_day_after_a_drop(self, box):
        data = clip(SHOT, 30, 300_000)
        Camera(box).begin("C0001.MP4", data[:100_000]).end()
        until(lambda: box.incomplete() == ["C0001.MP4"])
        Camera(box).begin("C0001_1.MP4", data).end()
        until(lambda: box.waiting() == 1 and box.incomplete() == [])       # its start is cleared a moment after it is filed
        assert (box.clips / "C0001.MP4").read_bytes() == data
        assert box.arriving() == 0 and not [p for p in box.incoming.rglob("*") if p.is_file()]

    def test_dropped_twice(self, box):
        data = clip(SHOT, 30, 300_000)
        for name, much in (("C0001.MP4", 100_000), ("C0001_1.MP4", 200_000), ("C0001_2.MP4", len(data))):
            Camera(box).begin(name, data[:much]).end()
        until(lambda: box.waiting() == 1 and box.incomplete() == [])       # its two starts are cleared a moment after it is filed
        assert (box.clips / "C0001.MP4").read_bytes() == data

    def test_a_proxy_is_still_a_proxy(self, box, tmp_path):
        a = sony("ILCE-7M4", "1")
        for name, data in (("C0001.MP4", clip(SHOT, 30) + a), ("C0001S03_1.MP4", clip(SHOT, 30, 900)), ("C0001M01_1.XML", a)):
            (tmp_path / name).write_bytes(data)
            assert box.file(tmp_path / name)
        assert (box.proxies / "C0001S03.MP4").is_file() and (box.clips / "C0001M01.XML").is_file()
        assert [p.name for p in box.clips.glob("*.MP4")] == ["C0001.MP4"]

    def test_sent_twice_whole_is_one_clip_and_another_of_the_name_is_kept(self, box, tmp_path):
        one, two = clip(SHOT, 30, 300_000), clip(SHOT + 600, 30, 200_000)
        for name, data in (("C0001.MP4", one), ("C0001_1.MP4", one), ("C0001_1.MP4", two)):
            (tmp_path / name).write_bytes(data)
            assert box.file(tmp_path / name)
        assert box.waiting() == 2
        assert sorted(p.read_bytes() for p in box.folder.rglob("C0001.MP4")) == sorted([one, two])

    def test_a_start_of_another_clip_is_not_thrown_away(self, box):
        one, two = clip(SHOT, 30, 300_000), clip(SHOT + 600, 30, 200_000)
        Camera(box).begin("C0001.MP4", one[:100_000]).end()
        until(lambda: box.incomplete())
        Camera(box).begin("C0001_1.MP4", two).end()
        until(lambda: box.waiting() == 1)
        assert box.incomplete() == ["C0001.MP4"]

    def test_other_makers_names_are_left_alone(self, box, tmp_path):
        for n, name in enumerate(("DJI_20261222_0001_1.MP4", "Interview_1.MP4")):
            (tmp_path / name).write_bytes(clip(SHOT + 60 * n, 30))
            assert box.file(tmp_path / name).name == name
