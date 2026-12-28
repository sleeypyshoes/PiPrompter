"""
What is said in a finished recording: any film or sound file.

A program of its own, so that GORILLAGEAR Studio can start it while the prompter is closed, or busy with a read. It says
one JSON object a line: {"seconds"} first, {"words": [[word, from, to, how sure], ...]} for each stretch of speech with
its times in seconds from the start of the file, {"at"} as it goes on, and last {"done": true} or {"error"}.

    autocue.hear <file> [engine]        what is said in it
    autocue.hear --engines              which engines this computer has: {"engines": [{"id", "ready", "mb"}]}
    autocue.hear --get accurate         downloads that one: {"part"} from 0 to 1, then {"done": true} or {"error"}

The engines, which all hear English only:

    quick       Vosk, which comes with PiPrompter. No capitals or full stops, and a good few words wrong.
    accurate    NVIDIA's Parakeet, through sherpa-onnx: capitals, full stops and few mistakes, at about a tenth of the
                recording's length. A download of its own, and it needs about 1.5 GB of memory while it works.
    online      AssemblyAI (online.py). The only one that sends the sound anywhere, and it costs money: never used unless it is
                asked for by name. Whoever asks holds its standard input open, and closes it to stop: the recording is then
                removed from the service before this ends.

Asked for none, it uses the best one on this computer that is ready.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

MODULE = "autocue.hear"
RATE = 16000
PIECE = RATE * 2 // 2           # bytes: half a second
EVERY = 10.0                    # seconds of sound between two {"at"}
# The best there is on this computer is used: hearing a file isn't in a hurry, as following a read is
BEST = ("vosk-en-us-large", "vosk-en-us-medium", "vosk-en-gb-small", "vosk-en-us-small")

PARAKEET = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
PARAKEET_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{PARAKEET}.tar.bz2"
PARAKEET_SUM = "32138e576b4f074155bb3c51f3a7c242c741948b5fce2c6e670cfbf43ccd4775"
PARAKEET_MB = 460
AT_MOST, LOOK_BACK = 40, 15     # seconds the accurate one is given at once, and how far back from there a pause is looked for
SILENT = 60                     # of 32768: a piece never louder than this has nobody speaking in it
APART = 0.7                     # a silence this long ends a stretch of speech

Word = tuple[str, float, float]


class Wrong(Exception):
    """Said to whoever asked, as it is."""


_told = threading.local()        # who hears it, where it is done on a thread of the prompter (within)


def say(**what: Any) -> None:
    tell = getattr(_told, "tell", None)
    if tell is not None:
        tell(what)
    else:
        print(json.dumps(what), flush=True)


def within(path: Path, tell: Callable[[dict[str, Any]], None]) -> None:
    """The same on this thread, telling `tell`: for an iPhone or iPad, where no other program can be started."""
    _told.tell = tell
    try:
        main([str(path)])
    finally:
        del _told.tell


async def apart(args: list[str], tell: Callable[[dict[str, Any]], None]) -> None:
    """The same in a process of its own, and out of the prompter's way: `tell` is given each thing it says."""
    from .conform.apart import _lower
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH", "")]))}
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-m", MODULE, *args, env=env, limit=1 << 22, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **({"preexec_fn": _lower} if os.name == "posix" else {}))
    try:
        assert child.stdout is not None
        async for raw in child.stdout:
            with contextlib.suppress(ValueError):
                tell(json.loads(raw))
        await child.wait()
    finally:
        if child.returncode is None:
            child.kill()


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


def sound(ffmpeg: str, path: Path, size: int) -> Iterator[bytes]:
    """The file's sound as 16-bit samples, `size` bytes at a time. Raises Wrong if there is none, or not all of it could be read."""
    # Sound that starts late in the file, or has holes, is filled in: the times are the file's own
    ran = subprocess.Popen([ffmpeg, "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0",
                            "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert ran.stdout
    any_at_all = False
    try:
        while data := ran.stdout.read(size):
            any_at_all = True
            yield data
    except BaseException:
        ran.kill()
        raise
    finally:
        ran.wait()
    if not any_at_all:
        raise Wrong("it has no sound")
    if ran.returncode:
        raise Wrong("its sound couldn't be read to the end")


# ------------------------------------------------------------------ quick

def quick(pieces: Callable[[int], Iterator[bytes]]) -> None:
    model = best_model()
    if not model:
        raise Wrong("there is no speech model on this computer")
    from vosk import KaldiRecognizer

    from .providers.vosk_provider import shared_model
    recogniser = KaldiRecognizer(shared_model(str(model)), RATE)
    recogniser.SetWords(True)

    def heard(result: str) -> None:
        words = [[w["word"], round(w["start"], 3), round(w["end"], 3), round(w["conf"], 2)] for w in json.loads(result).get("result", [])]
        # It hears "the" in plain noise
        if words and [w[0] for w in words] != ["the"]:
            say(words=words)

    done = told = 0.0
    for data in pieces(PIECE):
        if recogniser.AcceptWaveform(data):
            heard(recogniser.Result())
        done += len(data) / 2 / RATE
        if done - told >= EVERY:
            told = done
            say(at=round(done, 1))
    heard(recogniser.FinalResult())


# --------------------------------------------------------------- accurate

def parakeet() -> Path:
    """Where its model is, or would be."""
    from .providers.vosk_provider import model_folder
    return model_folder(PARAKEET)


def can_be_accurate() -> bool:
    return importlib.util.find_spec("sherpa_onnx") is not None


def words_of(tokens: list[str], starts: list[float], lasts: list[float], at: float) -> list[Word]:
    """The recogniser's pieces of words put together: one that begins with a space begins a word. Punctuation takes no time."""
    out: list[Word] = []
    for i, (token, start) in enumerate(zip(tokens, starts, strict=False)):
        text = token.replace("\u2581", " ")
        begin, end = at + start, at + start + (lasts[i] if i < len(lasts) else 0.1)
        if text.startswith(" ") or not out:
            if text.strip():
                out.append((text.strip(), begin, end))
        else:
            word, first, last = out[-1]
            out[-1] = (word + text, first, end if any(c.isalnum() for c in text) else last)
    return out


def names() -> list[str]:
    """The person's own names and product words, to be spelt their way."""
    from .config import load_config
    from .ownwords import parse
    with contextlib.suppress(ValueError):
        return parse((load_config().get("online") or {}).get("names") or [])
    return []


def tell(words: list[Word]) -> None:
    """Says the words, a sentence or a stretch between two silences at a time."""
    from .ownwords import spelt
    words = [(str(w), a, b) for w, a, b in spelt(words, names())]
    line: list[Word] = []
    for word in words:
        if line and (word[1] - line[-1][2] > APART or re.search(r"[.?!]$", line[-1][0])):
            say(words=[[w, round(a, 3), round(b, 3), 1] for w, a, b in line])
            line = []
        line.append(word)
    if line:
        say(words=[[w, round(a, 3), round(b, 3), 1] for w, a, b in line])


def pause_in(samples: Any) -> int:
    """The middle of the quietest quarter of a second in the last part of a piece: where to cut it, so that no word is split."""
    import numpy as np
    frame = RATE // 50
    begin = max(0, len(samples) - LOOK_BACK * RATE)
    count = (len(samples) - begin) // frame
    if count < 13:
        return len(samples)
    level = np.abs(samples[begin:begin + count * frame].astype(np.float32)).reshape(count, frame).mean(axis=1)
    smooth = np.convolve(level, np.ones(13) / 13, mode="valid")
    # The last of equally quiet ones, or a silent file would be cut into short pieces
    lowest = len(smooth) - 1 - int(smooth[::-1].argmin())
    return begin + int((lowest + 6.5) * frame)


def accurate(pieces: Callable[[int], Iterator[bytes]]) -> None:
    import numpy as np
    folder = parakeet()
    if not can_be_accurate() or not folder.is_dir():
        raise Wrong("the accurate engine isn't on this computer yet")
    import sherpa_onnx
    names = {part: str(folder / f"{part}.int8.onnx") for part in ("encoder", "decoder", "joiner")}
    recogniser = sherpa_onnx.OfflineRecognizer.from_transducer(**names, tokens=str(folder / "tokens.txt"), model_type="nemo_transducer",
                                                               num_threads=max(1, min(4, (os.cpu_count() or 2) - 1)))
    held = np.zeros(0, dtype="<i2")
    done = 0        # samples before what is held

    def heard(samples: Any) -> None:
        if len(samples) < RATE // 10 or np.abs(samples.astype(np.int32)).max() <= SILENT:
            return
        stream = recogniser.create_stream()
        stream.accept_waveform(RATE, samples.astype(np.float32) / 32768)
        recogniser.decode_stream(stream)
        result = stream.result
        tell(words_of(list(result.tokens), list(result.timestamps), list(getattr(result, "durations", None) or []), done / RATE))

    for data in pieces(PIECE * 10):
        held = np.concatenate([held, np.frombuffer(data[:len(data) // 2 * 2], dtype="<i2")])
        while len(held) >= AT_MOST * RATE:
            cut = pause_in(held[:AT_MOST * RATE])
            heard(held[:cut])
            held, done = held[cut:], done + cut
            say(at=round(done / RATE, 1))
    heard(held)


def get_accurate() -> None:
    """Downloads its model. All of it is there afterwards, or nothing."""
    folder = parakeet()
    if not can_be_accurate():
        raise Wrong("this PiPrompter can't use the accurate engine")
    if folder.is_dir():
        return
    folder.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder.parent).free < PARAKEET_MB * 4_000_000:
        raise Wrong("there isn't enough space: it needs 2 GB while it is put in place")
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix="getting-") as tmp:
        packed, summed, got, told = Path(tmp) / "model.tar.bz2", hashlib.sha256(), 0, 0.0
        try:
            with urllib.request.urlopen(PARAKEET_URL, timeout=30) as reply, packed.open("wb") as out:     # noqa: S310 - https, above
                size = int(reply.headers.get("Content-Length") or PARAKEET_MB * 1_000_000)
                while data := reply.read(1 << 20):
                    out.write(data)
                    summed.update(data)
                    got += len(data)
                    if got / size - told >= 0.01:
                        told = got / size
                        say(part=round(min(told, 1) * 0.9, 3))          # the rest is unpacking
        except OSError as e:
            raise Wrong("the download stopped. Is this computer online?") from e
        if summed.hexdigest() != PARAKEET_SUM:
            raise Wrong("what was downloaded isn't what it should be, so it wasn't kept")
        with tarfile.open(packed) as tar:
            tar.extractall(tmp, filter="data")
        os.replace(Path(tmp) / PARAKEET, folder)


# ----------------------------------------------------------------- online

def online(pieces: Callable[[int], Iterator[bytes]]) -> None:
    from . import online as service
    from .config import load_config
    key = service.load_key()
    if not key:
        raise Wrong("there is no AssemblyAI key on this computer. Add one in PiPrompter's settings")
    recording = service.wav_bytes(b"".join(pieces(PIECE)), RATE)
    region = (load_config().get("online") or {}).get("region")
    client = service.AssemblyAI(key, service.HOSTS.get(region, service.HOSTS["us"]))

    async def ask() -> list[Any]:
        asking = asyncio.ensure_future(client.transcribe(recording, names()))
        loop = asyncio.get_running_loop()

        def until_closed() -> None:
            with contextlib.suppress(OSError, ValueError, RuntimeError):
                while sys.stdin and sys.stdin.buffer.read(1):
                    pass
                loop.call_soon_threadsafe(asking.cancel)
        threading.Thread(target=until_closed, daemon=True).start()
        return (await asking)[1]
    try:
        tell([(text, start / 1000, end / 1000) for text, start, end in asyncio.run(ask())])
    except asyncio.CancelledError:
        raise Wrong("stopped") from None
    except (service.Refused, service.Unreachable) as e:
        raise Wrong(f"AssemblyAI didn't do it: {e}") from e


ENGINES: dict[str, Callable[[Callable[[int], Iterator[bytes]]], None]] = {"quick": quick, "accurate": accurate, "online": online}


def engines() -> list[dict[str, Any]]:
    """The ones this PiPrompter can use, and whether each is ready."""
    from . import online as service
    out: list[dict[str, Any]] = [{"id": "quick", "ready": best_model() is not None}]
    if can_be_accurate():
        out.append({"id": "accurate", "ready": parakeet().is_dir(), "mb": PARAKEET_MB})
    return [*out, {"id": "online", "ready": service.key_saved()}]


def hear(path: Path, engine: str = "") -> None:
    """Says what is said in it."""
    engine = engine or ("accurate" if can_be_accurate() and parakeet().is_dir() else "quick")
    if engine not in ENGINES:
        raise Wrong(f"there is no engine called {engine}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise Wrong("ffmpeg isn't on this computer")
    if not path.is_file():
        raise Wrong("the file isn't there")
    say(seconds=round(length(ffmpeg, path), 2), engine=engine)
    ENGINES[engine](lambda size: sound(ffmpeg, path, size))


def main(args: list[str] | None = None) -> int:
    asked = sys.argv[1:] if args is None else args
    try:
        if asked[:1] == ["--engines"]:
            say(engines=engines())
            return 0
        if asked == ["--get", "accurate"]:
            get_accurate()
        else:
            hear(Path(asked[0]), *asked[1:2])
    except OSError:                     # whoever asked has gone, or the disk has
        return 1
    except Exception as e:              # noqa: BLE001 - said to whoever started it, whatever it is
        with contextlib.suppress(OSError):
            say(error=" ".join(str(e).split()) or type(e).__name__)
        return 1
    say(done=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
