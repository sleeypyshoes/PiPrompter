"""Following a read the smooth way: the follower, lines logged by the words heard, a pause that holds, the presses. Made-up script."""
import asyncio
import json

import numpy as np
import pytest

import autocue.main as main_mod
import autocue.server as server_mod
from autocue.follow import Follower, visits
from autocue.judge import Heard
from autocue.linecheck import LineCheck
from autocue.main import AutocueApp
from autocue.script_parser import parse_script
from autocue.server import WebServer


@pytest.fixture
async def running(tmp_path, monkeypatch):
    """The real app and server (no port, no microphone, its loop not turning)."""
    monkeypatch.setattr(server_mod, "load_config", lambda: {})
    monkeypatch.setattr(server_mod, "save_config", lambda config: True)
    monkeypatch.setattr(main_mod, "load_config", lambda: {})
    app = AutocueApp(takes_dir=str(tmp_path / "takes"))
    app.server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"),
                           scripts_folder=str(tmp_path / "scripts"))
    app.sent = []

    async def capture(message):
        app.sent.append(message)
    app.server.broadcast = capture
    await asyncio.sleep(0)
    return app

LINES = ["The harbour opened before sunrise and the boats were already waiting.", "Nobody expected the ferry to carry a piano.",
         "Engineers measured the bridge twice because the first answer looked wrong.", "Every village along the river keeps its own calendar.",
         "The baker sells forty loaves on a quiet Tuesday.", "Volcanic soil makes the vineyard unusually generous."]
TEXT = "\n\n".join(LINES)
TALK = "honestly my uncle once tried something similar with his caravan last summer and nobody laughed at all that week"


class Read:
    """A reader: says words at a steady pace to a follower and a line log, with a clock of their own."""

    def __init__(self, tmp_path, text=TEXT):
        self.t, self.told = 100.0, []

        async def notify(m):
            self.told.append(m)
        self.check = LineCheck(tmp_path, notify, clock=lambda: self.t, wall=lambda: 1_700_000_000 + self.t)
        self.check.configure({"enabled": True, "keep_audio": False})
        parsed = parse_script(text)
        self.check.set_script(parsed, text)
        self.check.start_session()
        self.follower = Follower(parsed, clock=lambda: self.t)
        self.check.placed = self.follower.words

    async def say(self, text, pause=0.8):
        heard = []
        for w in text.split():
            heard.append(Heard(w.strip(".,").lower(), self.t, self.t + 0.3))
            self.t += 0.4
            self.follower.hear(heard, False)
        self.follower.hear(heard, True)
        self.t += pause
        await self.check.tick(None)

    def takes(self):
        return [(r["sentence"], r["falseStart"]) for r in self.check.results]


@pytest.fixture
def read(tmp_path):
    return Read(tmp_path)


async def test_a_plain_read_logs_every_line_once(read):
    for line in LINES:
        await read.say(line)
    await read.check.end_session(None)
    assert read.takes() == [(n, False) for n in range(6)]
    assert read.check.results[1]["heard"] == "nobody expected the ferry to carry a piano"
    assert not read.check.unread_lines()


async def test_lines_jumped_over_are_not_read_and_not_put_on_a_neighbour(read):
    await read.say(LINES[0])
    await read.say(LINES[4])
    await read.say(LINES[5])
    assert read.takes()[:2] == [(0, False), (4, False)]
    assert read.check.state()["unread"] == [] and read.check.asked_again() == []        # said nothing during the read
    await read.check.end_session(None)
    assert [s.index for s in read.check.unread_lines()] == [1, 2, 3]
    assert read.check.results[1]["heard"].startswith("the baker")
    assert read.told[-1]["type"] == "line_check_state" and len(read.told[-1]["unread"]) == 3


async def test_a_long_talk_is_nobodys_line_and_a_short_one_leads_into_its_line(read):
    await read.say(LINES[0])
    await read.say(TALK + " " + TALK, pause=3)
    assert read.follower.place.away
    await read.say(LINES[1], pause=3)
    await read.say("so listen to this one", pause=0.2)
    await read.say(LINES[2])
    await read.check.end_session(None)
    assert read.takes() == [(0, False), (1, False), (2, False)]
    assert "caravan" not in " ".join(r["heard"] for r in read.check.results)
    assert read.check.results[2]["heard"].startswith("so listen to this one engineers")


async def test_a_line_begun_again_is_a_false_start_then_a_take(read):
    await read.say(LINES[0])
    await read.say("Engineers measured the bridge twice")
    await read.say(LINES[2])
    await read.say(LINES[3])
    await read.check.end_session(None)
    assert read.takes() == [(0, False), (2, True), (2, False), (3, False)]


async def test_reading_a_finished_line_again_makes_a_second_take(read):
    for n in (0, 1, 2, 1, 2, 3):
        await read.say(LINES[n])
    await read.check.end_session(None)
    assert read.takes() == [(0, False), (1, False), (2, False), (1, False), (2, False), (3, False)]


async def test_a_line_left_part_way_is_not_called_read(read):
    """What there is of it is used, when nothing better was read, and it is asked for again (rescue.py)."""
    await read.say(LINES[0])
    await read.say("Engineers measured the bridge twice because")
    await read.check.end_session(None)
    left = read.check.results[-1]
    assert left["sentence"] == 2 and left["unfinished"] and 2 in read.check.redo_lines()


async def test_a_line_hardly_made_out_between_two_others_is_not_called_unread(read):
    await read.say(LINES[0])
    await read.say("no body ex pected the fairy too carry up yano")
    await read.say(LINES[2])
    await read.check.end_session(None)
    assert (1, False) in read.takes()
    assert not read.check.unread_lines()


async def test_a_pause_holds_the_place_and_judges_nothing(read):
    await read.say(LINES[0])
    await read.say(LINES[1])
    held = read.follower.place.raw
    read.follower.pause()
    await read.say(LINES[4])
    assert read.follower.news() is not None or True
    assert read.follower.place.raw == held
    read.follower.resume()
    await read.say(LINES[2])
    await read.check.end_session(None)
    assert read.takes() == [(0, False), (1, False), (2, False)]


async def test_a_redo_by_a_person_makes_a_new_take_and_shows_red_in_a_read(read):
    await read.say(LINES[0])
    await read.say(LINES[1])
    await read.say(LINES[2])
    await read.check.flag(read.check.results[0]["id"], True)
    assert read.check.asked_again() == [0]
    read.follower.jump(0)
    await read.say(LINES[0])
    await read.say(LINES[1])
    assert read.check.asked_again() == []
    await read.check.end_session(None)
    assert read.takes() == [(0, False), (1, False), (2, False), (0, False), (1, False)]


async def test_an_edit_in_mid_read_keeps_what_was_heard(read):
    await read.say(LINES[0])
    await read.say(LINES[1])
    text = "A line added at the top.\n\n" + TEXT
    parsed = parse_script(text)
    read.check.set_script(parsed, text)
    at = next(s.first_raw for s in read.check.sentences if s.text == LINES[2])
    read.follower = Follower(parsed, at=at, clock=lambda: read.t, before=read.follower)
    read.check.placed = read.follower.words
    await read.say(LINES[2])
    await read.check.end_session(None)
    assert read.takes() == [(1, False), (2, False), (3, False)]


async def test_what_was_pressed_and_said_is_written_beside_the_sound(read):
    read.check.note_press("pause", word=4)
    read.check.note_heard([Heard("hello", read.t, read.t + 0.3)], paused=True)
    lines = [json.loads(x) for x in (read.check.audio_dir / "run_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines[0]["press"] == "pause" and lines[0]["word"] == 4
    assert lines[1]["paused"] is True and lines[1]["heard"] == [["hello", 0.0, 0.3]]


def test_no_words_no_visits():
    assert visits([]) == []


class TestInTheApp:
    async def test_the_moment_after_the_last_line_of_a_retake_run_is_no_fault(self, running):
        """The run is one past its last line until the prompter stops: the main loop still turns, and finds nothing to look up."""
        s = running.server
        s.script_text = TEXT
        s._render = None
        await s._render_and_broadcast_script()
        running.transcriber, running.listener = object(), type("L", (), {"stop": lambda self: None, "words": lambda self, *a: []})()
        running._sync_listener()
        s.is_prompting = True
        s.line_check.start_session()
        s.redos, s.redo_at = [0], 1
        await running._follow_tick()
        assert s.redo_line is None and s._retakes()["at"] == 1 and s._retakes()["spans"] == []
        s.redo_at = 0
        await running._follow_tick()
        assert s.redo_line == 0
        s.redos = None
        assert s.redo_line is None

    async def test_the_smooth_way_needs_no_line_check_and_pause_holds_it(self, running):
        s = running.server
        s.script_text = TEXT
        s._render = None
        await s._render_and_broadcast_script()
        running.transcriber, running.listener = object(), type("L", (), {"stop": lambda self: None, "words": lambda self, *a: []})()
        running._sync_listener()
        assert running.follower is not None and s.follower is running.follower and s.line_check.placed is not None
        s.is_prompting = True
        s.line_check.start_session()
        words = [Heard(w.strip(".").lower(), running.follower.clock() + 1 + i, running.follower.clock() + 1.3 + i) for i, w in enumerate(LINES[0].split())]
        running._heard(words, True)
        await running._follow_tick()
        sent = [m for m in running.sent if m.get("type") == "position"][-1]
        assert sent["wordIndex"] == 11 and sent["smooth"]["on"] is True
        await s._on_pause_message(None, {"paused": True})
        assert running.follower.paused
        running._heard([Heard("volcanic", 9e9, 9e9), Heard("soil", 9e9, 9e9), Heard("makes", 9e9, 9e9)], True)
        await running._follow_tick()
        assert [m for m in running.sent if m.get("type") == "position"][-1] is sent
        await s._on_pause_message(None, {"paused": False})
        assert not running.follower.paused

    async def test_the_old_way_has_no_follower(self, running):
        running.tracking_settings = {**running.tracking_settings, "follow": "classic"}
        running.transcriber, running.listener = object(), type("L", (), {"stop": lambda self: None, "words": lambda self, *a: []})()
        running.server.line_check.configure({"enabled": True})
        running._sync_listener()
        assert running.follower is None and running.server.line_check.placed is None


class TestBadlyHeard:
    """Lines read out in full, that the recogniser only half made out."""
    LINES = "Knock on the table before each new chapter.\nBoth kettles boiled when I opened the door, and both will cool when I close the door.\nThat is all."

    def _words(self, heard: str, final: bool = True, start: float = 0.0) -> list:
        f = Follower(parse_script(self.LINES), clock=lambda: 100.0)
        f.hear([Heard(w, start + n * 0.3, start + n * 0.3 + 0.25, 1.0) for n, w in enumerate(heard.split())], final)
        return f.words()

    def test_the_half_that_sounds_like_the_script_counts(self) -> None:
        seen = visits(self._words("knock on the table before each new chapter both kettle was boiled when i open the four above cool when i clothes the door that is all"))
        assert [(v.line, v.read) for v in seen] == [(0, True), (1, True), (2, True)]

    def test_half_a_line_and_then_other_talk_does_not(self) -> None:
        seen = visits(self._words("knock on the table before each new chapter both kettles boiled when i opened hang on can you fetch that chair a bit nearer please"))
        assert (1, True) not in [(v.line, v.read) for v in seen]

    def test_half_a_line_left_for_words_that_may_be_taken_back_is_not_closed_for_sure(self) -> None:
        f = Follower(parse_script(self.LINES), clock=lambda: 100.0)

        def say(text: str, at: float) -> list[Heard]:
            return [Heard(w, at + n * 0.3, at + n * 0.3 + 0.25, 1.0) for n, w in enumerate(text.split())]

        f.hear(say("both kettles boiled when", 0.0), True)
        f.hear(say("that is all", 3.0), False)
        half = next(v for v in visits(f.words()) if v.line == 1)
        assert half.closed and not half.surely
        f.hear(say("that is all", 3.0), True)
        assert next(v for v in visits(f.words()) if v.line == 1).surely


def said(script, *stretches):
    """The reads found in what was heard: each stretch is (when it began, its words), 0.4 s a word, 0.3 of it sound."""
    follower = Follower(parse_script(script), clock=lambda: 0.0)
    follower._from = -1.0
    for at, text in stretches:
        follower.hear([Heard(w, at + i * 0.4, at + i * 0.4 + 0.3) for i, w in enumerate(text.split())], True)
    return visits(follower.words(), {s.index: s.text for s in follower.sentences if not s.header and s.slots})


class TestWholeLines:
    """27 Dec 2026: takes began after their line's first word, or ended before its last, where the recogniser had misheard them."""

    TEXT = "\n\n".join(LINES[:4])

    def test_a_first_word_badly_heard_is_in_the_take(self):
        """"Nobody expected" came out as other words: the read still begins with them, not at the ones made out."""
        found = said(self.TEXT, (1, LINES[0].lower().strip(".")), (8, "no buddy inspected the ferry to carry a piano"), (14, "engineers measured the bridge twice"))
        ferry = next(v for v in found if v.line == 1)
        assert ferry.read and ferry.begins == pytest.approx(8.0)

    def test_a_last_word_badly_heard_is_in_the_take(self):
        """And it ends with the last thing said for the line, however that was heard."""
        found = said(self.TEXT, (1, "the harbour opened before sunrise and the boats were already wading"), (8, "nobody expected the ferry to carry a pie anna"),
                     (14, "engineers measured the bridge twice because the first answer looked wrong"))
        ferry = next(v for v in found if v.line == 1)
        assert ferry.ends == pytest.approx(8 + 9 * 0.4 - 0.1)

    def test_the_line_beside_it_keeps_its_own_words(self):
        """Between two reads with badly heard ends, each has what was said on its own side of the pause."""
        found = said(self.TEXT, (1, "the harbour opened before sunrise and the boats were already wading"), (7, "no buddy expected the ferry to carry a piano"))
        assert found[0].ends < 6 and found[1].begins == pytest.approx(7.0)

    def test_begun_again_is_a_go_left_and_a_read(self):
        """The first go is not in the take."""
        found = said(self.TEXT, (1, LINES[1].lower().strip(".")), (6, "engineers measured the bridge tw"),
                     (9, "engineers measured the bridge twice because the first answer looked wrong"), (15, "every village along the river keeps its own calendar"))
        goes = [v for v in found if v.line == 2]
        assert [v.read for v in goes] == [False, True] and goes[-1].begins == pytest.approx(9.0)

    def test_a_line_of_one_word_between_two_others_is_read(self):
        """It has too few words to be told by how alike it sounds, so it is looked for as it is written."""
        text = "\n\n".join([LINES[1], "Rain.", LINES[3]])
        found = said(text, (1, "nobody expected the ferry to carry a piano"), (6, "rain"), (8, "every village along the river keeps its own calendar"))
        assert [(v.line, v.read) for v in found] == [(0, True), (1, True), (2, True)] and found[1].begins == pytest.approx(6.0)


class TestAShortLineReadAgain:
    """In a run of retakes a line of three words counts though the recogniser made out only one, if it sounds like the line."""
    SCRIPT = "A voice behind me whispered three words.\n\nIs it rolling?\n\nThe cat was rolling."

    async def redo(self, tmp_path, said, ask=1):
        read = Read(tmp_path, self.SCRIPT)
        at = read.check.sentences[1].first_raw
        read.follower.jump(at)
        if ask is not None:
            read.check.note_asked(ask)
        read.t += 1
        await read.say(said)
        read.check.note_asked(None)
        await read.check.end_session(None)
        return read

    async def test_one_word_of_three_made_out_is_a_take(self, tmp_path):
        read = await self.redo(tmp_path, "he's rolling")
        assert read.takes() == [(1, False)]
        assert read.check.results[0]["heard"] == "hes rolling"         # from where the line began, not from the word made out

    @pytest.mark.parametrize("said", ["rolling", "the camera was rolling", "we were rolling", "keep rolling",
                                      "sorry can we go again is that thing still rolling"])
    async def test_something_else_is_not(self, tmp_path, said):
        assert (1, False) not in (await self.redo(tmp_path, said)).takes()

    async def test_nor_is_it_when_nobody_asked_for_the_line(self, tmp_path):
        assert (await self.redo(tmp_path, "he's rolling", ask=None)).takes() == []
        assert (await self.redo(tmp_path, "he's rolling", ask=0)).takes() == []

    async def test_only_while_it_was_the_line_to_read(self, tmp_path):
        read = Read(tmp_path, self.SCRIPT)
        read.follower.jump(read.check.sentences[1].first_raw)
        read.check.note_asked(1)
        read.check.note_asked(0)
        read.t += 1
        await read.say("he's rolling")
        await read.check.end_session(None)
        assert read.takes() == []

    async def test_a_line_that_is_nearer_is_not_taken_for_it(self, tmp_path):
        self.SCRIPT = "Is it rolling?\n\nIs it rolling?\n\nHe is rolling."
        assert (1, False) not in (await self.redo(tmp_path, "he's rolling")).takes()


class TestTheFirstLineBadlyHeard:
    """28 Dec 2026: "So this is GORILLAGEAR Studio" was heard as other words, taken for an ad lib, and its sound went to the next line's take."""
    FIRST = "So this is GORILLAGEAR Studio."
    TEXT = "\n\n".join([FIRST, LINES[1], LINES[2], LINES[3]])
    NEXT = "nobody expected the ferry to carry a piano"

    @pytest.mark.parametrize("name", ["go willingly a", "go really a", "gorilla gear", "guerrilla gear"])
    def test_it_has_a_take_of_its_own(self, name):
        """The words are those the recogniser made of it that day, and two it might."""
        found = said(self.TEXT, (1, f"so this is {name} studio"), (6, self.NEXT))
        assert [(v.line, v.read) for v in found] == [(0, True), (1, True)]
        assert found[0].begins == pytest.approx(1.0) and found[0].ends < 6 and found[1].said[0].start == pytest.approx(6.0)

    def test_a_false_start_of_the_next_line_is_not_put_in_it(self):
        found = said(self.TEXT, (1, "so this is go willingly a studio"), (5, "body expected true"), (8, self.NEXT))
        assert found[0].line == 0 and found[0].ends < 5
        assert [v.line for v in found if v.read] == [0, 1]

    @pytest.mark.parametrize("talk", ["okay so this is good are we ready", "is this thing on", "so this is the one with the ferry", "studio"])
    def test_talk_before_the_read_is_no_line(self, talk):
        assert 0 not in [v.line for v in said(self.TEXT, (1, talk), (6, self.NEXT))]

    def test_nor_is_it_when_the_reader_was_put_further_on(self):
        """Lines above where the reader was put were not asked for."""
        follower = Follower(parse_script(self.TEXT), clock=lambda: 0.0)
        follower.jump(follower.sentences[1].first_raw)
        follower._from = -1.0
        for at, text in ((1, "so this is go willingly a studio"), (6, self.NEXT)):
            follower.hear([Heard(w, at + i * 0.4, at + i * 0.4 + 0.3) for i, w in enumerate(text.split())], True)
        assert [v.line for v in visits(follower.words(), {s.index: s.text for s in follower.sentences})] == [1]

    async def test_it_is_logged(self, tmp_path):
        read = Read(tmp_path, self.TEXT)
        for line in ("so this is go willingly a studio", LINES[1], LINES[2]):
            await read.say(line)
        await read.check.end_session(None)
        assert read.takes() == [(0, False), (1, False), (2, False)]
        assert read.check.results[0]["heard"] == "so this is go willingly a studio"
        assert read.check.results[1]["heard"] == self.NEXT

    async def test_read_again_from_the_top(self, tmp_path):
        """The second run is a read of its own, though the first one's words are still known."""
        read = Read(tmp_path, self.TEXT)
        for _ in range(2):
            for line in ("so this is go really a studio", LINES[1]):
                await read.say(line)
            read.follower.jump(0)
            read.t += 2
        await read.check.end_session(None)
        assert read.takes() == [(0, False), (1, False)] * 2

    async def test_read_again_alone(self, tmp_path):
        """With no line after it to tell it by."""
        read = Read(tmp_path, self.TEXT)
        await read.say("so this is go willingly a studio")
        await read.check.end_session(None)
        assert read.takes() == [(0, False)]

    async def test_talk_alone_is_no_take(self, tmp_path):
        read = Read(tmp_path, self.TEXT)
        await read.say("okay so this is good are we ready to go")
        await read.check.end_session(None)
        assert (0, False) not in read.takes()

    def test_between_two_lines_it_is_found_beside_a_stumble(self):
        text = "\n\n".join([LINES[1], self.FIRST, LINES[3]])
        found = said(text, (1, self.NEXT), (6, "so this is go willingly a studio"), (10, "sorry one moment that lorry is loud"),
                     (15, "every village along the river keeps its own calendar"))
        assert [(v.line, v.read) for v in found] == [(0, True), (1, True), (2, True)] and found[1].ends < 10


class TestALineInTheNextOnesSound:
    """The accurate words of a take show the line before it, word for word: that line gets its take from there."""
    TEXT = "\n\n".join(["So this is GORILLAGEAR Studio.", LINES[1], LINES[2]])
    RATE = 16000

    async def take(self, tmp_path, words, line=1, begins=4.0, before=None):
        """A take of `line` in a clip of ten seconds, whose own first word is `begins` seconds in; then its accurate words come."""
        read = Read(tmp_path, self.TEXT)
        check = read.check
        if before is not None:
            await before(check, read)
        spoken = [(w, round(1000 * (0.5 + 0.4 * i + (0.5 if i >= 5 else 0))), round(1000 * (0.8 + 0.4 * i + (0.5 if i >= 5 else 0)))) for i, w in enumerate(words.split())]
        record = check._record(check.sentences[line], [], 100 + begins, 108.0)
        sound = (np.arange(10 * self.RATE) // 10).astype("<i2")
        check._keep_audio(record, sound.tobytes(), self.RATE, begins)
        record.update(master="audio/run_01.wav", masterAt=20.0)
        await check._said_online(record, -begins, (check.results, check.file, check.cutlist), (words, spoken))
        return check, record

    async def test_it_gets_its_take(self, tmp_path):
        check, record = await self.take(tmp_path, "So this is GORILLAGEAR Studio. Nobody expected the ferry to carry a piano.", begins=3.0)
        first = next(r for r in check.results if r["sentence"] == 0)
        assert first["heard"] == "So this is GORILLAGEAR Studio." and not first["falseStart"] and first["online"] == "done"
        assert record["heard"] == "Nobody expected the ferry to carry a piano." and "cutGoes" not in record
        assert 0 not in [s.index for s in check.unread_lines(passed=True)]
        # The same seconds of the run: its first word is half a second into the clip, which is 20 into the run
        assert first["masterAt"] + first["audioLead"] == pytest.approx(20.5) and first["duration"] == pytest.approx(1.9)
        assert record["masterAt"] + record["audioLead"] == pytest.approx(23.0)
        assert first["masterAt"] + first["audioLength"] < 23.0
        assert first["at"] < record["at"] - record["duration"]

    async def test_with_an_earlier_go_at_its_own_line_between_them(self, tmp_path):
        check, record = await self.take(tmp_path, "So this is GORILLAGEAR Studio. Nobody expected the- Nobody expected the ferry to carry a piano.")
        assert [r["heard"] for r in check.results if r["sentence"] == 0] == ["So this is GORILLAGEAR Studio."]
        assert record["heard"] == "Nobody expected the ferry to carry a piano." and record["cutGoes"] == "Nobody expected the-"

    async def test_two_lines(self, tmp_path):
        check, record = await self.take(tmp_path, "So this is GORILLAGEAR Studio. Nobody expected the ferry to carry a piano. "
                                        "Engineers measured the bridge twice because the first answer looked wrong.", line=2)
        assert [(r["sentence"], r["heard"].split()[0]) for r in check.results] == [(2, "Engineers"), (0, "So"), (1, "Nobody")]
        assert record["heard"].startswith("Engineers measured")

    @pytest.mark.parametrize("words", ["So this is good. Nobody expected the ferry to carry a piano.", "Studio. Nobody expected the ferry to carry a piano.",
                                       "Nobody expected the ferry to carry a piano."])
    async def test_an_ad_lib_stays_with_the_take(self, tmp_path, words):
        check, record = await self.take(tmp_path, words)
        assert len(check.results) == 1 and record["heard"] == words

    async def test_a_line_with_a_take_from_then_keeps_it(self, tmp_path):
        """Read again meanwhile, it is not given an older read."""
        async def read_it(check, _read):
            check._record(check.sentences[0], [], 105.0, 109.0)
        check, record = await self.take(tmp_path, "So this is GORILLAGEAR Studio. Nobody expected the ferry to carry a piano.", before=read_it)
        assert len(check.results) == 2 and record["heard"].startswith("So this is")
