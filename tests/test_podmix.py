"""The sound-only version of a podcast (podmix.py), made with the real FFmpeg."""

import json
import shutil
import subprocess

import numpy as np
import pytest

from autocue import podmix, wavs

RATE = 48000
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no FFmpeg here")


def tone(path, seconds, level, hz, silent=0.0):
    """A person: a tone, after that much silence."""
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(round(seconds * RATE)) / RATE
    sound = (level * np.sin(2 * np.pi * hz * t) * (t >= silent)).astype("<f4")
    path.write_bytes(wavs.wav_header(RATE, len(sound)) + sound.tobytes())


def heard(path):
    """What is in the file, as one channel."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, "<f4")


def strength(sound, start, stop, hz):
    """How much of that tone there is between two times."""
    part = sound[round(start * RATE):round(stop * RATE)]
    return abs(np.mean(part * np.exp(-2j * np.pi * hz * np.arange(len(part)) / RATE))) * 2


@needs_ffmpeg
async def test_everyone_at_one_loudness_with_music_and_chapters(tmp_path):
    """One quiet, one loud and talking later; a second take after the first; the music around it, and the chapters moved along by it."""
    tone(tmp_path / "Sam mic/1.wav", 6, 0.02, 400)
    tone(tmp_path / "Alex mic/1.wav", 6, 0.5, 900, silent=3)
    tone(tmp_path / "Sam mic/2.wav", 4, 0.02, 400)
    tone(tmp_path / "music.wav", 5, 0.3, 1500)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.wav")}
    made = await podmix.make(tmp_path, {"name": "Winter: rides", "files": [{"file": "Sam mic/1.wav", "at": 0}, {"file": "Alex mic/1.wav", "at": 0}, {"file": "Sam mic/2.wav", "at": 6}],
                                        "chapters": [{"at": 0, "name": "Welcome"}, {"at": 6, "name": "Kit; what = to bring?"}], "intro": str(tmp_path / "music.wav"), "outro": str(tmp_path / "music.wav")})
    assert made["file"] == "Winter rides.m4a" and made["intro"] == pytest.approx(2.5) and made["seconds"] == pytest.approx(16.5)
    sound = heard(tmp_path / made["file"])
    assert len(sound) / RATE == pytest.approx(16.5, abs=0.15)
    assert strength(sound, 0, 2, 1500) > 0.02 > 5 * strength(sound, 0, 2, 400) and strength(sound, 13, 15, 1500) > 0.02
    sam, alex = strength(sound, 6, 8, 400), strength(sound, 6, 8, 900)
    assert 0.6 < sam / alex < 1.7, "25 times louder on the way in"
    assert strength(sound, 9, 11, 400) > 0.02 and strength(sound, 9, 11, 900) < 0.005, "the second take is after the first"
    said = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(tmp_path / made["file"])], capture_output=True, check=True).stdout)["chapters"]
    assert [(round(float(c["start_time"]), 1), c["tags"]["title"]) for c in said] == [(0.0, "Welcome"), (8.5, "Kit; what = to bring?")]
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*.wav")} and not list(tmp_path.glob("*.part*"))


@needs_ffmpeg
async def test_one_person_who_said_nothing(tmp_path):
    """Silence isn't turned up into noise, and nothing goes wrong."""
    tone(tmp_path / "a.wav", 2, 0.0, 400)
    assert (await podmix.make(tmp_path, {"files": [{"file": "a.wav", "at": 0}]}))["file"] == "Podcast.m4a"


@pytest.mark.parametrize("said", [{}, {"files": []}, {"files": [{"file": "../x.wav", "at": 0}]}, {"files": [{"file": "gone.wav", "at": 0}]},
                                  {"files": [{"file": "a.wav", "at": -1}]}, {"files": [{"file": "a.wav", "at": 0}], "intro": "/gone.mp3"}])
def test_what_it_refuses(tmp_path, said):
    """Nothing outside the shoot's folder, and nothing that isn't there."""
    tone(tmp_path / "shoot/a.wav", 0.2, 0.1, 400)
    tone(tmp_path / "x.wav", 0.2, 0.1, 400)
    with pytest.raises(podmix.MixProblem):
        podmix.plan(tmp_path / "shoot", said)
