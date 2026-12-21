"""
The check after each recording (HANDOVER-sound.md, Part E): a card on
the remote, never the prompter, with twenty seconds of the run just
cleaned (the part with the most speech), raw, clean and enhanced once
made; Keep, Adjust (then Clean again), Skip (this recording goes out
raw). On out of the box (the user, 2026-12-21); nothing waits for it.
"""

from pathlib import Path

import numpy as np

from autocue.cleancheck import CleanCheck, excerpt, loudest_stretch
from autocue.cleaning import DEFAULTS, settings_of
from autocue.wavs import read_wav, wav_header

RATE = 16000
STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
SERVER = Path(__file__).parents[1] / "src" / "autocue" / "server.py"


def write(path: Path, x: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(wav_header(RATE, len(x)) + x.astype("<f4").tobytes())
    return path


def run_with_speech_at(tmp: Path, name: str, seconds=60, speech_from=30.0, scale=1.0) -> Path:
    """Quiet, with half a minute of loud sound from `speech_from`."""
    x = np.random.default_rng(5).normal(0, 0.001, seconds * RATE).astype(np.float32)
    a = int(speech_from * RATE)
    x[a:a + 25 * RATE] += 0.3 * np.sin(np.arange(25 * RATE) * 2 * np.pi * 200 / RATE).astype(np.float32)
    return write(tmp / name, x * scale)


class TestTheExcerpt:
    def test_it_is_taken_where_the_speech_is(self, tmp_path):
        """The twenty seconds with the most sound in them, not the start of the run."""
        start = loudest_stretch(run_with_speech_at(tmp_path, "run_01.wav"))
        assert 30.0 <= start <= 35.0

    def test_a_short_run_starts_at_the_top(self, tmp_path):
        assert loudest_stretch(write(tmp_path / "s.wav", np.zeros(5 * RATE, np.float32))) == 0.0

    def test_the_piece_is_cut_exactly(self, tmp_path):
        src = write(tmp_path / "r.wav", (np.arange(30 * RATE) / (30 * RATE)).astype(np.float32))
        assert excerpt(src, tmp_path / "e.wav", 10.0)
        rate, x = read_wav(tmp_path / "e.wav")
        assert rate == RATE and len(x) == 20 * RATE and abs(x[0] - 10 / 30) < 1e-4
        assert not excerpt(tmp_path / "missing.wav", tmp_path / "n.wav", 0)


class TestTheCard:
    def test_raw_and_clean_from_the_same_place_enhanced_when_it_comes(self, tmp_path):
        raw = run_with_speech_at(tmp_path, "run_01.wav")
        clean = run_with_speech_at(tmp_path, "clean_run_01.wav", scale=0.5)
        check = CleanCheck(tmp_path / "check")
        card = check.offer("s1", "My VO", raw, clean)
        assert card["have"] == {"raw": True, "clean": True, "enhanced": False} and card["answer"] is None
        _, a = read_wav(check.file("raw"))
        _, b = read_wav(check.file("clean"))
        assert np.allclose(a * 0.5, b, atol=1e-4)          # the same twenty seconds of each
        enhanced = run_with_speech_at(tmp_path, "enhanced_run_01.wav", scale=0.25)
        assert check.enhanced("s1", raw, enhanced) and check.state()["card"]["have"]["enhanced"]
        assert not check.enhanced("other", raw, enhanced)

    def test_answers(self, tmp_path):
        """Keep and Skip close the card; Adjust leaves it up for Clean again."""
        raw = run_with_speech_at(tmp_path, "run_01.wav")
        check = CleanCheck(tmp_path / "check")
        check.offer("s1", "VO", raw, raw)
        assert check.answer("adjust")["answer"] is None and check.card is not None
        assert check.answer("skip")["answer"] == "skip" and check.card is None
        assert check.answer("keep") is None
        check.offer("s1", "VO", raw, raw)
        assert check.answer("nonsense") is None and check.answer("keep")["answer"] == "keep"


class TestTheSetting:
    def test_on_out_of_the_box_and_can_be_switched_off(self):
        assert DEFAULTS["check"] is True
        assert settings_of({}, {"check": False})["check"] is False
        # Not a sound setting: switching it does not make the preset Custom
        assert settings_of({"preset": "voiceover"}, {"check": False})["preset"] == "voiceover"


class TestWired:
    def test_the_server(self):
        text = SERVER.read_text(encoding="utf-8")
        for route in ("'/clean-check'", "'/clean-check/{what}'", "'/clean-check/audio/{kind}'"):
            assert route in text
        assert "self.cleaning.on_cleaned = self._run_cleaned" in text and "self.enhancing.on_enhanced = self._runs_enhanced" in text
        assert '"clean_check": self.clean_check.state()' in text
        # Skip makes this recording's edit raw only, wherever the edit reads the versions
        assert text.count("self._versions_for(") == 3 and "self.delivery.settings.get(\"versions\"" not in text.replace("return str(self.delivery.settings.get(\"versions\"", "") and 'facts["versions"] = "raw"' in text

    def test_on_the_phone_only(self):
        remote = (STATIC / "remote.html").read_text(encoding="utf-8")
        for el in ("cc-card", "cc-raw", "cc-clean", "cc-enhanced", "cc-keep", "cc-adjust", "cc-again", "cc-skip"):
            assert f'id="{el}"' in remote
        assert "['check', 'Check the clean after each recording (on this phone)']" in remote      # its switch, under More settings
        assert "case 'clean_check':" in remote
        prompter = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "case 'clean_check':" not in prompter and "cc-card" not in prompter
        assert "mxSwitch('cl-check'" in prompter       # its switch is in the menu all the same
