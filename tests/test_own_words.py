"""Names spelt the person's way in every transcript (ownwords.py), and the accurate engine on this computer (localwords.py)."""

import asyncio

import pytest

from autocue import allsettings, hear, ownwords
from autocue.online import Online, save_key
from autocue.ownwords import spelt
from tests.test_freestyle_run import shoot
from tests.test_recorder import Request, body
from tests.test_recorder import server as server  # noqa: F401 - the fixture

NAMES = ["PiPrompter Pro", "GORILLAGEAR", "Anna-Maria"]


def said(text):
    return [(w, i * 100, i * 100 + 80) for i, w in enumerate(text.split())]


def text(words):
    return " ".join(w[0] for w in words)


class TestSpelling:
    """`spelt`: what sounds just the same is written as it was given."""

    @pytest.mark.parametrize(("heard", "written"), [
        ("The Pi Prompter Pro is here.", "The PiPrompter Pro is here."),
        ("the pi prompter pro.", "the PiPrompter Pro."),
        ("Pi Prompter Pro's screen", "PiPrompter Pro's screen"),
        ("By Gorilla Gear, in London", "By GORILLAGEAR, in London"),
        ("with anna maria today", "with Anna-Maria today"),
        ("a pi. Prompter pro tools", "a pi. Prompter pro tools"),
        ("a gorilla in some gear", "a gorilla in some gear")])
    def test_a_name(self, heard, written):
        """However it was cut into words, with what stands after it, and never over the end of a sentence."""
        assert text(spelt(said(heard), NAMES)) == written

    def test_it_takes_the_time_of_the_words_it_was(self):
        """From the start of the first to the end of the last."""
        out = spelt(said("the Pi Prompter Pro here"), NAMES)
        assert out[1][1] == 100 and out[2][2] == 380 and out[1][2] == out[2][1] and out[3] == ("here", 400, 480)

    def test_with_no_names_nothing_is_touched(self):
        assert spelt(said("as it was"), []) == said("as it was")


class TestTheList:
    def test_typed_with_commas_or_on_lines(self):
        """The same one twice is one."""
        assert ownwords.parse(" PiPrompter Pro,GORILLAGEAR\nanna  maria, Pi Prompter Pro,, ") == ["PiPrompter Pro", "GORILLAGEAR", "anna maria"]

    @pytest.mark.parametrize("given", [7, "x" * 80, "one two three four five six seven", [f"name{i}" for i in range(90)]])
    def test_more_than_fits(self, given):
        with pytest.raises(ValueError):
            ownwords.parse(given)

    async def test_it_is_kept_and_a_bad_one_refused(self, server, monkeypatch):  # noqa: F811
        """Set from the page or by Claude."""
        kept = {}
        monkeypatch.setattr("autocue.server.load_config", lambda: dict(kept))
        monkeypatch.setattr("autocue.server.save_config", lambda c: kept.update(c) or True)
        assert (await server._handle_online_save(Request({"names": "PiPrompter Pro"}))).status == 200
        assert kept["online"]["names"] == ["PiPrompter Pro"] == server.online.settings["names"]
        assert (await server._handle_online_save(Request({"names": "x" * 80}))).status == 400
        await allsettings.change(server, "names_to_spell", "Ada, Grace")
        assert server.online.settings["names"] == ["Ada", "Grace"]
        await allsettings.change(server, "names_to_spell", "none")
        assert server.online.settings["names"] == []


class TestSentWithTheSound:
    async def test_the_names_go_first_and_come_back_spelt(self, tmp_path):
        """The service is told them, before the script's own, and what it still gets wrong is put right."""
        told, back = [], []

        class Service:
            async def transcribe(self, _wav, terms):
                told.extend(terms)
                return "The Pi Prompter Pro.", said("The Pi Prompter Pro.")

        async def quiet(_message):
            pass

        async def done(result):
            back.append(result)
        save_key("k" * 32, tmp_path / "key")
        online = Online(quiet, tmp_path / "key", make_client=lambda _k, _h: Service())
        online.configure({"enabled": True, "names": ["PiPrompter Pro"]})
        assert online.submit(b"\0\0" * 16000, 16000, ["London", "PiPrompter Pro"], done)
        await online.drain()
        assert told == ["PiPrompter Pro", "London"]
        assert back[0][0] == "The PiPrompter Pro." and [w[0] for w in back[0][1]] == ["The", "PiPrompter", "Pro."]


@pytest.fixture
def here(server, monkeypatch, tmp_path):  # noqa: F811
    """A computer that can have the engine, and hasn't yet."""
    monkeypatch.setattr(hear, "can_be_accurate", lambda: True)
    monkeypatch.setattr(hear, "parakeet", lambda: tmp_path / "engine")
    monkeypatch.setattr("autocue.suite.machine_kind", lambda: "windows")
    return server


class TestOnThisComputer:
    async def test_the_download_is_followed_to_its_end(self, here, tmp_path, monkeypatch):
        """And the pages are told."""
        async def apart(args, tell):
            assert args == ["--get", "accurate"]
            tell({"part": 0.5})
            (tmp_path / "engine").mkdir()
            tell({"done": True})
        monkeypatch.setattr(hear, "apart", apart)
        assert body(await here._handle_accurate_here(None))["here"]["getting"]
        await asyncio.wait_for(here.local_words._getting, 5)
        assert here.local_words.state()["ready"] and not here.local_words.problem
        assert [m["here"]["ready"] for m in here.sent if m["type"] == "online_state"][-1]

    async def test_claude_can_begin_it_and_not_take_it_off(self, here, monkeypatch):
        """As the button does."""
        async def apart(_args, tell):
            tell({"part": 0.1})
            await asyncio.sleep(30)
        monkeypatch.setattr(hear, "apart", apart)
        assert (await allsettings.change(here, "accurate_here", True))["value"] is True
        with pytest.raises(ValueError):
            await allsettings.change(here, "accurate_here", False)
        here.local_words._getting.cancel()

    async def test_one_that_stops_says_why(self, here, monkeypatch):
        async def apart(_args, tell):
            tell({"error": "there isn't enough space"})
        monkeypatch.setattr(hear, "apart", apart)
        here.local_words.get()
        await asyncio.wait_for(here.local_words._getting, 5)
        assert here.local_words.state()["problem"] == "there isn't enough space" and not here.local_words.ready

    async def test_a_pi_is_not_offered_it(self, here, monkeypatch):
        """It hasn't the memory."""
        monkeypatch.setattr("autocue.suite.machine_kind", lambda: "pi")
        assert not here.local_words.possible and (await here._handle_accurate_here(None)).status == 409

    async def test_a_freestyle_is_made_out_by_it(self, here, tmp_path, monkeypatch):
        """With the online transcript off: capitals, full stops, and whole sentences."""
        async def apart(args, tell):
            assert args[1:] == ["accurate"]
            tell({"words": [["I'm", 0.5, 0.7, 1], ["not", 0.8, 1.0, 1], ["sure", 1.1, 1.4, 1], ["how.", 1.5, 1.9, 1]]})
            tell({"done": True})
        monkeypatch.setattr(hear, "apart", apart)
        (tmp_path / "engine").mkdir()
        free, check = await shoot(here, [("i'm sure to", 0.5)])
        assert free.phase == "done" and not free.detail
        assert check.results[0]["heard"] == "I'm not sure how." and check.results[0]["online"] == "done"

    async def test_if_it_fails_the_rough_words_do(self, here, tmp_path, monkeypatch):
        async def apart(_args, tell):
            tell({"error": "no"})
        monkeypatch.setattr(hear, "apart", apart)
        (tmp_path / "engine").mkdir()
        free, check = await shoot(here, [("these are rough words", 0.5)])
        assert "Rough words" in free.detail and check.results[0]["online"] == ""


class TestTheEndOfAFreestyle:
    async def test_it_is_offered_and_left_out(self, here, tmp_path, monkeypatch):
        """What was said after "I'm done now" goes too, and each line can be put back."""
        talk = "We made a prompter for it. It follows your voice well. I'm done now. Shall I check it for you?"

        async def apart(_args, tell):
            tell({"words": [[w, i * 0.4, i * 0.4 + 0.3, 1] for i, w in enumerate(talk.split())]})
            tell({"done": True})
        monkeypatch.setattr(hear, "apart", apart)
        (tmp_path / "engine").mkdir()
        _free, check = await shoot(here, [("rough", 0.5)])
        end = check.state()["ending"]
        assert end["says"] == "I'm done now." and len(end["lines"]) == 2
        here.is_prompting = False
        await here._on_leave_out_end_message(None, {})
        assert [x["out"] for x in check.lines()] == [False, False, True, True] and check.ending() is None
