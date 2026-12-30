"""
The Sound page: the microphone, the headphones, and a test of both
before a read (asked for on 2026-12-22: "a big page where you set up all
your sound properly").

One page for the prompter and the remote. What it shows is `state()`, and
every button on it is a `do()`. The live level is not here: the page asks
`/level` for it, many times a second.

Nothing here touches a recording. The microphone, its input level and its
gain stay as they are from Start to Stop. An unplugged microphone is
said, and never swapped for another.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from . import monitor, speaker
from .audio import base_name, find_input, input_devices
from .config import load_config, save_config
from .mixer import Mixer
from .monitor import AUDIO_KINDS, playing_to
from .monitor import label as input_label
from .monitor import outputs as sound_outputs
from .soundcheck import GOOD

if TYPE_CHECKING:
    from .server import WebServer

FIRST_LEVEL = 30        # per cent: an output used here for the first time is turned down to this
STEP, PAUSE = 10, 0.12  # turned up no faster than this many per cent at a time, with a moment between
STAYS = 8.0             # seconds "Hear yourself" goes on after the page was last heard from
NAME_MOST = 40
LOOK_EVERY = 4.0        # seconds between looks at the adapter's own input level

# The live level, in decibels under the loudest there is (peaks)
SILENT = -80.0          # under this is nothing at all: a mic that is switched off or muted
QUIET = -24.0           # a voice whose peaks stay under this wants turning up
LOUD = -3.0             # and over this, turning down
SPEAKING = 10.0         # a voice stands this far over the room

# An adapter with nothing in its socket: peaks of about -78 on the Pi's, and a steady hiss of -67 with its own level at 70% (29 Dec 2026).
# Both before the gain
EMPTY = -55.0           # nothing ever heard, and all of it under this: there may be no mic at all, only its hiss
HEARD = -60.0           # a word or two over this, and as far over the rest as a voice is: there is a mic, however quiet it is afterwards
NOTHING = -90.0         # under this the samples are bare zeros, which no mic gives for long: what was heard before has gone
WAITING = "Waiting for a mic"
AT_ZERO, MUTED = "Level at zero", "Muted"       # the adapter's own input level, which lets nothing through


def db(value: float) -> float:
    return round(20 * math.log10(value), 1) if value > 1e-5 else -100.0


class Ear:
    """What a person would say of the sound coming in, from the last twenty seconds of it."""

    KEPT = 20.0

    def __init__(self) -> None:
        self.heard: list[tuple[float, float]] = []      # (when, highest peak) of each tenth of a second
        self.shut = ""              # AT_ZERO or MUTED, as the adapter's own level was last seen
        self.unplugged()

    def afresh(self) -> None:
        """The same mic at another level: what it sounds like is judged again, but not whether it is there."""
        self.heard = []

    def unplugged(self) -> None:
        """Whatever is plugged in next has yet to be heard."""
        self.heard = []
        self.met = False            # something was heard since it was plugged in
        self.waiting = False        # nothing was, though it was listened to. Kept while the mic is closed

    def _meet(self, now: float, gain: float) -> None:
        if now - self.heard[0][0] < (5.0 if self.met else 2.0):
            return
        if self.met:        # the mic may have been pulled out of an adapter that stays. A blip now and then is not a mic
            self.met = sum(db(p) >= NOTHING for _, p in self.heard) > len(self.heard) / 5
        if self.met:
            return
        peaks = [db(p) - gain for _, p in self.heard]
        over = max(HEARD, float(np.percentile(peaks, 10)) + SPEAKING)      # hiss is even, however loud. A voice is not
        lately = [p > over for (at, _), p in zip(self.heard, peaks, strict=True) if now - at <= 3.0]
        self.met = sum(lately) >= max(4, len(lately) / 4)       # most of a second out of three
        self.waiting = not self.met and float(np.percentile(peaks, 90)) < EMPTY

    def note(self, now: float, peak: float, gain: float = 0.0) -> None:
        """gain: the decibels it was turned up by here, which the noise of an empty socket was too."""
        if self.heard and now - self.heard[-1][0] > 2.0:
            self.heard = []                             # it was closed, or is another mic
        if self.heard and now - self.heard[-1][0] < 0.1:
            at, was = self.heard[-1]
            self.heard[-1] = (at, max(was, peak))
        else:
            self.heard.append((now, peak))
        if now - self.heard[0][0] > self.KEPT:
            self.heard = [h for h in self.heard if now - h[0] <= self.KEPT]
        self._meet(now, gain)

    def says(self, now: float) -> dict[str, str]:
        """{state, say}: the state in a word or two, and what to do about it."""
        if not self.heard or now - self.heard[-1][0] > 2.0:
            return {"state": "", "say": ""}
        if now - self.heard[0][0] < (1.0 if self.met else 2.0):
            return {"state": "Listening", "say": ""}
        peaks = [db(p) for _, p in self.heard]
        lately = max(db(p) for at, p in self.heard if now - at <= 3.0)
        if self.shut and lately < EMPTY:            # some adapters let sound through at 0 all the same
            return {"state": self.shut, "say": "The input level inside the adapter is " + ("at 0" if self.shut == AT_ZERO else "muted")
                    + ", so nothing can be heard. Turn it up on the Sound page"}
        if self.waiting and max(peaks) > -100.0:        # not a sound at all is a mic that is off, or muted
            return {"state": WAITING, "say": "No voice heard yet. Check a microphone is plugged in, switched on and turned up, then say something"}
        if lately < SILENT:
            return {"state": "No sound", "say": "Is it switched on, or muted?"}
        if any(db(p) > LOUD for at, p in self.heard if now - at <= 3.0):
            return {"state": "Too loud", "say": "Turn the input level down"}
        room, voice = np.percentile(peaks, 10), np.percentile(peaks, 95)
        if not self.met and voice - room < SPEAKING:
            return {"state": "Listening", "say": "Say something to check the microphone"}
        if voice - room < SPEAKING or lately - room < SPEAKING:
            return {"state": "Working", "say": "Say something to check your level"}
        if voice < QUIET:
            return {"state": "Too quiet", "say": "Turn the input level up, or move closer"}
        if lately < GOOD[0]:            # never called good under the mark the page itself draws
            return {"state": "A little quiet", "say": "Turn the input level up a little, or move closer"}
        return {"state": "Working", "say": "Your level is good"}


def plain_name(name: str) -> str:
    """A device's name without its card number, or its maker's ": Audio" after it."""
    return re.sub(r":\s*(USB\s+)?Audio$", "", base_name(name), flags=re.IGNORECASE).strip() or "Microphone"


def chime(path: Path, rate: int = 48000) -> None:
    """Two soft notes, a second and a half: to hear that the headphones work."""
    import wave
    whole = np.zeros(int(rate * 1.5))
    for at, pitch in ((0.0, 523.25), (0.55, 659.25)):
        t = np.arange(int(rate * 0.8)) / rate
        note = np.sin(2 * np.pi * pitch * t) * np.exp(-3.5 * t) * np.minimum(1.0, t / 0.02) * np.minimum(1.0, (0.8 - t) / 0.05)
        start = int(at * rate)
        whole[start:start + len(note)] += 0.1 * note       # -20 dB: loud enough at any volume worth having
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(np.repeat((whole * 32767).astype("<i2"), 2).tobytes())


def raw(path: Path) -> tuple[int, int, bytes]:
    """A wav file's rate, channels and bare samples."""
    import wave
    with wave.open(str(path), "rb") as f:
        return f.getframerate(), f.getnchannels(), f.readframes(f.getnframes())


class Refused(Exception):
    """What can't be done now, said plainly."""


class SoundPage:
    def __init__(self, server: WebServer, mixer: Mixer | None = None) -> None:
        self.server = server
        self.mixer = mixer or Mixer()
        self.player = "aplay"
        self.here = 0.0                 # until when the page that asked for "Hear yourself" counts as open
        self._hand = asyncio.Lock()     # one hand on the volume at a time
        self._turning = 0               # the newest turn of the volume: an older one still rising stops
        self._playing: asyncio.subprocess.Process | None = None
        self._hushed = False            # it was stopped, not broken
        self._watch: asyncio.Task[None] | None = None
        self._looked = -100.0           # when the input level inside the adapter was last looked at
        self._looking: asyncio.Task[None] | None = None
        self.doing = ""                 # what is being done with a headset, for every screen
        self.trouble: dict[str, str] = {}       # what went wrong with it: {what, address, say}
        self.found: list[dict[str, Any]] | None = None      # the headsets showing themselves, None before looking

    # ------------------------------------------------------------ what is kept

    @staticmethod
    def kept() -> dict[str, Any]:
        found = load_config().get("sound")
        return dict(found) if isinstance(found, dict) else {}

    @staticmethod
    def keep(**what: Any) -> None:
        config = load_config()
        was = config.get("sound")
        config["sound"] = {**(was if isinstance(was, dict) else {}), **what}
        if not save_config(config):
            raise Refused("Couldn't save the settings")

    def names(self) -> dict[str, str]:
        """The user's own names for microphones, by each one's name without its card number."""
        return {str(k): str(v) for k, v in self._of(self.kept(), "names").items() if v}

    @staticmethod
    def _of(kept: dict[str, Any], what: str) -> dict[str, Any]:
        return dict(kept[what]) if isinstance(kept.get(what), dict) else {}

    # ------------------------------------------------------------ what there is

    async def _outputs(self) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        paired = await self.server._paired_sound()
        found = await asyncio.to_thread(sound_outputs, paired)
        if not found and speaker.needed():
            # Windows and Mac: where it plays, and how loud, is chosen on the computer itself
            here = {"id": "computer", "name": "This computer's sound", "pcm": "", "ready": True, "kind": "computer"}
            return [here], here
        kinds = {p["address"]: p.get("kind") for p in paired}
        for o in found:
            what, _, rest = o["id"].partition(":")
            o["kind"] = ("screen" if rest.startswith("vc4hdmi") else "socket" if rest == "Headphones" else "usb") if what == "card" \
                else "speaker" if kinds.get(rest) == "Speaker" else "headset"
        adapters = [o for o in found if o["kind"] == "usb"]
        if len(adapters) == 1:
            adapters[0]["name"] = "Socket on the USB adapter"      # its maker's name says less than where to plug in
        return found, playing_to(self.server.sound_out, found)

    def locked(self) -> str:
        """Why the microphone and its level can't be changed now, or ""."""
        if self.server.is_prompting:
            return "Locked while you read, so the recording stays even"
        if self.server.sound_check.busy():
            return "Locked while your sound is tested"
        if self.server.cameras_page.test.busy():
            return "Locked while your cameras are tested"
        return ""

    def _mics(self, paired: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str, bool]:
        """Every microphone, the one chosen, its name as the settings have it, and whether it is unplugged."""
        config, names = load_config(), self.names()
        there = input_devices()
        chosen = str(config.get("audio_device_name") or "")
        index = find_input(chosen, there) if chosen else config.get("audio_device")
        mics = []
        for d in there:
            key = base_name(d["name"])
            own = str(names.get(key) or "")
            mics.append({"index": d["index"], "device": d["name"], "key": key, "own": own, "on": d["index"] == index,
                         "name": own or plain_name(input_label(d["name"], paired))})
        return mics, next((m for m in mics if m["on"]), None), chosen, bool(chosen) and index is None

    @staticmethod
    def _card_of(device: str) -> str:
        found = re.search(r"\(hw:(\d+)", device)
        return found.group(1) if found else ""

    def _saw(self, level: dict[str, Any] | None) -> None:
        self._looked = time.monotonic()
        self.server.ear.shut = "" if level is None else MUTED if level["muted"] else AT_ZERO if level["level"] == 0 else ""

    async def look(self) -> None:
        """Whether the level inside the chosen microphone's adapter lets anything through: said with the live level."""
        self._looked = time.monotonic()
        _, mic, _, _ = self._mics([])
        card = self._card_of(mic["device"]) if mic else ""
        self._saw(await asyncio.to_thread(self.mixer.input, card) if card else None)

    def look_again(self) -> None:
        """Now and then, while a page shows the level. Never in a read, which has better things to do."""
        if time.monotonic() - self._looked > LOOK_EVERY and not self.server.is_prompting and (self._looking is None or self._looking.done()):
            self._looking = asyncio.get_running_loop().create_task(self.look())

    async def state(self) -> dict[str, Any]:
        s = self.server
        paired = await s._paired_sound()
        mics, mic, chosen, gone = self._mics(paired)        # PortAudio is only ever asked on this thread
        names = self.names()
        if gone:
            name = str(names.get(base_name(chosen)) or "") or plain_name(input_label(chosen, paired))
        elif mic is not None:
            name = mic["name"]
        else:
            name = "First one found" if mics else "None found"
        card = self._card_of(mic["device"]) if mic else ""
        level = await asyncio.to_thread(self.mixer.input, card) if card else None
        self._saw(level)
        found, now = await self._outputs()
        volume = jack = None
        if now is not None and now["id"].startswith("card:"):
            ident = now["id"][5:]
            volume = await asyncio.to_thread(self.mixer.output, ident)
            jack = await asyncio.to_thread(self.mixer.jack, ident)
        cleaning = s.cleaning.settings
        return {
            "mic": {"name": name, "plugged": bool(mics) and not gone, "chosen": bool(chosen), "good": list(GOOD),
                    "input": level["level"] if level else None, "inputMuted": bool(level and level["muted"]),
                    "gain": float(s.line_check.settings.get("gain_db") or 0.0)},
            "mics": [{k: m[k] for k in ("index", "name", "own", "on")} for m in mics],
            "out": {**self._out_says(now, volume, jack), "away": self._away(paired, found, now)},
            "bluetooth": s.bluetooth.available(), "doing": self.doing, "trouble": self.trouble, "found": self.found,
            "outs": [{"id": o["id"], "name": o["name"], "kind": o["kind"], "ready": o["ready"],
                      "on": now is not None and o["id"] == now["id"]} for o in found
                     if o["ready"] or not o["id"].startswith("btcall:")],       # "as a headset" is only of use once it is connected
            "hearing": s.monitor.on, "hearProblem": s.monitor.problem, "locked": self.locked(), "reading": s.reading(),
            "final": {"choice": "same", "name": name},
            "cleaning": {"processing": cleaning.get("processing"), "preset": cleaning.get("preset")},
        }

    def _away(self, paired: list[dict[str, Any]], found: list[dict[str, Any]], now: dict[str, Any] | None) -> dict[str, Any] | None:
        """The headset or speaker to offer to connect again: the one that dropped out, or the one chosen and not there."""
        lost = self.server.headset_lost
        address = lost or (now["id"].partition(":")[2] if now is not None and now["id"].startswith("bt") and not now["ready"] else "")
        name = next((p["name"] for p in paired if p["address"] == address), "")
        if not name or any(o["id"] == "bt:" + address and o["ready"] for o in found):
            return None
        return {"address": address, "name": name, "dropped": bool(lost)}

    # ------------------------------------------------------------ headsets, by Bluetooth

    async def _tell(self) -> None:
        await self.server.broadcast({"type": "sound_page", **await self.state()})

    def _free_to(self, doing: str) -> None:
        if not self.server.bluetooth.available():
            raise Refused("There is no Bluetooth here")
        if self.doing or self.server.bluetooth.busy:
            raise Refused("One moment: " + (self.doing or self.server.bluetooth.busy).lower())
        self.doing, self.trouble = doing, {}

    async def _known(self, address: Any) -> str:
        there = [*await self.server._paired_sound(), *(self.found or [])]
        name = next((str(p["name"]) for p in there if p["address"] == address and p.get("kind") in AUDIO_KINDS), "")
        if not name:
            raise Refused("That headset isn't known here any more")
        return name

    async def _listen_through(self, address: str, name: str) -> None:
        """Wait for its sound link, which comes a moment after the headset does, and listen through it."""
        for _ in range(self.PATIENCE):
            if address in await asyncio.to_thread(monitor.bluetooth_sinks):
                self.server.headset_lost = ""
                await self._do_out("bt:" + address)
                return
            await asyncio.sleep(self.PAUSE)
        self.trouble = {"what": "connect", "address": address, "say": f"{name} is connected, but it can't play sound yet"}

    PATIENCE, PAUSE = 20, 0.5       # looks, and seconds between them

    async def _do_connect(self, to: Any) -> None:
        """A headset or speaker paired before. The microphone in use stays as it is, whatever mic the headset has."""
        name = await self._known(to)
        self._free_to(f"Connecting to {name}")
        try:
            await self._tell()
            if await self.server.device_do("connect", str(to)):
                self.trouble = {"what": "connect", "address": str(to), "say": f"{name} wasn't found. Is it switched on, and near?"}
            else:
                await self._listen_through(str(to), name)
        finally:
            self.doing = ""

    async def _do_find(self, _to: Any) -> None:
        """Look for a new headset. Never during a read: the search shares the radio with what the read needs."""
        if self.server.reading():
            raise Refused("Not while you read: the search could disturb the recording")
        self._free_to("Looking for headsets, about 8 seconds")
        self.found = None
        try:
            await self._tell()
            found = [f for f in await self.server.bluetooth.scan() if f["kind"] in AUDIO_KINDS]
            if self.server.reading():
                self.trouble = {"what": "find", "address": "", "say": "Stopped looking: a read has begun"}
                return
            self.found = found
            if not found:
                self.trouble = {"what": "find", "address": "", "say": "None found. Is its light flashing, and is it near?"}
        finally:
            self.doing = ""

    async def _do_pair(self, to: Any) -> None:
        """Pair with one that was found, connect, and listen through it."""
        if self.server.reading():
            raise Refused("Not while you read: pairing could disturb the recording")
        name = await self._known(to)
        self._free_to(f"Pairing with {name}, up to a minute")
        try:
            await self._tell()
            if problem := await self.server.device_do("pair", str(to)):
                self.trouble = {"what": "pair", "address": str(to), "say": problem}
            else:
                self.found = None
                await self._listen_through(str(to), name)
        finally:
            self.doing = ""

    async def _do_leave(self, _to: Any) -> None:
        """The list is closed: what was found or went wrong is no longer of interest."""
        if not self.doing:
            self.trouble, self.found = {}, None

    @staticmethod
    def _out_says(now: dict[str, Any] | None, volume: dict[str, Any] | None, jack: bool | None) -> dict[str, Any]:
        if now is None:
            return {"id": "", "name": "Not chosen", "kind": "", "state": "Choose where to listen", "ok": False, "level": None, "muted": None,
                    "note": ""}
        kind, note = now["kind"], ""
        if not now["ready"]:
            state, ok = "Not connected", False
        elif kind == "screen":
            state, ok, note = "A screen's own speakers", True, "Its volume is set on the screen"
        elif kind == "speaker":
            state, ok, note = "Speaker connected", True, "Its volume is set on the speaker"
        elif kind == "computer":
            state, ok, note = "Plays through whatever this computer is using", True, "Its volume is set on the computer"
        elif kind == "headset":
            state, ok, note = "Headset connected", True, "Its volume is set on it"
        elif jack is True:
            state, ok = "Headphones plugged in", True
        elif jack is False:
            state, ok = "Nothing in the socket", False
        else:
            # Most adapters can't feel whether anything is in their socket: no more is claimed than is known
            state, ok = ("Adapter connected, plug in your headphones" if kind == "usb" else "Ready, plug in your headphones"), True
        return {"id": now["id"], "name": now["name"], "kind": kind, "state": state, "ok": ok, "note": note,
                "level": volume["level"] if volume else None, "muted": volume["muted"] if volume else None}

    # ------------------------------------------------------------ what can be done

    async def do(self, data: dict[str, Any]) -> dict[str, Any]:
        what = data.get("do")
        act = getattr(self, "_do_" + what, None) if isinstance(what, str) and re.fullmatch(r"[a-z]+", what) else None
        if act is None:
            raise Refused("No such button")
        await act(data.get("to"))
        return await self.state()

    def _unlocked(self) -> None:
        why = self.locked()
        if why:
            raise Refused(why)

    async def _do_mic(self, to: Any) -> None:
        """Another microphone, by its number in the list."""
        self._unlocked()
        there = {d["index"]: d["name"] for d in input_devices()}
        if isinstance(to, bool) or to not in there:
            raise Refused("That microphone isn't plugged in any more")
        config = load_config()
        if config.get("audio_device_name") != there[to]:
            config["audio_channel"] = None          # the other one's own socket may not exist on this
        config["audio_device"], config["audio_device_name"] = to, there[to]
        if not save_config(config):
            raise Refused("Couldn't save the settings")
        self.server.apply_requested.add("audio")
        self.server.ear = Ear()
        await self.server.quiet_mic.tell()
        await self.server.broadcast({"type": "audio_device_updated", "success": True, "deviceIndex": to, "channel": config.get("audio_channel")})

    async def _do_name(self, to: Any) -> None:
        """The user's own name for the microphone in use. Nothing puts the maker's back."""
        config = load_config()
        chosen = str(config.get("audio_device_name") or "")
        if not chosen:
            raise Refused("Choose a microphone first")
        names, key = self.names(), base_name(chosen)
        name = re.sub(r"\s+", " ", str(to or "")).strip()[:NAME_MOST]
        if name:
            names[key] = name
        else:
            names.pop(key, None)
        self.keep(names=names)
        await self.server.broadcast({"type": "audio_devices_changed"})

    async def _do_input(self, to: Any) -> None:
        """The input level inside the microphone's adapter, in per cent."""
        self._unlocked()
        _, mic, _, _ = self._mics([])
        card = self._card_of(mic["device"]) if mic else ""
        if not card or not await asyncio.to_thread(self.mixer.set_input, card, _level(to)):
            raise Refused("This microphone has no input level here. Set it on the microphone")
        self.server.ear.afresh()
        self.server.quiet_mic.forget()
        await self.server.quiet_mic.tell()

    async def _do_gain(self, to: Any) -> None:
        """The prompter's own trim, in decibels, for a microphone whose adapter has no level."""
        self._unlocked()
        try:
            gain = min(24.0, max(-24.0, round(float(to), 1)))
        except (TypeError, ValueError):
            raise Refused("Not a level") from None
        config = load_config()
        config["line_check"] = {**(config.get("line_check") or {}), "gain_db": gain}
        if not save_config(config):
            raise Refused("Couldn't save the settings")
        self.server.line_check.configure(config["line_check"])
        self.server.ear.afresh()
        await self.server._line_check_changed()

    async def _do_out(self, to: Any) -> None:
        """Another output. One used for the first time starts quietly; any other goes back to its own volume."""
        found, before = await self._outputs()
        pick = next((o for o in found if o["id"] == to), None)
        if pick is None:
            raise Refused("That isn't connected any more")
        if not pick["ready"]:
            raise Refused(f"{pick['name']} isn't connected. Switch it on first")
        was, self.server.sound_out = self.server.sound_out, pick["id"]
        problem = await self.server._write_sound()
        if problem:
            self.server.sound_out = was
            raise Refused(problem)
        if self.server.monitor.on and (before is None or before["id"] != pick["id"]):
            self.server.monitor.stop()          # not carried over to what may be a loudspeaker
        self.keep(out=pick["id"], volume=self.server.monitor.volume)
        if pick["id"].startswith("card:") and pick["kind"] != "screen":
            card, levels = pick["id"][5:], self._of(self.kept(), "levels")
            there = await asyncio.to_thread(self.mixer.output, card)
            if there is not None:
                mine = levels.get(pick["id"])
                await self._turn(card, int(mine) if isinstance(mine, (int, float)) else min(FIRST_LEVEL, there["level"]))
        await self.server.broadcast({"type": "sound", **await self.server._sound_state()})

    async def _card(self) -> str:
        _, now = await self._outputs()
        if now is None:
            raise Refused("Choose where to listen first")
        if not now["id"].startswith("card:") or now["kind"] == "screen":
            raise Refused("Its volume is set on the " + {"screen": "screen", "speaker": "speaker", "computer": "computer"}.get(now["kind"], "headset"))
        return str(now["id"][5:])

    async def _turn(self, card: str, to: int) -> bool:
        """
        Turn the volume to a level: down at once, up in steps, so nothing
        jumps in the ears. False if it was turned elsewhere meanwhile.
        """
        self._turning += 1
        mine = self._turning
        there = await asyncio.to_thread(self.mixer.output, card)
        if there is None:
            raise Refused("This output has no volume of its own")
        at = there["level"]
        while mine == self._turning:
            at = to if to <= at else min(to, at + STEP)
            async with self._hand:
                if mine != self._turning:
                    return False
                if not await asyncio.to_thread(self.mixer.set_output, card, at):
                    raise Refused("The volume could not be changed")
            if at == to:
                return True
            await asyncio.sleep(PAUSE)
        return False

    async def _do_volume(self, to: Any) -> None:
        card, level = await self._card(), _level(to)
        if await self._turn(card, level):
            self.keep(levels={**self._of(self.kept(), "levels"), "card:" + card: level})

    async def _do_mute(self, to: Any) -> None:
        card = await self._card()
        there = await asyncio.to_thread(self.mixer.output, card)
        if there is None or there["muted"] is None:
            raise Refused("This output has no mute. Turn it down instead")
        await asyncio.to_thread(self.mixer.set_output, card, None, bool(to))

    def hush(self) -> None:
        """Something else is to be heard, or nothing: the test sound stops."""
        if self._playing is not None and self._playing.returncode is None:
            self._hushed = True
            with contextlib.suppress(ProcessLookupError):
                self._playing.kill()

    async def _do_chime(self, _to: Any) -> None:
        """The test sound. Never in a recording, where the microphone could hear it."""
        if self.server.is_prompting or self.server.line_check.master is not None:
            raise Refused("Not while you read: the microphone could hear it")
        if self.server.sound_check.busy():
            raise Refused("Wait for the test of your sound to finish")
        if self._playing is not None and self._playing.returncode is None:
            return
        _, now = await self._outputs()
        if now is None or not now["ready"]:
            raise Refused("Choose where to listen first")
        path = Path(tempfile.gettempdir()) / "piprompter-test-sound.wav"
        await asyncio.to_thread(chime, path)
        command, sound, patience = [self.player, "-q", "-D", now["pcm"] or "default", str(path)], None, 6.0
        if self.player == "aplay" and speaker.needed():
            rate, channels, sound = await asyncio.to_thread(raw, path)
            command, patience = speaker.command(rate, channels), 6.0 + speaker.PATIENCE
        try:
            self._playing = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.DEVNULL if sound is None else asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            raise Refused("The test sound could not be played here") from None
        child, self._hushed = self._playing, False
        try:
            await asyncio.wait_for(child.communicate(sound), patience)
            code = child.returncode
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                child.kill()
            code = 1
        if code != 0 and not self._hushed:
            raise Refused("The test sound could not be played. Is something else using the headphones?")

    async def _do_hear(self, to: Any) -> None:
        """The microphone live in the headphones, for as long as the page is open."""
        s = self.server
        if not to:
            s.monitor.stop()
            await self._told_hearing()
            return
        if s.sound_check.busy():
            raise Refused("Wait for the test of your sound to finish")
        _, now = await self._outputs()
        if now is None or not now["ready"]:
            raise Refused("Choose your headphones first")
        if now["kind"] in ("screen", "speaker"):
            raise Refused("Only in headphones: through a speaker the microphone hears itself and howls")
        self.here = time.monotonic() + STAYS
        s.monitor.start(now["pcm"])
        if self._watch is None or self._watch.done():
            self._watch = asyncio.create_task(self._while_here())
        await self._told_hearing()

    async def _do_stay(self, _to: Any) -> None:
        self.here = time.monotonic() + STAYS

    def hearing(self) -> bool:
        """Whether the live microphone is on because of this page."""
        return bool(self.server.monitor.on) and self._watch is not None and not self._watch.done()

    async def _while_here(self) -> None:
        """Hear yourself goes off by itself once the page is gone, however it went."""
        while time.monotonic() < self.here:
            await asyncio.sleep(0.5)
            if not self.server.monitor.on:
                return
        self.server.monitor.stop()
        await self._told_hearing()

    async def _told_hearing(self) -> None:
        await self.server.broadcast({"type": "sound", **await self.server._sound_state()})

    # ------------------------------------------------------------ starting up

    async def bring_back(self) -> None:
        """The volume last set here for the output in use: a card forgets its own when the power is cut."""
        levels = self._of(self.kept(), "levels")
        with contextlib.suppress(Refused, OSError):
            card = await self._card()
            mine = levels.get("card:" + card)
            if isinstance(mine, (int, float)) and not isinstance(mine, bool):
                await self._turn(card, _level(mine))


def _level(to: Any) -> int:
    if isinstance(to, bool) or not isinstance(to, (int, float)) or not math.isfinite(to):
        raise Refused("Not a level")
    return max(0, min(100, round(to)))
