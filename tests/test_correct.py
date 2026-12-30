"""Putting takes right after a read (correct.py), and hearing them back, as Studio's connector asks for it. Made-up lines and sound."""

import json
import wave

import numpy as np
import pytest

from autocue import correct
from autocue.correct import KEPT
from autocue.linecheck import kept_words
from tests.test_assist import SCRIPT, asked, do, heard, save
from tests.test_recorder import Request, body
from tests.test_recorder import server as server  # noqa: F401 - the fixture

RATE = 16000
SAID = [*heard("pizza was first made in naples", 1.0), *heard("hawaiian", 4.0), *heard("hawaiian pizza was invented in canada", 5.0),
        *heard("the world eats five billion a year", 9.0)]


def rows(server):
    return {x["sentence"]: x for x in server.line_check.lines()}


async def report(server):
    return body(await server.assist._handle_recording(asked(server.line_check.stamp, words="1")))


@pytest.fixture
async def recorded(server, monkeypatch):  # noqa: F811
    """
    A run of 13 seconds with the script read in it, and its takes: line 1 cut short at both ends, line 2 with an earlier go at it, line 3
    never kept. The sound counts up, so that a piece of it says where it is from.
    """
    await server._handle_script_open(Request(await save(server, text=SCRIPT)))
    await server._on_start_prompting_message(None, {})
    check = server.line_check
    run = check.audio_dir / "run_01.wav"
    run.parent.mkdir(parents=True, exist_ok=True)
    sound = np.arange(13 * RATE) // 10
    with wave.open(str(run), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(sound.astype("<i2").tobytes())
    name = f"{run.parent.name}/{run.name}"
    for line, a, b in ((1, 1.7, 2.3), (2, 3.9, 6.9)):
        take = check._record(check.sentences[line], [], 0.0, b - a)
        check._keep_audio(take, sound[int((a - 0.25) * RATE):int((b + 0.1) * RATE)].astype("<i2").tobytes(), RATE, 0.25)
        take.update(master=name, masterAt=a - 0.25)
    await server._on_stop_prompting_message(None, {})
    check.masters = [{"file": name, "rate": RATE, "seconds": 13.0, "started": 1_700_000_000.0}]
    check._save()
    check.settle()

    async def hear(_path):
        return [[h.word, h.start, h.end, h.conf] for h in SAID]
    monkeypatch.setattr(server.assist, "hear", hear)
    return server


class TestWhatIsWrong:
    async def test_it_is_told_line_by_line(self, recorded):
        """Words a take leaves out, another go in it, and a line that was read and not kept."""
        one, two, three = (await report(recorded))["lines"]
        assert one["cut_wrong"]["lost"][:2] == ["pizza", "naples"] and "leaves out" in one["check"]
        assert two["cut_wrong"]["begun_again"] == 1 and two["false_starts"] == 1
        assert three["cut_wrong"]["kept"] is False and three["read_again"] is False

    async def test_where_a_take_ends_counts_its_lead_in(self, recorded):
        """What is said to play is what does: from a quarter of a second before its in-point, to the end of its sound."""
        one = (await report(recorded))["lines"][0]
        assert (one["at"], one["ends"]) == (pytest.approx(1.45, abs=0.02), pytest.approx(2.4, abs=0.02))


class TestFit:
    async def test_every_take_has_its_whole_line_and_no_more(self, recorded):
        """With room either side, and never into the words beside it."""
        status, got = await do(recorded, "correct", how="fit")
        assert status == 200 and [x["line"] for x in got["changed"]] == [1, 2, 3]
        assert [(x["at"], x["ends"]) for x in got["changed"]] == [(0.8, 3.1), (4.8, 7.1), (8.8, 11.4)]
        assert got["changed"][1]["heard"] == "hawaiian pizza was invented in canada"
        after = await report(recorded)
        assert not any("cut_wrong" in x for x in after["lines"]) and after["read_again"] == []

    async def test_the_sound_is_that_stretch_of_the_run(self, recorded):
        """The edit plays the piece that was asked for."""
        await do(recorded, "correct", how="fit", lines=[1])
        check = recorded.line_check
        best = rows(recorded)[1]["best"]
        with wave.open(str(check.audio_file(best["id"])), "rb") as f:
            first = np.frombuffer(f.readframes(1), dtype="<i2")[0]
        assert first == pytest.approx(0.8 * RATE / 10, abs=2)
        cuts, _runs, missing = check.voiceover_plan()
        assert missing == 0 and cuts[0]["start"] == pytest.approx(0.8, abs=0.05)

    async def test_a_line_told_another_way_is_given_what_was_said(self, recorded, monkeypatch):
        """No read of it was whole, so it was in no edit and no subtitles. It is told why it is still to be read again, and can be undone."""
        async def hear(_path):
            return [[h.word, h.start, h.end, h.conf] for h in (*SAID[:-7], *heard("people eat about five billion of them", 9.0))]
        monkeypatch.setattr(recorded.assist, "hear", hear)
        check = recorded.line_check
        check._record(check.sentences[3], heard("eat about five billion of", 0.3), 0.0, 2.5, True).update(at=1_700_000_011.5)
        status, got = await do(recorded, "correct", how="fit")
        assert status == 200 and got["changed"][-1]["line"] == 3 and got["changed"][-1]["heard"] == "people eat about five billion of them"
        three = (await report(recorded))["lines"][2]
        assert three["read_again"] and "as it is written" in three["why"] and "cut_wrong" not in three
        await do(recorded, "correct", how="undo", undo=got["undo"])
        assert rows(recorded)[3]["best"] is None

    async def test_nothing_to_do(self, recorded):
        await do(recorded, "correct", how="fit")
        status, got = await do(recorded, "correct", how="fit")
        assert status == 200 and got["changed"] == [] and "undo" not in got

    async def test_the_recording_and_the_takes_there_were_stay(self, recorded):
        """Nothing is written over."""
        folder = recorded.line_check.audio_dir
        before = {p.name: p.read_bytes() for p in folder.glob("*.wav")}
        await do(recorded, "correct", how="fit")
        assert all((folder / name).read_bytes() == data for name, data in before.items())


class TestByHand:
    async def test_one_end_moved(self, recorded):
        """The other stays where it was."""
        _status, got = await do(recorded, "correct", how="times", line=1, start=0.9)
        assert (got["changed"][0]["at"], got["changed"][0]["ends"]) == (0.9, pytest.approx(2.4, abs=0.02))

    async def test_a_stretch_given_to_a_line_with_no_take(self, recorded):
        """And the edit has it, at exactly those ends."""
        _status, got = await do(recorded, "correct", how="times", line=3, start=8.7, end=11.5)
        assert got["changed"] == [{"line": 3, "take": 1, "at": 8.7, "ends": 11.5, "heard": "the world eats five billion a year", "read_again": False}]

    async def test_split(self, recorded):
        """The rest is the next line's, unless another is named."""
        await do(recorded, "correct", how="times", line=1, start=0.8, end=7.0)
        _status, got = await do(recorded, "correct", how="split", line=1, at=3.5)
        assert [(x["line"], x["at"], x["ends"]) for x in got["changed"]] == [(1, 0.8, 3.5), (2, 3.5, 7.0)]

    async def test_join(self, recorded):
        """Two reads of a line that are one."""
        await do(recorded, "correct", how="times", line=1, start=0.8, end=1.6)
        _status, got = await do(recorded, "correct", how="join", line=1, takes=[1, 2])
        assert (got["changed"][0]["at"], got["changed"][0]["ends"]) == (0.8, pytest.approx(2.4, abs=0.02))

    async def test_a_flag_on_and_off(self, recorded):
        await do(recorded, "correct", how="flag", lines=[1])
        assert 1 in recorded.line_check.redo_lines()
        await do(recorded, "correct", how="flag", lines=[1], again=False)
        assert 1 not in recorded.line_check.redo_lines()

    @pytest.mark.parametrize("ask", [{"how": "times", "line": 3, "start": 5}, {"how": "times", "line": 1, "start": 6, "end": 5}, {"how": "times", "line": 1, "start": 20, "end": 21},
                                     {"how": "split", "line": 1, "at": 12}, {"how": "join", "line": 1, "takes": [1]}, {"how": "times", "line": 9, "start": 1, "end": 2},
                                     {"how": "times", "line": 1, "start": 1, "end": 2, "run": "4"}, {"how": "dance"}])
    async def test_what_cant_be_done_changes_nothing(self, recorded, ask):
        """And says why."""
        before = json.dumps(recorded.line_check.results)
        status, got = await do(recorded, "correct", **ask)
        assert status == 409 and got["error"] and json.dumps(recorded.line_check.results) == before
        assert not list(recorded.line_check.audio_dir.glob(f"{KEPT}*"))

    async def test_not_in_the_middle_of_a_read(self, recorded):
        await recorded._on_start_prompting_message(None, {})
        assert (await do(recorded, "correct", how="fit"))[0] == 409
        await recorded._on_stop_prompting_message(None, {})


class TestUndo:
    async def test_the_newest_first_back_to_how_it_was(self, recorded):
        """Each has its code, and an older one waits for those after it."""
        before = json.dumps(recorded.line_check.results)
        one = (await do(recorded, "correct", how="fit"))[1]["undo"]
        two = (await do(recorded, "correct", how="times", line=1, start=0.9))[1]["undo"]
        assert (await do(recorded, "correct", how="undo", undo=one))[0] == 409
        assert (await do(recorded, "correct", how="undo", undo=two))[0] == 200
        assert (await do(recorded, "correct", how="undo"))[0] == 200
        assert json.dumps(recorded.line_check.results) == before
        assert (await do(recorded, "correct", how="undo"))[0] == 409

    async def test_what_was_read_since_stays(self, recorded):
        """Undoing a correction loses no read."""
        await do(recorded, "correct", how="fit")
        check = recorded.line_check
        late = check._record(check.sentences[3], [], 0.0, 1.0)
        await do(recorded, "correct", how="undo")
        assert late in check.results and len(check.results) == 3


class Quiet:
    """The player with no speakers: what it was given, and where from."""

    def __init__(self, player):
        self.given, self._player = [], player
        player.play = self.play

    def play(self, pieces, at=0.0):
        self._player.pieces, self._player._at = pieces, at
        self.given.append(([p["sentence"] for p in pieces], round(at, 2)))
        return bool(pieces)


class TestHearingItBack:
    async def test_the_whole_read_a_line_and_the_next(self, recorded):
        """Each says what it is on."""
        await do(recorded, "correct", how="fit")
        quiet = Quiet(recorded.review_player)
        _status, got = await do(recorded, "play")
        assert quiet.given[-1] == ([1, 2, 3], 0.0) and got["line"] == 1 and got["on"] == "the prompter's speakers"
        _status, got = await do(recorded, "play", what="next")
        assert got["line"] == 2 and quiet.given[-1][1] == pytest.approx(2.3)
        _status, got = await do(recorded, "play", what="back")
        assert got["line"] == 1
        await do(recorded, "play", what="line", line=3)
        assert quiet.given[-1] == ([3], 0.0)
        assert (await do(recorded, "play", what="next"))[0] == 409

    async def test_pause_keeps_the_place_and_stop_does_not(self, recorded):
        await do(recorded, "correct", how="fit")
        quiet = Quiet(recorded.review_player)
        await do(recorded, "play")
        recorded.review_player._at = 3.0
        assert (await do(recorded, "play", what="pause"))[1]["paused"] is True
        await do(recorded, "play", what="carry_on")
        assert quiet.given[-1][1] == 3.0
        assert (await do(recorded, "play", what="stop"))[1] == {"playing": False}
        assert (await do(recorded, "play", what="carry_on"))[0] == 409

    async def test_from_a_place_in_it_and_its_waveform(self, recorded):
        """Studio draws the waveform of what is playing, and a press on it plays from there. Asking changes nothing."""
        await do(recorded, "correct", how="fit")
        quiet = Quiet(recorded.review_player)
        assert (await do(recorded, "play", what="where", shape=True))[1] == {"playing": False}
        await do(recorded, "play", at=3.5)
        assert quiet.given[-1] == ([1, 2, 3], 3.5)
        _status, got = await do(recorded, "play", what="where", shape=True)
        assert got["at"] == 3.5 and got["of"] == pytest.approx(7.2, abs=0.1) and len(quiet.given) == 1
        assert len(got["shape"]) == 160 and max(got["shape"]) == 100 and min(got["shape"]) >= 0
        assert "shape" not in (await do(recorded, "play", what="where"))[1]

    async def test_one_read_of_a_line_that_is_not_in_use(self, recorded):
        await do(recorded, "correct", how="fit")
        Quiet(recorded.review_player)
        _status, got = await do(recorded, "play", what="line", line=1, take=1)
        assert got["take"] == 1

    async def test_a_line_with_no_read(self, recorded):
        status, got = await do(recorded, "play", what="line", line=3)
        assert status == 409 and "no read" in got["error"]

    async def test_what_a_page_plays_is_told_too(self, recorded):
        """Whoever pressed play. It isn't believed for long."""
        take = rows(recorded)[2]["best"]
        await recorded._on_page_playing_message(None, {"on": True, "id": take["id"], "at": 1.5})
        now = recorded.assist.now()["playing"]
        assert now["playing"] and now["on"] == "a page" and now["line"] == 2 and now["at"] == 1.5
        recorded.assist._page["told"] -= 60
        assert recorded.assist.now()["playing"] == {"playing": False}


def said(text, start=0.0):
    return heard(text, start)


class TestWordsSaidTwice:
    """`said_twice`: a second go at some of a line's words, within one take of it."""

    def line(self, text):
        from autocue.judge import split_sentences
        from autocue.server import render_script_with_word_indices
        return split_sentences(render_script_with_word_indices(text)[2])[0]

    @pytest.mark.parametrize(("script", "words", "twice"), [
        ("The train was travelling between coastal towns and inland ones.", "the train was traveling between coastal travelling between coastal towns and inland ones", ["traveling between coastal"]),
        ("Keep it well above the shelf on which you put your cups.", "keep it well above shelf on which you put your cups above the shelf on which you put your cups", ["above shelf on which you put your cups"]),
        ("You can keep a duck.", "you can you can keep a duck", ["you can"]),
        ("They baked loaves just to please hungry neighbours down the road.", "they baked loaves just a piece hungry labels down just appease yeah just appease hungry neighbours down the road", ["just a piece hungry labels down just appease yeah"]),
        ("The very big duck.", "the very very big duck", ["very"])])
    def test_it_is_found_from_where_it_was_begun(self, script, words, twice):
        """Also where the recogniser missed a word in one of the two goes, or heard both wrong."""
        found = correct.said_twice(self.line(script), said(words))
        assert [x["words"] for x in found] == twice

    @pytest.mark.parametrize(("script", "words"), [
        ("A group sits in a room and changes a word in a book.", "a group sits in a room and changes a word in a book"),
        ("It was very, very good.", "it was very very good"),
        ("We came, we saw, we came back.", "we came we saw we came back"),
        ("The duck and the goose.", "the duck and the goose")])
    def test_what_the_script_says_twice_is_no_mistake(self, script, words):
        """Nor are small words that come round again."""
        assert correct.said_twice(self.line(script), said(words)) == []


class TestCuttingAStumble:
    @pytest.fixture
    async def stumbled(self, recorded, monkeypatch):
        """Line 1 with its middle said twice, whole in its take."""
        words = [*heard("pizza was first made pizza was first made in naples", 1.0), *SAID[6:]]
        words = [h for h in words if h.start < 3.9 or h.start >= 5.0]

        async def hear(_path):
            return [[h.word, h.start, h.end, h.conf] for h in words]
        monkeypatch.setattr(recorded.assist, "hear", hear)
        await do(recorded, "correct", how="times", line=1, start=0.8, end=4.2)
        return recorded

    async def test_it_is_pointed_out_and_cut(self, stumbled):
        """The edit plays the second go only, and the sound files there were are as they were."""
        folder = stumbled.line_check.audio_dir
        before = {p.name: p.read_bytes() for p in folder.glob("*.wav")}
        one = (await report(stumbled))["lines"][0]
        assert one["said_twice"] == [{"words": "pizza was first made", "at": 1.0, "until": 2.2}] and "begun again" in one["check"]
        status, got = await do(stumbled, "correct", how="repeats")
        assert status == 200 and [x["line"] for x in got["changed"]] == [1] and got["changed"][0]["left_out"] == "pizza was first made"
        cuts, _runs, missing = stumbled.line_check.voiceover_plan()
        assert missing == 0 and cuts[0]["start"] == pytest.approx(2.2, abs=0.1)
        one = (await report(stumbled))["lines"][0]
        assert "said_twice" not in one and one["heard"] == "pizza was first made in naples" and "check" not in one
        assert all((folder / name).read_bytes() == data for name, data in before.items())
        assert (await do(stumbled, "correct", how="repeats"))[1]["changed"] == []

    async def test_a_piece_from_the_middle(self, stumbled):
        """By its times; and a second cut leaves the first one out still."""
        _status, got = await do(stumbled, "correct", how="cut", line=1, **{"from": 1.3, "until": 2.2})
        assert got["changed"][0]["left_out"] == "was first made"
        _status, got = await do(stumbled, "correct", how="cut", line=1, **{"from": 1.0, "until": 1.3})
        assert got["changed"][0]["left_out"] == "pizza was first made"
        assert (await do(stumbled, "correct", how="undo"))[0] == 200
        assert " ".join(kept_words(rows(stumbled)[1]["best"])) == "pizza pizza was first made in naples"

    @pytest.mark.parametrize("ask", [{"from": 0.8, "until": 4.2}, {"from": 8, "until": 9}, {"from": 2, "until": 1}, {"from": 1}])
    async def test_what_cant_be_cut(self, stumbled, ask):
        """All of the line, none of it, or nonsense: nothing is changed."""
        before = json.dumps(stumbled.line_check.results)
        assert (await do(stumbled, "correct", how="cut", line=1, **ask))[0] == 409
        assert json.dumps(stumbled.line_check.results) == before


class TestGoodAfterAll:
    async def test_a_go_taken_for_unfinished(self, recorded):
        """It is used, and nothing is said against it any more. Taken back, it is as it was."""
        check = recorded.line_check
        rows(recorded)[1]["best"]["falseStart"] = True
        before = json.dumps(check.results)
        assert 1 in check.redo_lines()
        await recorded._on_good_take_message(None, {"line": 1})
        one = (await report(recorded))["lines"][0]
        assert 1 not in check.redo_lines() and one["marked_good"] and "check" not in one and not one["read_again"]
        await recorded._on_good_take_message(None, {"line": 1, "on": False})
        assert json.dumps(check.results) == before

    async def test_a_line_nothing_was_kept_of(self, recorded, monkeypatch):
        """Said in words nobody made out, such as another language: it is what was said after the line before it, and not the talk after that."""
        said_so = [*SAID[:13], *heard("ella mundo comma since me loans", 9.0), *heard("can you stop now", 12.0)]

        async def hear(_path):
            return [[h.word, h.start, h.end, h.conf] for h in said_so]
        monkeypatch.setattr(recorded.assist, "hear", hear)
        _status, got = await do(recorded, "correct", how="flag", lines=[3], again=False)
        three = got["changed"][0]
        assert three["at"] == pytest.approx(8.8, abs=0.01) and three["ends"] in (pytest.approx(11.1, abs=0.01), pytest.approx(13.0, abs=0.3))
        assert (await do(recorded, "correct", how="undo", undo=got["undo"]))[0] == 200 and 3 not in rows(recorded)

    async def test_a_flagged_line(self, recorded):
        """It was marked to read again, and will do."""
        await do(recorded, "correct", how="flag", lines=[1])
        await recorded._on_good_take_message(None, {"line": 1})
        assert 1 not in recorded.line_check.redo_lines()
        await recorded._on_good_take_message(None, {"line": 1, "on": False})
        assert 1 in recorded.line_check.redo_lines()
