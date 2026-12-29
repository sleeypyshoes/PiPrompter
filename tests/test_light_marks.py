"""Light marks in the script ("[lights: Dawn]", "[flash]"): shown, never read, and done by multicam when the reader gets there."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from autocue import multicam_link
from autocue.camera_marks import CameraMarks
from autocue.judge import split_sentences
from autocue.script_diff import insert_before_line
from autocue.script_parser import LightMark, parse_script, render_markdown, strip_camera_marks
from autocue.server import WebServer, render_script_with_word_indices
from autocue.tracker import ScriptTracker
from tests.test_recorder import server as server  # noqa: F401 - the fixture

SCRIPT = "[lights: Dawn] Hello there everyone. [Lights: Storm, 4 seconds] Then the sky [flash] cracked.\n\n[camera: Wide] [flash]Goodbye now."
PLAIN = "Hello there everyone. Then the sky cracked.\n\nGoodbye now."
STATIC = Path(__file__).parent.parent / "src" / "autocue" / "static"


def parsed(text):
    return render_script_with_word_indices(text)[2]


class TestReadingTheMarks:
    def test_they_are_never_words(self):
        """Not counted, matched, or taken for a missed word."""
        assert [t.text for t in parsed(SCRIPT).raw_tokens] == [t.text for t in parsed(PLAIN).raw_tokens]
        assert ScriptTracker(SCRIPT).words == ScriptTracker(PLAIN).words
        assert [w.text for w in parse_script(SCRIPT).speakable_words] == [w.text for w in parse_script(PLAIN).speakable_words]
        assert [s.text for s in split_sentences(parsed(SCRIPT), False)] == [s.text for s in split_sentences(parsed(PLAIN), False)]

    def test_each_stands_before_its_word(self):
        """With its look and how long that takes to come; the camera's marks are apart."""
        p = parsed(SCRIPT)
        assert p.light_marks == [LightMark(0, "Dawn"), LightMark(3, "Storm", 4.0), LightMark(6), LightMark(7)]
        assert p.camera_marks == [(7, "Wide")]

    @pytest.mark.parametrize("said, look, seconds", [
        ("Storm, over 2.5 s", "Storm", 2.5), ("Storm,10 secs", "Storm", 10.0), ("Red, white", "Red, white", 0.0),
        ("Story 3 Storm, 1 second", "Story 3 Storm", 1.0), ("Storm, 900 seconds", "Storm", 60.0), ("Storm 4", "Storm 4", 0.0)])
    def test_how_the_time_is_written(self, said, look, seconds):
        """A comma, a number and seconds. Anything else is part of the name."""
        assert parsed(f"[lights: {said}] Hello").light_marks == [LightMark(0, look, seconds)]

    def test_a_name_cannot_become_a_tag(self):
        """A script comes from a file or a paste."""
        assert "<img" not in render_markdown('[lights: "><img src=x onerror=alert(1)>] Hello')

    def test_other_brackets_are_left_alone(self):
        """Only marks are taken out, and a link stays a link."""
        text = "Hello [lights] there [lights:] and [flashing] now [flash](https://example.com)"
        assert strip_camera_marks(text) == text and "-mark" not in render_markdown(text)

    def test_a_mark_goes_with_its_line(self):
        """A line put in before it doesn't come between them."""
        assert insert_before_line("One two.\n\n[lights: A] [flash] Three four.", "Three four.", "New.") == "One two.\n\nNew.\n\n[lights: A] [flash] Three four."


@pytest.fixture
def read(monkeypatch):
    """A read with a look at word 0, another at 20 over 4 seconds, and a flash at 30. `did` is what the lights were asked."""
    did = []

    async def light_cue(url, look="", seconds=0.0, flash=False, before=None, read=""):
        reads.append(read)
        did.append("flash" if flash else (look, seconds, before) if before else (look, seconds))
        return ""

    async def lights_back(url, read):
        did.append(("back", read))
        return ""
    reads = []
    monkeypatch.setattr(multicam_link, "light_cue", light_cue)
    monkeypatch.setattr(multicam_link, "lights_back", lights_back)
    marks = [LightMark(0, "Dawn"), LightMark(20, "Storm", 4.0), LightMark(30)]
    server = SimpleNamespace(parsed_script=SimpleNamespace(camera_marks=[], light_marks=marks), is_prompting=True, is_paused=False,
                             free=SimpleNamespace(on=False), multicam_url="http://127.0.0.1:9", recorder=None)
    return SimpleNamespace(server=server, did=did, reads=reads, marks=CameraMarks(server))


async def go(read, *words):
    for w in words:
        read.marks.reached(w)
    await asyncio.sleep(0)
    said, read.did[:] = list(read.did), []
    return said


class TestGoingThroughTheScript:
    async def test_each_is_done_once_as_it_is_reached(self, read):
        """However often the place is told, and also when it steps over the word."""
        read.marks.begin(0)
        assert await go(read, 1, 1, 5) == [("Dawn", 0.0)]
        assert await go(read, 19) == []
        assert await go(read, 21, 21, 25) == [("Storm", 4.0)]
        assert await go(read, 31, 32) == ["flash"]

    async def test_a_hop_back_is_not_reading_again(self, read):
        """The place can go back a word or two while a line is heard: the lights stay as they are."""
        read.marks.begin(18)
        await go(read, 20)
        assert await go(read, 18, 20, 21) == []
        await go(read, 30)
        assert await go(read, 28, 30, 31) == []

    async def test_a_line_read_again_gets_its_own_look(self, read):
        """Back before the mark, the look from there is on at once; reading on does the marks again."""
        read.marks.begin(0)
        await go(read, 21, 31)
        assert await go(read, 10) == [("Dawn", 0.0)]
        assert await go(read, 20) == [("Storm", 4.0)]
        assert await go(read, 30) == ["flash"]

    async def test_starting_in_the_middle(self, read):
        """The look of that place, at once, and no flash that was before it. What came before it goes along: a colour may stand on that."""
        read.marks.begin(33)
        assert await go(read) == [("Storm", 0.0, ["Dawn"])]
        read.marks.begin(30)
        assert await go(read) == [("Storm", 0.0, ["Dawn"]), "flash"]
        read.marks.begin(20)
        assert await go(read) == [("Storm", 4.0, ["Dawn"])]

    async def test_a_jump_past_a_flash_does_not_flash(self, read):
        """It wasn't read."""
        read.marks.begin(0)
        await go(read)
        assert await go(read, 80) == [("Storm", 0.0, ["Dawn"])]

    @pytest.mark.parametrize("why", ["is_paused", "stopped", "freestyle"])
    async def test_nothing_is_done_while_nothing_is_read(self, read, why):
        """Paused, stopped, or talking freely."""
        if why == "freestyle":
            read.server.free.on = True
        else:
            read.server.is_paused, read.server.is_prompting = why == "is_paused", why != "stopped"
        read.marks.begin(0)
        assert await go(read, 21, 31) == []


class TestTheLightsGoBack:
    async def settled(self, read):
        for _ in range(5):
            await asyncio.sleep(0)
        said, read.did[:] = list(read.did), []
        return said

    async def test_when_the_read_is_stopped(self, read):
        """Part way or at the end: once, after its marks, under the name those marks were sent with. A flash has no name."""
        read.marks.begin(0)
        await go(read, 1, 21, 31)
        name = read.reads[0]
        assert name and read.reads == [name, name, ""]
        read.marks.end()
        assert await self.settled(read) == [("back", name)]
        read.marks.end()
        assert await self.settled(read) == []

    async def test_not_when_no_mark_changed_them(self, read):
        """A read that was stopped before its first look, or only came to a flash, which goes back by itself."""
        read.server.parsed_script.light_marks = [LightMark(20, "Storm"), LightMark(30)]
        read.marks.begin(0)
        await go(read, 5)
        read.marks.end()
        read.server.parsed_script.light_marks = [LightMark(30)]
        read.marks.begin(25)
        assert await go(read, 31) == ["flash"]
        read.marks.end()
        assert await self.settled(read) == []

    async def test_after_the_cameras_have_stopped(self, read):
        """So the change isn't in the footage. A camera that never stops doesn't keep the lights for ever."""
        stopped = asyncio.get_running_loop().create_future()
        read.marks.begin(0)
        await go(read, 1)
        read.marks.end(stopped)
        assert await self.settled(read) == []
        stopped.set_result(None)
        assert [x[0] for x in await self.settled(read)] == ["back"]

    async def test_the_next_read_waits_for_it(self, read):
        """Started straight after: the lights are back before its first mark, which gets a name of its own."""
        stopped = asyncio.get_running_loop().create_future()
        read.marks.begin(0)
        await go(read, 1)
        read.marks.end(stopped)
        read.marks.begin(0)
        assert await go(read, 1) == []
        stopped.set_result(None)
        said = await self.settled(read)
        assert [x[0] for x in said] == ["back", "Dawn"] and read.reads[1] not in ("", read.reads[0]) and said[0][1] == read.reads[0]

    async def test_a_read_that_goes_on_keeps_its_name(self, read):
        """Start pressed again without a stop: what to go back to is still from before the first mark."""
        read.marks.begin(0)
        await go(read, 1)
        read.marks.begin(20)
        await go(read, 21)
        assert read.reads[0] == read.reads[1]

    async def test_a_mark_sent_as_the_read_stops_is_not_overtaken(self, read):
        """The mark was asked for in the same moment: it is done first, then undone."""
        read.marks.begin(0)
        read.marks.reached(1)
        read.marks.end()
        assert [x[0] for x in await self.settled(read)] == ["Dawn", "back"]


@pytest.fixture
async def multicam():
    """Its Lights, as far as marks go: one look, and what was asked."""
    got = []

    async def cue(request):
        got.append(await request.json())
        if got[-1].get("look") == "Nope":
            return web.json_response({"error": "There is no look called Nope"}, status=400)
        return web.json_response({"ok": True})

    async def lights(_request):
        return web.json_response({"looks": [{"id": "1", "name": "Dawn"}]})
    app = web.Application()
    async def end(request):
        got.append({"end": (await request.json())["read"]})
        return web.json_response({"ok": True, "back": True})
    app.router.add_post("/api/lights/cue", cue)
    app.router.add_post("/api/lights/cue/end", end)
    app.router.add_get("/api/lights", lights)
    async with TestServer(app) as there:
        yield SimpleNamespace(url=str(there.make_url("")).rstrip("/"), got=got)


class TestAskingMulticam:
    async def test_what_is_sent_and_what_comes_back(self, multicam):
        """The look and its seconds, or a flash. Why not, in words, and nothing breaks without multicam or with an old one."""
        assert await multicam_link.light_cue(multicam.url, "Dawn", 3.0) == ""
        assert await multicam_link.light_cue(multicam.url, flash=True) == ""
        assert multicam.got == [{"look": "Dawn", "seconds": 3.0}, {"flash": True}]
        assert "Nope" in await multicam_link.light_cue(multicam.url, "Nope")
        assert await multicam_link.looks(multicam.url) == ["Dawn"]
        async with TestServer(web.Application()) as old:
            url = str(old.make_url("")).rstrip("/")
            assert "too old" in await multicam_link.light_cue(url, "Dawn") and await multicam_link.looks(url) is None
        assert "running" in await multicam_link.light_cue("http://127.0.0.1:9", "Dawn") and await multicam_link.looks("http://127.0.0.1:9") is None

    async def test_the_name_of_the_read_and_its_end(self, multicam):
        """A mark says which read it is in, and the end of that read is told once. An older multicam is left as it is, in words."""
        assert await multicam_link.light_cue(multicam.url, "Dawn", read="r1") == "" and await multicam_link.light_cue(multicam.url, flash=True, read="r1") == ""
        assert await multicam_link.lights_back(multicam.url, "r1") == ""
        assert multicam.got == [{"look": "Dawn", "seconds": 0.0, "read": "r1"}, {"flash": True}, {"end": "r1"}]
        async with TestServer(web.Application()) as old:
            assert "too old" in await multicam_link.lights_back(str(old.make_url("")).rstrip("/"), "r1")
        assert "running" in await multicam_link.lights_back("http://127.0.0.1:9", "r1")

    async def test_trying_one_before_recording(self, multicam):
        """Tapping it on the remote does what the mark will do, but never in the middle of a read."""
        def ask(body):
            async def of():
                return body
            return SimpleNamespace(json=of)
        me = SimpleNamespace(multicam_url=multicam.url, is_prompting=False, is_paused=False)
        me._recorder_body = lambda request: WebServer._recorder_body(me, request)

        async def tried(body):
            r = await WebServer._handle_try_light_mark(me, ask(body))
            return r.status, json.loads(r.text)
        assert await tried({"lights": "Dawn, 2 seconds"}) == (200, {"ok": True})
        assert (await tried({"flash": True}))[0] == 200
        assert multicam.got == [{"look": "Dawn", "seconds": 2.0}, {"flash": True}]
        assert (await tried({"lights": "Nope"}))[1] == {"error": "There is no look called Nope"}
        assert (await tried({}))[0] == (await tried({"lights": " "}))[0] == 400
        me.is_prompting = True
        assert (await tried({"flash": True}))[0] == 409 and len(multicam.got) == 3


class TestStoppingTheRead:
    async def test_stop_puts_the_lights_back(self, server, multicam):  # noqa: F811
        """Stop on the prompter, part way through: multicam hears the mark under a name, and then that the read with that name is over."""
        server.multicam_url = multicam.url
        server.parsed_script = parsed(SCRIPT)
        await server._on_start_prompting_message(None, {})
        await asyncio.gather(*server.camera_marks.lights._telling)
        assert [x.get("look") for x in multicam.got] == ["Dawn"] and multicam.got[0]["read"]
        await server._on_stop_prompting_message(None, {})
        await server.camera_marks.lights._ending
        assert multicam.got[1:] == [{"end": multicam.got[0]["read"]}]
        await server._on_stop_prompting_message(None, {})
        assert server.camera_marks.lights._ending.done() and len(multicam.got) == 2


class TestColoursAndAnimations:
    @pytest.mark.parametrize("said, look, seconds", [
        ("blue, 40%, 2 seconds", "blue, 40%", 2.0), ("breathe, red and blue on Shelf strip and Desk lamp, over 3 s", "breathe, red and blue on Shelf strip and Desk lamp", 3.0),
        ("#ff8800", "#ff8800", 0.0)])
    def test_multicam_gets_it_as_it_was_typed(self, said, look, seconds):
        """The prompter only takes off how long it takes, and it may be longer than a name."""
        assert parsed(f"[lights: {said}] Hello").light_marks == [LightMark(0, look, seconds)]

    async def test_what_comes_before_is_sent(self, multicam):
        """Only when there is any, as an older multicam doesn't know it."""
        await multicam_link.light_cue(multicam.url, "blue", before=["Dawn"])
        await multicam_link.light_cue(multicam.url, "blue", before=[])
        assert multicam.got == [{"look": "blue", "seconds": 0.0, "before": ["Dawn"]}, {"look": "blue", "seconds": 0.0}]

    async def test_which_marks_cannot_be_done(self, multicam):
        """Multicam says so, once for each. One from before colours knows only its looks, and without one nothing is called wrong."""
        async def check(request):
            names = (await request.json())["names"]
            return web.json_response({"ok": True, "unknown": {n: "There is no such thing" for n in names if n == "Bleu"}, "looks": ["Dawn"], "colours": ["Blue"], "animations": ["Breathe"], "lights": []})
        app = web.Application()
        app.router.add_post("/api/lights/cue/check", check)
        me = SimpleNamespace(multicam_url="", parsed_script=parsed("[lights: Bleu] One [lights: blue, 2 s] two [flash] three [lights: Bleu] four."))

        async def asked(url):
            me.multicam_url = url
            return json.loads((await WebServer._handle_light_marks(me, None)).text)
        async with TestServer(app) as new:
            said = await asked(str(new.make_url("")).rstrip("/"))
        assert list(said["unknown"]) == ["Bleu"] and said["colours"] == ["Blue"]
        old = await asked(multicam.url)
        assert set(old["unknown"]) == {"Bleu", "blue"} and old["looks"] == ["Dawn"] and old["colours"] == []
        assert await asked("http://127.0.0.1:9") == {"looks": None}


class TestTheScreens:
    @pytest.mark.parametrize("page", ["prompter", "index", "remote", "edit"])
    def test_every_view_of_a_script_draws_them(self, page):
        """A small label, as a camera mark's."""
        text = (STATIC / f"{page}.html").read_text(encoding="utf-8")
        assert "attr(data-lights)" in text and ".flash-mark::before" in text

    def test_the_remote_keeps_them_when_the_text_is_edited(self):
        """They go back into the script as they were typed."""
        text = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert "return `[lights: ${node.dataset.lights}]`" in text and "return '[flash]'" in text
