"""Freestyle: cutting what was said into lines, and those lines into a script (freestyle.py)."""
from __future__ import annotations

import numpy as np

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
