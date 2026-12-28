"""The take log, the words heard, and the (now dormant) judge and Director."""

import asyncio
import csv
import json
from types import SimpleNamespace

import pytest

from autocue import director as director_module
from autocue.director import Director, delete_key, key_saved, load_key, save_key
from autocue.judge import (NOTE, PASS, PICKUP, Heard, align, decide, measure, same_word,
                           split_sentences)
from autocue.linecheck import (LineCheck, earlier_goes, key_terms, needs_retake, public,
                               said_keys, said_on)
from autocue.listener import Listener
from autocue.server import render_script_with_word_indices

SCRIPT = """# Intro

Welcome back to the channel. Today we are looking at the new camera from Sony, \
and whether it is worth the upgrade. The price is £4.99 a month, which is a bargain.
"""


def sentences(script: str = SCRIPT, critical_numbers: bool = True):
    return split_sentences(render_script_with_word_indices(script)[2], critical_numbers)


def heard(text: str, start: float = 0.0, each: float = 0.3, gap: float = 0.0) -> list[Heard]:
    """Words spoken one after another; '/' adds a one-second pause."""
    out, t = [], start
    for word in text.split():
        if word == "/":
            t += 1.0
            continue
        out.append(Heard(word, t, t + each))
        t += each + gap
    return out


class TestSentences:
    def test_split_on_punctuation_and_headings(self):
        found = sentences()
        assert [s.text for s in found] == [
            "Intro",
            "Welcome back to the channel.",
            "Today we are looking at the new camera from Sony, and whether it is worth the upgrade.",
            "The price is £4.99 a month, which is a bargain.",
        ]
        assert [s.header for s in found] == [True, False, False, False]
        assert found[1].first_raw == found[0].last_raw + 1

    def test_abbreviations_and_quotes(self):
        found = sentences('Dr. Smith said "go!" Then we left.')
        assert [s.text for s in found] == ['Dr. Smith said "go!"', "Then we left."]

    def test_numbers_are_critical_only_when_asked(self):
        price = sentences()[3]
        slot = next(s for s in price.slots if s.text == "£4.99")
        assert slot.critical and ["four", "pounds", "ninety", "nine"] in slot.alternatives
        assert not any(s.critical for s in sentences(critical_numbers=False)[3].slots)

    def test_long_run_without_full_stop_is_cut(self):
        assert len(sentences(" ".join(["word"] * 130))) == 3


class TestAlign:
    def test_same_word(self):
        assert same_word("price", "prices") and same_word("four", "for")
        assert not same_word("fourteen", "forty") and not same_word("is", "in")
        assert not same_word("can", "cant") and same_word("dont", "dont")

    def test_ignores_neighbouring_sentences(self):
        pairs, cost = align("the price is low".split(),
                            "to the channel the price is low thanks for".split())
        assert cost == 0 and [j for _, j in pairs] == [3, 4, 5, 6]

    def test_last_attempt_wins(self):
        pairs, cost = align("we tested it".split(), "we tested it um we tested it".split())
        assert cost == 0 and [j for _, j in pairs] == [4, 5, 6]


class TestMeasure:
    def test_clean_read(self):
        m = measure(sentences()[1], heard("welcome back to the channel"))
        assert m.word_accuracy == 1.0 and not m.missed and not m.extra and m.fillers == 0
        assert decide(m).verdict == PASS

    def test_filler_is_a_note(self):
        m = measure(sentences()[1], heard("um welcome back to the channel"))
        assert m.word_accuracy == 1.0 and m.fillers == 1
        assert decide(m).verdict == NOTE

    def test_recogniser_slips_land_in_the_grey_zone(self):
        m = measure(sentences()[2], heard(
            "today we are looking at a new camera from sunny and um "
            "whether it is worth an upgrade"))
        assert m.missed == ["the→a", "sony→sunny", "the→an"] and m.extra == [] and m.fillers == 1
        d = decide(m)
        assert 0.8 < m.word_accuracy < 0.9 and d.grey and d.verdict == NOTE
        assert decide(m, "strict").verdict == PICKUP

    def test_ad_lib_before_the_line_is_noticed(self):
        m = measure(sentences()[1], heard("recording / actually welcome back to the channel"))
        d = decide(m)
        assert m.extra == ["actually"] and m.word_accuracy == 1.0
        assert d.grey and d.verdict == NOTE and "actually" in d.reason
        assert decide(m, "strict").verdict == PICKUP

    def test_previous_sentence_is_not_an_ad_lib(self):
        m = measure(sentences()[1], heard("see you next time / welcome back to the channel"))
        assert m.extra == [] and decide(m).verdict == PASS

    def test_price_read_naturally_matches(self):
        m = measure(sentences()[3], heard(
            "the price is four pounds ninety nine a month which is a bargain"))
        assert m.word_accuracy == 1.0 and not m.critical_mismatch

    def test_wrong_number_is_a_pickup(self):
        m = measure(sentences()[3], heard(
            "the price is five pounds ninety nine a month which is a bargain"))
        assert m.critical_missed == ["£4.99"]
        d = decide(m, "loose")
        assert d.verdict == PICKUP and d.grey

    def test_skipped_half_is_a_pickup(self):
        m = measure(sentences()[2], heard("today we are looking at the upgrade"))
        d = decide(m)
        # Grey, so that with the Director on Claude looks before a pickup is called
        assert m.word_accuracy < 0.7 and d.verdict == PICKUP and d.grey
        assert "didn't hear" in decide(measure(sentences()[1], heard("welcome to channel"))).reason

    def test_a_real_read_with_a_dash_and_dropped_endings(self):
        """From a real take: a clean read the small recogniser half lost."""
        script = ("Don't worry if you've found these confusing before - by the end of "
                  "this video, you'll have a solid understanding.")
        line = split_sentences(render_script_with_word_indices(script)[2])[0]
        m = measure(line, heard("don't worry if he found these been using before but this "
                                "video you have a solid understanding"))
        missed = [x.split("→")[0] for x in m.missed]
        assert "minus" not in missed            # nobody says the dash
        assert "youll" not in missed            # "you'll" heard as "you"
        assert "before" not in missed           # it was there: line it up, don't swap it
        assert m.words == 19 and m.matched == 13

    def test_a_dash_that_is_said_still_counts(self):
        line = split_sentences(render_script_with_word_indices("Five - three is two.")[2])[0]
        assert measure(line, heard("five minus three is two")).word_accuracy == 1.0
        assert measure(line, heard("five three is two")).word_accuracy == 1.0

    def test_dropped_endings_are_the_same_word(self):
        for a, b in (("youll", "you"), ("were", "we"), ("topics", "topic"), ("theyve", "they")):
            assert same_word(a, b) and same_word(b, a)
        for a, b in (("i", "is"), ("a", "as"), ("can", "cant"), ("he", "her")):
            assert not same_word(a, b)

    def test_nothing_heard(self):
        m = measure(sentences()[1], [])
        assert m.word_accuracy == 0 and decide(m).verdict == PICKUP

    def test_pause_and_pace(self):
        m = measure(sentences()[1], heard("welcome back / to the channel"))
        assert 950 <= m.max_pause_ms <= 1050 and m.wpm > 0

    def test_restart_makes_a_clean_read_grey(self):
        m = measure(sentences()[1], heard("welcome back welcome back to the channel"), restarts=1)
        d = decide(m)
        assert m.word_accuracy == 1.0 and d.grey and "restarted once" in d.reason


class FakeRecognizer:
    """Finishes an utterance every third chunk."""

    def __init__(self):
        self.chunks = 0

    def AcceptWaveform(self, audio):
        self.chunks += 1
        return self.chunks % 3 == 0

    def Result(self):
        t = self.chunks * 0.1
        return json.dumps({"result": [
            {"word": "hello", "start": t - 0.3, "end": t - 0.1, "conf": 0.9},
            {"word": "[unk]", "start": t - 0.1, "end": t, "conf": 0.2}]})

    def PartialResult(self):
        return json.dumps({"partial": "hel [unk]"})


class TestListener:
    def test_words_are_timed_on_the_callers_clock(self):
        listener = Listener(FakeRecognizer)
        chunk = b"\0" * 3200          # 100 ms
        for n in range(1, 8):
            listener.feed(chunk, 100.0 + n * 0.1)
        listener.stop()
        words = listener.words()
        assert [w.word for w in words] == ["hello", "hello", "hel"]
        assert words[0].start == pytest.approx(100.0, abs=0.01)
        assert words[1].start == pytest.approx(100.3, abs=0.01)
        assert [w.word for w in listener.words(since=100.2, until=100.5)] == ["hello"]
        # The word in progress is timed from when it first appeared
        assert words[2].conf == -1 and words[2].end == pytest.approx(100.7 - 0.4, abs=0.01)


class FakeMessages:
    def __init__(self, answer=None, error=None, delay=0.0):
        self.answer, self.error, self.delay = answer, error, delay
        self.requests = []

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason="end_turn", content=[
            SimpleNamespace(type="text", text=json.dumps(self.answer))])


def make_director(tmp_path, **kwargs) -> tuple[Director, FakeMessages]:
    messages = FakeMessages(**kwargs)
    d = Director(key_file=tmp_path / "key", client=SimpleNamespace(messages=messages), timeout=0.2)
    d.configure(True)
    d.set_script("The script.")
    return d, messages


class TestDirector:
    def test_key_is_stored_privately_and_checked(self, tmp_path):
        path = tmp_path / "key"
        assert not key_saved(path)
        with pytest.raises(ValueError):
            save_key("hello", path)
        save_key("  sk-ant-" + "x" * 30 + "\n", path)
        assert key_saved(path) and load_key(path) == "sk-ant-" + "x" * 30
        delete_key(path)
        delete_key(path)
        assert load_key(path) is None

    def test_status(self, tmp_path):
        d = Director(key_file=tmp_path / "key")
        assert d.status == "off"
        d.configure(True)
        assert d.status == "no key"
        save_key("sk-ant-" + "x" * 30, tmp_path / "key")
        assert d.status == "ready"

    @pytest.mark.asyncio
    async def test_answer_and_request_shape(self, tmp_path):
        d, messages = make_director(tmp_path, answer={
            "verdict": "PASS", "meaning_preserved": True, "reason": "Recogniser misheard Sony"})
        answer = await d.judge("From Sony.", "from sunny", {"wordAccuracy": 0.5}, "normal", "NOTE")
        assert answer == {"verdict": "PASS", "meaning_preserved": True,
                          "reason": "Recogniser misheard Sony"}
        request = messages.requests[0]
        assert request["model"] == "claude-haiku-5-5"
        assert request["system"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
        assert "The script." in request["system"][-1]["text"]
        assert request["output_config"]["format"]["type"] == "json_schema"
        sent = json.loads(request["messages"][0]["content"])
        assert sent["sentence_as_scripted"] == "From Sony." and sent["transcript_heard"] == "from sunny"
        assert d.status == "ready"

    @pytest.mark.asyncio
    async def test_each_model_is_told_not_to_think_in_the_way_it_accepts(self, tmp_path):
        """Sonnet 5.5 answers 400 to the setting Haiku 5.5 takes."""
        d, messages = make_director(tmp_path, answer={
            "verdict": "PASS", "meaning_preserved": True, "reason": ""})
        await d.judge("A.", "a", {}, "normal", "NOTE")
        d.configure(True, "claude-sonnet-5-5")
        await d.judge("A.", "a", {}, "normal", "NOTE")
        assert [r["model"] for r in messages.requests] == ["claude-haiku-5-5", "claude-sonnet-5-5"]
        assert messages.requests[0]["thinking"] == {"type": "disabled"}
        assert messages.requests[1]["thinking"] == {"type": "between_tools"}

    @pytest.mark.asyncio
    async def test_stray_markup_is_trimmed_from_the_reason(self, tmp_path):
        """Seen from the real API: reasons ending in "}" or "](#)"."""
        for raw, clean in (("Usable.}", "Usable."), ("Price was right.](#)", "Price was right."),
                           ("Said it twice (clean restart)", "Said it twice (clean restart)")):
            d, _ = make_director(tmp_path, answer={
                "verdict": "NOTE", "meaning_preserved": True, "reason": raw})
            answer = await d.judge("A.", "a", {}, "normal", "NOTE")
            assert answer is not None and answer["reason"] == clean

    def test_warm_up_does_nothing_without_a_key_or_when_off(self, tmp_path):
        """No key or switched off: the package isn't loaded."""
        import threading
        before = threading.active_count()
        d = Director(key_file=tmp_path / "key")
        d.warm_up()
        d.configure(True)
        d.warm_up()
        assert threading.active_count() == before

    @pytest.mark.asyncio
    async def test_slow_or_failing_falls_back(self, tmp_path):
        d, _ = make_director(tmp_path, answer={}, delay=2)
        assert await d.judge("A.", "a", {}, "normal", "NOTE") is None
        assert d.status == "offline" and d.fallbacks == 1
        d, _ = make_director(tmp_path, error=ValueError("boom"))
        assert await d.judge("A.", "a", {}, "normal", "NOTE") is None
        assert d.status == "error" and "boom" in d.detail
        d, _ = make_director(tmp_path, answer={"verdict": "MAYBE"})
        assert await d.judge("A.", "a", {}, "normal", "NOTE") is None

    @pytest.mark.asyncio
    async def test_off_means_no_call(self, tmp_path):
        d, messages = make_director(tmp_path, answer={})
        d.configure(False)
        assert await d.judge("A.", "a", {}, "normal", "NOTE") is None
        assert not messages.requests


class Rig:
    """A LineCheck on a hand-wound clock with a scripted set of heard words."""

    def __init__(self, tmp_path, **settings):
        self.now = 1000.0
        self.sent: list[dict] = []
        self.heard: list[Heard] = []

        async def notify(message):
            self.sent.append(message)

        self.check = LineCheck(tmp_path, notify, Director(key_file=tmp_path / "key"),
                               clock=lambda: self.now, wall=lambda: 1_800_000_000.0 + self.now)
        self.check.configure({"enabled": True, **settings})
        parsed = render_script_with_word_indices(SCRIPT)[2]
        self.check.set_script(parsed, SCRIPT)
        self.check.start_session()
        self.sentences = self.check.sentences

    def words(self, since, until):
        return [h for h in self.heard if h.start >= since and (until is None or h.start <= until)]

    def say(self, text: str, each: float = 0.3) -> None:
        self.heard += heard(text, self.now, each)
        self.now += each * len([w for w in text.split() if w != "/"])

    async def read(self, index: int, text: str) -> None:
        """Say a sentence while the prompter follows it word by word."""
        sentence = self.sentences[index]
        self.check.on_position(sentence.first_raw)
        self.say(text)
        self.check.on_position(sentence.last_raw + 1)   # the next word to read

    def edit(self, script: str) -> bool:
        """The script is changed while takes are already logged."""
        moved = self.check.set_script(render_script_with_word_indices(script)[2], script)
        self.sentences = self.check.sentences
        return moved

    async def settle(self) -> None:
        self.now += 1.0
        await self.check.tick(self.words if self.check.enabled else None)

    @property
    def lines(self) -> list[dict]:
        """The takes the screens were told about, as they stand now."""
        live = {r["id"]: r for r in self.check.results}
        return [live.get(m["line"]["id"], m["line"]) for m in self.sent if m["type"] == "line_verdict"]

    def cutlist(self) -> list[list[str]]:
        return list(csv.reader(self.check.cutlist.open(encoding="utf-8-sig")))


LINE_1 = "welcome back to the channel"
LINE_2 = "today we are looking at the new camera from sony and whether it is worth the upgrade"


class TestTakeLog:
    async def test_takes_log_as_sentences_finish(self, tmp_path):
        """Each sentence is logged once, when the position passes its last word."""
        rig = Rig(tmp_path)
        rig.check.on_position(rig.sentences[1].first_raw)
        rig.say("welcome back to the")
        rig.check.on_position(rig.sentences[1].last_raw)
        await rig.settle()
        assert rig.lines == []                      # one word still to go
        rig.say("channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.read(2, LINE_2)
        await rig.settle()
        assert [(x["sentence"], x["take"]) for x in rig.lines] == [(1, 1), (2, 1)]
        rig.check.on_position(rig.sentences[2].last_raw + 1)   # still there
        await rig.settle()
        assert len(rig.lines) == 2                  # logged once only
        assert rig.lines[0]["heard"] == LINE_1 and rig.lines[1]["heard"] == LINE_2
        logged = [json.loads(x) for x in rig.check.file.read_text(encoding="utf-8").splitlines()]
        assert [x["sentence"] for x in logged] == [1, 2]
        assert logged[0]["timecode"].count(":") == 3

    async def test_nothing_judges_a_take(self, tmp_path):
        """A mangled read, a wrong price: logged like any other. The reader decides."""
        rig = Rig(tmp_path)
        await rig.read(3, "the price is nine pounds a month um which is a bargain")
        await rig.settle()
        take = rig.lines[0]
        assert "verdict" not in take and "reason" not in take and "metrics" not in take
        assert take["rating"] == "" and take["falseStart"] is False
        assert all(m["action"] == "log" for m in rig.sent if m["type"] == "line_verdict")
        assert rig.check.lines()[0]["best"]["id"] == take["id"]
        assert rig.cutlist()[1][3:] == ["1", take["startTimecode"], take["timecode"], "not rated",
                                        "the price is nine pounds a month um which is a bargain", "25", ""]

    async def test_without_listening_takes_have_times_only(self, tmp_path):
        """Automatic takes don't depend on the second recogniser."""
        rig = Rig(tmp_path, enabled=False)
        await rig.read(1, LINE_1)
        await rig.settle()
        rig.check.on_position(rig.sentences[1].first_raw, is_jump=True)   # read it again
        rig.now += 3
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert [(x["sentence"], x["take"], x["heard"]) for x in rig.lines] == [(1, 1, ""), (1, 2, "")]
        assert rig.lines[1]["startTimecode"] < rig.lines[1]["timecode"]
        rows = rig.cutlist()
        assert rows[0] == ["Line", "Script", "Takes", "Use take", "Start TC", "End TC",
                           "Rating", "Said", "FPS", "Keep"]
        assert rows[1][2:4] == ["2", "2"] and rows[1][6] == "not rated"

    async def test_nothing_is_logged_outside_a_session(self, tmp_path):
        rig = Rig(tmp_path)
        await rig.check.end_session(rig.words)
        await rig.read(1, LINE_1)
        await rig.settle()
        assert rig.lines == [] and not rig.check.file.exists()

    async def test_a_restart_from_the_top_is_a_false_start_and_a_fresh_take(self, tmp_path):
        """Stumble, start the line again: the stumble is take 1 (a false start), the reread take 2."""
        rig = Rig(tmp_path)
        first = rig.sentences[1]
        rig.check.on_position(first.first_raw)
        rig.say("welcome back to the")
        rig.check.on_position(first.first_raw + 4)
        rig.say("welcome back")                     # the tracker needs a couple of words
        rig.check.on_position(first.first_raw + 2, is_jump=True)
        rig.say("to the channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        stumble, fresh = rig.lines
        assert (stumble["take"], stumble["falseStart"], stumble["heard"]) == (1, True, "welcome back to the")
        assert (fresh["take"], fresh["falseStart"], fresh["heard"]) == (2, False, LINE_1)
        assert stumble["timecode"] <= fresh["startTimecode"] < fresh["timecode"]
        assert rig.check.lines()[0]["best"]["take"] == 2
        assert rig.cutlist()[1][2:5] == ["2", "2", fresh["startTimecode"]]

    def test_goes_at_a_line_are_found_in_what_was_heard(self):
        """From a real read (2026-12-03): the line was begun three times."""
        line = sentences("We're tracking developing stories on artificial intelligence breakthroughs, "
                         "a major environmental milestone in our region.")[0]
        before = heard("we're tracking developing story's on are a i "
                       "we're tracking developing stories on a breaks")
        assert earlier_goes(line, before) == [0, 8]
        assert earlier_goes(line, heard("right so here we go")) == []
        assert earlier_goes(sentences("Good evening.")[0], heard("good evening good")) == [0]
        assert earlier_goes(sentences("Hello.")[0], heard("hello hello")) == []      # too short to tell

    def test_an_ending_runs_to_the_longest_pause(self):
        words = heard("my good friends / today we")
        assert said_on(words, 0.0) == 3
        assert said_on(heard("today we are"), -0.6) == 0            # the pause came first: the next line
        assert said_on(heard("my good friends today we"), 0.0) == 0     # no pause to go by
        assert said_on([], 0.0) == 0

    async def test_a_line_begun_again_without_the_tracker_noticing(self, tmp_path):
        """
        The reader stumbles and starts the line afresh, twice. The tracker
        just waits (no jump back), but the words heard show the opening
        again: each earlier go is a false start, the take is the last go.
        """
        rig = Rig(tmp_path)
        await rig.read(1, LINE_1)
        rig.check.on_position(rig.sentences[2].first_raw)
        rig.say("today we are looking at the new")
        rig.now += 0.8
        rig.say("today we are looking at the new camera from")
        rig.now += 0.8
        start = rig.now
        rig.say(LINE_2)
        rig.check.on_position(rig.sentences[2].last_raw + 1)
        await rig.settle()
        welcome, one, two, take = rig.check.results
        assert welcome["heard"] == LINE_1
        assert (one["falseStart"], one["take"], one["heard"]) == (True, 1, "today we are looking at the new")
        assert (two["falseStart"], two["take"]) == (True, 2)
        assert two["heard"] == "today we are looking at the new camera from"
        assert (take["falseStart"], take["take"], take["heard"]) == (False, 3, LINE_2)
        assert take["duration"] == pytest.approx(rig.now - 1.0 - start, abs=0.05)
        line = rig.check.lines()[1]
        assert line["best"] is take and len(line["takes"]) == 3
        assert rig.cutlist()[2][2:4] == ["3", "3"]

    async def test_words_before_a_line_that_are_not_the_line_stay_with_it(self, tmp_path):
        """An ad-lib on the way in is not a false start."""
        rig = Rig(tmp_path)
        rig.check.on_position(rig.sentences[2].first_raw)
        rig.say("right so today is the day")
        rig.now += 0.5
        rig.say(LINE_2)
        rig.check.on_position(rig.sentences[2].last_raw + 1)
        await rig.settle()
        (take,) = rig.check.results
        assert not take["falseStart"] and take["heard"] == "right so today is the day " + LINE_2

    async def test_an_ending_said_differently_stays_with_its_line(self, tmp_path):
        """Words after the last script word, before the pause, are the end of that line."""
        rig = Rig(tmp_path)
        rig.check.on_position(rig.sentences[1].first_raw)
        rig.say("welcome back to the channel my good friends")
        rig.now += 0.7
        rig.say("today we")
        rig.check.on_position(rig.sentences[2].first_raw + 2)       # the tracker moves on only now
        rig.say("are looking at the new camera from sony and whether it is worth the upgrade")
        rig.check.on_position(rig.sentences[2].last_raw + 1)
        await rig.settle()
        first, second = rig.check.results
        assert first["heard"] == "welcome back to the channel my good friends"
        assert second["heard"] == LINE_2

    async def test_a_pause_then_a_lead_in_belongs_to_the_next_line(self, tmp_path):
        rig = Rig(tmp_path)
        rig.check.on_position(rig.sentences[1].first_raw)
        rig.say(LINE_1)
        rig.now += 0.9
        rig.say("right so")
        rig.now += 0.2
        rig.say("today we")
        rig.check.on_position(rig.sentences[2].first_raw + 2)
        rig.say("are looking at the new camera from sony and whether it is worth the upgrade")
        rig.check.on_position(rig.sentences[2].last_raw + 1)
        await rig.settle()
        first, second = rig.check.results
        assert first["heard"] == LINE_1 and second["heard"] == "right so " + LINE_2

    async def test_a_false_start_alone_is_not_a_usable_take(self, tmp_path):
        """Stumbled, restarted, then moved away: the line still needs reading."""
        rig = Rig(tmp_path, enabled=False)
        first = rig.sentences[1]
        rig.check.on_position(first.first_raw)
        rig.now += 1.5
        rig.check.on_position(first.first_raw + 4)
        rig.now += 0.6
        rig.check.on_position(first.first_raw + 1, is_jump=True)
        rig.check.on_manual_jump()
        await rig.settle()
        assert [(x["take"], x["falseStart"], x["heard"]) for x in rig.lines] == [(1, True, "")]
        assert rig.check.lines()[0]["best"] is None
        assert rig.cutlist()[1][2:7] == ["1", "", "", "", "NO GOOD TAKE"]
        # The reader can still say it was fine after all
        await rig.check.rate("good", rig.lines[0]["id"])
        assert rig.check.lines()[0]["best"]["take"] == 1

    async def test_going_back_a_few_words_mid_line_is_the_same_take(self, tmp_path):
        """Repeating a phrase in the middle of a line isn't a new take."""
        rig = Rig(tmp_path)
        second = rig.sentences[2]
        rig.check.on_position(second.first_raw)
        rig.say("today we are looking at the new camera")
        rig.check.on_position(second.first_raw + 8)
        rig.say("the new camera")
        rig.check.on_position(second.first_raw + 8, is_jump=False)
        rig.check.on_position(second.first_raw + 6, is_jump=True)
        rig.say("from sony and whether it is worth the upgrade")
        rig.check.on_position(second.last_raw + 1)
        await rig.settle()
        assert [(x["take"], x["falseStart"], x["restarts"]) for x in rig.lines] == [(1, False, 1)]

    async def test_a_slip_on_the_first_words_is_not_a_false_start(self, tmp_path):
        """Nothing much was read before going back: no take is spent on it."""
        rig = Rig(tmp_path)
        first = rig.sentences[1]
        rig.check.on_position(first.first_raw)
        rig.say("welcome")
        rig.check.on_position(first.first_raw + 1)
        rig.check.on_position(first.first_raw, is_jump=True)
        rig.say(LINE_1)
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert [(x["take"], x["falseStart"]) for x in rig.lines] == [(1, False)]

    async def test_going_back_reads_the_line_again(self, tmp_path):
        """A line read twice: two takes, and the later one is used unless the reader says otherwise."""
        rig = Rig(tmp_path)
        await rig.read(1, "welcome to channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        rig.check.on_position(rig.sentences[1].first_raw, is_jump=True)
        rig.say(LINE_1)
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert [(x["sentence"], x["take"], x["heard"]) for x in rig.lines] == [
            (1, 1, "welcome to channel"), (1, 2, LINE_1)]
        line = rig.check.lines()[0]
        assert len(line["takes"]) == 2 and line["best"]["take"] == 2
        rows = rig.cutlist()
        assert rows[1][:4] == ["1", "Welcome back to the channel.", "2", "2"]
        assert rows[1][4] == line["best"]["startTimecode"] and rows[1][7] == LINE_1

    async def test_a_read_abandoned_part_way_is_not_a_take(self, tmp_path):
        """Start line 2, go back for line 1, then read on: line 2 is still take 1."""
        rig = Rig(tmp_path)
        await rig.read(1, "welcome to channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        rig.say("today we are")
        rig.check.on_position(rig.sentences[2].first_raw + 3)
        rig.check.on_manual_jump()                                   # back for the pickup
        for _ in range(3):                                           # updates while it settles
            rig.check.on_position(rig.sentences[1].first_raw)
        rig.now += 2
        await rig.read(1, LINE_1)
        await rig.read(2, LINE_2)
        await rig.settle()
        assert [(x["sentence"], x["take"]) for x in rig.lines] == [(1, 1), (1, 2), (2, 1)]

    async def test_the_reader_decides_which_take_is_good(self, tmp_path):
        """Ratings pick the take: good wins, no good is ruled out, the same again clears."""
        rig = Rig(tmp_path)
        for _ in range(2):
            rig.check.on_manual_jump()
            rig.now += 2
            await rig.read(1, LINE_1)
            rig.check.on_position(rig.sentences[2].first_raw)
            await rig.settle()
        one, two = rig.lines
        assert rig.check.lines()[0]["best"]["take"] == 2
        await rig.check.rate("ng", two["id"])
        assert rig.check.lines()[0]["best"]["take"] == 1
        assert rig.sent[-1] == {"type": "line_rated", "line": public(two)}
        assert "words" not in rig.sent[-1]["line"] and two["words"]     # times stay off the screens
        await rig.check.rate("ng", one["id"])
        assert rig.check.lines()[0]["best"] is None
        assert rig.cutlist()[1][2:7] == ["2", "", "", "", "NO GOOD TAKE"]
        await rig.check.rate("ng", two["id"])                   # the same again clears it
        assert two["rating"] == "" and rig.check.lines()[0]["best"]["take"] == 2
        await rig.check.rate("ng", two["id"])
        await rig.check.rate("good", one["id"])
        assert rig.check.lines()[0]["best"]["take"] == 1
        assert rig.cutlist()[1][3] == "1" and rig.cutlist()[1][6] == "GOOD"
        assert await rig.check.rate("superb", one["id"]) is None
        logged = [json.loads(x) for x in rig.check.file.read_text(encoding="utf-8").splitlines()]
        assert [x["rating"] for x in logged] == ["good", "ng"]

    async def test_reading_a_line_again_replaces_a_take_marked_good(self, tmp_path):
        """Good picks among the takes there at the time; a retake after that wins."""
        rig = Rig(tmp_path)

        async def take():
            rig.check.on_manual_jump()
            rig.now += 2
            await rig.read(1, LINE_1)
            rig.check.on_position(rig.sentences[2].first_raw)
            await rig.settle()
        await take()
        await take()
        one, two = rig.check.results
        await rig.check.rate("good", one["id"])
        assert one["ratedAt"] > two["at"] and rig.check.lines()[0]["best"] is one
        await take()
        three = rig.check.results[2]
        assert rig.check.lines()[0]["best"] is three
        await rig.check.rate("ng", three["id"])                 # ruled out: back to the one chosen
        assert rig.check.lines()[0]["best"] is one
        await rig.check.rate("good", one["id"])                 # cleared
        assert one["ratedAt"] == 0.0 and rig.check.lines()[0]["best"] is two

    async def test_a_rating_given_straight_after_the_line_waits_for_it(self, tmp_path):
        """G pressed the moment the line ends, before it is logged, still lands on it."""
        rig = Rig(tmp_path)
        await rig.read(1, LINE_1)
        rig.check.on_position(rig.sentences[2].first_raw)
        assert await rig.check.rate("good") is None             # not logged yet
        await rig.settle()
        assert rig.lines[0]["rating"] == "good"
        await rig.check.rate("ng")                              # now it is: the line just read
        assert rig.lines[0]["rating"] == "ng"

    async def test_manual_jump_abandons_the_sentence(self, tmp_path):
        rig = Rig(tmp_path)
        rig.check.on_position(rig.sentences[1].first_raw)
        rig.say("welcome")
        rig.check.on_manual_jump()
        rig.check.on_position(rig.sentences[3].first_raw)
        await rig.settle()
        assert rig.lines == []
        rig.now += 2
        await rig.read(3, "the price is four ninety nine a month which is a bargain")
        await rig.settle()
        assert [x["sentence"] for x in rig.lines] == [3]

    async def test_sentence_nobody_saw_begin_is_still_logged(self, tmp_path):
        """The tracker can catch up a whole sentence in one step."""
        rig = Rig(tmp_path)
        rig.check.on_position(0)
        rig.say(LINE_1)
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert [(x["sentence"], x["heard"]) for x in rig.lines] == [(1, LINE_1)]

    async def test_starting_part_way_does_not_log_the_line_before(self, tmp_path):
        """The prompter was put at line 2 and nothing of line 1 was heard: no take of line 1."""
        rig = Rig(tmp_path)
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert rig.lines == []

    async def test_an_ad_lib_is_kept_with_the_take(self, tmp_path):
        """Words said on the way into a line are in what was said; the in-point is the line itself."""
        rig = Rig(tmp_path)
        rig.say("right so here we go")
        await rig.read(1, LINE_1)
        rig.say("lovely")
        await rig.read(2, LINE_2)
        await rig.settle()
        one, two = rig.lines
        assert one["heard"] == "right so here we go " + LINE_1
        assert two["heard"] == "lovely " + LINE_2            # each word belongs to one take
        plain = Rig(tmp_path / "plain")
        await plain.read(1, LINE_1)
        await plain.settle()
        assert one["startTimecode"] > plain.lines[0]["startTimecode"]   # after the ad-lib

    async def test_state_never_holds_the_key(self, tmp_path):
        rig = Rig(tmp_path)
        save_key("sk-ant-" + "s" * 40, tmp_path / "key")
        state = rig.check.state()
        assert state["keySaved"] is True and state["enabled"] is True
        assert "sk-ant-" not in json.dumps(state)
        assert "director" not in state and "strictness" not in state


class FakeRequest:
    def __init__(self, body=None, method="POST"):
        self.body, self.method = body, method

    async def json(self):
        if self.body is None:
            raise ValueError("no body")
        return self.body


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server whose config file and key file live in a scratch folder."""
    from autocue.server import WebServer
    monkeypatch.chdir(tmp_path)
    srv = WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"))
    srv.line_check.director.key_file = tmp_path / "key"
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)
    srv.broadcast = broadcast
    srv.sent = sent
    return srv


def body(response) -> dict:
    return json.loads(response.body)


class TestTakesFollowEdits:
    """Reading and rewriting go back and forth: takes stay with their line."""

    async def two_lines(self, tmp_path) -> Rig:
        rig = Rig(tmp_path)
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.read(2, LINE_2)
        await rig.settle()
        return rig

    async def test_a_line_added_above_moves_the_takes_down(self, tmp_path):
        rig = await self.two_lines(tmp_path)
        assert rig.edit(SCRIPT.replace("Welcome back", "Hello there. Welcome back")) is True
        first, second = rig.check.results
        assert rig.sentences[first["sentence"]].text.startswith("Welcome back")
        assert rig.sentences[second["sentence"]].text.startswith("Today we are")
        assert second["firstWord"] == rig.sentences[second["sentence"]].first_raw
        assert second["lastWord"] == rig.sentences[second["sentence"]].last_raw
        assert [row[1][:7] for row in rig.cutlist()[1:]] == ["Welcome", "Today w"]

    async def test_a_rewritten_line_keeps_its_takes(self, tmp_path):
        """The line shows as the script has it now; the take keeps what was read."""
        rig = await self.two_lines(tmp_path)
        rig.edit(SCRIPT.replace("Today we are looking at the new camera from Sony, and whether it is "
                                "worth the upgrade.", "Sony has a new camera. So is it any good?"))
        second = rig.check.results[1]
        assert second["sentence"] == 2 and not second["retired"]
        assert second["text"].startswith("Today we are looking")
        line = rig.check.lines()[1]
        assert line["text"] == "Sony has a new camera." and line["takes"] == [second]
        assert second["heard"] == LINE_2
        # Read the new wording: that is take 2 of the same line
        await rig.read(2, "sony has a new camera")
        await rig.settle()
        assert [(r["sentence"], r["take"]) for r in rig.check.results] == [(1, 1), (2, 1), (2, 2)]

    def test_wording_is_compared_without_case_or_punctuation(self):
        assert said_keys("Hello — it's £4.99, OK?") == ["hello", "its", "499", "ok"]
        take = {"text": "Welcome back to the channel.", "heard": "Hi, welcome back!"}
        assert needs_retake("welcome back, to the channel", take) is False     # as it was read
        assert needs_retake("Hi. Welcome back.", take) is False                # as it was said
        assert needs_retake("Welcome back to my channel.", take) is True
        assert needs_retake("Welcome back to my channel.", None) is False      # never read

    async def test_a_reworded_line_wants_a_retake_until_it_is_read_again(self, tmp_path):
        rig = await self.two_lines(tmp_path)
        assert [line["retake"] for line in rig.check.lines()] == [False, False]
        rig.edit(SCRIPT.replace("Welcome back to the channel.", "Welcome back to my channel."))
        assert [line["retake"] for line in rig.check.lines()] == [True, False]
        rows = rig.cutlist()[1:]
        assert rows[0][6] == "RETAKE: SCRIPT CHANGED" and rows[0][3] == "1" and rows[1][6] == "not rated"
        # The pickup: read as it now stands
        rig.check.on_manual_jump()
        rig.now += 2
        await rig.read(1, "welcome back to my channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        line = rig.check.lines()[0]
        assert line["retake"] is False and line["best"]["take"] == 2
        assert rig.cutlist()[1][6] == "not rated"

    async def test_a_line_changed_to_what_was_said_needs_no_retake(self, tmp_path):
        rig = Rig(tmp_path)
        await rig.read(1, "hello and welcome back to the channel")
        await rig.settle()
        rig.edit(SCRIPT.replace("Welcome back to the channel.", "Hello, and welcome back to the channel."))
        assert rig.check.lines()[0]["retake"] is False

    async def test_an_edit_while_a_line_is_being_read_keeps_the_read(self, tmp_path):
        """Someone tidies a later line while the reader is mid-sentence."""
        rig = Rig(tmp_path)
        await rig.read(1, LINE_1)
        await rig.settle()
        rig.check.on_position(rig.sentences[2].first_raw)
        rig.say("today we are looking at the new camera")
        rig.check.on_position(rig.sentences[2].first_raw + 8)
        rig.edit(SCRIPT.replace("Welcome back", "Hello there. Welcome back").replace("a bargain", "a steal"))
        rig.say("from sony and whether it is worth the upgrade")
        rig.check.on_position(rig.sentences[3].last_raw + 1)
        await rig.settle()
        assert [(r["sentence"], r["take"]) for r in rig.check.results] == [(2, 1), (3, 1)]
        # One take of the line, with all of its words and none of the line before
        assert rig.check.results[1]["heard"] == LINE_2

    async def test_an_edit_elsewhere_changes_nothing(self, tmp_path):
        rig = await self.two_lines(tmp_path)
        before = json.dumps(rig.check.results)
        rig.edit(SCRIPT.replace("a bargain", "a real bargain"))
        assert json.dumps(rig.check.results) == before

    async def test_takes_of_a_deleted_line_are_kept_apart(self, tmp_path):
        rig = await self.two_lines(tmp_path)
        rig.edit(SCRIPT.replace("Welcome back to the channel. ", ""))
        first, second = rig.check.results
        assert first["retired"] is True and first["sentence"] < 0
        assert second["sentence"] == 1 and second["retired"] is False
        rows = rig.cutlist()[1:]
        assert [row[6] for row in rows] == ["not rated", "REMOVED FROM SCRIPT"]
        assert rows[1][1] == "Welcome back to the channel."
        assert "welcome" not in rig.check.subtitles().lower()
        # A later edit leaves it where it is
        rig.edit(SCRIPT.replace("Welcome back to the channel. ", "").replace("bargain", "steal"))
        assert rig.check.results[0]["sentence"] == first["sentence"]

    async def test_two_lines_joined_share_their_takes(self, tmp_path):
        rig = await self.two_lines(tmp_path)
        rig.edit(SCRIPT.replace("channel. Today", "channel, and today"))
        assert [(r["sentence"], r["take"]) for r in rig.check.results] == [(1, 1), (1, 2)]

    async def test_another_script_leaves_the_takes_as_they_were_read(self, tmp_path):
        rig = await self.two_lines(tmp_path)
        before = json.dumps(rig.check.results)
        saved = rig.cutlist()
        assert rig.edit("# Baking\n\nFirst weigh the flour. Then add the yeast and the salt.\n") is True
        assert rig.check.stale and rig.check.state()["stale"] is True
        assert json.dumps(rig.check.results) == before and rig.cutlist() == saved
        assert rig.check.lines()[0]["text"] == "Welcome back to the channel."
        rig.check.start_session()
        assert rig.check.stale is False

    @pytest.mark.asyncio
    async def test_stopping_and_starting_carries_on_the_recording(self, tmp_path):
        """The takes stay, and so do the files; a fresh recording is asked for by name."""
        rig = Rig(tmp_path)
        await rig.read(1, LINE_1)
        await rig.settle()
        file = rig.check.file
        await rig.check.end_session(None)
        rig.now += 30
        rig.check.start_session()
        assert rig.check.in_session and len(rig.check.results) == 1 and rig.check.file == file
        await rig.read(1, LINE_1)
        await rig.settle()
        assert [r["take"] for r in rig.check.results] == [1, 2]
        rig.now += 30
        rig.check.start_session(fresh=True)
        assert rig.check.results == [] and rig.check.file != file

    async def test_the_screens_hear_when_takes_move(self, server):
        await server._handle_line_check_save(FakeRequest({"enabled": True}))
        server.script_text = SCRIPT
        await server._render_and_broadcast_script()
        check = server.line_check
        await server._on_start_prompting_message(None, {})
        check.on_position(check.sentences[1].first_raw)
        check.on_position(check.sentences[1].last_raw + 1)
        await check.tick(None, flush=True)
        server.sent.clear()
        server.script_text = SCRIPT.replace("Welcome back", "Hello there. Welcome back")
        await server._render_and_broadcast_script()
        kinds = [m["type"] for m in server.sent]
        assert kinds.index("script_updated") < kinds.index("line_check_state")
        assert server.sent[-1]["results"][0]["sentence"] == 2


class TestServerRoutes:
    def test_routes_registered(self, server):
        paths = {(r.method, r.resource.canonical) for r in server.app.router.routes()}
        assert {("GET", "/line-check"), ("POST", "/line-check"),
                ("POST", "/line-check/key"), ("DELETE", "/line-check/key")} <= paths

    @pytest.mark.asyncio
    async def test_off_by_default(self, server):
        state = body(await server._handle_line_check(FakeRequest()))
        assert state["enabled"] is False and state["keySaved"] is False
        assert "director" not in state and "strictness" not in state

    @pytest.mark.asyncio
    async def test_settings_are_saved_and_applied(self, server, tmp_path):
        """Only the switch is a setting now; the judging options are gone."""
        from autocue.config import load_config
        response = await server._handle_line_check_save(FakeRequest(
            {"enabled": True, "strictness": "strict", "director": True, "junk": 1}))
        state = body(response)
        assert state["enabled"] is True and "strictness" not in state
        saved = load_config()["line_check"]
        assert saved["enabled"] is True and "junk" not in saved
        assert "line_check" in server.apply_requested
        told = [m for m in server.sent if m["type"] == "line_check_state"][-1]
        assert "results" not in told
        assert (await server._handle_line_check_save(FakeRequest())).status == 400

    @pytest.mark.asyncio
    async def test_a_saved_key_can_be_removed_and_never_comes_out(self, server, tmp_path):
        """Nothing uses the Claude key now, but one saved earlier can still be removed."""
        secret = "sk-ant-" + "k" * 40
        good = await server._handle_line_check_key(FakeRequest({"key": secret}))
        assert body(good)["keySaved"] is True
        everything = good.body.decode() + json.dumps(server.sent)
        assert secret not in everything
        gone = await server._handle_line_check_key(FakeRequest(method="DELETE"))
        assert body(gone)["keySaved"] is False and not (tmp_path / "key").exists()

    @pytest.mark.asyncio
    async def test_positions_and_jumps_reach_the_line_check(self, server):
        await server._handle_line_check_save(FakeRequest({"enabled": True}))
        server.script_text = SCRIPT
        await server._render_and_broadcast_script()
        check = server.line_check
        assert len(check.sentences) == 4
        await server._on_start_prompting_message(None, {})
        assert check.in_session and check.cutlist.name.startswith("cutlist_")
        told = next(m for m in reversed(server.sent) if m["type"] == "line_check_state")
        assert told["results"] == []
        await server.send_position(check.sentences[1].first_raw, 0, 0, 100.0, False)
        assert check._active == 1
        await server._on_jump_to_message(None, {"wordIndex": check.sentences[3].first_raw})
        assert check._active is None

    @pytest.mark.asyncio
    async def test_takes_need_no_buttons_and_the_cut_list_downloads(self, server):
        """With the check off: read a line, go back, read it again, rate it."""
        server.script_text = SCRIPT
        await server._render_and_broadcast_script()
        check = server.line_check
        now = [500.0]
        check.clock = lambda: now[0]
        assert (await server._handle_cutlist(FakeRequest())).status == 404
        await server._on_start_prompting_message(None, {})
        assert not server.take_log.in_session           # the old hand-marked log stays shut
        first = check.sentences[1]
        for take in (1, 2):
            await server.send_position(first.first_raw, 0, 0, 100.0, False)
            now[0] += 2
            await server.send_position(first.last_raw + 1, 0, 0, 100.0, False)
            now[0] += 1
            await check.tick(None)
            assert check.results[-1]["take"] == take
            await server._on_redo_message(None, {"wordIndex": first.first_raw})
            assert server.jump_requested == first.first_raw
            now[0] += 2                                 # the jump settles
        await server._on_new_take_message(None, {})     # an old page's button: no harm
        await server._on_mark_take_message(None, {"rating": "ng"})
        assert check.results[-1]["rating"] == "ng"
        await server._on_mark_take_message(None, {"rating": "good", "id": check.results[0]["id"]})
        assert check.lines()[0]["best"]["take"] == 1
        response = await server._handle_cutlist(FakeRequest())
        assert response.status == 200 and "attachment" in response.headers["Content-Disposition"]
        rows = list(csv.reader(response.body.decode("utf-8-sig").splitlines()))
        assert rows[1][:4] == ["1", "Welcome back to the channel.", "2", "1"]
