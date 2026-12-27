"""
Projects, step 1: which project each script and recording is in (projects.py). Labels only: no file of the user's is
ever moved, renamed or deleted, and one that can't be matched shows in Unsorted, said, never guessed.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.autocue import projects as mod
from src.autocue.projects import BEFORE, FILE, SPARE, Projects
from src.autocue.server import WebServer


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class Place:
    """A folder of saved scripts, one from Drive, and the labels; again() is the program started again."""

    def __init__(self, tmp):
        self.takes, self.drive_dir = tmp / "takes", tmp / "drive"
        self.saved = self.takes / "scripts"
        self.saved.mkdir(parents=True)
        self.drive_dir.mkdir()
        self.ids, self.clock = None, Clock()
        self.again()

    def again(self):
        self.clock.now += 1000
        self.p = Projects(self.takes, lambda: {"saved": self.saved, "extras": self.drive_dir}, lambda: self.ids, clock=self.clock)
        self.p.follow()
        return self.p

    def write(self, name, text=None, root=None):
        path = (root or self.saved) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if text is not None else f"# {name}\n\nWords of {name}.\n", encoding="utf-8")
        return {"filename": name, "source": "extras" if root else "saved"}

    def of(self, name, source="saved"):
        self.p.follow()
        return (self.p.get(self.p.of_script({"filename": name, "source": source})) or {}).get("name", "")

    def lost(self):
        return [u["name"] for u in self.p.unmatched()]


@pytest.fixture
def place(tmp_path):
    return Place(tmp_path)


@pytest.fixture
def intro(place):
    place.shed = place.p.make("Shed build")
    place.garden = place.p.make("Garden")
    assert place.p.put_script(place.write("Intro.md"), place.shed)
    return place


def files(folder):
    return {p.relative_to(folder).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.rglob("*") if p.is_file()}


class TestProjects:
    def test_known_by_an_id_that_a_new_name_leaves(self, place):
        pid = place.p.make("  Shed   build ")
        assert place.p.make("shed BUILD") == pid and len(place.p.listed()) == 1
        assert place.p.rename(pid, "Shed, part 2")
        again = place.again().get(pid)
        assert again["name"] == "Shed, part 2" and again["folder"] == "Shed build"

    def test_two_never_share_a_folder(self, place):
        first = place.p.make("Shed")
        place.p.rename(first, "Old shed")
        second = place.p.make("Shed")
        assert place.p.get(first)["folder"] == "Shed" and place.p.get(second)["folder"] == "Shed 2"

    def test_one_that_is_taken_or_empty_is_refused(self, intro):
        assert not intro.p.rename(intro.shed, "garden") and not intro.p.rename(intro.shed, "  ") and intro.p.make(" ") is None

    def test_the_one_chosen_is_kept_and_unsorted_once_it_has_gone(self, intro):
        assert intro.p.choose(intro.shed) and intro.again().current == intro.shed
        assert not intro.p.choose("nobody") and intro.p.current == intro.shed
        intro.p.remove(intro.shed)
        assert intro.p.current == ""

    def test_taken_away_and_put_back(self, intro):
        intro.p.put_recording("2026-12-22_10-00-00", intro.shed)
        intro.p.choose(intro.shed)
        before = files(intro.saved)
        held = intro.p.remove(intro.shed)
        assert intro.of("Intro.md") == "" and intro.p.of_recording("2026-12-22_10-00-00") == ""
        assert intro.p.put_back(held) and not intro.p.put_back(held)
        assert intro.of("Intro.md") == "Shed build" and intro.p.of_recording("2026-12-22_10-00-00") == intro.p.current == intro.shed
        assert files(intro.saved) == before

    def test_put_back_leaves_what_has_moved_on(self, intro):
        held = intro.p.remove(intro.shed)
        intro.p.put_script({"filename": "Intro.md", "source": "saved"}, intro.garden)
        intro.p.make("Shed build")
        intro.p.put_back(held)
        assert intro.of("Intro.md") == "Garden" and intro.p.get(intro.shed)["name"] == "Shed build (put back)"


class TestMovedOutsideTheApp:
    def test_renamed(self, intro):
        (intro.saved / "Intro.md").rename(intro.saved / "Opening.md")
        assert intro.of("Opening.md") == "Shed build" and intro.lost() == []

    def test_moved_to_a_folder(self, intro):
        (intro.saved / "New").mkdir()
        (intro.saved / "Intro.md").rename(intro.saved / "New" / "Intro.md")
        assert intro.of("New/Intro.md") == "Shed build"

    def test_copied_to_a_folder_and_the_first_deleted(self, intro):
        intro.write("New/Intro.md", (intro.saved / "Intro.md").read_text(encoding="utf-8"))
        (intro.saved / "Intro.md").unlink()
        assert intro.of("New/Intro.md") == "Shed build"

    def test_its_text_changed_where_it_is(self, intro):
        intro.write("Intro.md", "# Intro\n\nAll new words.\n")
        assert intro.of("Intro.md") == "Shed build"
        (intro.saved / "Intro.md").rename(intro.saved / "Opening.md")
        assert intro.of("Opening.md") == "Shed build"

    def test_a_program_that_saves_by_replacing(self, intro):
        (intro.saved / "Intro.md").unlink()
        assert intro.of("Intro.md") == ""
        intro.clock.now += 2
        intro.write("Intro.md", "# Intro\n\nOther words.\n")
        assert intro.of("Intro.md") == "Shed build" and intro.lost() == []

    def test_another_that_takes_the_name_much_later_is_not_it(self, intro):
        (intro.saved / "Intro.md").unlink()
        assert intro.of("Intro.md") == ""
        intro.again()
        intro.write("Intro.md", "# Intro\n\nFor another film.\n")
        assert intro.of("Intro.md") == "" and intro.lost() == ["Intro"]

    def test_the_same_one_that_comes_back_is(self, intro):
        text = (intro.saved / "Intro.md").read_text(encoding="utf-8")
        (intro.saved / "Intro.md").unlink()
        assert intro.of("Intro.md") == ""
        intro.again()
        intro.write("Intro.md", text)
        assert intro.of("Intro.md") == "Shed build" and intro.lost() == []

    def test_renamed_and_another_put_in_its_place(self, intro):
        (intro.saved / "Intro.md").rename(intro.saved / "Opening.md")
        intro.write("Intro.md", "# Intro\n\nFor another film.\n")
        assert (intro.of("Intro.md"), intro.of("Opening.md")) == ("", "Shed build")

    def test_a_copy_of_how_it_was_doesnt_take_the_label(self, intro):
        intro.write("Intro old.md", (intro.saved / "Intro.md").read_text(encoding="utf-8"))
        intro.write("Intro.md", "# Intro\n\nAll new words.\n")
        assert (intro.of("Intro.md"), intro.of("Intro old.md")) == ("Shed build", "")

    def test_a_copy_by_another_name_is_not_taken_for_it(self, intro):
        intro.write("Backup.md", (intro.saved / "Intro.md").read_text(encoding="utf-8"))
        (intro.saved / "Intro.md").unlink()
        assert intro.of("Backup.md") == "" and intro.lost() == ["Intro"]

    def test_renamed_and_changed_at_once_is_said_not_guessed(self, intro):
        (intro.saved / "Intro.md").rename(intro.saved / "Opening.md")
        intro.write("Opening.md", "# Opening\n\nAll new words.\n")
        assert intro.of("Opening.md") == ""
        assert intro.p.unmatched()[0]["project"] == intro.shed and intro.lost() == ["Intro"]
        intro.p.let_go(intro.p.unmatched()[0]["key"])
        assert intro.lost() == []

    def test_put_somewhere_by_hand_settles_it(self, intro):
        (intro.saved / "Intro.md").unlink()
        intro.of("Intro.md")
        intro.again()
        ref = intro.write("Intro.md", "# Intro\n\nFor another film.\n")
        intro.p.put_script(ref, intro.garden)
        assert intro.of("Intro.md") == "Garden" and intro.lost() == []

    def test_the_folder_not_there_says_nothing(self, intro):
        away = intro.saved.with_name("away")
        intro.saved.rename(away)
        intro.again()
        assert intro.lost() == []
        away.rename(intro.saved)
        assert intro.of("Intro.md") == "Shed build"


class TestTheSameNameOrText:
    @pytest.fixture
    def twins(self, intro):
        for folder, pid in (("A", intro.shed), ("B", intro.garden)):
            intro.p.put_script(intro.write(f"{folder}/Hello.md", "# Hello\n\nThe same words.\n"), pid)
        return intro

    def test_each_keeps_its_own(self, twins):
        assert (twins.of("A/Hello.md"), twins.of("B/Hello.md")) == ("Shed build", "Garden")

    def test_both_renamed_are_told_apart_as_files(self, twins):
        (twins.saved / "A/Hello.md").rename(twins.saved / "One.md")
        (twins.saved / "B/Hello.md").rename(twins.saved / "Two.md")
        assert (twins.of("One.md"), twins.of("Two.md")) == ("Shed build", "Garden")

    def test_both_copied_can_be_either_so_neither(self, twins):
        for folder in "AB":
            twins.write(f"{folder}2/Hello.md", "# Hello\n\nThe same words.\n")
            (twins.saved / folder / "Hello.md").unlink()
        assert (twins.of("A2/Hello.md"), twins.of("B2/Hello.md")) == ("", "") and twins.lost() == ["Hello", "Hello"]

    def test_one_deleted_doesnt_take_the_others(self, twins):
        (twins.saved / "A/Hello.md").unlink()
        assert twins.of("B/Hello.md") == "Garden" and twins.lost() == ["Hello"]


class TestGoogleDrive:
    @pytest.fixture
    def doc(self, intro):
        ref = intro.write("Ep 1.md", root=intro.drive_dir)
        intro.ids = {"doc1": "Ep 1.md"}
        assert intro.p.put_script(ref, intro.shed)
        return intro

    def test_renamed_and_rewritten_there(self, doc):
        (doc.drive_dir / "Ep 1.md").unlink()
        doc.write("Film/Episode one.md", "Other words.", root=doc.drive_dir)
        doc.ids = {"doc1": "Film/Episode one.md"}
        assert doc.of("Film/Episode one.md", "extras") == "Shed build"

    def test_another_doc_that_takes_its_name(self, doc):
        doc.write("Episode one.md", root=doc.drive_dir)
        doc.ids = {"doc1": "Episode one.md", "doc2": "Ep 1.md"}
        assert (doc.of("Ep 1.md", "extras"), doc.of("Episode one.md", "extras")) == ("", "Shed build")

    def test_gone_and_back(self, doc):
        doc.ids = {}
        assert doc.of("Ep 1.md", "extras") == "" and doc.lost() == ["Ep 1"]
        doc.again()
        doc.ids = {"doc1": "Ep 1.md"}
        assert doc.of("Ep 1.md", "extras") == "Shed build" and doc.lost() == []

    def test_its_list_not_readable_says_nothing(self, doc):
        doc.ids = None
        doc.again()
        assert doc.lost() == []
        doc.ids = {"doc1": "Ep 1.md"}
        assert doc.of("Ep 1.md", "extras") == "Shed build"


class TestItsFile:
    def test_one_change_ago_is_kept_and_used_if_it_is_damaged(self, intro):
        intro.p.put_recording("2026-12-22_10-00-00", intro.garden)
        damaged = (intro.takes / FILE).read_bytes()[:80]
        (intro.takes / FILE).write_bytes(damaged)
        p = intro.again()
        assert intro.of("Intro.md") == "Shed build" and "damaged" in p.problem
        assert [f.read_bytes() for f in intro.takes.glob("projects.damaged-*.json")] == [damaged]
        assert p.put_recording("2026-12-22_10-00-00", intro.garden)

    def test_both_damaged_starts_again_and_keeps_them(self, intro):
        intro.p.choose(intro.shed)
        for name in (FILE, SPARE):
            (intro.takes / name).write_text("{", encoding="utf-8")
        assert intro.again().listed() == [] and len(list(intro.takes.glob("projects*.damaged-*"))) == 2
        assert (intro.saved / "Intro.md").is_file()

    def test_one_that_cant_be_read_is_never_written_over(self, intro, monkeypatch):
        before = files(intro.takes)

        def refuse(self, *a, **k):
            raise PermissionError("no")
        with monkeypatch.context() as m:
            m.setattr(Path, "read_text", refuse)
            p = intro.again()
        assert p.read_only and p.problem and p.make("X") is None and not p.put_recording("s", "") and files(intro.takes) == before

    def test_a_newer_versions_is_shown_and_left(self, intro):
        data = json.loads((intro.takes / FILE).read_text(encoding="utf-8"))
        (intro.takes / FILE).write_text(json.dumps({**data, "version": 2, "new": 1}), encoding="utf-8")
        before = files(intro.takes)
        p = intro.again()
        assert intro.of("Intro.md") == "Shed build" and not p.rename(intro.shed, "Y") and files(intro.takes) == before

    def test_a_full_card_leaves_the_old_one_and_says(self, intro, monkeypatch):
        before = (intro.takes / FILE).read_bytes()

        def full(*a, **k):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(mod, "write_safely", full)
        intro.p.make("Another")
        assert intro.p.problem == mod.UNSAVED and (intro.takes / FILE).read_bytes() == before

    def test_nothing_is_written_while_nothing_changes(self, intro):
        before = files(intro.takes)
        for _ in range(3):
            intro.of("Intro.md")
        intro.again()
        assert files(intro.takes) == before

    def test_killed_while_writing_it_is_always_whole(self, tmp_path):
        """The program is ended without warning, again and again, in the middle of saving."""
        code = ("import sys; from src.autocue.projects import Projects\np = Projects(sys.argv[1], lambda: {})\n"
                "print('on', flush=True)\nwhile True: p.make('Project %d' % len(p.listed())) if len(p.listed()) < 400 else p.remove(p.listed()[0]['id'])")
        root = Path(__file__).parents[1]
        for i in range(6):
            run = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], cwd=root, stdout=subprocess.PIPE)
            assert run.stdout.readline().strip() == b"on"
            time.sleep(0.08 + i * 0.06)
            run.kill()
            run.wait()
            run.stdout.close()
            p = Projects(tmp_path, lambda: {})
            assert p.problem == "" and p.listed()
        assert not list(tmp_path.glob("*damaged*"))


class TestFoldersIntoProjects:
    REC = [{"stamp": "2026-12-01_10-00-00", "script": {"filename": "Shed/One.md", "source": "saved"}},
           {"stamp": "2026-12-02_10-00-00", "script": {"filename": "Freestyle/F.md", "source": "saved"}},
           {"stamp": "2026-12-03_10-00-00", "script": {"filename": "Top.md", "source": "saved"}},
           {"stamp": "2026-12-04_10-00-00", "script": {"filename": "Shed/Gone.md", "source": "saved"}},
           {"stamp": "2026-12-05_10-00-00", "script": None}]

    @pytest.fixture
    def old(self, place):
        for name in ("Shed/One.md", "Shed/Two.md", "Freestyle/F.md", "Top.md"):
            place.write(name)
        (place.saved / "Empty").mkdir()
        return place

    def test_once_with_nothing_touched(self, old):
        before = files(old.saved)
        assert old.p.folders_plan(self.REC) == {"projects": 2, "scripts": 2, "recordings": 2, "freestyles left in Unsorted": 1}
        assert old.p.from_folders(self.REC) and not old.p.from_folders(self.REC) and not old.again().from_folders(self.REC)
        assert files(old.saved) == before and (old.saved / "Empty").is_dir()
        assert [old.of(n) for n in ("Shed/One.md", "Shed/Two.md", "Freestyle/F.md", "Top.md")] == ["Shed", "Shed", "", ""]
        assert [(old.p.get(old.p.of_recording(r["stamp"])) or {}).get("name", "") for r in self.REC] == ["Shed", "", "", "Shed", ""]
        kept = json.loads((old.takes / BEFORE).read_text(encoding="utf-8"))
        assert kept["folders"]["Freestyle"]["scripts"] == ["Freestyle/F.md"] and kept["projects"]["projects"] == []

    def test_undone_for_good(self, old):
        old.p.from_folders(self.REC)
        assert old.p.undo_folders() and not old.p.undo_folders()
        assert old.p.listed() == [] and old.of("Shed/One.md") == "" and not old.again().from_folders(self.REC)

    def test_undone_leaves_what_was_put_there_by_hand(self, old):
        old.p.from_folders(self.REC)
        old.p.put_script({"filename": "Top.md", "source": "saved"}, old.p.named("Shed")["id"])
        old.p.undo_folders()
        assert [p["name"] for p in old.p.listed()] == ["Shed"] and (old.of("Top.md"), old.of("Shed/One.md")) == ("Shed", "")

    def test_not_done_if_how_it_was_cant_be_kept(self, old, monkeypatch):
        def full(*a, **k):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(mod, "write_safely", full)
        assert not old.p.from_folders(self.REC) and old.p.listed() == [] and old.p.data["folders"] is None


# ------------------------------------------------------------ in the app


@pytest.fixture
def web(tmp_path):
    server = WebServer(takes_dir=str(tmp_path / "takes"))

    async def broadcast(message):
        server.said = [*getattr(server, "said", []), message]
    server.broadcast = broadcast
    server.saved_dir.mkdir(parents=True)
    server.shed = server.projects.make("Shed")
    server.garden = server.projects.make("Garden")
    return server


def add(web, name, pid):
    (web.saved_dir / name).parent.mkdir(exist_ok=True)
    (web.saved_dir / name).write_text(f"# {name}\n\nHello there.\n", encoding="utf-8")
    web.projects.put_script({"filename": name, "source": "saved"}, pid)


def where(web):
    return {i["filename"]: (web.projects.get(i["project"]) or {}).get("name", "") for i in web._get_sample_scripts()["saved"]}


class TestInTheApp:
    async def test_renamed_and_moved(self, web):
        add(web, "Intro.md", web.shed)
        await web._on_rename_script_message(None, {"filename": "Intro.md", "name": "Opening"})
        (web.saved_dir / "Two").mkdir()
        await web._on_move_script_message(None, {"filename": "Opening.md", "folder": "Two"})
        assert where(web) == {"Two/Opening.md": "Shed"}
        await web._on_rename_folder_message(None, {"folder": "Two", "name": "Three"})
        assert where(web) == {"Three/Opening.md": "Shed"} and web.projects.unmatched() == []

    async def test_deleted_and_undone(self, web):
        add(web, "Intro.md", web.shed)
        await web._on_delete_script_message(None, {"filename": "Intro.md"})
        assert where(web) == {} and web.projects.unmatched() == []
        await web._on_restore_script_message(None, {"filename": "Intro.md"})
        assert where(web) == {"Intro.md": "Shed"}

    async def test_undone_beside_a_new_one_of_its_name(self, web):
        add(web, "Intro.md", web.shed)
        await web._on_delete_script_message(None, {"filename": "Intro.md"})
        add(web, "Intro.md", web.garden)
        await web._on_restore_script_message(None, {"filename": "Intro.md"})
        assert where(web) == {"Intro.md": "Garden", "Intro 2.md": "Shed"}

    async def test_undone_once_its_project_has_gone(self, web):
        add(web, "Intro.md", web.shed)
        await web._on_delete_script_message(None, {"filename": "Intro.md"})
        web.projects.remove(web.shed)
        await web._on_restore_script_message(None, {"filename": "Intro.md"})
        assert where(web) == {"Intro.md": ""}

    async def test_a_new_one_and_a_copy(self, web):
        web.projects.choose(web.garden)
        await web._on_new_script_message(None, {"name": "Fresh"})
        add(web, "Intro.md", web.shed)
        await web._on_copy_script_message(None, {"filename": "Intro.md", "source": "saved"})
        assert where(web) == {"Fresh.md": "Garden", "Intro.md": "Shed", "Intro copy.md": "Shed"}

    async def test_edited_then_renamed_by_an_older_version(self, web, tmp_path):
        add(web, "Intro.md", web.shed)
        web._set_loaded("Intro.md", "saved")
        web._autosave("# Intro\n\nNew words.\n")
        (web.saved_dir / "Intro.md").rename(web.saved_dir / "Opening.md")
        assert where(WebServer(takes_dir=str(tmp_path / "takes"))) == {"Opening.md": "Shed"}

    def test_every_script_is_listed_whatever_becomes_of_its_label(self, web):
        add(web, "Intro.md", web.shed)
        web.projects.data["scripts"]["x"] = {"filename": "Never.md", "source": "saved", "project": web.shed, "text": ""}
        web.projects.data["scripts"]["y"] = {"filename": "Intro.md", "source": "nowhere", "project": "gone", "text": ""}
        assert where(web) == {"Intro.md": "Shed"} and [u["name"] for u in web.projects.unmatched()] == ["Never"]


def take(web, stamp_at):
    check = web.line_check
    check.wall = lambda: stamp_at
    check.start_session(fresh=True)
    check.results = [{"id": 1, "sentence": 0, "text": "Hello there."}]
    return check


class TestRecordings:
    async def test_in_the_project_it_was_begun_in(self, web, monkeypatch):
        web.projects.choose(web.shed)
        check = take(web, 1797900000)
        monkeypatch.setattr(check, "cutlist_rows", lambda results: [])
        assert web.projects.data["recordings"] == {}            # nothing said yet: nothing to label
        web.projects.choose(web.garden)                         # only the next one goes there
        check._save()
        stamp = check.stamp
        assert web.projects.of_recording(stamp) == web.shed and check.recordings()[0]["project"] == web.shed
        web.projects.put_recording(stamp, web.garden)           # moved by hand while it goes on
        check._save()
        assert web.projects.of_recording(stamp) == web.garden
        await web._on_delete_recording_message(None, {"stamp": stamp})
        assert web.projects.of_recording(stamp) == web.garden and not check.recordings()     # in the bin, and known if it comes back

    async def test_a_scripts_own_project_before_the_one_chosen(self, web, monkeypatch):
        add(web, "Intro.md", web.garden)
        web.projects.choose(web.shed)
        web.line_check.script_ref = {"filename": "Intro.md", "source": "saved"}
        check = take(web, 1797900000)
        monkeypatch.setattr(check, "cutlist_rows", lambda results: [])
        check._save()
        assert web.projects.of_recording(check.stamp) == web.garden

    def test_one_without_a_label_is_unsorted(self, web):
        assert web.projects.of_recording("2026-01-01_10-00-00") == ""

    def test_its_own_file_says_nothing_of_projects(self, web, monkeypatch):
        """An older version rewrites that file from a fixed list, and would drop it."""
        web.projects.choose(web.shed)
        check = take(web, 1797900000)
        monkeypatch.setattr(check, "cutlist_rows", lambda results: [])
        check._save()
        about = json.loads((Path(web.media_dir) / f"session_{check.stamp}.json").read_text(encoding="utf-8"))
        assert "project" not in about


def test_only_its_own_files_are_ever_written():
    source = (Path(mod.__file__)).read_text(encoding="utf-8")
    assert not any(word in source for word in ("unlink", "rmtree", "os.remove", ".rename(", "shutil", "write_text", "write_bytes"))
    assert source.count(".replace(self.folder /") == 1          # a damaged list of its own, set aside
