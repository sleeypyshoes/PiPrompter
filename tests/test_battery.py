"""
The V-lock battery the box runs from (battery.py): read over Bluetooth,
shown on every screen, kept off the radio while the cameras are told to
start or stop, and never written to.
"""

import asyncio
import re
from pathlib import Path

import pytest

from autocue import battery as b
from tests.test_recorder import Request
from tests.test_recorder import server as server  # noqa: F401 - the fixture

STATIC = Path(b.__file__).parent / "static"
X99 = "02:00:00:00:00:17"


# --------------------------------------------------------------- stand-ins

class Device:
    def __init__(self, address=X99, name="SmallRig-X99"):
        self.address, self.name = address, name


class World:
    """A battery, the scanner that finds it and the client that reads it."""

    def __init__(self, percent=16, temp=(0x9B, 0x0A), present=True, fail_reads=0):
        self.percent, self.temp, self.present = percent, temp, present
        self.fail_reads = fail_reads
        self.scans = 0
        self.connects = []
        world = self

        class Scanner:
            @staticmethod
            async def find_device_by_address(address, timeout):
                world.scans += 1
                return Device(address) if world.present else None

            @staticmethod
            async def find_device_by_filter(test, timeout):
                world.scans += 1
                if not world.present:
                    return None
                dev = Device()
                return dev if test(dev, None) else None

        class Client:
            def __init__(self, device, timeout):
                self.device = device

            async def __aenter__(self):
                world.connects.append(self.device)
                if not world.present or world.fail_reads:
                    world.fail_reads = max(0, world.fail_reads - 1)
                    raise TimeoutError("connect timed out")
                return self

            async def __aexit__(self, *exc):
                return False

            async def read_gatt_char(self, uuid):
                if uuid == b.BATTERY_LEVEL:
                    return bytearray([world.percent])
                if uuid == b.TEMPERATURE:
                    if world.temp is None:
                        raise OSError("no temperature")
                    return bytearray(world.temp)
                raise AssertionError(uuid)

        self.Scanner, self.Client = Scanner, Client

    def source(self, address=""):
        return b.VLockBleSource(address, scanner=self.Scanner, client=self.Client)


class Screens:
    def __init__(self):
        self.got = []

    async def __call__(self, message):
        self.got.append(message)

    def of(self, kind):
        return [m for m in self.got if m["type"] == kind]


def battery(world=None, settings=None, remembered=None, **kw):
    screens = Screens()
    world = world or World()
    keep = remembered if remembered is not None else []
    batt = b.Battery(screens, settings=settings, remember=keep.append,
                     source=kw.pop("source", None) or world.source((settings or {}).get("address", "")),
                     now=lambda: 1000.0)
    batt.active = True
    return batt, screens, world


# ---------------------------------------------------------------- readings

class TestReadings:
    def test_battery_level_byte_is_the_percent(self):
        """0x2A19 is one byte of percent."""
        assert b.percent_of(bytearray([16])) == 16
        assert b.percent_of(bytes([0])) == 0 and b.percent_of(bytes([100])) == 100

    def test_a_level_that_cannot_be_is_none(self):
        """An empty read or a value over 100 is not believed."""
        assert b.percent_of(b"") is None and b.percent_of(None) is None
        assert b.percent_of(bytes([180])) is None

    def test_temperature_is_hundredths_of_a_degree(self):
        """0x2A6E: 2435 is 24.35 degrees, little endian."""
        assert b.temperature_of((2435).to_bytes(2, "little")) == 24.35
        assert b.temperature_of(bytes([0x9B, 0x0A])) == 27.15

    def test_temperature_below_freezing(self):
        """It is signed: a cold shoot reads below zero."""
        assert b.temperature_of((-550).to_bytes(2, "little", signed=True)) == -5.5

    def test_a_short_temperature_read_is_none(self):
        assert b.temperature_of(b"\x01") is None and b.temperature_of(None) is None


class TestLevels:
    @pytest.mark.parametrize("percent, level", [(21, "ok"), (20, "low"), (11, "low"), (10, "critical"), (0, "critical")])
    def test_the_boundaries(self, percent, level):
        """20% and under is low, 10% and under critical."""
        assert b.level_of(percent, 20, 10) == level

    def test_no_reading_is_unknown(self):
        assert b.level_of(None, 20, 10) == "unknown"


class TestSettings:
    def test_defaults(self):
        s = b.settings_of(None)
        assert s == {"source": "vlock_ble", "address": "", "interval_s": 60, "low_percent": 20, "critical_percent": 10,
                     "usual_w": 0}

    def test_nonsense_is_put_right(self):
        """A source that does not exist, numbers out of range, critical above low."""
        s = b.settings_of({"source": "mains", "interval_s": 1, "low_percent": 15, "critical_percent": 30,
                           "address": " 02:00:00:00:00:17 ", "colour": "red"})
        assert s["source"] == "vlock_ble" and s["interval_s"] == 15
        assert s["critical_percent"] == 14 and s["address"] == X99 and "colour" not in s

    def test_a_change_keeps_the_rest(self):
        s = b.settings_of({"address": X99, "low_percent": 25}, {"interval_s": 120})
        assert s["address"] == X99 and s["low_percent"] == 25 and s["interval_s"] == 120


# ---------------------------------------------------------------- the source

class TestTheBluetoothSource:
    async def test_reads_level_temperature_and_name(self):
        world = World()
        got = await world.source().read()
        assert got == {"percent": 16, "temp_c": 27.15, "name": "SmallRig-X99", "address": X99}

    async def test_the_device_found_is_used_again_without_a_scan(self):
        world = World()
        source = world.source()
        await source.read()
        await source.read()
        assert world.scans == 1 and len(world.connects) == 2

    async def test_it_looks_again_when_the_remembered_one_fails(self):
        world = World()
        source = world.source()
        await source.read()
        world.fail_reads = 1
        got = await source.read()
        assert got["percent"] == 16 and world.scans == 2

    async def test_not_found_is_none(self):
        world = World(present=False)
        assert await world.source().read() is None

    async def test_no_temperature_still_gives_the_level(self):
        world = World(temp=None)
        got = await world.source().read()
        assert got["percent"] == 16 and got["temp_c"] is None

    def test_nothing_is_ever_sent_to_the_battery(self):
        """Its other services switch outputs off and update firmware: only reads, ever."""
        text = Path(b.__file__).read_text(encoding="utf-8")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        for forbidden in ("write_gatt", "start_notify", "write_gatt_descriptor", ".pair(", "FFE1", "FFE3", "FFF2", "FEE1"):
            assert forbidden.lower() not in code.lower(), forbidden
        assert not re.search(r"\.write\(", code)


# ---------------------------------------------------------------- the battery

class TestPolling:
    async def test_a_reading_reaches_the_screens(self):
        batt, screens, _ = battery()
        await batt.poll()
        (msg,) = screens.of("battery")
        assert msg["percent"] == 16 and msg["level"] == "low" and msg["connected"] is True
        assert msg["temp_c"] == 27.15 and msg["available"] is True
        assert msg["volts"] is None and msg["minutes_left"] is None and msg["source"] == "vlock_ble"

    async def test_the_battery_found_is_remembered(self):
        """So a second SmallRig battery nearby is not taken for it."""
        kept = []
        batt, _, _ = battery(remembered=kept)
        await batt.poll()
        assert kept[-1]["address"] == X99 and batt.settings["address"] == X99

    async def test_never_found_is_missing_and_the_loop_goes_on(self):
        batt, screens, world = battery(World(present=False))
        await batt.poll()
        assert screens.of("battery")[-1]["level"] == "missing"
        world.present = True
        await batt.poll()
        assert screens.of("battery")[-1]["level"] == "low"

    async def test_off_the_plate_shows_missing_then_comes_back(self):
        """One missed poll can be the phone app holding it; two in a row and it is missing."""
        batt, screens, world = battery()
        await batt.poll()
        world.present = False
        await batt.poll()
        assert batt.state()["level"] == "low" and batt.state()["connected"] is False
        await batt.poll()
        assert screens.of("battery")[-1]["level"] == "missing" and screens.of("battery")[-1]["error"]
        world.present = True
        await batt.poll()
        assert screens.of("battery")[-1]["level"] == "low"

    async def test_a_connect_that_hangs_is_given_up(self, monkeypatch):
        monkeypatch.setattr(b, "POLL_LIMIT", 0.05)

        class Hangs:
            async def read(self):
                await asyncio.sleep(10)
        batt, screens, _ = battery(source=Hangs())
        await batt.poll()
        assert screens.of("battery")[-1]["level"] == "missing"

    async def test_a_read_error_is_missing(self):
        class Breaks:
            async def read(self):
                raise OSError("Operation already in progress")
        batt, screens, _ = battery(source=Breaks())
        await batt.poll()
        assert screens.of("battery")[-1]["level"] == "missing"
        assert "already in progress" in screens.of("battery")[-1]["error"]

    async def test_only_changes_are_sent(self):
        batt, screens, _ = battery()
        await batt.poll()
        await batt.poll()
        assert len(screens.of("battery")) == 1

    async def test_critical_is_told_once(self):
        batt, screens, world = battery(World(percent=9))
        await batt.poll()
        await batt.poll()
        (warning,) = screens.of("battery_warning")
        assert "9%" in warning["message"]
        world.percent = 50
        await batt.poll()
        world.percent = 8
        await batt.poll()
        assert len(screens.of("battery_warning")) == 2

    async def test_off_shows_nothing(self):
        batt, screens, _ = battery(settings={"source": "off"}, source=None)
        batt.source = None
        await batt.tell()
        state = screens.of("battery")[-1]
        assert state["level"] == "off" and state["available"] is False

    async def test_without_bluetooth_it_is_not_available(self):
        """On a PC with nothing reading it, the screens hide it."""
        batt, _, _ = battery()
        batt.active = False
        assert batt.state()["available"] is False

    async def test_forget_lets_the_next_battery_be_taken(self):
        kept = []
        batt, _, _ = battery(settings={"address": X99}, remembered=kept)
        state = await batt.forget()
        assert state["settings"]["address"] == "" and kept[-1]["address"] == ""

    async def test_the_wired_monitor_is_not_built_yet(self):
        batt, _, _ = battery(settings={"source": "ina219"}, source=b.Ina219Source())
        await batt.poll()
        assert batt.state()["level"] == "missing"


class TestKeepingOffTheCamerasRadio:
    async def test_a_poll_under_way_is_called_off(self):
        started, finished = asyncio.Event(), []

        class Slow:
            async def read(self):
                started.set()
                await asyncio.sleep(5)
                finished.append(True)
                return {"percent": 50}
        batt, screens, _ = battery(source=Slow())
        polling = asyncio.create_task(batt.poll_once())
        await started.wait()
        async with batt.hold():
            assert polling.done() or batt._poll_task is None or batt._poll_task.done()
        await polling
        assert not finished and not screens.of("battery")

    async def test_no_poll_starts_while_held(self):
        batt, screens, world = battery()
        async with batt.hold():
            await batt.poll_once()
        assert not world.connects and not screens.of("battery")
        await batt.poll_once()
        assert world.connects

    async def test_the_run_loop_survives_and_can_be_stopped(self, monkeypatch):
        batt, screens, _ = battery(settings={"interval_s": 15})
        task = asyncio.create_task(batt.run())
        for _ in range(50):
            if screens.of("battery"):
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert screens.of("battery")


# ---------------------------------------------------------------- the server

class TestTheServer:
    async def test_init_carries_both_batteries(self):
        """A page that reconnects shows both straight away."""
        source = Path(b.__file__).with_name("server.py").read_text(encoding="utf-8")
        block = source[source.index('"type": "init"'):source.index("async for msg in ws")]
        assert '"battery": self.battery.state()' in block and '"ups": self.ups.state()' in block

    async def test_settings_are_saved_and_answered(self, server):
        response = await server._handle_battery_save(Request({"low_percent": 25, "interval_s": 30}))
        import json
        state = json.loads(response.text)
        assert state["settings"]["low_percent"] == 25 and server.saved["battery"]["interval_s"] == 30

    async def test_settings_that_are_not_an_object_are_refused(self, server):
        response = await server._handle_battery_save(Request([1, 2]))
        assert response.status == 400

    async def test_forget(self, server):
        await server._handle_battery_save(Request({"address": X99}))
        response = await server._handle_battery_forget(None)
        import json
        assert json.loads(response.text)["settings"]["address"] == ""
        assert server.saved["battery"]["address"] == ""

    async def test_the_cameras_start_with_the_battery_held_off(self, server):
        held = []

        class Cameras:
            name = "sony_ble"

            async def roll(self):
                held.append(server.battery._held)
                return []

            async def cut(self):
                held.append(server.battery._held)
                return []
        server.recorder = Cameras()
        await server._roll(True)
        await server._roll(False)
        assert held == [1, 1] and server.battery._held == 0


class TestThePages:
    def test_the_prompter_shows_both_batteries_in_a_corner(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert 'id="batt-float"' in page and 'id="bf-vlock"' in page and 'id="bf-pi"' in page
        for kind in ("case 'battery':", "case 'battery_warning':", "case 'ups_state':"):
            assert kind in page
        assert "battVlock = data.battery" in page and "battUps = data.ups" in page
        # It takes no taps and is read through the glass like the rest
        assert re.search(r"#batt-float \{[^}]*pointer-events: none", page)
        assert "#batt-float.mh" in page

    def test_the_remote_has_a_pill_a_banner_and_settings(self):
        page = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert 'id="batt-pill"' in page and 'id="batt-banner"' in page
        assert "case 'battery':" in page and "fetchBattery()" in page
        assert "['Battery', 'Devices', 'Wi-Fi', 'System', 'Software update']" in page
        for field in ("bt-source", "bt-interval", "bt-low", "bt-critical", "bt-forget"):
            assert f'id="{field}"' in page
        assert "min-height: 44px" in page and "inset: -12px -4px" in page

    def test_no_em_dashes_in_what_was_added(self):
        """House style."""
        assert "\u2014" not in Path(b.__file__).read_text(encoding="utf-8")
