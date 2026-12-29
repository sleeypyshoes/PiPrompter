"""
Where the prompter's sound goes, and hearing the mic live.

Sound out: what the prompter plays (a take heard back on the review pane,
and the mic when it is monitored here) goes to one output: the headphone
socket, a screen by HDMI, a USB sound device, or a Bluetooth speaker or
headset (by bluez-alsa). The choice is written to ``~/.asoundrc`` as ALSA's
default for playing, so Chromium, which plays the takes, follows it.
Recording is not touched: the mic is opened by its name, not as the default.

Bluetooth inputs: a headset, or a Bluetooth mic (a lav that pairs as a
headset), records through its call link (HFP or HSP, by bluez-alsa: 16 kHz
with mSBC, 8 kHz without). Each paired one is written to ``~/.asoundrc`` as
an input of its own (``bluetooth_mic_<address>``), so it is listed and
chosen like any other mic. While its mic is in use a headset plays by the
same call link, so it is offered as an output that way too ("as a headset").

Monitoring on the Pi: the mic's sound as it comes (16 kHz mono, as the
recogniser has it) goes to aplay, with a short buffer, on the output chosen.
On Windows and Mac, where there is no aplay, speaker.py plays it.
If it falls behind, sound is skipped rather than let the delay grow.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import speaker

ASOUND = Path("/proc/asound")
ASOUNDRC = Path.home() / ".asoundrc"
MARK = "# Written by autocue"
STEADY = 48000          # a Bluetooth headset is always played to at this rate, in stereo: see Monitor._steady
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


AUDIO_KINDS = ("Speaker", "Headset", "Headphones")     # paired devices that may play or record sound
MIC_PREFIX = "bluetooth_mic_"


def bluetooth_links(text: str | None = None) -> dict[str, set[str]]:
    """
    What each connected Bluetooth device can do now, by bluez-alsa:
    {address: {"play", "call-play", "call-record"}}. "play" is music
    quality (A2DP); the call link (HFP or HSP) plays and records at once.
    """
    if text is None:
        if not shutil.which("bluealsa-cli"):
            return {}
        import subprocess
        try:
            text = subprocess.run(["bluealsa-cli", "list-pcms"], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
    links: dict[str, set[str]] = {}
    for m in re.finditer(r"/dev_((?:[0-9A-F]{2}_){5}[0-9A-F]{2})/(a2dpsrc|hfpag|hspag)/(sink|source)", text):
        address = m.group(1).replace("_", ":")
        what = "play" if m.group(2) == "a2dpsrc" else "call-play" if m.group(3) == "sink" else "call-record"
        if m.group(2) == "a2dpsrc" and m.group(3) != "sink":
            continue
        links.setdefault(address, set()).add(what)
    return links


def bluetooth_sinks(text: str | None = None) -> set[str]:
    """Addresses of the Bluetooth speakers and headsets connected now that can be played to at music quality."""
    return {a for a, can in bluetooth_links(text).items() if "play" in can}


def mic_pcm(address: str) -> str:
    """The input a paired Bluetooth device's mic is listed as."""
    return MIC_PREFIX + address.replace(":", "")


def outputs(paired: list[dict[str, Any]], links: dict[str, set[str]] | set[str] | None = None,
            root: Path = ASOUND) -> list[dict[str, Any]]:
    """
    Every output that can be chosen: the cards, then each paired speaker
    or headset, at music quality and as a headset (its mic in use at the
    same time). Ready when connected that way.
    """
    links = bluetooth_links() if links is None else links
    if isinstance(links, set):         # addresses that can play at music quality
        links = {a: {"play"} for a in links}
    found: list[dict[str, Any]] = [{**c, "ready": True} for c in cards(root)]
    for p in paired:
        if p.get("kind") in AUDIO_KINDS:
            address, can = p["address"], links.get(p["address"], set())
            found.append({"id": f"bt:{address}", "name": p["name"], "ready": "play" in can,
                          "pcm": f"bluealsa:DEV={address},PROFILE=a2dp"})
            found.append({"id": f"btcall:{address}", "name": f"{p['name']}, as a headset (with its mic in use)",
                          "ready": "call-play" in can, "pcm": f"bluealsa:DEV={address},PROFILE=sco"})
    return found


def playing_to(chosen: str, found: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    The output sound really goes to. The one chosen, unless it is a
    Bluetooth one that is not connected, or nothing was chosen: then the
    first paired speaker or headset connected at music quality, as a phone
    does. A card (the headphone socket, HDMI, USB) chosen on purpose is
    kept. None: the Pi's own choice.
    """
    by_id = {o["id"]: o for o in found}
    pick = by_id.get(chosen)
    if pick and (pick["ready"] or not chosen.startswith("bt")):
        return pick
    if chosen and not chosen.startswith("bt") and pick is None:
        return None                         # a card that has gone: the Pi's own choice, not a stranger's speaker
    return next((o for o in found if o["id"].startswith("bt:") and o["ready"]), pick)


def inputs(paired: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The Bluetooth mics that can be recorded from: each paired headset, speaker with a mic, or Bluetooth mic."""
    return [{"name": mic_pcm(p["address"]), "label": f"Bluetooth: {p['name']}",
             "pcm": f"bluealsa:DEV={p['address']},PROFILE=sco"}
            for p in paired if p.get("kind") in AUDIO_KINDS]


OWN_MIC = "This phone's microphone"      # what the phone app calls it, on a tablet too: the name it is remembered by


# USB adapters with a socket for a microphone, and none of their own, by the names they give. Only ones known for sure:
# the chips in others, such as "USB PnP Sound Device", are in real microphones too
ADAPTERS = ("USB Advanced Audio Device",)
ADAPTER = "Mic socket on the USB adapter"


def label(name: str, paired: list[dict[str, Any]]) -> str:
    """How an input is shown: a Bluetooth mic by its device's name, a phone's or tablet's own by what it is, a USB adapter
    as the socket it is, any other as it is."""
    if any(a in name for a in ADAPTERS):
        return ADAPTER
    if name == OWN_MIC:
        return f"This {os.environ.get('GORILLAGEAR_DEVICE', '').strip() or 'phone'}'s microphone"
    for mic in inputs(paired):
        if mic["name"] == name:
            return mic["label"]
    return name


def is_music(pcm: str) -> bool:
    """Whether an output is a Bluetooth one at music quality (A2DP)."""
    return pcm.startswith("bluealsa:") and "PROFILE=a2dp" in pcm


def asoundrc_text(pcm: str, mics: list[dict[str, str]] | None = None) -> str:
    text = f"{MARK} (Sound out and Bluetooth mics). Delete it to go back to the Pi's own choice.\n"
    if pcm:
        # A headset at music quality in one form only, whatever is played: asked for another, bluez-alsa takes its
        # link down and up again, and a few of those close together crash the Pi's Bluetooth (22 Dec 2026)
        slave = f'slave {{ pcm "{pcm}" rate {STEADY} channels 2 }}' if is_music(pcm) else f'slave.pcm "{pcm}"'
        text += ("pcm.!default {\n"
                 "    type asym\n"
                 f'    playback.pcm {{ type plug {slave} }}\n'
                 '    capture.pcm "sysdefault"\n'
                 "}\n")
    for mic in mics or []:
        text += (f"pcm.{mic['name']} {{\n"
                 f'    type plug slave.pcm "{mic["pcm"]}"\n'
                 f'    hint {{ show on description "{mic["label"].replace(chr(34), "")}" }}\n'
                 "}\n")
    return text


def write_default(pcm: str, mics: list[dict[str, str]] | None = None, path: Path | None = None) -> str:
    """
    Make pcm ALSA's default for playing ("" for the Pi's own choice), and
    list each Bluetooth mic as an input. Returns "" or what went wrong.
    """
    path = ASOUNDRC if path is None else path      # looked up here, so the tests can move it
    try:
        if path.exists() and MARK not in path.read_text(encoding="utf-8", errors="replace"):
            return "~/.asoundrc was written by hand, so it is left alone"
        if not pcm and not mics:
            path.unlink(missing_ok=True)
            return ""
        text = asoundrc_text(pcm, mics)
        if not path.exists() or path.read_text(encoding="utf-8", errors="replace") != text:
            path.write_text(text, encoding="utf-8")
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
        self._last = 0.0                    # the newest sample passed on, and how far past it the next one is
        self._past = 1.0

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

    def _steady(self, chunk: bytes, rate: int) -> bytes:
        """
        The mic's sound at 48 kHz in stereo, whatever rate it comes at. The
        mic's rate changes as it is opened, and following it with a headset
        made its link again each time, which can crash the Pi's Bluetooth.
        """
        import numpy as np
        x = np.frombuffer(chunk[:len(chunk) - len(chunk) % 2], dtype="<i2").astype(np.float64)
        if not len(x):
            return b""
        x = np.concatenate([[self._last], x])
        step, end = rate / STEADY, len(x) - 1
        at = self._past + step * np.arange(max(0, int(np.floor((end - self._past) / step + 1e-9)) + 1))
        self._past = (at[-1] + step if len(at) else self._past) - end
        self._last = float(x[-1])
        return np.repeat(np.rint(np.interp(at, np.arange(len(x)), x)).astype("<i2"), 2).tobytes()

    async def _open(self, rate: int) -> asyncio.subprocess.Process | None:
        channels = 1
        if is_music(self.pcm):
            rate, channels = STEADY, 2
        try:
            if self.tool == "aplay" and speaker.needed():
                return await self._open_ours(rate)
            return await asyncio.create_subprocess_exec(
                self.tool, "-q", "-D", self.pcm or "default", "-t", "raw", "-f", "S16_LE", "-c", str(channels),
                "-r", str(rate), "--buffer-time=150000", "--period-time=30000", "-",
                # Not kept: bluez-alsa's plugin writes a line each time playing pauses, which, unread, would fill
                # the pipe and stop aplay
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        except OSError as e:
            self.problem = f"Couldn't play: {e}"
            return None

    async def _open_ours(self, rate: int) -> asyncio.subprocess.Process | None:
        """speaker.py, once it can be heard. What the mic heard while it started is dropped, or it would stay that far behind."""
        child = await asyncio.create_subprocess_exec(
            *speaker.command(rate, delay=0.15),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        assert child.stdout is not None
        wrong = "it took too long to start"
        try:
            with contextlib.suppress(asyncio.TimeoutError):
                wrong = speaker.said(await asyncio.wait_for(child.stdout.readline(), speaker.PATIENCE))
        except asyncio.CancelledError:      # turned off meanwhile
            await self._close(child)
            raise
        if wrong:
            self.problem = f"Couldn't play: {wrong}"
            await self._close(child)
            return None
        while not self._queue.empty():
            self._queue.get_nowait()
        return child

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
                if child is not None and (child.returncode is not None or (rate != self.rate() and not is_music(self.pcm))):
                    await self._close(child)
                    child = None
                if child is None:
                    if now < retry:
                        continue
                    rate = self.rate()
                    child = await self._open(rate)
                    if child is None:
                        retry = time.monotonic() + 3.0
                        continue
                    began = now = time.monotonic()
                    sent = 0.0
                rate = self.rate()
                seconds = len(chunk) / 2 / rate
                # aplay plays at its own pace: sound it has not caught up with is skipped, so the delay stays short
                if sent - (now - began) > AHEAD:
                    continue
                try:
                    assert child.stdin is not None
                    chunk = self.louder(chunk)
                    child.stdin.write(self._steady(chunk, rate) if is_music(self.pcm) else chunk)
                    await asyncio.wait_for(child.stdin.drain(), 1.0)
                    sent = max(sent, now - began) + seconds
                    self.problem = ""
                except (OSError, asyncio.TimeoutError, ConnectionError):
                    self.problem = "Couldn't play to it. Is it connected?"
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
