# ruff: noqa: F811
"""
A whole project fetched from another machine when Studio's Fetch button is pressed: its finished recordings, the
copies of its scripts and its Ready to edit, into the project's own folder here, and the scripts into this
prompter's own.
"""

import asyncio
import json
import time
from pathlib import Path

import pytest
from aiohttp import web

from autocue import fetching, handover, projectfolder
from autocue.conform import pull

from .test_project_between_machines import off_thread, prompter  # noqa: F401

STUDIO = [{"id": "s1", "name": "Potato history", "parts": [{"id": "p1", "name": "Intro"}, {"id": "p2", "name": "The famine"}]}]


def beside(server, scripts=(("Intro.md", "# Intro\n\nHello, potatoes.\n"),), edit=True) -> Path:
    """The project's folder on the giving machine, with copies of its scripts and a Ready to edit."""
    folder = projectfolder.project_dir(Path(server.media_dir), "s1")
    for name, text in scripts:
        (folder / "Scripts").mkdir(exist_ok=True)
        (folder / "Scripts" / name).write_text(text, encoding="utf-8")
    if scripts:
        (folder / "Scripts" / "scripts.json").write_text('{"format": "scripts", "version": 1, "files": {}}')
    if edit:
        (folder / "Edit").mkdir(exist_ok=True)
        (folder / "Edit" / "Potato history.xml").write_text("<xmeml/>")
    return folder


class TestWhatAProjectHasBesideItsRecordings:
    async def test_its_scripts_and_its_edit_are_listed(self, prompter):
        """But not the note of which copy follows which script, which is the giving machine's own."""
        pi, server = prompter
        beside(server)
        said = await off_thread(lambda: pull.asked(pi))
        assert said["projects"] == [{"id": "s1", "name": "Potato history", "folder": "Potato history", "files": [
            {"path": "Scripts/Intro.md", "size": 26}, {"path": "Edit/Potato history.xml", "size": 8}]}]

    def test_a_project_with_neither_is_listed_with_no_files(self, tmp_path):
        """So that a computer can tell the project is there."""
        projectfolder.home(tmp_path, {"project": "s1", "part": "p1", "project_name": "Potato history", "part_name": "Intro"}, 1)
        assert handover.extras(tmp_path) == [{"id": "s1", "name": "Potato history", "folder": "Potato history", "files": []}]

    def test_no_projects_folder_is_no_projects(self, tmp_path):
        assert handover.extras(tmp_path) == []

    @pytest.mark.parametrize("wanted", ["Scripts/scripts.json", "project.json", "../project.json", "Scripts/../project.json", "1 Intro/part.json", ""])
    async def test_only_a_listed_file_is_ever_given(self, prompter, wanted):
        """Nothing else in the folder, and nothing outside it."""
        pi, server = prompter
        beside(server)
        assert handover.find_extra(Path(server.media_dir), "s1", wanted) is None
        assert handover.find_extra(Path(server.media_dir), "other", "Scripts/Intro.md") is None
        assert handover.find_extra(Path(server.media_dir), "s1", "Scripts/Intro.md").name == "Intro.md"

    async def test_a_prompter_that_sends_to_no_computer_gives_none_of_it(self, prompter):
        """Send to computer switched off covers the scripts too."""
        pi, server = prompter
        beside(server)
        server._handover = handover.settings({"on": False})
        with pytest.raises(OSError):
            await off_thread(lambda: pull.fetch_file(f"{pi}/handover/file?project=s1&path=Scripts/Intro.md", Path(server.media_dir) / "x.md", 26))


class TestTheScriptsAndEditComeWithTheProject:
    async def test_into_the_projects_folder_beside_its_parts(self, prompter, tmp_path):
        pi, server = prompter
        beside(server)
        edits = tmp_path / "Videos"
        await off_thread(lambda: pull.pull_project(pi, edits, "s1", say=lambda line: None))
        assert (edits / "Potato history" / "Scripts" / "Intro.md").read_text() == "# Intro\n\nHello, potatoes.\n"
        assert (edits / "Potato history" / "Edit" / "Potato history.xml").read_text() == "<xmeml/>"
        assert (edits / "Potato history" / "Recordings" / "1 Intro" / "2026-12-26 1000 Intro").is_dir()

    async def test_a_project_with_no_finished_recording_still_brings_its_scripts(self, prompter, tmp_path):
        """Planned and scripted on one machine, filmed on another."""
        pi, server = prompter
        beside(server, edit=False)
        server.pipeline.jobs.clear()
        said = []
        assert await off_thread(lambda: pull.pull_project(pi, tmp_path / "Videos", "Potato history", say=said.append)) == []
        assert (tmp_path / "Videos" / "Potato history" / "Scripts" / "Intro.md").is_file()
        assert said[-1].startswith("No finished session of Potato history")

    async def test_fetched_again_a_script_changed_there_is_brought_up_to_date(self, prompter, tmp_path):
        """When nobody touched it here."""
        pi, server = prompter
        folder = beside(server)
        edits = tmp_path / "Videos"
        await off_thread(lambda: pull.pull_project(pi, edits, "s1", say=lambda line: None))
        (folder / "Scripts" / "Intro.md").write_text("# Intro\n\nA longer hello to all potatoes.\n")
        await off_thread(lambda: pull.pull_project(pi, edits, "s1", say=lambda line: None))
        assert "longer hello" in (edits / "Potato history" / "Scripts" / "Intro.md").read_text()

    async def test_one_changed_here_is_left_alone_and_said(self, prompter, tmp_path):
        """Nothing written on this machine is ever replaced by a fetch."""
        pi, server = prompter
        folder = beside(server)
        edits, said = tmp_path / "Videos", []
        await off_thread(lambda: pull.pull_project(pi, edits, "s1", say=lambda line: None))
        (edits / "Potato history" / "Scripts" / "Intro.md").write_text("mine now")
        (folder / "Scripts" / "Intro.md").write_text("# Intro\n\nTheirs, changed as well.\n")
        await off_thread(lambda: pull.pull_project(pi, edits, "s1", say=said.append))
        assert (edits / "Potato history" / "Scripts" / "Intro.md").read_text() == "mine now"
        assert "  Scripts/Intro.md is different here, and was left as it is." in said

    async def test_one_that_was_here_before_any_fetch_is_left_alone(self, prompter, tmp_path):
        pi, server = prompter
        beside(server)
        edits = tmp_path / "Videos"
        mine = projectfolder.fetched(edits, {"project": {"id": "s1", "name": "Potato history"}, "part": None}, make=True).parent.parent / "Edit" / "Potato history.xml"
        mine.parent.mkdir()
        mine.write_text("<xmeml>my own edit</xmeml>")
        await off_thread(lambda: pull.pull_project(pi, edits, "s1", say=lambda line: None))
        assert mine.read_text() == "<xmeml>my own edit</xmeml>"

    def test_a_path_the_other_machine_makes_up_goes_nowhere(self, tmp_path):
        """Only ever into the project's Scripts and Edit."""
        about = {"id": "s1", "name": "Potato history", "files": [{"path": p, "size": 1} for p in (
            "../up.md", "Scripts/../../up.md", "project.json", "1 Intro/part.json", "Scripts", "Scripts/a\\b.md", "Edit/C:x", "/etc/passwd")]}
        root = pull.pull_extras("http://127.0.0.1:9", tmp_path / "Videos", about, say=lambda line: None)
        assert root == tmp_path / "Videos" / "Potato history" and sorted(p.name for p in root.iterdir()) == ["project.json"]
        assert sorted(p.name for p in tmp_path.iterdir()) == ["Videos"]


class TestAnAddressOnThisNetwork:
    @pytest.mark.parametrize("typed, tidy", [("http://192.168.1.20:8000", "http://192.168.1.20:8000"), ("http://10.42.0.1", "http://10.42.0.1:8000"),
                                             (" http://autocue.local:8000/ ", "http://autocue.local:8000"), ("http://laptop:8001", "http://laptop:8001"),
                                             ("http://127.0.0.1:5", "http://127.0.0.1:5"), ("http://[fe80::1]:8000", "http://[fe80::1]:8000")])
    def test_a_machine_at_home_is_taken(self, typed, tidy):
        assert fetching.near(typed) == tidy

    @pytest.mark.parametrize("typed", ["", None, "https://192.168.1.20:8000", "http://8.8.8.8:8000", "http://example.com:8000", "ftp://10.0.0.1",
                                       "http://user:pw@10.0.0.1:8000", "file:///etc/passwd", "http://", "10.0.0.1:8000", "http://10.0.0.1:port"])
    def test_anywhere_else_is_refused(self, typed):
        """Nothing is fetched from the internet, or over anything but the prompter's own plain address."""
        assert fetching.near(typed) is None


@pytest.fixture
async def laptop(tmp_path, monkeypatch, prompter):
    """A second prompter, on the machine that fetches, which Studio has told of the same project."""
    import autocue.server as srv
    server = srv.WebServer(takes_dir=str(tmp_path / "laptop-takes"), media_dir=str(tmp_path / "laptop"))
    server.saved_dir = tmp_path / "laptop-saved"
    server.saved_dir.mkdir()
    server.projects.from_studio(STUDIO)
    told = []

    async def changed():
        told.append(1)
    monkeypatch.setattr(server, "_scripts_changed", changed)
    app = web.Application()
    app.router.add_get("/fetch", server._handle_fetch)
    app.router.add_post("/fetch", server._handle_fetch)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}", server, told
    await runner.cleanup()


async def fetched(server, pi, project="s1"):
    """Press Fetch and wait for it to end."""
    server.fetching = getattr(server, "fetching", None) or fetching.Fetching(server)
    assert server.fetching.start(pi, project) is None
    until = time.monotonic() + 20
    while server.fetching.state()["going"] and time.monotonic() < until:
        await asyncio.sleep(0.05)
    return server.fetching.state()


class TestFetchPressedInStudio:
    async def test_the_recordings_land_in_this_machines_own_projects_folder(self, prompter, laptop):
        """The same place a recording filmed here would be made, so Studio lists them under the same parts."""
        pi, giver = prompter
        _url, server, _told = laptop
        beside(giver)
        state = await fetched(server, pi)
        assert state["error"] == "" and state["recordings"] == 2 and state["scripts"] == 1
        assert state["said"] == "Fetched: 2 recordings and 1 script."
        home = Path(server.media_dir) / "Projects" / "Potato history"
        assert projectfolder.said(home / "Recordings" / "2 The famine" / "2026-12-27 1402 The famine")["part"]["id"] == "p2"
        assert state["done"] == state["total"] > 0

    async def test_its_scripts_become_this_prompters_in_the_same_project(self, prompter, laptop):
        """Copied into its saved scripts, so they can be opened and edited here."""
        pi, giver = prompter
        _url, server, _told = laptop
        beside(giver)
        await fetched(server, pi)
        mine = server.projects.by_studio("s1")["id"]
        assert [path.name for _key, path in server.projects.scripts_in(mine)] == ["Intro.md"]
        assert (server.saved_dir / "Intro.md").read_text() == "# Intro\n\nHello, potatoes.\n"

    async def test_on_a_machine_that_has_saved_no_script_yet(self, prompter, laptop):
        """Its folder for saved scripts is made."""
        pi, giver = prompter
        _url, server, _told = laptop
        beside(giver)
        server.saved_dir.rmdir()
        state = await fetched(server, pi)
        assert state["error"] == "" and state["scripts"] == 1 and (server.saved_dir / "Intro.md").is_file()

    async def test_fetched_twice_no_script_comes_in_twice(self, prompter, laptop):
        """Nor does this prompter then copy it into the project's folder a second time under another name."""
        pi, giver = prompter
        _url, server, _told = laptop
        beside(giver)
        await fetched(server, pi)
        state = await fetched(server, pi)
        assert state["scripts"] == 0 and sorted(p.name for p in server.saved_dir.iterdir()) == ["Intro.md"]
        server._keep_scripts()
        scripts = Path(server.media_dir) / "Projects" / "Potato history" / "Scripts"
        assert sorted(p.name for p in scripts.iterdir()) == ["Intro.md", "scripts.json"]

    async def test_a_script_of_that_name_already_here_is_left_as_it_is(self, prompter, laptop):
        pi, giver = prompter
        _url, server, _told = laptop
        beside(giver)
        (server.saved_dir / "Intro.md").write_text("my own intro")
        state = await fetched(server, pi)
        assert state["scripts"] == 0 and (server.saved_dir / "Intro.md").read_text() == "my own intro"

    async def test_a_project_studio_hasnt_told_this_prompter_of_keeps_its_scripts_in_its_folder(self, prompter, laptop):
        """They aren't put with no project: they wait in the folder."""
        pi, giver = prompter
        _url, server, _told = laptop
        beside(giver)
        server.projects.from_studio([])
        state = await fetched(server, pi)
        assert state["scripts"] == 0 and state["recordings"] == 2 and not any(server.saved_dir.iterdir())
        assert (Path(server.media_dir) / "Projects" / "Potato history" / "Scripts" / "Intro.md").is_file()

    async def test_nothing_finished_and_nothing_beside_it_is_said_plainly(self, prompter, laptop):
        pi, _giver = prompter
        _url, server, _told = laptop
        state = await fetched(server, pi, "Chips")
        assert state["going"] is False and state["error"].startswith("No finished session of Chips")

    async def test_a_machine_that_isnt_answering_is_said_plainly(self, laptop):
        _url, server, _told = laptop
        state = await fetched(server, "http://127.0.0.1:9")
        assert "Couldn't reach the prompter" in state["error"]

    async def test_over_its_route_it_begins_and_says_how_far_it_is(self, prompter, laptop):
        """And every screen is told of the new scripts once."""
        from aiohttp import ClientSession
        pi, giver = prompter
        url, server, told = laptop
        beside(giver)
        async with ClientSession() as http:
            async with http.post(f"{url}/fetch", json={"from": pi, "project": "s1"}) as r:
                assert r.status == 200 and (await r.json())["going"] is True
            for _ in range(200):
                async with http.get(f"{url}/fetch") as r:
                    state = await r.json()
                if not state["going"]:
                    break
                await asyncio.sleep(0.05)
            assert state["recordings"] == 2 and state["error"] == ""
            async with http.get(f"{url}/fetch") as r:
                await r.json()
            assert told == [1]

    @pytest.mark.parametrize("body, why", [({"from": "http://example.com:8000", "project": "s1"}, "isn't the address of a machine on this network"),
                                           ({"from": "http://10.0.0.9:8000", "project": " "}, "Which project?")])
    async def test_what_cant_begin_is_refused(self, laptop, body, why):
        from aiohttp import ClientSession
        url, _server, _told = laptop
        async with ClientSession() as http, http.post(f"{url}/fetch", json=body) as r:
            assert r.status == 409 and why in (await r.json())["error"]

    async def test_a_second_fetch_waits_for_the_first(self, laptop):
        _url, server, _told = laptop
        server.fetching = fetching.Fetching(server)
        server.fetching._state = {"going": True}
        assert server.fetching.start("http://10.0.0.9:8000", "s1") == "A project is being fetched already"

    def test_before_anything_is_asked_nothing_is_going(self, tmp_path):
        assert fetching.Fetching(object()).state() == {"going": False}

    def test_the_scripts_json_left_by_the_other_machine_is_never_ours(self, tmp_path):
        """What is listed there says which copies this machine made."""
        folder = tmp_path / "Potato history"
        (folder / "Scripts").mkdir(parents=True)
        (folder / "Scripts" / "A.md").write_text("a")
        (folder / "Scripts" / "B (changed here).md").write_text("b")
        assert [p.name for p in projectfolder.fetched_scripts(folder)] == ["A.md"]
        projectfolder.follows(folder, "k1", folder / "Scripts" / "A.md", folder / "Scripts" / "A.md")
        assert projectfolder.fetched_scripts(folder) == [] and json.loads((folder / "Scripts" / "scripts.json").read_text())["files"]["k1"]["name"] == "A.md"
