"""The settings that come along to the reader's other machine, and the ones that stay."""
import json

import pytest

import autocue.config as config_mod
from autocue import carried
from autocue.carried import Carried, now_in
from autocue.config import DEFAULT_CONFIG, load_config, save_config
from autocue.server import WebServer

LIGHT = {"theme": "light", "highlightColor": "#c2410c", "textColor": "#161616", "dimColor": "#a8a295", "backgroundColor": "#f7f4ec"}


class Machine:
    """One prompter with its own settings file and shared folder. `use` makes it the one this program is."""

    def __init__(self, folder, patch):
        self.folder, self.patch, self.now = folder, patch, 1000.0
        folder.mkdir()
        self.use()
        self.server = WebServer(takes_dir=str(folder / "takes"), samples_dir=str(folder / "samples"), scripts_folder=str(folder / "scripts"))
        self.sent = []

        async def capture(message):
            self.sent.append(message)
        self.server.broadcast = capture
        self.carried = Carried(self.server, clock=lambda: self.now)

    def use(self):
        self.patch.chdir(self.folder)
        self.patch.setenv("GORILLAGEAR_STUDIO_DIR", str(self.folder / "studio"))

    def change(self, part, **values):
        self.use()
        config = load_config()
        config[part].update(values)
        assert save_config(config)

    async def look(self):
        self.use()
        return await self.carried.look()

    def listed(self):
        self.use()
        return carried.listed(self.carried.own)

    def config(self):
        self.use()
        return load_config()

    def leave(self, values, version=1):
        """What Studio does with the other machine's."""
        self.use()
        self.carried.waiting.parent.mkdir(exist_ok=True)
        self.carried.waiting.write_text(json.dumps({"version": version, "values": values}))


@pytest.fixture
def pair(tmp_path, monkeypatch):
    return Machine(tmp_path / "pi", monkeypatch), Machine(tmp_path / "laptop", monkeypatch)


async def swap(a, b):
    """Both look, Studio swaps the lists, and both look again."""
    await a.look()
    await b.look()
    a.leave(b.listed())
    b.leave(a.listed())
    return await a.look(), await b.look()


class TestSettingsComeAlong:
    async def test_a_new_machine_takes_what_was_set_up_before(self, pair):
        """What was chosen on the Pi long ago is on a laptop where nothing was chosen, and is used straight away."""
        pi, laptop = pair
        pi.change("display", lineHeight=2.1, **LIGHT)
        pi.change("tracking", scroll_feel="slower", mover="steady", steady_wpm=120, skip_headers=True)
        taken = await swap(pi, laptop)
        assert taken[0] == []
        assert set(taken[1]) == {"display.lineHeight", "look", "tracking.scroll_feel", "tracking.mover", "tracking.steady_wpm", "tracking.skip_headers"}
        config = laptop.config()
        assert config["display"]["lineHeight"] == 2.1 and config["display"]["textColor"] == "#161616" and config["display"]["skipHeaders"] is True
        assert laptop.server.settings["theme"] == "light" and laptop.server.settings["lineHeight"] == 2.1
        assert laptop.server.mover.steady and laptop.server.mover.speed == 120
        assert {"tracking", "mover"} <= laptop.server.apply_requested
        assert {"settings_updated", "tracking_settings_updated", "mover"} <= {m["type"] for m in laptop.sent}

    async def test_the_latest_change_counts_both_ways(self, pair):
        """Changed on one, then on the other: both end with the last one, and nothing goes back and forth after that."""
        pi, laptop = pair
        await swap(pi, laptop)
        pi.change("display", lineHeight=2.0)
        pi.now = 2000.0
        assert (await swap(pi, laptop))[1] == ["display.lineHeight"]
        laptop.change("display", lineHeight=1.2)
        laptop.now = 5.0        # its clock is far behind, and the change still comes after the one it took
        assert (await swap(pi, laptop))[0] == ["display.lineHeight"]
        assert pi.config()["display"]["lineHeight"] == laptop.config()["display"]["lineHeight"] == 1.2
        assert await swap(pi, laptop) == ([], [])

    async def test_back_to_the_usual_comes_along_too(self, pair):
        """Putting a setting back to how it came out of the box is a change like any other."""
        pi, laptop = pair
        pi.change("tracking", follow="classic")
        await swap(pi, laptop)
        laptop.change("tracking", follow="smooth")
        assert (await swap(pi, laptop))[0] == ["tracking.follow"]

    async def test_both_had_chosen_before_they_met(self, pair):
        """Nobody knows which is newer: each keeps its own until one is changed."""
        pi, laptop = pair
        pi.change("display", lineHeight=2.0)
        laptop.change("display", lineHeight=1.2)
        assert await swap(pi, laptop) == ([], [])
        pi.change("display", lineHeight=1.9)
        assert (await swap(pi, laptop))[1] == ["display.lineHeight"]

    async def test_whether_sound_is_cleaned_by_itself_stays_on_its_machine(self, pair):
        """27 Dec 2026: a Pi that waits to be asked stopped the laptop cleaning a voiceover. A list that still says so changes nothing."""
        pi, laptop = pair
        await swap(pi, laptop)
        pi.change("cleaning", processing="manual", preset="podcast")
        await swap(pi, laptop)
        assert laptop.server.cleaning.settings["preset"] == "podcast" and laptop.server.cleaning.settings["processing"] == "auto"
        older = pi.listed()
        older["cleaning"] = {"value": {**older["cleaning"]["value"], "preset": "voiceover", "processing": "manual", "auto": False}, "at": 9_000_000_000_000}
        laptop.leave(older)
        await laptop.look()
        assert laptop.server.cleaning.settings["processing"] == "auto"

    async def test_the_cleaning_is_one_choice(self, pair):
        """The profile in use on the other machine takes it, and whether sound is sent away stays as it was there."""
        pi, laptop = pair
        await swap(pi, laptop)
        pi.change("cleaning", preset="podcast", level="firm", gaps=6, enhance="auphonic")
        assert (await swap(pi, laptop))[1] == ["cleaning"]
        assert laptop.server.cleaning.settings["preset"] == "podcast" and laptop.server.cleaning.settings["enhance"] == "off"
        profiles = laptop.config()["sound_profiles"]
        assert profiles["list"][profiles["current"]]["settings"]["preset"] == "podcast"
        assert await swap(pi, laptop) == ([], [])


class TestWhatStays:
    async def test_one_machines_own_things_are_never_listed(self, pair):
        """Its screen and glass, sound devices, folders, keys and the open microphone."""
        pi, _ = pair
        pi.change("display", fontSize=90, mirrorHorizontal=True, mirrorMenus=True, eyeLine=50, sideMargin=20)
        pi.change("remote_access", pin="123456")
        pi.change("voice_control", on=True)
        pi.change("line_check", gain_db=6.0, audio_rate=48000, enabled=True)
        config = pi.config()
        config.update(audio_device=3, scripts_folder="/mnt/ssd/scripts")
        save_config(config)
        await pi.look()
        assert pi.listed() == {}

    async def test_nothing_changes_in_the_middle_of_a_read(self, pair, monkeypatch):
        """It waits until the read is over."""
        pi, _ = pair
        await pi.look()
        pi.leave({"display.lineHeight": {"value": 2.5, "at": 99}})
        monkeypatch.setattr(pi.server, "_busy_with", lambda: ["prompting"])
        assert await pi.look() == []
        monkeypatch.setattr(pi.server, "_busy_with", lambda: [])
        assert await pi.look() == ["display.lineHeight"]

    @pytest.mark.parametrize(("name", "value"), [
        ("display.lineHeight", 40), ("display.lineHeight", True), ("display.fontFamily", "x;} body{display:none"), ("display.fontSize", 90),
        ("tracking.follow", "backwards"), ("tracking.steady_wpm", 9000), ("tracking.nothing", 1), ("remote_access.pin", "1"), ("cleaning", {"preset": "loud"}),
        ("look", {**LIGHT, "textColor": "red;"}), ("look", "light"), ("line_check.audio_bits", 32.5), ("", 1)])
    async def test_what_makes_no_sense_is_left(self, pair, name, value):
        """Only what a screen here could have chosen is taken."""
        pi, _ = pair
        before = pi.config()
        pi.leave({name: {"value": value, "at": 99}})
        assert await pi.look() == []
        assert pi.config() == before and pi.listed() == {}

    async def test_a_list_of_a_newer_version_or_a_damaged_one(self, pair):
        """Neither is taken, and neither stops anything."""
        pi, _ = pair
        pi.leave({"display.lineHeight": {"value": 2.5, "at": 99}}, version=2)
        assert await pi.look() == []
        pi.carried.waiting.write_text("{")
        assert await pi.look() == []

    async def test_a_full_drive_is_tried_again(self, pair, monkeypatch):
        """Settings that couldn't be saved are not said to have been taken."""
        pi, _ = pair
        await pi.look()
        pi.leave({"display.lineHeight": {"value": 2.5, "at": 99}})
        monkeypatch.setattr(carried, "save_config", lambda c: False)
        assert await pi.look() == [] and pi.listed() == {}
        monkeypatch.setattr(carried, "save_config", config_mod.save_config)
        assert await pi.look() == ["display.lineHeight"]


class TestTheUsual:
    def test_everything_out_of_the_box_makes_sense(self):
        """What a new prompter has would be taken by another one."""
        for name, value in now_in(DEFAULT_CONFIG).items():
            assert carried.makes_sense(name, value), name

    def test_every_font_offered_is_known(self):
        """A font added to the page has to be added here."""
        from pathlib import Path
        page = Path(carried.__file__).with_name("static").joinpath("index.html").read_text(encoding="utf-8")
        offered = page.split('id="setting-fontFamily"')[1].split("</select>")[0].split("<option value='")[1:]
        assert {o.split("'")[0] for o in offered} == set(carried.FONTS)
