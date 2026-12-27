"""
Hearing a recording's sound (sound-pick.js, cleancheck.py): one small
message that it was cleaned, never during a read; a player that switches
between the original, the cleaned and the enhanced at the same spot; and
the one the user keeps is the one the edit has switched on. The original
always stays, nobody has to answer, and nothing is enhanced unasked (the
user, 2026-12-22: the card at the top of the page felt out of place).
"""

import json
import re
from pathlib import Path

import numpy as np
import pytest

from autocue import voiceover
from autocue.cleancheck import BARS, CleanCheck, look, run_sound, used
from autocue.cleaning import DEFAULTS, clean_path, settings_of
from autocue.wavs import read_wav, wav_header
from tests.test_cleaning import a_run
from tests.test_recorder import Request, body
from tests.test_recorder import server as server  # noqa: F401 - the fixture
from tests.test_voiceover import enhanced_run

RATE = 16000
STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"


def write(path: Path, x: np.ndarray, rate: int = RATE) -> Path:
    path.write_bytes(wav_header(rate, len(x)) + x.astype("<f4").tobytes())
    return path


def talk(seconds: float = 20.0, loud: float = 0.3, rate: int = RATE) -> np.ndarray:
    """Quiet for its first half, then speaking."""
    x = np.random.default_rng(5).normal(0, 0.001, int(seconds * rate)).astype(np.float32)
    x[len(x) // 2:] += loud * np.sin(np.arange(len(x) - len(x) // 2) * 2 * np.pi * 200 / rate).astype(np.float32)
    return x


class TestThePicture:
    @pytest.mark.parametrize("rate", [44100, 48000])
    def test_its_bars_follow_the_sound(self, tmp_path, rate):
        found = look(write(tmp_path / "a.wav", talk(rate=rate), rate))
        assert found["seconds"] == 20.0 and len(found["bars"]) == BARS
        assert max(found["bars"][:BARS // 2 - 1]) < 10 and min(found["bars"][BARS // 2 + 1:]) > 80

    def test_a_missing_or_broken_file_is_no_picture(self, tmp_path):
        (tmp_path / "b.wav").write_bytes(b"RIFF nothing")
        assert look(tmp_path / "none.wav") is None and look(tmp_path / "b.wav") is None

    def test_the_louder_is_turned_down_to_the_quieter(self, tmp_path):
        files = {k: write(tmp_path / f"{k}.wav", talk(loud=v)) for k, v in (("raw", 0.1), ("clean", 0.4))}
        have = run_sound(files)["have"]
        assert have["raw"]["gain"] == 1.0 and have["clean"]["gain"] == pytest.approx(0.25, abs=0.01)
        assert "enhanced" not in have

    def test_silence_does_not_turn_the_others_to_nothing(self, tmp_path):
        have = run_sound({"raw": write(tmp_path / "r.wav", talk()), "clean": write(tmp_path / "c.wav", np.zeros(20 * RATE, np.float32))})["have"]
        assert have["raw"]["gain"] == 1.0

    def test_without_the_original_there_is_nothing(self, tmp_path):
        assert run_sound({"raw": tmp_path / "gone.wav", "clean": write(tmp_path / "c.wav", talk())}) is None


class TestWhichIsUsed:
    def test_the_one_kept_else_the_cleaned(self):
        both, all3 = [{"have": {"raw": 1, "clean": 1}}], [{"have": {"raw": 1, "clean": 1, "enhanced": 1}}]
        assert used(None, both) == "clean" and used(None, all3) == "clean" and used(None, [{"have": {"raw": 1}}]) == "raw"
        assert used("raw", all3) == "raw" and used("clean", all3) == "clean"
        assert used("enhanced", both) == "clean"        # kept, and gone since: the next best
        assert used(None, all3, "raw") == "raw"


class TestTheMessage:
    def test_several_make_one_and_it_goes_when_answered(self):
        said = CleanCheck()
        said.offer("a", "One")
        said.offer("b", "Two")
        said.offer("a", "One")
        assert [w["stamp"] for w in said.state()["waiting"]] == ["b", "a"]
        said.answer("b")
        assert said.state() == {"waiting": [{"stamp": "a", "name": "One"}]}
        said.answer()
        assert said.state() == {"waiting": []}

    def test_on_out_of_the_box_and_can_be_switched_off(self):
        assert DEFAULTS["check"] is True and settings_of({}, {"check": False})["check"] is False
        assert settings_of({"preset": "voiceover"}, {"check": False})["preset"] == "voiceover"      # not a sound setting


class Ask(Request):
    def __init__(self, data=None, **match):
        super().__init__(data)
        self.match_info = match


@pytest.fixture
async def one(server):  # noqa: F811
    """A recording with one run, cleaned."""
    path = await a_run(server)
    rate, x = read_wav(path)
    write(clean_path(path), x * 0.5, rate)
    stamp = server.line_check.stamp
    server._master_kept()
    assert stamp in server.pipeline.jobs
    return server, stamp, path


class TestAVoiceoverIsCleaned:
    """Its sound is all there is of it, so it is cleaned before its edit whether or not cleaning waits to be asked for (27 Dec 2026)."""

    @pytest.mark.parametrize("processing, mode, asked", [("manual", "audio", True), ("manual", "video", False), ("off", "audio", False), ("auto", "video", True)])
    async def test_as_its_run_ends_and_before_its_edit(self, one, monkeypatch, processing, mode, asked):
        """Switched off, it stays off; and what was filmed still waits, if that is chosen."""
        server, stamp, _ = one
        server.cleaning.configure({"processing": processing})
        monkeypatch.setattr(server, "sound_only", lambda _stamp: mode == "audio")
        clean = server.pipeline.jobs[stamp]["stages"]["clean"]
        clean.update(state="waiting", asked=False)
        server._master_kept()
        assert clean["asked"] is asked
        clean.update(state="waiting", asked=False)
        server.pipeline.ask(stamp, "conform")
        assert clean["asked"] is asked


class TestInThePrompter:
    async def test_what_the_player_is_told(self, one):
        server, stamp, _ = one
        d = body(await server._handle_recording_sound(Ask(stamp=stamp)))
        assert set(d["runs"][0]["have"]) == {"raw", "clean"} and d["used"] == "clean" and d["kept"] is None
        assert d["enhance"]["minutes"] == 3.0       # the least that is charged
        assert (await server._handle_recording_sound(Ask(stamp="2001-01-01_00-00-00"))).status == 404

    async def test_keeping_one_makes_it_the_edits(self, one):
        server, stamp, _ = one
        d = body(await server._handle_recording_sound_do(Ask({"do": "keep", "kind": "raw"}, stamp=stamp)))
        assert d["used"] == d["kept"] == "raw" and server._sound_kept(stamp) == "raw"
        assert (await server._handle_recording_sound_do(Ask({"do": "keep", "kind": "enhanced"}, stamp=stamp))).status == 409     # not made
        for bad in ({"do": "keep", "kind": "../x"}, {"do": "else"}, None, [1]):
            assert (await server._handle_recording_sound_do(Ask(bad, stamp=stamp))).status in (400, 409)
        assert server._sound_kept(stamp) == "raw"

    async def test_an_edit_made_before_the_choice_is_said_to_be(self, one):
        server, stamp, _ = one
        server.pipeline.jobs[stamp]["stages"]["conform"]["state"] = "done"
        d = body(await server._handle_recording_sound_do(Ask({"do": "keep", "kind": "raw"}, stamp=stamp)))
        assert d["edit"] == "clean" and d["used"] == "raw"
        assert await server._sound_used(stamp) == "raw"     # what the next edit writes down

    async def test_the_choice_goes_in_whatever_versions_are_sent(self, one):
        server, stamp, _ = one
        facts = server.pipeline.jobs[stamp].setdefault("facts", {})
        for setting, kept, goes in (("processed", "raw", "all"), ("raw", "clean", "all"), ("raw", None, "raw"), ("processed", "clean", "processed"), ("all", "raw", "all")):
            server.delivery.settings["versions"] = setting
            facts["sound"] = kept
            assert server._versions_for(stamp) == goes, (setting, kept)
        facts.clear()
        facts["versions"] = "raw"       # a check skipped before 0.11.8
        assert server._versions_for(stamp) == "raw" and server._sound_kept(stamp) == "raw"

    async def test_enhancing_is_only_when_pressed_and_needs_a_key(self, one, monkeypatch):
        server, stamp, _ = one
        stage = server.pipeline.jobs[stamp]["stages"]["enhance"]
        monkeypatch.setattr(server.enhancing.service, "key", lambda: None)
        no = await server._handle_recording_sound_do(Ask({"do": "enhance"}, stamp=stamp))
        assert no.status == 409 and "key" in body(no)["error"] and not stage["asked"]
        monkeypatch.setattr(server.enhancing.service, "key", lambda: "made-up")
        await server._handle_recording_sound(Ask(stamp=stamp))
        await server._handle_recording_sound_do(Ask({"do": "keep", "kind": "clean"}, stamp=stamp))
        assert not stage["asked"]
        d = body(await server._handle_recording_sound_do(Ask({"do": "enhance"}, stamp=stamp)))
        assert stage["asked"] and "made-up" not in json.dumps(d)

    async def test_the_files_themselves_are_played_and_only_those(self, one):
        server, stamp, path = one
        got = await server._handle_recording_sound_audio(Ask(stamp=stamp, run="0", kind="clean"))
        assert Path(got._path) == clean_path(path)
        from aiohttp import web
        for match in ({"run": "0", "kind": "enhanced"}, {"run": "4", "kind": "raw"}, {"run": "0", "kind": "json"}):
            with pytest.raises(web.HTTPNotFound):
                await server._handle_recording_sound_audio(Ask(stamp=stamp, **match))

    async def test_nothing_plays_during_a_read_or_a_shoot(self, one):
        server, stamp, _ = one
        server.is_prompting = True
        assert (await server._handle_recording_sound(Ask(stamp=stamp))).status == 409
        assert (await server._handle_recording_sound_audio(Ask(stamp=stamp, run="0", kind="raw"))).status == 409

    async def test_the_message_is_told_and_closed_on_every_screen(self, one):
        server, stamp, path = one
        await server._run_cleaned(stamp, path)
        assert server.sent[-1] == {"type": "clean_check", "waiting": [{"stamp": stamp, "name": server.pipeline.jobs[stamp]["name"]}]}
        await server._handle_clean_check(Ask())
        assert server.sent[-1] == {"type": "clean_check", "waiting": []}
        server.cleaning.settings["check"] = False
        await server._run_cleaned(stamp, path)
        assert server.clean_check.state() == {"waiting": []}


class TestTheEdit:
    def test_a_voiceover_is_made_from_the_one_kept(self, tmp_path):
        runs = {"run_01.wav": enhanced_run(tmp_path, "run_01", 4.0), "run_02.wav": enhanced_run(tmp_path, "run_02", 3.0, False)}
        cuts = [{"run": "run_01.wav", "name": "Line 1", "start": 2.0, "seconds": 1.0}, {"run": "run_02.wav", "name": "Line 2", "start": 0.4, "seconds": 0.8}]
        names = {"raw": "1 Original", "clean": "2 Cleaned", "enhanced": "3 Enhanced"}
        for kept in names:
            root = tmp_path / kept
            out = voiceover.make(root, "VO", 25, cuts, runs, {}, [], say=lambda line: None, kept=kept)
            assert out["versions"] == list(names)
            for xml in ("VO - Audition.xml", "VO - Takes.xml"):
                on = re.findall(r"<track><enabled>(TRUE|FALSE)</enabled>.*?<name>Sound (\d \w+) - ", (root / "XML" / xml).read_text(encoding="utf-8"))
                assert on == [("TRUE" if kind == kept else "FALSE", said) for kind, said in names.items()]
            sound = {kind: read_wav(root / f"VO - Voiceover {said}.wav")[1] for kind, said in names.items()}
            raw = sound["raw"][len(sound["raw"]) // 4]
            assert sound["clean"][len(sound["clean"]) // 4] == pytest.approx(raw * 0.5, abs=1e-3) and raw > 0.1
            assert sound["enhanced"][len(sound["enhanced"]) // 4] == pytest.approx(raw * 0.25, abs=1e-3)
            said = (root / "READ ME FIRST.txt").read_text(encoding="utf-8")
            assert re.findall(r"Voiceover (.*)\.wav\" +\(this is the one", said) == [names[kept]]
            assert len({p.name for p in (root / "Audio").rglob("*.wav")}) == 5      # every version stays


class TestThePages:
    def test_one_player_on_both_and_no_card_across_the_top(self):
        for page in ("remote.html", "index.html"):
            text = (STATIC / page).read_text(encoding="utf-8")
            assert "cc-card" not in text and '<script src="/sound-pick.js"></script>' in text and 'id="snd-pop"' in text
            assert "case 'clean_check':" in text and "Listen and choose the sound" in text
        script = (STATIC / "sound-pick.js").read_text(encoding="utf-8")
        assert "#" not in "".join(line for line in script.splitlines() if "color:" in line or "background:" in line)       # the theme's colours only
        assert "if (!armed)" in script      # sending it away is asked twice
        assert "'Clean again' : 'Clean this sound'" in script      # one never cleaned can be, from here


def test_no_method_of_the_server_hides_another():
    """The player's first version had the same name for its state as the Sound page's, which then broke (22 Dec 2026)."""
    import ast
    import collections
    tree = ast.parse((STATIC.parent / "server.py").read_text(encoding="utf-8"))
    for thing in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        names = collections.Counter(f.name for f in thing.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                                    and not any(isinstance(d, ast.Attribute) for d in f.decorator_list))       # a property and its setter share one
        assert not [n for n, times in names.items() if times > 1], thing.name
