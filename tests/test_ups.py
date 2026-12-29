"""
Tests for the PiSugar UPS (ups.py): battery level, low-battery warnings and
shutdown, and its clock, which stands in when there is no internet time.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from autocue.ups import (
    CLOCK_ADDR,
    Ups,
    _bcd,
    _plain,
    ask_pisugar,
    read_clock,
    write_clock,
)

NOW = datetime(2026, 12, 3, 21, 45, 10, tzinfo=timezone.utc)


class FakeBoard:
    """A PiSugar clock: seven BCD registers at 0x68. Can drop or garble reads."""

    def __init__(self, when=None, fail_every=0, refuse_writes=False):
        self.reg = [0] * 7
        if when is not None:
            self.set(when)
        self.fail_every = fail_every
        self.refuse_writes = refuse_writes
        self.calls = 0
        self.garble: dict[int, int] = {}    # call number -> wrong value
        self.writes: list[tuple[int, int]] = []

    def set(self, when):
        self.reg = [_bcd(when.second), _bcd(when.minute), _bcd(when.hour), when.isoweekday() % 7,
                    _bcd(when.day), _bcd(when.month), _bcd(when.year - 2000)]

    def when(self):
        r = [_plain(x) for x in self.reg]
        return datetime(2000 + r[6], r[5], r[4], r[2], r[1], r[0], tzinfo=timezone.utc)

    def _count(self):
        self.calls += 1
        if self.fail_every and self.calls % self.fail_every == 0:
            raise OSError(121, "Remote I/O error")

    def read(self, address, register):
        assert address == CLOCK_ADDR
        self._count()
        return self.garble.get(self.calls, self.reg[register])

    def write(self, address, register, value):
        assert address == CLOCK_ADDR
        self._count()
        self.writes.append((register, value))
        if not self.refuse_writes:
            self.reg[register] = value


class Service:
    """PiSugar's own service: answers from a table, and sets the system clock."""

    def __init__(self, battery="80", plugged="true", world=None):
        self.answers = {"get battery": battery, "get battery_power_plugged": plugged}
        self.asked: list[str] = []
        self.world = world
        self.rtc2pi = "done"

    async def __call__(self, command):
        self.asked.append(command)
        if command == "rtc_rtc2pi":
            if self.world is not None and self.rtc2pi == "done":
                self.world.system = self.world.board.when().timestamp()
            return self.rtc2pi
        return self.answers.get(command)


class World:
    """Everything a Ups touches, faked."""

    def __init__(self, battery="80", plugged="true", system=NOW, rtc=NOW, synced=True,
                 settings=None, board=True, busy=False):
        self.system = system.timestamp()
        self.mono = 0.0
        self.board = FakeBoard(rtc) if board else None
        self.service = Service(battery, plugged, self)
        self.synced = synced
        self.sent: list[dict] = []
        self.shutdowns = 0
        self.why = None
        self.busy = busy
        self.ups = Ups(self._notify, shutdown=self._shutdown, settings=settings,
                       ask=self.service, board=self.board if board else _NoBoard(),
                       synced=self._synced, now=lambda: self.system, clock=lambda: self.mono, busy=lambda: self.busy)
        if not board:
            self.ups.board = None

    async def _notify(self, message):
        self.sent.append(message)

    async def _synced(self):
        return self.synced

    def _shutdown(self, why):
        self.shutdowns += 1
        self.why = why
        return "Shutting down"

    async def polls(self, n=1, **answers):
        """n readings, 20 seconds apart."""
        for name, value in answers.items():
            self.service.answers[{"battery": "get battery", "volts": "get battery_v", "plugged": "get battery_power_plugged"}[name]] = str(value)
        for _ in range(n):
            await self.ups.poll()
            self.mono += 20

    def warnings(self):
        return [m for m in self.sent if m["type"] == "ups_warning"]


class _NoBoard:
    pass


class TestClockRegisters:
    def test_bcd_round_trip(self):
        """Clock registers hold two decimal digits, one per half byte."""
        assert _bcd(59) == 0x59 and _plain(0x59) == 59
        assert all(_plain(_bcd(n)) == n for n in range(100))

    def test_reads_the_time(self):
        """The seven registers come back as a UTC time."""
        assert read_clock(FakeBoard(NOW)) == NOW

    def test_dropped_reads_are_retried(self):
        """About one read in a hundred fails on the real board: it still reads."""
        assert read_clock(FakeBoard(NOW, fail_every=5)) == NOW

    def test_a_garbled_byte_is_not_believed(self):
        """A reading only counts when the next one agrees, so one wrong byte can't set the time."""
        board = FakeBoard(NOW)
        board.garble = {5: 0x02}    # the day, on the first pass (seen on the real board)
        assert read_clock(board) == NOW

    def test_nonsense_is_no_time(self):
        """Registers that don't make a date (month 0) give None, not an exception."""
        assert read_clock(FakeBoard()) is None

    def test_a_dead_bus_is_no_time(self):
        """No board at all: None."""
        assert read_clock(FakeBoard(NOW, fail_every=1)) is None

    def test_writes_and_checks(self):
        """Setting the clock writes all seven registers and reads them back."""
        board = FakeBoard(datetime(2021, 9, 4, 6, 5, 1, tzinfo=timezone.utc))
        assert write_clock(board, NOW) is True
        assert board.when() == NOW
        assert [r for r, _ in board.writes] == list(range(7))

    def test_a_write_that_does_not_take_is_reported(self):
        """The real board ignores writes through its other address: say so, don't assume."""
        board = FakeBoard(datetime(2021, 9, 4, 6, 5, 1, tzinfo=timezone.utc), refuse_writes=True)
        assert write_clock(board, NOW) is False

    def test_local_time_is_stored_as_utc(self):
        """The clock keeps UTC whatever zone the time is given in."""
        board = FakeBoard()
        summer = datetime(2026, 7, 1, 14, 0, 0, tzinfo=timezone(timedelta(hours=1)))
        assert write_clock(board, summer) is True
        assert board.when() == datetime(2026, 7, 1, 13, 0, 0, tzinfo=timezone.utc)


class TestBattery:
    async def test_level_and_charger(self):
        """The level is rounded, and the charger state is read."""
        w = World(battery="53.930046", plugged="true")
        await w.ups.poll()
        state = w.ups.state()
        assert state["available"] is True and state["battery"] == 54
        assert state["plugged"] is True and state["low"] is False
        assert w.sent[-1]["type"] == "ups_state" and w.sent[-1]["battery"] == 54

    async def test_no_ups_is_quiet(self):
        """No PiSugar service (the PC, a Pi without one): not available, nothing sent twice."""
        w = World(battery=None, plugged=None, board=False)
        await w.ups.poll()
        await w.ups.poll()
        assert w.ups.state()["available"] is False
        assert len(w.sent) == 1 and not w.warnings() and w.shutdowns == 0

    async def test_state_is_only_sent_when_it_changes(self):
        """Screens hear about a change, not every poll."""
        w = World(battery="80")
        await w.ups.poll()
        await w.ups.poll()
        w.service.answers["get battery"] = "79"
        await w.ups.poll()
        await w.ups.poll()
        assert [m["battery"] for m in w.sent if m["type"] == "ups_state"] == [80, 79]

    async def test_the_level_is_steadied(self):
        """Readings wobble by several percent (seen: 51, 58, 52, 54): show the middle of three."""
        w = World(battery="54")
        shown = []
        for reading in ("54", "58", "52", "54", "57", "57", "30", "57"):
            w.service.answers["get battery"] = reading
            await w.ups.poll()
            shown.append(w.ups.battery)
        assert shown == [54, 56, 54, 54, 54, 57, 57, 57]

    async def test_warns_once_per_level(self):
        """On battery: one warning at 20%, another at 10%, not one per poll."""
        w = World(battery="25", plugged="false")
        await w.ups.poll()
        assert not w.warnings()
        w.service.answers["get battery"] = "19"
        for _ in range(4):
            await w.ups.poll()
        assert len(w.warnings()) == 1 and "19%" in w.warnings()[0]["message"]
        assert "The Pi's own battery" in w.warnings()[0]["message"]      # the message is read on phones and laptops, which have batteries too
        assert w.ups.state()["low"] is True
        w.service.answers["get battery"] = "9"
        for _ in range(4):
            await w.ups.poll()
        assert len(w.warnings()) == 2

    async def test_starting_low_warns_once(self):
        """Switched on at 8% without the charger: one warning, not two."""
        w = World(battery="8", plugged="false")
        await w.ups.poll()
        await w.ups.poll()
        assert len(w.warnings()) == 1

    async def test_no_warning_while_charging(self):
        """Low but on the charger: nothing to say."""
        w = World(battery="8", plugged="true")
        await w.ups.poll()
        assert not w.warnings() and w.ups.state()["low"] is False

    async def test_warns_again_after_a_charge(self):
        """Plugging in resets the warnings, so the next run-down warns again."""
        w = World(battery="15", plugged="false")
        await w.ups.poll()
        w.service.answers["get battery_power_plugged"] = "true"
        await w.ups.poll()
        w.service.answers["get battery_power_plugged"] = "false"
        for _ in range(3):
            await w.ups.poll()
        assert len(w.warnings()) == 2

    async def test_charger_flicker_is_ignored(self):
        """The board's charger flag drops out for seconds: one 'out' reading changes nothing."""
        w = World(battery="15", plugged="true")
        await w.ups.poll()
        w.service.answers["get battery_power_plugged"] = "false"
        await w.ups.poll()
        await w.ups.poll()
        assert w.ups.plugged is True and not w.warnings()
        await w.ups.poll()      # the third in a row: it really is out
        assert w.ups.plugged is False and len(w.warnings()) == 1

    async def test_shuts_down_when_nearly_flat(self):
        """At 5% for three minutes on battery: a minute's warning, then the Pi shuts down, once."""
        w = World(battery="5", plugged="false")
        await w.polls(8)
        assert w.ups.state()["off_in"] is None
        await w.polls(1)
        assert w.sent[-1]["type"] == "ups_state" and w.sent[-1]["off_in"] == 60 and w.shutdowns == 0
        await w.polls(2)
        assert w.shutdowns == 0
        await w.polls(1)
        assert w.shutdowns == 1
        assert w.why["battery"] == 5 and w.why["charger"] is False and len(w.why["readings"]) == 12
        assert set(w.why["readings"][0]) == {"at", "battery", "volts", "charger"}
        await w.polls(3)
        assert w.shutdowns == 1

    @pytest.mark.parametrize("on_for", [1, 3, 9, 30, 75])
    async def test_a_load_plugged_in_never_shuts_down(self, on_for):
        """22 Dec 2026: a camera put on to charge from the Pi. Down at once, down while it is in (up to 25
        minutes here), and back when it is pulled out: said once each time, never shut down on."""
        w = World(battery="74", plugged="false")
        await w.polls(5, volts=3.773)
        await w.polls(on_for, battery=5, volts=3.32)
        assert w.ups.state()["off_in"] is None
        said = [m["message"] for m in w.warnings()]
        assert said == (["The Pi's voltage dropped suddenly: is something charging from it? Unplug it"] if on_for > 2 else [])
        await w.polls(5, battery=72, volts=3.76)
        await w.polls(6, battery=6, volts=3.33)
        assert w.shutdowns == 0 and len(w.warnings()) == len(said) + 1

    async def test_a_load_left_in_until_it_is_really_flat(self):
        """Low from the sag, then low for good: it still gives its minute and shuts down."""
        w = World(battery="30", plugged="false")
        await w.polls(3, volts=3.5)
        await w.polls(40, battery=3, volts=3.29)
        assert w.shutdowns == 1 and any(m.get("off_in") == 60 for m in w.sent)

    async def test_sags_that_come_and_go_never_shut_down(self):
        w = World(battery="60", plugged="false")
        for _ in range(12):
            await w.polls(7, battery=4, volts=3.3)
            await w.polls(3, battery=59, volts=3.65)
        assert w.shutdowns == 0 and not any(m.get("off_in") for m in w.sent)

    async def test_a_fall_that_lasts_is_believed(self):
        """A worn battery really can collapse: believed once it could have run down that far."""
        w = World(battery="40", plugged="false")
        await w.polls(5, volts=3.5)
        await w.polls(42, battery=4, volts=3.3)
        assert w.shutdowns == 1

    async def test_an_ordinary_run_down_shuts_down_near_the_level(self):
        """Four percent a minute, much faster than it ever falls: warned and off before it is flat."""
        w = World(battery="30", plugged="false")
        level = 30.0
        while not w.shutdowns and level > 0:
            await w.polls(1, battery=level, volts=round(3.1 + level / 150, 3))
            level -= 0.4
        assert w.shutdowns == 1 and level > 0
        assert [m["battery"] for m in w.warnings()] == [20, 10]

    async def test_somebody_can_keep_it_on(self):
        """Ten minutes, then it asks again."""
        w = World(battery="5", plugged="false")
        await w.polls(9)
        await w.ups.keep_on()
        assert w.sent[-1]["off_in"] is None
        await w.polls(29)
        assert w.shutdowns == 0 and w.ups.state()["off_in"] is None
        await w.polls(6)
        assert w.shutdowns == 1

    async def test_the_charger_going_in_stops_the_countdown(self):
        w = World(battery="5", plugged="false")
        await w.polls(10)
        await w.polls(6, plugged="true")
        assert w.shutdowns == 0 and w.ups.state()["off_in"] is None

    async def test_a_read_is_not_cut_off(self):
        """It says so and waits for the end; under half the level it cannot wait, and still gives its minute."""
        w = World(battery="5", plugged="false", busy=True)
        await w.polls(40)
        assert w.shutdowns == 0 and "after this" in w.warnings()[-1]["message"] and len(w.warnings()) == 2
        w.busy = False
        await w.polls(1)
        assert w.ups.state()["off_in"] == 40 and w.shutdowns == 0
        w.busy = True
        await w.polls(3)
        assert w.shutdowns == 0
        await w.polls(3, battery=2)
        assert any(m.get("off_in") == 60 for m in w.sent[-3:])
        await w.polls(3)
        assert w.shutdowns == 1

    async def test_one_low_reading_does_not_shut_down(self):
        """A single stray low reading is not enough."""
        w = World(battery="4", plugged="false")
        await w.ups.poll()
        w.service.answers["get battery"] = "40"
        await w.ups.poll()
        w.service.answers["get battery"] = "4"
        await w.ups.poll()
        await w.ups.poll()
        assert w.shutdowns == 0

    async def test_no_shutdown_on_the_charger(self):
        """Flat but charging: stay up."""
        w = World(battery="2", plugged="true")
        for _ in range(5):
            await w.ups.poll()
        assert w.shutdowns == 0

    async def _volts(self, w, volts):
        for v in volts:
            await w.polls(1, volts=v)

    async def test_no_shutdown_while_the_voltage_rises(self):
        """The charger flag says out, but the battery is gaining: stay up (2026-12-19)."""
        w = World(battery="3", plugged="false")
        await self._volts(w, [3.5436, 3.5401, 3.5455, 3.5506, 3.5415, 3.5485, 3.5626,
                              3.5659, 3.5601, 3.5645, 3.5700, 3.5783])
        assert w.shutdowns == 0

    async def test_a_falling_voltage_still_shuts_down(self):
        """Really on battery: down once there are enough readings to tell."""
        w = World(battery="4", plugged="false")
        await self._volts(w, [3.30 - 0.002 * i for i in range(13)])
        assert w.shutdowns == 0
        await self._volts(w, [3.274 - 0.002 * i for i in range(5)])
        assert w.shutdowns == 1

    async def test_a_steady_voltage_still_shuts_down(self):
        """Wobble is not charging."""
        w = World(battery="4", plugged="false")
        await self._volts(w, [3.300, 3.303, 3.299, 3.302, 3.298, 3.301, 3.300, 3.302] * 3)
        assert w.shutdowns == 1

    async def test_shuts_down_when_the_charging_stops(self):
        """It was gaining, then the supply went: the protection is still there."""
        w = World(battery="4", plugged="false")
        await self._volts(w, [3.30 + 0.01 * i for i in range(8)])
        assert w.shutdowns == 0
        await self._volts(w, [3.36 - 0.01 * i for i in range(20)])
        assert w.shutdowns == 1

    async def test_shutdown_can_be_turned_off(self):
        """shutdown_at: 0 only warns."""
        w = World(battery="2", plugged="false", settings={"shutdown_at": 0})
        for _ in range(5):
            await w.ups.poll()
        assert w.shutdowns == 0 and w.warnings()

    async def test_a_refused_shutdown_does_not_break_the_loop(self):
        """Off the Pi the power buttons refuse (ValueError): carry on."""
        w = World(battery="2", plugged="false")

        def refuse(_why):
            raise ValueError("Only on the Pi")
        w.ups.shutdown = refuse
        await w.polls(16)
        assert w.ups.state()["battery"] == 2

    async def test_levels_come_from_settings(self):
        """warn_at and shutdown_at are read from the config."""
        w = World(battery="45", plugged="false", settings={"warn_at": [50], "shutdown_at": 0})
        await w.ups.poll()
        assert len(w.warnings()) == 1


class TestClock:
    async def test_internet_time_sets_the_ups_clock(self):
        """With internet time, a wrong UPS clock (2021 out of the box) is put right."""
        w = World(rtc=datetime(2021, 9, 4, 6, 5, 1, tzinfo=timezone.utc), synced=True)
        await w.ups.poll()
        assert w.board.when() == NOW
        assert "set from the internet" in w.ups.state()["clock"]
        assert "rtc_rtc2pi" not in w.service.asked

    async def test_a_right_clock_is_left_alone(self):
        """In step already: nothing is written."""
        w = World(rtc=NOW + timedelta(seconds=1), synced=True)
        await w.ups.poll()
        assert w.board.writes == [] and "in step" in w.ups.state()["clock"]

    async def test_no_internet_takes_the_time_from_the_ups(self):
        """Started on the hotspot: the system clock is behind, the UPS clock is right."""
        stale = NOW - timedelta(days=9)
        w = World(system=stale, rtc=NOW, synced=False)
        await w.ups.poll()
        assert w.service.asked.count("rtc_rtc2pi") == 1
        assert w.system == NOW.timestamp()
        assert "set from the UPS clock" in w.ups.state()["clock"]
        assert w.board.writes == []

    async def test_a_clock_never_set_is_not_used(self):
        """A UPS clock still on its factory date must not turn the system clock back."""
        w = World(system=NOW, rtc=datetime(2021, 9, 4, 6, 5, 1, tzinfo=timezone.utc), synced=False)
        await w.ups.poll()
        assert "rtc_rtc2pi" not in w.service.asked and w.system == NOW.timestamp()
        assert "never been set" in w.ups.state()["clock"]

    async def test_the_system_clock_is_never_turned_back(self):
        """No internet and the UPS clock behind the system clock: leave it."""
        w = World(system=NOW, rtc=NOW - timedelta(hours=2), synced=False)
        await w.ups.poll()
        assert "rtc_rtc2pi" not in w.service.asked and w.board.writes == []

    async def test_without_internet_the_ups_clock_is_not_overwritten(self):
        """Only internet time is good enough to set the UPS clock from."""
        w = World(system=NOW - timedelta(days=9), rtc=NOW, synced=False)
        w.service.rtc2pi = "error"  # PiSugar's service couldn't do it
        await w.ups.poll()
        assert w.board.when() == NOW and w.board.writes == []
        assert "Couldn't" in w.ups.state()["clock"]

    async def test_waits_for_pisugars_service(self):
        """At boot autocue can be up first: keep asking until the service answers."""
        w = World(system=NOW - timedelta(days=9), rtc=NOW, synced=False)
        w.service.rtc2pi = None
        for _ in range(5):
            w.mono += 16
            await w.ups.poll()
        assert w.service.asked.count("rtc_rtc2pi") == 5
        assert "waiting" in w.ups.state()["clock"]
        w.service.rtc2pi = "done"
        w.mono += 16
        await w.ups.poll()
        assert w.system == NOW.timestamp()

    async def test_gives_up_after_three_tries(self):
        """If setting the system clock keeps failing, stop asking."""
        w = World(system=NOW - timedelta(days=9), rtc=NOW, synced=False)
        w.service.rtc2pi = "error"
        for _ in range(6):
            w.mono += 100
            await w.ups.poll()
        assert w.service.asked.count("rtc_rtc2pi") == 3

    async def test_clock_checks_are_spaced_out(self):
        """The clock is checked on its first poll, then left for a while."""
        w = World(rtc=NOW, synced=True)
        await w.ups.poll()
        reads = w.board.calls
        await w.ups.poll()
        assert w.board.calls == reads
        w.mono += 3601
        await w.ups.poll()
        assert w.board.calls > reads

    async def test_internet_arriving_later_corrects_the_ups_clock(self):
        """Hotspot first (clock never set), then Wi-Fi: the next check sets the UPS clock."""
        w = World(rtc=datetime(2021, 9, 4, 6, 5, 1, tzinfo=timezone.utc), synced=False)
        await w.ups.poll()
        assert w.board.writes == []
        w.synced = True
        w.mono += 61
        await w.ups.poll()
        assert w.board.when() == NOW

    async def test_an_unsettable_clock_is_reported(self):
        """A board that won't take the time says so in the settings line."""
        w = World(rtc=datetime(2021, 9, 4, 6, 5, 1, tzinfo=timezone.utc), synced=True)
        w.board.refuse_writes = True
        await w.ups.poll()
        assert "Couldn't set the UPS clock" in w.ups.state()["clock"]

    async def test_no_board_no_clock(self):
        """Without the I2C bus the battery still works and the clock is left alone."""
        w = World(board=False)
        await w.ups.poll()
        assert w.ups.state()["battery"] == 80 and w.ups.state()["clock"] == ""


class TestNoBoard:
    """The board taken out of the Pi (it ran without one from 2026-12-22), or answering only now and then."""

    class Out(FakeBoard):
        """The I2C bus is there, and nothing answers on it."""

        out = True

        def _count(self):
            super()._count()
            if self.out:
                raise OSError(121, "Remote I/O error")

    def world(self, synced=True):
        w = World(synced=synced)
        w.ups.board = w.board = self.Out(NOW)
        w.service.answers = {}
        return w

    async def test_it_is_said_once_and_its_clock_left_alone(self, capsys):
        """An hour without one: one line in the log, no write tried, and every screen told there is none."""
        w = self.world()
        await w.polls(180)
        assert w.board.writes == [] and w.ups.state()["board"] is False and w.ups.state()["clock"] == ""
        assert capsys.readouterr().out.count("[UPS]") == 1
        assert [m["board"] for m in w.sent if m["type"] == "ups_state"] == [None, False]
        assert w.warnings() == [] and w.shutdowns == 0

    async def test_not_said_at_the_first_miss(self):
        """Two minutes of silence, not one: PiSugar's service starts after the prompter does."""
        w = self.world()
        await w.polls(5)
        assert w.ups.state()["board"] is None

    async def test_it_is_noticed_again_by_itself(self, capsys):
        """Put back: its battery shows, and its clock is set again, with nothing pressed."""
        w = self.world()
        await w.polls(12)
        w.board.out = False
        w.board.set(NOW - timedelta(hours=3))
        w.service.answers = {"get battery": "64", "get battery_power_plugged": "true"}
        await w.polls(4)
        assert w.ups.state()["board"] is True and w.ups.state()["battery"] == 64 and w.board.when() == NOW
        assert "The battery board is back" in capsys.readouterr().out

    async def test_a_board_that_answers_now_and_then_is_there(self):
        """One answer in five, as the real one does on a bad day: still a board, and never "none"."""
        w = self.world()
        for n in range(60):
            w.service.answers = {"get battery": "50", "get battery_power_plugged": "true"} if n % 5 == 0 else {}
            await w.polls()
            assert w.ups.state()["board"] is True

    async def test_without_internet_the_clock_is_said_to_be_doubtful(self):
        """No board and no internet: nothing keeps the time, and System says so."""
        w = self.world(synced=False)
        await w.polls(10)
        assert "the time may be wrong" in w.ups.state()["clock"] and "rtc_rtc2pi" not in w.service.asked

    async def test_a_level_from_before_is_forgotten(self):
        """80% before it was taken out, 12% when it is back: a new start, not a sudden sag."""
        w = World(battery="80", plugged="false")
        await w.polls(3)
        w.service.answers = {}
        w.ups.board = w.board = self.Out(NOW)
        await w.polls(8)
        assert w.ups.state()["battery"] is None
        w.service.answers = {"get battery": "60", "get battery_power_plugged": "true"}
        await w.polls(4)
        assert w.ups.state()["battery"] == 60 and w.warnings() == []


class TestPiSugarService:
    async def test_asks_over_tcp(self, unused_tcp_port):
        """One command out, 'name: value' back."""
        import asyncio

        async def handle(reader, writer):
            line = (await reader.readline()).decode().strip()
            writer.write({"get battery": b"battery: 53.930046\n"}.get(line, b"error: nope\n"))
            await writer.drain()
            writer.close()
        srv = await asyncio.start_server(handle, "127.0.0.1", unused_tcp_port)
        try:
            assert await ask_pisugar("get battery", port=unused_tcp_port) == "53.930046"
        finally:
            srv.close()
            await srv.wait_closed()

    async def test_nothing_listening(self, unused_tcp_port):
        """No PiSugar service: None, quickly, no exception."""
        assert await ask_pisugar("get battery", port=unused_tcp_port, timeout=1) is None


class TestServerRoute:
    async def test_ups_route(self, tmp_path, monkeypatch):
        """GET /ups gives the state; the low-battery shutdown is the Shut down button's action."""
        from autocue.server import WebServer
        monkeypatch.chdir(tmp_path)
        srv = WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"))
        assert ("GET", "/ups") in {(r.method, r.resource.canonical) for r in srv.app.router.routes()}
        state = json.loads((await srv._handle_ups(None)).body)
        assert state == {"available": False, "board": None, "battery": None, "plugged": None,
                         "low": False, "clock": "", "minutes_left": None, "off_in": None}
        srv.power.available = False
        with pytest.raises(ValueError):
            srv.ups.shutdown({"battery": 5})
