"""
What is said in a finished recording: any film or sound file, on this computer, with nothing sent anywhere.

A program of its own, so that GORILLAGEAR Studio can start it while the prompter is closed, or busy with a read. It says
one JSON object a line: {"seconds"} first, {"words": [[word, from, to, how sure], ...]} for each stretch of speech with
its times in seconds from the start of the file, {"at"} as it goes on, and last {"done": true} or {"error"}.

The words are the recogniser's: no capitals or full stops, and some of them wrong. It hears English only.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

MODULE = "autocue.hear"
RATE = 16000
PIECE = RATE * 2 // 2           # bytes: half a second
EVERY = 10.0                    # seconds of sound between two {"at"}
# The best there is on this computer is used: hearing a file isn't in a hurry, as following a read is
BEST = ("vosk-en-us-large", "vosk-en-us-medium", "vosk-en-gb-small", "vosk-en-us-small")


def say(**what: Any) -> None:
    print(json.dumps(what), flush=True)


def best_model() -> Path | None:
    """The folder of the best speech model on this computer."""
    from .providers.vosk_provider import VoskProvider, model_folder
    folders = (model_folder(VoskProvider.MODELS[name]["dir"]) for name in BEST)
    return next((folder for folder in folders if folder.is_dir()), None)


def length(ffmpeg: str, path: Path) -> float:
    """How long a file is, in seconds, or 0. ffmpeg says so of any file it is given."""
    said = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-i", str(path)], capture_output=True, check=False).stderr
    found = re.search(rb"Duration: (\d+):(\d+):(\d+\.?\d*)", said)
    return int(found[1]) * 3600 + int(found[2]) * 60 + float(found[3]) if found else 0.0


def hear(path: Path, model: Path) -> str:
    """Says what is said in it. What went wrong, or ""."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "ffmpeg isn't on this computer"
    if not path.is_file():
        return "the file isn't there"
    from vosk import KaldiRecognizer

    from .providers.vosk_provider import shared_model
    seconds = length(ffmpeg, path)
    say(seconds=round(seconds, 2))
    recogniser = KaldiRecognizer(shared_model(str(model)), RATE)
    recogniser.SetWords(True)

    def heard(result: str) -> None:
        words = [[w["word"], round(w["start"], 3), round(w["end"], 3), round(w["conf"], 2)] for w in json.loads(result).get("result", [])]
        # It hears "the" in plain noise
        if words and [w[0] for w in words] != ["the"]:
            say(words=words)

    # Sound that starts late in the file, or has holes, is filled in: the times are the file's own
    ran = subprocess.Popen([ffmpeg, "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0",
                            "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert ran.stdout
    done = told = 0.0
    try:
        while data := ran.stdout.read(PIECE):
            if recogniser.AcceptWaveform(data):
                heard(recogniser.Result())
            done += len(data) / 2 / RATE
            if done - told >= EVERY:
                told = done
                say(at=round(done, 1))
        heard(recogniser.FinalResult())
    except BaseException:
        ran.kill()
        raise
    finally:
        ran.wait()
    if not done:
        return "it has no sound"
    return "its sound couldn't be read to the end" if ran.returncode else ""


def main(args: list[str] | None = None) -> int:
    asked = sys.argv[1:] if args is None else args
    try:
        model = best_model()
        wrong = hear(Path(asked[0]), model) if model else "there is no speech model on this computer"
    except OSError:                     # whoever asked has gone, or the disk has
        return 1
    except Exception as e:              # noqa: BLE001 - said to whoever started it, whatever it is
        wrong = " ".join(str(e).split()) or type(e).__name__
    say(**({"error": wrong} if wrong else {"done": True}))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
