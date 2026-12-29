"""
The ready screen's newer parts: what the prompter is busy with, said as
it goes; the pane of the recording in hand; the list of recordings, a
line each, coloured by whether it is anywhere else yet; and the list of
scripts, in the order asked for.
"""

import asyncio
from pathlib import Path

import pytest

from autocue.pipeline import Pipeline
from tests.test_audio_mode import read_a_line
from tests.test_recorder import Request
from tests.test_recorder import server as server  # noqa: F401 - the fixture

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static"
RECS = [{"stamp": "2026-12-04_10-00-00", "name": "First"}, {"stamp": "2026-12-04_11-00-00", "name": "Second"}]
A, B = RECS[0]["stamp"], RECS[1]["stamp"]


def page(name: str = "index.html") -> str:
    return (PAGE / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


async def until(check, seconds=2.0):
    end = asyncio.get_event_loop().time() + seconds
    while not check():
        assert asyncio.get_event_loop().time() < end, "it never happened"
        await asyncio.sleep(0.01)


@pytest.fixture
async def queue(tmp_path):
    q = Pipeline(tmp_path)
    q.poll = 0.01
    q.sync(RECS)
    q.start()
    yield q
    await q.stop()


class TestHowLongIsLeft:
    async def test_it_is_worked_out_from_how_long_it_has_taken_so_far(self, queue):
        seen = []

        async def ingest(job, q):
            stage = job["stages"]["ingest"]
            q.report(job, "ingest", 0.25)
            seen.append(stage.get("eta"))               # only just begun: too soon to say
            stage["started"] -= 30                      # as if half a minute had gone by
            q.report(job, "ingest", 0.02)
            seen.append(stage.get("eta"))               # hardly any of it done: too soon to say
            q.report(job, "ingest", 0.25)
            seen.append(stage.get("eta"))
        queue.register("ingest", ingest)
        queue.ask(A, "ingest")
        await until(lambda: queue.jobs[A]["stages"]["ingest"]["state"] == "done")
        assert seen[:2] == [None, None] and 89 <= seen[2] <= 91         # a quarter in half a minute: a minute and a half to go

    async def test_nothing_of_it_is_kept_once_the_stage_is_over(self, queue):
        async def ingest(job, q):
            job["stages"]["ingest"]["started"] -= 30
            q.report(job, "ingest", 0.5)
        queue.register("ingest", ingest)
        queue.ask(A, "ingest")
        await until(lambda: queue.jobs[A]["stages"]["ingest"]["state"] == "done")
        assert set(queue.jobs[A]["stages"]["ingest"]) == {"state", "asked", "progress", "message"}

    def test_the_screen_says_it_in_plain_words(self):
        words = between(page(), "function etaWords(s) {", "function footageNow()")
        assert 'if (s.state !== "running" || s.eta == null) return "";' in words
        assert '", under a minute left"' in words and "min left" in words


class TestCallingWorkOff:
    async def test_what_was_queued_is_not_done(self, queue):
        done = []

        async def ingest(job, q):
            done.append(job["stamp"])
        queue.poll = 0.01
        await queue.stop()                      # nothing runs while it is asked for and called off
        queue.register("ingest", ingest)
        queue.ask(A, "ingest")
        await queue.drop(A)
        assert queue.unfinished() == set() and queue.jobs[A]["stages"]["ingest"]["asked"] is False
        queue.start()
        await asyncio.sleep(0.1)
        assert done == []

    async def test_the_piece_being_done_is_stopped_and_the_queue_goes_on(self, queue):
        began, stopped, done = [], [], []

        async def ingest(job, q):
            began.append(job["stamp"])
            try:
                await asyncio.sleep(60 if job["stamp"] == A else 0)
            except asyncio.CancelledError:
                stopped.append(job["stamp"])
                raise
            done.append(job["stamp"])
        queue.register("ingest", ingest)
        queue.ask(A, "ingest")
        queue.ask(B, "ingest")
        await until(lambda: began == [A])
        await queue.drop(A)
        assert stopped == [A]
        assert queue.jobs[A]["stages"]["ingest"] == {"state": "waiting", "asked": False, "progress": None, "message": ""}
        await until(lambda: done == [B])
        assert began == [A, B]                  # and A was not begun again

    async def test_another_recordings_work_is_left_alone(self, queue):
        began = []

        async def ingest(job, q):
            began.append(job["stamp"])
            await asyncio.sleep(60)
        queue.register("ingest", ingest)
        queue.ask(A, "ingest")
        await until(lambda: began == [A])
        await queue.drop(B)
        await queue.drop("no-such-recording")
        assert queue.jobs[A]["stages"]["ingest"]["state"] == "running"

    async def test_stopped_with_the_prompter_it_still_goes_again(self, tmp_path):
        q = Pipeline(tmp_path)
        q.sync(RECS)
        stopped = []

        async def ingest(job, queue):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                stopped.append(job["stamp"])
                raise
        q.register("ingest", ingest)
        q.start()
        q.ask(A, "ingest")
        await until(lambda: q.jobs[A]["stages"]["ingest"]["state"] == "running")
        await q.stop()
        assert stopped == [A]
        assert q.jobs[A]["stages"]["ingest"] == {"state": "waiting", "asked": True, "progress": None, "message": ""}


class TestWhatThePrompterIsBusyWith:
    def test_the_ready_screen_has_a_strip_for_it(self):
        html = page()
        assert '<div id="sb-now"><span id="sb-now-text"><span id="sb-now-name"></span><span id="sb-now-what"></span></span><span class="sb-bar"><i id="sb-now-bar"></i></span></div>' in html

    def test_it_names_the_recording_the_work_how_far_and_how_long(self):
        now = between(page(), "function renderNow() {", "function renderFootage() {")
        assert 'if (s.state === "running" && !found) found = { j, name, s };' in now
        assert "say(found.j.name, `: ${JOB_DOING[found.name] || found.name}${pct}${etaWords(found.s)}`)" in now
        assert 'document.getElementById("sb-now-bar").style.width = Math.round((found.s.progress || 0) * 100) + "%";' in now
        doing = between(page(), "const JOB_DOING = {", "};")
        for words in ("cleaning the sound", "copying the footage", "making the edit", "uploading to Google Drive"):
            assert words in doing, words

    def test_a_computer_fetching_is_said_too(self):
        now = between(page(), "function renderNow() {", "function renderFootage() {")
        assert 'fetching.name + " is fetching a session"' in now

    def test_it_follows_the_work_without_waiting_to_ask(self):
        """The prompter tells every screen as the work goes: the ready screen draws from that."""
        html = page()
        assert "case 'jobs':\n                    mx.data.jobs = data;\n                    renderFootage();" in html
        assert "renderNow();" in between(html, "function renderFootage() {", "async function footageDo(")

    async def test_the_prompter_tells_the_screens_as_the_work_goes(self, server):
        await read_a_line(server)
        await server._jobs_changed()
        assert server.sent[-1]["type"] == "jobs" and server.sent[-1]["jobs"][0]["stamp"] == server.line_check.stamp


class TestThisRecordingsPane:
    def test_its_name_is_shown_in_full(self):
        html = page()
        assert ".sb-ft-name { white-space: normal !important;" in html and "overflow-wrap: anywhere; }" in html

    def test_a_row_for_each_part_of_it(self):
        html = page()
        for part, name in (("sound", "Sound"), ("footage", "Footage"), ("edit", "Edit"), ("sent", "Drive"), ("pc", "Computer")):
            assert f'<span class="ft-name">{name}</span><span class="ft-val" id="sb-ft-{part}"></span>' in html
        assert '<div class="ft-step" id="sb-ft-r-footage">' in html

    def test_the_names_have_room_computer_included(self):
        assert ".ft-step { display: grid; grid-template-columns: auto 10vw 1fr auto;" in page()

    def test_the_lower_half_says_what_is_being_worked_on(self):
        """Never empty: what is going now with its bar, or that nothing is, over an empty bar; and what is next."""
        html = page()
        box = between(html, '<div id="sb-ft-activity">', '<div id="sb-ft-foot">')
        assert '<div class="ft-head">Working on</div>' in box and 'id="sb-ft-act-bar"' in box and 'id="sb-ft-act-next"' in box
        act = between(html, "function renderActivity() {", "function renderFootage() {")
        assert 'words = "Nothing being cleaned, copied, edited or uploaded. It shows here as it goes.";' in act
        assert 'bar.style.width = width + "%";' in act
        assert '"Next: " + next.slice(0, 3).join(", ")' in act and ': "Nothing waiting"' in act
        assert "renderActivity();" in between(html, "function renderFootage() {", "async function footageDo(")

    def test_each_step_has_its_one_action_on_its_own_line(self):
        """Clean on the sound's line, Make on the edit's, Upload on Drive's: short words, not a heap of buttons."""
        steps = between(page(), '<div id="sb-ft-steps">', '<div id="sb-ft-auto-box">')
        for part, act, word in (("sound", "clean", "Clean"), ("footage", "copy", "Copy"), ("edit", "make", "Make"), ("sent", "send", "Upload")):
            line = between(steps, f'id="sb-ft-{part}"', "</div>")
            assert f'onclick="footageDo(\'{act}\')">{word}</button>' in line

    def test_what_happens_by_itself_is_switches_beside_the_steps(self):
        html = page()
        box = between(html, '<div id="sb-ft-auto-box">', "<div id=\"sb-ft-foot\">")
        assert '<div class="ft-head">After each read, by itself</div>' in box
        for sid, words in (("autoclean", "Clean the sound"), ("auto", "Copy footage when plugged in"), ("autoedit", "Make the edit"),
                           ("drive", "Upload to Google Drive"), ("pcsend", "Send to my computer")):
            assert f'id="sb-ft-{sid}"' in box and f"<span>{words}</span><i class=\"ft-knob\"></i>" in box
        render = between(html, "function renderFootage() {", "async function footageDo(")
        assert 'b.classList.toggle("on", !!on);' in render
        assert 'sw("sb-ft-autoclean", cl && cl.settings && cl.settings.auto, !!(cl && cl.settings));' in render
        act = between(html, "async function footageDo(what) {", "const dayOf =")
        assert 'await mxPost("cleaning", "/cleaning", { auto: !(cl && cl.settings && cl.settings.auto) });' in act
        assert ".ft-switch.on .ft-knob { background: var(--gg-accent); }" in html

    def test_a_row_that_is_going_has_a_bar_and_the_time_left_is_said_once(self):
        html = page()
        now = between(html, "function footageNow() {", "function renderNow() {")
        assert 'const pct = s => s.progress != null ? " " + Math.round(s.progress * 100) + "%" : "";' in now and "etaWords" not in now
        assert "${pct}${etaWords(found.s)}" in between(html, "function renderNow() {", "function renderFootage() {")      # under Working on
        # Only while a camera or card on the cable is being read: over Wi-Fi there is nothing to leave plugged in
        assert 'row("Copying" + pct(ingest) + (cards.some(c => c.state === "copying") ? ", keep the camera plugged in" : ""), "busy", ingest)' in now
        assert 's.state === "running" ? row(doing + pct(s), "busy", s)' in now
        render = between(html, "function renderFootage() {", "async function footageDo(")
        assert '(bar && r.p != null ? `<span class="sb-bar"><i style="width: ${Math.round(r.p * 100)}%"></i></span>` : "")' in render

    def test_a_press_that_has_to_wait_says_what_for(self):
        """Copy footage with no camera plugged in: asked for, and it says so where the button was."""
        html = page()
        render = between(html, "function renderFootage() {", "async function footageDo(")
        assert 'waits(n.ingest) ? "Waiting"' in render
        assert "const waits = s => !!s.asked && s.state === \"waiting\";" in render
        now = between(html, "function footageNow() {", "function renderNow() {")
        assert 'else if (ingest.asked) footage = row("Waiting for the camera or card: plug it in", "busy");' in now
        act = between(html, "async function footageDo(what) {", "const dayOf =")
        assert "It starts by itself once the camera or its card is plugged into the prompter." in act

    def test_send_to_my_computer_sits_beside_upload_to_google_drive(self):
        html = page()
        assert '<button class="sb-btn ft-switch" id="sb-ft-pcsend" onclick="footageDo(\'computer\')" hidden>' in html
        render = between(html, "function renderFootage() {", "async function footageDo(")
        assert 'sw("sb-ft-drive", n.drive, n.driveShown);' in render
        assert 'sw("sb-ft-pcsend", n.pcOn, n.pcShown);' in render
        act = between(html, "async function footageDo(what) {", "const dayOf =")
        assert 'else if (what === "computer") await mxPost("delivery", "/handover/settings", { on: !n.pcOn });' in act

    def test_the_computers_row_says_where_it_has_got_to(self):
        now = between(page(), "function footageNow() {", "function renderNow() {")
        for words in ('fetching.name + " is fetching now"', '"Fetched by " + open.computer', '"Partly fetched by " + open.fetching',
                      '" has not fetched this one yet"', '"On: no computer has asked yet"'):
            assert words in now, words

    def test_back_keeps_the_bottom_whatever_the_names_length(self):
        html = page()
        assert "#sb-ft-body { flex: 1 1 auto; min-height: 0; display: grid;" in html
        assert "#sb-ft-name, #sb-ft-foot { flex: none; }" in html
        assert '<div id="sb-ft-foot">' in html

    async def test_send_to_my_computer_is_switched_over_the_web(self, server):
        from tests.test_recorder import body
        assert body(await server._handle_handover_save(Request({"on": False})))["on"] is False
        assert body(await server._handle_handover_save(Request({"on": True})))["on"] is True


class TestScriptsInFolders:
    """Scripts kept in folders, on Google Drive or on the prompter, are shown in them: an audiobook's chapters in its folder."""

    async def test_each_script_says_its_folders_and_its_own_name(self, server, tmp_path):
        drive = tmp_path / "drive"
        (drive / "Audiobook" / "Part One").mkdir(parents=True)
        (drive / "Audiobook" / "Part One" / "Chapter 1.md").write_text("One.", encoding="utf-8")
        (drive / "Loose.md").write_text("Two.", encoding="utf-8")
        server.scripts_folder = drive
        extras = {x["filename"]: x for x in server._get_sample_scripts()["extras"]}
        chapter = extras["Audiobook/Part One/Chapter 1.md"]
        assert chapter["path"] == ["Audiobook", "Part One"] and chapter["title"] == "Chapter 1"
        assert chapter["name"] == "Audiobook / Part One / Chapter 1"       # as before, for the remote
        assert extras["Loose.md"]["path"] == []
        samples = server._get_sample_scripts()["samples"]
        assert all(s["path"] == ["Samples"] for s in samples)

    async def test_saved_scripts_in_a_folder_too(self, server):
        folder = server.saved_dir / "Ads"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "Spring sale.md").write_text("Buy.", encoding="utf-8")
        saved = {x["filename"]: x for x in server._get_sample_scripts()["saved"]}
        assert saved["Ads/Spring sale.md"]["path"] == ["Ads"] and saved["Ads/Spring sale.md"]["title"] == "Spring sale"

    def test_folders_open_and_up_goes_back(self):
        html = page()
        press = between(html, "document.getElementById('sb-list').addEventListener('click', async e => {", "\n        });")
        assert "else if (b.dataset.folder) scriptOpen([...scriptPath, decodeURIComponent(b.dataset.folder)]);" in press
        assert "else if (b.dataset.up) scriptOpen(scriptPath.slice(0, -1));" in press
        scripts = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "items = inside.filter(x => (x.path || []).length === depth).sort(order);" in scripts
        # Each folder says how many scripts it holds
        assert "folderRow(f.name, f.count, 'script')" in scripts
        assert "${count} ${words}${count === 1 ? '' : 's'}" in scripts
        # B on a controller goes up a folder before it leaves
        back = between(html, "function padBack() {", "function padScroll")
        assert "if (scriptViewMode === 'folders' && scriptPath && scriptPath.length) scriptOpen(scriptPath.slice(0, -1));" in back

    def test_it_opens_at_the_folder_of_the_script_on_screen(self):
        scripts = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "if (scriptPath === null) { const here = scripts.find(isNow); scriptPath = here && view === 'folders' && !parted ? (here.path || []) : []; }" in scripts

    def test_all_is_every_script_with_its_folder_beside_it(self):
        html = page()
        assert '<button class="sb-btn" data-view="all" onclick="scriptView(\'all\')">All</button>' in html
        scripts = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "items = scripts.slice().sort(order);" in scripts
        assert '<span class="sb-row-folder">${escapeHtml(item.path.join(\' / \'))}</span>' in scripts
        assert "localStorage.setItem('autocue.scriptView', view);" in html


class TestTheMicrophoneRow:
    def test_its_name_is_short_and_its_lines_are_not_cut(self):
        html = page()
        short = between(html, "function micShort(mic) {", "}")
        assert ".replace(/\\s*[(]hw:.*$/, '')" in short and ".replace(/:\\s*(USB\\s+)?Audio$/i, '')" in short
        assert "(mic.label || mic.name)" in short

    def test_a_tile_highlighted_does_not_slide_the_screen(self):
        """Sound check highlighted once scrolled its box, cutting the top off (2026-12-21)."""
        assert "else if (!el.closest('#sb-tiles')) (row || el).scrollIntoView(" in page()


class TestTheLibrary:
    """Scripts and recordings in one place: each script with its recordings under it, or every recording by date."""

    def test_one_button_where_there_were_two(self):
        html = page()
        assert '>Library</div>' in html and 'id="sb-recordings-btn"' not in html
        assert '<div id="sb-recs"' not in html and "sb-recs-list" not in html
        assert "['main', 'glass', 'review', 'footage', 'scripts', 'check', 'cams'].forEach(p => { document.getElementById('sb-' + p).hidden = p !== name; });" in html

    def test_a_script_says_how_many_recordings_it_has_coloured_by_the_latest(self):
        draw = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "recs.forEach(x => { const k = refKey(x.r.script); if (known.has(k)) recsOf.set(k, [...(recsOf.get(k) || []), x]); });" in draw
        assert '<span class="sb-rec-count ${its[0].safe.cls}">${its.length} recording${its.length === 1 ? \'\' : \'s\'}</span>' in draw
        html = page()
        for cls, colour in (("safe", "var(--gg-ok)"), ("busy", "var(--gg-accent-text)"), ("only", "var(--gg-error-text)")):
            assert f".sb-rec-count.{cls} {{ color: {colour}; }}" in html, cls

    def test_a_script_is_read_with_one_press_and_more_opens_it_out(self):
        html = page()
        draw = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert 'data-read="${encodeURIComponent(key)}">` +' in draw and 'data-script="${encodeURIComponent(key)}" aria-expanded=' in draw
        assert "its.map(x => recRow(x, can, true)).join('')" in draw and "Not recorded yet" in draw
        # Under its script a recording leads with when it was, not the script's name again
        assert "${escapeHtml(under ? when : r.name)}" in between(page(), "function recRow(", "function renderRecs()")
        press = between(html, "document.getElementById('sb-list').addEventListener('click', async e => {", "\n        });")
        assert "scriptShown = scriptShown === key ? null : key;" in press
        assert "ws.send(JSON.stringify({ type: 'load_sample', filename: item.filename, source: item.source || 'samples' }));" in between(html, "function scriptRead(item) {", "function pjChosen(")
        assert "scriptRead(standbyAll().find(" in press

    def test_a_recording_whose_script_is_gone_has_a_folder_of_its_own(self):
        draw = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "const orphans = recs.filter(x => !known.has(refKey(x.r.script))).sort(newest);" in draw
        assert "if (!depth && orphans.length) html += folderRow(loose, orphans.length, 'recording', true);" in draw
        assert "const ORPHANS = 'Sessions without a script';" in page()

    def test_a_recording_knows_its_script(self):
        assert "refKey = ref => (ref && typeof ref === 'object' && ref.filename ? (ref.source || 'samples') + '|' + ref.filename : '')" in page()

    async def test_the_recording_says_which_script_it_was(self, server):
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await read_a_line(server)
        rec = server.line_check.recordings()[0]
        saved = server._get_sample_scripts()["saved"][0]
        assert rec["script"]["filename"] == saved["filename"]

    def test_the_recordings_view_sorts_its_own_way(self):
        html = page()
        draw = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "document.getElementById('sb-sort').hidden = view === 'recordings';" in draw
        assert "document.getElementById('sb-recsort').hidden = view !== 'recordings';" in draw
        assert "html = rows.map(x => recRow(x, can)).join('') || `<div" in draw and "'Nothing recorded yet.'" in draw


class TestTheListOfRecordings:
    def test_a_line_each_with_the_day_the_lines_the_takes_and_the_mode(self):
        draw = between(page(), "function recRow(", "function renderRecs()")
        assert "[under ? '' : when, `${r.lines} line${r.lines === 1 ? '' : 's'}`, `${r.takes} read${r.takes === 1 ? '' : 's'}`, r.mode === 'audio' ? 'Audio' : 'Video']" in draw
        assert "${r.current ? ' (open now)' : ''}" in draw

    def test_green_is_backed_up_the_accent_is_being_worked_on_red_is_only_here(self):
        html = page()
        safe = between(html, "function recSafe(r, job) {", "function renderRecs() {")
        assert "if (r.drive && r.computer) return { cls: 'safe', text: 'On Drive and ' + r.computer };" in safe
        assert "if (r.drive) return { cls: 'safe', text: 'On Google Drive' };" in safe
        assert "if (r.computer) return { cls: 'safe', text: 'On ' + r.computer };" in safe
        assert "if (r.fetching) return { cls: 'busy', text: 'Partly on ' + r.fetching };" in safe
        assert "return { cls: 'only', text: 'Only on the prompter' };" in safe
        # Work that is going comes before all: it is what is happening to it now
        assert safe.index("if (going)") < safe.index("if (r.drive && r.computer)")
        for cls, colour in (("safe", "var(--gg-ok)"), ("busy", "var(--gg-accent-text)"), ("only", "var(--gg-error-text)")):
            assert f".sb-rec-safe.{cls} {{ color: {colour}; }}" in html, cls

    def test_it_opens_out_for_the_rest(self):
        html = page()
        draw = between(page(), "function recRow(", "function renderRecs()")
        assert "if (!open) return out;" in draw
        assert "let facts = `<span>Name</span><span>${escapeHtml(r.name)}</span>`;" in draw
        press = between(html, "document.getElementById('sb-list').addEventListener('click', async e => {", "\n        });")
        assert "if (b.dataset.rec) { recOpen = recOpen === b.dataset.rec ? null : b.dataset.rec; libraryDraw(); }" in press

    def test_a_recording_of_sound_says_nothing_of_footage(self):
        draw = between(page(), "function recRow(", "function renderRecs()")
        assert "if (stage === 'ingest' && r.mode === 'audio') return;" in draw

    def test_it_can_be_sorted(self):
        html = page()
        for by, name in (("date", "Newest"), ("name", "Name"), ("safe", "Not backed up")):
            assert f'<button class="sb-btn" data-sort="{by}" onclick="recSort(\'{by}\')">{name}</button>' in html
        draw = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "const rank = { only: 0, busy: 1, safe: 2 };" in draw

    def test_a_recording_can_be_deleted_with_a_second_press(self):
        """Its takes, sound, footage and edit go in the recycle bin; the first press only asks."""
        html = page()
        draw = between(page(), "function recRow(", "function renderRecs()")
        assert 'class="sb-btn red" id="sb-rec-delete-${r.stamp}" data-act="delete"' in draw
        assert "${sure ? 'Press again: it goes in the recycle bin, footage and edit too' : 'Delete'}" in draw
        press = between(html, "} else if (act.dataset.act === 'delete') {", "} else {")
        assert "if (recDelete.stamp !== stamp || Date.now() - recDelete.at > 4000) {" in press
        assert press.index("return;") < press.index("delete_recording")
        assert "sendWs({ type: 'delete_recording', stamp, force: true });" in press

    async def test_deleting_from_the_list_takes_it_all_away(self, server):
        await read_a_line(server)
        stamp = server.line_check.stamp
        await server._jobs_changed()
        await server._on_delete_recording_message(None, {"stamp": stamp, "force": True})
        assert server.line_check.recordings() == [] and stamp not in [j["stamp"] for j in server.pipeline.state()["jobs"]]

    def test_a_controller_lands_on_the_first_of_them(self):
        html = page()
        assert "items.find(el => el.matches('#sb-list .now')) || items.find(el => el.matches('#sb-list .sb-btn'))" in html

    async def test_each_says_its_mode(self, server):
        await read_a_line(server)
        assert server.line_check.recordings()[0]["mode"] == "video"
        # That one is put away before the mode is changed (one left open takes the new mode)
        await server._on_new_recording_message(None, {})
        await server._handle_mode_save(Request({"mode": "audio"}))
        server.line_check.wall = lambda: 1_900_000_000.0            # a later day: another recording
        await read_a_line(server)
        modes = {r["stamp"]: r["mode"] for r in server.line_check.recordings()}
        assert sorted(modes.values()) == ["audio", "video"] and modes[server.line_check.stamp] == "audio"

    async def test_each_says_whether_it_is_on_the_drive(self, server):
        from tests.test_recorder import body
        await read_a_line(server)
        stamp = server.line_check.stamp
        await server._jobs_changed()
        first = body(await server._handle_recordings(None))["recordings"][0]
        assert (first["drive"], first["computer"], first["fetching"], first["link"]) == (False, "", "", "")
        job = server.pipeline.jobs[stamp]
        job["stages"]["deliver"]["state"] = "done"
        job["link"] = "https://drive.example/folder"
        first = body(await server._handle_recordings(None))["recordings"][0]
        assert first["drive"] is True and first["link"] == "https://drive.example/folder"

    async def test_on_a_computer_means_all_of_it(self, server):
        await read_a_line(server)
        stamp = server.line_check.stamp
        await server._jobs_changed()
        taken = server.pipeline.jobs[stamp].setdefault("facts", {}).setdefault("computers", {})
        taken["EDIT-PC"] = {"bytes": 10, "files": 2, "of": 5, "at": 100}
        rec = server._recordings()[0]
        assert (rec["computer"], rec["fetching"]) == ("", "EDIT-PC")
        taken["LAPTOP"] = {"bytes": 50, "files": 5, "of": 5, "at": 90}
        rec = server._recordings()[0]
        assert (rec["computer"], rec["fetching"]) == ("LAPTOP", "")
        # How many there are was never told: nothing is claimed
        taken.clear()
        taken["OLD"] = {"bytes": 50, "at": 90}
        assert server._recordings()[0]["computer"] == ""


class TestTheListOfScripts:
    def test_it_can_be_sorted_three_ways(self):
        html = page()
        for by, name in (("name", "Name"), ("edited", "Last edited"), ("read", "Last read")):
            assert f'<button class="sb-btn" data-sort="{by}" onclick="scriptSort(\'{by}\')">{name}</button>' in html

    def test_the_latest_first_and_by_name_among_those_the_same(self):
        scripts = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "const order = (a, b) => (by === 'name' ? 0 : (b[by] || 0) - (a[by] || 0)) || byName(a, b);" in scripts
        assert "(a.title || a.name).localeCompare(b.title || b.name, 'en', { sensitivity: 'base', numeric: true })" in scripts

    def test_each_says_when(self):
        scripts = between(page(), "function libraryDraw() {", "document.getElementById('sb-list').addEventListener('click'")
        assert "by === 'read' ? (item.read ? 'read ' + dayOf(item.read) : 'not read yet') : (item.edited ? 'edited ' + dayOf(item.edited) : '')" in scripts

    def test_the_order_chosen_is_remembered(self):
        html = page()
        assert "localStorage.getItem('autocue.scriptSort') || 'name'" in html
        assert "localStorage.setItem('autocue.scriptSort', by);" in between(html, "function scriptSort(by) {", "function standbyScripts(open) {")

    async def test_the_prompter_says_when_each_was_edited_and_last_read(self, server):
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        saved = server._get_sample_scripts()["saved"]
        assert len(saved) == 1 and saved[0]["read"] == 0
        assert saved[0]["edited"] == round((server.saved_dir / saved[0]["filename"]).stat().st_mtime)
        await read_a_line(server)
        saved = server._get_sample_scripts()["saved"]
        assert saved[0]["read"] == round(server.line_check.recordings()[0]["updated"]) > 0
