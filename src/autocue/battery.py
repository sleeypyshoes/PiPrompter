"""
The battery the whole box runs from: how full it is, on every screen.

Two places the reading can come from, behind one shape of state, so the
screens never know which:

- vlock_ble (now): the user's SmallRig X99 V-lock battery says its own level
  over Bluetooth LE. Battery Level (0x2A19, one byte, percent) and
  Temperature (0x2A6E, signed 16 bits little endian, hundredths of a
  degree) sit inside its Device Information service (0x180A), not the
  usual Battery Service, so they are read by characteristic. Each poll
  connects, reads the two, and lets go: the SmallGoGo app on a phone can
  still connect between polls, and the radio stays free for the cameras.
- ina219 (later): a current and voltage monitor on the battery leg inside
  the box, on the Pi's I2C bus at 0x40. Not built yet.

Nothing is ever sent to the battery. Its other services switch its outputs
and update its firmware, so this module only reads, and a test checks it.

The PiSugar under the Pi is a separate battery with its own module (ups.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

BATTERY_LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"
TEMPERATURE = "00002a6e-0000-1000-8000-00805f9b34fb"
NAME_PREFIX = "SMALLRIG"
SOURCES = ("vlock_ble", "ina219", "off")
FIND_SECONDS = 10.0
CONNECT_SECONDS = 15.0
POLL_LIMIT = 40.0       # a whole poll, however Bluetooth behaves
MISSES = 2              # failed polls in a row before the battery counts as missing
GONE = 3                # and before the box, if it has power, must be on USB-C
CAPACITY_WH = 99.0      # the SmallRig X99's
STEADY_S = 20 * 60.0    # no fall for this long: something else is powering the box (1% lasts 15 min at 4 W)
WINDOW_S = 45 * 60.0    # how far back the watts are worked out from

DEFAULTS: dict[str, Any] = {
    "source": "vlock_ble",
    "address": "",          # blank: the first SmallRig battery seen, then remembered
    "interval_s": 60,
    "low_percent": 20,
    "critical_percent": 10,
    "usual_w": 0,           # what the box drew last time, learned: the time left before there is a fall to go by
}

Notify = Callable[[dict[str, Any]], Awaitable[None]]


# ---------------------------------------------------------------- readings

def percent_of(raw: bytes | bytearray | None) -> int | None:
    if not raw:
        return None
    value = raw[0]
    return value if 0 <= value <= 100 else None


def temperature_of(raw: bytes | bytearray | None) -> float | None:
    if raw is None or len(raw) < 2:
        return None
    return int.from_bytes(bytes(raw[:2]), "little", signed=True) / 100.0


def level_of(percent: int | None, low: int, critical: int) -> str:
    if percent is None:
        return "unknown"
    if percent <= critical:
        return "critical"
    if percent <= low:
        return "low"
    return "ok"


def settings_of(saved: dict[str, Any] | None, change: dict[str, Any] | None = None) -> dict[str, Any]:
    """The battery settings, whole and sensible, from what was saved and a change to it."""
    merged = dict(DEFAULTS)
    for source in (saved or {}, change or {}):
        merged.update({k: v for k, v in source.items() if k in DEFAULTS})
    if merged["source"] not in SOURCES:
        merged["source"] = DEFAULTS["source"]
    merged["address"] = str(merged["address"] or "").strip().upper()
    for key, least, most in (("interval_s", 15, 3600), ("low_percent", 1, 99), ("critical_percent", 0, 98)):
        try:
            merged[key] = max(least, min(most, int(merged[key])))
        except (TypeError, ValueError):
            merged[key] = DEFAULTS[key]
    try:
        merged["usual_w"] = max(0, min(200, round(float(merged["usual_w"]))))
    except (TypeError, ValueError, OverflowError):
        merged["usual_w"] = 0
    merged["critical_percent"] = min(merged["critical_percent"], merged["low_percent"] - 1)
    return merged


# --------------------------------------------------------------- time left

class Drain:
    """
    The watts and the time left, from how fast the level falls.

    The battery says only a whole percent, so the moments it changes are what
    is timed: each 1% is about 1 Wh. An average over the last while, then, and
    never this second's figure. A level that climbs, or stands still for
    longer than the box could make it, means the box is not running from it.
    """

    def __init__(self, usual_w: float = 0) -> None:
        self.usual_w = usual_w
        self.reset()

    def reset(self) -> None:
        self.marks: list[tuple[float, int]] = []    # (when, percent) at each fall
        self.low: int | None = None
        self.high = 0
        self.rising = False
        self.since = 0.0                            # when it last fell, or was first seen

    def see(self, percent: int, at: float) -> None:
        if self.low is None:
            self.low, self.high, self.since = percent, percent, at
        elif self.rising:
            self.high = max(self.high, percent)
            if percent < self.high:
                self.rising, self.low, self.since, self.marks = False, percent, at, [(at, percent)]
        elif percent >= self.low + 2:       # one up is only a wobble
            self.rising, self.high, self.marks = True, percent, []
        elif percent < self.low:
            if at - self.since > STEADY_S:
                self.marks = []
            self.marks = [m for m in self.marks if at - m[0] <= WINDOW_S] + [(at, percent)]
            self.low, self.since = percent, at

    def measured_w(self, at: float) -> float | None:
        if len(self.marks) < 2:
            return None
        (first, top), (last, bottom) = self.marks[0], self.marks[-1]
        if len(self.marks) < 3 and last - first < 8 * 60:
            return None
        fall = (top - bottom) / (last - first)
        # Longer than usual since the last fall: it is drawing less now
        fall = min(fall, (top - bottom + 1) / (at - first))
        return fall * 3600 * CAPACITY_WH / 100

    def watts(self, at: float) -> float | None:
        return self.measured_w(at) or self.usual_w or None

    def supplying(self, at: float) -> bool | None:
        """Whether the box runs from it; None until a fall has been seen."""
        if self.rising or (self.low is not None and at - self.since > STEADY_S):
            return False
        return True if self.marks else None


# ----------------------------------------------------------------- sources

class VLockBleSource:
    """A SmallRig smart V-lock battery over Bluetooth LE, read and let go."""

    name = "vlock_ble"

    def __init__(self, address: str = "", scanner: Any = None, client: Any = None) -> None:
        self.address = address.upper()
        self._scanner = scanner         # bleak's BleakScanner and BleakClient, or stand-ins for tests
        self._client = client
        self._device: Any = None        # found once, used again so a poll needs no scan

    def _bleak(self) -> tuple[Any, Any]:
        if self._scanner is None or self._client is None:
            from bleak import BleakClient, BleakScanner  # only once a battery is wanted
            self._scanner = self._scanner or BleakScanner
            self._client = self._client or BleakClient
        return self._scanner, self._client

    async def _find(self) -> Any:
        scanner, _ = self._bleak()
        if self.address:
            return await scanner.find_device_by_address(self.address, timeout=FIND_SECONDS)
        return await scanner.find_device_by_filter(
            lambda d, ad: (d.name or getattr(ad, "local_name", None) or "").upper().startswith(NAME_PREFIX),
            timeout=FIND_SECONDS)

    async def _from(self, device: Any) -> dict[str, Any]:
        _, client_type = self._bleak()
        async with client_type(device, timeout=CONNECT_SECONDS) as client:
            percent = percent_of(await client.read_gatt_char(BATTERY_LEVEL))
            try:
                temp = temperature_of(await client.read_gatt_char(TEMPERATURE))
            except Exception:  # noqa: BLE001 - the level is what matters
                temp = None
        if percent is None:
            raise ValueError("the battery gave no level")
        return {"percent": percent, "temp_c": temp, "name": getattr(device, "name", None),
                "address": str(getattr(device, "address", self.address) or "").upper()}

    async def read(self) -> dict[str, Any] | None:
        """The battery's level and temperature, or None when it can't be found."""
        if self._device is not None:
            try:
                return await self._from(self._device)
            except Exception:  # noqa: BLE001 - look for it again
                self._device = None
        device = await self._find()
        if device is None:
            return None
        reading = await self._from(device)
        self._device = device
        return reading


class Ina219Source:
    """The wired monitor on the battery leg (INA219 at 0x40 on I2C bus 1).

    TODO: not built this phase. It will give volts, watts, whether the box
    is on USB-C power and the time left, in the same shape as the rest.
    """

    name = "ina219"

    async def read(self) -> dict[str, Any] | None:
        return None


def radio_present() -> bool:
    """Whether this machine has Bluetooth to read the battery with (the Pi does)."""
    return sys.platform.startswith("linux") and os.path.isdir("/sys/class/bluetooth")


def make_source(settings: dict[str, Any]) -> Any:
    if settings["source"] == "vlock_ble":
        return VLockBleSource(settings["address"])
    if settings["source"] == "ina219":
        return Ina219Source()
    return None


# ------------------------------------------------------------------ battery

class Battery:
    """Polls the chosen source and tells the screens when anything changes.

    Args:
        notify: sends a message to every screen
        settings: `battery:` from the config file
        remember: saves the settings (the address, once a battery is found)
        source: replaces the one the settings name (tests)
        powered: whether the PiSugar under the Pi has power coming in (None: not known)

    The cameras share the Pi's Bluetooth. `hold()` is taken around telling
    them to start or stop: it calls off a poll under way and none starts
    until it is let go, so a start never waits behind the battery.
    """

    def __init__(self, notify: Notify, settings: dict[str, Any] | None = None,
                 remember: Callable[[dict[str, Any]], Any] | None = None,
                 source: Any = None,
                 now: Callable[[], float] = time.time,
                 clock: Callable[[], float] = time.monotonic,
                 powered: Callable[[], bool | None] | None = None) -> None:
        self.notify = notify
        self.remember = remember
        self.now = now
        self.settings = settings_of(settings)
        self.clock = clock
        self.powered = powered or (lambda: None)
        self.drain = Drain(self.settings["usual_w"])
        self.source = source if source is not None else make_source(self.settings)
        self.reading: dict[str, Any] = {}
        self.error = ""
        self.misses = 0
        self.polls = 0
        self.last_poll_s: float | None = None
        self._sent: dict[str, Any] | None = None
        self._critical_told = False
        self._wake = asyncio.Event()
        self._held = 0
        self.active = False             # whether anything is reading it (the server sets it)
        self._poll_task: asyncio.Task[None] | None = None

    def _power(self) -> dict[str, Any]:
        """On USB-C power or not, the watts drawn and the minutes left (None: not known)."""
        at, powered, percent = self.clock(), self.powered(), self.reading.get("percent")
        out: dict[str, Any] = {"on_mains": None, "watts": None, "minutes_left": None}
        if self.misses >= GONE or (self.polls >= GONE and not self.reading):
            out["on_mains"] = powered
            return out
        supplying = self.drain.supplying(at)
        if powered is False:
            out["on_mains"] = False     # nothing comes in: the PiSugar alone, whatever is on the plate
            return out
        if supplying is False:
            out["on_mains"] = powered
            return out
        if supplying:
            out["on_mains"] = False
        watts = self.drain.watts(at)
        if watts and percent is not None:
            out["watts"] = max(1, round(watts))
            out["minutes_left"] = int(5 * round(percent / 100 * CAPACITY_WH / watts * 60 / 5))
        return out

    def state(self) -> dict[str, Any]:
        s = self.settings
        r = self.reading
        if s["source"] == "off":
            level = "off"
        elif self.misses >= MISSES or (not r and self.polls):
            level = "missing"
        else:
            level = level_of(r.get("percent"), s["low_percent"], s["critical_percent"])
        return {
            "source": s["source"],
            "available": self.active and s["source"] != "off",
            "connected": bool(r) and self.misses == 0,
            "percent": r.get("percent"),
            "temp_c": r.get("temp_c"),
            "name": r.get("name"),
            "address": r.get("address") or s["address"] or None,
            "level": level,
            "updated": r.get("updated"),
            "error": self.error if level == "missing" else "",
            "volts": None,              # only the wired monitor will know
            **self._power(),            # worked out from the level falling
            "settings": dict(s),
        }

    async def poll(self) -> None:
        if self.source is None:
            return
        started = time.monotonic()
        try:
            reading = await asyncio.wait_for(self.source.read(), POLL_LIMIT)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - out of range, busy with the phone app, and so on
            reading = None
            self.error = str(e) or type(e).__name__
        else:
            if reading is None:
                self.error = "Not found: is it on the plate and switched on?"
        self.polls += 1
        self.last_poll_s = round(time.monotonic() - started, 2)
        if reading is None:
            self.misses += 1
        else:
            self.misses, self.error = 0, ""
            self.reading = {**reading, "updated": self.now()}
            at = self.clock()
            if self.powered() is False:
                self.drain.reset()      # unplugged from the box: its level says nothing about the box
            self.drain.see(reading["percent"], at)
            watts = self.drain.measured_w(at)
            if (watts and len(self.drain.marks) >= 4 and self.settings["address"]
                    and abs(watts - self.settings["usual_w"]) > 0.2 * watts):
                self.settings["usual_w"] = self.drain.usual_w = round(watts)
                if self.remember is not None:
                    self.remember(dict(self.settings))
            if not self.settings["address"] and reading.get("address"):
                # Stick to this battery: another SmallRig nearby must not be taken for it
                self.settings["address"] = reading["address"]
                if isinstance(self.source, VLockBleSource):
                    self.source.address = reading["address"]
                if self.remember is not None:
                    self.remember(dict(self.settings))
        await self.tell()

    async def tell(self) -> None:
        state = self.state()
        same = {k: v for k, v in state.items() if k != "updated"}
        if same != self._sent:
            self._sent = same
            await self.notify({"type": "battery", **state})
        critical = state["level"] == "critical"
        if critical and not self._critical_told:
            await self.notify({"type": "battery_warning", "level": "critical", "percent": state["percent"],
                               "message": f"V-lock battery {state['percent']}%: change it soon"})
        self._critical_told = critical

    async def configure(self, change: dict[str, Any]) -> dict[str, Any]:
        """New settings, saved; a new source or address starts afresh."""
        before = self.settings
        self.settings = settings_of(before, change)
        if (self.settings["source"], self.settings["address"]) != (before["source"], before["address"]):
            self.source = make_source(self.settings)
            self.reading, self.error, self.misses, self.polls = {}, "", 0, 0
            self.drain.reset()
        if self.remember is not None:
            self.remember(dict(self.settings))
        self._wake.set()
        await self.tell()
        return self.state()

    async def forget(self) -> dict[str, Any]:
        """Let go of this battery: the next SmallRig one seen is taken."""
        return await self.configure({"address": ""})

    @contextlib.asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        """Keep the battery off the radio: a poll under way is called off."""
        self._held += 1
        task = self._poll_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait({task})
        try:
            yield
        finally:
            self._held -= 1

    async def poll_once(self) -> None:
        """One poll, unless the radio is held; a poll called off counts for nothing."""
        if self._held:
            return
        self._poll_task = asyncio.create_task(self.poll())
        await asyncio.wait({self._poll_task})
        task, self._poll_task = self._poll_task, None
        if not task.cancelled() and task.exception() is not None:
            e = task.exception()
            print(f"[BATTERY] {type(e).__name__}: {e}")

    async def run(self) -> None:
        """Forever. Never takes the prompter down."""
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                if self._poll_task is not None:
                    self._poll_task.cancel()
                raise
            except Exception as e:  # noqa: BLE001
                print(f"[BATTERY] {type(e).__name__}: {e}")
            self._wake.clear()
            wait = self.settings["interval_s"] if self.source is not None else 3600
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), wait)
