"""
Reads that ended badly on 27 December 2026: an outro that stood still on a line of Spanish, and a last line whose last word was
heard as two. other_language.py finds such words, place.py takes anything said for them, follow.py goes on after a pause.
"""

import pytest

from autocue.follow import Follower, visits
from autocue.judge import Heard
from autocue.other_language import other_words
from autocue.place import PlaceFinder, norm
from autocue.script_diff import insert_before_line
from autocue.script_parser import parse_script, render_markdown, strip_camera_marks

OUTRO = ("If you enjoyed the walk this fine morning, come along. And as always, keep walking, keep looking around, "
         "and remember that el camino nunca termina para nadie,")
WORDS = """if you enjoyed the walk this fine morning come along and as always keep walking looking around remember that el camino the a
sync is new film with sony i am in house was full we all to train on this dataset data set they used thanks for watching see next time"""
VOCABULARY = frozenset(WORDS.split())


def knows(word):
    return word in VOCABULARY


def parsed(text):
    return parse_script(text, render_markdown(text))


def others(text, knows=knows):
    p = parsed(text)
    return [p.raw_tokens[n].text for n in sorted(other_words(p, knows))]


class TestSpotting:
    def test_a_phrase_the_recogniser_does_not_have(self):
        """Found in the middle of an English line, with the word of it that English has too."""
        assert others(OUTRO) == ["el", "camino", "nunca", "termina", "para", "nadie,"]

    def test_without_a_recogniser(self):
        """Accents and the commonest words are enough for some."""
        assert others("Remember that el camino nunca terminará para nadie.", None) == ["el", "camino", "nunca", "terminará", "para"]
        assert others("Und wir sind nicht allein, my friend.", None)[:4] == ["Und", "wir", "sind", "nicht"]

    @pytest.mark.parametrize("text", [
        "The Zeiss is new.", "The new Smallrig gimbal is in the house.", "I am in a café with Ibrahimović.", "Sony FX3 12 50 is new.", "", "On on on."])
    def test_names_in_english_are_left(self, text):
        """One or two words together that it doesn't have are no other language, nor are numbers."""
        assert others(text) == []

    def test_marked(self):
        """What is marked is taken as it is said, up to the end of the paragraph or to English."""
        assert others("Now [language: Spanish] the house [language: English] is new.\n\nWe film.") == ["the", "house"]
        assert others("[Language:Welsh] the house is new.\n\nWe film.") == ["the", "house", "is", "new."]

    def test_marked_as_english(self):
        """A wrong guess can be put right."""
        assert others("[language: English] el camino nunca termina para nadie") == []


class TestTheMark:
    def test_is_shown_and_never_read(self):
        """A label with no words in it, as a camera's is."""
        text = 'One [language: Spanish] two. [camera: Wide] Three. [language: "><b>]'
        page = render_markdown(text)
        assert 'class="language-mark" data-language="Spanish"' in page and 'data-camera="Wide"' in page and "<b>" not in page
        p = parse_script(text, page)
        assert [t.text for t in p.raw_tokens] == ["One", "two.", "Three."] and p.camera_marks == [(2, "Wide")]
        assert strip_camera_marks("One [language: Spanish] two") == "One  two"

    def test_goes_with_its_line(self):
        """A line put in before it doesn't come between them."""
        assert insert_before_line("One two.\n\n[language: Spanish] Tres cuatro.", "Tres cuatro.", "New.") == \
            "One two.\n\nNew.\n\n[language: Spanish] Tres cuatro."


class Reader:
    """Says words to a follower, with a clock of their own."""

    def __init__(self, text, at=0):
        self.t = 100.0
        self.follower = Follower(parsed(text), at=at, clock=lambda: self.t, knows=knows)

    def say(self, text, each=0.35):
        heard = []
        for word in text.split():
            heard.append(Heard(word, self.t, self.t + each - 0.05))
            self.t += each
            self.follower.hear(heard, False)
            self.follower.quiet()
        self.follower.hear(heard, True)

    def wait(self, seconds, line=None):
        for _ in range(round(seconds * 10)):
            self.t += 0.1
            self.follower.quiet(line)

    @property
    def ended(self):
        return self.follower.place.raw >= self.follower.last_raw

    def read(self):
        lines = {s.index: s.text for s in self.follower.sentences}
        return [v.line for v in visits(self.follower.words(), lines) if v.read]


class TestReadingIt:
    def test_as_it_was_heard_that_night(self):
        """The words the recogniser made of the Spanish take the reader to the end, and the line is read."""
        r = Reader(OUTRO)
        r.say("if you enjoyed the walk this fine morning come along")
        r.say("and as always keep walking keep looking around and remember the chemist nuke a term in a part are nadia")
        r.wait(2)
        assert r.ended and r.read() == [0, 1]

    def test_hardly_anything_made_out(self):
        """Two long words for the six: it goes on once they took about as long, and there is a pause."""
        r = Reader(OUTRO)
        r.say("and as always keep walking keep looking around and remember that")
        r.say("chemist nadia", each=1.0)
        assert not r.ended
        r.wait(1.5)
        assert r.ended and r.read() == [1]

    def test_goes_on_in_english(self):
        """After it the next line is followed as ever, whether or not there was a pause."""
        for pause in (0.0, 2.0):
            r = Reader(OUTRO[:-1] + ". Thanks for watching, see you next time.")
            r.say("and remember that el chemist nuke nadia")
            r.wait(pause)
            r.say("thanks for watching see you")
            assert r.follower.sentences[2].first_raw + 5 == r.follower.place.raw

    def test_talk_never_ends_the_read(self):
        """Anything matches there, so nothing goes there from somewhere else in the script."""
        r = Reader(OUTRO)
        r.say("so " + "this is the thing that we all film in the house and that was new to see " * 4)
        r.wait(6)
        assert not r.ended and r.read() == []

    def test_a_whole_line(self):
        """A line with no English in it is passed too, and logged."""
        r = Reader("We film the house. [language: Spanish] La casa es muy grande hoy.\n\nThanks for watching.")
        r.say("we film the house")
        r.say("lack as a is my grand hoy")
        r.wait(2)
        r.say("thanks for watching")
        assert r.ended and r.read() == [0, 1, 2]


class TestTheLastWord:
    TEXT = "We film the house. They used all of this to train on the new dataset."

    @pytest.mark.parametrize("said", ["dataset", "data set"])
    def test_written_as_one_heard_as_two(self, said):
        """It is the same word."""
        r = Reader(self.TEXT)
        r.say("we film the house")
        r.say("they used all of this to train on the new " + said)
        assert r.ended

    def test_written_as_two_heard_as_one(self):
        """And the other way round."""
        script = [norm(w) for w in ["we", "all", "used", "the", "data", "set", "today"]]
        finder = PlaceFinder(script, [0])
        assert finder.feed(["we", "all", "used", "the", "dataset"]) == (5, True)

    def test_two_words_that_are_both_in_the_script(self):
        """They aren't put together because the one word is in it somewhere else."""
        script = [norm(w) for w in ["the", "data", "set", "is", "one", "dataset"]]
        assert PlaceFinder(script, [0]).feed(["the", "data", "set"]) == (2, True)

    def test_missed(self):
        """Most of the line heard, and then quiet: the read is over. Not before."""
        r = Reader(self.TEXT)
        r.say("we film the house")
        r.say("they used all of this to train on")
        assert not r.ended
        r.wait(0.9)
        assert not r.ended
        r.wait(1)
        assert r.ended and r.read() == [0, 1]

    def test_a_pause_for_breath_is_not_the_end(self):
        """Half the last line, and a long pause: the prompter waits."""
        r = Reader(self.TEXT)
        r.say("we film the house")
        r.say("they used all")
        r.wait(8)
        assert not r.ended

    def test_badly_heard_but_as_long(self):
        """Spoken for as long as the line takes, whatever was made of it, and then a few seconds of quiet."""
        r = Reader(self.TEXT)
        r.say("we film the house")
        r.say("they used old office two terrain honour view as set")
        r.wait(2)
        assert not r.ended
        r.wait(2)
        assert r.ended

    def test_a_line_read_again(self):
        """In a run of retakes it is the end of that line that counts."""
        r = Reader("They used all of this to train on the new dataset. Thanks for watching.")
        r.say("they used all of this to train on")
        r.wait(2)
        assert r.follower.place.raw < 10
        r.wait(1, line=0)
        assert r.follower.place.raw >= 10
