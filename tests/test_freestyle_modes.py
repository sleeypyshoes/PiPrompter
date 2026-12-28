"""
Freestyle's three ways (21 Dec, by way of the multicam agent): a new
freestyle; added to an earlier one (the lines go on its end, in the same
recording); or put into the script on screen before the line the reader had
reached (under a heading of their own), the reader carrying on from that line.
"""
from __future__ import annotations

import asyncio

from autocue import script_diff
from tests.test_freestyle_run import Tape, heard
from tests.test_recorder import server as server  # noqa: F401 - the fixture


async def shoot(server, said, mode="new", target="", run="run_01_10-00-00.wav"):
    free, check = server.free, server.line_check
    check.master_kept = None
    assert await free.start("prompter", mode, target)
    tape = Tape(check.audio_dir / run, free.mono)
    check.master = tape
    await free.stop()
    free.wants_heard = False
    free.heard([w for text, at in said for w in heard(text, at, free.mono)], tape)
    check.end_master()
    await asyncio.wait_for(free._task, 10)
    return free, check


class TestInsertBeforeLine:
    def test_a_block_goes_in_before_the_line_splitting_its_paragraph(self):
        md = "# Title\n\nFirst line here. Second line here.\n\nThird.\n"
        out = script_diff.insert_before_line(md, "Second line here.", "## Freestyle\n\nNew one.")
        assert out == "# Title\n\nFirst line here.\n\n## Freestyle\n\nNew one.\n\nSecond line here.\n\nThird.\n"

    def test_a_list_mark_stays_with_its_line(self):
        out = script_diff.insert_before_line("- One.\n- Two.\n", "Two.", "Block.")
        assert out == "- One.\n\nBlock.\n\n- Two.\n"

    def test_marks_inside_the_line_are_looked_through(self):
        out = script_diff.insert_before_line("Say **hello there** now.\n", "hello there now.", "X.")
        assert out is not None and out.endswith("X.\n\n**hello there** now.\n")

    def test_none_when_not_found(self):
        assert script_diff.insert_before_line("One.\n", "Nowhere to be seen.", "X.") is None


class TestAddTo:
    async def test_the_lines_go_on_the_end_of_the_freestyle_in_the_same_recording(self, server):
        free, check = await shoot(server, [("This is the first go.", 1.0)])
        first, stamp = server.script_text, check.stamp
        target = free.recent()[0]["filename"]
        assert free.state()["recent"][0]["filename"] == target
        free.phase = "idle"
        free, check = await shoot(server, [("And this one was added after.", 1.0)], "add", target,
                                  run="run_02_10-05-00.wav")
        assert free.mode == "add" and check.stamp == stamp
        assert server.script_text.startswith(first.rstrip("\n"))
        assert server.script_text.rstrip().endswith("And this one was added after.")
        assert (server.saved_dir / target).read_text(encoding="utf-8") == server.script_text
        assert [t["heard"] for t in check.results] == ["This is the first go.", "And this one was added after."]
        assert len(list((server.saved_dir / "Freestyle").glob("*.md"))) == 1

    async def test_with_nothing_to_add_to_it_is_a_new_one(self, server):
        free, _ = await shoot(server, [("Only this line.", 1.0)], "add", "Freestyle/gone.md")
        assert free.mode == "new"


class TestInsert:
    async def test_the_lines_go_in_before_the_line_reached_and_the_reader_carries_on_there(self, server):
        await server._on_script_message(None, {"text": "# Talk\n\nFirst line here. Second line here.\n\nThird line here.\n"})
        check = server.line_check
        second = next(x for x in check.sentences if x.text.startswith("Second"))
        server.take_log.position = second.first_raw
        assert server.free.insert_line() == {"text": second.text, "end": False}
        free, check = await shoot(server, [("Something said off the cuff.", 1.0)], "insert")
        text = server.script_text
        assert free.mode == "insert"
        assert text.index("First line here.") < text.index("## Freestyle") < text.index("Something said off the cuff.") \
            < text.index("Second line here.")
        take = check.results[-1]
        assert take["heard"] == "Something said off the cuff." and take["text"] == "Something said off the cuff."
        now_second = next(x for x in check.sentences if x.text.startswith("Second"))
        assert server.take_log.position == now_second.first_raw

    async def test_at_the_end_of_the_script_they_go_on_the_end(self, server):
        await server._on_script_message(None, {"text": "Only one line.\n"})
        server.take_log.position = 99
        assert server.free.insert_line() == {"text": "", "end": True}
        await shoot(server, [("An afterthought here.", 1.0)], "insert")
        assert server.script_text.rstrip().endswith("An afterthought here.")

    async def test_with_no_script_it_is_a_new_one(self, server):
        assert server.free.insert_line() is None
        free, _ = await shoot(server, [("Just talking.", 1.0)], "insert")
        assert free.mode == "new"


class TestTheScreens:
    def test_one_press_records_and_the_other_ways_are_in_the_naming_panel(self):
        from tests.test_multicam_events import page
        html = page()
        assert '<span id="free-pick" hidden></span>' in html
        toggle = html[html.index("function freeToggle() {"):html.index("function freeIdeas() {")]
        assert "else { sendWs({ type: 'start_freestyle', mode: 'new', target: '' }); camsStarting(); }" in toggle
        assert "start(c.mode, c.target);" in html and "onclick=\"freePickOpen()\"" in html
        assert "if (i === 1 && !document.getElementById('free-pick').hidden) { freePickClose(); return; }" in html

    def test_the_remote_has_the_same_choice(self):
        from pathlib import Path
        remote = (Path(__file__).parents[1] / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        assert '<select id="free-way"' in remote
        assert "const sent = send({ type: 'start_freestyle', mode, target: target || '', ...(sound ? { sound: true } : {}) });" in remote
