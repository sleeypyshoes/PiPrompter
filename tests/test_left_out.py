"""
Redo and Delete on every line (22 Dec 2026): Delete leaves a line out of the edit and nothing else, and can be undone.
A freestyle has no script, so none of its lines asks to be read again.
"""

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from autocue.linecheck import LineCheck
from autocue.script_parser import parse_script
from autocue.wavs import wav_seconds

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
SCRIPT = "The first line is here.\n\nA second line follows it.\n\nThen a third one ends it.\n"


@pytest.fixture
def check(tmp_path):
    told = []

    async def notify(message):
        told.append(message)
    c = LineCheck(notify=notify, out_dir=tmp_path)
    c.told = told
    c.write_in_thread = False
    c.set_script(parse_script(SCRIPT), SCRIPT)
    c.start_session(fresh=True)
    return c


def take(c, index, **more):
    """A take of a line, a second of sound with it, as a read leaves it."""
    from autocue.online import wav_bytes
    s, n = c.sentences[index], c._next_id
    c._next_id += 1
    c.audio_dir.mkdir(parents=True, exist_ok=True)
    name = f"take_{n:04d}.wav"
    (c.audio_dir / name).write_bytes(wav_bytes((np.ones(16000) * 900).astype("<i2").tobytes(), 16000))
    words = s.text.split()
    record = {"id": n, "sentence": index, "take": 1 + sum(r["sentence"] == index for r in c.results), "firstWord": s.first_raw,
              "lastWord": s.last_raw, "text": s.text, "heard": s.text, "words": [[w, i * 100, i * 100 + 80] for i, w in enumerate(words)],
              "at": 1000.0 + n, "duration": 0.9, "startTimecode": "00:00:01:00", "timecode": "00:00:02:00", "online": "done", "rating": "",
              "ratedAt": 0.0, "falseStart": False, "restarts": 0, "audio": f"{c.audio_dir.name}/{name}", "audioLead": 0.0, "audioLength": 1.0,
              "audioRate": 16000, "time": "", **more}
    c.results.append(record)
    return record


def everywhere(c):
    """Which lines are in each thing made from the read."""
    said = {n: s.text for n, s in enumerate(c.sentences)}
    rows = {r[1]: r for r in c.cutlist_rows()[1:]}
    return {"edit": sorted({int(p["name"].split()[1]) for p in c.edit_pieces()}),
            "xml": sorted({int(n) for n in re.findall(r"Line (\d+) take", c.edit_xml())}),
            "captions": [n for n, t in said.items() if t.split()[1] in c.subtitles()],
            "cut list": [n for n, t in said.items() if t in rows and rows[t][3] != ""],
            "redo": c.redo_lines()}


def test_a_deleted_line_is_in_nothing_made_from_the_read(check):
    files = [take(check, n) for n in range(3)]
    assert everywhere(check) == {"edit": [0, 1, 2], "xml": [0, 1, 2], "captions": [0, 1, 2], "cut list": [0, 1, 2], "redo": []}
    assert asyncio.run(check.leave_out(1, True))
    assert everywhere(check) == {"edit": [0, 2], "xml": [0, 2], "captions": [0, 2], "cut list": [0, 2], "redo": []}
    assert next(r for r in check.cutlist_rows() if r[1] == files[1]["text"])[6] == "LEFT OUT"
    # The recording and the script are as they were
    assert wav_seconds(check.out_dir / files[1]["audio"]) == 1.0 and check._text == SCRIPT and len(check.results) == 3
    assert check.told[-1]["type"] == "line_check_state"


def test_it_is_so_after_a_restart_and_put_back_it_is_as_it_was(check):
    for n in range(3):
        take(check, n, **({"cut": [0], "cutByHand": [0], "rating": "good", "ratedAt": 5.0} if n == 1 else {}))
    before = everywhere(check)
    asyncio.run(check.leave_out(1, True))
    saved = [json.loads(x) for x in check.file.read_text(encoding="utf-8").splitlines()]
    assert [bool(r.get("out")) for r in saved] == [False, True, False]
    check.results = saved                                   # opened again
    assert check.lines()[1]["out"] and check.lines()[1]["best"] is None
    asyncio.run(check.leave_out(1, False))
    assert everywhere(check) == before and check.results[1]["cut"] == [0]


def test_read_again_or_a_take_chosen_it_is_in_again(check):
    for n in range(3):
        take(check, n)
    asyncio.run(check.leave_out(1, True))
    new = take(check, 1)
    assert check.lines()[1]["best"] is new and not check.lines()[1]["out"]
    asyncio.run(check.leave_out(1, True))
    asyncio.run(check.use(2))
    assert check.lines()[1]["best"]["id"] == 2 and check.redo_lines() == []


def test_a_line_passed_over_can_be_deleted_too(check):
    take(check, 0)
    take(check, 2)
    assert check.redo_lines() == [1]
    asyncio.run(check.leave_out(1, True))
    assert check.redo_lines() == [] and [p["sentence"] for p in check.state()["passed"]] == [1] and check.state()["unread"] == []
    about = json.loads((check.out_dir / f"session_{check.stamp}.json").read_text(encoding="utf-8"))
    assert len(about["passed"]) == 1
    asyncio.run(check.leave_out(1, False))
    assert check.redo_lines() == [1]


@pytest.mark.parametrize("line", [None, True, "1", 99, -5])
def test_there_has_to_be_such_a_line(check, line):
    take(check, 0)
    assert asyncio.run(check.leave_out(line, True)) is False


class TestFreestyle:
    def test_no_line_of_one_asks_to_be_read_again(self, check):
        take(check, 0, freestyle=True, rating="bad", tidied=True)       # dropped by the tidy
        take(check, 1, freestyle=True, text="Something else was here.")   # reworded since
        take(check, 2, freestyle=True)
        assert check.redo_lines() == [] and [x["out"] for x in check.lines()] == [True, False, False]
        check.results.pop(1)                                            # words typed in between are no line to read
        assert check.redo_lines() == [] and check.state()["unread"] == []

    def test_one_that_was_dropped_can_be_put_back(self, check):
        take(check, 0, freestyle=True, rating="bad", tidied=True)
        asyncio.run(check.leave_out(0, False))
        assert [p["name"] for p in check.edit_pieces()] == ["Line 0 take 1"]

    def test_asked_for_by_hand_it_is_read_again_as_a_script_line(self, check):
        mine = take(check, 0, freestyle=True)
        asyncio.run(check.flag(mine["id"], True))
        assert check.redo_lines() == [0]
        new = take(check, 0)
        assert check.lines()[0]["best"] is new and check.redo_lines() == []


@pytest.mark.skipif(not shutil.which("node"), reason="no node to run the page's own rules in")
def test_the_remote_counts_the_same_lines(check):
    """The page works it out again for itself: it has to come to what the edit does."""
    html = (STATIC / "remote.html").read_text(encoding="utf-8")
    rules = html[html.index("    function takeUsable(t)"):html.index("    // Delete takes two presses")]
    take(check, 0, freestyle=True, rating="bad")
    take(check, 1)
    take(check, 2)
    asyncio.run(check.leave_out(1, True))
    asyncio.run(check.flag(3, True))
    code = ("const lineCheck = " + json.dumps(check.state()) + "; const lineWords = () => []; const needsRetake = () => false;" + rules +
            "console.log(JSON.stringify(groupLines().map(l => [l.sentence, !!l.out, wantsRedo(l)])))")
    got = json.loads(subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, check=True).stdout)
    assert got == [[n, x["out"], n in check.redo_lines()] for n, x in enumerate(check.lines())] == [[0, True, False], [1, True, False], [2, False, True]]


def test_delete_is_two_presses_on_every_screen():
    remote, glass = ((STATIC / n).read_text(encoding="utf-8") for n in ("remote.html", "index.html"))
    press = remote[remote.index("function binPress(key) {"):remote.index("function leaveOut(")]
    assert press.index("if (binIs(key))") < press.index("leaveOut(key, true)") < press.index("binArmed = { key: String(key)")
    assert "act('back', 'Put back', l.sentence)" in remote and "b('back', 'Put back', 'back', 'go')" in glass
    assert "sendWs({ type: 'leave_out', line: key, out: true })" in glass and "if (!l.free) h += b('cut'," in glass
