"""
One list of projects in the whole suite (26 Dec 2026: a project made in Studio was not on the prompter, and filming
more with a script already open went into the part filmed first). Studio keeps the list; here are its projects, their
parts, what is asked of Studio, and that each Film this makes a recording that says what it is for.
"""

import asyncio
import json
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.autocue import shoot
from src.autocue.projects import Projects
from src.autocue.server import WebServer

LATER = 4102444800000


def part(pid, name="Intro", script=None, **more):
    return {"id": pid, "name": name, "kind": "camera", "recordings": 0, "script": script, **more}


def project(pid, name, *parts):
    return {"id": pid, "name": name, "parts": list(parts)}


def film(pid, part_id, since=1000):
    return {"project": pid, "part": part_id, "from": since, "until": LATER}


@pytest.fixture
def labels(tmp_path):
    saved = tmp_path / "scripts"
    saved.mkdir()
    return Projects(tmp_path, lambda: {"saved": saved})


def names(labels):
    return [p["name"] for p in labels.state()["projects"]]


class TestTheListFromStudio:
    def test_its_projects_are_here_with_their_parts(self, labels):
        """The one made last comes last, as with those made here, and each part has only what is shown."""
        labels.from_studio([project("s2", "Newer"), project("s1", "Potato history", part("p1", junk=1))])
        assert names(labels) == ["Potato history", "Newer"]
        assert labels.state()["projects"][0]["parts"] == [
            {"id": "p1", "name": "Intro", "kind": "camera", "day": "", "recordings": 0, "script": None}]

    def test_one_of_the_same_name_is_that_project(self, labels):
        """Made in both before they were joined: its scripts stay in it."""
        mine = labels.make("Bike review")
        labels.from_studio([project("s1", "bike review")])
        assert [p["id"] for p in labels.state()["projects"]] == [mine] and labels.by_studio("s1")["id"] == mine

    def test_a_new_one_is_not_joined_to_an_old_one_of_its_name(self, labels):
        """27 Dec 2026: a new "Pizza Facts" became the old "pizza facts", with its scripts and all."""
        labels.from_studio([])
        old = labels.make("pizza facts")
        labels.from_studio([project("s1", "Pizza Facts")])
        assert labels.by_studio("s1")["id"] != old and names(labels) == ["pizza facts", "Pizza Facts 2"]

    def test_one_on_its_way_to_studio_is_itself(self, labels):
        """Studio can tell of a project made here before it has answered that it was made."""
        labels.from_studio([])
        mine = labels.make("Bike review")
        labels.going.add(mine)
        labels.from_studio([project("s1", "Bike review")])
        assert labels.by_studio("s1")["id"] == mine

    def test_one_that_was_gone_from_studio_and_is_back_is_the_same(self, labels):
        """By Studio's own id for it, whatever it is called by then."""
        labels.from_studio([project("s1", "Vlog")])
        mine = labels.by_studio("s1")["id"]
        labels.put_recording("2026-01-01_10-00-00", mine)
        labels.from_studio([])
        labels.from_studio([project("s1", "Vlog, day two")])
        assert labels.by_studio("s1")["id"] == mine

    def test_two_of_the_same_name_are_two(self, labels):
        """Studio allows it, and one never becomes the other."""
        labels.from_studio([project("s2", "Vlog"), project("s1", "Vlog")])
        labels.from_studio([project("s2", "Vlog"), project("s1", "Vlog")])
        assert names(labels) == ["Vlog", "Vlog 2"] and labels.by_studio("s1") is not labels.by_studio("s2")

    def test_a_new_name_there_is_the_new_name_here(self, labels):
        labels.from_studio([project("s1", "Potatos")])
        was = labels.by_studio("s1")["id"]
        labels.from_studio([project("s1", "Potato history")])
        assert names(labels) == ["Potato history"] and labels.by_studio("s1")["id"] == was

    def test_deleted_here_it_stays_away_until_it_is_filmed(self, labels):
        listed = [project("s1", "Potato history", part("p1"))]
        labels.from_studio(listed)
        labels.remove(labels.by_studio("s1")["id"])
        labels.from_studio(listed)
        assert names(labels) == []
        labels.from_studio(listed, film("s1", "p1"))
        assert names(labels) == ["Potato history"]

    def test_deleted_here_and_put_back(self, labels):
        listed = [project("s1", "Potato history")]
        labels.from_studio(listed)
        labels.put_back(labels.remove(labels.by_studio("s1")["id"]))
        labels.from_studio(listed)
        assert names(labels) == ["Potato history"]

    def test_gone_from_studio_it_stays_only_if_something_is_in_it(self, labels, tmp_path):
        """A label with scripts in it is never dropped."""
        labels.from_studio([project("s2", "Empty"), project("s1", "Used")])
        (tmp_path / "scripts" / "A.md").write_text("# A\n\nWords.\n", encoding="utf-8")
        assert labels.put_script({"filename": "A.md", "source": "saved"}, labels.by_studio("s1")["id"])
        labels.from_studio([])
        assert labels.state()["projects"] == [{"id": labels.named("Used")["id"], "name": "Used", "group": ""}]

    def test_the_part_being_filmed_puts_its_project_in_use_once(self, labels):
        """Each press of Film this, and not again for every change in Studio after it."""
        listed = [project("s2", "Other"), project("s1", "Potato history", part("p1", "The start"))]
        assert labels.from_studio(listed, film("s1", "p1")) is True
        assert labels.current == labels.by_studio("s1")["id"]
        labels.choose(labels.by_studio("s2")["id"])
        assert labels.from_studio(listed, film("s1", "p1")) is False
        assert labels.current == labels.by_studio("s2")["id"]
        assert labels.from_studio(listed, film("s1", "p1", 2000)) is True
        assert labels.filmed_for() == {"project": "s1", "part": "p1", "project_name": "Potato history", "part_name": "The start", "from": 2000}

    def test_it_stops_by_itself_when_its_time_is_up(self, labels):
        """Studio stops at 4 am, also if it is closed then."""
        labels.from_studio([project("s1", "Potato history", part("p1"))], {**film("s1", "p1"), "until": 5000})
        labels.wall = lambda: 4.0
        assert labels.filming is not None
        labels.wall = lambda: 5.0
        assert labels.filming is None and labels.filmed_for() is None and labels.state()["filming"] is None

    @pytest.mark.parametrize("said", [None, "x", [None, 3, {"id": "s"}, {"name": "n"}, {"id": "s", "name": " "}]])
    def test_nonsense_adds_nothing(self, labels, said):
        labels.make("Mine")
        labels.from_studio(said, {"project": "x"})
        assert names(labels) == ["Mine"] and labels.state()["filming"] is None


class Studio:
    """Studio as the prompter sees it: what was asked of it, and what it answers."""

    def __init__(self):
        self.asked, self.no, self.old = [], "", False
        self.list = {"projects": [], "filming": None}
        self.app = web.Application()
        self.app.router.add_get("/api/ping", self.ping)
        self.app.router.add_get("/api/prompter/projects", self.projects)
        self.app.router.add_post("/api/{path:.*}", self.do)

    async def ping(self, _request):
        return web.json_response({"id": "hub"})

    async def projects(self, _request):
        if self.old:
            return web.json_response({"error": "Not found"}, status=404)
        return web.json_response(self.list)

    async def do(self, request):
        self.asked.append((request.match_info["path"], await request.json()))
        if self.no:
            return web.json_response({"error": self.no}, status=409)
        return web.json_response({"id": f"new{len(self.asked)}"})


class Ws:
    def __init__(self):
        self.said = []

    async def send_json(self, message):
        self.said.append(message)


class Pair:
    """The prompter and Studio on one computer."""

    async def say(self, *listed, filming=None):
        self.studio.list = {"projects": list(listed), "filming": filming}
        r = await self.client.put("/projects/studio", json=self.studio.list, headers={"Host": "127.0.0.1"})
        assert r.status == 200
        return await r.json()

    async def ask(self, **what):
        await self.web._on_project_message(self.ws, what)
        return self.ws.said[-1]

    async def add(self, name, **more):
        r = await self.client.post("/scripts", json={"name": name, "text": f"# {name}\n\nHello there.", **more})
        return await r.json()

    async def open(self, ref):
        assert (await self.client.post("/scripts/open", json={k: ref[k] for k in ("filename", "source")})).status == 200

    async def read(self):
        """Start, one take, stop: the recording's stamp."""
        await self.web._on_start_prompting_message(None, {})
        check = self.web.line_check
        line = check.sentences[-1]
        check.on_position(line.first_raw)
        check.on_position(line.last_raw + 1)
        await check.tick(None, flush=True)
        await self.web._on_stop_prompting_message(None, {})
        return check.file.stem.removeprefix("lines_")

    def is_for(self, stamp):
        """The part a recording says it is of."""
        return (self.web.line_check.read_recording(stamp).get("for") or {}).get("part")


@pytest.fixture
async def pair(tmp_path, monkeypatch):
    p = Pair()
    p.studio = Studio()
    server = TestServer(p.studio.app, host="127.0.0.1")
    await server.start_server()
    (tmp_path / "studio" / "running").mkdir(parents=True)
    (tmp_path / "studio" / "running" / "hub.json").write_text(json.dumps({"port": server.port}), encoding="utf-8")
    monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
    p.hub_file = tmp_path / "studio" / "running" / "hub.json"
    p.web, p.ws, p.told = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples")), Ws(), []

    async def broadcast(message):
        p.told.append(message)
    p.web.broadcast = broadcast
    p.client = TestClient(TestServer(p.web.app, host="127.0.0.1"))
    await p.client.start_server()
    yield p
    await p.client.close()
    await server.close()


POTATO = project("s1", "Potato history", part("p1", "Intro"), part("p2", "The field"))


class TestWhatStudioSays:
    async def test_every_screen_is_told_and_studio_hears_what_is_only_here(self, pair):
        mine = pair.web.projects.make("Old one")
        assert await pair.say(POTATO, filming=film("s1", "p1")) == {"only_here": [{"id": mine, "name": "Old one"}]}
        told = [m for m in pair.told if m["type"] == "projects"][-1]
        assert [p["name"] for p in told["projects"]] == ["Old one", "Potato history"]
        assert told["filming"]["part"] == "p1" and told["filming"]["in"] == told["current"]

    async def test_the_same_again_says_nothing_to_the_screens(self, pair):
        """Studio says it all each time anything changes."""
        await pair.say(POTATO)
        pair.told.clear()
        await pair.say(POTATO)
        assert not [m for m in pair.told if m["type"] == "projects"]

    @pytest.mark.parametrize("headers", [{"Origin": "http://127.0.0.1:8070"}, {"Host": "evil.example"}])
    async def test_a_web_page_cannot_say_it(self, pair, headers):
        r = await pair.client.put("/projects/studio", json={"projects": []}, headers=headers)
        assert r.status in (401, 403)

    @pytest.mark.parametrize("body", [{}, {"projects": "x"}, []])
    async def test_nonsense_is_refused(self, pair, body):
        r = await pair.client.put("/projects/studio", json=body, headers={"Host": "127.0.0.1"})
        assert r.status == 400

    async def test_what_changed_while_it_was_closed(self, pair):
        """Asked for at start-up, with or without a recording to go back to."""
        pair.studio.list = {"projects": [POTATO], "filming": None}
        await pair.web.restore_last()
        assert pair.web.projects.by_studio("s1") is not None

    async def test_a_script_on_screen_already_does_not_stop_it_asking(self, pair):
        pair.studio.list = {"projects": [POTATO], "filming": None}
        pair.web.script_text = "# There\n\nAlready."
        await pair.web.restore_last()
        assert pair.web.projects.by_studio("s1") is not None


class TestEachFilmThisIsARecording:
    async def test_filmed_again_with_the_script_still_open(self, pair):
        """The fault: the second day's takes went into the first day's recording, and so into its part."""
        ref = await pair.add("Intro")
        await pair.say(POTATO, filming=film("s1", "p1", 1000))
        await pair.open(ref)
        first = await pair.read()
        await pair.say(POTATO, filming=film("s1", "p1", 2000))
        await pair.open(ref)
        second = await pair.read()
        assert first != second and [pair.is_for(s) for s in (first, second)] == ["p1", "p1"]

    async def test_one_script_on_two_parts(self, pair):
        ref = await pair.add("Both")
        got = []
        for since, which in ((1000, "p1"), (2000, "p2")):
            await pair.say(POTATO, filming=film("s1", which, since))
            await pair.open(ref)
            got.append(pair.is_for(await pair.read()))
        assert got == ["p1", "p2"]

    async def test_stopping_and_starting_is_still_one(self, pair):
        """And opening the same script again while the same part is filmed carries it on."""
        ref = await pair.add("Intro")
        await pair.say(POTATO, filming=film("s1", "p1"))
        await pair.open(ref)
        first = await pair.read()
        assert await pair.read() == first
        await pair.open(ref)
        assert await pair.read() == first

    async def test_a_recording_picked_from_the_list_is_carried_on(self, pair):
        """Opened by hand, it is that one that is wanted, and it stays with the part it was of."""
        ref = await pair.add("Intro")
        await pair.say(POTATO, filming=film("s1", "p1", 1000))
        await pair.open(ref)
        first = await pair.read()
        await pair.say(POTATO, filming=film("s1", "p2", 2000))
        await pair.web._on_open_recording_message(None, {"stamp": first})
        await pair.say(POTATO, filming=film("s1", "p2", 2000))
        assert await pair.read() == first and pair.is_for(first) == "p1"

    async def test_without_studio_it_is_as_it_was(self, pair):
        """No part being filmed: a script opened again carries on its last recording, and nothing is said about a part."""
        ref = await pair.add("Intro")
        await pair.open(ref)
        first = await pair.read()
        await pair.open(ref)
        assert await pair.read() == first and pair.is_for(first) is None

    async def test_somebody_reading_is_left_alone(self, pair):
        """Film this pressed for another part during a read doesn't end its recording."""
        ref = await pair.add("Intro")
        await pair.say(POTATO, filming=film("s1", "p1", 1000))
        await pair.open(ref)
        await pair.web._on_start_prompting_message(None, {})
        file = pair.web.line_check.file
        await pair.say(POTATO, filming=film("s1", "p2", 2000))
        assert pair.web.line_check.file == file and pair.web.line_check.in_session
        await pair.web._on_stop_prompting_message(None, {})

    async def test_it_goes_into_the_parts_project(self, pair):
        """Whatever project its script is in."""
        other = pair.web.projects.make("Other")
        ref = await pair.add("Intro", project=other)
        await pair.say(POTATO, filming=film("s1", "p1"))
        await pair.open(ref)
        stamp = await pair.read()
        assert pair.web.projects.of_recording(stamp) == pair.web.projects.by_studio("s1")["id"]

    def test_the_shoot_says_it_too(self, tmp_path):
        """Studio puts it in its place by this, also on another machine. Which press it was is not its business."""
        said = {"project": "s1", "part": "p1", "project_name": "Potato history", "part_name": "Intro", "from": 1000}
        shoot.write(tmp_path, "Intro", time.time(), 25, [], [], [], part=shoot.filmed_for({"for": said}))
        kept = json.loads((tmp_path / shoot.NAME).read_text(encoding="utf-8"))["for"]
        assert kept == {k: v for k, v in said.items() if k != "from"}
        shoot.write(tmp_path, "Intro", time.time(), 25, [], [], [], part={**kept, "part": "p2"})
        assert json.loads((tmp_path / shoot.NAME).read_text(encoding="utf-8"))["for"]["part"] == "p1"

    @pytest.mark.parametrize("said", [None, "x", {}, {"project": "s1"}, {"part": "p1"}])
    def test_with_no_part_the_shoot_says_nothing(self, tmp_path, said):
        shoot.write(tmp_path, "Intro", time.time(), 25, [], [], [], part=shoot.filmed_for({"for": said}))
        assert "for" not in json.loads((tmp_path / shoot.NAME).read_text(encoding="utf-8"))


class TestAskedFromThePrompter:
    async def test_a_project_made_here_is_in_studio_too(self, pair):
        done = await pair.ask(do="make", name="Bike review")
        assert done["ok"] and pair.studio.asked == [("projects", {"name": "Bike review"})]
        assert pair.web.projects.get(done["id"])["studio"] == "new1"

    async def test_without_studio_it_is_made_here_alone(self, pair):
        pair.hub_file.unlink()
        done = await pair.ask(do="make", name="Bike review")
        assert done["ok"] and "studio" not in pair.web.projects.get(done["id"])

    async def test_an_older_studio_is_left_alone(self, pair):
        """It would keep the project and never say what is in it."""
        pair.studio.old = True
        done = await pair.ask(do="make", name="Bike review")
        assert done["ok"] and pair.studio.asked == [] and "studio" not in pair.web.projects.get(done["id"])

    async def test_a_new_name_goes_to_studio(self, pair):
        await pair.say(POTATO)
        await pair.ask(do="rename", id=pair.web.projects.by_studio("s1")["id"], name="Spuds")
        assert pair.studio.asked == [("projects/s1", {"name": "Spuds"})]

    async def test_a_part_made_filmed_and_finished(self, pair):
        await pair.say(POTATO)
        pid = pair.web.projects.by_studio("s1")["id"]
        assert (await pair.ask(do="part_make", id=pid, name="Outro"))["id"] == "new1"
        assert (await pair.ask(do="part_film", id=pid, part="p1"))["ok"] and (await pair.ask(do="part_finish"))["ok"]
        assert pair.studio.asked == [("projects/s1/parts", {"name": "Outro"}),
                                     ("filming", {"project": "s1", "part": "p1", "from": "piprompter"}), ("filming", {})]

    async def test_a_part_renamed_and_deleted(self, pair):
        """From the remote's menu. Studio keeps the parts, and its recycle bin has the one deleted."""
        await pair.say(POTATO)
        pid = pair.web.projects.by_studio("s1")["id"]
        assert (await pair.ask(do="part_rename", id=pid, part="p1", name="Start"))["ok"] and (await pair.ask(do="part_remove", id=pid, part="p1"))["ok"]
        assert pair.studio.asked == [("projects/s1/parts/p1", {"name": "Start"}), ("projects/s1/parts/p1/remove", {})]

    async def test_a_new_script_for_a_part(self, pair):
        """Written on the prompter, inside the part it is for."""
        await pair.say(POTATO)
        pid = pair.web.projects.by_studio("s1")["id"]
        made = await pair.add("Intro", project=pid, part="p1")
        assert "part_problem" not in made
        assert pair.studio.asked == [("projects/s1/parts/p1", {"script": {"title": "Intro", "filename": "Intro.md", "source": "saved"}})]

    async def test_the_script_is_kept_if_studio_will_not_have_it(self, pair):
        """What was typed is never lost, and it says why the part hasn't got it."""
        await pair.say(POTATO)
        pair.studio.no = "That part isn't there any more."
        made = await pair.add("Intro", project=pair.web.projects.by_studio("s1")["id"], part="p1")
        assert made["filename"] == "Intro.md" and made["part_problem"] == "That part isn't there any more"

    async def test_one_there_already_and_none(self, pair):
        """Choosing a script in no project puts it in this one."""
        await pair.say(POTATO)
        pid, ref = pair.web.projects.by_studio("s1")["id"], await pair.add("Intro")
        assert (await pair.ask(do="part_script", id=pid, part="p1", script=ref))["ok"]
        assert pair.web.projects.of_script(ref) == pid
        await pair.ask(do="part_script", id=pid, part="p1", script=None)
        assert [a["script"]["filename"] for _, a in pair.studio.asked] == ["Intro.md", ""]

    async def test_a_script_renamed_is_still_the_parts(self, pair):
        """Studio opens it by its file, so it is told the new one."""
        ref = await pair.add("Intro")
        await pair.say(project("s1", "Potato history", part("p1", script={**ref})))
        await pair.web._on_rename_script_message(None, {"filename": "Intro.md", "name": "Opening"})
        for _ in range(100):
            if pair.studio.asked:
                break
            await asyncio.sleep(0.02)
        assert pair.studio.asked == [("projects/s1/parts/p1", {"script": {"title": "Opening", "filename": "Opening.md", "source": "saved"}})]

    async def test_why_not_is_said(self, pair):
        """Studio closed, a part that has gone, a project only here, and somebody reading."""
        await pair.say(POTATO)
        pid = pair.web.projects.by_studio("s1")["id"]
        assert (await pair.ask(do="part_script", id=pid, part="gone"))["why"] == "That part isn't there any more"
        assert "isn't in Studio" in (await pair.ask(do="part_make", id=pair.web.projects.make("Mine"), name="x"))["why"]
        pair.web.is_prompting = True
        assert "reading" in (await pair.ask(do="part_film", id=pid, part="p1"))["why"]
        pair.web.is_prompting = False
        pair.hub_file.unlink()
        done = await pair.ask(do="part_film", id=pid, part="p1")
        assert not done["ok"] and "Studio isn't open" in done["why"]

    async def test_an_empty_one_from_the_remote(self, pair):
        """The remote makes it first and its words are typed after."""
        await pair.say(POTATO, filming=film("s1", "p1"))
        await pair.web._on_new_script_message(None, {"part": "p1"})
        assert [a["script"]["filename"] for _, a in pair.studio.asked] == ["New script.md"]
        assert pair.web.projects.of_script({"filename": "New script.md", "source": "saved"}) == pair.web.projects.by_studio("s1")["id"]
