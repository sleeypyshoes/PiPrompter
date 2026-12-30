"""Speech that no take would have had (rescue.py): lines told in the reader's own words, and the ends of sentences. Made-up lines and sound."""

import json
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from autocue import correct, rescue
from autocue.judge import Heard
from autocue.linecheck import LineCheck, kept_words
from autocue.server import render_script_with_word_indices

RATE = 16000
SCRIPT = "\n\n".join(["The kettle was filled before anyone woke up.",
                      "Nobody ever agrees on how long a pot of tea should be left to stand.",
                      "Grandma kept the biscuits in a tin on the highest shelf.",
                      "Every cup in the house had a chip in it.",
                      "The sugar bowl was only for visitors."])
STARTED = 1_700_000_000.0


def said(text, at, each=0.3):
    """Words one after the other from a moment on."""
    return [Heard(w, at + i * each, at + i * each + each - 0.05) for i, w in enumerate(text.split())]


class Read:
    """A run of 60 seconds: words in it make sound where they are, whether or not anything made them out."""

    def __init__(self, tmp_path, log=True):
        self.told = []

        async def tell(message):
            self.told.append(message)
        self.check = check = LineCheck(tmp_path, tell)
        check.write_in_thread = False
        check.wall, check.clock = lambda: STARTED, lambda: 0.0
        check.set_script(render_script_with_word_indices(SCRIPT)[2], SCRIPT)
        check.start_session()
        check.audio_dir.mkdir(parents=True)
        self.path = check.audio_dir / "run_01.wav"
        self.run = f"{self.path.parent.name}/{self.path.name}"
        self.log, self.sound = log, []

    def take(self, line, words, false_start=False, sure=False, **more):
        """A read of a line as it is logged live: a false start has no sound of its own."""
        check, begins, ends = self.check, words[0].start, words[-1].end
        take = check._record(check.sentences[line], words, begins, ends, false_start)
        if not false_start:
            check._keep_audio(take, b"\0\0" * int((ends - begins + 0.5) * RATE), RATE, 0.2)
            take.update(master=self.run, masterAt=begins - 0.2, online="done" if sure else "")
        take.update(more)
        self.sound += words
        return take

    def heard(self, words):
        """Heard, and on nobody's line."""
        self.sound += words

    def end(self, unheard=()):
        """Stopped, and the recording closed. `unheard`: said, but the prompter was stopped before it made it out."""
        check, sound = self.check, np.zeros(60 * RATE, dtype="<i2")
        for h in [*self.sound, *unheard]:
            sound[int(h.start * RATE):int(h.end * RATE)] = 8000
        with wave.open(str(self.path), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(RATE)
            f.writeframes(sound.tobytes())
        if self.log:
            words = sorted(self.sound, key=lambda h: h.start)
            entry = {"at": STARTED + words[0].start, "heard": [[h.word, h.start - words[0].start, h.end - words[0].start] for h in words]}
            (check.audio_dir / "run_log.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
        check.in_session = False
        check.master = SimpleNamespace(path=self.path, seconds=60.0, rate=RATE, began=0.0)
        check.end_master()
        return {x["sentence"]: x for x in check.lines()}


@pytest.fixture
def read(tmp_path):
    return Read(tmp_path)


class TestALineNeverFinished:
    def test_its_best_go_is_used(self, read):
        """Told in other words, no go at it was whole. The one with most of the line in it is a take, with its sound, and is asked for again."""
        read.take(0, said("the kettle was filled before anyone woke up", 1.0))
        read.take(1, said("nobody ever agrees on", 5.0), True)
        best = read.take(1, said("nobody really agrees how long you leave a pot of tea to stand there", 8.0), True)
        read.take(2, said("grandma kept the biscuits in a tin on the highest shelf", 14.0))
        line = read.end()[1]
        assert line["best"] is best and best["unfinished"] and not best["falseStart"]
        assert best["audio"] and best["master"] == read.run and best["masterAt"] == pytest.approx(7.8, abs=0.01)
        assert "nobody really agrees how long you leave a pot of tea to stand there" in " ".join(kept_words(best))
        assert "pot of tea" in read.check.subtitles().replace("\n", " ") and 1 in read.check.redo_lines()
        assert any(c["take"] is best or any(t is best for t, *_ in c["parts"]) for c in read.check._edit_cuts())

    def test_a_word_or_two_of_it_is_still_a_false_start(self, read):
        """That was somebody stopping, not a read."""
        read.take(0, said("the kettle was filled before anyone woke up", 1.0))
        read.take(1, said("nobody ever", 5.0), True)
        assert read.end()[1]["best"] is None

    def test_a_whole_read_is_used_over_it(self, read):
        """What went before a line read through stays out, as it did."""
        read.take(1, said("nobody ever agrees on how long a pot of", 1.0), True)
        whole = read.take(1, said("nobody ever agrees on how long a pot of tea should be left to stand", 6.0))
        line = read.end()[1]
        assert line["best"] is whole and line["takes"][0]["falseStart"] and not line["redo"]

    def test_a_later_whole_read_takes_its_place(self, read):
        """It is only there until something better is."""
        read.take(1, said("nobody really agrees how long you leave a pot of tea", 1.0), True)
        assert read.end()[1]["best"]["unfinished"]
        read.check.start_session()
        whole = read.take(1, said("nobody ever agrees on how long a pot of tea should be left to stand", 6.0))
        assert {x["sentence"]: x for x in read.check.lines()}[1]["best"] is whole and 1 not in read.check.redo_lines()

    def test_one_marked_no_good_is_left_out(self, read):
        """A person has said so."""
        read.take(1, said("nobody really agrees how long you leave a pot of tea", 1.0), True, rating="ng")
        assert read.end()[1]["best"] is None

    def test_the_end_of_the_run_is_kept_though_it_was_not_made_out(self, read):
        """Stopped just after the last words: the sound goes on past those the prompter had heard, up to where the talking ends."""
        last = read.take(4, said("so the sugar bowl was really only there", 10.0), True)
        read.end(unheard=[*said("for when people we hardly knew came round", 12.5), *said("shall we go again", 20.0)])
        assert last["duration"] == pytest.approx(4.85, abs=0.1)
        assert last["audioLength"] == pytest.approx(5.35, abs=0.1)

    def test_words_already_in_the_edit_are_not_said_twice(self, read):
        """The next line's take began in the middle of it."""
        read.take(1, said("nobody agrees how long a pot of tea", 5.0), True)
        after = read.take(2, said("of tea grandma kept the biscuits in a tin on the highest shelf", 6.8))
        best = read.end()[1]["best"]
        assert " ".join(kept_words(best)) == "nobody agrees how long a pot" and after["heard"].startswith("of tea")

    async def test_it_goes_for_its_accurate_words(self, read):
        """Like any other take. All of it is kept when they come, though it says something twice."""
        class Online:
            active, asked = True, None

            def submit(self, pcm, rate, terms, done):
                self.asked = (len(pcm) / 2 / rate, done)
                return True
        read.check.online = online = Online()
        best = read.take(1, said("nobody agrees on nobody agrees on how long a pot of tea", 5.0), True)
        read.end()
        assert best["online"] == "waiting" and online.asked[0] == pytest.approx(best["audioLength"], abs=0.01)
        await online.asked[1](("Nobody agrees on, nobody agrees on how long.", [("Nobody", 200, 450), ("agrees", 500, 750), ("on,", 800, 1000), ("nobody", 1100, 1300),
                                                                               ("agrees", 1400, 1600), ("on", 1700, 1800), ("how", 1900, 2000), ("long.", 2100, 2300)]))
        assert best["online"] == "done" and len(best["words"]) == 8 and best["words"][0][1] == pytest.approx(0, abs=2) and "cutGoes" not in best

    def test_with_no_sound_kept_the_cut_list_has_it(self, tmp_path):
        """There is only when it was said to go by."""
        read = Read(tmp_path)
        read.take(1, said("nobody really agrees how long you leave a pot of tea", 1.0), True)
        read.check.in_session = False
        read.check._save_from_loss()
        row = next(r for r in read.check.cutlist_rows() if str(r[1]).startswith("Nobody"))
        assert row[3] == 1 and row[6] == "NOT READ AS WRITTEN"


class TestALineToldAnotherWay:
    def test_what_was_said_in_its_place_is_its_take(self, read):
        """Hardly a word of the line, between the ones either side of it: long silences in it are cut short."""
        read.take(0, said("the kettle was filled before anyone woke up", 1.0))
        read.heard([*said("everybody i know argues about brewing", 5.0), *said("so i just count to two hundred", 14.0)])
        read.take(2, said("grandma kept the biscuits in a tin on the highest shelf", 18.0))
        best = read.end()[1]["best"]
        assert best["heard"] == "everybody i know argues about brewing so i just count to two hundred" and best["unfinished"]
        assert len(read.check._spans(best)) == 2 and 1 in read.check.redo_lines()

    def test_talk_with_no_line_missing_is_left_out(self, read):
        """Somebody off the camera, as far as anyone can tell."""
        read.take(0, said("the kettle was filled before anyone woke up", 1.0))
        read.heard(said("can you move that lamp a bit to the left please", 5.0))
        read.take(1, said("nobody ever agrees on how long a pot of tea should be left to stand", 10.0))
        assert len(read.end()) == 2 and len(read.check.results) == 2

    def test_talk_before_going_back_or_at_the_end_is_nobodys(self, read):
        """Lines are only missing between two that were read one after the other."""
        read.take(2, said("grandma kept the biscuits in a tin on the highest shelf", 1.0))
        read.heard(said("sorry can we go back to the top of it", 6.0))
        read.take(0, said("the kettle was filled before anyone woke up", 12.0))
        read.heard(said("lovely that is everything we need thank you", 18.0))
        assert sorted(read.end()) == [0, 2]

    def test_a_conversation_is_not_a_line(self, read):
        """However many lines are missing there."""
        read.take(0, said("the kettle was filled before anyone woke up", 1.0))
        read.heard(said("and then we talked about lunch " * 20, 5.0, 0.2))
        read.take(2, said("grandma kept the biscuits in a tin on the highest shelf", 40.0))
        assert 1 not in read.end()


class TestTheEndOfASentence:
    def pair(self, read, first, second, cut, gap=0.1):
        """Two lines read straight on, the second tidied."""
        a = read.take(0, said(first, 1.0), sure=True)
        b = read.take(1, said(second, a["words"][-1][2] / 1000 + 1.0 + gap), sure=True, cut=cut, cutByHand=list(cut), tidied=True)
        return a, b

    def test_it_stays_with_the_words_after_it(self, read):
        """Its last words are at the head of the next line's sound: cut from there, they were nowhere."""
        a, b = self.pair(read, "The kettle was filled before", "anyone woke up. Nobody ever agrees on tea.", [0, 1, 2])
        assert rescue.runs_on(a, b, b["cut"]) == [0, 1, 2]

    def test_also_after_a_full_stop_put_where_the_sound_ended(self, read):
        """The accurate words close a sentence that was cut short. What follows begins without a capital."""
        a, b = self.pair(read, "The kettle was filled.", "before breakfast. Nobody ever agrees on tea.", [0, 1])
        assert rescue.runs_on(a, b, b["cut"]) == [0, 1]

    @pytest.mark.parametrize("first,second,cut,gap", [
        ("The kettle was filled.", "Right, okay then. Nobody ever agrees.", [0, 1, 2], 0.1),         # a sentence of its own
        ("The kettle was filled before", "Nobody- nobody ever agrees on tea.", [0], 0.1),            # a word broken off
        ("The kettle was filled before", "nobody ever, Nobody ever agrees on tea.", [0, 1], 0.1),    # begun again
        ("The kettle was filled before", "anyone woke up. Nobody ever agrees.", [0, 1, 2], 5.0),     # long after
        ("The kettle was filled before", "anyone woke up. Nobody ever agrees.", [1], 0.1),           # not cut from its head
        ("The kettle was filled up.", "up. Nobody ever agrees on tea.", [0], 0.0)])                  # the word the cut went through
    def test_what_does_not_end_it_is_still_cut(self, read, first, second, cut, gap):
        a, b = self.pair(read, first, second, cut, gap)
        assert rescue.runs_on(a, b, b["cut"]) == []

    async def test_the_tidy_leaves_it_in(self, read):
        """Claude is asked about a line by itself, and cuts what isn't the line's."""
        a, b = self.pair(read, "The kettle was filled before", "anyone woke up. Um, nobody ever agrees on tea.", [])
        for take in (a, b):
            take.pop("tidied", None)

        class Director:
            detail = ""

            def set_script(self, _text):
                pass

            async def tidy(self, _line, words):
                return [0, 1, 2, 3] if words[0] == "anyone" else []
        read.check.director = Director()
        await read.check.tidy()
        assert b["cut"] == [3] and b["cutByHand"] == [3]


class TestARecordingAlreadyMade:
    def test_all_of_it_comes_back_and_can_be_undone(self, read):
        """Recorded before any of this: opened, corrected by the words heard, and put back as it was."""
        check = read.check
        a = read.take(0, said("The kettle was filled before", 1.0), sure=True)
        read.take(1, said("anyone woke up. nobody agrees how long a pot of tea", 2.6), True)
        read.heard(said("and she hid all the good ones", 8.0))
        read.take(3, said("every cup in the house had a chip in it", 12.0))
        check._save_from_loss = lambda: None
        read.end()
        assert [x["sentence"] for x in check.lines() if x["best"]] == [0, 3] and a["online"] == "done"
        words = {read.run: sorted(read.sound, key=lambda h: h.start)}
        change = correct.Correction(check, words)
        made = change.keep_lost()
        code = change.keep()
        assert sorted(made) == [1, 2] and rescue.all_of(check, words) == []
        assert [x["sentence"] for x in check.lines() if x["best"]] == [0, 1, 2, 3]
        correct.undo(check, code)
        assert [x["sentence"] for x in check.lines() if x["best"]] == [0, 3]


class TestTheWordsNotedLive:
    def test_they_are_moved_to_where_the_accurate_ones_are(self, read):
        """A busy machine misses some of the sound, and the words after it are timed too early."""
        true = said("grandma kept the biscuits in a tin on the highest shelf and every cup in the house had a chip", 10.0)
        early = [Heard(h.word, h.start - 0.4, h.end - 0.4) for h in true]
        rescue._in_time(early, true)
        assert [h.start for h in early] == pytest.approx([h.start for h in true])
