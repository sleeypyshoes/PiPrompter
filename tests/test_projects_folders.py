"""
Projects, step 4: a folder for each project on Google Drive and on a computer. A pretend Drive and temporary folders
only. What was sent or fetched keeps its folder, whatever is renamed or moved since; Unsorted goes where it always did.
"""

import contextlib
import json

from autocue.conform import pull
from tests.test_deliver import STAMP, signed_in  # noqa: F401 - the fixture
from tests.test_deliver import rig as rig
from tests.test_recorder import server as server  # noqa: F401 - the fixture

SESSION = "2026-12-04 1000 Camera review"


def there(tool):
    drive = tool / "drive"
    return sorted({p.parent.relative_to(drive).as_posix().split("/" + SESSION)[0] for p in drive.rglob("*.xml")}) if drive.exists() else []


def now(queue, name="Camera review", into=""):
    queue.sync([{"stamp": STAMP, "name": name, "into": into}])
    return queue.jobs[STAMP]


class TestOnDrive:
    async def test_it_goes_in_its_projects_folder(self, rig):
        delivery, queue, tool, _tmp = rig
        signed_in(delivery)
        said = await delivery.work(now(queue, into="Kitchen: build"), queue)
        assert there(tool) == ["Autocue/Kitchen build/Camera review"] and "Autocue/Kitchen build/" in said

    async def test_unsorted_goes_where_it_always_did(self, rig):
        delivery, queue, tool, _tmp = rig
        signed_in(delivery)
        await delivery.work(now(queue), queue)
        assert there(tool) == ["Autocue/Camera review"]

    async def test_moved_or_renamed_since_the_rest_joins_what_was_sent(self, rig):
        delivery, queue, tool, _tmp = rig
        signed_in(delivery)
        job = now(queue, into="Kitchen")
        await delivery.work(job, queue)
        job["stages"]["deliver"]["state"] = "done"
        for into, name in (("Garden", "Camera review"), ("", "Camera review"), ("Garden", "Another name")):
            await delivery.work(now(queue, name, into), queue)
        assert there(tool) == ["Autocue/Kitchen/Camera review"]

    async def test_broken_off_part_way_it_still_keeps_it(self, rig):
        delivery, queue, tool, _tmp = rig
        signed_in(delivery)
        (tool / "fail").touch()
        with contextlib.suppress(RuntimeError):
            await delivery.work(now(queue, into="Kitchen"), queue)
        (tool / "fail").unlink()
        from autocue.pipeline import Pipeline
        again = Pipeline(queue.file.parent)         # and the prompter was restarted
        assert again.jobs[STAMP]["facts"]["under"] == "Kitchen"
        await delivery.work(now(again, into="Garden"), again)
        assert there(tool) == ["Autocue/Kitchen/Camera review"]

    async def test_moved_before_any_of_it_is_sent_it_goes_to_the_new_one(self, rig):
        delivery, queue, tool, _tmp = rig
        signed_in(delivery)
        now(queue, into="Kitchen")
        queue.jobs[STAMP]["stages"]["deliver"]["asked"] = True          # queued, not begun
        await delivery.work(now(queue, into="Garden"), queue)
        assert there(tool) == ["Autocue/Garden/Camera review"]

    async def test_one_sent_before_there_were_projects_stays(self, rig):
        delivery, queue, tool, _tmp = rig
        signed_in(delivery)
        job = queue.jobs[STAMP]
        job["facts"].pop("into", None)              # as an older version left it
        job["link"] = "https://drive.google.com/x"
        await delivery.work(now(queue, into="Kitchen"), queue)
        assert there(tool) == ["Autocue/Camera review"]


class TestTheProjectsFolder:
    def test_a_new_name_keeps_the_folder_and_a_new_project_never_takes_it(self, server):
        p = server.projects
        kitchen = p.make("Kitchen")
        p.rename(kitchen, "Kitchen build")
        other = p.make("Kitchen")
        assert p.folder_of(kitchen) == "Kitchen" and p.folder_of(other) == "Kitchen 2" and p.folder_of("") == p.folder_of("gone") == ""

    def test_every_recording_is_told_its_own(self, server, monkeypatch):
        kitchen = server.projects.make("Kitchen")
        server.projects.put_recording("2026-12-21_10-00-00", kitchen)
        monkeypatch.setattr(server.line_check, "recordings", lambda every=False: [
            {"stamp": s, "name": "x", "project": server.projects.of_recording(s)} for s in ("2026-12-21_10-00-00", "2026-12-21_11-00-00")])
        server._jobs_state()
        assert [server.pipeline.jobs[s]["facts"]["into"] for s in ("2026-12-21_10-00-00", "2026-12-21_11-00-00")] == ["Kitchen", ""]


class TestOnAComputer:
    def test_in_the_projects_folder(self, tmp_path):
        assert pull.place({"folder": SESSION, "project": "Kitchen"}, tmp_path) == tmp_path / "Kitchen" / SESSION
        for none in ({}, {"project": ""}, {"project": None}, {"project": " . "}):       # an older prompter says none
            assert pull.place({"folder": SESSION, **none}, tmp_path) == tmp_path / SESSION
        assert pull.place({"folder": SESSION, "project": "K"}, tmp_path / "not made yet") == tmp_path / "not made yet" / "K" / SESSION

    def test_one_that_is_here_stays_where_it_is(self, tmp_path):
        (tmp_path / "Kitchen" / SESSION).mkdir(parents=True)
        (tmp_path / "Kitchen" / SESSION / pull.MARK).write_text(json.dumps({}), encoding="utf-8")
        assert pull.place({"folder": SESSION, "project": "Garden"}, tmp_path) == tmp_path / "Kitchen" / SESSION
        (tmp_path / SESSION).mkdir()            # fetched before there were projects
        assert pull.place({"folder": SESSION, "project": "Garden"}, tmp_path) == tmp_path / SESSION

    def test_only_ever_one_folder_down(self, tmp_path):
        for bad in ("../../up", "..", "a/b\\c", "C:\\Windows", "/etc", "CON", "nul.txt"):
            where = pull.place({"folder": SESSION, "project": bad}, tmp_path)
            inside = where.relative_to(tmp_path).parts
            assert inside[-1] == SESSION and len(inside) <= 2 and ".." not in inside and inside[0].upper() not in ("CON", "NUL.TXT")

    def test_the_whole_of_one_is_fetched_there_and_not_again(self, tmp_path, monkeypatch):
        session = {"stamp": STAMP, "name": "Camera review", "folder": SESSION, "project": "Kitchen", "bytes": 3, "files": [{"path": "XML/a.txt", "size": 3}]}
        got = []

        def fetch(url, target, size, moved=None):
            got.append(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"abc")
        monkeypatch.setattr(pull, "fetch_file", fetch)
        root = pull.pull("http://127.0.0.1:1", tmp_path, STAMP, lambda s: None, [session])
        assert root == tmp_path / "Kitchen" / SESSION and pull.settled(session, tmp_path) and len(got) == 1
        moved = {**session, "project": "Garden"}
        assert pull.settled(moved, tmp_path) and pull.pull("http://127.0.0.1:1", tmp_path, STAMP, lambda s: None, [moved]) == root and len(got) == 1

    def test_broken_off_it_carries_on_in_the_same_place(self, tmp_path, monkeypatch):
        session = {"stamp": STAMP, "name": "x", "folder": SESSION, "project": "Kitchen", "bytes": 3, "files": [{"path": "a.txt", "size": 3}]}

        def fails(*a, **k):
            raise OSError("gone")
        monkeypatch.setattr(pull, "fetch_file", fails)
        monkeypatch.setattr(pull.time, "sleep", lambda s: None)
        with contextlib.suppress(SystemExit):
            pull.pull("http://127.0.0.1:1", tmp_path, STAMP, lambda s: None, [session])
        assert not pull.settled(session, tmp_path) and pull.place({**session, "project": "Garden"}, tmp_path) == tmp_path / "Kitchen" / SESSION
