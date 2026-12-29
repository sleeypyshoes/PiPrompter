"""
A project's own folder (chosen by Suhail on 26 Dec 2026: "A real folder per project"): a recording filmed for a part
of Studio's running order is made in Projects/<project>/<part>/, on this drive and in the Drive, and one made
before stays where it is.
"""

import json
import os
import shutil
from pathlib import Path

import pytest

from autocue import projectfolder, shootfolder, storage
from autocue.deliver import Delivery
from autocue.pipeline import Pipeline
from autocue.safefile import free_stamp
from autocue.server import WebServer

from .test_after_filming import SHOT, STAMP, recorded

FOR = {"project": "s1", "part": "p2", "project_name": "Potato history", "part_name": "The famine"}


def said(folder: Path, name: str) -> dict:
    return json.loads((folder / name).read_text(encoding="utf-8"))


class TestProjectFolder:
    def test_a_part_gets_a_folder_in_its_projects(self, tmp_path):
        """It is numbered by its place in the order, and both folders say by id whose they are."""
        home = projectfolder.home(tmp_path, FOR, 2)
        assert home == tmp_path / "Projects" / "Potato history" / "Recordings" / "2 The famine"
        assert said(projectfolder.above(home), "project.json") == {"format": "project", "version": 1, "id": "s1", "name": "Potato history"}
        assert said(home, "part.json") == {"format": "part", "version": 1, "project": "s1", "id": "p2", "name": "The famine"}

    def test_a_renamed_or_moved_part_keeps_its_folder(self, tmp_path):
        """A recording's timelines point into its folder, so the folder is found by id and never made twice."""
        first = projectfolder.home(tmp_path, FOR, 2)
        again = projectfolder.home(tmp_path, {**FOR, "project_name": "Spuds", "part_name": "Hunger"}, 5)
        assert again == first
        assert [p.name for p in (tmp_path / "Projects").iterdir()] == ["Potato history"]

    def test_with_no_part_it_is_the_projects_unsorted(self, tmp_path):
        """Filmed in the project with no part chosen: Studio's Sort it places it later."""
        home = projectfolder.home(tmp_path, {"project": "s1", "project_name": "Potato history"})
        assert home == tmp_path / "Projects" / "Potato history" / "Recordings" / "Not in a part yet" and home.is_dir()

    @pytest.mark.parametrize("filmed", [None, {}, {"part": "p2"}, "s1", {"project": ""}])
    def test_with_no_project_it_goes_with_the_sessions(self, filmed, tmp_path):
        """Nothing is made for a recording that is no project's."""
        assert projectfolder.home(tmp_path, filmed) is None
        assert not (tmp_path / "Projects").exists()

    def test_two_projects_of_one_name_get_a_folder_each(self, tmp_path):
        """Capitals apart, too: Windows and a Mac take those for one name."""
        first = projectfolder.home(tmp_path, FOR, 1)
        other = projectfolder.home(tmp_path, {**FOR, "project": "s9", "project_name": "POTATO HISTORY"}, 1)
        assert projectfolder.above(other).name == "POTATO HISTORY 2" and projectfolder.above(other) != projectfolder.above(first)

    def test_a_folder_somebody_made_by_that_name_is_not_taken_over(self, tmp_path):
        """One with no project.json isn't ours: the project gets its own beside it."""
        (tmp_path / "Projects" / "Potato history").mkdir(parents=True)
        assert projectfolder.above(projectfolder.home(tmp_path, FOR, 1)).name == "Potato history 2"

    @pytest.mark.parametrize("name, safe", [("Bike: review?", "Bike review"), ("a/b\\c", "a b c"), ("  .. ", "Untitled"), ("", "Untitled"),
                                             ("Ends in a dot.", "Ends in a dot"), ("x" * 200, "x" * 80)])
    def test_names_every_system_can_keep(self, name, safe):
        """What Windows refuses in a folder's name is left out."""
        assert projectfolder.safe(name) == safe

    def test_a_part_with_no_number_is_called_by_its_name(self, tmp_path):
        """One that isn't in the order any more still gets a folder."""
        assert projectfolder.home(tmp_path, FOR).name == "The famine"

    @pytest.mark.parametrize("text", ["{", "[]", '{"format": "shoot", "version": 1, "id": "s1"}', '{"format": "project", "version": 2, "id": "s1"}',
                                      '{"format": "project", "version": true, "id": "s1"}'])
    def test_a_file_we_cant_read_names_no_project(self, text, tmp_path):
        """Damaged, another kind, or from a newer version: the folder is left alone and another is made."""
        old = tmp_path / "Projects" / "Potato history"
        old.mkdir(parents=True)
        (old / "project.json").write_text(text, encoding="utf-8")
        assert projectfolder.project_dir(tmp_path, "s1") is None
        assert projectfolder.above(projectfolder.home(tmp_path, FOR, 1)).name == "Potato history 2"
        assert (old / "project.json").read_text(encoding="utf-8") == text

    def test_what_a_recordings_folders_are_called(self, tmp_path):
        """Only for one in a part's folder: the Drive gets the same two folders."""
        home = projectfolder.home(tmp_path, FOR, 2)
        assert projectfolder.under(tmp_path, home / "2026-12-04 1000 Show") == ("Potato history", "2 The famine")
        assert projectfolder.under(tmp_path, tmp_path / "sessions" / "2026-12-04 1000 Show") == ("", "")
        assert projectfolder.under(tmp_path, home) == ("", "")

    def test_where_recordings_are_kept(self, tmp_path):
        """The sessions folder first, then each part's and each Unsorted: never the edit's, or a folder that isn't a project's."""
        home = projectfolder.home(tmp_path, FOR, 2)
        loose = projectfolder.home(tmp_path, {"project": "s1"})
        (projectfolder.above(home) / "Edit").mkdir()
        (tmp_path / "Projects" / "Holiday" / "Day 1").mkdir(parents=True)
        assert list(projectfolder.homes(tmp_path)) == [tmp_path / "sessions", home, loose]

    def test_an_editors_folder_is_not_taken_for_a_part(self, tmp_path):
        """Each editor has a folder at the top of the project (Suhail, 29 Dec 2026): no recordings are looked for in them."""
        home = projectfolder.home(tmp_path, FOR, 2)
        for name in ("Premiere", "DaVinci Resolve", "Final Cut Pro", "Finished", "Sounds and music", "Studio's own files"):
            (projectfolder.above(home) / name).mkdir()
        assert list(projectfolder.homes(tmp_path)) == [tmp_path / "sessions", home]

    def test_a_part_called_as_one_of_those_folders_is_still_a_part(self, tmp_path):
        """A part with no number named Finished has a part.json, and its recordings are found."""
        home = projectfolder.home(tmp_path, {**FOR, "part_name": "Finished"})
        assert home.name == "Finished"
        assert home in list(projectfolder.homes(tmp_path))


def choose(place: object) -> None:
    """Studio's choice of where projects are kept, as it writes it for the whole suite."""
    shared = Path(os.environ["GORILLAGEAR_STUDIO_DIR"])
    shared.mkdir(parents=True, exist_ok=True)
    said = str(place) if isinstance(place, Path) else place
    (shared / "shoots.json").write_text(json.dumps({"version": 1, "folders": [], "projects": said}), encoding="utf-8")


class TestWhereProjectsAreKept:
    def test_a_new_project_is_made_in_the_place_chosen_in_studio(self, tmp_path):
        """Somewhere easy to find, not inside the prompter's own folder."""
        chosen = tmp_path / "Videos" / "GORILLAGEAR Studio"
        choose(chosen)
        home = projectfolder.home(tmp_path / "takes", FOR, 2)
        assert home == chosen / "Potato history" / "Recordings" / "2 The famine"
        assert not (tmp_path / "takes" / "Projects").exists()

    def test_a_project_made_before_stays_where_it_is(self, tmp_path):
        """Its timelines point into its folder, so choosing a place moves nothing, and its next part goes beside the first."""
        media = tmp_path / "takes"
        first = projectfolder.home(media, FOR, 2)
        choose(tmp_path / "Videos")
        assert projectfolder.home(media, FOR, 2) == first
        assert projectfolder.home(media, {**FOR, "part": "p3", "part_name": "After"}, 3) == projectfolder.above(first) / "Recordings" / "3 After"
        assert not (tmp_path / "Videos").exists()

    def test_both_places_are_looked_in(self, tmp_path):
        """Recordings, projects and the names of a recording's folders are found in the old place and the new."""
        media = tmp_path / "takes"
        old = projectfolder.home(media, FOR, 1)
        choose(tmp_path / "Videos")
        new = projectfolder.home(media, {"project": "s2", "part": "q1", "project_name": "Bikes", "part_name": "Intro"}, 1)
        assert new == tmp_path / "Videos" / "Bikes" / "Recordings" / "1 Intro"
        assert list(projectfolder.homes(media)) == [media / "sessions", new, old]
        assert projectfolder.projects(media) == [projectfolder.above(new), projectfolder.above(old)]
        assert projectfolder.under(media, new / "2026-12-28 Take") == ("Bikes", "1 Intro")
        assert projectfolder.under(media, old / "2026-12-28 Take") == ("Potato history", "1 The famine")
        assert projectfolder.under(media, media / "sessions" / "x") == ("", "")

    @pytest.mark.parametrize("said", ["", "   ", "Videos/here", 7, None, ["/a"]])
    def test_a_choice_that_is_no_whole_path_is_not_used(self, tmp_path, said):
        """Anything but a full path leaves the projects where they have always been."""
        choose(said)
        assert projectfolder.places(tmp_path) == [tmp_path / "Projects"]

    def test_choosing_the_old_place_is_one_place(self, tmp_path):
        """The same folder isn't looked through twice."""
        choose(tmp_path / "Projects")
        assert projectfolder.places(tmp_path) == [tmp_path / "Projects"]


class TestProjectsInFoldersOfThePersonsOwn:
    """Suhail, 28 Dec 2026: projects in folders, and folders in folders, such as a show with a project for each episode."""

    def test_a_project_moved_into_a_folder_is_still_found(self, tmp_path):
        """Its recordings go on being made in it, and no second folder is made for it."""
        home = projectfolder.home(tmp_path, FOR, 2)
        show = tmp_path / "Projects" / "The show" / "Series one"
        show.mkdir(parents=True)
        shutil.move(str(projectfolder.above(home)), str(show / "Episode one"))
        assert projectfolder.project_dir(tmp_path, "s1") == show / "Episode one"
        assert projectfolder.home(tmp_path, FOR, 2) == show / "Episode one" / "Recordings" / "2 The famine"
        assert projectfolder.projects(tmp_path) == [show / "Episode one"]
        assert show / "Episode one" / "Recordings" / "2 The famine" in list(projectfolder.homes(tmp_path))

    def test_what_its_recordings_folders_are_called(self, tmp_path):
        """A recording in a part of a project in a folder is still called by its project and part."""
        home = projectfolder.home(tmp_path, FOR, 2)
        show = tmp_path / "Projects" / "The show"
        show.mkdir()
        shutil.move(str(projectfolder.above(home)), str(show / "Episode one"))
        assert projectfolder.under(tmp_path, show / "Episode one" / "Recordings" / "2 The famine" / "A recording") == ("Episode one", "2 The famine")
        assert projectfolder.under(tmp_path, show / "Not a project" / "Folder" / "A recording") == ("", "")

    def test_it_is_looked_for_eight_folders_deep_and_no_deeper(self, tmp_path):
        """Deep enough for anyone's folders, without reading a whole drive."""
        deep = tmp_path / "Projects" / "a" / "b" / "c" / "d" / "e" / "f" / "g"
        for folder, pid in ((deep / "Eight", "eight"), (deep / "h" / "Nine", "nine")):
            folder.mkdir(parents=True)
            (folder / "project.json").write_text(json.dumps({"format": "project", "version": 1, "id": pid}), encoding="utf-8")
        assert projectfolder.projects(tmp_path) == [deep / "Eight"]

    def test_nothing_is_looked_for_inside_a_project_a_recording_or_a_hidden_folder(self, tmp_path):
        """A copy of a project kept inside another, or put aside under a dot name, is not a second project."""
        home = projectfolder.home(tmp_path, FOR, 2)
        project = projectfolder.above(home)
        text = (project / "project.json").read_text(encoding="utf-8").replace("s1", "s9")
        recording = tmp_path / "Projects" / "A recording"
        for inside in (project / "Scripts" / "Copy", recording / "Copy", tmp_path / "Projects" / ".old copies" / "Copy"):
            inside.mkdir(parents=True)
            (inside / "project.json").write_text(text, encoding="utf-8")
        (recording / "shoot.json").write_text("{}", encoding="utf-8")
        assert projectfolder.projects(tmp_path) == [project]
        assert projectfolder.project_dir(tmp_path, "s9") is None


class TestARecordingMadeInItsPartsFolder:
    def test_it_is_made_where_its_home_says(self, tmp_path):
        """The whole shoot folder, with its index and session files, is in the part's folder from the start."""
        recorded(tmp_path, **{"for": FOR})
        asked = []

        def home(stamp, about):
            asked.append((stamp, about["for"]))
            return projectfolder.home(tmp_path, about["for"], 2)

        root = shootfolder.make(tmp_path, STAMP, home=home)
        assert root == tmp_path / "Projects" / "Potato history" / "Recordings" / "2 The famine" / "Take 1 (4 Dec 2026)"
        assert (root / "shoot.json").is_file() and (root / "Misc" / "Session" / f"session_{STAMP}.json").is_file()
        assert asked == [(STAMP, FOR)] and not (tmp_path / "sessions").exists()

    def test_it_is_found_there_and_made_once(self, tmp_path):
        """Asked for again, with or without a home, it is the same folder."""
        recorded(tmp_path, **{"for": FOR})
        root = shootfolder.make(tmp_path, STAMP, home=lambda stamp, about: projectfolder.home(tmp_path, FOR, 2))
        assert storage.edit_folder(tmp_path, STAMP) == root
        assert shootfolder.make(tmp_path, STAMP) == root
        assert shootfolder.make(tmp_path, STAMP, home=lambda stamp, about: tmp_path / "elsewhere") == root
        assert not (tmp_path / "sessions").exists() and not (tmp_path / "elsewhere").exists()

    def test_one_made_before_stays_with_the_sessions(self, tmp_path):
        """A recording never moves: its timelines point at the files in its folder."""
        recorded(tmp_path)
        old = shootfolder.make(tmp_path, STAMP)
        assert shootfolder.make(tmp_path, STAMP, home=lambda stamp, about: projectfolder.home(tmp_path, FOR, 2)) == old
        assert projectfolder.above(old) == tmp_path / "sessions"

    def test_renamed_before_anything_was_done_it_stays_in_its_part(self, tmp_path):
        """A take is called by its number, so its folder is the same one, and what is in no part takes the new name."""
        recorded(tmp_path, **{"for": FOR})
        home = projectfolder.home(tmp_path, FOR, 2)
        first = shootfolder.make(tmp_path, STAMP, home=lambda stamp, about: home)
        recorded(tmp_path, name="Famine", **{"for": FOR})
        assert shootfolder.make(tmp_path, STAMP, home=lambda stamp, about: home) == first and first.is_dir()
        loose = projectfolder.home(tmp_path, {"project": "s1"})
        later = "2026-12-05_11-30-00"
        recorded(tmp_path, stamp=later)
        before = shootfolder.make(tmp_path, later, home=lambda stamp, about: loose)
        recorded(tmp_path, stamp=later, name="Famine")
        root = shootfolder.make(tmp_path, later, home=lambda stamp, about: loose)
        assert root == loose / "2026-12-05 1130 Famine" and not before.exists()

    def test_with_no_home_it_goes_with_the_sessions(self, tmp_path):
        """A home that answers None changes nothing."""
        recorded(tmp_path)
        assert shootfolder.make(tmp_path, STAMP, home=lambda stamp, about: None).parent == tmp_path / "sessions"

    def test_a_stamp_in_use_in_a_parts_folder_is_not_given_again(self, tmp_path):
        """A second session in the same second would join the first one's files."""
        recorded(tmp_path, **{"for": FOR})
        shootfolder.make(tmp_path, STAMP, home=lambda stamp, about: projectfolder.home(tmp_path, FOR, 2))
        for left in list(tmp_path.glob(f"*{STAMP}*")):      # cleared off the prompter: only the shoot folder knows of it
            left.unlink() if left.is_file() else shutil.rmtree(left)
        assert free_stamp(tmp_path, SHOT) != STAMP


class TestScriptsKeptInTheFolder:
    @pytest.fixture
    def scripts(self, tmp_path):
        own = tmp_path / "scripts"
        own.mkdir()
        (own / "Potato intro.md").write_text("Potatoes came from Peru.", encoding="utf-8")
        (own / "Chips today.md").write_text("Chips are fried potatoes.", encoding="utf-8")
        return own

    def kept(self, tmp_path):
        return tmp_path / "media" / "Projects" / "Potato history" / "Scripts"

    def test_each_script_gets_a_copy(self, scripts, tmp_path):
        """The folder then holds the whole project: its scripts beside its recordings."""
        both = [("a1", scripts / "Potato intro.md"), ("b2", scripts / "Chips today.md")]
        assert projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", both) == 2
        assert (self.kept(tmp_path) / "Potato intro.md").read_text(encoding="utf-8") == "Potatoes came from Peru."
        assert sorted(p.name for p in self.kept(tmp_path).iterdir()) == ["Chips today.md", "Potato intro.md", "scripts.json"]
        assert projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", both) == 0      # as they were: nothing is written

    def test_an_edit_on_the_prompter_reaches_the_copy(self, scripts, tmp_path):
        """The prompter's own file is the one that is read: the copy follows it."""
        one = [("a1", scripts / "Potato intro.md")]
        projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", one)
        (scripts / "Potato intro.md").write_text("Potatoes came from Peru. They reached Europe in 1570.", encoding="utf-8")
        assert projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", one) == 1
        assert "1570" in (self.kept(tmp_path) / "Potato intro.md").read_text(encoding="utf-8")
        assert len(list(self.kept(tmp_path).glob("*.md"))) == 1

    def test_a_renamed_script_keeps_one_copy_under_its_new_name(self, scripts, tmp_path):
        """Its label doesn't change with its name, so the copy is renamed and not made twice."""
        projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", [("a1", scripts / "Potato intro.md")])
        (scripts / "Potato intro.md").rename(scripts / "The start.md")
        projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", [("a1", scripts / "The start.md")])
        assert [p.name for p in self.kept(tmp_path).glob("*.md")] == ["The start.md"]

    def test_a_copy_somebody_changed_in_the_folder_is_kept_beside_the_new_one(self, scripts, tmp_path):
        """Nothing written by a person is written over."""
        one = [("a1", scripts / "Potato intro.md")]
        projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", one)
        (self.kept(tmp_path) / "Potato intro.md").write_text("My own notes, typed on the laptop.", encoding="utf-8")
        (scripts / "Potato intro.md").write_text("A newer text from the prompter.", encoding="utf-8")
        projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", one)
        assert (self.kept(tmp_path) / "Potato intro.md").read_text(encoding="utf-8") == "A newer text from the prompter."
        assert (self.kept(tmp_path) / "Potato intro (changed here).md").read_text(encoding="utf-8") == "My own notes, typed on the laptop."

    def test_the_copy_of_a_script_that_has_gone_stays(self, scripts, tmp_path):
        """Deleting is the person's to do: a project's folder never loses a file by itself."""
        projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", [("a1", scripts / "Potato intro.md")])
        (scripts / "Potato intro.md").unlink()
        assert projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", [("a1", scripts / "Potato intro.md")]) == 0
        assert projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", []) == 0
        assert (self.kept(tmp_path) / "Potato intro.md").is_file()

    def test_two_scripts_of_one_name_get_a_copy_each(self, scripts, tmp_path):
        """One in a folder of the prompter's, one not."""
        (scripts / "Old").mkdir()
        (scripts / "Old" / "Potato intro.md").write_text("An older one.", encoding="utf-8")
        projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", [("a1", scripts / "Potato intro.md"), ("c3", scripts / "Old" / "Potato intro.md")])
        assert sorted(p.name for p in self.kept(tmp_path).glob("*.md")) == ["Potato intro 2.md", "Potato intro.md"]
        assert (self.kept(tmp_path) / "Potato intro 2.md").read_text(encoding="utf-8") == "An older one."

    def test_a_project_with_no_scripts_gets_no_folder(self, tmp_path):
        """A folder is made when there is something to put in it."""
        assert projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", []) == 0
        assert not (tmp_path / "media").exists()

    def test_the_scripts_folder_is_not_taken_for_a_part(self, scripts, tmp_path):
        """Recordings are never looked for in it."""
        projectfolder.keep_scripts(tmp_path / "media", "s1", "Potato history", [("a1", scripts / "Potato intro.md")])
        assert list(projectfolder.homes(tmp_path / "media")) == [tmp_path / "media" / "sessions"]

    def test_the_prompter_keeps_the_scripts_of_studios_projects(self, server):
        """One put in a project of Studio's is copied; one in a project of the prompter's own is not."""
        server.saved_dir.mkdir(parents=True, exist_ok=True)
        for name in ("Potato intro", "Old show"):
            (server.saved_dir / f"{name}.md").write_text(f"# {name}", encoding="utf-8")
        assert server.projects.put_script({"filename": "Potato intro.md", "source": "saved"}, server.projects.by_studio("s1")["id"])
        assert server.projects.put_script({"filename": "Old show.md", "source": "saved"}, server.projects.make("Old show"))
        server._keep_scripts()
        kept = Path(server.media_dir) / "Projects" / "Potato history" / "Scripts"
        assert [p.name for p in kept.glob("*.md")] == ["Potato intro.md"]
        assert [p.name for p in (Path(server.media_dir) / "Projects").iterdir()] == ["Potato history"]


class TestGoingBackToAnOlderVersion:
    def test_clips_in_a_parts_folder_are_brought_out_too(self, tmp_path):
        """An older version looks for a recording's clips beside its session, and knows nothing of Projects."""
        from autocue import goback
        recorded(tmp_path, **{"for": FOR})
        root = shootfolder.make(tmp_path, STAMP, home=lambda stamp, about: projectfolder.home(tmp_path, FOR, 2))
        clip = root / "Footage" / "Wide" / "C0001.MP4"
        clip.parent.mkdir(parents=True)
        clip.write_bytes(bytes(50))
        assert goback.shoots(tmp_path) == {STAMP: root}
        assert goback.go_back(tmp_path, True, lambda line: None)
        assert (tmp_path / f"footage_{STAMP}" / "Wide" / "C0001.MP4").is_file()


@pytest.fixture
def server(tmp_path):
    srv = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"), takes_dir=str(tmp_path / "takes"))
    srv.projects.from_studio([{"id": "s1", "name": "Potato history", "parts": [{"id": "p1", "name": "Intro"}, {"id": "p2", "name": "The famine"}]}])
    return srv


class TestThePrompterChoosesTheFolder:
    def test_filmed_for_a_part_it_goes_in_that_parts_folder(self, server):
        """Numbered as Studio's order has it now."""
        media = Path(server.media_dir)
        assert server._home_of(STAMP, {"for": FOR}) == media / "Projects" / "Potato history" / "Recordings" / "2 The famine"

    def test_put_in_the_project_with_no_part_it_goes_in_unsorted(self, server):
        """The project chosen on the prompter is one of Studio's, and Film this wasn't pressed."""
        server.projects.put_recording(STAMP, server.projects.by_studio("s1")["id"])
        assert server._home_of(STAMP, {}) == Path(server.media_dir) / "Projects" / "Potato history" / "Recordings" / "Not in a part yet"

    def test_a_project_only_the_prompter_has_keeps_to_the_sessions(self, server):
        """An older project of the prompter's own has no folder: its recordings are as they were."""
        server.projects.put_recording(STAMP, server.projects.make("Old show"))
        assert server._home_of(STAMP, {}) is None and server._home_of("2026-12-05_10-00-00", {}) is None
        assert not (Path(server.media_dir) / "Projects").exists()

    def test_a_drive_that_cant_be_written_sends_it_to_the_sessions(self, server, monkeypatch):
        """Filming is never held up for a folder."""
        def full(*a, **k):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(projectfolder, "home", full)
        assert server._home_of(STAMP, {"for": FOR}) is None

    def test_the_shoot_folder_is_made_in_it(self, server):
        """The server's own Shoots asks the server where."""
        media = Path(server.media_dir)
        recorded(media, **{"for": FOR})
        root = server.shoots.ready(STAMP)
        assert root.parent == media / "Projects" / "Potato history" / "Recordings" / "2 The famine"
        assert server._part_folder(STAMP) == "2 The famine" and server._part_folder("2026-12-05_10-00-00") == ""


class TestTheSameFoldersInTheDrive:
    @pytest.fixture
    def delivery(self, tmp_path):
        made = Delivery(Pipeline(tmp_path), lambda stamp: tmp_path, None, tmp_path / "rclone.conf", tmp_path / "client.json", ["rclone"])
        made.configure({"destination": "drive", "folder": "Shoots", "by_script": False})
        return made

    def test_project_then_part_then_recording(self, delivery):
        """As on the prompter's own drive."""
        job = {"name": "Show", "facts": {"into": "Potato history", "part": "2 The famine"}}
        assert delivery.remote(job, Path("2026-12-04 1000 Show")) == "Shoots/Potato history/2 The famine/2026-12-04 1000 Show"

    def test_with_no_part_it_is_as_it_was(self, delivery):
        """An older recording, or one in a project of the prompter's own."""
        assert delivery.remote({"name": "Show", "facts": {"into": "Old show"}}, Path("R")) == "Shoots/Old show/R"
        assert delivery.remote({"name": "Show", "facts": {"part": "2 The famine"}}, Path("R")) == "Shoots/R"

    def test_one_partly_sent_before_this_version_stays_where_it_went(self, delivery):
        """What is sent later joins what was sent first: a second folder in the Drive would split the recording."""
        job = {"name": "Show", "facts": {"into": "Potato history", "under": "Potato history", "part": "2 The famine"}}
        assert delivery.remote(job, Path("R")) == "Shoots/Potato history/R"

    def test_one_sent_from_its_parts_folder_keeps_to_it(self, delivery):
        """Whatever becomes of the project meanwhile."""
        job = {"name": "Show", "facts": {"into": "", "under": "Potato history", "under_part": "2 The famine"}}
        assert delivery.remote(job, Path("R")) == "Shoots/Potato history/2 The famine/R"


class TestPartsInARecordingsFolder:
    """Suhail, 28 and 29 Dec 2026: a project's folder shows the edits first, with the parts' folders tucked into
    Recordings. A project made now is laid out so; one laid out the first way stays as it is until it is tidied."""

    @staticmethod
    def first_way(tmp_path: Path) -> tuple[Path, Path]:
        """A project as they were first made, its part's folder at its top: (the project's folder, the part's)."""
        part = projectfolder.home(tmp_path, FOR, 2)
        project = part.parent.parent
        shutil.move(str(part), str(project / part.name))
        (project / "Recordings").rmdir()
        return project, project / part.name

    def test_a_new_projects_parts_go_in_recordings(self, tmp_path):
        """With what is in no part yet beside them, and nothing but Recordings at the project's top."""
        part = projectfolder.home(tmp_path, FOR, 2)
        project = tmp_path / "Projects" / "Potato history"
        assert part == project / "Recordings" / "2 The famine" and projectfolder.above(part) == project
        assert projectfolder.home(tmp_path, {"project": "s1"}) == project / "Recordings" / "Not in a part yet"
        assert projectfolder.home(tmp_path, FOR, 2) == part
        assert [p.name for p in project.iterdir() if p.is_dir()] == ["Recordings"]

    def test_its_recordings_are_looked_for_there(self, tmp_path):
        """The part's folder is one that recordings are kept in, and Recordings itself is not."""
        part = projectfolder.home(tmp_path, FOR, 2)
        loose = projectfolder.home(tmp_path, {"project": "s1"})
        homes = list(projectfolder.homes(tmp_path))
        assert part in homes and loose in homes and part.parent not in homes

    def test_a_recording_there_says_whose_it_is(self, tmp_path):
        """Its project is the folder above Recordings, for its name and for a machine that fetches it."""
        part = projectfolder.home(tmp_path, FOR, 2)
        loose = projectfolder.home(tmp_path, {"project": "s1"})
        assert projectfolder.under(tmp_path, part / "A recording") == ("Potato history", "2 The famine")
        told = projectfolder.said(part / "A recording")
        assert told["project"] == {"id": "s1", "name": "Potato history", "folder": "Potato history"}
        assert told["part"]["id"] == "p2" and told["part"]["folder"] == "2 The famine"
        assert projectfolder.said(loose / "A recording")["part"] is None

    def test_a_parts_own_folder_is_no_recording(self, tmp_path):
        """The part's folder in Recordings isn't taken for a recording in a part called Recordings."""
        part = projectfolder.home(tmp_path, FOR, 2)
        assert projectfolder.under(tmp_path, part) == ("", "") and projectfolder.said(part) is None

    def test_a_project_laid_out_the_first_way_stays_so(self, tmp_path):
        """Its part is found where it is, a new part goes beside it and what is in no part goes in Unsorted."""
        project, part = self.first_way(tmp_path)
        assert projectfolder.home(tmp_path, FOR, 2) == part
        assert projectfolder.home(tmp_path, {**FOR, "part": "p3", "part_name": "After"}, 3) == project / "3 After"
        assert projectfolder.home(tmp_path, {"project": "s1"}) == project / "Unsorted"
        assert not (project / "Recordings").exists()
        assert projectfolder.under(tmp_path, part / "A recording") == (project.name, part.name)

    def test_one_with_only_unsorted_stays_so_too(self, tmp_path):
        """A project that so far holds only recordings in no part was laid out the first way."""
        project = projectfolder.project_dir(tmp_path, "s1", "Potato history", make=True)
        (project / "Unsorted").mkdir()
        assert projectfolder.home(tmp_path, FOR, 2) == project / "2 The famine"

    def test_a_fetched_recording_joins_the_part_where_it_is(self, tmp_path):
        """On a machine whose copy is laid out either way, a recording fetched for the part goes to that part's folder."""
        part = projectfolder.home(tmp_path, FOR, 2)
        told = projectfolder.said(part / "A recording")
        assert projectfolder.fetched(tmp_path / "Projects", told, make=True) == part
        project, old = self.first_way(tmp_path / "other")
        assert projectfolder.fetched(project.parent, told, make=True) == old and not (project / "Recordings").exists()

    def test_a_part_called_recordings_is_still_a_part(self, tmp_path):
        """A part of that name at the top of a project says by its part.json that it is one."""
        project, _ = self.first_way(tmp_path)
        home = projectfolder.home(tmp_path, {**FOR, "part": "p7", "part_name": "Recordings"}, 0)
        assert home == project / "Recordings" and home in list(projectfolder.homes(tmp_path))
        assert projectfolder.under(tmp_path, home / "A recording") == (project.name, "Recordings")
        assert projectfolder.above(home) == project
        (home / "A recording").mkdir()
        assert home / "A recording" not in list(projectfolder.homes(tmp_path))


class TestTakes:
    """Suhail, 28 Dec 2026: "2026-12-28 0434 PiPrompter Pro intro" means nothing to him. In a part's folder of a
    project laid out with Recordings, a recording's folder is the part's next take, with its day."""

    @staticmethod
    def filmed(media: Path, stamp: str, home: Path) -> Path:
        """A recording of that stamp, made in `home`."""
        recorded(media, stamp=stamp, **{"for": FOR})
        return shootfolder.make(media, stamp, home=lambda _stamp, _about: home)

    def test_each_recording_of_a_part_is_its_next_take(self, tmp_path):
        """Numbered as they are made, each with the day it was filmed."""
        part = projectfolder.home(tmp_path, FOR, 2)
        first = self.filmed(tmp_path, "2026-12-28_04-34-00", part)
        second = self.filmed(tmp_path, "2026-12-28_04-34-20", part)
        third = self.filmed(tmp_path, "2027-01-02_09-00-00", part)
        assert [p.name for p in (first, second, third)] == ["Take 1 (28 Dec 2026)", "Take 2 (28 Dec 2026)", "Take 3 (2 Jan 2027)"]

    def test_it_is_found_again_and_made_once(self, tmp_path):
        """By the session file in it: its name no longer says when it was."""
        part = projectfolder.home(tmp_path, FOR, 2)
        first = self.filmed(tmp_path, "2026-12-28_04-34-00", part)
        second = self.filmed(tmp_path, "2026-12-28_04-34-20", part)
        assert storage.edit_folder(tmp_path, "2026-12-28_04-34-00") == first
        assert storage.edit_folder(tmp_path, "2026-12-28_04-34-20") == second
        assert self.filmed(tmp_path, "2026-12-28_04-34-00", part) == first
        assert sorted(p.name for p in part.iterdir() if p.is_dir()) == ["Take 1 (28 Dec 2026)", "Take 2 (28 Dec 2026)"]
        assert projectfolder.under(tmp_path, first) == ("Potato history", "2 The famine")

    def test_a_take_taken_away_does_not_give_its_number_to_the_next(self, tmp_path):
        """The next is one more than the highest there, so two folders are never the same take."""
        part = projectfolder.home(tmp_path, FOR, 2)
        self.filmed(tmp_path, "2026-12-28_04-34-00", part)
        second = self.filmed(tmp_path, "2026-12-28_05-00-00", part)
        shutil.rmtree(part / "Take 1 (28 Dec 2026)")
        assert self.filmed(tmp_path, "2026-12-28_06-00-00", part).name == "Take 3 (28 Dec 2026)" and second.is_dir()

    def test_what_is_in_no_part_or_no_project_is_called_as_before(self, tmp_path):
        """Take 1 of nothing would say less than the date, time and name."""
        loose = projectfolder.home(tmp_path, {"project": "s1"})
        assert self.filmed(tmp_path, "2026-12-28_04-34-00", loose).name == "2026-12-28 0434 Show"
        recorded(tmp_path, stamp="2026-12-28_05-00-00")
        assert shootfolder.make(tmp_path, "2026-12-28_05-00-00") == tmp_path / "sessions" / "2026-12-28 0500 Show"

    def test_a_project_laid_out_the_first_way_keeps_its_names(self, tmp_path):
        """Nothing in an older project changes until it is tidied."""
        _project, part = TestPartsInARecordingsFolder.first_way(tmp_path)
        assert self.filmed(tmp_path, "2026-12-28_04-34-00", part).name == "2026-12-28 0434 Show"
