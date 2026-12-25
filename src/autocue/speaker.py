"""
Playing sound where there is no aplay (Windows and Mac).

On the Pi sound is played by handing it to aplay, a program that comes with
Linux. Here this module is that program: started by itself, given raw 16-bit
sound on its input, it plays it on the output the computer is using. A
program of its own, not a stream inside the prompter, because:

- PortAudio only knows the outputs there were when it started, so headphones
  plugged in since would not be heard: each run looks afresh;
- the prompter restarts its own PortAudio to find new mics (audio.py), which
  would pull a stream out from under whatever is playing.

It says READY on its output once sound can be heard, or what is wrong, so
that nobody counts the time it took to start as sound played.
"""

from __future__ import annotations

import shutil
import sys

READY = "ready"
NONE_HERE = "there are no speakers or headphones on this computer"
MODULE = "autocue.speaker"
CHUNK = 0.02            # seconds passed on at a time
PATIENCE = 10.0         # seconds it may take to start


def needed() -> bool:
    """Whether sound is played by this and not by aplay."""
    return sys.platform in ("win32", "darwin") and shutil.which("aplay") is None


def command(rate: int, channels: int = 1, delay: float = 0.2) -> list[str]:
    """What to start. In the installed app python is the app itself, which knows this one (packaging/start.py)."""
    return [sys.executable, "-m", MODULE, str(int(rate)), str(channels), str(delay)]


def said(line: bytes) -> str:
    """What its first line means: "" for ready, else what went wrong."""
    text = line.decode("utf-8", "replace").strip()
    return "" if text == READY else text or "the sound output could not be opened"


def main(args: list[str] | None = None) -> int:
    asked = sys.argv[1:] if args is None else args
    rate, channels, delay = int(asked[0]), int(asked[1]), float(asked[2])
    try:
        import sounddevice as sd
        if not any(d["max_output_channels"] for d in sd.query_devices()):
            print(NONE_HERE, flush=True)
            return 1
        stream = sd.RawOutputStream(samplerate=rate, channels=channels, dtype="int16", latency=delay)
        stream.start()
    except Exception as e:      # noqa: BLE001 - said to whoever started it, whatever it is
        print(" ".join(str(e).split()) or type(e).__name__, flush=True)
        return 1
    print(READY, flush=True)
    frame = 2 * channels
    try:
        while data := sys.stdin.buffer.read(max(1, int(rate * CHUNK)) * frame):
            stream.write(data[:len(data) - len(data) % frame])
        stream.stop()           # waits for the last of it to be heard
        stream.close()
    except sd.PortAudioError:   # unplugged while playing
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
