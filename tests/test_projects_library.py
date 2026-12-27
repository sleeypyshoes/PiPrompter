"""
Projects, step 2: choosing one on the phone and the computer, and moving things into it. What the page asks (the
`project` message), what can be undone, and that no file of the user's is touched by any of it.
"""

import json
from pathlib import Path

import pytest

from src.autocue.server import WebServer

PAGE = (Path(__file__).parents[1] / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")


class Ws:
    def __init__(self):
        self.said = []

    async def send_json(self, message):
        self.said.append(message)


class Desk:
    def __init__(self, tmp):
        self.takes = tmp / "takes"
        self.web = WebServer(takes_dir=str(self.takes), samples_dir=str(tmp / "samples"))
        self.ws, self.told = Ws(), []

        async def broadcast(message):
            self.told.append(message)
        self.web.broadcast = broadcast

    async def ask(self, **what):
        await self.web._on_project_message(self.ws, what)
        return self.ws.said[-1]

    def script(self, name):
        path = self.web.saved_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {name}\n\nThe words of {name}.\n", encoding="utf-8")
        return {"filename": name, "source": "saved"}

    def recording(self, stamp):
        (Path(self.web.media_dir) / f"session_{stamp}.json").write_text(json.dumps({"version": 1, "name": "Read", "takes": 1, "lines": 1}), encoding="utf-8")
        (Path(self.web.media_dir) / f"lines_{stamp}.jsonl").write_text('{"id": 1, "sentence": 0, "text": "Hello."}\n', encoding="utf-8")
        return {"stamp": stamp}

    def of(self, item):
        p = self.web.projects
        return p.of_recording(item["stamp"]) if "stamp" in item else p.of_script(item)

    def files(self):
        return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in self.takes.rglob("*") if p.is_file() and "projects" not in p.name}


@pytest.fixture
def desk(tmp_path):
    return Desk(tmp_path)


class TestWhatThePageAsks:
    async def test_make_choose_and_rename(self, desk):
        made = await desk.ask(do="make", name="Shed build")
        assert made == {"type": "project_done", "do": "make", "ok": True, "id": made["id"], "undo": ""} and made["id"]
        assert desk.web.projects.current == ""                  # made, not chosen: that is asked for by itself
        assert (await desk.ask(do="choose", id=made["id"]))["ok"] and desk.web.projects.current == made["id"]
        assert (await desk.ask(do="rename", id=made["id"], name="Shed"))["ok"]
        assert desk.told[-1]["type"] == "projects" and desk.told[-1]["projects"][0]["name"] == "Shed"

    async def test_an_empty_name_is_refused_and_a_taken_one_is_that_project(self, desk):
        shed = await desk.ask(do="make", name="Shed")
        assert (await desk.ask(do="make", name="shed"))["id"] == shed["id"]
        for name in ("", "   ", None):
            assert (await desk.ask(do="make", name=name))["ok"] is False
        assert len(desk.web.projects.listed()) == 1

    async def test_several_moved_and_moved_back_at_once(self, desk):
        a, b = (await desk.ask(do="make", name="A"))["id"], (await desk.ask(do="make", name="B"))["id"]
        things = [desk.script("One.md"), desk.script("Two.md"), desk.recording("2026-12-21_10-00-00")]
        await desk.ask(do="put", id=a, items=things[:1])
        before = desk.files()
        done = await desk.ask(do="put", id=b, items=things)
        assert done["ok"] and done["undo"] and [desk.of(t) for t in things] == [b, b, b]
        assert (await desk.ask(do="undo", undo=done["undo"]))["ok"] and [desk.of(t) for t in things] == [a, "", ""]
        assert (await desk.ask(do="undo", undo=done["undo"]))["ok"] is False        # once only
        assert desk.files() == before

    async def test_moved_into_a_new_one_in_one_go(self, desk):
        one = desk.script("One.md")
        done = await desk.ask(do="make", name="New", items=[one])
        assert desk.of(one) == done["id"]
        await desk.ask(do="undo", undo=done["undo"])
        assert desk.of(one) == "" and [p["name"] for p in desk.web.projects.listed()] == ["New"]

    async def test_deleting_one_deletes_nothing_of_the_users(self, desk):
        one, two = desk.script("One.md"), desk.recording("2026-12-21_10-00-00")
        made = (await desk.ask(do="make", name="Shed", items=[one, two]))["id"]
        await desk.ask(do="choose", id=made)
        before = desk.files()
        gone = await desk.ask(do="remove", id=made)
        assert gone["ok"] and desk.of(one) == desk.of(two) == "" and desk.web.projects.current == "" and set(before) - set(desk.files()) == {str(desk.web.saved_dir / "One.md")}      # its words are in the bin
        assert (await desk.ask(do="undo", undo=gone["undo"]))["ok"] and desk.of(one) == desk.of(two) == made
        assert {k: v[0] for k, v in before.items()}.items() <= {k: v[0] for k, v in desk.files().items()}.items()

    async def test_folders_of_projects_are_one_deep(self, desk):
        shed = (await desk.ask(do="make", name="Shed"))["id"]
        films = await desk.ask(do="group_make", id=shed, name="Films")
        assert films["ok"] and desk.web.projects.get(shed)["group"] == films["id"]
        assert (await desk.ask(do="group", id=films["id"], group=films["id"]))["ok"] is False
        assert (await desk.ask(do="group_remove", id=films["id"]))["ok"] and not desk.web.projects.get(shed).get("group")

    async def test_nonsense_moves_nothing(self, desk):
        shed = (await desk.ask(do="make", name="Shed"))["id"]
        one = desk.script("One.md")
        for what in ({"do": "put", "id": "nowhere", "items": [one]}, {"do": "put", "id": shed, "items": "One.md"}, {"do": "put", "id": shed, "items": [5, None]},
                     {"do": "put", "id": shed, "items": [{"stamp": "../../etc"}]}, {"do": "undo", "undo": "99"}, {"do": "choose", "id": "nowhere"}, {"do": "remove", "id": "nowhere"}):
            await desk.ask(**what)
        assert desk.of(one) == "" and desk.web.projects.current == "" and desk.web.projects.data["recordings"] == {}

    async def test_only_the_last_twenty_can_be_undone(self, desk):
        shed = (await desk.ask(do="make", name="Shed"))["id"]
        one = desk.script("One.md")
        tokens = [(await desk.ask(do="put", id=to, items=[one]))["undo"] for to in [shed, ""] * 12]
        assert len(desk.web.projects_undo) == 20 and tokens[0] not in desk.web.projects_undo and tokens[-1] in desk.web.projects_undo

    async def test_a_list_that_can_only_be_read_changes_nothing(self, desk):
        shed = (await desk.ask(do="make", name="Shed"))["id"]
        one = desk.script("One.md")
        desk.web.projects.read_only = True
        for what in ({"do": "make", "name": "B"}, {"do": "rename", "id": shed, "name": "C"}, {"do": "remove", "id": shed}, {"do": "put", "id": shed, "items": [one]}, {"do": "choose", "id": shed}):
            assert (await desk.ask(**what))["ok"] is False, what
        assert [p["name"] for p in desk.web.projects.listed()] == ["Shed"] and desk.of(one) == ""


def test_a_file_held_for_a_moment_is_read_again(desk, monkeypatch):
    """Windows lends it to a virus check just after it was written: that is not a list that can't be read."""
    from src.autocue.projects import Projects
    desk.web.projects.make("Shed")
    desk.web.projects.settle()
    real, tries = Path.read_text, []

    def held(self, *a, **k):
        if "projects" in self.name and len(tries) < 3:
            tries.append(self.name)
            raise PermissionError(13, "in use")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", held)
    again = Projects(desk.web.projects.folder, lambda: {}, lambda: None)
    assert len(tries) == 3 and not again.read_only and [p["name"] for p in again.listed()] == ["Shed"]


class TestThePage:
    def test_one_way_in_and_several_at_once(self):
        for piece in ('id="lib-pick"', 'id="lib-sheet"', 'id="lib-sel"', 'id="lib-sel-move"', "case 'projects':", "case 'project_done':"):
            assert piece in PAGE

    def test_it_says_that_files_stay_and_nothing_is_deleted(self):
        assert "The files stay where they are." in PAGE and "You can restore it from the recycle bin." in PAGE and "You don’t have to use them." in PAGE

    def test_search_covers_every_project(self):
        assert "libNewest(true).filter" in PAGE and "'My scripts', libMine().filter(s => libIn(s, q))" in PAGE

    def test_nothing_of_the_old_new_folder_row_is_left(self):
        assert "new-folder" not in PAGE
