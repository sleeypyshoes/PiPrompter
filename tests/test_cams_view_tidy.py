"""
The camera view tidied (2026-12-21): review pictures off unless switched on, every button on
one line and one width, what it is doing along the bottom with the batteries, no flash of highlight
on the way in, and multicam's own record button (HANDOVER-multicam-reply-6.md).
"""

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from autocue import config, multicam_link
from autocue import server as srv

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"


def page(name="index.html"):
    return (STATIC / name).read_text(encoding="utf-8")


def between(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


@pytest.fixture
def make(tmp_path, monkeypatch):
    file = tmp_path / "autocue.yaml"
    monkeypatch.setattr(config, "get_config_path", lambda: file)

    def build(text=""):
        if text:
            file.write_text(text, encoding="utf-8")
        return srv.WebServer(samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))
    return build


def ask(body):
    async def read():
        return body
    return SimpleNamespace(json=read)


class TestReviewPicturesAreASetting:
    def test_off_unless_switched_on_and_multicam_is_not_asked(self, make, monkeypatch):
        s = make()
        asked = []

        async def pictures(*a, **k):
            asked.append(a)
            return {}
        monkeypatch.setattr(multicam_link, "take_pictures", pictures)
        s.line_check.results = [{"at": 10.0}]
        monkeypatch.setattr(s.line_check, "file_wall", lambda r: 5.0)
        got = json.loads(asyncio.run(s._handle_review_cameras(None)).body)
        assert got["off"] is True and got["takes"] == [] and not got["up"] and asked == []
        assert s._recorder_state()["reviewPictures"] is False
        s.review_pictures = True
        asyncio.run(s._handle_review_cameras(None))
        assert len(asked) == 1

    def test_switched_on_it_is_kept_and_the_engines_address_with_it(self, make):
        s = make("multicam:\n  url: http://10.0.0.5:9090\n")
        answer = asyncio.run(s._handle_multicam_save(ask({"review_pictures": True})))
        assert json.loads(answer.body)["reviewPictures"] is True
        again = make()
        assert again.review_pictures is True and again.multicam_url == "http://10.0.0.5:9090"

    @pytest.mark.parametrize("body", [None, {}, {"review_pictures": "yes"}, []])
    def test_anything_else_is_refused(self, make, body):
        s = make()
        assert asyncio.run(s._handle_multicam_save(ask(body))).status == 400
        assert s.review_pictures is False

    def test_a_switch_in_the_menu_and_on_the_remote(self):
        html, remote = page(), page("remote.html")
        assert "mxSwitch('review-pictures', 'Camera picture in the review', !!rec.reviewPictures)" in html
        assert "'review-pictures': v => ['cameras', '/multicam', { review_pictures: v }]," in html
        assert 'id="cam-review"' in remote and "recRequest('/multicam', { review_pictures: e.target.checked })" in remote

    def test_the_picture_is_beside_the_lines_and_twice_as_wide(self):
        html = page()
        body = between(html, '<div id="sb-review-body">', "<!--")
        assert body.index('id="sb-lines"') < body.index('id="sb-rcam"')
        assert "position: relative; width: 38vw; aspect-ratio: 16 / 9;" in html
        assert "if (data.playing && !rcam.off &&" in html


class TestTheBar:
    def test_one_line_one_width(self):
        html = page()
        assert "#cams-bar > .sb-btn, #cams-free > .sb-btn { flex: none; white-space: nowrap;" in html
        for name in ("cams-rec", "cams-cc", "cams-mirror"):
            assert re.search(rf"> #{name} {{ width: \d+vw; }}", html), name

    def test_what_it_is_doing_is_along_the_bottom_under_the_page(self):
        html = page()
        bar = between(html, '<div id="cams-bar" class="gg-on-picture">', '<div id="cams-stage">')
        assert "cams-say" not in bar and "cams-free-say" not in bar
        # The buttons that come and go are last, so they move none of the others
        assert bar.index("cams-mirror") < bar.index("cams-mark") < bar.index("cams-review")
        foot = between(html, '<div id="cams-foot"', "</div>")
        assert 'id="cams-free-say"' in foot and 'id="cams-say"' in foot
        assert html.index('<div id="cams-stage">') < html.index('<div id="cams-foot"')
        assert "#cams-foot { flex: none; height: var(--cams-foot);" in html

    def test_the_batteries_are_in_it_too(self):
        html = page()
        assert "#batt-float.cams { z-index: 9001;" in html          # the camera view is at 9000
        assert "box.classList.toggle('cams', cams.open);" in html
        assert between(html, "async function camsShow(open, sound) {", "// ----").count("battMirror();") == 3

    def test_a_notice_is_seen_over_the_camera_view(self):
        assert "z-index: 9600;" in page().split("#toasts {")[1].split("}")[0]


class TestNoFlashOnTheWayIn:
    def test_the_bar_is_not_lit_while_multicam_loads(self):
        html = page()
        show = between(html, "async function camsShow(open, sound) {", "// ----")
        assert "padFocus(document.getElementById('cams-back'))" not in show
        assert "if (scope && scope.id === 'cams-bar' && cams.waiting) return;" in html

    def test_with_no_page_to_go_to_a_controller_still_gets_its_highlight(self):
        html = page()
        body = between(html, "function camsNoFrame() {", "\n        }")
        assert "cams.waiting = cams.recordButton = false;" in body
        assert "padFocus(document.getElementById('cams-back'))" in body
        assert between(html, "async function camsShow(open, sound) {", "// ----").count("camsNoFrame();") == 3         # one with no cameras at all, too


class TestMulticamsRecordButton:
    def test_ours_goes_when_it_has_one(self):
        html = page()
        assert "cams.recordButton = !!d.recordButton;" in html
        assert "rec.hidden = camsTheirs();" in html

    def test_ours_comes_back_when_its_controls_are_hidden(self):
        """Its clean view took its record button away, and there was none on the screen at all (22 Dec 2026)."""
        node = shutil.which("node")
        if not node:
            pytest.skip("no node to run the page's own rule in")
        rule = re.search(r"const camsTheirs = .*?;\n", page()).group(0)
        ways = [(button, clean, inn) for button in (True, False) for clean in (False, True) for inn in (False, True)]
        got = json.loads(subprocess.run([node, "-e", "const cams = {}; " + rule + "console.log(JSON.stringify(" + json.dumps(ways) +
              ".map(([recordButton, clean, recordInClean]) => { Object.assign(cams, { recordButton, clean, recordInClean }); return camsTheirs(); })))"],
              capture_output=True, text=True, check=True).stdout)
        assert got == [b and (not c or i) for b, c, i in ways]

    def test_it_hears_that_the_controls_were_hidden_even_before_it_is_ready(self):
        hears = between(page(), "if (!cams.open || e.source !== camsFrame().contentWindow || !d) return;", "if (d.ready) {")
        assert "if (d.type === 'multicam-clean' && typeof d.on === 'boolean') { cams.clean = d.on; freeRender(); return; }" in hears

    def test_it_is_told_to_leave_record_to_us_and_ours_goes_should_it_not(self):
        """One record button: its first ready is from before it was told, so only its own message counts."""
        html = page()
        assert "{ type: 'multicam-host', toasts: true, recordFloat: false, padStick: true }" in html
        assert "if (d.type === 'multicam-record-in-clean' && typeof d.on === 'boolean') { cams.recordInClean = d.on; freeRender(); return; }" in html
        assert "d.recordInClean" not in html

    def test_a_later_ready_leaves_the_highlight_where_it_is(self):
        assert "document.getElementById('free-pick').hidden && (!again || cams.inFrame)) camsEnter();" in page()

    def test_a_press_is_freestyle_pressed_and_without_one_nothing_starts(self):
        html = page()
        assert "if (d.press) freeToggle();" in html
        body = between(html, "function camsToRecord() {", "\n        }\n")
        assert "camsPad('rt');" in body and "sendWs" not in body and "freeToggle" not in body

    def test_it_is_told_how_the_shoot_stands(self):
        body = between(page(), "function camsRecordState() {", "\n        }")
        assert "state: on ? 'recording' : Date.now() < cams.starting ? 'starting' : 'idle' };" in body
        assert "const on = !!(free.on || camsRolling);\n            if (on) cams.starting = 0;" in body
        assert page().count("camsStarting(); }") == 2 and "setTimeout(camsRecordState, 4050);" in page()
        assert "free.on ? Math.round(free.started * 1000) : cams.since || camsSince;" in body
        assert "if (!cams.open || !cams.ready) return;" in body

    def test_the_list_can_be_closed_by_touch_and_goes_back_where_it_was_opened(self):
        html = page()
        assert "b('free-close', 'Back')" in html and "b('free-close', 'Close')" in html
        close = between(html, "function freePickClose() {", "\n        }")
        assert "if (camsTheirs() && cams.ready) camsEnter();" in close


class TestTheReadyScreenRestsBehindIt:
    def test_its_lists_are_not_read_while_the_cameras_cover_it(self):
        html = page()
        assert 'if (cams.open || !document.getElementById("standby").getClientRects().length) return;' in html
        assert "setInterval(() => { if (!cams.open) renderStandby(); }, 2000);" in html

    def test_and_are_read_afresh_on_the_way_back(self):
        closing = between(page(), "async function camsShow(open, sound) {", "if (prompterActive())")
        assert closing.index("cams.open = false;") < closing.index("renderStandby();") < closing.index("footageLoad();")


def test_the_pill_is_on_the_ready_screen_only():
    """Over the review, the library, the footage and the sound check it hid half of their heading."""
    assert "#standby:has(> #sb-main[hidden]) > #sb-side { display: none; }" in page()
