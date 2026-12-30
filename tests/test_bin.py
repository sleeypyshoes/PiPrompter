"""
The recycle bin, the prompter's half (bin.py): what is deleted is only out of the lists, comes back as it was with what
went with it, and for good means only what this app made or copied in. Everything here is made up.
"""

import asyncio
import gzip
import hashlib
import json
import time
from pathlib import Path

import pytest

from autocue import bin as recycle
from autocue import leftovers, projectfolder, shoot, suite
from autocue import server as server_module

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


class TestWorkInHand:
    """What is queued or being done for a recording never stops it being deleted (Suhail, 29 Dec 2026: "Pizza Facts")."""

    async def test_an_archived_one_with_work_queued_can_be_deleted_for_good(self, server):
        """The queue passes by one that is out of the lists, so what was asked for it before would have held it for ever"""
        root = recorded(server, A, "shoot-a")
        server.pipeline.jobs[A]["stages"]["conform"].update(state="waiting", asked=True)
        await says(server, recordings={"shoot-a": "archived"})
        assert not server.pipeline.at_work(A) and A not in server.pipeline.unfinished()
        about = json.loads((await server.bin._handle_about(Asks(recordings=["shoot-a"]))).text)["recordings"]["shoot-a"]
        assert (about["busy"], about["doing"], about["recording"]) == (False, "", False)
        await says(server, recordings={"shoot-a": "deleted"})
        assert (await server.bin.for_good("recording", "shoot-a"))["left"] == [] and not root.exists()

    async def test_one_waiting_behind_something_that_failed_isnt_busy(self, server):
        """Nothing is being done, so nothing is said to be"""
        recorded(server, A, "shoot-a")
        stages = server.pipeline.jobs[A]["stages"]
        stages["ingest"].update(state="failed", asked=True)
        stages["conform"].update(state="waiting", asked=True)
        assert server.pipeline.doing(A) == "" and not server.bin._about(A)["busy"]

    async def test_the_piece_in_hand_stops_and_carries_on_once_restored(self, server):
        """It is said what is being done and how far it is; the work stops, and goes again after a restore"""
        recorded(server, A, "shoot-a")
        queue, begun, stopped = server.pipeline, [], []

        async def conform(job, q):
            begun.append(job["stamp"])
            q.report(job, "conform", 0.4)
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                stopped.append(job["stamp"])
                raise
        queue.poll = 0.01
        for stage in ("clean", "enhance", "ingest"):
            queue.jobs[A]["stages"][stage]["state"] = "done"
        queue.register("conform", conform)
        queue.start()
        try:
            queue.ask(A, "conform")
            for _ in range(300):
                if begun:
                    break
                await asyncio.sleep(0.01)
            assert server.bin._about(A)["doing"] == "Its edit is being made (40% done)" and server.bin._about(A)["busy"]
            await says(server, recordings={"shoot-a": "deleted"})
            assert stopped == [A] and queue.doing(A) == ""
            queue._wake.set()
            await asyncio.sleep(0.05)
            assert begun == [A]
            await says(server, recordings={})
            queue._wake.set()
            for _ in range(300):
                if len(begun) > 1:
                    break
                await asyncio.sleep(0.01)
            assert begun == [A, A]
        finally:
            await queue.stop()


def blank(where, year=2027):
    """A Premiere project as AnySync makes it, with nothing in it."""
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_bytes((Path(__file__).parent / "data" / f"blank-premiere-{year}.prproj").read_bytes())
    return where


def moved(server, root, to):
    """A recording's folder in a part of a project of Studio's, as it is when it was filmed for one."""
    to.parent.mkdir(parents=True, exist_ok=True)
    root.rename(to)
    server.pipeline.jobs[A]["facts"]["shoot"] = str(to)
    return to


class TestNoFolderLeftBehind:
    """Deleting permanently clears what the apps made, and only that (Suhail, 29 Dec 2026)."""

    async def test_an_editors_folders_nobody_used(self, server):
        """The folder that was left: AnySync's note for Resolve, and a Premiere project nobody has saved"""
        root = recorded(server, A, "shoot-a")
        blank(root / "Premiere" / "Take.prproj", 2026)
        blank(root / "Premiere" / "Take 2.prproj")
        (root / "DaVinci Resolve").mkdir()
        (root / "DaVinci Resolve" / "HOW TO OPEN IN RESOLVE.txt").write_text("Opening")
        (root / "Final Cut Pro").mkdir()
        (root / "Footage" / "Thumbs.db").write_bytes(b"x")
        await says(server, recordings={"shoot-a": "deleted"})
        out = await server.bin.for_good("recording", "shoot-a")
        assert out["left"] == [] and out["folder"] == "" and not root.exists()

    async def test_a_filled_project_goes_only_as_it_was_made(self, tmp_path):
        """AnySync notes the sum of a project it filled: one saved since has another, and is somebody's work"""
        for name, saved in ("a", False), ("b", True):
            root = tmp_path / name
            (root / "Misc" / "AnySync").mkdir(parents=True)
            (root / "Premiere").mkdir()
            (root / "Premiere" / "Take.prproj").write_bytes(b"filled")
            (root / "Misc" / "AnySync" / "made.json").write_text(json.dumps({"format": "made", "version": 1, "projects": [
                {"file": "Take.prproj", "sha256": hashlib.sha256(b"filled").hexdigest()}]}))
            if saved:
                (root / "Premiere" / "Take.prproj").write_bytes(b"cut by hand")
            assert recycle.for_good(root, set())[1] == (["Premiere/Take.prproj"] if saved else []) and root.exists() is saved

    async def test_one_open_in_premiere_stays(self, tmp_path):
        """Premiere's own lock beside it says so"""
        project = blank(tmp_path / "s" / "Premiere" / "Take.prproj")
        project.with_suffix(".prlock").write_text("")
        assert "Premiere/Take.prproj" in recycle.for_good(tmp_path / "s", set())[1] and project.exists()

    async def test_one_that_cant_be_removed_stays_in_the_bin(self, server, monkeypatch):
        """Windows won't remove a file another app has open: it is said, and can be deleted again after"""
        root = recorded(server, A, "shoot-a")
        await says(server, recordings={"shoot-a": "deleted"})
        unlink = Path.unlink

        def held(self, missing_ok=False):
            if self.name == "C0001.MP4":
                raise PermissionError(13, "in use")
            unlink(self, missing_ok)
        monkeypatch.setattr(Path, "unlink", held)
        with pytest.raises(recycle.Refused, match="C0001.MP4 couldn’t be removed"):
            await server.bin.for_good("recording", "shoot-a")
        monkeypatch.setattr(Path, "unlink", unlink)
        assert (root / shoot.NAME).is_file() and server.bin.gone(A)
        assert (await server.bin.for_good("recording", "shoot-a"))["left"] == [] and not root.exists()

    async def test_the_parts_folder_and_its_cut_go_too(self, server):
        """The cut at the top of the project is this recording's; a cut that was changed and the project itself stay"""
        root = recorded(server, A, "shoot-a")
        project = Path(server.media_dir) / "Projects" / "Bikes"
        part = project / "Recordings" / "1 Intro"
        root = moved(server, root, part / "Take 1 (4 Dec 2026)")
        (project / "project.json").write_text(json.dumps({"format": "project", "version": 1, "id": "p1", "name": "Bikes"}))
        (part / "part.json").write_text(json.dumps({"format": "part", "version": 1, "project": "p1", "id": "x1", "name": "Intro"}))
        (root / "Misc" / "AnySync").mkdir()
        (root / "Misc" / "AnySync" / "cut.json").write_text(json.dumps({"format": "cut", "version": 1, "name": "1 Intro"}))
        blank(project / "Premiere" / "1 Intro.prproj")
        for folder, name, text in ("DaVinci Resolve", "1 Intro.xml", "<xmeml/>"), ("Final Cut Pro", "1 Intro.fcpxml", "changed"):
            (project / folder).mkdir()
            (project / folder / name).write_text(text)
        await says(server, recordings={"shoot-a": "deleted"})
        await server.bin.for_good("recording", "shoot-a")
        assert sorted(p.relative_to(project).as_posix() for p in project.rglob("*")) == ["Final Cut Pro", "Final Cut Pro/1 Intro.fcpxml", "project.json"]

    async def test_a_cut_made_beside_an_empty_one_goes_too(self, server):
        """AnySync puts it there with a number; the empty one somebody saved, and another part's project, stay"""
        project = Path(server.media_dir) / "Projects" / "Bikes"
        part = project / "Recordings" / "1 Intro"
        root = moved(server, recorded(server, A, "shoot-a"), part / "Take 1 (4 Dec 2026)")
        (project / "project.json").write_text(json.dumps({"format": "project", "version": 1, "id": "p1", "name": "Bikes"}))
        (part / "part.json").write_text(json.dumps({"format": "part", "version": 1, "project": "p1", "id": "x1", "name": "Intro"}))
        (project / "Premiere").mkdir()
        (project / "Premiere" / "1 Intro.prproj").write_bytes(gzip.compress(b"<saved/>"))
        (project / "Premiere" / "1 Intro 2.prproj").write_bytes(b"filled")
        blank(project / "Premiere" / "1 Intro 3.prproj")
        note = root / "Misc" / "AnySync"
        note.mkdir()
        (note / "cut.json").write_text(json.dumps({"format": "cut", "version": 1, "name": "1 Intro"}))
        (note / "made.json").write_text(json.dumps({"format": "made", "version": 1, "projects": [
            {"file": "1 Intro 2.prproj", "sha256": hashlib.sha256(b"filled").hexdigest()}]}))
        await says(server, recordings={"shoot-a": "deleted"})
        await server.bin.for_good("recording", "shoot-a")
        assert sorted(p.name for p in (project / "Premiere").iterdir()) == ["1 Intro 3.prproj", "1 Intro.prproj"]

    async def test_a_part_with_another_recording_stays(self, server):
        """Only a folder with nothing else in it goes"""
        project = Path(server.media_dir) / "Projects" / "Bikes"
        root = moved(server, recorded(server, A, "shoot-a"), project / "Unsorted" / "One")
        (project / "project.json").write_text(json.dumps({"format": "project", "version": 1, "id": "p1", "name": "Bikes"}))
        (project / "Unsorted" / "Two").mkdir()
        (project / "Unsorted" / "Two" / "C1.mp4").write_bytes(b"x")
        await says(server, recordings={"shoot-a": "deleted"})
        await server.bin.for_good("recording", "shoot-a")
        assert not root.exists() and (project / "Unsorted" / "Two" / "C1.mp4").exists()

    def whole(self, tmp_path):
        """A project's folder with only what the apps make in it, and what a recording deleted before left behind."""
        project = tmp_path / "Bikes"
        (project / "Edit").mkdir(parents=True)
        (project / "Scripts").mkdir()
        (project / "project.json").write_text(json.dumps({"format": "project", "version": 1, "id": "p1", "name": "Bikes"}))
        (project / "Edit" / "Bikes.xml").write_text("<xmeml/>")
        source = tmp_path / "One.md"
        source.write_text("# One")
        copy = project / "Scripts" / "One.md"
        copy.write_text("# One")
        projectfolder.follows(project, "one", copy, source)
        blank(project / "Unsorted" / "Old" / "Premiere" / "Old.prproj")
        (project / "Unsorted" / "Old" / "shoot.json").write_text("{}")
        return project

    def test_a_projects_folder(self, tmp_path):
        """With nothing of anybody's in it, all of it goes"""
        project = self.whole(tmp_path)
        assert leftovers.project_for_good(project) == [] and not project.exists()

    @pytest.mark.parametrize("theirs", ["notes.txt", "Edit/My own.xml", "Scripts/Mine.md", "Unsorted/Old/Misc/Session/session_x.json", "Finished/Bikes.mp4"])
    def test_a_projects_folder_with_something_of_theirs(self, tmp_path, theirs):
        """One such file, and nothing in the folder is touched"""
        project = self.whole(tmp_path)
        (project / theirs).parent.mkdir(parents=True, exist_ok=True)
        (project / theirs).write_text("mine")
        was = sorted(project.rglob("*"))
        assert leftovers.project_for_good(project) == [project / theirs] and sorted(project.rglob("*")) == was

    def test_a_script_changed_in_the_folder_is_theirs(self, tmp_path):
        """The copy is known by its size and time"""
        project = self.whole(tmp_path)
        (project / "Scripts" / "One.md").write_text("# One, and more")
        assert leftovers.project_for_good(project) == [project / "Scripts" / "One.md"]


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

    async def test_not_while_it_is_recorded(self, server, monkeypatch):
        """The one being recorded this moment is refused, and stays in the list"""
        recorded(server, A)
        monkeypatch.setattr(server.bin, "_now", lambda stamp: True)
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


class TestOneStudioDoesNotKnow:
    """A recording with no shoot folder has no id to be told of by."""

    async def test_its_folder_is_not_looked_for_at_every_look(self, server, monkeypatch):
        """Once, and then not for a while; at once when Studio says anything new."""
        recorded(server, A)
        server.bin.data["told"] = {"other": "deleted"}
        looked = []
        monkeypatch.setattr(server.shoots, "root", lambda stamp: looked.append(stamp))
        assert [server.bin.gone(A) for _ in range(5)] == [False] * 5 and looked == [A]
        server.bin._none.clear()
        assert not server.bin.gone(A) and looked == [A, A]


class TestTheStoragePageIsLight:
    """The Storage page asks every few seconds; reading every recording each time kept a Pi busy (29 Dec 2026)."""

    async def test_many_askers_share_one_look(self, server, monkeypatch):
        """Asked again while it looks, and just after a look that took long: the recordings are read once."""
        looks = []

        def slow():
            looks.append(1)
            time.sleep(0.2)
            return {"places": [], "prompting": False}
        monkeypatch.setattr(server, "_storage_state", slow)
        await asyncio.gather(*(server._storage_looked() for _ in range(4)))
        await server._storage_looked()
        assert len(looks) == 1

    async def test_a_change_is_looked_at_again(self, server, monkeypatch):
        """What was cleared or binned shows at once, also when a look was under way."""
        looks = []

        def slow():
            looks.append(1)
            time.sleep(0.2)
            return {"places": [], "look": len(looks)}
        monkeypatch.setattr(server, "_storage_state", slow)
        first = asyncio.ensure_future(server._storage_looked())
        await asyncio.sleep(0.05)
        server._storage_changed()
        assert (await server._storage_looked())["look"] == 2
        await first
        assert (await server._storage_looked())["look"] == 2, "the older look doesn't take its place"
        server.bin._save()
        assert (await server._storage_looked())["look"] == 3
