"""
The PiSugar 3 UPS under the Pi: how much battery is left, whether the
charger is in, and a clock that keeps time with the power off.

Battery and charger come from PiSugar's own service (pisugar-server, a
text protocol on 127.0.0.1:8423). The clock is handled here, because on this
board the service cannot set it: the board ignores writes made through its
main address (0x57), while its clock address (0x68) takes them. The clock
only answers one register at a time (a block read returns 0xFF after the
first byte), so the kernel's own clock drivers can't be used either. About
one read in a hundred fails outright, so every register is retried and the
time is read until two readings agree.

The Pi has no clock of its own. With internet it takes the time from there,
and this keeps the UPS clock in step. Started without internet (on its
hotspot, out on a shoot), the system clock is behind: then the UPS clock is
right, and PiSugar's service, which runs as root, is asked to set the system
clock from it. Timecodes in the cut list depend on this.

When the battery runs low with no charger, the screens are warned, and
before it runs flat the Pi is shut down cleanly. The board can miss a charger
that is in, so a battery whose voltage is rising is never shut down on. The
level is only a guess from the voltage, which sags under a load (on
2026-12-22 a camera was plugged into the Pi to charge, and it turned off with
most of the battery left): a level is not believed until the battery could
really have run down that far, and the screens say what is likely. The shutdown gives a minute's warning that anyone can cancel, and it waits
for a read to end unless the battery is about to go.

With no board there (taken out, or its cable off) that is said once, its
clock is left alone, and it is looked for quietly until it answers again. One
that only answers now and then is still there.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import statistics
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HOST, PORT = "127.0.0.1", 8423
I2C_BUS = "/dev/i2c-1"
CLOCK_ADDR = 0x68       # seconds, minutes, hours, weekday, day, month, year: BCD
EARLIEST = 2025         # a clock reading before this year has never been set
BEHIND = 20.0           # seconds the system clock must be behind before it is set
AGREE = 2.0             # seconds within which two clocks count as the same
POLL = 20.0             # seconds between battery checks
CLOCK_EVERY = 60.0      # seconds between clock checks until it is settled
CLOCK_SETTLED = 3600.0  # and after that
FLAT_POLLS = 9          # low readings in a row (3 minutes) before the warning that it is shutting down
JUMP = 12.0             # percent the level may be off by: the wobble of the readings
FALL = 0.7              # and percent it can really fall from one reading to the next (over 100% an hour)
SAG_POLLS = 2           # readings lower than it could have fallen before the screens are told
COUNTDOWN = 60.0        # seconds of warning, with a way to cancel, before shutting down
KEEP_ON = 10 * 60.0     # seconds "keep it on" holds for
LAST = 12               # readings kept to say why it shut down
STEADY = 3              # battery readings the level is the middle one of
UNPLUGGED_POLLS = 3     # readings in a row without the charger before it counts as out
RISE_POLLS = 6          # battery voltages looked at to see whether it is charging
RISE = 0.003            # volts up across them that count as charging
TRAIL = 15              # voltages looked at to see whether power is coming in at all
TREND = 0.006           # volts up or down across those that count
NO_FLAG = 9             # readings without the charger flag before a falling voltage is believed
LEARN_S = 5 * 60.0      # on battery for this long before the time left is worked out afresh
WINDOW_S = 20 * 60.0    # how far back it is worked out from
NO_BOARD = 6            # checks in a row (2 minutes) without a word from the board before it counts as not there

DEFAULTS: dict[str, Any] = {
    "warn_at": [20, 10],    # percent, on battery: tell the screens
    "shutdown_at": 5,       # percent, on battery: shut down (0 = never)
    "usual_per_hour": 0,    # percent an hour it fell last time, learned
}

Ask = Callable[[str], Awaitable[str | None]]
Notify = Callable[[dict[str, Any]], Awaitable[None]]


# ------------------------------------------------------------------ the board

class Board:
    """One register at a time on the Pi's I2C bus (user autocue is in group i2c)."""

    _SLAVE, _SMBUS, _READ, _WRITE, _BYTE_DATA = 0x0703, 0x0720, 1, 0, 2

    class _Data(ctypes.Union):
        _fields_ = [("byte", ctypes.c_ubyte), ("block", ctypes.c_ubyte * 34)]

    class _Call(ctypes.Structure):
        pass

    _Call._fields_ = [("read_write", ctypes.c_ubyte), ("command", ctypes.c_ubyte),
                      ("size", ctypes.c_uint), ("data", ctypes.POINTER(_Data))]

    def __init__(self, bus: str = I2C_BUS) -> None:
        self.bus = bus

    @staticmethod
    def present(bus: str = I2C_BUS) -> bool:
        return sys.platform.startswith("linux") and os.path.exists(bus)

    def _call(self, address: int, direction: int, register: int, value: int = 0) -> int:
        import fcntl
        fd = os.open(self.bus, os.O_RDWR)
        try:
            fcntl.ioctl(fd, self._SLAVE, address)
            data = self._Data()
            data.byte = value
            fcntl.ioctl(fd, self._SMBUS, self._Call(direction, register, self._BYTE_DATA,
                                                    ctypes.pointer(data)))
            return int(data.byte)
        finally:
            os.close(fd)

    def read(self, address: int, register: int) -> int:
        return self._call(address, self._READ, register)

    def write(self, address: int, register: int, value: int) -> None:
        self._call(address, self._WRITE, register, value)


def _retry(action: Callable[[], Any], tries: int = 4) -> Any:
    """The bus drops about one transfer in a hundred."""
    for attempt in range(tries):
        try:
            return action()
        except OSError:
            if attempt == tries - 1:
                raise
            time.sleep(0.02)
    return None


def _bcd(value: int) -> int:
    return (value // 10) << 4 | value % 10


def _plain(value: int) -> int:
    return (value >> 4) * 10 + (value & 0x0F)


def _read_once(board: Any) -> datetime | None:
    raw = [_retry(lambda r=r: board.read(CLOCK_ADDR, r)) for r in range(7)]
    try:
        return datetime(2000 + _plain(raw[6]), _plain(raw[5] & 0x1F), _plain(raw[4] & 0x3F),
                        _plain(raw[2] & 0x3F), _plain(raw[1] & 0x7F), _plain(raw[0] & 0x7F),
                        tzinfo=timezone.utc)
    except ValueError:
        return None     # a garbled register


def read_clock(board: Any, tries: int = 5) -> datetime | None:
    """
    The UPS clock (it keeps UTC), or None if it can't be read. A reading
    only counts when the next one agrees with it: a garbled byte, or a
    reading taken as the seconds roll over, would otherwise set a wrong time.
    """
    try:
        last = _read_once(board)
        for _ in range(tries):
            again = _read_once(board)
            if last and again and 0 <= (again - last).total_seconds() <= AGREE:
                return again
            last = again
    except OSError:
        pass
    return None


def write_clock(board: Any, when: datetime) -> bool:
    """Set the UPS clock and check that it took."""
    when = when.astimezone(timezone.utc)
    values = [when.second, when.minute, when.hour, when.isoweekday() % 7,
              when.day, when.month, when.year - 2000]
    try:
        for register, value in enumerate(values):
            _retry(lambda r=register, v=value: board.write(CLOCK_ADDR, r, _bcd(v)))
    except OSError:
        return False
    now = read_clock(board)
    return now is not None and abs((now - when).total_seconds()) <= AGREE + 1


# --------------------------------------------------------- PiSugar's service

async def ask_pisugar(command: str, host: str = HOST, port: int = PORT,
                      timeout: float = 3.0) -> str | None:
    """Send one command ("get battery"); returns the value ("53.9") or None."""
    writer = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        writer.write((command + "\n").encode())
        await writer.drain()
        line = (await asyncio.wait_for(reader.readline(), timeout)).decode(errors="replace")
    except (OSError, asyncio.TimeoutError):
        return None
    finally:
        if writer is not None:
            writer.close()
    _, colon, value = line.strip().partition(":")
    return value.strip() if colon else None


def clock_sure() -> bool:
    """Is the time of day known to be right? The Pi has no clock of its own: not until the internet has set it since it started."""
    return not sys.platform.startswith("linux") or Path("/run/systemd/timesync/synchronized").exists()


async def internet_time() -> bool:
    """Has the system clock been set from the internet since boot?"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "timedatectl", "show", "-p", "NTPSynchronized", "--value",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 5)
    except (OSError, asyncio.TimeoutError):
        return False
    return out.decode().strip() == "yes"


# --------------------------------------------------------------------- the UPS

class Ups:
    """
    Args:
        notify: sends a message to every screen
        shutdown: shuts the Pi down cleanly; given why (the readings)
        settings: `ups:` from the config file
        ask: asks PiSugar's service; board: the I2C bus; synced: whether the
            system clock has internet time. All replaceable for tests.
    """

    def __init__(self, notify: Notify, shutdown: Callable[[dict[str, Any]], Any] | None = None,
                 settings: dict[str, Any] | None = None, ask: Ask | None = None,
                 board: Any = None, synced: Callable[[], Awaitable[bool]] | None = None,
                 now: Callable[[], float] = time.time,
                 clock: Callable[[], float] = time.monotonic,
                 remember: Callable[[float], Any] | None = None,
                 busy: Callable[[], bool] | None = None) -> None:
        self.notify = notify
        self.busy = busy or (lambda: False)     # is a read or a shoot going
        self.shutdown = shutdown
        merged = dict(DEFAULTS)
        merged.update({k: v for k, v in (settings or {}).items() if k in DEFAULTS})
        self.warn_at = sorted((int(x) for x in merged["warn_at"] or []), reverse=True)
        self.shutdown_at = int(merged["shutdown_at"] or 0)
        try:
            self.usual = max(0.0, float(merged["usual_per_hour"] or 0))
        except (TypeError, ValueError):
            self.usual = 0.0
        self.remember = remember            # saves percent an hour, once learned
        self.power: bool | None = None      # is power coming in: steadier than the charger flag
        self.ask = ask or ask_pisugar
        self.board = board if board is not None else (Board() if Board.present() else None)
        self.synced = synced or internet_time
        self.now = now
        self.clock = clock

        self.available = False
        self.battery: int | None = None
        self.plugged: bool | None = None
        self.clock_state = ""               # in words, for the settings screen
        self._levels: deque[float] = deque(maxlen=STEADY)
        self._volts: deque[float] = deque(maxlen=RISE_POLLS)
        self._trail: deque[float] = deque(maxlen=TRAIL)
        self._no_flag = 0
        self._falls: list[tuple[float, float]] = []     # (when, percent) since the power went
        self._no_charger = 0
        self._warned: set[int] = set()
        self._flat = 0
        self._shut = False
        self._sure: int | None = None       # the last level that could be true
        self._fell = 0                      # readings since, all lower than a battery can fall
        self._off_at: float | None = None   # when it shuts down, once it has said so
        self._keep_until = 0.0
        self._held = False                  # told that it waits for the read to end
        self._last: deque[dict[str, Any]] = deque(maxlen=LAST)
        self._clock_due = 0.0
        self._set_tries = 0
        self.there: bool | None = None      # is there a battery board at all (None: not known yet)
        self._silent = 0                    # checks since it last answered, in any way
        self._said = ""                     # the last thing logged about its clock: each is logged once
        self._sent: dict[str, Any] | None = None

    def state(self) -> dict[str, Any]:
        low = bool(self.warn_at) and self.power is False and (
            self.battery is not None and self.battery <= self.warn_at[0])
        return {"available": self.available, "board": self.there, "battery": self.battery,
                "plugged": self.power, "low": low, "clock": self.clock_state,
                "minutes_left": self.minutes_left(),
                "off_in": None if self._off_at is None else max(0, round(self._off_at - self.clock()))}

    # -------------------------------------------------------- power and time left

    def _see_power(self, flag: bool, volts: float | None) -> None:
        """
        Is power coming in? The charger flag alone will not do: with a charger
        in, it reads false most of the time. Seen once, there is power. There
        is none when it has not been seen for a while and the voltage falls.
        """
        self._no_flag = 0 if flag else self._no_flag + 1
        if volts is None:
            self._trail.clear()
            power = self.plugged
        else:
            self._trail.append(volts)
            power = self.power
            if flag:
                power = True
            elif len(self._trail) == TRAIL:
                trail = list(self._trail)
                change = statistics.median(trail[-3:]) - statistics.median(trail[:3])
                if change >= TREND:
                    power = True
                elif change <= -TREND and self._no_flag >= NO_FLAG:
                    power = False
        if power != self.power:
            self._falls = []
        self.power = power

    def _measured(self) -> float | None:
        """Percent an hour, the straight line through the levels since the power went."""
        falls = self._falls
        if len(falls) < 3 or falls[-1][0] - falls[0][0] < LEARN_S:
            return None
        rate = -3600 * statistics.linear_regression([f[0] for f in falls], [f[1] for f in falls]).slope
        # Less than 2% down in all is lost in the wobble of the readings
        return rate if rate / 3600 * (falls[-1][0] - falls[0][0]) >= 2 else None

    def minutes_left(self) -> int | None:
        """On its own battery: minutes until the Pi shuts itself down."""
        if self.power is not False or self.battery is None:
            return None
        rate = self._measured() or self.usual
        if not rate:
            return None
        minutes = max(0, self.battery - self.shutdown_at) / rate * 60
        return int(5 * round(minutes / 5)) if minutes > 30 else round(minutes)

    def _learn(self, reading: float) -> None:
        if self.power is not False:
            return
        at = self.clock()
        self._falls = [f for f in self._falls if at - f[0] <= WINDOW_S] + [(at, reading)]
        rate = self._measured()
        if rate and at - self._falls[0][0] >= 2 * LEARN_S and abs(rate - self.usual) > 0.2 * rate:
            self.usual = round(rate, 1)
            if self.remember is not None:
                self.remember(self.usual)

    # ---------------------------------------------------------------- battery

    def _charging(self) -> bool | None:
        """
        Is the battery gaining, whatever the charger flag says? On 2026-12-19
        the flag said "no charger" in 8 readings of 10 while the voltage
        climbed. The voltage wobbles by about 5 mV, so the middle of the
        newest half is set against the middle of the oldest half. None while
        there are too few readings to tell.
        """
        if len(self._volts) < RISE_POLLS:
            return None
        volts = list(self._volts)
        half = RISE_POLLS // 2
        return statistics.median(volts[half:]) - statistics.median(volts[:half]) >= RISE

    async def check_battery(self) -> None:
        level = await self.ask("get battery")
        plug = await self.ask("get battery_power_plugged")
        volts = await self.ask("get battery_v")
        try:
            reading = float(level) if level is not None else None
        except ValueError:
            reading = None
        try:
            self._volts.append(float(volts or ""))
        except ValueError:
            self._volts.clear()     # no voltage: go by the charger flag alone
        self.available = reading is not None
        if reading is None:
            self._off_at = None     # nothing to go by: no countdown left standing
            return
        # The level is worked out from the voltage, which jumps about by
        # several percent as the load and the charger come and go
        self._levels.append(reading)
        battery = max(0, min(100, round(statistics.median(self._levels))))
        self.battery = battery
        if plug in ("true", "false"):
            # The board's charger flag flickers (seen on 2026-12-03 with the
            # charger in: off for seconds at a time). Seen once, it is in;
            # it is out after a minute of readings without it.
            self._no_charger = 0 if plug == "true" else self._no_charger + 1
            if plug == "true" or self.plugged is None or self._no_charger >= UNPLUGGED_POLLS:
                self.plugged = plug == "true"

        self._see_power(plug == "true", self._volts[-1] if self._volts else None)
        self._learn(reading)
        self._last.append({"at": datetime.fromtimestamp(self.now()).astimezone().isoformat(timespec="seconds"),
                           "battery": reading, "volts": self._volts[-1] if self._volts else None, "charger": plug})
        believed = self._believed(battery)

        if self.plugged is not False:
            self._warned.clear()
            self._stay()
            return
        if self._fell == SAG_POLLS:
            await self.notify({"type": "ups_warning", "battery": battery, "message":
                               "The Pi's voltage dropped suddenly: is something charging from it? Unplug it"})
        # In a sag the level means nothing: that warning was the one to give
        passed = {x for x in self.warn_at if battery <= x} if believed else set()
        if passed - self._warned and self.power is not True:
            self._warned |= passed
            await self.notify({"type": "ups_warning", "battery": battery,
                               "message": f"The Pi's own battery is at {battery}%: plug in the Pi's charger"})
        if self.shutdown_at and battery <= self.shutdown_at:
            charging = self._charging()
            if charging or (charging is None and self._volts):
                self._stay()        # gaining, or just started: look a little longer
                return
            self._flat += 1
            if self._flat >= FLAT_POLLS and believed:
                await self._going(battery)
        else:
            self._stay()

    def _believed(self, battery: int) -> bool:
        """Could the level have fallen this far since the last one that made sense? In a sag it can't."""
        if self._sure is None or battery >= self._sure - JUMP - FALL * self._fell:
            self._sure, self._fell = battery, 0
            return True
        self._fell += 1
        return False

    def _stay(self) -> None:
        self._flat = 0
        self._off_at = None
        self._held = False

    async def _going(self, battery: int) -> None:
        """Low for long enough: say so, wait a minute for somebody to say no, then shut down."""
        if self._shut or self.shutdown is None or self.clock() < self._keep_until:
            return
        if self.busy() and battery > self.shutdown_at // 2:
            # Never in the middle of a read while there is some battery left; under half of that it cannot wait
            self._off_at = None
            if not self._held:
                self._held = True
                await self.notify({"type": "ups_warning", "battery": battery, "message":
                                   f"The Pi's own battery is at {battery}%: it turns itself off after this. Plug in its charger"})
            return
        if self._off_at is None:
            self._off_at = self.clock() + COUNTDOWN     # the screens count down from `off_in`
            print(f"[UPS] Battery {battery}% and no charger: shutting down in {COUNTDOWN:.0f} s")
        elif self.clock() >= self._off_at:
            self._shut = True
            self._off_at = None
            print(f"[UPS] Battery {battery}%: shutting down")
            try:
                self.shutdown({"battery": battery, "volts": self._volts[-1] if self._volts else None,
                               "charger": self.plugged, "readings": list(self._last)})
            except ValueError as e:
                print(f"[UPS] Couldn't shut down: {e}")

    async def keep_on(self) -> None:
        """Somebody said no: ask again in a while if it is still low."""
        if self._off_at is None:
            return
        self._keep_until = self.clock() + KEEP_ON
        self._off_at = None
        print("[UPS] Kept on")
        await self._tell()

    # ------------------------------------------------------------------ clock

    async def check_clock(self) -> None:
        """Keep the UPS clock right when there is internet time, and use it when there isn't."""
        if self.board is None or self.clock() < self._clock_due:
            return
        self._clock_due = self.clock() + CLOCK_EVERY
        ups_time = await asyncio.to_thread(read_clock, self.board)
        if ups_time is not None:
            self._answered()
        elif not self.available:
            # Neither its battery nor its clock answers: nothing to set, or to set the time from
            self.clock_state = ("" if await self.synced() else
                                "No internet and no battery board: the time may be wrong until there is internet")
            return
        system = datetime.fromtimestamp(self.now(), timezone.utc)
        if await self.synced():
            if ups_time is not None and abs((ups_time - system).total_seconds()) <= AGREE:
                self.clock_state = "The UPS clock is in step with the internet"
                self._clock_due = self.clock() + CLOCK_SETTLED
                return
            system = datetime.fromtimestamp(self.now(), timezone.utc)
            if await asyncio.to_thread(write_clock, self.board, system):
                self._say(f"UPS clock set from the internet (it read {ups_time})")
                self._said = ""
                self.clock_state = "The UPS clock was set from the internet"
                self._clock_due = self.clock() + CLOCK_SETTLED
            else:
                self._say("Couldn't set the UPS clock")
                self.clock_state = "Couldn't set the UPS clock"
            return

        if ups_time is None or ups_time.year < EARLIEST:
            self.clock_state = "No internet time yet, and the UPS clock has never been set"
            return
        ahead = (ups_time - system).total_seconds()
        if ahead <= BEHIND:
            # In step, or the system clock is ahead (leave that to the internet)
            self.clock_state = ("No internet: the time matches the UPS clock" if ahead >= -BEHIND
                                else "No internet: waiting for it to check the time")
            return
        if self._set_tries >= 3:
            self.clock_state = "Couldn't set the time from the UPS clock"
            return
        # PiSugar's service runs as root, so it can set the system clock
        answer = await self.ask("rtc_rtc2pi")
        if answer is None:
            # Not up yet (both start at boot), or not installed
            self.clock_state = "No internet: waiting for PiSugar's service to set the time"
            self._clock_due = self.clock() + 15
            return
        self._set_tries += 1
        after = datetime.fromtimestamp(self.now(), timezone.utc)
        check = await asyncio.to_thread(read_clock, self.board)
        if answer == "done" and check is not None and abs((check - after).total_seconds()) <= AGREE + 3:
            print(f"[UPS] No internet: system clock set from the UPS clock ({check})")
            self.clock_state = "No internet: the time was set from the UPS clock"
            self._set_tries = 0
        else:
            print(f"[UPS] Setting the system clock from the UPS didn't take ({answer})")
            self.clock_state = "Couldn't set the time from the UPS clock"
            self._clock_due = self.clock() + 5

    # ------------------------------------------------------------------- loop

    def _say(self, what: str) -> None:
        """Into the log, once: not every minute for as long as it stays so."""
        if what != self._said:
            self._said = what
            print("[UPS] " + what)

    def _answered(self) -> None:
        if self.there is False:
            print("[UPS] The battery board is back")
        self.there, self._silent = True, 0

    async def poll(self) -> None:
        self._silent += 1
        await self.check_battery()
        if self.available:
            self._answered()
        await self.check_clock()
        if self._silent >= NO_BOARD and self.there is not False:
            self.there, self.battery = False, None
            self._levels.clear()
            self._sure, self._fell = None, 0
            print("[UPS] No battery board answers: its clock is left alone until it does")
        await self._tell()

    async def _tell(self) -> None:
        state = self.state()
        if state != self._sent:
            self._sent = state
            await self.notify({"type": "ups_state", **state})

    async def run(self) -> None:
        """Forever. Quiet when there is no UPS."""
        while True:
            try:
                await self.poll()
            except Exception as e:  # noqa: BLE001 - never take the prompter down
                print(f"[UPS] {type(e).__name__}: {e}")
            wait = POLL if self.available or self.board is not None else POLL * 6
            if self._off_at is not None:
                wait = min(wait, max(1.0, self._off_at - self.clock()))
            await asyncio.sleep(wait)
