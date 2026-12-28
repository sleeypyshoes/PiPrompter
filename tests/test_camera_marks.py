"""Camera marks in the script ("[camera: Wide]"): shown, never read, and followed by multicam while its Auto chooses."""
import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from autocue import multicam_link
from autocue.camera_marks import AUTO, CameraMarks, camera_for
from autocue.judge import split_sentences
from autocue.recorder import Multicam
from autocue.script_diff import insert_before_line, remove_line
from autocue.script_parser import parse_script, render_markdown, strip_camera_marks
from autocue.server import _script_title, render_script_with_word_indices
from autocue.tracker import ScriptTracker

SCRIPT = "# Bikes\n\nHello there everyone. [camera: Wide] This is the **new** bike.\n\n[Camera:2]It is quick. [camera: auto] Goodbye now."
PLAIN = "# Bikes\n\nHello there everyone. This is the **new** bike.\n\nIt is quick. Goodbye now."
CAMERAS = [{"id": "a", "name": "Main", "enabled": True}, {"id": "off", "name": "Spare", "enabled": False},
           {"id": "b", "name": "Wide  Shot", "enabled": True}, {"id": "c", "name": "7", "enabled": True}]


def parsed(text):
    return render_script_with_word_indices(text)[2]


class TestReadingTheMarks:
    def test_the_words_are_the_same_without_them(self):
        """They are never counted, read or matched."""
        assert [t.text for t in parsed(SCRIPT).raw_tokens] == [t.text for t in parsed(PLAIN).raw_tokens]
        assert ScriptTracker(SCRIPT).words == ScriptTracker(PLAIN).words
        assert [w.text for w in parse_script(SCRIPT).speakable_words] == [w.text for w in parse_script(PLAIN).speakable_words]

    def test_the_lines_checked_after_a_read_are_the_same(self):
        """A mark is never taken for a missed word, by the line check or by an AI going through the read."""
        assert [s.text for s in split_sentences(parsed(SCRIPT), False)] == [s.text for s in split_sentences(parsed(PLAIN), False)]

    def test_each_stands_before_its_word(self):
        """With and without a space after it."""
        p = parsed(SCRIPT)
        assert [(p.raw_tokens[at].text, name) for at, name in p.camera_marks] == [("This", "Wide"), ("It", "2"), ("Goodbye", "auto")]

    def test_the_page_has_an_empty_element_for_each(self):
        """The screens draw the label; the page's text has nothing of it."""
        page = render_script_with_word_indices(SCRIPT)[0]
        assert page.count('class="camera-mark"') == 3 and 'data-camera="Wide"' in page and "[camera" not in page

    def test_a_name_cannot_become_a_tag(self):
        """A script comes from a file or a paste."""
        page = render_script_with_word_indices('[camera: "><img src=x onerror=alert(1)>] Hello')[0]
        assert "<img" not in page

    def test_a_name_typed_on_the_remote_comes_escaped(self):
        """Its editor escapes Markdown's own characters."""
        assert parsed(r"[camera: cam\_one] Hello").camera_marks == [(0, "cam_one")]

    def test_other_brackets_are_left_alone(self):
        """Only camera marks are taken out."""
        text = "Hello [pause] there [camera] and [camera:] now"
        assert strip_camera_marks(text) == text and "camera-mark" not in render_markdown(text)

    def test_a_script_is_not_named_after_one(self):
        """The first heading, without its mark."""
        assert _script_title("# [camera: Wide] Bikes\n\nHello") == "Bikes"

    def test_a_line_with_one_in_it_can_still_be_found(self):
        """Putting a line in and taking one out go by the words, and the mark before a line goes with it."""
        assert insert_before_line("One two.\n\n[camera: A] Three [camera: B] four.", "Three four.", "New.") == "One two.\n\nNew.\n\n[camera: A] Three [camera: B] four."
        assert "camera" not in remove_line("One two.\n\n[camera: A] Three [camera: B] four.\n\nFive.", "Three four.")


class TestWhichCamera:
    def test_by_name_by_number_or_auto(self):
        """Capitals and spaces don't matter, a camera that is off isn't there, and a name comes before a number."""
        assert [camera_for(n, CAMERAS) for n in ("main", "WIDE shot", "2", "7", "Auto", "spare", "9", "0", "²")] == \
            ["a", "b", "b", "c", AUTO, None, None, None, None]


class FakeMulticam:
    def __init__(self):
        self.cameras, self.on, self.cuts = CAMERAS, True, []

    def auto(self):
        return self.on

    async def script_camera(self, camera_id):
        self.cuts.append(camera_id)
        return "cut"


@pytest.fixture
def read():
    """A read of a script with marks before words 3, 10 and 60."""
    cam = FakeMulticam()
    server = SimpleNamespace(parsed_script=SimpleNamespace(camera_marks=[(3, "Wide shot"), (10, "auto"), (60, "Main")], light_marks=[]), is_prompting=True,
                             is_paused=False, free=SimpleNamespace(on=False), recorder=SimpleNamespace(parts=[object(), cam]))
    return SimpleNamespace(server=server, cam=cam, marks=CameraMarks(server))


async def go(read, *words):
    for w in words:
        read.marks.reached(w)
    await asyncio.sleep(0)
    return read.cam.cuts


class TestGoingThroughTheScript:
    async def test_cuts_once_when_the_words_are_reached(self, read):
        """However often the place is told, and also when it steps over the word."""
        read.marks.begin(0)
        assert await go(read, 1, 2, 2) == []
        assert await go(read, 3, 3, 4) == ["b"]
        assert await go(read, 12) == ["b", None]

    async def test_going_back_and_reading_again_cuts_again(self, read):
        """A line read again gets its camera again."""
        read.marks.begin(0)
        await go(read, 4, 0)
        assert await go(read, 1, 3) == ["b", "b"]

    async def test_a_mark_at_the_very_start(self, read):
        """The read starts on it."""
        read.marks.begin(3)
        assert await go(read) == ["b"]

    async def test_a_jump_past_marks_is_not_reading(self, read):
        """Those jumped over are left, one just before the new place is followed."""
        read.marks.begin(0)
        assert await go(read, 58) == []
        read.marks.begin(0)
        assert await go(read, 61) == ["a"]

    @pytest.mark.parametrize("why", ["not auto", "paused", "stopped", "freestyle", "no multicam", "unknown"])
    async def test_nothing_is_cut(self, read, why):
        """A person chooses, nothing is being read, or there is no such camera."""
        if why == "not auto":
            read.cam.on = False
        elif why == "paused":
            read.server.is_paused = True
        elif why == "stopped":
            read.server.is_prompting = False
        elif why == "freestyle":
            read.server.free.on = True
        elif why == "no multicam":
            read.server.recorder = object()
        else:
            read.server.parsed_script.camera_marks = [(3, "Drone")]
        read.marks.begin(0)
        assert await go(read, 3, 4) == []


class TestTellingMulticam:
    async def test_what_is_sent_and_what_comes_back(self):
        """The camera or Auto; an older multicam without this says nothing and nothing breaks."""
        got = []

        async def take(request):
            got.append(await request.json())
            return web.json_response({"ok": True, "result": "cut"})
        app = web.Application()
        app.router.add_post("/api/script_camera", take)
        async with TestServer(app) as new, TestServer(web.Application()) as old:
            there, before = (str(s.make_url("")).rstrip("/") for s in (new, old))
            assert await multicam_link.script_camera(there, "b") == "cut"
            assert await multicam_link.script_camera(there, None) == "cut"
            assert got == [{"camera_id": "b"}, {"auto": True}]
            assert await multicam_link.script_camera(before, "b") == ""
        assert await multicam_link.script_camera("http://127.0.0.1:9", "b") == ""

    async def test_the_recorder_passes_it_on(self):
        """The real one, not a stand-in, to a multicam that isn't there."""
        async def changed():
            pass
        assert await Multicam("http://127.0.0.1:9", lambda *a, **k: None, changed).script_camera("b") == ""
