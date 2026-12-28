"""
The online transcript (optional): an accurate account of what was said on
each take, ad-libs included, from a speech-to-text service that hears the
take's audio. Good enough for subtitles, which the Pi's own rough recogniser
is not.

Everything else works without it. With no key, no internet or the switch
off, takes keep the rough words from the Pi (or none) and nothing waits.

The service is AssemblyAI, over plain HTTPS (aiohttp, which autocue already
needs: nothing extra to install). For each take: upload the audio, ask for a
transcript, poll until it is done, then delete it from their servers. Their
API, as documented on 2026-12-03:

    POST   {host}/v2/upload            raw bytes         -> {"upload_url": ...}
    POST   {host}/v2/transcript        JSON              -> {"id": ..., "status": ...}
    GET    {host}/v2/transcript/{id}                     -> status queued,
                     processing, completed or error; text; words[{text,
                     start, end}] in milliseconds
    DELETE {host}/v2/transcript/{id}   removes the transcript and the upload

The key goes in the `authorization` header as it is (no "Bearer"). It is kept
in ~/.autocue-speech-key (mode 600) and never sent to a browser.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import math
import os
import sys
import time
import wave
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import ownwords

KEY_FILE = Path.home() / ".autocue-speech-key"
HOSTS = {"us": "https://api.assemblyai.com", "eu": "https://api.eu.assemblyai.com"}
# The most accurate first; the service falls back to the second for a
# language the first doesn't cover
MODELS = ["assemblyai-stt-3-7", "universal-2"]
LANGUAGE = "en_uk"
TAPE_SECONDS = 300.0        # audio kept, for cutting takes out of
QUIET_FRAMES = 6            # 20 ms frames: a pause is at least this long
MIN_CLIP = 0.3              # seconds: the service refuses under 0.16
POLL = 2.0                  # seconds between asking whether it is done
PATIENCE = 180.0            # seconds to wait for one transcript
RETRY = (5.0, 15.0, 30.0, 60.0)     # seconds between tries with no internet
MAX_AGE = 1800.0            # seconds a take waits for the internet to come back
MAX_WAITING_BYTES = 100_000_000     # of audio held for takes still waiting
AT_ONCE = 3                 # takes in flight (a free account allows 5)
MAX_TERMS = 100

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "region": "us",         # where the audio is processed: us or eu
    "names": [],            # to be spelt just so, whichever engine it is (ownwords.py)
}

Word = tuple[str, int, int]                     # text, start ms, end ms (from the clip's start)
Result = tuple[str, list[Word]] | None          # None: it could not be done
Done = Callable[[Result], Awaitable[None]]
Notify = Callable[[dict[str, Any]], Awaitable[None]]


class Refused(Exception):
    """The service will not do it, and trying again won't help (bad key, no credit)."""


class Unreachable(Exception):
    """No answer, or a busy one: worth trying again."""


# ------------------------------------------------------------------ the key

def key_saved(path: Path = KEY_FILE) -> bool:
    return load_key(path) is not None


def load_key(path: Path = KEY_FILE) -> str | None:
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return key or None


def save_key(key: str, path: Path = KEY_FILE) -> None:
    """Raises ValueError if it doesn't look like a key."""
    key = key.strip()
    if not 20 <= len(key) <= 200 or not key.isascii() or any(c.isspace() for c in key):
        raise ValueError("That doesn't look like an API key")
    # Made private from the start, not after the key is in it
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(key)
    if not sys.platform.startswith("win"):
        os.chmod(path, 0o600)


def delete_key(path: Path = KEY_FILE) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


# ----------------------------------------------------------------- the tape

class Tape:
    """The last few minutes of microphone audio (16-bit mono), to cut takes out of."""

    def __init__(self, keep: float = TAPE_SECONDS) -> None:
        self.keep = keep
        self.sample_rate = 16000
        self._chunks: deque[tuple[float, bytes]] = deque()   # (when it ended, audio)

    def add(self, audio: bytes, arrived: float, sample_rate: int = 16000) -> None:
        if sample_rate != self.sample_rate:
            self._chunks.clear()
            self.sample_rate = sample_rate
        self._chunks.append((arrived, audio))
        while self._chunks and self._chunks[0][0] < arrived - self.keep:
            self._chunks.popleft()

    def clear(self) -> None:
        self._chunks.clear()

    def cut(self, start: float, end: float) -> tuple[bytes, float]:
        """The audio between two moments, and the moment its first sample was heard."""
        rate = self.sample_rate
        parts: list[bytes] = []
        first: float | None = None
        for arrived, audio in self._chunks:
            samples = len(audio) // 2
            begin = arrived - samples / rate
            if arrived <= start or begin >= end:
                continue
            a = max(0, int((start - begin) * rate))
            b = min(samples, math.ceil((end - begin) * rate))
            if b > a:
                if first is None:
                    first = begin + a / rate
                parts.append(audio[a * 2:b * 2])
        return b"".join(parts), start if first is None else first


    def quiet(self, start: float, end: float) -> float | None:
        """
        The middle of the quietest stretch between two moments: the place
        to cut between one take and the next, so no word is split or sent
        twice. None if there is too little audio there to tell.
        """
        import numpy as np
        audio, first = self.cut(start, end)
        frame = self.sample_rate // 50                  # 20 ms
        count = len(audio) // 2 // frame
        if count < QUIET_FRAMES * 2:
            return None
        samples = np.frombuffer(audio, dtype="<i2", count=count * frame).astype(np.float32)
        level = np.abs(samples).reshape(count, frame).mean(axis=1)
        # A pause, not the gap inside a word: the quietest 120 ms
        smooth = np.convolve(level, np.ones(QUIET_FRAMES) / QUIET_FRAMES, mode="valid")
        lowest = int(smooth.argmin())
        still = smooth <= smooth[lowest] * 2 + 1
        a = b = lowest
        while a > 0 and still[a - 1]:
            a -= 1
        while b < len(smooth) - 1 and still[b + 1]:
            b += 1
        return first + ((a + b) / 2 + QUIET_FRAMES / 2) * frame / self.sample_rate


def wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return out.getvalue()


# -------------------------------------------------------------- the service

class AssemblyAI:
    def __init__(self, key: str, host: str = HOSTS["us"], poll: float = POLL,
                 patience: float = PATIENCE) -> None:
        self.key = key
        self.host = host.rstrip("/")
        self.poll = poll
        self.patience = patience

    async def transcribe(self, wav: bytes, terms: list[str]) -> tuple[str, list[Word]]:
        """Raises Refused or Unreachable."""
        import aiohttp
        # A take is a few seconds of sound; a freestyle shoot's whole mic track can be half an hour
        # (32 kB a second at 16 kHz), which takes longer to send and to transcribe
        seconds = len(wav) / 32000
        timeout = aiohttp.ClientTimeout(total=60 + seconds / 5)
        patience = max(self.patience, seconds / 2)
        try:
            async with aiohttp.ClientSession(
                    timeout=timeout, headers={"authorization": self.key}) as http:
                uploaded = await self._call(http.post(
                    f"{self.host}/v2/upload", data=wav,
                    headers={"Content-Type": "application/octet-stream"}))
                body: dict[str, Any] = {"audio_url": uploaded.get("upload_url"),
                                        "language_code": LANGUAGE, "speech_models": MODELS}
                if terms:
                    body["keyterms_prompt"] = terms
                job = await self._call(http.post(f"{self.host}/v2/transcript", json=body))
                url = f"{self.host}/v2/transcript/{job.get('id')}"
                try:
                    waited = 0.0
                    while job.get("status") in ("queued", "processing"):
                        if waited >= patience:
                            raise Unreachable("it is taking too long")
                        await asyncio.sleep(self.poll)
                        waited += self.poll
                        job = await self._call(http.get(url))
                    if job.get("status") != "completed":
                        raise Refused(str(job.get("error") or "the transcript failed"))
                    words = [(str(w.get("text", "")), int(w.get("start", 0)), int(w.get("end", 0)))
                             for w in job.get("words") or [] if w.get("text")]
                    return str(job.get("text") or ""), words
                finally:
                    # Don't leave the recording on their servers: this removes
                    # the transcript and the uploaded audio
                    with contextlib.suppress(Refused, Unreachable, asyncio.CancelledError):
                        await asyncio.shield(self._call(http.delete(url)))
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise Unreachable(type(e).__name__) from e

    @staticmethod
    async def _call(request: Any) -> dict[str, Any]:
        async with request as response:
            if response.status == 200:
                data = await response.json(content_type=None)
                return data if isinstance(data, dict) else {}
            try:
                problem = (await response.json(content_type=None)).get("error", "")
            except Exception:  # noqa: BLE001 - some errors come as plain text
                problem = ""
            problem = str(problem)[:160] or f"error {response.status}"
            if response.status in (429, 500, 502, 503, 504):
                raise Unreachable(problem)
            if response.status == 401:
                raise Refused("the key was refused")
            raise Refused(problem)


# ------------------------------------------------------------------- online

class Online:
    """
    Args:
        notify: sends a message to every screen
        make_client: (key, host) -> something with transcribe(wav, terms)
    """

    def __init__(self, notify: Notify, key_file: Path = KEY_FILE,
                 make_client: Callable[[str, str], Any] | None = None,
                 retry: tuple[float, ...] = RETRY, max_age: float = MAX_AGE,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.notify = notify
        self.key_file = key_file
        self.make_client = make_client or (lambda key, host: AssemblyAI(key, host))
        self.retry = retry
        self.max_age = max_age
        self.clock = clock
        self.settings: dict[str, Any] = dict(DEFAULTS)
        self.tape = Tape()
        self.problem = ""           # why the last try failed ("" = it worked)
        self.offline = False
        self.waiting = 0
        self._bytes = 0
        self._has_key = key_saved(key_file)     # asked many times a second: not read each time
        self._gate: asyncio.Semaphore | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    def configure(self, settings: dict[str, Any] | None) -> None:
        merged = dict(DEFAULTS)
        merged.update({k: v for k, v in (settings or {}).items() if k in DEFAULTS})
        if merged["region"] not in HOSTS:
            merged["region"] = "us"
        merged["enabled"] = bool(merged["enabled"])
        try:
            merged["names"] = ownwords.parse(merged["names"])
        except ValueError:
            merged["names"] = []
        self.settings = merged
        self._has_key = key_saved(self.key_file)
        if not self.active:
            self.tape.clear()

    @property
    def active(self) -> bool:
        return bool(self.settings["enabled"]) and self._has_key

    @property
    def status(self) -> str:
        if not self.settings["enabled"]:
            return "off"
        if not self._has_key:
            return "no key"
        if self.problem:
            return "offline" if self.offline else "error"
        return "ready"

    def state(self) -> dict[str, Any]:
        """For the settings screen. Never includes the key."""
        return {**self.settings, "keySaved": self._has_key, "status": self.status,
                "detail": self.problem, "waiting": self.waiting, "service": "AssemblyAI"}

    def key_changed(self) -> None:
        """A key was saved or removed."""
        self._has_key = key_saved(self.key_file)
        self.problem, self.offline = "", False
        if not self.active:
            self.tape.clear()

    async def _tell(self) -> None:
        await self.notify({"type": "online_state", **self.state()})

    def submit(self, pcm: bytes, sample_rate: int, terms: list[str], done: Done) -> bool:
        """Queue a take's audio. `terms`: names that may be in it, beside the person's own. False if it can't be taken (off, too short, too much waiting)."""
        key = load_key(self.key_file) if self.settings["enabled"] else None
        if (key is None or len(pcm) < MIN_CLIP * sample_rate * 2
                or self._bytes + len(pcm) > MAX_WAITING_BYTES):
            return False
        self.waiting += 1
        self._bytes += len(pcm)
        task = asyncio.ensure_future(self._run(
            key, wav_bytes(pcm, sample_rate), len(pcm), list(dict.fromkeys([*self.settings["names"], *terms]))[:MAX_TERMS], done))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _run(self, key: str, wav: bytes, size: int, terms: list[str], done: Done) -> None:
        if self._gate is None:
            self._gate = asyncio.Semaphore(AT_ONCE)
        began = self.clock()
        result: Result = None
        try:
            await self._tell()
            tries = 0
            while True:
                try:
                    async with self._gate:
                        client = self.make_client(key, HOSTS[self.settings["region"]])
                        text, words = await client.transcribe(wav, terms)
                    right = [(str(w), a, b) for w, a, b in ownwords.spelt(words, self.settings["names"])]
                    result = (" ".join(w[0] for w in right) if right != words else text), right
                    changed = bool(self.problem)
                    self.problem, self.offline = "", False
                    if changed:
                        await self._tell()
                    break
                except Refused as e:
                    self.problem, self.offline = str(e), False
                    print(f"[ONLINE] Refused: {e}")
                    break
                except Unreachable as e:
                    self.problem, self.offline = str(e), True
                    wait = self.retry[min(tries, len(self.retry) - 1)]
                    tries += 1
                    if self.clock() - began + wait > self.max_age or not self.active:
                        print(f"[ONLINE] Gave up on a read: {e}")
                        break
                    await self._tell()
                    await asyncio.sleep(wait)
        finally:
            self.waiting -= 1
            self._bytes -= size
            try:
                await done(result)
            finally:
                await self._tell()

    async def drain(self, timeout: float = 10.0) -> None:
        """Wait for the takes in flight (tests, and a tidy stop)."""
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=timeout)
