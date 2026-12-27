"""
The Archive (Suhail, 26 Dec 2026: "With the old projects, maybe they like go in an archive"). The projects the
prompter had before Studio's list arrived are put away once, out of the main list. Nothing in them changes, any
project can be put away or brought back, and the screens show the Archive as a folder of projects that comes last.
"""

import pytest

from autocue.projects import ARCHIVE, Projects

from .test_studio_projects import project


@pytest.fixture
def labels(tmp_path):
    saved = tmp_path / "scripts"
    saved.mkdir()
    return Projects(tmp_path, lambda: {"saved": saved})


def shown(labels):
    return {p["name"]: p["group"] for p in labels.state()["projects"]}


class TestPuttingAway:
    def test_a_project_goes_in_and_comes_back(self, labels):
        """It is shown in the Archive, and back where it was."""
        one = labels.make("Bike review")
        assert labels.put_in_group(one, ARCHIVE)
        assert shown(labels) == {"Bike review": ARCHIVE} and labels.state()["projects"][0]["archived"] is True
        assert labels.put_in_group(one, "")
        assert shown(labels) == {"Bike review": ""} and "archived" not in labels.state()["projects"][0]

    def test_it_comes_back_to_the_folder_it_was_in(self, labels):
        """Its own folder of projects is kept while it is put away."""
        one, clients = labels.make("Bike review"), labels.make_group("Clients")
        labels.put_in_group(one, clients)
        labels.put_in_group(one, ARCHIVE)
        assert shown(labels) == {"Bike review": ARCHIVE}
        labels.put_in_group(one, "")
        assert shown(labels) == {"Bike review": clients}

    def test_moved_to_another_folder_it_is_out_of_the_archive(self, labels):
        """Dropped on a folder, it is in that folder."""
        one, clients = labels.make("Bike review"), labels.make_group("Clients")
        labels.put_in_group(one, ARCHIVE)
        assert labels.put_in_group(one, clients) and shown(labels) == {"Bike review": clients}

    def test_nothing_in_it_changes(self, labels, tmp_path):
        """Its scripts and recordings are still its own, and it can still be chosen."""
        (tmp_path / "scripts" / "Show.md").write_text("# Show", encoding="utf-8")
        one = labels.make("Bike review")
        labels.put_script({"filename": "Show.md", "source": "saved"}, one)
        labels.put_recording("2026-12-04_10-00-00", one)
        labels.put_in_group(one, ARCHIVE)
        assert labels.of_script({"filename": "Show.md", "source": "saved"}) == one and labels.of_recording("2026-12-04_10-00-00") == one
        assert labels.choose(one) and labels.current == one

    def test_it_is_kept_over_a_restart(self, labels, tmp_path):
        """It is written with the projects."""
        labels.put_in_group(labels.make("Bike review"), ARCHIVE)
        again = Projects(tmp_path, lambda: {"saved": tmp_path / "scripts"})
        assert shown(again) == {"Bike review": ARCHIVE}

    def test_the_archive_is_shown_as_a_folder_that_comes_last(self, labels):
        """The screens draw it as one, and it is no folder that can be renamed or removed."""
        assert labels.state()["groups"] == []                # nothing to put away yet
        labels.make("Bike review")
        clients = labels.make_group("Clients")
        assert labels.state()["groups"] == [{"id": clients, "name": "Clients"}, {"id": ARCHIVE, "name": "Archive", "archive": True}]
        assert not labels.rename_group(ARCHIVE, "Old") and not labels.remove_group(ARCHIVE)

    def test_a_project_that_isnt_there_cant_be_put_away(self, labels):
        assert not labels.put_in_group("nope", ARCHIVE)


class TestTheOldProjectsArePutAwayOnce:
    def test_when_studios_projects_first_arrive(self, labels):
        """Those made here before, which Studio doesn't have, leave the main list."""
        labels.make("HOSTS SCRIPT")
        labels.make("LENDERS SCRIPT")
        labels.from_studio([project("s1", "Potato history")])
        assert labels.put_away() == 2
        assert shown(labels) == {"HOSTS SCRIPT": ARCHIVE, "LENDERS SCRIPT": ARCHIVE, "Potato history": ""}

    def test_not_the_one_in_use(self, labels):
        """Somebody is working in it."""
        labels.make("HOSTS SCRIPT")
        labels.choose(labels.make("LENDERS SCRIPT"))
        labels.from_studio([project("s1", "Potato history")])
        assert labels.put_away() == 1 and shown(labels)["LENDERS SCRIPT"] == ""

    def test_not_before_studio_has_a_project(self, labels):
        """With no list from Studio, the prompter's own projects are all there is."""
        labels.make("HOSTS SCRIPT")
        assert labels.put_away() == 0
        labels.from_studio([])
        assert labels.put_away() == 0 and shown(labels) == {"HOSTS SCRIPT": ""}

    def test_one_of_the_same_name_as_studios_is_that_project_and_stays(self, labels):
        """It was joined to Studio's, so it isn't an old one."""
        labels.make("Potato history")
        labels.from_studio([project("s1", "Potato history")])
        assert labels.put_away() == 0 and shown(labels) == {"Potato history": ""}

    def test_only_once(self, labels):
        """One brought back stays back, and one made here later is not put away."""
        old = labels.make("HOSTS SCRIPT")
        labels.from_studio([project("s1", "Potato history")])
        labels.put_away()
        labels.put_in_group(old, "")
        labels._add("Made later")
        assert labels.put_away() == 0
        assert shown(labels) == {"HOSTS SCRIPT": "", "Potato history": "", "Made later": ""}


class TestStudioPutsAwayToo:
    def test_put_away_in_studio_it_is_put_away_here(self, labels):
        """And brought back there, it is back here."""
        labels.from_studio([{**project("s1", "Potato history"), "archived": False}])
        labels.from_studio([{**project("s1", "Potato history"), "archived": True}])
        assert shown(labels) == {"Potato history": ARCHIVE}
        labels.from_studio([{**project("s1", "Potato history"), "archived": False}])
        assert shown(labels) == {"Potato history": ""}

    def test_one_put_away_here_while_studio_was_closed_stays_away(self, labels):
        """Studio says what it said before: only a change there counts."""
        labels.from_studio([{**project("s1", "Potato history"), "archived": False}])
        labels.put_in_group(labels.by_studio("s1")["id"], ARCHIVE)
        labels.from_studio([{**project("s1", "Potato history"), "archived": False}])
        assert shown(labels) == {"Potato history": ARCHIVE}

    def test_a_studio_from_before_the_archive_changes_nothing(self, labels):
        """It says nothing of it, so what was done here holds."""
        labels.from_studio([project("s1", "Potato history")])
        labels.put_in_group(labels.by_studio("s1")["id"], ARCHIVE)
        labels.from_studio([project("s1", "Potato history")])
        assert shown(labels) == {"Potato history": ARCHIVE}

    def test_put_away_in_both_then_brought_back_in_studio(self, labels):
        """Studio heard of it from here, so its answer is no change; bringing it back there is one."""
        labels.from_studio([{**project("s1", "Potato history"), "archived": False}])
        labels.put_in_group(labels.by_studio("s1")["id"], ARCHIVE)
        labels.from_studio([{**project("s1", "Potato history"), "archived": True}])
        assert shown(labels) == {"Potato history": ARCHIVE}
        labels.from_studio([{**project("s1", "Potato history"), "archived": False}])
        assert shown(labels) == {"Potato history": ""}


class TestThePrompterTellsStudio:
    @pytest.fixture
    def server(self, tmp_path, monkeypatch):
        from autocue import suite
        from autocue.server import WebServer
        srv = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"), takes_dir=str(tmp_path / "takes"))
        srv.projects.from_studio([project("s1", "Potato history")])
        srv.asked = []

        async def ask(path, send=None):
            srv.asked.append((path, send))
            return {}, "Studio didn't answer"
        monkeypatch.setattr(suite, "ask_studio", ask)

        async def quiet(message):
            pass
        srv.broadcast = quiet  # type: ignore[method-assign]
        return srv

    async def test_one_of_studios_put_away_here_is_put_away_there(self, server):
        """Studio is asked once for each change, and it holds here whatever Studio answers."""
        pid = server.projects.by_studio("s1")["id"]
        await server._on_project_message(None, {"do": "group", "id": pid, "group": ARCHIVE})
        await server._on_project_message(None, {"do": "group", "id": pid, "group": ARCHIVE})
        assert server.asked == [("projects/s1", {"archived": True})]
        assert server.projects.state()["projects"][0]["group"] == ARCHIVE
        await server._on_project_message(None, {"do": "group", "id": pid, "group": ""})
        assert server.asked[-1] == ("projects/s1", {"archived": False})

    async def test_one_of_the_prompters_own_asks_nothing_of_studio(self, server):
        """Studio doesn't have it."""
        own = server.projects.make("Old show")
        await server._on_project_message(None, {"do": "group", "id": own, "group": ARCHIVE})
        assert server.asked == []
