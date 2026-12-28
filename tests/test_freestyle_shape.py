"""Freestyle: cutting what was said into lines, and those lines into a script (freestyle.py)."""
from __future__ import annotations

import numpy as np
import pytest

from autocue import freestyle
from autocue.judge import split_sentences
from autocue.server import render_script_with_word_indices


def said(text: str, start: float = 0.0, gap: float = 0.3, word: float = 0.25) -> list[freestyle.Word]:
    """Words one after another, `gap` apart."""
    out, t = [], start
    for w in text.split():
        out.append((w, t, t + word))
        t += word + gap
    return out


class TestShape:
    """Where a line ends."""

    def test_a_sentence_ends_a_line(self):
        """AssemblyAI's punctuation cuts the lines."""
        lines = freestyle.shape(said("Today we build a prompter. It is quite simple really."))
        assert [len(line["words"]) for line in lines] == [5, 5]

    def test_a_pause_ends_a_line(self):
        """The Pi's rough words have no punctuation: a pause cuts instead."""
        words = said("so this is the first bit") + said("and this is the second bit", start=6.0)
        lines = freestyle.shape(words)
        assert len(lines) == 2 and lines[1]["start"] == 6.0

    def test_a_long_run_is_cut(self):
        """No line runs past MOST words, so the script never splits it again."""
        lines = freestyle.shape(said(" ".join(["word"] * 70)))
        assert max(len(line["words"]) for line in lines) <= freestyle.MOST

    def test_a_mark_ends_the_line_it_falls_in_and_marks_it(self):
        """X pressed: the attempt before it went wrong."""
        words = said("this is going badly wrong") + said("this is going well now.", start=4.0)
        lines = freestyle.shape(words, marks=[3.0])
        assert lines[0]["marked"] and not lines[1]["marked"]
        assert [w[0] for w in lines[0]["words"]] == ["this", "is", "going", "badly", "wrong"]

    def test_a_mark_after_everything_marks_the_last_line(self):
        lines = freestyle.shape(said("that was rubbish entirely"), marks=[30.0])
        assert lines[-1]["marked"]

    def test_a_word_or_two_joins_the_next_line(self):
        """"Right." on its own is not a line."""
        lines = freestyle.shape(said("Right.") + said("Let us get started then.", start=0.8))
        assert len(lines) == 1 and lines[0]["words"][0][0] == "Right."

    def test_nothing_said_is_no_lines(self):
        assert freestyle.shape([]) == []


class TestAnAccurateTranscript:
    """With full stops to go by, a sentence is one line."""

    def test_a_pause_in_the_middle_of_a_sentence_does_not_end_it(self):
        """Somebody stopped to think."""
        words = said("You can go from filming to editing via an") + said("AI assistant. It is all in there.", start=6.5)
        assert [freestyle.line_text(x["words"]) for x in freestyle.shape(words)] == \
            ["You can go from filming to editing via an AI assistant.", "It is all in there."]

    def test_a_full_stop_that_was_only_a_pause(self):
        """The service puts one where somebody stopped, though no sentence ends so."""
        words = said("I am a big fan of.") + said("Croissants and big pizzas. They are good.", start=5.0)
        lines = freestyle.shape(words)
        assert [freestyle.line_text(x["words"]) for x in lines] == ["I am a big fan of Croissants and big pizzas.", "They are good."]
        assert lines[0]["words"][5][0] == "of"

    def test_a_sentence_given_up_on_ends_and_says_so(self):
        """After a long silence it wasn't gone on with. No full stop is made up for it."""
        lines = freestyle.shape(said("And then we went to the") + said("Let me say that again now.", start=20.0))
        assert len(lines) == 2 and freestyle.body_of(lines).startswith("And then we went to the\u2026\n")

    def test_a_sentence_of_thirty_five_words_stays_whole(self):
        """The prompter's own words are cut at thirty, having nothing better to go by."""
        assert len(freestyle.shape(said(" ".join(["word"] * 35) + " end."))) == 1

    def test_two_short_ones_in_a_line(self):
        """A short sentence goes with the next as before, and reads as one."""
        lines = freestyle.shape(said("Right then. The whole thing is here."))
        assert freestyle.body_of(lines) == "Right then, the whole thing is here."

    def test_still_one_sentence_a_line_to_the_parser(self):
        """Also with one that was given up on."""
        lines = freestyle.shape(said("Right. The first one is here. And then we went to the") + said("Next one, then. Done now, all of it.", start=20.0))
        script = freestyle.script_of(lines, "Freestyle")
        spoken = [s for s in split_sentences(render_script_with_word_indices(script)[2], False) if not s.header]
        assert len(spoken) == len(lines)


class TestSigningOff:
    """`signed_off`: where somebody says that they have finished."""

    TALK = ["We made a prompter for the studio.".split(), "It follows your voice as you read.".split(), "And it works on a tablet as well.".split()]

    @pytest.mark.parametrize("end", ["I'm done now.", "Okay, I\u2019m finished.", "That's it.", "Right, that's a wrap, thank you.", "Stop recording now, please.", "OK, I think I'm done."])
    def test_it_is_found(self, end):
        """And everything after it goes with it."""
        assert freestyle.signed_off([*self.TALK, end.split(), "Shall I check it for you?".split()]) == 3

    @pytest.mark.parametrize("line", ["I'm done with the paint.", "That's it for the red one, now the blue.", "We're finished in the kitchen.", "Stop recording your voice on a phone."])
    def test_talk_of_something_else(self, line):
        assert freestyle.signed_off([*self.TALK, line.split()]) is None

    def test_not_in_the_middle(self):
        """More was said after it than could be somebody clearing up."""
        assert freestyle.signed_off([self.TALK[0], "I'm done now.".split(), *(self.TALK * 4)]) is None

    def test_it_is_a_line_of_its_own(self):
        """Short as it is, it isn't put with the line beside it, or that would go too."""
        lines = freestyle.shape(said("We made it all here in the studio. I'm done. So shall I check that for you?"))
        assert [len(x["words"]) for x in lines] == [8, 2, 7]


class TestScript:
    """The lines as a script, one sentence each."""

    def test_each_line_ends_a_sentence_and_nothing_inside_does(self):
        assert freestyle.line_text(said("so it went. then hello")) == "So it went then hello."
        assert freestyle.line_text(said("ask mr. smith")) == "Ask mr. smith."     # not an ending to the parser

    def test_markdown_is_kept_as_text(self):
        """A # or * said (or typed by the service) must not become a heading or bold."""
        assert freestyle.line_text(said("# hash and *stars*")).startswith("\\#")
        assert "\\*stars\\*" in freestyle.line_text(said("# hash and *stars*"))

    def test_the_script_parses_to_one_sentence_a_line(self):
        """The takes are matched to sentences by order: they must agree."""
        lines = freestyle.shape(
            said("Hello and welcome. Today, we fit the Pi") + said("then the screen? yes the screen!", start=8)
            + said("1. first thing to say", start=14) + said("- and a dash to start", start=20)
            + said("prices are 3.5 pounds each", start=26))
        script = freestyle.script_of(lines, "Freestyle 21 Dec")
        sentences = split_sentences(render_script_with_word_indices(script)[2], False)
        spoken = [s for s in sentences if not s.header]
        assert len(spoken) == len(lines)
        assert freestyle.sentences_for(lines, sentences) == [s.index for s in spoken]


class TestSound:
    def test_to_16k_from_48k(self):
        """A second at 48 kHz is a second at 16 kHz, 16-bit."""
        pcm = freestyle.to_16k(48000, np.zeros(48000, dtype=np.float32))
        assert len(pcm) == 16000 * 2

    def test_to_16k_from_44k1(self):
        pcm = freestyle.to_16k(44100, np.zeros(44100, dtype=np.float32))
        assert abs(len(pcm) - 32000) <= 4


class TestCaptions:
    def test_phrases_cut_at_pauses_and_only_lately(self):
        words = said("an old bit", start=0) + said("hello there", start=50) + said("and again", start=55)
        phrases = freestyle.captions(words, now=57.0)
        assert [p["text"] for p in phrases] == ["hello there", "and again"]
        assert phrases[0]["at"] == 50.0
