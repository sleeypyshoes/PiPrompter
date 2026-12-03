"""Line judge: sentences, alignment, metrics and verdicts."""

import asyncio
import csv
import json
from types import SimpleNamespace

import pytest

from autocue import director as director_module
from autocue.director import Director, delete_key, key_saved, load_key, save_key
from autocue.judge import (NOTE, PASS, PICKUP, Heard, align, decide, measure, same_word,
                           split_sentences)
from autocue.linecheck import LineCheck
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

    def __init__(self, tmp_path, claude=None, **settings):
        self.now = 1000.0
        self.sent: list[dict] = []
        self.heard: list[Heard] = []

        async def notify(message):
            self.sent.append(message)

        self.check = LineCheck(tmp_path, notify, claude or Director(key_file=tmp_path / "key"),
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

    async def settle(self) -> None:
        self.now += 1.0
        await self.check.tick(self.words)
        if self.check._tasks:
            await asyncio.wait(self.check._tasks)

    @property
    def lines(self) -> list[dict]:
        return [m["line"] for m in self.sent if m["type"] == "line_verdict"]


class TestLineCheck:
    @pytest.mark.asyncio
    async def test_sentences_are_judged_as_they_finish(self, tmp_path):
        rig = Rig(tmp_path)
        rig.check.on_position(rig.sentences[1].first_raw)
        rig.say("welcome back to the")
        rig.check.on_position(rig.sentences[1].last_raw)
        await rig.settle()
        assert rig.lines == []                      # one word still to go
        rig.say("channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.read(2, "today we are looking at the new camera from sony "
                          "and whether it is worth the upgrade")
        await rig.settle()
        assert [(line["sentence"], line["verdict"]) for line in rig.lines] == [(1, PASS), (2, PASS)]
        await rig.read(3, "the price is nine pounds a month which is a bargain")
        await rig.settle()
        assert [(line["sentence"], line["verdict"]) for line in rig.lines] == [
            (1, PASS), (2, PASS), (3, PICKUP)]
        rig.check.on_position(rig.sentences[3].last_raw + 1)   # still at the end
        await rig.settle()
        assert len(rig.lines) == 3                  # judged once only
        assert rig.lines[2]["metrics"]["criticalMissed"] == ["£4.99"]
        logged = [json.loads(x) for x in rig.check.file.read_text(encoding="utf-8").splitlines()]
        assert [x["sentence"] for x in logged] == [1, 2, 3]
        assert logged[0]["timecode"].count(":") == 3

    @pytest.mark.asyncio
    async def test_with_the_check_off_takes_are_still_logged_unjudged(self, tmp_path):
        """Automatic takes don't depend on the second recogniser."""
        rig = Rig(tmp_path, enabled=False)
        await rig.read(1, "welcome back to the channel")
        await rig.settle()
        rig.check.on_position(rig.sentences[1].first_raw, is_jump=True)   # read it again
        rig.now += 3
        rig.check.on_position(rig.sentences[2].first_raw)
        rig.now += 1.0
        await rig.check.tick(None)
        assert [(x["sentence"], x["take"], x["verdict"]) for x in rig.lines] == [(1, 1, ""), (1, 2, "")]
        assert all(m["action"] == "log" for m in rig.sent if m["type"] == "line_verdict")
        assert rig.lines[1]["startTimecode"] < rig.lines[1]["timecode"]
        rows = list(csv.reader(rig.check.cutlist.open(encoding="utf-8-sig")))
        assert rows[1][2:4] == ["2", "2"] and rows[1][6] == "LOGGED"

    @pytest.mark.asyncio
    async def test_nothing_is_logged_outside_a_session(self, tmp_path):
        rig = Rig(tmp_path)
        await rig.check.end_session(rig.words)
        await rig.read(1, "welcome back to the channel")
        await rig.settle()
        assert rig.lines == [] and not rig.check.file.exists()

    @pytest.mark.asyncio
    async def test_restart_within_a_sentence_is_counted(self, tmp_path):
        rig = Rig(tmp_path)
        first = rig.sentences[1]
        rig.check.on_position(first.first_raw)
        rig.say("welcome back to")
        rig.check.on_position(first.first_raw + 2)
        rig.check.on_position(first.first_raw, is_jump=True)
        rig.say("welcome back to the channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        line = rig.lines[0]
        assert line["metrics"]["restarts"] == 1 and line["metrics"]["wordAccuracy"] == 1.0
        assert line["grey"] and line["verdict"] == NOTE and line["take"] == 1

    @pytest.mark.asyncio
    async def test_going_back_reads_the_line_again(self, tmp_path):
        rig = Rig(tmp_path)
        await rig.read(1, "welcome to channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        rig.check.on_position(rig.sentences[1].first_raw, is_jump=True)
        rig.say("welcome back to the channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert [(x["sentence"], x["take"], x["verdict"]) for x in rig.lines] == [
            (1, 1, PICKUP), (1, 2, PASS)]
        # The cut list says which take of the line to use, and where it is
        line = rig.check.lines()[0]
        assert len(line["takes"]) == 2 and line["best"]["take"] == 2
        rows = list(csv.reader(rig.check.cutlist.open(encoding="utf-8-sig")))
        assert rows[0][:4] == ["Line", "Script", "Takes", "Use take"]
        assert rows[1][:4] == ["1", "Welcome back to the channel.", "2", "2"]
        assert rows[1][4] == line["best"]["startTimecode"] and rows[1][6] == PASS

    @pytest.mark.asyncio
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
        await rig.read(1, "welcome back to the channel")
        await rig.read(2, "today we are looking at the new camera from sony "
                          "and whether it is worth the upgrade")
        await rig.settle()
        assert [(x["sentence"], x["take"]) for x in rig.lines] == [(1, 1), (1, 2), (2, 1)]

    @pytest.mark.asyncio
    async def test_a_line_with_no_usable_take_needs_a_pickup(self, tmp_path):
        rig = Rig(tmp_path)
        await rig.read(1, "welcome to channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert rig.check.lines()[0]["best"] is None
        rows = list(csv.reader(rig.check.cutlist.open(encoding="utf-8-sig")))
        assert rows[1][3] == "" and rows[1][6] == "NEEDS PICKUP"

    @pytest.mark.asyncio
    async def test_a_rating_by_hand_overrules_the_verdict(self, tmp_path):
        rig = Rig(tmp_path)
        await rig.read(1, "welcome to channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        take = await rig.check.rate("good")          # the line just read
        assert take["id"] == rig.lines[0]["id"] and take["rating"] == "good"
        assert rig.sent[-1] == {"type": "line_rated", "line": take}
        assert rig.check.lines()[0]["best"]["id"] == take["id"]
        rows = list(csv.reader(rig.check.cutlist.open(encoding="utf-8-sig")))
        assert rows[1][3] == "1" and rows[1][6] == "GOOD (by hand)"
        assert (await rig.check.rate("ng", take["id"]))["rating"] == "ng"
        assert rig.check.lines()[0]["best"] is None
        assert (await rig.check.rate("ng", take["id"]))["rating"] == ""     # again clears it
        assert await rig.check.rate("good", 999) is None
        assert await rig.check.rate("brilliant") is None

    @pytest.mark.asyncio
    async def test_a_rating_given_straight_after_the_line_waits_for_it(self, tmp_path):
        """A press of 'no good' lands before the take has been logged."""
        rig = Rig(tmp_path)
        await rig.read(1, "welcome back to the channel")
        assert await rig.check.rate("ng") is None
        await rig.settle()
        assert rig.lines[0]["verdict"] == PASS and rig.lines[0]["rating"] == "ng"
        assert rig.sent[-1]["action"] == "show"       # no good by hand: it needs a pickup

    @pytest.mark.asyncio
    async def test_a_pickup_is_shown_or_only_logged(self, tmp_path):
        for setting, expected in (("show", "show"), ("log", "log"), ("nonsense", "show")):
            rig = Rig(tmp_path, on_pickup=setting)
            await rig.read(1, "welcome to channel")
            rig.check.on_position(rig.sentences[2].first_raw)
            await rig.settle()
            assert rig.lines[0]["verdict"] == PICKUP and rig.sent[-1]["action"] == expected

    @pytest.mark.asyncio
    async def test_a_pickup_can_take_the_prompter_back_once(self, tmp_path):
        rig = Rig(tmp_path, on_pickup="back")
        went = []

        async def go_back(word):
            went.append(word)
            rig.check.on_manual_jump()
            return True

        rig.check.go_back = go_back
        await rig.read(1, "welcome to channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert went == [rig.sentences[1].first_raw] and rig.sent[-1]["action"] == "back"
        # Fluffed again: it says so, but doesn't trap the reader on the line
        rig.now += 2
        await rig.read(1, "welcome to channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert [x["take"] for x in rig.lines] == [1, 2] and len(went) == 1
        assert rig.sent[-1]["action"] == "show"

    @pytest.mark.asyncio
    async def test_no_pickup_banner_when_already_back_on_the_line(self, tmp_path):
        """Claude's answer can arrive after the reader has gone back by themselves."""
        rig = Rig(tmp_path, on_pickup="show")
        await rig.read(1, "welcome to channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert rig.sent[-1]["action"] == "show"
        rig.check.on_position(rig.sentences[1].first_raw, is_jump=True)
        assert await rig.check._act_on(rig.lines[0]) == "log"

    @pytest.mark.asyncio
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
        assert [(x["sentence"], x["verdict"]) for x in rig.lines] == [(3, PASS)]

    @pytest.mark.asyncio
    async def test_sentence_nobody_saw_begin_is_still_judged(self, tmp_path):
        """The tracker can catch up a whole sentence in one step."""
        rig = Rig(tmp_path)
        rig.check.on_position(0)
        rig.say("welcome back to the channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert [(x["sentence"], x["verdict"]) for x in rig.lines] == [(1, PASS)]

    @pytest.mark.asyncio
    async def test_claude_settles_the_grey_zone(self, tmp_path):
        director, messages = make_director(tmp_path, answer={
            "verdict": "PASS", "meaning_preserved": True, "reason": "Sony misheard"})
        rig = Rig(tmp_path, claude=director, director=True)
        await rig.read(2, "today we are looking at a new camera from sunny "
                          "and whether it is worth an upgrade")
        rig.check.on_position(rig.sentences[3].first_raw)
        await rig.settle()
        line = rig.lines[0]
        assert (line["verdict"], line["rulesVerdict"], line["source"]) == (PASS, NOTE, "claude")
        assert line["reason"] == "Sony misheard" and len(messages.requests) == 1
        assert json.loads(messages.requests[0]["messages"][0]["content"])["strictness"] == "normal"

    @pytest.mark.asyncio
    async def test_clear_calls_never_reach_claude(self, tmp_path):
        director, messages = make_director(tmp_path, answer={})
        rig = Rig(tmp_path, claude=director, director=True)
        await rig.read(1, "welcome back to the channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        assert rig.lines[0]["verdict"] == PASS and not messages.requests

    @pytest.mark.asyncio
    async def test_claude_down_keeps_the_rules_verdict(self, tmp_path):
        director, _ = make_director(tmp_path, error=ConnectionError("no route"))
        rig = Rig(tmp_path, claude=director, director=True)
        await rig.read(2, "today we are looking at a new camera from sunny "
                          "and whether it is worth an upgrade")
        rig.check.on_position(rig.sentences[3].first_raw)
        await rig.settle()
        line = rig.lines[0]
        assert line["verdict"] == NOTE and line["source"] == "rules (Claude unavailable)"
        assert rig.sent[-1]["directorStatus"] == "offline"

    @pytest.mark.asyncio
    async def test_state_never_holds_the_key(self, tmp_path):
        save_key("sk-ant-" + "s" * 30, tmp_path / "key")
        rig = Rig(tmp_path, director=True)
        state = rig.check.state()
        assert state["keySaved"] is True and state["directorStatus"] == "ready"
        assert "sk-ant" not in json.dumps(state)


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


class TestServerRoutes:
    def test_routes_registered(self, server):
        paths = {(r.method, r.resource.canonical) for r in server.app.router.routes()}
        assert {("GET", "/line-check"), ("POST", "/line-check"),
                ("POST", "/line-check/key"), ("DELETE", "/line-check/key")} <= paths

    @pytest.mark.asyncio
    async def test_off_by_default(self, server):
        state = body(await server._handle_line_check(FakeRequest()))
        assert state["enabled"] is False and state["director"] is False
        assert state["directorStatus"] == "off" and state["keySaved"] is False

    @pytest.mark.asyncio
    async def test_settings_are_saved_and_applied(self, server, tmp_path):
        from autocue.config import load_config
        response = await server._handle_line_check_save(FakeRequest(
            {"enabled": True, "strictness": "strict", "director": True, "junk": 1,
             "director_model": "something-else"}))
        state = body(response)
        assert state["enabled"] and state["strictness"] == "strict"
        assert state["director_model"] == "claude-haiku-5-5"     # unknown model ignored
        assert state["directorStatus"] == "no key"
        saved = load_config()["line_check"]
        assert saved["enabled"] is True and saved["strictness"] == "strict" and "junk" not in saved
        assert "line_check" in server.apply_requested
        assert server.sent[-1]["type"] == "line_check_state" and "results" not in server.sent[-1]
        assert (await server._handle_line_check_save(FakeRequest())).status == 400

    @pytest.mark.asyncio
    async def test_key_goes_in_and_never_comes_out(self, server, tmp_path):
        await server._handle_line_check_save(FakeRequest({"enabled": True, "director": True}))
        bad = await server._handle_line_check_key(FakeRequest({"key": "password123"}))
        assert bad.status == 400 and "sk-ant-" in body(bad)["error"]
        secret = "sk-ant-" + "k" * 40
        good = await server._handle_line_check_key(FakeRequest({"key": secret}))
        assert body(good)["keySaved"] is True and body(good)["directorStatus"] == "ready"
        assert (tmp_path / "key").read_text() == secret
        everything = good.body.decode() + json.dumps(server.sent) + (tmp_path / ".autocue.yaml").read_text()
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
        assert server.sent[-2]["type"] == "line_check_state" and server.sent[-2]["results"] == []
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

    @pytest.mark.asyncio
    async def test_going_back_for_a_pickup_needs_the_prompter_running(self, server):
        saved = body(await server._handle_line_check_save(FakeRequest({"on_pickup": "back"})))
        assert saved["on_pickup"] == "back"
        assert body(await server._handle_line_check_save(FakeRequest({"on_pickup": "x"})))["on_pickup"] == "back"
        assert await server._line_go_back(7) is False
        server.is_prompting = True
        assert await server._line_go_back(7) is True and server.jump_requested == 7
        assert {"type": "jump_to", "wordIndex": 7} in server.sent
        server.is_paused = True
        assert await server._line_go_back(3) is False
