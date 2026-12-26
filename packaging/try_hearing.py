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


def asked(program: Path, *what: str) -> list[dict]:
    """What it answers, a line at a time."""
    ran = subprocess.run([str(program), "-m", "autocue.hear", *what], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         timeout=600, check=False)
    lines = [json.loads(line) for line in ran.stdout.splitlines()]
    print(*lines[-6:], sep="\n", flush=True)
    return lines


def hears(program: Path) -> bool:
    """With the engine that comes with it, and with the accurate one, which it downloads first."""
    with tempfile.TemporaryDirectory() as tmp:
        said = Path(tmp) / "said.wav"
        speak(said)
        quick = asked(program, str(said), "quick")
        got = asked(program, "--get", "accurate")
        accurate = asked(program, str(said), "accurate")
    ready = {e["id"] for e in asked(program, "--engines")[0]["engines"] if e["ready"]}

    def words(lines: list[dict]) -> int:
        return len({w[0].strip(".,").lower() for line in lines for w in line.get("words", [])} & {"weather", "nice", "today", "welcome", "studio"})
    return all(lines[-1:] == [{"done": True}] for lines in (quick, got, accurate)) and words(quick) >= 3 and words(accurate) >= 4 and ready == {"quick", "accurate"}
