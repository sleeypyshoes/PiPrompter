"""
The recycle bin, the prompter's half (bin.py): what is deleted is only out of the lists, comes back as it was with what
went with it, and for good means only what this app made or copied in. Everything here is made up.
"""

import json
from pathlib import Path

import pytest

from autocue import bin as recycle
from autocue import server as server_module
from autocue import shoot, suite

A, B = "2026-12-04_10-00-00", "2026-12-04_11-00-00"


@pytest.fixture
async def server(tmp_path, monkeypatch):
    monkeypatch.setattr(server_module, "load_config", dict)
    made = server_module.WebServer(takes_dir=str(tmp_path / "takes"))
    made.said = []

    async def broadcast(message):
        made.said.append(message)
    monkeypatch.setattr(made, "broadcast", broadcast)

    async def body(request):
        return request.data
    monkeypatch.setattr(made, "_recorder_body", body)
    monkeypatch.setattr(made, "_only_studio_here", lambda request: True)
    made.saved_dir.mkdir(parents=True, exist_ok=True)
    return made


def recorded(server, stamp, sid="", clips=("Footage/A Cam/C0001.MP4",)):
    """A recording with its sound, and a shoot folder with clips the app copied in."""
    media = Path(server.media_dir)
    media.mkdir(parents=True, exist_ok=True)
    (media / f"session_{stamp}.json").write_text(json.dumps({"name": f"Take {stamp[-8:]}", "takes": 2, "updated": 1, "masters": [{"seconds": 90}]}))
    (media / f"lines_{stamp}.jsonl").write_text("")
    (media / f"audio_{stamp}").mkdir()
    (media / f"audio_{stamp}" / "run_1.wav").write_bytes(b"s" * 1000)
    server._jobs_state()
    if not sid:
        return None
    root = media / "sessions" / f"{stamp[:10]} {stamp[11:13]}{stamp[14:16]} Take"
    facts = server.pipeline.jobs[stamp]["facts"]
    for clip in clips:
        path = root / clip
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"v" * 5000)
        facts.setdefault("footage", {})[f"{path.parent.name}/{path.name}"] = {"in": path.parent.name, "folder": "", "size": 5000}
    (root / shoot.NAME).write_text(json.dumps({"format": "shoot", "version": 1, "id": sid, "name": "Take"}))
    (root / "Misc" / "Session").mkdir(parents=True)
    (root / "Misc" / "Session" / f"session_{stamp}.json").write_text("{}")
    (root / "XML").mkdir()
    (root / "XML" / "Take.xml").write_text("<xmeml/>")
    facts["shoot"] = str(root)
    return root


def everything(server):
    return {p: p.stat().st_mtime_ns for p in Path(server.media_dir).rglob("*") if p.is_file() and p.name not in ("jobs.json", "bin.json", "projects.json", "projects.last.json")}


class Asks:
    """What Studio on this computer sends."""

    def __init__(self, **data):
        self.data = data


def listed(server):
    return [r["stamp"] for r in server.line_check.recordings()], [j["stamp"] for j in server._jobs_state()["jobs"]]


def script(server, name, pid="", words="# Hello"):
    (server.saved_dir / name).write_text(words, encoding="utf-8")
    if pid:
        server.projects.put_script({"filename": name, "source": "saved"}, pid)
    return server.saved_dir / name


def project(pid, name, parts):
    return {"id": pid, "name": name, "parts": parts}


def part(pid, name=None, script=None):
    return {"id": pid, "name": name or pid, "kind": "camera", "script": {"title": script, "filename": script, "source": "saved"} if script else None}


async def says(server, *projects, **told):
    await server._studio_said({"projects": list(projects), "filming": None, "bin": {"recordings": {}, "projects": [], "parts": [], **told}})


class TestARecording:
    async def test_it_is_hidden_and_no_file_is_touched(self, server):
        """Deleted on the prompter with Studio closed: out of every list, exactly where it was, and kept over a restart."""
        recorded(server, A, "shoot-a")
        recorded(server, B)
        was = everything(server)
        await server._on_delete_recording_message(None, {"stamp": A})
        assert listed(server) == ([B], [B]) and everything(server) == was
        assert A in server.pipeline.jobs                # what is known of it is kept for when it comes back
        assert recycle.Bin.gone(server.bin, A) and json.loads((Path(server.takes_dir) / "bin.json").read_text())["recordings"][A]["state"] == "deleted"

    async def test_studio_keeps_it_when_it_is_there(self, server, monkeypatch):
        """Studio is asked, by the id the whole suite knows; and what it says of others is hidden here too."""
        recorded(server, A, "shoot-a")
        recorded(server, B, "shoot-b")
        asked = []

        async def ask(path, send=None):
            asked.append((path, send))
            return {}, ""
        monkeypatch.setattr(suite, "ask_studio", ask)
        await server._on_delete_recording_message(None, {"stamp": A})
        assert asked == [("recordings/shoot-a/bin", {"do": "delete"})] and listed(server)[0] == [B]
        await says(server, recordings={"shoot-a": "deleted", "shoot-b": "archived"})
        assert listed(server) == ([], [])
        await says(server, recordings={"shoot-a": "deleted"})
        assert listed(server) == ([B], [B])

    async def test_an_older_studio_changes_nothing(self, server):
        recorded(server, A, "shoot-a")
        await server._on_delete_recording_message(None, {"stamp": A})
        await server._studio_said({"projects": [], "filming": None})
        assert listed(server)[0] == []

    async def test_no_work_is_done_for_it(self, server):
        recorded(server, A, "shoot-a")
        server.pipeline.register("deliver", None)
        server.pipeline.jobs[A]["stages"]["conform"]["state"] = "done"
        server.pipeline.jobs[A]["stages"]["ingest"]["state"] = "done"
        await says(server, recordings={"shoot-a": "deleted"})
        server.pipeline.jobs[A]["stages"]["deliver"]["asked"] = True
        assert server.pipeline._next() == ()

    async def test_no_clips_are_copied_and_no_computer_is_offered_it(self, server):
        """A card with its clips asks for nothing, storage says where it is, and no other computer or device is given it."""
        recorded(server, A, "shoot-a")
        server.footage.wanted = lambda stamp, card: [stamp]
        server.footage.cards["x"] = {"state": "ready"}
        server.footage.refresh = None
        server.pipeline.register("ingest", None)
        await says(server, recordings={"shoot-a": "deleted"})
        assert server.footage.queue("x") == [] and server._handover_raw() == [] and server._cloud_raw() == []
        assert [r["bin"] for p in server._storage_state()["places"] for r in p["recordings"]] == ["deleted"]
        await says(server, recordings={})
        assert server.footage.queue("x") == [A]

    async def test_undo(self, server, monkeypatch):
        """Studio is asked if Studio keeps it; and one that isn't in the bin says so."""
        recorded(server, A, "shoot-a")
        recorded(server, B)
        asked = []

        async def ask(path, send=None):
            asked.append(send["do"])
            return {}, ""
        monkeypatch.setattr(suite, "ask_studio", ask)
        for stamp in (A, B):
            await server._on_delete_recording_message(None, {"stamp": stamp})
        assert listed(server)[0] == []
        for stamp in (A, B):
            await server._on_restore_recording_message(None, {"stamp": stamp})
        assert sorted(listed(server)[0]) == [A, B] and asked == ["delete", "restore"]
        await server._on_restore_recording_message(None, {"stamp": A})
        assert "isn't in the recycle bin" in server.said[-1]["message"]

    async def test_making_room_never_takes_its_sound(self, server):
        recorded(server, A)
        await server.bin.put_recording(A, recycle.ARCHIVED)
        assert A in server.line_check.held()


class TestForGood:
    async def test_only_what_the_app_put_there_goes(self, server):
        """A Premiere project and a file somebody added stay where they are, and are said."""
        root = recorded(server, A, "shoot-a")
        (root / "Premiere").mkdir()
        (root / "Premiere" / "My edit.prproj").write_text("work")
        (root / "Footage" / "A Cam" / "from my phone.mov").write_bytes(b"mine")
        await says(server, recordings={"shoot-a": "deleted"})
        out = await server.bin.for_good("recording", "shoot-a")
        assert out["left"] == ["Footage/A Cam/from my phone.mov", "Premiere/My edit.prproj"] and out["folder"] == str(root)
        assert out["freed"] >= 6000 and not (root / "Footage/A Cam/C0001.MP4").exists() and not (root / "XML").exists()
        assert (root / shoot.NAME).is_file()            # so that it is still known as the one that was deleted
        assert not list(Path(server.media_dir).glob(f"*{A}*"))

    async def test_with_nothing_else_there_the_folder_goes(self, server):
        root = recorded(server, A, "shoot-a")
        other = recorded(server, B, "shoot-b")
        was = {p for p in everything(server) if other in p.parents or B in str(p)}
        await says(server, recordings={"shoot-a": "deleted"})
        out = await server.bin.for_good("recording", "shoot-a")
        assert out["left"] == [] and not root.exists() and was <= set(everything(server))

    async def test_never_one_that_isnt_in_the_bin(self, server):
        """Not one that is in the lists, nor one in the Archive."""
        recorded(server, A, "shoot-a")
        was = everything(server)
        with pytest.raises(recycle.Refused):
            await server.bin.for_good("recording", "shoot-a")
        await says(server, recordings={"shoot-a": "archived"})
        with pytest.raises(recycle.Refused):
            await server.bin.for_good("recording", "shoot-a")
        assert everything(server) == was

    async def test_a_whole_editors_package_stays(self, tmp_path):
        """A Final Cut project is a folder: nothing in it is taken for one of ours."""
        root = tmp_path / "s"
        (root / "Edit.fcpxmld").mkdir(parents=True)
        (root / "Edit.fcpxmld" / "Info.fcpxml").write_text("x")
        assert recycle.for_good(root, set()) == (0, ["Edit.fcpxmld/Info.fcpxml"])


class TestScripts:
    async def test_there_and_back(self, server):
        pid = server.projects.make("Bikes")
        file = script(server, "One.md", pid, "# One\n\nHello.")
        bid = await server.put_script_away("One.md")
        assert not file.exists() and [i["name"] for i in server.bin.listed()] == ["One"]
        server.deleted_scripts.clear()                  # as after a restart
        ref = await server.bin.restore_script(bid)
        assert file.read_text(encoding="utf-8") == "# One\n\nHello." and server.projects.of_script(ref) == pid and server.bin.listed() == []

    async def test_an_archived_one_isnt_deleted_for_good(self, server):
        script(server, "One.md")
        bid = await server.put_script_away("One.md", recycle.ARCHIVED)
        with pytest.raises(recycle.Refused):
            await server.bin.for_good("script", bid)
        assert server.bin.listed()[0]["state"] == "archived"


class TestAProjectOfStudios:
    async def test_its_scripts_go_and_come_back(self, server):
        """But for one that a part of another project uses."""
        one, two = project("p1", "Pizza facts", [part("x1", script="Dough.md")]), project("p2", "Bikes", [part("x2", script="Shared.md")])
        await says(server, one, two)
        pid = server.projects.by_studio("p1")["id"]
        for name in ("Dough.md", "Notes.md", "Shared.md"):
            script(server, name, pid if name != "Dough.md" else "")
        script(server, "Mine.md")
        assert server.bin.goes_with(pid) == ["Dough.md", "Notes.md"]
        await says(server, two, projects=["p1"])
        assert server.projects.by_studio("p1") is None and sorted(p.name for p in server.saved_dir.glob("*.md")) == ["Mine.md", "Shared.md"]
        assert server.bin.listed() == []                # Studio lists the project itself
        await says(server, two, projects=["p1"])        # told again: nothing more happens
        await says(server, one, two)
        assert sorted(p.name for p in server.saved_dir.glob("*.md")) == ["Dough.md", "Mine.md", "Notes.md", "Shared.md"]
        assert server.projects.by_studio("p1")["id"] == pid and server.projects.of_script({"filename": "Notes.md", "source": "saved"}) == pid
        assert server.bin.data["scripts"] == {} == server.bin.data["projects"]

    async def test_a_part_takes_its_script_and_brings_it_back(self, server):
        await says(server, project("p1", "Pizza", [part("x1", script="Dough.md"), part("x2")]))
        script(server, "Dough.md", server.projects.by_studio("p1")["id"])
        gone = {"id": "x1", "script": {"filename": "Dough.md", "source": "saved"}}
        await says(server, project("p1", "Pizza", [part("x2")]), parts=[gone])
        assert not (server.saved_dir / "Dough.md").exists()
        await says(server, project("p1", "Pizza", [part("x1", script="Dough.md"), part("x2")]))
        assert (server.saved_dir / "Dough.md").exists()

    async def test_only_gone_from_the_list_deletes_no_script(self, server):
        """Nothing goes unless Studio says that it was deleted."""
        await says(server, project("p1", "Pizza", [part("x1", script="Dough.md")]))
        script(server, "Dough.md", server.projects.by_studio("p1")["id"])
        await says(server)
        assert (server.saved_dir / "Dough.md").exists() and server.projects.named("Pizza") is not None


class TestAProjectThatIsOnlyHere:
    async def test_all_of_it_goes_and_comes_back(self, server):
        pid = server.projects.make("Old one")
        recorded(server, A)
        recorded(server, B)
        server.projects.put_recording(A, pid)
        script(server, "Old.md", pid)
        was = everything(server)
        said = await server.bin.delete_project(pid)
        assert (said["scripts"], said["recordings"]) == (1, 1) and listed(server)[0] == [B] and not (server.saved_dir / "Old.md").exists()
        item, = server.bin.listed()
        assert (item["kind"], item["name"], item["recordings"], item["scripts"], item["seconds"]) == ("project", "Old one", 1, 1, 90)
        await server.bin.restore_project(pid)
        assert sorted(listed(server)[0]) == [A, B] and server.projects.of_recording(A) == pid and (server.saved_dir / "Old.md").exists()
        assert set(was) <= set(everything(server)) and server.bin.listed() == []

    async def test_for_good(self, server):
        pid = server.projects.make("Old one")
        recorded(server, A)
        recorded(server, B)
        server.projects.put_recording(A, pid)
        script(server, "Old.md", pid)
        await server.bin.delete_project(pid)
        await server.bin.for_good("project", pid)
        assert not list(Path(server.media_dir).glob(f"*{A}*")) and listed(server)[0] == [B]
        assert server.bin.listed() == [] and not list((Path(server.takes_dir) / recycle.SCRIPTS).glob("*"))


class TestARecordingStudioDoesNotKnow:
    """Studio asks here for a recording that isn't in its own list."""

    async def test_deleted_archived_and_restored(self, server):
        """It is hidden, its files stay, and it comes back"""
        recorded(server, A)
        was = everything(server)
        for do, state in ("delete", "deleted"), ("archive", "archived"):
            answer = await server.bin._handle_do(Asks(do=do, kind="recording", id=A))
            assert answer.status == 200 and listed(server)[0] == [] and server.bin.listed()[0]["state"] == state
            assert set(was) <= set(everything(server))
            assert (await server.bin._handle_do(Asks(do="restore", kind="recording", id=A))).status == 200
            assert listed(server)[0] == [A] and server.bin.listed() == []

    async def test_one_with_no_job_yet(self, server):
        """Straight after filming, or after a restart, before any screen has asked for the list"""
        recorded(server, A)
        server.pipeline.jobs.clear()
        said = json.loads((await server.bin._handle_about(Asks(recordings=[A]))).text)
        assert said["recordings"][A]["bytes"] == 1000
        server.pipeline.jobs.clear()
        assert (await server.bin._handle_do(Asks(do="delete", kind="recording", id=A))).status == 200

    async def test_not_while_it_is_worked_on(self, server, monkeypatch):
        """One that is at work is refused, and stays in the list"""
        recorded(server, A)
        monkeypatch.setattr(server.pipeline, "at_work", lambda stamp: True)
        assert (await server.bin._handle_do(Asks(do="delete", kind="recording", id=A))).status == 409
        assert server.bin.listed() == []

    async def test_what_goes_with_a_project_that_is_only_here(self, server):
        """Studio is told its recordings and its scripts"""
        pid = server.projects.make("Old one")
        recorded(server, A)
        recorded(server, B)
        server.projects.put_recording(A, pid)
        script(server, "Old.md", pid)
        said = json.loads((await server.bin._handle_about(Asks(projects=[pid]))).text)
        assert list(said["recordings"]) == [A] and len(said["scripts"]) == 1
