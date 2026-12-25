"""
Projects, step 3: a freestyle's name, given before it, while it records or after, and which project it goes into.
Pressing Record waits for neither. A recording can be renamed too, and nothing on the disk but a freestyle's own
script takes the name.
"""

import json
import re
from pathlib import Path

from tests.test_freestyle_run import shoot
from tests.test_recorder import server as server  # noqa: F401 - the fixture

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
SAID = [("This is the first thing I said", 1.0), ("And this is the second one", 6.0)]


def about(server, stamp):
    return json.loads((server.line_check.out_dir / f"session_{stamp}.json").read_text(encoding="utf-8"))


def scripts(server):
    return sorted(p.relative_to(server.saved_dir).as_posix() for p in server.saved_dir.rglob("*.md"))


class TestBefore:
    async def test_the_next_one_gets_it_and_the_one_after_does_not(self, server):
        await server._on_freestyle_name_message(None, {"which": "next", "name": "Worktop day"})
        assert server.free.state()["next"] == "Worktop day"
        free, check = await shoot(server, SAID)
        assert scripts(server) == ["Freestyle/Worktop day.md"] and about(server, check.stamp)["name"] == "Worktop day"
        assert server.script_text.startswith("# Worktop day") and free.state()["next"] == ""
        await shoot(server, SAID)
        assert len(scripts(server)) == 2 and re.search(r"Freestyle/Freestyle \d\d \w+ \d{4} \d\d\.\d\d\.md", "\n".join(scripts(server)))

    async def test_without_one_it_is_called_as_ever(self, server):
        await shoot(server, SAID)
        assert scripts(server)[0].startswith("Freestyle/Freestyle ")

    async def test_rec_all_in_multicam_takes_it_too(self, server):
        await server.free.call("Cameras first", "next")
        await server.free.cameras_recording(True)
        assert server.free.name == "Cameras first" and server.free.next_name == ""

    async def test_one_name_twice_makes_two(self, server):
        for _ in range(2):
            await server.free.call("Intro", "next")
            await shoot(server, SAID)
        assert scripts(server) == ["Freestyle/Intro 2.md", "Freestyle/Intro.md"]
        assert server.free.name == "Intro 2"

    async def test_a_name_fit_for_a_file(self, server):
        for typed, kept in (("../../etc: x?", "etc x"), ("  ", ""), (None, ""), (5, ""), ("..", ""), ("a" * 200, "a" * 60)):
            await server.free.call(typed, "next")
            assert server.free.next_name == kept


class TestWhileItRecords:
    async def test_it_is_that_one_that_is_named(self, server):
        assert await server.free.start()
        await server._on_freestyle_name_message(None, {"name": "Said late"})
        assert server.free.name == "Said late" and server.free.next_name == "" and server.line_check.script_name == "Said late"

    async def test_one_added_to_a_script_has_that_scripts_name(self, server):
        await shoot(server, SAID)
        first = scripts(server)[0]
        assert await server.free.start(mode="add", target=first)
        assert await server.free.call("Another", "") is False and scripts(server) == [first]


    async def test_a_second_press_straight_after_is_the_same_press(self, server):
        now = [100.0]
        server.free.clock = lambda: now[0]
        assert await server.free.start()
        now[0] += 0.4
        await server._on_stop_freestyle_message(None, {})
        assert server.free.on
        now[0] += 1.2
        await server._on_stop_freestyle_message(None, {})
        assert not server.free.on


class TestAfter:
    async def test_its_script_and_its_recording_are_renamed_and_nothing_else(self, server):
        free, check = await shoot(server, SAID)
        stamp, sound = check.stamp, sorted(p.name for p in check.audio_dir.iterdir())
        await server._on_freestyle_name_message(None, {"which": "last", "name": "Named after"})
        assert scripts(server) == ["Freestyle/Named after.md"] and about(server, stamp)["name"] == "Named after"
        assert free.state()["name"] == "Named after" and free.state()["last"] == stamp
        assert sorted(p.name for p in check.audio_dir.iterdir()) == sound and server.loaded_script_filename == "Freestyle/Named after.md"

    async def test_renamed_in_the_library_it_is_known_by_that(self, server):
        await shoot(server, SAID)
        await server._on_rename_script_message(None, {"filename": scripts(server)[0], "name": "By hand"})
        assert server.free.state()["name"] == "By hand"
        await server.free.call("Again", "last")
        assert scripts(server) == ["Freestyle/Again.md"]

    async def test_it_stays_in_the_project_it_was_begun_in(self, server):
        shed, garden = server.projects.make("Shed"), server.projects.make("Garden")
        server.projects.choose(shed)
        assert await server.free.start()
        server.projects.choose(garden)          # for the next one
        assert server.line_check.project == shed
        await server.free.stop()
        server.free.phase = "done"
        free, check = await shoot(server, SAID)
        assert server.projects.of_recording(check.stamp) == garden
        await server.free.call("Named", "last")
        assert server.projects.of_recording(check.stamp) == garden
        assert server.projects.of_script({"filename": "Freestyle/Named.md", "source": "saved"}) == garden


class TestAnyRecording:
    async def test_a_reads_script_keeps_its_name(self, server, monkeypatch):
        monkeypatch.setattr(server.line_check, "cutlist_rows", lambda results: [])
        (server.saved_dir).mkdir(parents=True, exist_ok=True)
        (server.saved_dir / "Intro.md").write_text("# Intro\n\nHello there.\n", encoding="utf-8")
        folder = server.line_check.out_dir
        folder.mkdir(parents=True, exist_ok=True)
        for stamp in ("2026-12-21_10-00-00", "2026-12-21_11-00-00"):
            (folder / f"session_{stamp}.json").write_text(json.dumps({"version": 1, "name": "Intro", "script": {"filename": "Intro.md", "source": "saved"}, "text": "# Intro\n\nHello there."}), encoding="utf-8")
            (folder / f"lines_{stamp}.jsonl").write_text('{"id": 1, "sentence": 0, "take": 1, "text": "Hello there.", "rating": "good", "at": 0, "seconds": 1.0, "score": 1.0, "missing": [], "extra": []}\n', encoding="utf-8")
        await server._on_rename_recording_message(None, {"stamp": "2026-12-21_10-00-00", "name": "The good one"})
        assert scripts(server) == ["Intro.md"]
        assert [about(server, s)["name"] for s in ("2026-12-21_10-00-00", "2026-12-21_11-00-00")] == ["The good one", "Intro"]
        # Opened and carried on, and its script renamed: it keeps the name it was given
        await server._on_open_recording_message(None, {"stamp": "2026-12-21_10-00-00"})
        server.line_check._save()
        server.line_check.settle()
        assert about(server, "2026-12-21_10-00-00")["name"] == "The good one"
        await server._on_rename_script_message(None, {"filename": "Intro.md", "name": "Opening"})
        assert [about(server, s)["name"] for s in ("2026-12-21_10-00-00", "2026-12-21_11-00-00")] == ["The good one", "Opening"]
        # A fresh recording of that script is called after the script
        server.line_check.start_session(fresh=True)
        assert server.line_check.own_name == ""

    async def test_none_such_is_said(self, server):
        for bad in ({"stamp": "../x", "name": "A"}, {"stamp": "2026-01-01_00-00-00", "name": "A"}, {}):
            await server._on_rename_recording_message(None, bad)
            assert any(m.get("type") == "recorder_warning" for m in server.sent)
            server.sent.clear()


class TestTheScreens:
    def test_the_project_list_is_over_everything_and_keeps_the_controller(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert '<div id="pj-pop" role="dialog"' in page and 'id="sb-script-proj"' in page and 'id="sb-lib-proj"' in page
        assert "if (pjPop) return document.getElementById('pj-pop');" in page
        body = page[page.index("function padMenuButton(i) {"):page.index("function padActivate() {")]
        assert body.index("if (pjPop && !osk.open)") < body.index("if (cams.open) {")

    def test_the_phone_names_it_before_after_and_in_the_library(self):
        page = (STATIC / "remote.html").read_text(encoding="utf-8")
        for piece in ('id="free-name"', 'id="free-proj"', 'id="free-last-name"', 'id="free-last-move"', "type: 'rename_recording'", "which: 'last'"):
            assert piece in page
        start = page[page.index("function freeStart(way) {"):page.index("$('free-mark').addEventListener")]
        assert start.index("freeCall();") < start.index("type: 'start_freestyle'")
