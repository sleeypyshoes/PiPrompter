"""An interview by link that Studio makes (interview.py): one call is one recording, in the call's folder and with its name."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from autocue import interview, shootfolder, storage
from tests.test_freestyle_run import Tape, heard
from tests.test_recorder import server as server  # noqa: F401 - the fixture

SAID = [("This is the first thing I said", 1.0), ("And this is the second one", 6.0)]


@pytest.fixture
def folder(tmp_path):
    """The interview's folder, as Studio makes it: with what the guest and the host recorded, and its index."""
    root = tmp_path / "shoots" / "2026-12-28 0405 grapes 2"
    (root / "Guest").mkdir(parents=True)
    (root / "Guest" / "Guest 1.mp4").write_bytes(b"the guest")
    (root / "shoot.json").write_text(json.dumps({"format": "shoot", "version": 1, "id": "i1", "name": "grapes 2", "interview": {"guest": "Alex"},
                                                 "devices": [{"id": "guest", "kind": "camera", "name": "Guest", "folder": "Guest"}]}))
    return root


async def take(server, n, said=SAID, source="interview"):
    """The cameras record and stop, as multicam tells it, with these words said."""
    free, check = server.free, server.line_check
    check.master_kept = None
    server.recorder.record_source = source
    server._recorder_log("multicam", "take_started", id=f"t{n}", live="Wide")
    await free.cameras_recording(True)
    assert free.on
    check.master = tape = Tape(check.audio_dir / f"run_{n:02}_10-00-00.wav", free.mono)
    await free.cameras_recording(False)
    free.wants_heard = False
    free.heard([w for text, at in said for w in heard(text, at, free.mono)], tape)
    check.end_master()
    await asyncio.wait_for(free._task, 10)
    return check.stamp


def about(server, stamp):
    return json.loads((server.line_check.out_dir / f"session_{stamp}.json").read_text(encoding="utf-8"))


class TestOneCallIsOneRecording:
    async def test_record_pressed_twice_carries_it_on(self, server, folder):
        """The same recording, with the call's name, and the start of both takes in it."""
        server.interview = interview.told(None, str(folder), "grapes 2")
        first = await take(server, 1)
        assert await take(server, 2) == first
        said = about(server, first)
        assert said["name"] == "grapes 2" and said["into"] == str(folder)
        assert [e["id"] for e in said["events"] if e["event"] == "take_started"] == ["t1", "t2"]
        assert len(server.line_check.results) == 4 and len(server.free.recent()) == 1

    async def test_so_it_does_when_something_else_was_opened_between(self, server, folder):
        """It is opened again, and the start of the second take isn't lost with what was in hand."""
        server.interview = interview.told(None, str(folder), "grapes 2")
        first = await take(server, 1)
        await server.close_script()
        assert await take(server, 2) == first
        assert [e["id"] for e in about(server, first)["events"] if e["event"] == "take_started"] == ["t1", "t2"]

    async def test_a_take_with_nothing_heard_does_not_stop_the_next(self, server, folder):
        """With no script to go on with there is one more session, still in the call's folder."""
        server.interview = interview.told(None, str(folder), "grapes 2")
        first = await take(server, 1, said=[])
        second = await take(server, 2)
        assert second != first and storage.edit_folder(server.line_check.out_dir, second) == folder

    async def test_cameras_recorded_for_something_else_are_no_part_of_it(self, server, folder):
        """Only what Studio's interview had them record."""
        server.interview = interview.told(None, str(folder), "grapes 2")
        stamp = await take(server, 1, source="ui")
        assert "into" not in about(server, stamp) and about(server, stamp)["name"] != "grapes 2"


class TestItsFolder:
    async def test_the_session_goes_in_and_the_name_and_the_guest_stay(self, server, folder):
        """Whatever the minute it began, and without the folder being renamed."""
        server.interview = interview.told(None, str(folder), "grapes 2")
        out = server.line_check.out_dir
        stamp = await take(server, 1)
        await server.line_check.settled()
        assert shootfolder.make(out, stamp) == folder and folder.is_dir()
        said = json.loads((folder / "shoot.json").read_text(encoding="utf-8"))
        assert said["name"] == "grapes 2" and said["interview"] == {"guest": "Alex"} and said["devices"][0]["id"] == "guest"
        assert said["sessions"] == [f"Misc/Session/session_{stamp}.json"]

    async def test_deleting_the_recording_leaves_what_the_guest_recorded(self, server, folder):
        """That isn't this app's to delete."""
        server.interview = interview.told(None, str(folder), "grapes 2")
        out = server.line_check.out_dir
        stamp = await take(server, 1)
        await server.line_check.settled()
        shootfolder.make(out, stamp)
        storage.clear(out, stamp, "all")
        assert (folder / "Guest" / "Guest 1.mp4").read_bytes() == b"the guest" and not (out / f"session_{stamp}.json").exists()

    def test_a_folder_that_is_gone_is_not_used(self, tmp_path):
        """A drive that isn't plugged in: it is as for any other recording."""
        (tmp_path / "session_2026-12-28_04-05-10.json").write_text(json.dumps({"into": str(tmp_path / "gone")}))
        assert storage.edit_folder(tmp_path, "2026-12-28_04-05-10") is None


class TestStudioSays:
    def test_which_call_it_is(self, folder, tmp_path):
        """Told again of the same call, what was made for it is kept. Nothing: it is over."""
        call = interview.told(None, str(folder), "grapes 2")
        call.stamp = "s"
        assert interview.told(call, str(folder), "") is call and call.name == "grapes 2"
        assert interview.told(call, "", "") is None
        for wrong in (str(tmp_path), "shoots", str(tmp_path / "gone")):
            with pytest.raises(ValueError):
                interview.told(None, wrong, "x")

    async def test_only_studio_can(self, server, folder, monkeypatch):
        """Another page can't have a recording put somewhere."""
        async def asked(_request):
            return {"folder": str(folder), "name": "grapes 2"}
        monkeypatch.setattr(server, "_recorder_body", asked)
        monkeypatch.setattr(server, "_from_studio", lambda _r: False)
        assert (await server._handle_interview(SimpleNamespace())).status == 403 and server.interview is None
        monkeypatch.setattr(server, "_from_studio", lambda _r: True)
        assert (await server._handle_interview(SimpleNamespace())).status == 200 and server.interview.folder == folder
