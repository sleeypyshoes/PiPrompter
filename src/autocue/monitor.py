"""
Where the prompter's sound goes, and hearing the mic live.

Sound out: what the prompter plays (a take heard back on the review pane,
and the mic when it is monitored here) goes to one output: the headphone
socket, a screen by HDMI, a USB sound device, or a Bluetooth speaker or
headset (by bluez-alsa). The choice is written to ``~/.asoundrc`` as ALSA's
default for playing, so Chromium, which plays the takes, follows it.
Recording is not touched: the mic is opened by its name, not as the default.

Monitoring on the Pi: the mic's sound as it comes (16 kHz mono, as the
recogniser has it) goes to aplay, with a short buffer, on the output chosen.
If aplay falls behind, sound is skipped rather than let the delay grow.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ASOUND = Path("/proc/asound")
ASOUNDRC = Path.home() / ".asoundrc"
MARK = "# Written by autocue"
AHEAD = 0.35            # the most sound, in seconds, let wait in front of aplay before some is skipped


def cards(root: Path = ASOUND) -> list[dict[str, str]]:
    """The sound cards that can play: [{id, name, pcm}]."""
    try:
        text = (root / "cards").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found = []
    for m in re.finditer(r"^\s*(\d+) \[(\S+)\s*\]: \S+ - (.+)$", text, re.M):
        number, ident, long_name = m.group(1), m.group(2), m.group(3).strip()
        if not any((root / f"card{number}").glob("pcm*p")):
            continue        # a mic with no socket to listen on
        if ident == "Headphones":
            name = "Headphone socket on the Pi"
        elif ident.startswith("vc4hdmi"):
            name = f"Screen, by HDMI {int(ident[7:] or 0) + 1}"
        else:
            name = f"USB: {long_name}"
        found.append({"id": f"card:{ident}", "name": name, "pcm": f"default:CARD={ident}"})
    return found


def bluetooth_sinks(text: str | None = None) -> set[str]:
    """Addresses of the Bluetooth speakers and headsets connected now that can be played to."""
    if text is None:
        if not shutil.which("bluealsa-cli"):
            return set()
        import subprocess
        try:
            text = subprocess.run(["bluealsa-cli", "list-pcms"], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return set()
    return {m.group(1).replace("_", ":") for m in
            re.finditer(r"/dev_((?:[0-9A-F]{2}_){5}[0-9A-F]{2})/a2dpsrc/sink", text)}


def outputs(paired: list[dict[str, Any]], sinks: set[str] | None = None,
            root: Path = ASOUND) -> list[dict[str, Any]]:
    """Every output that can be chosen: the cards, then each paired speaker or headset (ready when connected)."""
    sinks = bluetooth_sinks() if sinks is None else sinks
    found: list[dict[str, Any]] = [{**c, "ready": True} for c in cards(root)]
    for p in paired:
        if p.get("kind") in ("Speaker", "Headset", "Headphones"):
            address = p["address"]
            found.append({"id": f"bt:{address}", "name": p["name"], "ready": address in sinks,
                          "pcm": f"bluealsa:DEV={address},PROFILE=a2dp"})
    return found


def asoundrc_text(pcm: str) -> str:
    return (f"{MARK} (Sound out, under Devices). Delete it to go back to the Pi's own choice.\n"
            "pcm.!default {\n"
            "    type asym\n"
            f'    playback.pcm {{ type plug slave.pcm "{pcm}" }}\n'
            '    capture.pcm "sysdefault"\n'
            "}\n")


def write_default(pcm: str, path: Path = ASOUNDRC) -> str:
    """Make pcm ALSA's default for playing ("" for the Pi's own choice). Returns "" or what went wrong."""
    try:
        if path.exists() and MARK not in path.read_text(encoding="utf-8", errors="replace"):
            return "~/.asoundrc was written by hand, so it is left alone"
        if not pcm:
            path.unlink(missing_ok=True)
        else:
            path.write_text(asoundrc_text(pcm), encoding="utf-8")
    except OSError as e:
        return f"Couldn't write ~/.asoundrc: {e}"
    return ""


class Monitor:
    """The mic, live, through the prompter's own sound out."""

    def __init__(self, listeners: set[asyncio.Queue[bytes]], rate: Callable[[], int],
                 keep_open: Callable[[], None]) -> None:
        self.listeners = listeners          # the server's: what the mic hears is put in each
        self.rate = rate
        self.keep_open = keep_open          # keeps the mic open while nothing is being read
        self.tool = "aplay"
        self.on = False
        self.pcm = ""
        self.volume = 100                   # per cent
        self.problem = ""
        self._task: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(6)

    def state(self) -> dict[str, Any]:
        return {"on": self.on, "volume": self.volume, "problem": self.problem}

    def start(self, pcm: str) -> None:
        self.pcm = pcm
        if self.on:
            self.stop()
        self.on = True
        self.problem = ""
        self._queue = asyncio.Queue(6)
        self.listeners.add(self._queue)
        self._task = asyncio.ensure_future(self._run())

    def stop(self) -> None:
        self.on = False
        self.listeners.discard(self._queue)
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def louder(self, chunk: bytes) -> bytes:
        if self.volume == 100 or not chunk:
            return chunk
        import numpy as np
        samples = np.frombuffer(chunk[:len(chunk) - len(chunk) % 2], dtype="<i2").astype(np.float32)
        return np.clip(samples * (self.volume / 100), -32768, 32767).astype("<i2").tobytes()

    async def _open(self, rate: int) -> asyncio.subprocess.Process | None:
        try:
            return await asyncio.create_subprocess_exec(
                self.tool, "-q", "-D", self.pcm or "default", "-t", "raw", "-f", "S16_LE", "-c", "1",
                "-r", str(rate), "--buffer-time=150000", "--period-time=30000", "-",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        except OSError as e:
            self.problem = f"Couldn't play: {e}"
            return None

    async def _run(self) -> None:
        child: asyncio.subprocess.Process | None = None
        rate = 0
        began = sent = 0.0          # when aplay was opened; seconds of sound written to it since
        retry = 0.0
        try:
            while self.on:
                self.keep_open()
                try:
                    chunk = await asyncio.wait_for(self._queue.get(), 0.5)
                except asyncio.TimeoutError:
                    continue
                now = time.monotonic()
                if child is not None and (child.returncode is not None or rate != self.rate()):
                    await self._close(child)
                    child = None
                if child is None:
                    if now < retry:
                        continue
                    rate = self.rate()
                    child = await self._open(rate)
                    if child is None:
                        retry = now + 3.0
                        continue
                    began, sent = now, 0.0
                seconds = len(chunk) / 2 / rate
                # aplay plays at its own pace: sound it has not caught up with is skipped, so the delay stays short
                if sent - (now - began) > AHEAD:
                    continue
                try:
                    assert child.stdin is not None
                    child.stdin.write(self.louder(chunk))
                    await asyncio.wait_for(child.stdin.drain(), 1.0)
                    sent = max(sent, now - began) + seconds
                    self.problem = ""
                except (OSError, asyncio.TimeoutError, ConnectionError):
                    said = b""
                    if child.stderr is not None:
                        with contextlib.suppress(asyncio.TimeoutError, OSError):
                            said = await asyncio.wait_for(child.stderr.read(400), 0.5)
                    self.problem = "Couldn't play to it. Is it connected?" + (
                        f" ({said.decode('utf-8', 'replace').strip().splitlines()[-1]})" if said.strip() else "")
                    await self._close(child)
                    child = None
                    retry = time.monotonic() + 3.0
        finally:
            if child is not None:
                await self._close(child)

    async def _close(self, child: asyncio.subprocess.Process) -> None:
        if child.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                child.kill()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(child.wait(), 2)
