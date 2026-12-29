"""
A project moves between machines (step 4 of the one projects folder plan). A recording that was filmed into its
project's own folder on the prompter is kept in the same folders on the computer that fetches it, known by the same
ids, so that Studio there lists it under the same project and part.
"""

import asyncio
import json
from pathlib import Path

import pytest
from aiohttp import web

from autocue import projectfolder, suite
from autocue.conform import pull

from .test_handover import XML

FAMINE = {"project": "s1", "part": "p2", "project_name": "Potato history", "part_name": "The famine"}
INTRO = {"project": "s1", "part": "p1", "project_name": "Potato history", "part_name": "Intro"}
HOME = {"project": {"id": "s1", "name": "Potato history", "folder": "Potato history"}, "part": {"id": "p2", "name": "The famine", "folder": "2 The famine"}}


def recording(home: Path, name: str) -> Path:
    """A finished session's folder in a part's folder, as the prompter leaves it."""
    root = home / name
    for inside, body in (("XML/Show - Premiere.xml", XML.encode()), ("Audio/run_01.wav", bytes(40_000)), ("shoot.json", b'{"format": "shoot", "version": 1}')):
        (root / inside).parent.mkdir(parents=True, exist_ok=True)
        (root / inside).write_bytes(body)
    return root


class TestWhatARecordingSaysOfItsPlace:
    def test_its_project_and_part_by_id_and_as_the_folders_are_called(self, tmp_path):
        """Read from the small files above it, whatever the part is called now."""
        root = recording(projectfolder.home(tmp_path, FAMINE, 2), "2026-12-27 1402 The famine")
        assert projectfolder.said(root) == HOME

    def test_one_filmed_with_no_part_chosen_says_only_its_project(self, tmp_path):
        """It is in the project's Unsorted."""
        root = recording(projectfolder.home(tmp_path, {"project": "s1", "project_name": "Potato history"}), "x")
        assert projectfolder.said(root) == {"project": HOME["project"], "part": None}

    def test_one_with_the_sessions_says_nothing(self, tmp_path):
        """Nor does a folder that only looks like a part's."""
        assert projectfolder.said(recording(tmp_path / "sessions", "x")) is None
        assert projectfolder.said(recording(tmp_path / "Projects" / "Potato history" / "Recordings" / "2 The famine", "x")) is None


class TestWhereItIsKeptOnTheOtherMachine:
    def test_the_same_folders_with_the_same_ids(self, tmp_path):
        """Made when it is fetched, so that Studio there knows whose they are."""
        home = projectfolder.fetched(tmp_path, HOME, make=True)
        assert home == tmp_path / "Potato history" / "Recordings" / "2 The famine"
        assert json.loads((home.parent.parent / "project.json").read_text())["id"] == "s1"
        assert json.loads((home / "part.json").read_text()) == {"format": "part", "version": 1, "project": "s1", "id": "p2", "name": "The famine"}

    def test_asked_before_anything_is_fetched_it_makes_nothing(self, tmp_path):
        """Only where it would go."""
        assert projectfolder.fetched(tmp_path, HOME) == tmp_path / "Potato history" / "Recordings" / "2 The famine" and not any(tmp_path.iterdir())

    def test_folders_renamed_here_are_still_found_by_id(self, tmp_path):
        """And nothing second is made."""
        home = projectfolder.fetched(tmp_path, HOME, make=True)
        home.rename(home.parent / "Famine, the")
        (tmp_path / "Potato history").rename(tmp_path / "Spuds")
        assert projectfolder.fetched(tmp_path, HOME, make=True) == tmp_path / "Spuds" / "Recordings" / "Famine, the"
        assert [p.name for p in tmp_path.iterdir()] == ["Spuds"]

    def test_a_folder_of_that_name_from_an_earlier_version_becomes_the_projects(self, tmp_path):
        """Sessions were fetched straight into a folder called as the project: they stay, and the parts go beside them."""
        (tmp_path / "Potato history" / "2026-12-20 Old session").mkdir(parents=True)
        assert projectfolder.fetched(tmp_path, HOME, make=True) == tmp_path / "Potato history" / "Recordings" / "2 The famine"
        assert (tmp_path / "Potato history" / "2026-12-20 Old session").is_dir()

    def test_another_projects_folder_of_the_same_name_is_left_alone(self, tmp_path):
        """Two projects can be called the same: each has a folder."""
        projectfolder.fetched(tmp_path, {"project": {"id": "other", "name": "Potato history", "folder": "Potato history"}, "part": None}, make=True)
        home = projectfolder.fetched(tmp_path, HOME, make=True)
        assert home.parent.parent.name == "Potato history 2" and json.loads((tmp_path / "Potato history" / "project.json").read_text())["id"] == "other"

    def test_no_part_goes_in_unsorted(self, tmp_path):
        assert projectfolder.fetched(tmp_path, {"project": HOME["project"], "part": None}, make=True) == tmp_path / "Potato history" / "Recordings" / "Not in a part yet"

    @pytest.mark.parametrize("told", [None, "x", {}, {"project": {}}, {"project": {"id": ""}, "part": None}, {"project": {"id": "s1"}, "part": {"id": ""}},
                                      {"project": {"id": "s1", "folder": "../../up"}, "part": {"id": "p", "folder": "..\\x/..:y"}}])
    def test_what_cant_be_gone_by_makes_nothing_outside_the_folder(self, told, tmp_path):
        """What the other machine says is only ever a name for a folder in here."""
        base = tmp_path / "Videos"
        base.mkdir()
        home = projectfolder.fetched(base, told, make=True)
        assert home is None or (base in home.parents and len(home.relative_to(base).parts) == 3 and home.parent.name == "Recordings")
        assert list(tmp_path.iterdir()) == [base]


class TestWhichSessionsAreAProjects:
    FOUND = [{"stamp": "3", "project": "Shed build"}, {"stamp": "2", "project": "Potato history", "home": HOME}, {"stamp": "1", "project": "Potato history"}]

    def test_by_name_capitals_apart_or_by_id_the_oldest_first(self):
        assert [s["stamp"] for s in pull.of_project(self.FOUND, " potato HISTORY ")] == ["1", "2"]
        assert [s["stamp"] for s in pull.of_project(self.FOUND, "s1")] == ["2"]

    def test_no_name_is_no_project(self):
        assert pull.of_project(self.FOUND, " ") == [] and pull.of_project(self.FOUND, "Chips") == []


@pytest.fixture
async def prompter(tmp_path, monkeypatch):
    """The real server's fetching routes on a real port, with a project of two finished recordings and one with the sessions."""
    import autocue.server as srv
    monkeypatch.setattr(srv, "load_config", lambda: {})
    monkeypatch.setattr(srv, "save_config", lambda config: True)
    media = tmp_path / "pi"
    roots = {"2026-12-26_10-00-00": recording(projectfolder.home(media, INTRO, 1), "2026-12-26 1000 Intro"),
             "2026-12-27_14-02-00": recording(projectfolder.home(media, FAMINE, 2), "2026-12-27 1402 The famine"),
             "2026-12-27_16-00-00": recording(media / "sessions", "2026-12-27 1600 Shed tour")}
    server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(media))
    server.projects.from_studio([{"id": "s1", "name": "Potato history", "parts": [{"id": "p1", "name": "Intro"}, {"id": "p2", "name": "The famine"}]}])

    def stage(state):
        return {"state": state, "asked": False, "progress": None, "message": ""}
    for stamp, root in roots.items():
        server.pipeline.jobs[stamp] = {"stamp": stamp, "name": root.name[16:], "link": "", "facts": {"session": str(root)},
                                       "stages": {"ingest": stage("done"), "conform": stage("done"), "deliver": stage("waiting")}}
        if "sessions" not in root.parts:
            server.projects.put_recording(stamp, server.projects.by_studio("s1")["id"])
    app = web.Application()
    app.router.add_get("/handover", server._handle_handover)
    app.router.add_get("/handover/file", server._handle_handover_file)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}", server
    await runner.cleanup()


def off_thread(work):
    return asyncio.get_event_loop().run_in_executor(None, work)


class TestAWholeProjectFetched:
    async def test_the_prompter_says_where_each_recording_is_kept(self, prompter):
        """Only for one in a project's folder."""
        pi, _server = prompter
        found = {s["folder"]: s.get("home") for s in await off_thread(lambda: pull.sessions(pi))}
        assert found == {"2026-12-27 1600 Shed tour": None, "2026-12-27 1402 The famine": HOME,
                         "2026-12-26 1000 Intro": {"project": HOME["project"], "part": {"id": "p1", "name": "Intro", "folder": "1 Intro"}}}

    async def test_every_recording_of_it_lands_in_its_parts_folder(self, prompter, tmp_path):
        """And nothing of another project comes with it."""
        pi, _server = prompter
        edits, said = tmp_path / "Videos", []
        made = await off_thread(lambda: pull.pull_project(pi, edits, "potato history", say=said.append))
        assert made == [edits / "Potato history" / "Recordings" / "1 Intro" / "2026-12-26 1000 Intro", edits / "Potato history" / "Recordings" / "2 The famine" / "2026-12-27 1402 The famine"]
        assert all((root / "Audio" / "run_01.wav").stat().st_size == 40_000 and (root / "shoot.json").is_file() for root in made)
        assert projectfolder.said(made[1]) == HOME                              # the same ids here
        assert said[0] == "Potato history: 2 finished sessions on the prompter."
        assert sorted(p.name for p in edits.iterdir()) == ["Potato history"]

    async def test_studio_on_this_computer_is_told_where_to_look(self, prompter, tmp_path):
        """The folder goes on the list Studio looks through, once."""
        pi, _server = prompter
        edits = tmp_path / "Videos"
        await off_thread(lambda: pull.pull_project(pi, edits, "Potato history", say=lambda line: None))
        listed = json.loads((suite.shared_folder() / "shoots.json").read_text())["folders"]
        assert listed.count(str(edits)) == 1

    async def test_fetched_again_nothing_is_copied_or_made_twice(self, prompter, tmp_path):
        """Even with the folders renamed here in between."""
        pi, _server = prompter
        edits, said = tmp_path / "Videos", []
        first = await off_thread(lambda: pull.pull_project(pi, edits, "Potato history", say=lambda line: None))
        assert all(pull.settled(s, edits) for s in pull.of_project(await off_thread(lambda: pull.sessions(pi)), "s1"))
        (edits / "Potato history" / "Recordings" / "2 The famine").rename(edits / "Potato history" / "Recordings" / "Hunger")
        again = await off_thread(lambda: pull.pull_project(pi, edits, "Potato history", say=said.append))
        assert again == [first[0], edits / "Potato history" / "Recordings" / "Hunger" / first[1].name]
        assert said.count("Everything was here already.") == 2 and sorted(p.name for p in (edits / "Potato history" / "Recordings").iterdir()) == ["1 Intro", "Hunger"]

    async def test_two_recordings_called_the_same_each_go_to_their_own_part(self, prompter, tmp_path):
        """Film this pressed twice in a minute with one script: the folders are called the same, the parts are not."""
        pi, server = prompter
        twin = recording(projectfolder.home(Path(server.media_dir), INTRO, 1), "2026-12-27 1402 The famine")
        server.pipeline.jobs["2026-12-27_14-02-30"] = {**server.pipeline.jobs["2026-12-27_14-02-00"], "stamp": "2026-12-27_14-02-30", "facts": {"session": str(twin)}}
        edits = tmp_path / "Videos"
        made = await off_thread(lambda: pull.pull_project(pi, edits, "s1", say=lambda line: None))
        assert sorted(str(m.relative_to(edits / "Potato history" / "Recordings")) for m in made) == [
            "1 Intro/2026-12-26 1000 Intro", "1 Intro/2026-12-27 1402 The famine", "2 The famine/2026-12-27 1402 The famine"]

    async def test_one_fetched_by_an_earlier_version_stays_where_it_is(self, prompter, tmp_path):
        """It was put straight in a folder called as the project: it isn't fetched a second time into its part's."""
        pi, _server = prompter
        edits = tmp_path / "Videos"
        old = edits / "Potato history" / "2026-12-27 1402 The famine"
        old.mkdir(parents=True)
        (old / pull.MARK).write_text("{}")
        made = await off_thread(lambda: pull.pull(pi, edits, "2026-12-27_14-02-00", say=lambda line: None))
        assert made == old and not (edits / "Potato history" / "Recordings" / "2 The famine").exists()

    async def test_a_session_with_the_sessions_is_fetched_as_before(self, prompter, tmp_path):
        """Straight into the folder, and Studio's list is left alone."""
        pi, _server = prompter
        edits = tmp_path / "Videos"
        root = await off_thread(lambda: pull.pull(pi, edits, "2026-12-27_16-00-00", say=lambda line: None))
        assert root == edits / "2026-12-27 1600 Shed tour" and not (suite.shared_folder() / "shoots.json").exists()

    async def test_a_project_with_nothing_finished_is_said_plainly(self, prompter, tmp_path):
        pi, _server = prompter
        with pytest.raises(pull.NothingReady, match="No finished session of Chips"):
            await off_thread(lambda: pull.pull_project(pi, tmp_path / "Videos", "Chips", say=lambda line: None))
        assert not (tmp_path / "Videos").exists()
