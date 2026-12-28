"""The accurate words of a recording used wherever there are any, and kept when a take is corrected (bestwords.py). Made-up lines and sound."""

import json

import pytest

from autocue import bestwords, correct
from autocue.bestwords import Sure, lay_over, spoken
from autocue.judge import Heard
from autocue.subtitles import without_fillers
from tests.test_assist import SCRIPT, do, heard
from tests.test_correct import SAID, recorded, report, rows  # noqa: F401 - the fixture
from tests.test_recorder import server as server  # noqa: F401 - the fixture


def text(words):
    return " ".join(h.word for h in words)


def sure(words, start):
    return [Sure(h.word, h.start, h.end) for h in heard(words, start)]


class TestLayOver:
    """`lay_over`: one list of words from the prompter's own and the accurate ones."""

    def test_the_accurate_ones_where_there_are_any(self):
        """And the prompter's own before and after."""
        rough = heard("so pizzas worse made it naples then more", 0.0)
        out = lay_over(rough, [(0.3, 1.8, sure("Pizza was made in Naples.", 0.3))])
        assert text(out) == "so Pizza was made in Naples. then more"

    def test_a_word_the_edge_went_through_is_the_prompters(self):
        """Half of it was sent to be made out: what came back of that half is not a word."""
        rough = [Heard("biscuits", 0.0, 0.6), Heard("and", 0.7, 0.9), Heard("tomatoes", 1.0, 1.8)]
        out = lay_over(rough, [(0.3, 1.4, [Sure("kits", 0.3, 0.6), Sure("and", 0.7, 0.9), Sure("Tom", 1.0, 1.4)])])
        assert text(out) == "biscuits and tomatoes"

    def test_two_takes_that_both_have_a_bit(self):
        """No word of it comes twice."""
        out = lay_over([], [(0.0, 2.0, sure("one two three four", 0.4)), (1.0, 3.0, sure("four five", 1.3))])
        assert text(out) == "one two three four five"

    def test_a_word_lasts_as_long_as_either_says(self):
        """So that no cut made by it loses sound; but never into the word beside it."""
        rough = [Heard("tomatoes", 0.9, 1.6), Heard("and", 1.6, 1.9)]
        out = lay_over(rough, [(0.0, 3.0, [Sure("Tomatoes", 1.0, 1.4), Sure("and", 1.5, 1.8)])])
        assert [(h.start, h.end) for h in out] == [(0.9, 1.5), (1.5, 1.9)]

    def test_nothing_accurate_changes_nothing(self):
        rough = heard("as it was")
        assert lay_over(rough, []) == rough


class TestSpoken:
    """`spoken`: words written as they are read, said as the script's are."""

    @pytest.mark.parametrize(("said", "script", "as_words"), [
        ("Up 24% today.", "up twenty four percent today", "Up twenty four percent today."),
        ("In 2027,", "in two thousand and twenty seven", "In two thousand and twenty seven"),
        ("a well-known shop", "a well known shop", "a well known shop"),
        ("a well-known shop", "a wellknown shop", "a well-known shop"),
        ("the self-made man", "nothing of the kind", "the self-made man")])
    def test_the_way_the_script_has_it(self, said, script, as_words):
        """A word the script doesn't know in pieces stays whole."""
        assert text(spoken(heard(said), set(script.split()))) == as_words

    def test_the_times_are_shared_out(self):
        """The pieces of a number are said one after another within it."""
        out = spoken([Heard("24%", 1.0, 1.9)], set())
        assert [(round(h.start, 2), round(h.end, 2)) for h in out] == [(1.0, 1.3), (1.3, 1.6), (1.6, 1.9)]


ACCURATE = "Hawaiian pizza was invented in Canada."


@pytest.fixture
def told_online(recorded):  # noqa: F811
    """Line 2's take has its accurate transcript, whose own hearing had the whole of it wrong."""
    take = rows(recorded)[2]["best"]
    zero = take["masterAt"] + take["audioLead"]
    words = [h for h in [*heard("Hawaiian", 4.0), *heard(ACCURATE, 5.0)]]
    take.update(online="done", heard=text(words), words=[[h.word, round((h.start - zero) * 1000), round((h.end - zero) * 1000)] for h in words])
    recorded.line_check._save()
    return recorded


@pytest.fixture
def misheard(monkeypatch):
    """The prompter's own words of line 2, badly made out."""
    wrong = heard("how why in pizzas worse invent", 5.0)
    for h, w in zip(wrong, SAID[7:13], strict=True):
        monkeypatch.setattr(w, "word", h.word)


class TestTheCheck:
    async def test_it_goes_by_the_accurate_words(self, misheard, told_online):
        """What the prompter's own hearing made of the line is no matter."""
        two = (await report(told_online))["lines"][1]
        assert two["heard"] == ACCURATE and two["compared"]["exact"]

    async def test_without_them_it_is_as_before(self, misheard, recorded):  # noqa: F811
        two = (await report(recorded))["lines"][1]
        assert "compared" not in two or not two["compared"]["exact"]

    async def test_what_was_kept_of_the_prompters_own_is_not_changed(self, told_online):
        """heard.json is as it was made: only what is read from it is laid over."""
        await report(told_online)
        kept = json.loads((told_online.line_check.audio_dir / "heard.json").read_text(encoding="utf-8"))
        assert [w[0] for x in kept.values() for w in x["words"]] == [h.word for h in SAID]


class TestACorrectedTake:
    async def test_it_has_its_accurate_words(self, misheard, told_online):
        """Moved by its words, its times are those of the sound it now has."""
        status, got = await do(told_online, "correct", how="fit", lines=[2])
        assert status == 200 and got["changed"][0]["heard"] == ACCURATE
        best = rows(told_online)[2]["best"]
        zero = best["masterAt"] + best["audioLead"]
        assert best["online"] == "done" and zero + best["words"][0][1] / 1000 == pytest.approx(5.0, abs=0.01)

    async def test_one_with_other_words_in_it_too_is_not_called_accurate(self, told_online):
        """Line 3 was never sent: only the prompter's own words are there."""
        await do(told_online, "correct", how="times", line=3, start=8.7, end=11.5)
        assert rows(told_online)[3]["best"]["online"] == ""

    async def test_one_corrected_before_this_is_put_right_when_it_is_opened(self, misheard, told_online):
        """And its place in the sound isn't touched."""
        await do(told_online, "correct", how="fit", lines=[2])
        check = told_online.line_check
        best = rows(told_online)[2]["best"]
        good, where = [list(w) for w in best["words"]], (best["masterAt"], best["audioLength"])
        best.update(online="", heard="how why in", words=[["how", 0, 300], ["why", 300, 600], ["in", 600, 900]])
        check._save()
        check.settle()
        assert check.adopt(check.stamp)
        best = rows(told_online)[2]["best"]
        assert [w[0] for w in best["words"]] == [w[0] for w in good] and best["online"] == "done"
        assert (best["masterAt"], best["audioLength"]) == where

    async def test_words_cut_from_it_stay_cut(self, misheard, told_online):
        """A cut goes by the words it was made in: those stay."""
        await do(told_online, "correct", how="fit", lines=[2])
        best = rows(told_online)[2]["best"]
        best.update(online="", cut=[0], cutByHand=[0])
        before = json.dumps(best)
        assert bestwords.mend(told_online.line_check) == 0 and json.dumps(best) == before

    async def test_undo_takes_it_all_back(self, told_online):
        before = json.dumps(told_online.line_check.results)
        await do(told_online, "correct", how="fit", lines=[2])
        await do(told_online, "correct", how="undo")
        assert json.dumps(told_online.line_check.results) == before


class TestEarlierGoes:
    def test_the_words_of_a_dropped_go_are_kept(self, recorded):  # noqa: F811
        """The take starts at its last go; the first is still known, where it was said."""
        check = recorded.line_check
        take = rows(recorded)[2]["best"]
        take.update(online="done", words=[["Hawaiian", 100, 400], ["Hawaiian", 1100, 1400], ["pizza", 1400, 1700]])
        zero = take["masterAt"] + take["audioLead"]
        check._keep_last_go(take, 1)
        words = bestwords.stretches(check)[take["master"]][0][2]
        assert [h.word for h in words] == ["Hawaiian", "Hawaiian", "pizza"]
        assert [round(h.start - zero, 2) for h in words] == [0.1, 1.1, 1.4]


class TestAFreestyle:
    async def test_it_is_not_set_beside_a_script_nor_called_said_twice(self, recorded):  # noqa: F811
        """People say a thing twice when they talk, and there was nothing to get wrong."""
        for take in recorded.line_check.results:
            take["freestyle"] = True
        lines = (await report(recorded))["lines"]
        assert all(x["freestyle"] and not {"check", "compared", "said_twice", "cut_wrong"} & set(x) for x in lines[:2])
        assert not {1, 2} & {x["line"] for x in (await do(recorded, "correct", how="fit"))[1]["changed"]}
        assert (await do(recorded, "correct", how="repeats"))[1]["changed"] == []


class TestLeavingALineOut:
    async def test_out_and_back(self, recorded):  # noqa: F811
        """The takes and the sound stay; the edit has it no more until it is put back."""
        check = recorded.line_check
        status, got = await do(recorded, "correct", how="leave_out", lines=[2])
        assert status == 200 and got["changed"] == [{"line": 2, "out_of_the_edit": True}] and got["undo"]
        assert rows(recorded)[2]["out"] and all(p["name"].split()[1] != "2" for p in check.edit_pieces())
        two = (await report(recorded))["lines"][1]
        assert two["left_out"] and "check" not in two and "cut_wrong" not in two
        assert (await do(recorded, "correct", how="leave_out", lines=[2]))[0] == 409
        status, got = await do(recorded, "correct", how="put_back", lines=[2])
        assert status == 200 and got["changed"][0]["line"] == 2 and not rows(recorded)[2]["out"]

    async def test_undo(self, recorded):  # noqa: F811
        """Also of a line nobody read."""
        check = recorded.line_check
        before = json.dumps(check.results), list(check.passed)
        await do(recorded, "correct", how="leave_out", lines=[1, 2])
        await do(recorded, "correct", how="undo")
        assert (json.dumps(check.results), list(check.passed)) == before

    async def test_fitting_everything_leaves_it_out(self, recorded):  # noqa: F811
        """Correcting the rest doesn't bring it back."""
        await do(recorded, "correct", how="leave_out", lines=[2])
        _status, got = await do(recorded, "correct", how="fit")
        assert 2 not in [x["line"] for x in got["changed"]] and rows(recorded)[2]["out"]

    async def test_cutting_all_of_a_line_says_how_to(self, recorded):  # noqa: F811
        """A cut can't take the whole of it."""
        await do(recorded, "correct", how="fit")
        status, got = await do(recorded, "correct", how="cut", line=2, **{"from": 4.8, "until": 7.1})
        assert status == 409 and "leave_out" in got["error"]


def test_a_number_written_in_figures_is_the_lines_own(recorded):  # noqa: F811
    """The script says "five billion", the accurate words "5 billion": the line was read, whole."""
    assert "five billion" in SCRIPT
    check = recorded.line_check
    words = {check.masters[0]["file"]: heard("The world eats 5 billion a year.", 9.0)}
    go = correct.last_whole(correct.goes(check, words), 3)
    assert go is not None and text(go.words) == "The world eats 5 billion a year."


class TestSubtitlesWithoutUms:
    """Nobody wants to read an um."""

    def test_they_are_left_out(self):
        """Whatever stands beside them, and nothing else goes."""
        assert without_fillers("Um, I like, uh, pizza. Erm...") == "I like, pizza."

    def test_a_word_that_only_begins_like_one_stays(self):
        """An umbrella is no um."""
        assert without_fillers("Her umbrella, ahead") == "Her umbrella, ahead"

    def test_nothing_but_an_um(self):
        """There is no subtitle to show."""
        assert without_fillers(" um uh ") == ""
