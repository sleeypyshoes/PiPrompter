"""When a read is over (ending.py): the last word of the script, and then nobody saying anything for a while."""

import asyncio
from pathlib import Path

import pytest

from autocue import ending as ending_mod
from autocue.config import DEFAULT_CONFIG
from autocue.ending import CHOICES, QUIET, Ending
from autocue.judge import Heard
from autocue.linecheck import DEFAULTS
from autocue.pauses import Pauses
from tests.test_pauses import STEP, sound
from tests.test_recorder import Request, body
from tests.test_remote import server as server  # noqa: F401 - the fixture

SPEECH, ROOM = -28, -62


class Take:
    """A read whose last word was said at 100: what the microphone and the recogniser then have."""

    def __init__(self, loud=lambda t: ROOM, words=(), listener=True, heard_to=None):
        self.now = 100.0
        self.pauses, self.loud, self.said = Pauses(), loud, list(words)
        self.ending = Ending(self.pauses, lambda: self.now)
        self.now = 80.0
        self.ending.begin()
        if listener:
            self.ending.words = lambda since: [h for h in self.said if h.start >= since and h.start <= self.now]
            self.ending.heard_to = heard_to or (lambda: self.now)
        self.until(100.0, lambda t: SPEECH if t % 5 < 4 else ROOM)
        self.ending.wait()

    def until(self, end, loud=None):
        while self.now < end - STEP / 2:
            self.now += STEP
            level = (loud or self.loud)(self.now)
            if level is not None:
                self.pauses.note(sound(level), self.now)

    def ends(self, enough=7, latest=60.0):
        """How long after the script's last word the read ends."""
        while self.now < 100 + latest:
            if self.ending.quiet(enough):
                return self.now - 100
            self.until(self.now + 0.1)
        return None


def talk(*spans):
    """Words half a second apart, and as loud as the read, in each (from, to)."""
    words = [Heard("so", a + n / 2, a + n / 2 + 0.3) for a, b in spans for n in range(int((b - a) * 2))]
    return {"loud": lambda t: SPEECH if any(a <= t <= b for a, b in spans) else ROOM, "words": words}


class TestQuiet:
    def test_nothing_more_said(self):
        """It ends once it has been quiet for as long as was set."""
        assert Take().ends(7) == pytest.approx(7, abs=0.3)
        assert Take().ends(3) == pytest.approx(3, abs=0.3)

    def test_talking_on_keeps_it_going(self):
        """However long, and the quiet is counted from the last word said."""
        assert Take(**talk((101, 125))).ends() == pytest.approx(25 + 7, abs=0.6)

    def test_a_pause_shorter_than_that_is_not_the_end(self):
        assert Take(**talk((101, 104), (109, 112), (118, 120))).ends() == pytest.approx(20 + 7, abs=0.6)

    def test_said_more_quietly(self):
        """Somebody who turns away, 20 dB down, is still talking."""
        spoken = talk((101, 110))
        spoken["loud"] = lambda t: SPEECH - 20 if 101 <= t <= 110 else ROOM
        assert Take(**spoken).ends() == pytest.approx(10 + 7, abs=0.6)

    def test_words_made_of_the_noise_of_the_place(self):
        """The recogniser makes a word of the wind now and then: no louder than the place, so nobody said it."""
        words = [Heard("the", 100.0 + n, 100.2 + n, 0.3) for n in range(60)]
        assert Take(words=words).ends() == pytest.approx(7, abs=0.3)

    def test_bangs_with_no_words(self):
        """A door every few seconds is nobody talking."""
        assert Take(loud=lambda t: -20 if t % 4 < 0.3 else ROOM).ends() == pytest.approx(7, abs=0.3)

    def test_a_place_as_loud_as_the_voice(self):
        """Loudness tells nothing there: the words alone do."""
        take = Take(words=talk((101, 110))["words"])
        take.pauses.loud = lambda a, b: None
        assert take.ends() == pytest.approx(10 + 7, abs=0.6)

    def test_a_recogniser_that_has_fallen_behind(self):
        """A Pi with too much to do: what it hasn't listened to yet goes by loudness."""
        assert Take(loud=talk((101, 115))["loud"], heard_to=lambda: 100.0).ends() == pytest.approx(15 + 7, abs=0.6)

    def test_no_recogniser_of_everything(self):
        """Following the old way: by loudness."""
        assert Take(loud=talk((101, 115))["loud"], listener=False).ends() == pytest.approx(15 + 7, abs=0.6)

    def test_the_microphone_was_unplugged(self):
        """Nobody knows if it is quiet: it goes on until the sound is back, or Stop."""
        assert Take(loud=lambda t: None).ends() is None
        assert Take(loud=lambda t: None if t < 110 else ROOM).ends() == pytest.approx(10 + 7, abs=0.6)

    def test_no_microphone_all_along(self):
        ending = Ending(Pauses(), lambda: 100.0)
        ending.begin()
        ending._since = 92.0
        assert ending.quiet(7) and not ending.quiet(9)


class TestInARead:
    async def read(self, server, spoke):  # noqa: F811
        """At the last word, with `spoke` a list of when something was last said."""
        server.line_check.settings["end_quiet"] = 0.3
        server.ending._spoke = lambda since: spoke[0]
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        last = server.line_check.sentences[-1].last_raw
        await server.send_position(last, 0, 0, 1.0, False)
        return last

    async def test_talking_on_and_then_quiet(self, server):  # noqa: F811
        spoke = [0.0]
        await self.read(server, spoke)
        for _ in range(6):
            spoke[0] = server.ending.clock()
            await asyncio.sleep(0.1)
        assert server.is_prompting
        await asyncio.sleep(0.6)
        assert not server.is_prompting and server.sent[-1]["type"] == "finished"

    async def test_stop_stops_at_once(self, server):  # noqa: F811
        """While they are still talking, and it isn't stopped a second time."""
        await self.read(server, [float("inf")])
        await asyncio.sleep(0.1)
        await server._on_stop_prompting_message(None, {})
        assert not server.is_prompting
        await asyncio.sleep(0.3)
        assert server._end_task is None and "finished" not in [m["type"] for m in server.sent]

    async def test_a_pause_is_not_quiet(self, server):  # noqa: F811
        """Paused at the last word: nothing is counted until it goes on."""
        await self.read(server, [0.0])
        await server._on_pause_message(None, {"paused": True})
        await asyncio.sleep(0.6)
        assert server.is_prompting
        await server._on_pause_message(None, {"paused": False})
        await asyncio.sleep(0.6)
        assert not server.is_prompting

    async def test_a_run_of_retakes(self, server):  # noqa: F811
        """The last line read again ends the same way."""
        server.redo_pause = 0.0
        spoke = [float("inf")]
        server.line_check.settings["end_quiet"] = 0.2
        server.ending._spoke = lambda since: spoke[0]
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server.start_redos([1])
        await server.send_position(server.line_check.sentences[1].last_raw, 0, 0, 1.0, False)
        await asyncio.sleep(0.5)
        assert server.is_prompting
        spoke[0] = server.ending._since = 0.0
        await asyncio.sleep(0.4)
        assert not server.is_prompting and server.redos is None


class TestTheSetting:
    def test_as_it_comes(self):
        """Seven seconds, wherever it is written."""
        assert DEFAULTS["end_quiet"] == DEFAULT_CONFIG["line_check"]["end_quiet"] == QUIET == 7 and QUIET in CHOICES

    async def test_saved(self, server):  # noqa: F811
        for sent, kept in (10, 10), (0, 10), ("5", 10), (True, 10), (3, 3):
            assert body(await server._handle_line_check_save(Request({"end_quiet": sent})))["end_quiet"] == kept

    @pytest.mark.parametrize("page", ["remote.html", "index.html"])
    def test_on_both_screens(self, page):
        """The same choices as an AI is given."""
        text = Path(ending_mod.__file__).with_name("static").joinpath(page).read_text(encoding="utf-8")
        assert "At the end, stop after quiet for" in text and "end_quiet || 7" in text
        for n in CHOICES:
            assert f'<option value="{n}">{n} seconds</option>' in text or f"[{n}, '{n} seconds']" in text
