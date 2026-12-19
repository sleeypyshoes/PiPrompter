"""
How long each battery has left, the watts the box draws, and whether it is
on USB-C power: all worked out from how the levels move, because neither
battery says.
"""

import random
from pathlib import Path

import pytest

from autocue import battery as b
from autocue.ups import Ups

STATIC = Path(__file__).parent.parent / "src" / "autocue" / "static"


class Box:
    """The V-lock battery under a load, polled once a minute."""

    def __init__(self, percent=99.0, usual_w=0, powered=True):
        self.percent, self.t, self.power, self.there = percent, 0.0, powered, True
        self.saved = []
        self.batt = b.Battery(self._notify, settings={"address": "AA", "usual_w": usual_w}, source=self,
                              remember=self.saved.append, clock=lambda: self.t, powered=lambda: self.power)
        self.batt.active = True

    async def _notify(self, message):
        pass

    async def read(self):
        return {"percent": int(self.percent), "temp_c": 25.0, "name": "X99", "address": "AA"} if self.there else None

    async def run(self, minutes, watts):
        for _ in range(minutes):
            self.t += 60
            self.percent = min(100.0, self.percent - watts / 60 / b.CAPACITY_WH * 100)
            await self.batt.poll()
        return self.batt.state()


class TestTheVLock:
    @pytest.mark.parametrize("watts", [7, 13, 30])
    async def test_watts_and_time_left(self, watts):
        s = await Box().run(60, watts)
        assert abs(s["watts"] - watts) <= max(1, 0.15 * watts) and s["on_mains"] is False
        true = s["percent"] / 100 * b.CAPACITY_WH / watts * 60
        assert abs(s["minutes_left"] - true) < 0.2 * true

    async def test_nothing_is_made_up_before_it_falls(self):
        s = await Box().run(3, 13)
        assert s["watts"] is None and s["minutes_left"] is None

    async def test_last_times_watts_do_until_then(self):
        s = await Box(usual_w=10).run(2, 10)
        assert s["watts"] == 10 and 560 <= s["minutes_left"] <= 600

    async def test_the_watts_are_kept_for_next_time(self):
        box = Box()
        await box.run(60, 13)
        assert box.saved and abs(box.saved[-1]["usual_w"] - 13) <= 2 and len(box.saved) <= 3

    async def test_a_lighter_load_gives_more_time_and_is_not_mains(self):
        box = Box()
        before = await box.run(40, 15)
        for _ in range(60):
            after = await box.run(1, 5)
            assert after["on_mains"] is False
        assert after["minutes_left"] > before["minutes_left"]

    async def test_a_level_that_stands_still_is_mains(self):
        box = Box()
        await box.run(30, 13)
        s = await box.run(30, 0)
        assert s["on_mains"] is True and s["minutes_left"] is None and s["watts"] is None

    async def test_a_level_that_climbs_is_mains_at_once(self):
        box = Box(percent=60)
        await box.run(30, 13)
        s = await box.run(5, -60)
        assert s["on_mains"] is True
        s = await box.run(20, 13)       # and off it again
        assert s["on_mains"] is False and s["watts"]

    async def test_off_the_plate_with_power_is_mains(self):
        box = Box()
        await box.run(30, 13)
        box.there = False
        assert (await box.run(3, 0))["on_mains"] is True

    async def test_the_pisugar_alone_is_not_mains(self):
        box = Box()
        await box.run(30, 13)
        box.power = False
        s = await box.run(30, 0)
        assert s["on_mains"] is False and s["minutes_left"] is None

    async def test_power_not_known_is_never_called_mains(self):
        box = Box(powered=None)
        await box.run(30, 13)
        assert (await box.run(40, 0))["on_mains"] is None


class Sugar:
    """The PiSugar, its voltage and level wobbling as they do, its flag mostly wrong."""

    def __init__(self, level=80.0, settings=None):
        self.rand = random.Random(4)
        self.level, self.t, self.plugged = level, 0.0, True
        self.saved, self.shutdowns = [], 0
        self.ups = Ups(self._notify, shutdown=self._down, settings=settings, ask=self._ask, board=object(),
                       clock=lambda: self.t, remember=self.saved.append)

    async def _notify(self, message):
        pass

    def _down(self):
        self.shutdowns += 1

    async def _ask(self, command):
        wobble = self.rand.uniform(-0.004, 0.004)
        if command == "get battery":
            return str(self.level + wobble * 100)
        if command == "get battery_v":
            return str(3.3 + self.level * 0.008 + (0.06 if self.plugged else 0) + wobble)
        return "true" if self.plugged and self.rand.random() < 0.2 else "false"

    async def run(self, minutes, per_hour):
        for _ in range(minutes * 3):
            self.t += 20
            self.level = max(0.0, min(100.0, self.level + per_hour / 180))
            await self.ups.check_battery()
        return self.ups.state()


class TestThePiSugar:
    async def test_a_flickering_flag_is_still_power(self):
        sugar = Sugar()
        await sugar.run(5, 10)
        for _ in range(120):
            s = await sugar.run(1, 5)
            assert s["plugged"] is True and s["minutes_left"] is None

    async def test_unplugged_it_says_how_long(self):
        sugar = Sugar()
        await sugar.run(10, 5)
        sugar.plugged = False
        assert (await sugar.run(5, -30))["plugged"] is False
        s = await sugar.run(12, -30)
        true = (sugar.level - 5) / 30 * 60      # until the Pi shuts itself down
        assert abs(s["minutes_left"] - true) < 0.25 * true
        assert sugar.saved and abs(sugar.saved[-1] - 30) < 8

    async def test_last_times_rate_does_at_first(self):
        sugar = Sugar(settings={"usual_per_hour": 30})
        await sugar.run(10, 5)
        sugar.plugged = False
        assert (await sugar.run(5, -30))["minutes_left"] is not None

    async def test_plugged_in_again(self):
        sugar = Sugar()
        await sugar.run(10, 5)
        sugar.plugged = False
        await sugar.run(20, -30)
        sugar.plugged = True
        s = await sugar.run(6, 10)
        assert s["plugged"] is True and s["minutes_left"] is None


class TestTheScreens:
    def test_both_pages_show_time_watts_and_ac(self):
        for name in ("index.html", "remote.html"):
            page = (STATIC / name).read_text(encoding="utf-8")
            assert "battTime(" in page and "AC power" in page and "minutes_left" in page and ".watts" in page

    def test_the_batteries_keep_clear_of_the_ready_screens_buttons(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "body.has-batt #editor-container.standby > #standby { padding-bottom: 7vh; }" in page
        assert "box.classList.toggle('line', !reading);" in page
