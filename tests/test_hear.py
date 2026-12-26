"""Hearing what is said in a finished recording (hear.py), and how the installed copy starts it."""

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import types
import wave
from pathlib import Path

import numpy as np
import pytest
import vosk

from autocue import config, hear, online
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
        assert lines == [{"seconds": 12.0, "engine": "quick"}, {"words": [["hello", 0.25, 0.75, 0.91]]}, {"at": 10.0}, {"done": True}]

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
        assert hear.engines()[0] == {"id": "quick", "ready": False}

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


class Sherpa:
    """sherpa-onnx, as far as it is used: hears a two-part word and a full stop in every piece, and keeps the pieces."""

    pieces: list[int] = []

    class OfflineRecognizer:
        @staticmethod
        def from_transducer(**settings):
            assert settings["model_type"] == "nemo_transducer" and Path(settings["encoder"]).name == "encoder.int8.onnx"
            return Sherpa.OfflineRecognizer()

        def create_stream(self):
            result = types.SimpleNamespace(tokens=[" Stu", "dio", "."], timestamps=[1.0, 1.2, 1.5], durations=[0.2, 0.3, 0.0])
            return types.SimpleNamespace(accept_waveform=lambda rate, samples: Sherpa.pieces.append(len(samples)), result=result)

        def decode_stream(self, stream):
            pass


@pytest.fixture
def sherpa(model, tmp_path, monkeypatch):
    """A computer that can use the accurate engine, and has downloaded it."""
    monkeypatch.setitem(sys.modules, "sherpa_onnx", Sherpa)
    monkeypatch.setattr(hear, "can_be_accurate", lambda: True)
    monkeypatch.setattr(Sherpa, "pieces", [])
    folder = tmp_path / "downloaded" / hear.PARAKEET
    folder.mkdir(parents=True)
    return folder


class TestTheAccurateEngine:
    @needs_ffmpeg
    def test_a_long_recording_is_cut_in_the_pauses(self, sherpa, tmp_path, capsys):
        """Each piece ends in a pause, times go on from piece to piece, and it is used without being asked for."""
        path = made(tmp_path / "a.wav", "-f", "lavfi", "-i", "sine=d=60", "-af", "volume=0:enable='between(t,30,31)'")
        assert hear.main([str(path)]) == 0
        lines = said(capsys)
        cut = Sherpa.pieces[0] / hear.RATE
        assert 30.1 < cut < 31 and sum(Sherpa.pieces) == 60 * hear.RATE
        assert lines[0] == {"seconds": 60.0, "engine": "accurate"} and lines[1] == {"words": [["Studio.", 1.0, 1.5, 1]]}
        assert lines[3]["words"][0][1] == pytest.approx(cut + 1, abs=0.01) and lines[-1] == {"done": True}

    @needs_ffmpeg
    def test_silence_isnt_given_to_it(self, sherpa, tmp_path, capsys):
        """It could make words of it."""
        assert hear.main([str(made(tmp_path / "a.wav", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "50")), "accurate"]) == 0
        assert not Sherpa.pieces and not any("words" in line for line in said(capsys))

    def test_words_are_put_together(self):
        """Parts of a word are joined, and punctuation goes with the word before it and takes no time."""
        words = hear.words_of([" A", "sk", ",", " not"], [1, 1.1, 1.3, 2], [0.1, 0.1, 0.2, 0.3], 10)
        assert [w[0] for w in words] == ["Ask,", "not"] and words[0][1:] == pytest.approx((11, 11.2)) and words[1][1:] == pytest.approx((12, 12.3))

    def test_a_sentence_or_a_silence_ends_a_stretch(self, capsys):
        """So that a subtitle begins where a sentence does."""
        hear.tell([("Yes.", 0, 1), ("And", 1, 2), ("so", 3, 4)])
        assert [[w[0] for w in line["words"]] for line in said(capsys)] == [["Yes."], ["And"], ["so"]]


class TestGettingTheAccurateEngine:
    @pytest.fixture
    def release(self, sherpa, tmp_path, monkeypatch):
        """A small model to download, and a computer that hasn't got it."""
        sherpa.rmdir()
        (tmp_path / hear.PARAKEET).mkdir()
        (tmp_path / hear.PARAKEET / "tokens.txt").write_text("a 1", encoding="utf-8")
        packed = tmp_path / "packed.tar.bz2"
        with tarfile.open(packed, "w:bz2") as tar:
            tar.add(tmp_path / hear.PARAKEET, hear.PARAKEET)
        monkeypatch.setattr(hear, "PARAKEET_URL", packed.as_uri())
        monkeypatch.setattr(hear, "PARAKEET_SUM", hashlib.sha256(packed.read_bytes()).hexdigest())
        monkeypatch.setattr(shutil, "disk_usage", lambda path: types.SimpleNamespace(free=10**11))
        return sherpa

    def test_it_is_put_in_place_whole(self, release, capsys):
        """It says how far it is, and leaves nothing else behind."""
        assert {"id": "accurate", "ready": False, "mb": hear.PARAKEET_MB} in hear.engines()
        assert hear.main(["--get", "accurate"]) == 0
        lines = said(capsys)
        assert 0 < lines[0]["part"] <= 0.9 and lines[-1] == {"done": True}
        assert (release / "tokens.txt").is_file() and os.listdir(release.parent) == [hear.PARAKEET]
        assert hear.main(["--engines"]) == 0
        assert {"id": "accurate", "ready": True, "mb": hear.PARAKEET_MB} in said(capsys)[0]["engines"]

    def test_a_wrong_download_isnt_kept(self, release, monkeypatch, capsys):
        """A file that isn't the one we know is never unpacked."""
        monkeypatch.setattr(hear, "PARAKEET_SUM", "0" * 64)
        assert hear.main(["--get", "accurate"]) == 1
        assert "isn't what it should be" in said(capsys)[-1]["error"] and not os.listdir(release.parent)

    def test_too_little_space(self, release, monkeypatch, capsys):
        """It says so before downloading anything."""
        monkeypatch.setattr(shutil, "disk_usage", lambda path: types.SimpleNamespace(free=10**9))
        assert hear.main(["--get", "accurate"]) == 1
        assert "enough space" in said(capsys)[0]["error"]


class TestTheOnlineEngine:
    @pytest.fixture
    def service(self, model, monkeypatch):
        """A key, and a stand-in for the service that keeps what it was sent."""
        sent = []

        class Service:
            def __init__(self, key, host):
                sent.append((key, host))

            async def transcribe(self, recording, terms):
                with wave.open(io.BytesIO(recording)) as sound:
                    sent.append(sound.getnframes() / sound.getframerate())
                return "Hello.", [("Hello.", 250, 750)]
        monkeypatch.setattr(online, "load_key", lambda: "a-key")
        monkeypatch.setattr(online, "AssemblyAI", Service)
        monkeypatch.setattr(config, "load_config", lambda: {"online": {"region": "eu"}})
        monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=types.SimpleNamespace(read=lambda n: threading_wait())))
        return sent

    @needs_ffmpeg
    def test_only_when_asked_for_by_name(self, service, tmp_path, capsys):
        """The sound goes nowhere unless the person chose that."""
        path = made(tmp_path / "a.wav", "-f", "lavfi", "-i", "sine=d=2")
        assert hear.main([str(path)]) == 0 and not service
        said(capsys)
        assert hear.main([str(path), "online"]) == 0
        assert service == [("a-key", online.HOSTS["eu"]), 2.0]
        assert said(capsys)[1:] == [{"words": [["Hello.", 0.25, 0.75, 1]]}, {"done": True}]

    @needs_ffmpeg
    def test_stopped_it_still_tidies_up(self, service, tmp_path, monkeypatch, capsys):
        """Closing its input stops it, and the recording is removed from the service first."""
        import asyncio
        tidied = []

        async def slow(self, recording, terms):
            try:
                await asyncio.sleep(30)
            finally:
                await asyncio.sleep(0)
                tidied.append(True)
        monkeypatch.setattr(online.AssemblyAI, "transcribe", slow)
        monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=io.BytesIO()))
        assert hear.main([str(made(tmp_path / "a.wav", "-f", "lavfi", "-i", "sine=d=2")), "online"]) == 1
        assert tidied and said(capsys)[-1] == {"error": "stopped"}

    @needs_ffmpeg
    def test_no_key(self, service, tmp_path, monkeypatch, capsys):
        """It says where to put one."""
        monkeypatch.setattr(online, "load_key", lambda: None)
        assert hear.main([str(made(tmp_path / "a.wav", "-f", "lavfi", "-i", "sine=d=1")), "online"]) == 1
        assert "no AssemblyAI key" in said(capsys)[-1]["error"]


def threading_wait() -> bytes:
    """An input that stays open."""
    import time
    time.sleep(5)
    return b""
