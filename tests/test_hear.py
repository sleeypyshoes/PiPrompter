"""Hearing what is said in a finished recording (hear.py), and how the installed copy starts it."""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import vosk

from autocue import hear
from autocue.providers import vosk_provider

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


class Recogniser:
    """Hears one word in the first second of sound, and the noise it takes for "the" at the end."""

    def __init__(self, model, rate):
        assert rate == hear.RATE
        self.taken = 0

    def SetWords(self, on):
        assert on

    def AcceptWaveform(self, data):
        before, self.taken = self.taken, self.taken + len(data)
        return before < hear.RATE * 2 <= self.taken

    def Result(self):
        return json.dumps({"text": "hello", "result": [{"word": "hello", "start": 0.25, "end": 0.75, "conf": 0.912}]})

    def FinalResult(self):
        return json.dumps({"text": "the", "result": [{"word": "the", "start": 1, "end": 1.2, "conf": 1}]})


@pytest.fixture
def model(tmp_path, monkeypatch):
    """A computer with the model that comes with PiPrompter, and a recogniser that needs no model."""
    folder = tmp_path / "came" / vosk_provider.VoskProvider.MODELS["vosk-en-gb-small"]["dir"]
    folder.mkdir(parents=True)
    monkeypatch.setenv("AUTOCUE_MODELS", str(tmp_path / "came"))
    monkeypatch.setattr(vosk_provider, "models_folder", lambda: tmp_path / "downloaded")
    monkeypatch.setattr(vosk_provider, "shared_model", lambda path: path)
    monkeypatch.setattr(vosk, "KaldiRecognizer", Recogniser)
    return folder


def made(path: Path, *what: str) -> Path:
    """A film or sound made by ffmpeg."""
    subprocess.run(["ffmpeg", "-v", "error", *what, str(path)], check=True)
    return path


def said(capsys) -> list[dict]:
    """The lines it said."""
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


class TestHearingAFile:
    @needs_ffmpeg
    def test_words_come_with_their_times(self, model, tmp_path, capsys):
        """The length first, each stretch of words, how far it has got, and that it is done. Noise taken for "the" is left out."""
        path = made(tmp_path / "a voice.wav", "-f", "lavfi", "-i", "sine=d=12")
        assert hear.main([str(path)]) == 0
        lines = said(capsys)
        assert lines == [{"seconds": 12.0}, {"words": [["hello", 0.25, 0.75, 0.91]]}, {"at": 10.0}, {"done": True}]

    @needs_ffmpeg
    def test_sound_that_starts_late_keeps_the_films_time(self, model, tmp_path, monkeypatch, capsys):
        """Quiet is put in before it, so a word's time is where it is in the film."""
        heard = []
        monkeypatch.setattr(Recogniser, "AcceptWaveform", lambda self, data: heard.append(any(data)) or False)
        path = made(tmp_path / "late.mov", "-f", "lavfi", "-i", "testsrc=d=4:s=64x64", "-itsoffset", "2", "-f", "lavfi", "-i", "sine=d=2", "-c:a", "pcm_s16le")
        assert hear.main([str(path)]) == 0
        assert heard[:3] == [False] * 3 and all(heard[4:7])

    @needs_ffmpeg
    def test_a_film_without_sound_says_so(self, model, tmp_path, capsys):
        """It isn't taken for a film in which nobody speaks."""
        path = made(tmp_path / "silent.mp4", "-f", "lavfi", "-i", "testsrc=d=1:s=64x64")
        assert hear.main([str(path)]) == 1
        assert said(capsys)[-1] == {"error": "it has no sound"}

    @needs_ffmpeg
    def test_a_file_that_isnt_there(self, model, tmp_path, capsys):
        """One error, and nothing else."""
        assert hear.main([str(tmp_path / "gone.wav")]) == 1
        assert said(capsys) == [{"error": "the file isn't there"}]

    def test_the_best_model_is_used(self, model, tmp_path, capsys):
        """A bigger one the person downloaded goes before the one that came with it. With none at all it says so."""
        assert hear.best_model() == model
        bigger = tmp_path / "downloaded" / vosk_provider.VoskProvider.MODELS["vosk-en-us-medium"]["dir"]
        bigger.mkdir(parents=True)
        assert hear.best_model() == bigger
        bigger.rmdir()
        model.rmdir()
        assert hear.main(["any.wav"]) == 1
        assert said(capsys) == [{"error": "there is no speech model on this computer"}]

    def test_the_installed_copy_starts_it(self, monkeypatch):
        """There "python -m" is the program itself, which must not open its window instead."""
        spec = importlib.util.spec_from_file_location("start", Path(__file__).resolve().parents[1] / "packaging/start.py")
        start = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(start)
        asked = []
        monkeypatch.setattr(start, "no_consoles", lambda: None)
        monkeypatch.setattr(hear, "main", lambda args: asked.append(args) or 0)
        monkeypatch.setenv("PATH", "")
        monkeypatch.setattr("sys.argv", ["PiPrompter", "-m", hear.MODULE, "a voice.wav"])
        assert start.main() == 0 and asked == [["a voice.wav"]]
