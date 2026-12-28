"""Clips got rid of from the Footage list: stopped, cleared, left on the card or deleted, and had back. All of it is made up."""

import asyncio
import ftplib
import json
import os
import time
from pathlib import Path

import pytest

from autocue import ftpin, ingest
from autocue import server as server_module
from autocue.bin import CLIPS, Refused
from autocue.conform import cameras
from autocue.ftpin import Inbox
from tests import test_clip_by_hand as t
from tests.test_ftpin import clip as film

MB = 1 << 20


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    """The prompter's server with a pretend card in, holding two clips of one session and one of none."""
    monkeypatch.setattr(server_module, "load_config", dict)
    monkeypatch.setattr(ingest, "clip_seconds", lambda path: {"C0004": 93.1, "C0005": 93.1}.get(cameras.root(path.name), 26.0))
    monkeypatch.setattr(ingest, "has_sound", lambda path: True)
    media = tmp_path / "takes"
    t.recording(media, t.TEST)
    server = server_module.WebServer(takes_dir=str(media))

    async def broadcast(message):
        pass
    monkeypatch.setattr(server, "broadcast", broadcast)
    stop = t.ROLLS[t.TEST][0][1]
    t.card(tmp_path / "a74", {"C0004": (stop, 93.1), "C0003": t.STRAY}, "ILCE-7M4")
    server.footage.volumes = t.Volumes(a74=tmp_path / "a74")
    server.footage.inbox = None
    server.footage.configure({"card": True, "auto": False, "edit": False})
    server.pipeline.poll = 0.01
    server._jobs_state()
    await server.footage.scan()
    yield server
    await server.pipeline.stop()


async def copied(server, stamp=t.TEST):
    assert server.pipeline.ask(stamp, "ingest") == ""
    server.pipeline.start()
    for _ in range(500):
        await asyncio.sleep(0.01)
        if server.pipeline.jobs[stamp]["stages"]["ingest"]["state"] not in ("running", "waiting"):
            break
    await server.pipeline.stop()
    await server.footage.scan()


def row(server, name):
    return next((r for r in server.footage.coming()["rows"] if r["name"] == name), None)


async def off(server, name):
    return await server.bin.delete_clip(row(server, name)["off"]["send"])


def files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()}


class TestACopiedClip:
    async def test_it_goes_in_the_bin_and_comes_back_as_it_was(self, rig):
        """The clip, its proxy and its sidecar move to the bin's folder, and Undo puts back every byte."""
        await copied(rig)
        target = rig.footage.target(t.TEST)
        before, had = files(target), dict(rig.pipeline.jobs[t.TEST]["facts"]["footage"])
        assert row(rig, "C0004.MP4")["off"]["word"] == "Delete" and "only copy" in row(rig, "C0004.MP4")["off"]["ask"]
        said, back = await off(rig, "C0004.MP4")
        assert said == "C0004.MP4 is in the recycle bin" and rig.pipeline.jobs[t.TEST]["facts"]["footage"] == {}
        assert not [f for f in files(target) if "C0004" in f]
        kept = next(x for x in rig.bin.listed() if x["kind"] == "clip")
        assert kept["name"] == "C0004.MP4" and kept["bytes"] == sum(a["size"] for a in had.values())
        await rig.bin.undo_clip(back)
        assert files(target) == before and rig.pipeline.jobs[t.TEST]["facts"]["footage"] == had
        assert not rig.bin.data["clips"] and not rig.footage.refused and not list((Path(rig.media_dir) / CLIPS).rglob("*.MP4"))

    async def test_the_card_does_not_bring_it_back(self, rig, tmp_path):
        """Still on the card, it is neither copied again nor asked about, also after a restart, and the card is as it was."""
        card = files(tmp_path / "a74")
        await copied(rig)
        await off(rig, "C0004.MP4")
        again = ingest.Footage(rig.pipeline, rig.media_dir, volumes=t.Volumes(a74=tmp_path / "a74"))
        await again.scan()
        for foot in (rig.footage, again):
            assert not foot.waiting and "C0004.MP4" not in [c["name"] for c in foot.unmatched]
        assert files(tmp_path / "a74") == card

    async def test_for_good_only_when_told(self, rig):
        """Delete permanently removes the files, and a clip that isn't in the bin is never removed."""
        await copied(rig)
        with pytest.raises(Refused):
            await rig.bin.for_good("clip", "C0004.MP4")
        _said, back = await off(rig, "C0004.MP4")
        assert (await rig.bin.for_good("clip", back["clip"]))["freed"] > 60_000
        assert not (Path(rig.media_dir) / CLIPS / back["clip"]).exists() and not rig.bin.listed()
        await rig.footage.scan()
        assert not rig.footage.waiting and [c["name"] for c in rig.footage.left()] == ["C0004.MP4"]
        rig.footage.allow([rig.footage.left()[0]["id"]])            # Take it after all
        rig.pipeline.jobs[t.TEST]["facts"].pop("not_here")
        await rig.footage.scan()
        assert row(rig, "C0004.MP4")["state"] == "ready"

    async def test_all_of_it_or_none(self, rig, monkeypatch):
        """If the drive fails halfway, the clip stays where it is and is not in the bin."""
        await copied(rig)
        target = rig.footage.target(t.TEST)
        before, real, done = files(target), os.replace, []

        def fails(a, b):
            if CLIPS in str(b) and done:
                raise OSError(5, "Input/output error")
            if CLIPS in str(b):
                done.append(b)
            real(a, b)
        monkeypatch.setattr(ingest.os, "replace", fails)
        with pytest.raises(Refused, match="Couldn't move it"):
            await off(rig, "C0004.MP4")
        assert files(target) == before and not rig.bin.data["clips"] and row(rig, "C0004.MP4")["state"] == "safe"

    async def test_not_back_into_a_session_that_is_deleted(self, rig):
        """Its session has to be restored first, and takes the clip with it when it goes for good."""
        await copied(rig)
        _said, back = await off(rig, "C0004.MP4")
        await rig.bin.put_recording(t.TEST)
        with pytest.raises(Refused, match="restore that first"):
            rig.bin.restore_clip(back["clip"])
        await rig.bin.for_good("recording", t.TEST)
        assert not rig.bin.data["clips"] and not list((Path(rig.media_dir) / CLIPS).rglob("*.MP4"))


class TestAClipWithASessionToItself:
    async def alone(self, rig):
        stray = next(c for c in rig.footage.unmatched if c["name"] == "C0003.MP4")
        assert rig.footage.pick(stray["dev"], stray["id"], "new") == ""
        return next(s for s, j in rig.pipeline.jobs.items() if j["name"] == "Clip C0003")

    async def test_the_session_goes_too_and_comes_back(self, rig):
        """As in the picture Suhail sent: "In Clip C...": nothing is left behind of it."""
        stamp = await self.alone(rig)
        await copied(rig, stamp)
        _said, back = await off(rig, "C0003.MP4")
        assert back == {"recording": stamp} and rig.bin.gone(stamp) and row(rig, "C0003.MP4") is None
        assert "C0003.MP4" not in [c["name"] for c in rig.footage.unmatched]
        await rig.bin.undo_clip(back)
        assert row(rig, "C0003.MP4")["state"] == "safe"

    async def test_before_it_is_copied(self, rig):
        """Waiting to be copied, it is called off with its session."""
        stamp = await self.alone(rig)
        await rig.footage.scan()
        await off(rig, "C0003.MP4")
        assert rig.bin.gone(stamp) and not rig.pipeline.at_work(stamp) and row(rig, "C0003.MP4") is None

    async def test_gone_for_good_the_card_does_not_offer_it_again(self, rig):
        """Without its session it would be a clip of none, and be copied once more."""
        stamp = await self.alone(rig)
        await copied(rig, stamp)
        await off(rig, "C0003.MP4")
        await rig.bin.for_good("recording", stamp)
        rig._jobs_state()
        await rig.footage.scan()
        assert "C0003.MP4" not in [c["name"] for c in rig.footage.unmatched] and [c["name"] for c in rig.footage.left()] == ["C0003.MP4"]

    async def test_a_real_session_is_never_taken_for_one(self, rig):
        """One with reads keeps itself when its only clip is deleted."""
        await copied(rig)
        await off(rig, "C0004.MP4")
        assert not rig.bin.gone(t.TEST)


class TestStoppedWhileCopying:
    async def test_the_others_go_on(self, rig, tmp_path, monkeypatch):
        """Of two clips, the one being copied is stopped: nothing of it is left and the other arrives whole."""
        monkeypatch.setattr(ingest, "BLOCK", 5_000)
        t.card(tmp_path / "a74", {"C0005": (t.ROLLS[t.TEST][0][1] + 1, 93.1)}, "ILCE-7M4")
        rig.pipeline.jobs[t.TEST]["facts"]["picked"] = [cameras.fingerprint(p) for p in (tmp_path / "a74").rglob("C000[45].MP4")]
        await rig.footage.scan()
        stopped = []

        async def moved_on():
            rig.footage._said = 0.0
            arriving = [r for r in rig.footage.coming()["rows"] if r["state"] == "arriving"]
            if arriving and not stopped:
                assert arriving[0]["off"]["word"] == "Stop"
                stopped.append(arriving[0]["name"])
                await rig.bin.delete_clip(arriving[0]["off"]["send"])
                assert row(rig, stopped[0])["state"] == "stopped"
        rig.footage.moved_on = moved_on
        await copied(rig)
        other = {"C0004.MP4": "C0005.MP4", "C0005.MP4": "C0004.MP4"}[stopped[0]]
        here = [Path(f).name for f in files(rig.footage.target(t.TEST))]
        assert other in here and not [f for f in here if f.startswith(stopped[0][:5]) or f.endswith(".part")]
        assert rig.pipeline.jobs[t.TEST]["stages"]["ingest"]["state"] == "done" and row(rig, other)["state"] == "safe"
        assert [c["name"] for c in rig.footage.left()] == [stopped[0]]

    async def test_the_only_one(self, rig, monkeypatch):
        """With nothing else to copy it is no failure, and it isn't begun again."""
        monkeypatch.setattr(ingest, "BLOCK", 5_000)

        async def moved_on():
            for r in rig.footage.coming()["rows"]:
                if r["state"] == "arriving":
                    await rig.bin.delete_clip(r["off"]["send"])
        rig.footage.moved_on = moved_on
        await copied(rig)
        assert rig.pipeline.jobs[t.TEST]["stages"]["ingest"]["state"] == "skipped" and not rig.footage.waiting

    async def test_a_clip_of_no_session_is_left_on_the_card(self, rig, tmp_path):
        """Don't copy, then Undo: asked about again. The card is never written to."""
        card = files(tmp_path / "a74")
        assert row(rig, "C0003.MP4")["off"]["word"] == "Don't copy"
        said, back = await off(rig, "C0003.MP4")
        assert "stays on the card" in said and row(rig, "C0003.MP4")["why"] == "Not copied. It is only on the card" and not rig.bin.listed()
        await rig.bin.undo_clip(back)
        assert row(rig, "C0003.MP4")["state"] == "unmatched" and files(tmp_path / "a74") == card


@pytest.fixture
async def wifi(rig, tmp_path):
    """The same server with its Wi-Fi inbox on and no card in."""
    box = rig.footage.inbox = Inbox(tmp_path / "takes" / "ftp_inbox", tmp_path / "secret", port=0, passive=None)
    rig.footage.volumes = t.Volumes()
    rig.footage.configure({"card": True, "auto": False, "edit": False, "ftp": True})
    assert box.running
    yield rig
    box.stop()


def camera(box):
    ftp = ftplib.FTP()
    ftp.connect("127.0.0.1", box.port, timeout=10)
    ftp.login(ftpin.USER, box.password())
    return ftp


async def until(what):
    for _ in range(300):
        if found := what():
            return found
        await asyncio.sleep(0.02)
    raise AssertionError("it never came")


async def send(box, name, data):
    def go():
        ftp = camera(box)
        import io
        ftp.storbinary(f"STOR {name}", io.BytesIO(data))
        ftp.quit()
    await asyncio.to_thread(go)


class TestOverWifi:
    async def test_stopped_and_sent_again(self, wifi):
        """The camera may send it to the end, and again: nothing of it is kept. Another clip of its name is."""
        box, data = wifi.footage.inbox, film(t.T0, 30.0, 9 * MB)
        ftp = camera(box)
        sock = ftp.transfercmd("STOR C0001.MP4")
        await asyncio.to_thread(sock.sendall, data[:5 * MB])

        def arriving():
            wifi.footage._look_at_whats_arriving()
            r = row(wifi, "C0001.MP4")
            return r if r and r["got"] >= 4 * MB else None
        r = await until(arriving)
        assert r["off"]["word"] == "Stop"
        await wifi.bin.delete_clip(r["off"]["send"])
        assert row(wifi, "C0001.MP4")["why"] == "You stopped it, so it isn't here"
        await asyncio.to_thread(sock.sendall, data[5 * MB:])
        sock.close()
        assert ftp.voidresp().startswith("226")                 # the camera is satisfied, and goes on to its next
        wifi.footage._look_at_whats_arriving()
        assert "again" not in row(wifi, "C0001.MP4")["why"]     # that was the sending that was stopped, not another
        await send(box, "C0001.MP4", data)                      # and again, whole
        await send(box, "C0001_1.MP4", data)
        await wifi.footage.scan()
        assert not list(box.folder.rglob("*.MP4")) and len(wifi.footage.coming()["rows"]) == 1
        wifi.footage._look_at_whats_arriving()
        told = row(wifi, "C0001.MP4")                           # it is said, and nothing is called safe
        assert told["word"] == "Not kept" and told["why"].startswith("Sent again at ") and told["off"]["word"] == "Let it in"
        assert wifi.footage.coming()["line"] == "1 clip you stopped is not here" and wifi.footage.coming()["look"] == "ask"
        assert json.loads(wifi.footage._refused_file.read_text())[told["id"]]["again"]      # also after a restart
        await send(box, "C0001.MP4", film(t.T0 + 60, 30.0, 9 * MB))
        assert len(list(box.folder.rglob("C0001.MP4"))) == 1    # another clip, whatever it is called
        wifi.footage.let_in(told["id"])
        waits = next(r for r in wifi.footage.coming()["rows"] if r["state"] == "stopped")
        assert "send it again" in waits["why"] and "safe" not in wifi.footage.coming()["line"]
        await send(box, "C0001.MP4", data)
        assert len(list(box.folder.rglob("C0001.MP4"))) == 2
        wifi.footage._look_at_whats_arriving()
        assert not wifi.footage.left() and not wifi.footage.refused     # here, so no longer listed as missing

    async def test_let_in_and_then_not_wanted(self, wifi):
        """One that was let in but never sent can be taken off the list, and the camera may still send it."""
        wifi.footage.refuse({"start:4194304:abc": {"name": "C0001.MP4", "camera": ""}})
        wifi.footage.let_in("start:4194304:abc")
        r = row(wifi, "C0001.MP4")
        assert r["off"]["word"] == "Clear" and not wifi.footage.inbox.unwanted and wifi.footage.inbox.awaited
        await wifi.bin.delete_clip(r["off"]["send"])
        assert row(wifi, "C0001.MP4") is None and not wifi.footage.refused

    async def test_too_little_to_know_it_by(self, wifi):
        """The first bytes are alike in every clip of a camera: it is not stopped by those, or others would be too."""
        ftp = camera(wifi.footage.inbox)
        sock = ftp.transfercmd("STOR C0001.MP4")
        await asyncio.to_thread(sock.sendall, film(t.T0, 30.0, MB)[:100_000])

        def arriving():
            wifi.footage._look_at_whats_arriving()
            return row(wifi, "C0001.MP4")
        r = await until(arriving)
        with pytest.raises(Refused, match="Too little"):
            await wifi.bin.delete_clip(r["off"]["send"])
        assert not wifi.footage.refused
        sock.close()

    async def test_it_may_come_again_after_some_days(self, wifi):
        """What is known only by how it begins isn't turned away for ever."""
        wifi.footage.refuse({"start:4194304:abc": {"name": "C0001.MP4", "camera": ""}})
        assert wifi.footage.inbox.unwanted
        wifi.footage.refused["start:4194304:abc"]["at"] = time.time() - ingest.FORGET - 1
        await wifi.footage.scan()
        assert not wifi.footage.inbox.unwanted and not wifi.footage.refused

    async def test_one_that_was_cut_off_is_cleared(self, wifi):
        """Failed rows go from the list with what came of them, and a new send is taken."""
        box, data = wifi.footage.inbox, film(t.T0, 30.0, 2 * MB)
        part = box.incoming / "C0014.MP4"
        part.write_bytes(data[:MB])
        box.cut_off[str(part)] = time.time()
        assert row(wifi, "C0014.MP4")["off"]["word"] == "Clear"
        said, back = await off(wifi, "C0014.MP4")
        assert said == "C0014.MP4 was cleared" and back is None and not part.exists() and row(wifi, "C0014.MP4") is None
        await send(box, "C0014.MP4", data)
        assert len(list(box.folder.rglob("C0014.MP4"))) == 1

    async def test_one_that_is_in_goes_in_the_bin(self, wifi):
        """It lies with us and nowhere on a card, so it is deleted as anything is: hidden, had back, or gone for good."""
        box = wifi.footage.inbox
        await send(box, "C0009.MP4", film(t.T0 + 50_000, 26.0))
        await wifi.footage.scan()
        assert row(wifi, "C0009.MP4")["off"]["word"] == "Delete"
        _said, back = await off(wifi, "C0009.MP4")
        assert row(wifi, "C0009.MP4") is None and [x["name"] for x in wifi.bin.listed()] == ["C0009.MP4"] and not wifi.footage.left()
        wifi.bin.restore_clip(back["clip"])
        assert row(wifi, "C0009.MP4")["state"] == "unmatched"
        _said, back = await off(wifi, "C0009.MP4")
        assert (await wifi.bin.for_good("clip", back["clip"]))["freed"] > 20_000 and not list(box.folder.rglob("*.MP4"))

    async def test_a_deleted_one_sent_again_is_not_kept_twice(self, wifi):
        """The bin has it: the camera's second sending of the very same clip goes."""
        box, data = wifi.footage.inbox, film(t.T0 + 54_120, 93.0)
        await send(box, "C0008.MP4", data)
        await wifi.footage.scan()
        c = wifi.footage.unmatched or wifi.footage.waiting
        wifi.pipeline.jobs[t.TEST]["facts"]["picked"] = [c[0]["id"]]
        await copied(wifi)
        await off(wifi, "C0008.MP4")
        await send(box, "C0008.MP4", data)
        await wifi.footage.scan()
        assert not list(box.folder.rglob("*.MP4")) and len(list((Path(wifi.media_dir) / CLIPS).rglob("C0008.MP4"))) == 1


class TestTheRoute:
    async def test_delete_undo_and_a_stale_undo(self, rig):
        """What both screens send, and the reason when it can't be done."""
        class Request:
            def __init__(self, body):
                self.body = body

            async def json(self):
                return self.body
        await copied(rig)
        got = await rig._handle_footage_clip(Request({"do": "delete", **row(rig, "C0004.MP4")["off"]["send"]}))
        undo = json.loads(got.text)["undo"]
        assert got.status == 200 and undo["say"] == "C0004.MP4 is in the recycle bin"
        assert (await rig._handle_footage_clip(Request({"do": "undo", "at": 1}))).status == 409
        assert (await rig._handle_footage_clip(Request({"do": "undo", "at": undo["at"]}))).status == 200
        assert row(rig, "C0004.MP4")["state"] == "safe" and rig._footage_state()["undo"] is None
        for body in ({"how": "clip", "stamp": "x", "key": "y"}, {"how": "leave", "id": "1:2"}, {"how": "stop"}, {"how": "clear"}, {}):
            assert (await rig._handle_footage_clip(Request({"do": "delete", **body}))).status == 409

    async def test_taken_after_all_it_is_no_longer_said_to_be_left(self, rig, tmp_path):
        """The line with Undo goes, as what it says of the clip isn't so any more."""
        class Request:
            def __init__(self, body):
                self.body = body

            async def json(self):
                return self.body
        rig._clip_undo = {"say": "C0004.MP4 stays on the card and isn't copied", "at": time.time(), "back": None}
        assert rig._footage_state()["undo"]
        got = await rig._handle_footage_clip(Request({"do": "take", "id": "1:2"}))
        assert got.status == 200 and json.loads(got.text)["undo"] is None

    def test_both_screens_have_the_button(self):
        """The remote and the prompter's own menu draw what the server says."""
        static = Path(server_module.__file__).parent / "static"
        assert all("r.off" in (static / page).read_text(encoding="utf-8") for page in ("remote.html", "index.html"))
