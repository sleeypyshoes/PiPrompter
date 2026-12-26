"""Has the finished app listen to a recording, as AnySync and GORILLAGEAR Studio have it do: started with "-m autocue.hear", its
answers read from a pipe. The computer's own voice says the words."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

SAYS = "The weather is nice today. Welcome to the studio."


def speak(path: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(["powershell", "-NoProfile", "-Command", "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                        f"$s.SetOutputToWaveFile('{path}'); $s.Speak('{SAYS}'); $s.Dispose()"], check=True, timeout=120)
    else:
        subprocess.run(["say", "-o", str(path), "--data-format=LEI16@22050", SAYS], check=True, timeout=120)


def hears(program: Path) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        said = Path(tmp) / "said.wav"
        speak(said)
        ran = subprocess.run([str(program), "-m", "autocue.hear", str(said)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=120, check=False)
    print(ran.stdout.decode("ascii", "replace"), flush=True)
    lines = [json.loads(line) for line in ran.stdout.splitlines()]
    words = {w[0] for line in lines for w in line.get("words", [])}
    return ran.returncode == 0 and lines[-1:] == [{"done": True}] and len(words & {"weather", "nice", "today", "welcome", "studio"}) >= 3
