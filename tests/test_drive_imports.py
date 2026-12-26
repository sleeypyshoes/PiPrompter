"""
Google Drive's scripts behind an import list: only the imported ones are in the lists, they go on following Drive,
and neither an edit made here nor one made in Drive is ever lost. The Drive here is a pretend one, and it is only read.
"""

import json
from pathlib import Path

import pytest

from src.autocue.drive_sync import DriveError, DriveSync, load_manifest
from src.autocue.server import WebServer

STAMP = "2026-12-21_10-00-00"


class Drive:
    def __init__(self):
        self.files = {}
        self.off = False

    def put(self, fid, name, text):
        self.files[fid] = {"id": fid, "name": name, "modified": None, "text": text}

    async def list_files(self):
        if self.off:
            raise DriveError("cannot reach Google Drive")
        return [{k: f[k] for k in ("id", "name", "modified")} for f in self.files.values()]

    async def get_file(self, fid):
        if self.off:
            raise DriveError("cannot reach Google Drive")
        return dict(self.files[fid])


class Ws:
    def __init__(self):
        self.said = []

    async def send_json(self, message):
        self.said.append(message)


class Desk:
    def __init__(self, tmp):
        self.tmp, self.drive, self.ws, self.told = tmp, Drive(), Ws(), []
        for fid, name in (("a1", "Intro"), ("b2", "Tour"), ("c3", "Series/Ep 1")):
            self.drive.put(fid, name, f"# {name}\n\nThe words of {name}.")
        self.start()

    def start(self):
        (self.tmp / "drive").mkdir(exist_ok=True)
        self.web = WebServer(samples_dir=str(self.tmp / "samples"), scripts_folder=str(self.tmp / "drive"), takes_dir=str(self.tmp / "takes"))

        async def broadcast(message):
            self.told.append(message)
        self.web.broadcast = broadcast
        self.web.drive = DriveSync(self.drive, self.tmp / "drive", self.web.on_scripts_changed, on_state=self.web.on_drive_state,
                                   keep=self.web.drive_in_use)
        return self

    async def sync(self):
        await self.web.drive.sync_once()

    async def ask(self, **what):
        await self.web._on_project_message(self.ws, what)
        return self.ws.said[-1]

    async def bring(self, *ids):
        return await self.ask(do="import", items=[{"id": i} for i in ids])

    async def load(self, filename, source="extras"):
        await self.web._on_load_sample_message(None, {"filename": filename, "source": source})

    async def edit(self, text):
        await self.web._on_script_message(None, {"text": text})

    def lists(self):
        return self.web._get_sample_scripts()

    def names(self, group="extras"):
        return sorted(s["filename"] for s in self.lists()[group])

    def recording(self, filename, source="extras", stamp=STAMP):
        out = self.web.line_check.out_dir
        out.mkdir(parents=True, exist_ok=True)
        (out / f"session_{stamp}.json").write_text(json.dumps({"version": 1, "name": "Read", "takes": 1, "lines": 1, "text": "x",
                                                              "script": {"filename": filename, "source": source}}), encoding="utf-8")
        (out / f"lines_{stamp}.jsonl").write_text('{"id": 1, "sentence": 0, "text": "Hello."}\n', encoding="utf-8")

    def script_of(self, stamp=STAMP):
        return json.loads((self.web.line_check.out_dir / f"session_{stamp}.json").read_text(encoding="utf-8"))["script"]


@pytest.fixture
async def desk(tmp_path):
    d = Desk(tmp_path)
    await d.sync()
    d.web.imports.settle((), {})
    return d


class TestTheLists:
    async def test_only_the_imported_are_in_them(self, desk):
        assert desk.names() == []
        assert {i["id"]: i["added"] for i in desk.lists()["importable"]} == {"a1": False, "b2": False, "c3": False}
        pid = (await desk.ask(do="make", name="Shed"))["id"]
        await desk.ask(do="choose", id=pid)
        assert (await desk.bring("a1", "c3"))["ok"]
        assert desk.names() == ["Intro.md", "Series/Ep 1.md"]
        for s in desk.lists()["extras"]:
            assert s["project"] == pid and s["drive"]["updated"] > 0 and s["drive"]["state"] == "" and not s["drive"]["gone"]
        assert {i["id"]: (i["added"], i["project"]) for i in desk.lists()["importable"]} == {"a1": (True, pid), "b2": (False, ""), "c3": (True, pid)}

    async def test_importing_undone_and_nothing_twice(self, desk):
        done = await desk.bring("a1")
        assert (await desk.bring("a1"))["ok"] is False and (await desk.bring("nothing"))["ok"] is False
        assert (await desk.ask(do="undo", undo=done["undo"]))["ok"]
        assert desk.names() == [] and len(desk.lists()["importable"]) == 3

    async def test_taken_out_it_stays_in_drive_and_comes_back(self, desk):
        pid = (await desk.ask(do="make", name="Shed"))["id"]
        await desk.ask(do="choose", id=pid)
        await desk.bring("a1")
        out = await desk.ask(do="unimport", id="a1")
        assert out["ok"] and desk.names() == [] and "a1" in desk.drive.files and (desk.tmp / "drive" / "Intro.md").exists()
        assert (await desk.ask(do="undo", undo=out["undo"]))["ok"]
        assert desk.lists()["extras"][0]["project"] == pid

    async def test_not_taken_out_while_it_is_read(self, desk):
        await desk.bring("a1")
        await desk.load("Intro.md")
        desk.web.is_prompting = True
        assert (await desk.ask(do="unimport", id="a1"))["ok"] is False and desk.names() == ["Intro.md"]

    async def test_a_scripts_folder_that_is_not_drive_is_as_before(self, tmp_path):
        (tmp_path / "mine").mkdir()
        (tmp_path / "mine" / "show.md").write_text("Hi.", encoding="utf-8")
        web = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "mine"), takes_dir=str(tmp_path / "takes"))
        assert [s["filename"] for s in web._get_sample_scripts()["extras"]] == ["show.md"] and web._get_sample_scripts()["importable"] == []


class TestTheFirstStart:
    async def test_those_in_use_stay_and_the_rest_go_behind_the_button(self, tmp_path):
        desk = Desk(tmp_path)
        await desk.sync()
        pid = desk.web.projects.make("Shed")
        desk.web.projects.put_script({"filename": "Tour.md", "source": "extras"}, pid)
        desk.recording("Series/Ep 1.md")
        assert desk.names() == ["Series/Ep 1.md", "Tour.md"]        # before it is noted, too
        before = {p: p.read_bytes() for p in (tmp_path / "drive").rglob("*") if p.is_file()}
        desk.web.imports.settle(desk.web._drive_found(), desk.web._drive_ids())
        desk.start()
        assert desk.web.imports.settled and desk.names() == ["Series/Ep 1.md", "Tour.md"]
        assert desk.script_of() == {"filename": "Series/Ep 1.md", "source": "extras"}
        assert {p: p.read_bytes() for p in (tmp_path / "drive").rglob("*") if p.is_file()} == before

    async def test_only_once(self, desk):
        desk.recording("Intro.md")
        desk.web.imports.settle(desk.web._drive_found(), desk.web._drive_ids())
        assert desk.names() == []

    async def test_a_damaged_file_is_kept_and_a_newer_one_left_alone(self, desk, tmp_path):
        file = tmp_path / "takes" / "drive-imports.json"
        file.write_text("{oh", encoding="utf-8")
        desk.start()
        assert not desk.web.imports.settled and list((tmp_path / "takes").glob("drive-imports.damaged-*.json"))
        file.write_text(json.dumps({"version": 99, "scripts": {}}), encoding="utf-8")
        desk.start()
        assert (await desk.bring("a1"))["ok"] is False and json.loads(file.read_text(encoding="utf-8"))["version"] == 99


class TestFollowingDrive:
    async def test_an_edit_in_drive_arrives(self, desk):
        await desk.bring("a1")
        await desk.load("Intro.md")
        desk.drive.put("a1", "Intro", "Better words.")
        desk.told.clear()
        await desk.sync()
        assert desk.web.script_text.strip() == "Better words."
        assert any(m["type"] == "scripts_refreshed" for m in desk.told)     # when it was updated is in the list

    async def test_not_during_a_read(self, desk):
        await desk.bring("a1")
        await desk.load("Intro.md")
        was = desk.web.script_text
        desk.web.is_prompting = True
        desk.drive.put("a1", "Intro, again", "Better words.")           # renamed as well
        await desk.sync()
        assert desk.web.script_text == was and desk.web._drive_state()["waiting"]
        desk.web.is_prompting = False
        await desk.web.drive_after_read()
        assert desk.web.script_text.strip() == "Better words."

    async def test_a_freestyle_has_its_words_first(self, desk):
        await desk.bring("a1")
        await desk.load("Intro.md")
        desk.web.drive_waiting, desk.web.free.phase = True, "transcribing"
        await desk.web.drive_after_read()
        assert desk.web.drive_waiting

    async def test_renamed_in_drive_all_that_is_its_goes_with_it(self, desk):
        pid = (await desk.ask(do="make", name="Shed"))["id"]
        await desk.ask(do="choose", id=pid)
        await desk.bring("a1")
        desk.recording("Intro.md")
        await desk.load("Intro.md")
        desk.drive.put("a1", "Series/Opening", desk.drive.files["a1"]["text"])
        await desk.sync()
        assert desk.names() == ["Series/Opening.md"] and desk.lists()["extras"][0]["project"] == pid
        assert desk.script_of()["filename"] == "Series/Opening.md" == desk.web.loaded_script_filename

    async def test_two_that_swap_names_keep_their_own(self, desk):
        await desk.bring("a1", "b2")
        desk.recording("Intro.md")
        desk.recording("Tour.md", stamp="2026-12-21_11-00-00")
        a, b = desk.drive.files["a1"], desk.drive.files["b2"]
        desk.drive.put("a1", "Tour", a["text"])
        desk.drive.put("b2", "Intro", b["text"])
        await desk.sync()
        assert "words of Intro" in (desk.tmp / "drive" / "Tour.md").read_text(encoding="utf-8")
        assert "words of Tour" in (desk.tmp / "drive" / "Intro.md").read_text(encoding="utf-8")
        assert desk.script_of()["filename"] == "Tour.md" and desk.script_of("2026-12-21_11-00-00")["filename"] == "Intro.md"

    async def test_deleted_in_drive_an_imported_one_stays(self, desk):
        await desk.bring("a1")
        del desk.drive.files["a1"], desk.drive.files["b2"]
        await desk.sync()
        assert desk.names() == ["Intro.md"] and desk.lists()["extras"][0]["drive"]["gone"]
        assert not (desk.tmp / "drive" / "Tour.md").exists()        # not imported: it goes, as it always has
        await desk.sync()
        assert desk.names() == ["Intro.md"]
        desk.drive.put("a1", "Intro", "Back again.")
        await desk.sync()
        assert not desk.lists()["extras"][0]["drive"]["gone"]

    async def test_one_of_its_name_in_its_place(self, desk):
        await desk.bring("a1")
        words = (desk.tmp / "drive" / "Intro.md").read_text(encoding="utf-8")
        del desk.drive.files["a1"]
        desk.drive.put("z9", "Intro", "Another script altogether.")
        await desk.sync()
        assert (desk.tmp / "drive" / "Intro.md").read_text(encoding="utf-8") == words
        assert load_manifest(desk.tmp / "drive")["z9"]["path"] != "Intro.md"

    async def test_kept_as_the_users_own(self, desk):
        pid = (await desk.ask(do="make", name="Shed"))["id"]
        await desk.ask(do="choose", id=pid)
        await desk.bring("a1")
        desk.recording("Intro.md")
        assert (await desk.ask(do="drive_own", id="a1"))["ok"] is False      # it is still in Drive
        del desk.drive.files["a1"]
        await desk.sync()
        assert (await desk.ask(do="drive_own", id="a1"))["ok"]
        assert desk.names() == [] and desk.names("saved") == ["Intro.md"] and desk.lists()["saved"][0]["project"] == pid
        assert desk.script_of() == {"filename": "Intro.md", "source": "saved"}

    async def test_offline_it_opens_from_its_copy(self, desk):
        await desk.bring("a1")
        desk.drive.off = True
        await desk.sync()
        await desk.load("Intro.md")
        assert "words of Intro" in desk.web.script_text and desk.web._drive_state()["problem"] == "offline"


class TestEditedInBoth:
    async def edited(self, desk):
        pid = (await desk.ask(do="make", name="Shed"))["id"]
        await desk.ask(do="choose", id=pid)
        await desk.bring("a1")
        desk.recording("Intro.md")
        await desk.load("Intro.md")
        await desk.edit("My own words.")
        return pid

    async def test_the_edited_one_stands_for_it(self, desk):
        pid = await self.edited(desk)
        lists = desk.lists()
        assert lists["extras"] == [] and len(lists["saved"]) == 1
        mine = lists["saved"][0]
        assert mine["project"] == pid and mine["drive"]["id"] == "a1" and mine["drive"]["state"] == "changed"
        assert desk.script_of() == {"filename": mine["filename"], "source": "saved"}
        assert "words of Intro" in (desk.tmp / "drive" / "Intro.md").read_text(encoding="utf-8")
        await desk.edit("My own words, again.")
        assert len(desk.lists()["saved"]) == 1

    async def test_changed_in_drive_too_it_asks_and_neither_is_lost(self, desk):
        await self.edited(desk)
        desk.drive.put("a1", "Intro", "Drive's new words.")
        await desk.sync()
        mine = desk.lists()["saved"][0]
        assert mine["drive"]["state"] == "both" and desk.web.script_text == "My own words."
        assert (desk.web.saved_dir / mine["filename"]).read_text(encoding="utf-8").strip() == "My own words."
        assert "Drive's new words" in (desk.tmp / "drive" / "Intro.md").read_text(encoding="utf-8")

    async def test_keep_mine_until_drive_changes_again(self, desk):
        await self.edited(desk)
        desk.drive.put("a1", "Intro", "Drive's new words.")
        await desk.sync()
        kept = await desk.ask(do="drive_keep", id="a1")
        assert kept["ok"] and desk.lists()["saved"][0]["drive"]["state"] == "changed"
        assert (await desk.ask(do="undo", undo=kept["undo"]))["ok"] and desk.lists()["saved"][0]["drive"]["state"] == "both"
        await desk.ask(do="drive_keep", id="a1")
        desk.drive.put("a1", "Intro", "Newer still.")
        await desk.sync()
        assert desk.lists()["saved"][0]["drive"]["state"] == "both"

    async def test_use_drives_and_mine_is_kept(self, desk):
        pid = await self.edited(desk)
        desk.recording(desk.names("saved")[0], "saved", "2026-12-21_12-00-00")      # made of the edited words
        desk.drive.put("a1", "Intro", "Drive's new words.")
        await desk.sync()
        assert (await desk.ask(do="drive_use", id="a1"))["ok"]
        lists = desk.lists()
        assert [s["filename"] for s in lists["extras"]] == ["Intro.md"] and lists["extras"][0]["project"] == pid
        assert len(lists["saved"]) == 1 and lists["saved"][0]["name"].endswith("(my edit)") and lists["saved"][0]["project"] == pid
        assert (desk.web.saved_dir / lists["saved"][0]["filename"]).read_text(encoding="utf-8").strip() == "My own words."
        assert desk.web.script_text.strip() == "Drive's new words."
        assert desk.script_of() == {"filename": "Intro.md", "source": "extras"}
        assert desk.script_of("2026-12-21_12-00-00") == {"filename": lists["saved"][0]["filename"], "source": "saved"}

    async def test_not_during_a_read_of_it(self, desk):
        await self.edited(desk)
        desk.web.is_prompting = True
        assert (await desk.ask(do="drive_use", id="a1"))["ok"] is False and desk.web.script_text == "My own words."

    async def test_renamed_here_and_deleted_here(self, desk):
        await self.edited(desk)
        await desk.web._on_rename_script_message(None, {"filename": desk.names("saved")[0], "name": "Mine"})
        assert desk.lists()["saved"][0]["drive"]["id"] == "a1"
        await desk.load("Tour.md")
        await desk.web._on_delete_script_message(desk.ws, {"filename": "Mine.md"})
        assert desk.names("saved") == [] == desk.names() and "a1" in desk.drive.files
        await desk.web._on_restore_script_message(desk.ws, {"filename": "Mine.md"})
        assert desk.lists()["saved"][0]["drive"]["id"] == "a1"

    async def test_the_same_edit_in_both_is_no_disagreement(self, desk):
        await self.edited(desk)
        desk.drive.put("a1", "Intro", "My own words.\n")
        await desk.sync()
        assert desk.lists()["saved"][0]["drive"]["state"] == "changed"

    async def test_one_that_is_not_imported_is_a_script_of_its_own(self, desk):
        await desk.load("Tour.md")
        await desk.edit("Other words.")
        assert "drive" not in desk.lists()["saved"][0] and desk.names() == []
        assert Path(desk.tmp / "drive" / "Tour.md").exists()


class TestThePages:
    STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
    REMOTE = (STATIC / "remote.html").read_text(encoding="utf-8")
    GLASS = (STATIC / "index.html").read_text(encoding="utf-8")

    def test_drive_is_behind_one_button_on_every_screen(self):
        assert self.REMOTE.count(">Import from Google Drive…</button>") == 1 and self.GLASS.count(">Import from Google Drive…</button>") == 1
        assert 'data-tab="drive"' not in self.REMOTE and "libDriveTab" not in self.REMOTE

    def test_the_glass_shows_one_project_at_a_time_drive_or_not(self):
        assert "all.filter(s => ((s.source || 'samples') === 'samples' ? !(parted && ptOf(pj.current).length) : pjHere(s)))" in self.GLASS

    def test_both_say_plainly_when_drive_is_out_of_reach(self):
        for page in (self.REMOTE.replace("\\'", "'"), self.GLASS):
            for words in ("Google Drive isn't connected to this prompter.", "Can't reach Google Drive. Is the prompter on the internet?", "Already in "):
                assert words in page, words

    def test_both_ask_which_one_when_both_changed(self):
        for page in (self.REMOTE.replace("\\'", "'"), self.GLASS):
            assert "Keep mine" in page and "Use Drive's" in page and "Go back to Drive's" in page

    def test_search_points_at_the_import_list(self):
        assert "in Google Drive, not imported." in self.REMOTE and "import: () => impOpen($('lib-find').value.trim())" in self.REMOTE

    def test_a_long_list_on_a_phone_scrolls_above_the_bottom_buttons(self):
        # position: relative outside the wide layout made the tab as tall as its list, with the buttons on top of it
        assert "\n    #tab-scripts { position: relative" not in self.REMOTE
