"""
"What is this footage for?" (Suhail, 27 Dec 2026: footage not filmed through the prompter must be placeable by hand,
"it goes in this project in this section"). Clips on a card that belong to no recording can be said to be for a part
of one of Studio's projects: they get a recording made for that part, in the part's own folder, and Studio lists it
there. Nothing on the card is changed.
"""

import json
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from autocue import projectfolder, shootfolder
from autocue.ingest import Footage
from autocue.pipeline import Pipeline
from autocue.server import WebServer

from .test_after_filming import stage
from .test_ingest import FakeVolumes, make_card, settle, volume

FAMINE = {"project": "s1", "part": "p2", "project_name": "Potato history", "part_name": "The famine"}
INTRO = {"project": "s1", "part": "p1", "project_name": "Potato history", "part_name": "Intro"}


@pytest.fixture
async def loose(tmp_path):
    """A card with two clips of this evening and one of this morning, no session at all, and a prompter that waits to be told."""
    media, card, now = tmp_path / "media", tmp_path / "card", time.time()
    media.mkdir()
    make_card(card, {"C0002": now - 9 * 3600, "C0003": now - 3600, "C0004": now - 3000}, proxies=False)
    queue = Pipeline(media)
    queue.poll = 0.01

    def refresh():
        return queue.sync([{"stamp": p.stem[len("session_"):], "name": json.loads(p.read_text())["name"]} for p in media.glob("session_*.json")])
    volumes = FakeVolumes(volume("/dev/sda1", label="CARD"))
    volumes.where["/dev/sda1"] = str(card)
    shoots = shootfolder.Shoots(queue.jobs, media)
    shoots.home = lambda stamp, about: projectfolder.home(media, about.get("for"), 2 if (about.get("for") or {}).get("part") == "p2" else 1)
    footage = Footage(queue, media, None, volumes, refresh=refresh, home=shoots.clips)
    queue.start()
    yield footage, queue, media
    await queue.stop()


def place(part, said=None):
    return {"key": f"part:mine:{part['part']}", "name": part["part_name"], "part": part, "label": (said.append if said is not None else None)}


def clip(footage, name):
    return next(c for c in footage.unmatched if c["name"] == name)


class TestAClipIsForAPart:
    async def test_it_gets_a_recording_in_that_parts_folder(self, loose):
        """Made for the part, as one filmed after Film this: Studio then lists it under that part."""
        footage, queue, media = loose
        await footage.scan()
        said = []
        assert footage.pick("/dev/sda1", clip(footage, "C0003.MP4")["id"], "", place(FAMINE, said)) == ""
        (stamp, job), = queue.jobs.items()
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        root = next((media / "Projects" / "Potato history" / "Recordings" / "2 The famine").glob("*/shoot.json")).parent
        assert said == [stamp] and job["name"] == "The famine" and job["facts"]["placed"] == "part:mine:p2"
        assert [p.name for p in (root / "Footage").rglob("*.MP4")] == ["C0003.MP4"]
        assert json.loads((root / "shoot.json").read_text())["for"] == FAMINE
        assert not (media / "sessions").exists()

    async def test_the_next_clip_for_the_same_part_joins_it(self, loose):
        """Filmed with no long pause between them, they are one recording."""
        footage, queue, _media = loose
        await footage.scan()
        footage.pick("/dev/sda1", clip(footage, "C0003.MP4")["id"], "", place(FAMINE))
        (stamp,) = queue.jobs
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        assert footage.pick("/dev/sda1", clip(footage, "C0004.MP4")["id"], "", place(FAMINE)) == ""
        await settle(lambda: len([k for k in queue.jobs[stamp]["facts"].get("footage") or {} if k.endswith(".MP4")]) == 2)
        assert list(queue.jobs) == [stamp]

    async def test_a_clip_for_another_part_gets_its_own(self, loose):
        """And one filmed hours before is another recording, for the same part or not."""
        footage, queue, media = loose
        await footage.scan()
        footage.pick("/dev/sda1", clip(footage, "C0003.MP4")["id"], "", place(FAMINE))
        footage.pick("/dev/sda1", clip(footage, "C0004.MP4")["id"], "", place(INTRO))
        assert len(queue.jobs) == 2
        footage.pick("/dev/sda1", clip(footage, "C0002.MP4")["id"], "", place(FAMINE))
        assert len(queue.jobs) == 3
        for stamp in queue.jobs:
            await settle(lambda stamp=stamp: stage(queue, stamp=stamp)["state"] == "done")
        assert len(list((media / "Projects" / "Potato history" / "Recordings" / "2 The famine").glob("*/shoot.json"))) == 2
        assert len(list((media / "Projects" / "Potato history" / "Recordings" / "1 Intro").glob("*/shoot.json"))) == 1

    async def test_nothing_on_the_card_is_changed(self, loose, tmp_path):
        """It is copied: the card keeps every clip."""
        footage, queue, _media = loose
        await footage.scan()
        before = sorted(p.name for p in (tmp_path / "card").rglob("*.MP4"))
        footage.pick("/dev/sda1", clip(footage, "C0003.MP4")["id"], "", place(FAMINE))
        (stamp,) = queue.jobs
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        assert sorted(p.name for p in (tmp_path / "card").rglob("*.MP4")) == before

    async def test_a_clip_that_has_gone_is_refused(self, loose):
        footage, queue, _media = loose
        await footage.scan()
        assert footage.pick("/dev/sda1", "nothing", "", place(FAMINE)) == "That clip is not there any more" and not queue.jobs


class TestAWholeShootingIsForAPart:
    async def test_all_of_it_goes_in_one_recording_for_that_part(self, loose):
        """One answer covers everything filmed in one go."""
        footage, queue, media = loose
        footage.configure({"loose": False})             # nothing is copied by itself: each shooting waits to be asked for
        await footage.scan()
        evening = max(footage.older, key=lambda o: o["ended"])
        assert evening["clips"] == 2
        assert footage.bring(evening["key"], place(FAMINE)) == ""
        (stamp, job), = queue.jobs.items()
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        root = next((media / "Projects" / "Potato history" / "Recordings" / "2 The famine").glob("*/shoot.json")).parent
        assert {p.name for p in (root / "Footage").rglob("*.MP4")} == {"C0003.MP4", "C0004.MP4"} and job["name"] == "The famine"

    async def test_with_no_place_it_is_a_shoot_of_its_own_as_before(self, loose):
        footage, queue, media = loose
        footage.configure({"loose": False})
        await footage.scan()
        evening = max(footage.older, key=lambda o: o["ended"])
        assert footage.bring(evening["key"]) == ""
        (stamp, job), = queue.jobs.items()
        await settle(lambda: stage(queue, stamp=stamp)["state"] == "done")
        assert job["name"].startswith("Shoot ") and "placed" not in job["facts"] and next((media / "sessions").iterdir()).is_dir()


@pytest.fixture
def server(tmp_path):
    srv = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"), takes_dir=str(tmp_path / "takes"))
    srv.projects.from_studio([
        {"id": "s2", "name": "Shed build", "parts": [{"id": "q1", "name": "Walls", "recordings": 0}]},
        {"id": "s1", "name": "Potato history", "parts": [{"id": "p1", "name": "Intro", "recordings": 2}, {"id": "p2", "name": "The famine", "recordings": 0}]}])
    return srv


class TestWhatItCanBeFor:
    def names(self, server):
        return [row["name"] for row in server._footage_for()]

    def test_the_parts_of_the_project_in_use_with_the_unfilmed_first(self, server):
        """The likeliest is offered first, and the project with no part chosen comes last."""
        server.projects.choose(server.projects.by_studio("s1")["id"])
        assert self.names(server) == ["Potato history: 2. The famine", "Potato history: 1. Intro", "Potato history: decide the part later"]

    def test_the_part_being_filmed_comes_before_all(self, server):
        """Film this was pressed for it."""
        server.projects.from_studio([{"id": "s1", "name": "Potato history", "parts": [{"id": "p1", "name": "Intro", "recordings": 2}, {"id": "p2", "name": "The famine", "recordings": 0}]}],
                                    {"project": "s1", "part": "p1", "from": 1000, "until": 4102444800000})
        assert self.names(server)[0] == "Potato history: 1. Intro"

    def test_with_no_project_of_studios_in_use_every_one_is_offered(self, server):
        """But not one that is put away, and not the prompter's own: those have no parts."""
        server.projects.make("Old show")
        server.projects.put_in_group(server.projects.by_studio("s2")["id"], "archive")
        assert server.projects.current == "" and all(name.startswith("Potato history") for name in self.names(server))
        server.projects.put_in_group(server.projects.by_studio("s2")["id"], "")
        assert "Shed build: 1. Walls" in self.names(server)

    def test_with_no_project_of_studios_nothing_is_offered(self, tmp_path):
        """The screens then ask only which session, as before."""
        srv = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"), takes_dir=str(tmp_path / "takes"))
        srv.projects.make("Old show")
        assert srv._footage_for() == [] and srv._footage_state()["for"] == []

    def test_an_answer_says_the_part_as_a_session_filmed_for_it_does(self, server):
        """And its recording is put in the project here, so that it goes in the project's folder in the Drive too."""
        pid = server.projects.by_studio("s1")["id"]
        said = server._footage_place(f"part:{pid}:p2")
        assert said["part"] == FAMINE and said["name"] == "The famine" and said["key"] == f"part:{pid}:p2"
        said["label"]("2026-12-27_14-02-00")
        assert server.projects.of_recording("2026-12-27_14-02-00") == pid

    def test_with_no_part_it_is_only_put_in_the_project(self, server):
        """Its folder is then the project's Unsorted, and Studio's Sort offers it."""
        pid = server.projects.by_studio("s1")["id"]
        said = server._footage_place(f"project:{pid}")
        assert said["part"] is None and said["name"] == ""
        said["label"]("2026-12-27_14-02-00")
        assert server._home_of("2026-12-27_14-02-00", {}) == Path(server.media_dir) / "Projects" / "Potato history" / "Recordings" / "Not in a part yet"

    @pytest.mark.parametrize("to", ["part:nope:p2", "part:{pid}:gone", "project:nope", "part:{own}:p1", "project:{own}"])
    def test_a_part_or_project_that_isnt_there_is_refused(self, to, server):
        """Removed in Studio meanwhile, or a project of the prompter's own."""
        own = server.projects.make("Old show")
        assert server._footage_place(to.format(pid=server.projects.by_studio("s1")["id"], own=own)) is None


class TestAskedByItself:
    ROWS = {"list": {"rows": [{"state": "unmatched", "dev": "sda1", "id": "a"}, {"state": "safe", "dev": "sda1", "id": "b"}]}, "older": []}
    FOR = [{"to": "project:x", "name": "Potato history: decide the part later"}]

    def test_clips_in_no_session_and_a_part_they_could_be_for(self):
        """The screens then put the question, once for what is waiting."""
        ask = WebServer._footage_ask(self.ROWS, self.FOR)
        assert ask == {"key": "sda1:a", "say": "A clip that is in no session: what is it for?"}
        more = WebServer._footage_ask({**self.ROWS, "older": [{"key": "1-2"}]}, self.FOR)
        assert more["key"] != ask["key"] and more["say"] == "Clips that are in no session: what are they for?"

    def test_nothing_is_asked_with_nothing_waiting_or_no_part(self):
        """With no project of Studio's the screens stay as they were."""
        assert WebServer._footage_ask(self.ROWS, []) is None
        assert WebServer._footage_ask({"list": {"rows": [{"state": "safe"}]}, "older": []}, self.FOR) is None
        assert WebServer._footage_ask({}, self.FOR) is None

    def test_it_is_in_what_the_screens_are_told(self, server):
        """Nothing is on a card here, so nothing is asked."""
        assert server._footage_state()["ask"] is None

    @pytest.mark.parametrize("page", ["index.html", "remote.html"])
    def test_both_screens_ask_once(self, page):
        """Each keeps the key it asked for, so the same clips are not asked about again."""
        text = (Path(__file__).parent.parent / "src" / "autocue" / "static" / page).read_text(encoding="utf-8")
        assert "function footageAsk()" in text and "ask.key === footageAsked" in text and "'footage-ask'" in text


class TestAskedFromAScreen:
    async def test_a_part_or_a_clip_that_has_gone_is_refused_in_words(self, server):
        """A part that has gone before anything is made; with a good part, clips that have gone as before."""
        pid = server.projects.by_studio("s1")["id"]
        async with TestClient(TestServer(server.app)) as client:
            r = await client.post("/footage/clip", json={"do": "bring", "key": "1-2", "to": "part:nope:p2"})
            assert r.status == 409 and (await r.json())["error"] == "That part isn't there any more"
            r = await client.post("/footage/clip", json={"do": "bring", "key": "1-2", "to": f"part:{pid}:p2"})
            assert r.status == 409 and (await r.json())["error"] == "Those clips are not there any more"
            r = await client.post("/footage/clip", json={"do": "pick", "dev": "sda1", "id": "x", "to": f"project:{pid}"})
            assert r.status == 409 and (await r.json())["error"] == "That clip is not there any more"
