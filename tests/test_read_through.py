"""
Looking a script through before it is recorded; recording, stopping and
finishing by hand; changing the text on the prompter itself; and what
follows a read: on to the edit and the upload, or thrown away.
"""

import asyncio
from pathlib import Path

from tests.test_audio_mode import read_a_line
from tests.test_recorder import server as server  # noqa: F401 - the fixture

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static"
SCRIPT = "One two three. Four five six."


def page(name: str = "index.html") -> str:
    return (PAGE / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


def of_type(server, kind):
    return [m for m in server.sent if m["type"] == kind]


class TestStartOpensTheScriptAndRecordsNothing:
    def test_start_asks_nothing_of_the_prompter(self):
        """The script comes up to be read through: recording is its own press."""
        start = between(page(), "function standbyStart()", "function standbyRetakes()")
        assert "previewing = true;" in start
        assert "start_prompting" not in start and "sendWs" not in start and "ws.send" not in start

    def test_record_is_what_starts_it(self):
        record = between(page(), "function recordStart()", "function stepOn()")
        assert "if (!previewing) return;" in record
        assert "sendWs({ type: 'start_prompting', saveTranscript: document.getElementById('setting-saveTranscript').checked });" in record
        run = between(page(), "const RUN = {", "};")
        assert "record: () => { if (previewing) recordStart(); else togglePause(); }," in run

    def test_the_screen_says_it_is_not_recording(self):
        status = between(page(), "function statusNow() {", "function setListening(")
        assert "previewing ? 'Not recording'" in status
        assert "(!previewing && listening && micOk ? ' listening' : '')" in status
        activate = between(page(), "function activatePrompterMode(at = 0) {", "function exitPrompter() {")
        assert "box.classList.toggle('preview', previewing);" in activate
        assert "document.getElementById('exit-btn').textContent = previewing ? '◀ Back' : '◼ Stop';" in activate

    def test_a_mouse_has_a_record_button(self):
        html = page()
        assert '<button id="record-btn" onclick="RUN.record()">● Record</button>' in html
        assert "#prompter-container:not(.preview) #record-btn { display: none !important; }" in html

    def test_leaving_it_asks_nothing_either(self):
        leave = between(page(), "function exitPrompter() {", "function leavePrompterView()")
        early = leave[leave.index("if (previewing) {"):leave.index("return;")]
        assert "leavePrompterView();" in early and "sendWs" not in early and "ws.send" not in early
        # and the stop that follows is only reached when a read is going
        assert leave.index("return;") < leave.index("stop_prompting")

    def test_it_stays_up_when_the_prompter_says_it_is_idle(self):
        """The prompter is idle all the while: that is not a read ending."""
        idle = between(page(), "function serverIdle() {", "// Said when the connection to the prompter is lost")
        assert "if (prompterActive() && !previewing) leavePrompterView();" in idle

    def test_a_start_from_the_remote_makes_it_the_read(self):
        state = between(page(), "case 'prompting_state':", "case 'paused':")
        assert "previewing = false;" in state
        assert "document.getElementById('prompter-container').classList.remove('preview');" in state
        assert "else if (prompterActive() && data.wordIndex != null && data.wordIndex !== currentWordIndex) {" in state

    def test_the_menu_over_it_says_record(self):
        html = page()
        assert 'id="overlay-pause" onclick="toggleSettingsOverlay(); RUN.record();"' in html
        menu = between(html, "function toggleSettingsOverlay() {", "// Transcript checkbox handler")
        assert "document.getElementById('overlay-pause').textContent = previewing ? 'Record' : isPaused ? 'Resume' : 'Pause';" in menu

    def test_the_remotes_start_still_records_at_once(self):
        """Whoever works the remote has the script in their hand already."""
        assert "type: 'start_prompting'" in page("remote.html")


class TestItCarriesOnFromWhereItWasLeft:
    def test_the_page_is_told_the_word_and_opens_there(self):
        html = page()
        init = between(html, "case 'init':", "case 'line_check_state':")
        assert "if (!prompterActive()) currentWordIndex = data.wordIndex || 0;" in init
        start = between(html, "function standbyStart()", "function standbyRetakes()")
        # From the top once the end was reached, as the prompter itself does
        assert "activatePrompterMode(currentWordIndex >= totalWords - 2 ? 0 : currentWordIndex);" in start
        activate = between(html, "function activatePrompterMode(at = 0) {", "function exitPrompter() {")
        assert "currentWordIndex = at;" in activate and "renderScriptByWordIndex(at, true)" in activate

    def test_another_script_starts_at_its_top(self):
        update = between(page(), "case 'script_updated':", "case 'settings_updated':")
        assert "} else if (!wasPrompting) {\n                        currentWordIndex = 0;" in update

    async def test_a_read_that_was_stopped_is_carried_on(self, server):
        await server._on_script_message(None, {"text": SCRIPT})
        await server._on_start_prompting_message(None, {})
        await server.send_position(3, 0, 0, 1.0, False)
        await server._on_stop_prompting_message(None, {})
        assert server.take_log.position == 3
        await server._on_start_prompting_message(None, {})
        assert of_type(server, "prompting_state")[-1]["wordIndex"] == 3

    async def test_moving_about_while_looking_it_through_is_kept(self, server):
        """Record then starts at the line that was moved to."""
        await server._on_script_message(None, {"text": SCRIPT})
        await server._on_jump_to_message(None, {"wordIndex": 3})
        assert server.is_prompting is False and server.take_log.position == 3
        await server._on_start_prompting_message(None, {})
        assert of_type(server, "prompting_state")[-1]["wordIndex"] == 3

    async def test_an_edit_made_while_looking_it_through_keeps_the_place(self, server):
        await server._on_script_message(None, {"text": SCRIPT})
        await server._on_jump_to_message(None, {"wordIndex": 4})
        await server._on_script_message(None, {"text": "Nought. " + SCRIPT})
        update = of_type(server, "script_updated")[-1]
        assert update["wordIndex"] == 5 and server.take_log.position == 5
        assert server.is_prompting is False

    async def test_an_edit_at_the_top_leaves_it_at_the_top(self, server):
        await server._on_script_message(None, {"text": SCRIPT})
        await server._on_script_message(None, {"text": "Nought. " + SCRIPT})
        assert of_type(server, "script_updated")[-1]["wordIndex"] is None and server.take_log.position == 0


class TestFinishingByHand:
    """The last line said some other way never matches: moving to the last word ends the read."""

    async def start(self, server):
        server.end_pause = 0.05
        await server._on_script_message(None, {"text": SCRIPT})
        await server._on_start_prompting_message(None, {})
        return server.line_check.sentences[-1].last_raw

    async def test_a_jump_to_the_last_word_ends_it(self, server):
        last = await self.start(server)
        await server._on_jump_to_message(None, {"wordIndex": last})
        await asyncio.sleep(0.2)
        assert server.is_prompting is False and server.sent[-1]["type"] == "finished"

    async def test_a_jump_anywhere_else_does_not(self, server):
        last = await self.start(server)
        await server._on_jump_to_message(None, {"wordIndex": last - 1})
        await asyncio.sleep(0.2)
        assert server.is_prompting is True and server._end_task is None

    async def test_going_back_in_the_pause_carries_on(self, server):
        last = await self.start(server)
        await server._on_jump_to_message(None, {"wordIndex": last})
        await server._on_jump_to_message(None, {"wordIndex": 0})
        await asyncio.sleep(0.2)
        assert server.is_prompting is True

    async def test_nothing_ends_while_only_looking_it_through(self, server):
        await server._on_script_message(None, {"text": SCRIPT})
        await server._on_jump_to_message(None, {"wordIndex": 5})
        assert server._end_task is None and not of_type(server, "finished")

    def test_on_a_line_in_the_last_line_goes_to_its_last_word(self):
        step = between(page(), "function stepOn() {", "const RUN = {")
        assert "const next = nextSentenceStart(currentWordIndex);" in step
        assert "jumpToWordIndex(next === currentWordIndex ? Math.max(0, prompterView.wordEls.length - 1) : next);" in step
        assert "else stepOn(); }," in between(page(), "const RUN = {", "};")       # a row at a time at a steady speed


class TestStopAndEdit:
    def test_b_stops_and_goes_back_and_a_edits(self):
        """As in a game: B is back. The good and no-good marks are there to be given a button, not on one."""
        pad = between(page(), "const PAD_DEFAULT = {", "};")
        assert "0: 'edit', 1: 'stop', 2: 'again', 3: 'lines'" in pad and "9: 'record'" in pad
        assert "'good'" not in pad and "'ng'" not in pad
        run = between(page(), "const RUN = {", "};")
        assert "stop: () => exitPrompter()," in run
        assert "edit: () => { if (mover.lost) mover.set('steady'); else lineEditOpen(); }," in run     # A takes the offer while it is up
        keys = between(page(), "const KEY_DEFAULT = {", "};")
        assert "record: [' '], stop: ['Escape'], edit: ['e']" in keys

    def test_the_marks_do_nothing_while_only_looking(self):
        run = between(page(), "const RUN = {", "};")
        assert "good: () => { if (!previewing) sendWs({ type: 'mark_take', rating: 'good' }); }," in run
        assert "ng: () => { if (!previewing) sendWs({ type: 'mark_take', rating: 'ng' }); }," in run

    def test_the_box_for_the_text(self):
        html = page()
        assert '<div id="edit-pop" hidden>' in html and '<textarea id="edit-text"' in html
        assert '<button class="sb-btn go" id="edit-save" onclick="lineEditClose(true)">Save</button>' in html
        assert '<button class="sb-btn" id="edit-cancel" onclick="lineEditClose(false)">Cancel</button>' in html
        assert "Ctrl and Enter saves, Esc cancels." in html

    def test_a_read_that_is_going_is_paused_first(self):
        edit = between(page(), "function lineEditOpen() {", "function lineEditClose(save) {")
        assert "if (!previewing && !isPaused) togglePause();" in edit
        assert "box.value = text;" in edit and "box.setSelectionRange(at, at);" in edit

    def test_the_caret_goes_to_the_line_being_read(self):
        edit = between(page(), "function lineEditOpen() {", "function lineEditClose(save) {")
        assert "const from = sentenceStart(currentWordIndex);" in edit
        assert "if (at < 0 || Math.abs(i - guess) < Math.abs(at - guess)) at = i;" in edit

    def test_saving_sends_the_script_as_any_edit_is_sent(self):
        """So it is kept in the script's own file, and the place in it is carried across."""
        close = between(page(), "function lineEditClose(save) {", "document.getElementById('edit-text').addEventListener")
        assert "if (save && box.value.trim() && box.value !== document.getElementById('script-input').value) {" in close
        assert "sendWs({ type: 'script', text: box.value });" in close

    def test_typing_is_typing(self):
        html = page()
        keys = between(html, "document.getElementById('edit-text').addEventListener('keydown', e => {", "});")
        assert "e.stopPropagation();" in keys
        assert "if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); lineEditClose(true); }" in keys
        assert "else if (e.key === 'Escape') { e.preventDefault(); lineEditClose(false); }" in keys
        assert "if (keyCapture || !prompterActive() || editOpen()) return;" in html

    def test_a_controller_can_work_the_box(self):
        html = page()
        assert "if (editOpen()) return document.getElementById('edit-pop');" in between(html, "function menuScope()", "function pad")
        assert "if (editOpen()) { lineEditClose(false); return; }" in between(html, "function padBack() {", "function padScroll")

    def test_the_menu_over_a_read_has_it_too(self):
        assert 'id="overlay-edit" onclick="toggleSettingsOverlay(); lineEditOpen();">Edit the text</button>' in page()

    async def test_an_edit_in_a_read_keeps_the_readers_place(self, server):
        await server._on_script_message(None, {"text": SCRIPT})
        await server._on_start_prompting_message(None, {})
        await server.send_position(4, 0, 0, 1.0, False)
        await server._on_script_message(None, {"text": "One two three. Four five seven."})
        assert of_type(server, "script_updated")[-1]["wordIndex"] == 4 and server.is_prompting is True


class TestHearingItBackOnThePrompter:
    """Takes heard through the prompter's own sound (a Bluetooth speaker), from the review pane."""

    # Since 2026-12-21 the prompter plays the read itself (review_player.py,
    # tests/test_review_on_prompter.py): these check the page's side of it.

    def test_the_review_pane_has_play_and_each_line_opens(self):
        html = page()
        assert '<button class="sb-btn go" id="sb-review-play" onclick="reviewToggle()">&#9654; Play</button>' in html
        draw = between(html, "function renderReview()", "function reviewToggle()")
        assert 'data-line="${key}"' in draw
        assert "reviewOpenLine = reviewOpenLine === key ? null : key;" in html

    def test_it_plays_the_pieces_the_remote_plays(self):
        """The same timeline: the server plays it, the page draws its waveform from it."""
        assert "pieces_from(check.timeline(), check.audio_file)" in (Path(__file__).parents[1] / "src" / "autocue" / "server.py").read_text(encoding="utf-8")
        assert "fetch('/line-check/timeline', { cache: 'no-store' })" in between(page(), "async function reviewLoadWave()", "function reviewDraw()")

    def test_pressed_again_it_pauses_and_leaving_stops_it(self):
        html = page()
        toggle = between(html, "function reviewToggle() {", "function reviewPlay(line) {")
        assert "if (rp.playing) { sendWs({ type: 'review_stop' }); return; }" in toggle
        assert "if (!open) reviewStop();" in between(html, "function standbyReview(open) {", "async function reviewContinue()")

    def test_it_says_when_there_is_nothing_to_hear(self):
        code = (Path(__file__).parents[1] / "src" / "autocue" / "server.py").read_text(encoding="utf-8")
        assert '"No sound was kept of this read"' in code and '"That line has no read to hear"' in code
        assert "if (data.problem && !data.playing) toast(data.problem, 'error');" in page()

    async def test_the_pieces_are_one_per_line_in_order(self, server):
        await server._on_script_message(None, {"text": SCRIPT})
        await read_a_line(server)
        pieces = server.line_check.timeline()["segments"]
        assert [p["sentence"] for p in pieces] == sorted(p["sentence"] for p in pieces)
        review = server._review()["lines"]
        assert all(0 <= p["sentence"] < len(review) for p in pieces)


class TestAfterTheRead:
    def test_beside_retakes_are_continue_and_discard(self):
        html = page()
        assert '<button class="sb-btn go" id="sb-review-go" onclick="reviewContinue()">Continue</button>' in html
        assert '<button class="sb-btn" id="sb-review-discard" onclick="reviewDiscard()">Discard</button>' in html
        review = between(html, "function renderReview()", "function applyReview(")
        assert "go.textContent = 'Continue';" in review
        assert "go.title = n.drive ? 'Make the edit and upload it' : 'Make the edit';" in review

    def test_continue_asks_for_the_rest_and_shows_it_going(self):
        go = between(page(), "async function reviewContinue() {", "let discardArmed = 0;")
        assert "await mxPost('recordings', '/jobs', { stamp: n.open.stamp, stage: n.drive ? 'deliver' : 'conform' });" in go
        assert "standbyFootage(true);" in go
        assert "Plug the camera or its card into the prompter: the rest follows by itself" in go

    def test_discard_is_pressed_twice(self):
        drop = between(page(), "function reviewDiscard() {", "setTimeout(footageLoad, 800);")
        assert "if (Date.now() - discardArmed > 4000) {" in drop
        assert "b.textContent = 'Press again to delete this session';" in drop
        assert "sendWs({ type: 'delete_recording', stamp: n.open.stamp, force: true });" in drop

    async def test_a_discarded_recording_is_gone_with_what_was_queued_for_it(self, server):
        await read_a_line(server)
        stamp = server.line_check.stamp
        await server._jobs_changed()

        async def clean(job, queue):
            await asyncio.sleep(60)
        server.pipeline.register("clean", clean)
        assert server.pipeline.ask(stamp, "clean") == ""
        # Without the say-so it is left alone, as ever
        await server._on_delete_recording_message(None, {"stamp": stamp})
        assert server.sent[-1]["type"] == "recorder_warning"
        assert [r["stamp"] for r in server.line_check.recordings()] == [stamp]
        await server._on_delete_recording_message(None, {"stamp": stamp, "force": True})
        assert server.line_check.recordings() == [] and stamp not in [j["stamp"] for j in server.pipeline.state()["jobs"]]
        assert not server.pipeline.at_work(stamp)

    async def test_its_cleaning_is_stopped_if_that_had_begun(self, server):
        await read_a_line(server)
        stamp = server.line_check.stamp
        await server._jobs_changed()
        stopped = []

        async def clean(job, queue):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                stopped.append(job["stamp"])
                raise
        server.pipeline.poll = 0.01
        server.pipeline.register("clean", clean)
        server.pipeline.start()
        try:
            assert server.pipeline.ask(stamp, "clean") == ""
            for _ in range(200):
                if server.pipeline.jobs[stamp]["stages"]["clean"]["state"] == "running":
                    break
                await asyncio.sleep(0.01)
            assert server.pipeline.jobs[stamp]["stages"]["clean"]["state"] == "running"
            await server._on_delete_recording_message(None, {"stamp": stamp, "force": True})
            assert stopped == [stamp] and server.line_check.recordings() == []
            assert server.pipeline._task is not None and not server.pipeline._task.done()      # the queue goes on
        finally:
            await server.pipeline.stop()

    async def test_nothing_is_discarded_in_the_middle_of_a_read(self, server):
        await read_a_line(server)
        stamp = server.line_check.stamp
        await server._jobs_changed()

        async def clean(job, queue):
            await asyncio.sleep(60)
        server.pipeline.register("clean", clean)
        server.pipeline.ask(stamp, "clean")
        server.is_prompting = True
        await server._on_delete_recording_message(None, {"stamp": stamp, "force": True})
        assert server.sent[-1]["type"] == "recorder_warning"
