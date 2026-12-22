"""Who turned the Pi off, and why, is on the card before it goes off, and the next start says it (22 Dec 2026)."""

import json
import os
from datetime import datetime
from pathlib import Path

import pytest

import autocue.power as power
from autocue.power import Power

STATIC = Path(power.__file__).parent / "static"


def make(notes, code=0, order=None):
    async def notify(_message):
        pass

    async def run(cmd):
        if order is not None:
            order.append("command")
        return code, "no" if code else ""
    return Power(notify, run=run, available=True, delay=0, notes=notes)


async def off(notes, *args, **kw):
    p = make(notes, **kw)
    p.request(*args)
    await p.task


async def test_it_is_on_the_card_before_the_command_runs(tmp_path, monkeypatch):
    order = []
    real = os.fsync
    monkeypatch.setattr(power.os, "fsync", lambda fd: (order.append("written"), real(fd)))
    await off(tmp_path / "power.json", "shutdown", "remote", order=order)
    assert order[0] == "written" and order[-1] == "command"


async def test_low_battery_is_told_once_with_its_reading(tmp_path):
    notes = tmp_path / "t" / "power.json"
    readings = [{"at": "x", "battery": 5.2, "volts": 3.31, "charger": "false"}]
    await off(notes, "shutdown", "battery", {"battery": 5, "volts": 3.31, "charger": False, "readings": readings})
    kept = json.loads(notes.read_text())[-1]
    assert kept["who"] == "battery" and kept["readings"] == readings and kept["charger"] is False
    said = make(notes).last_off
    assert said["message"] == f"The prompter turned the Pi off at {datetime.fromisoformat(kept['at']):%H:%M}: the battery read 5% (3.31 V)"
    assert said["level"] == "error"
    assert make(notes).last_off is None                     # only the first start after it


@pytest.mark.parametrize(("who", "words"), [("prompter", "pressed on the prompter"), ("remote", "pressed on the remote"),
                                            ("", "asked from another screen"), ("<b>", "asked from another screen")])
async def test_who_pressed_it(tmp_path, who, words):
    await off(tmp_path / "power.json", "shutdown", who)
    said = make(tmp_path / "power.json").last_off
    assert said["message"].endswith(words) and said["level"] == "info"


async def test_a_reboot_a_restart_and_a_refusal_say_nothing(tmp_path):
    notes = tmp_path / "power.json"
    await off(notes, "restart")
    assert not notes.exists()
    await off(notes, "reboot", "remote")
    assert make(notes).last_off is None
    await off(notes, "shutdown", "remote", code=1)
    assert json.loads(notes.read_text())[-1]["failed"] is True and make(notes).last_off is None


@pytest.mark.parametrize("junk", ["", "{", "[1, 2]", '{"a": 1}', '[{"action": "shutdown", "at": 5}]'])
async def test_a_damaged_file_stops_nothing(tmp_path, junk):
    notes = tmp_path / "power.json"
    notes.write_text(junk)
    assert make(notes).last_off is None
    await off(notes, "shutdown", "prompter")
    assert make(notes).last_off


async def test_a_card_that_cannot_be_written_still_goes_off(tmp_path):
    (tmp_path / "power.json").mkdir()
    order = []
    await off(tmp_path / "power.json", "shutdown", "battery", order=order)
    assert order == ["command"]


async def test_only_the_last_twenty_are_kept(tmp_path):
    for _ in range(25):
        await off(tmp_path / "power.json", "shutdown", "remote")
    assert len(json.loads((tmp_path / "power.json").read_text())) == 20


def test_both_screens_say_who_they_are_and_can_stop_it():
    blocks = []
    for name, by in (("index.html", "prompter"), ("remote.html", "remote")):
        page = (STATIC / name).read_text(encoding="utf-8")
        assert f"fetch('/system/' + action + '?by={by}'" in page and "offWhy(d);" in page and "offAsk(" in page
        at = page.index("// ---- the Pi turning itself off")
        blocks.append([line.strip() for line in page[at:page.index("// ---- end of turning off")].splitlines()])
    assert blocks[0] == blocks[1]
