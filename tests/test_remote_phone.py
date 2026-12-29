"""
The remote on a phone: one main job a screen, everything else behind More (22 Dec 2026: "the
remote on a phone can get quite busy"). Nothing the remote could do may be lost by it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import autocue

PAGE = (Path(autocue.__file__).parent / "static" / "remote.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def between(start, end):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end, i)]


PHONE_CSS = between("phone layout\n", "laptop layout\n")
MORE = between("    const PHONE_MORE = {", "    $('ph-more').addEventListener")
NAV = between("<nav>", "</nav>")


class TestScreens:
    def test_four_tabs_and_two_opened_from_more(self):
        assert re.findall(r'data-view="(\w+)"', NAV) == ["read", "free", "cams", "review", "scripts", "settings"]
        assert re.findall(r'class="in-more" data-tab="(\w+)"', NAV) == ["scripts", "settings"]
        assert "nav button.in-more { display: none; }" in PHONE_CSS

    def test_the_first_live_tab_is_read(self):
        # Pressed by name from elsewhere on the page: it must be the script
        assert re.search(r'data-tab="live" data-view="(\w+)"', NAV).group(1) == "read"

    def test_the_laptop_shows_none_of_it(self):
        before = PAGE[:PAGE.index("phone layout\n")]
        assert ".pho { display: none; }" in before
        for name in ("ph-status", "ph-filming", "review-seg", "review-list", "review-foot"):
            assert re.search(rf'<\w+ class="pho[^"]*" id="{name}"', PAGE), name

    def test_a_button_is_big_enough(self):
        for px in re.findall(r"\.ctl[^{}]*\{[^}]*min-height: (\d+)px", PHONE_CSS):
            assert int(px) >= 48

    def test_what_is_wrong_shows_by_itself(self):
        for pill in ("#ups-pill.low", "#batt-pill:is(.low, .critical, .missing)", "#net-pill:is(.low, .critical)"):
            assert f"body header > .pill{pill}" in PHONE_CSS

    def test_a_message_keeps_off_the_buttons(self):
        clear = re.search(r"const TOAST_CLEAR = '([^']+)'", PAGE).group(1)
        assert {".controls", "#free-btn", "#ph-filming", "#review-foot"} <= set(clear.split(", "))
        assert "toastPlace()" in between("function phoneStatus()", "setInterval(phoneStatus")


class TestNothingIsLost:
    # Hidden on the Read screen, so each needs its place in More or on the Review screen
    @pytest.mark.parametrize("what", ["top-btn", "prev-btn", "next-btn", "mark_take', rating: 'good", "mark_take', rating: 'ng",
                                      "phoneGo('scripts')", "phoneGo('settings')", "startEditing(false)", "setPlain(true)",
                                      "openSettingsSection('Sound check')", "openSettingsSection('Battery')", "openSettingsSection('Wi-Fi')"])
    def test_more_has_it(self, what):
        assert what in MORE

    def test_the_lines_can_be_seen_on_the_script_with_everything_there(self):
        # The view buttons, Tidy, Undo, the player and the files to take away: as on the laptop
        assert 'body[data-view="review"].on-script #tab-live :is(#lines-list, #player):not([hidden]) { display: flex; }' in PHONE_CSS
        assert 'body[data-view="review"].on-script #tab-live > #preview-wrap { display: block; }' in PHONE_CSS

    def test_a_line_is_worked_on_with_the_messages_the_script_view_sends(self):
        lines = between("$('review-list').addEventListener", "$('rv-all').addEventListener")
        for sent in ("type: 'flag_take', id", "type: 'use_take', id", "playLine(", "playTake(", "jumpTo(", "startEditing(true)"):
            assert sent in lines

    def test_the_choice_of_view_is_not_changed_by_going_to_read(self):
        assert "remember(" not in between("function phoneOnScript(", "PHONE.addEventListener")


def sheet(at="read", prompting=False, words=5, studio=False, phone=True):
    """The rows More opens with"""
    if not NODE:
        pytest.skip("needs node")
    js = r"""
const window = { IN_STUDIO: STUDIO }, els = {}; const make = id => ({ id, hidden: true, innerHTML: '', className: '', textContent: '', scrollTop: 0, classList: { contains: () => false }, focus() {} });
const $ = id => els[id] = els[id] || make(id);
const document = { body: { classList: { contains: () => false } } };
const sizeNow = () => '100%', escapeHtml = t => t, showMe = { label: () => 'Show me how' }, state = { prompting: PROMPTING }, PHONE = { matches: ON_A_PHONE }, phoneAt = AT, wordEls = new Array(WORDS).fill({});
MORE
phoneSheet(true);
const rows = [...$('ph-rows').innerHTML.matchAll(/data-more="(\w+)"/g)].map(m => m[1]);
console.log(JSON.stringify([rows, rows.every(r => typeof PHONE_MORE[r] === 'function')]));
"""
    for name, value in (("STUDIO }", json.dumps(studio) + " }"), ("PROMPTING", json.dumps(prompting)), ("ON_A_PHONE", json.dumps(phone)), ("AT", json.dumps(at)), ("WORDS", str(words)), ("\nMORE\n", "\n" + MORE)):
        js = js.replace(name, value, 1)
    done = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    rows, known = json.loads(done.stdout)
    assert known
    return rows


class TestMore:
    def test_before_a_read(self):
        assert sheet() == ["prev", "next", "top", "scripts", "edit", "plain", "close", "check", "screen", "add", "showme", "settings"]

    def test_while_reading(self):
        assert sheet(prompting=True) == ["good", "ng", "top", "scripts", "edit", "plain", "settings"]

    def test_in_review(self):
        assert "onscript" in sheet(at="review") and "onscript" not in sheet()

    def test_on_a_computer(self):
        """29 Dec 2026: the same menu on every size. The list has its own button there, and the lines theirs."""
        assert sheet(phone=False) == ["top", "edit", "plain", "close", "check", "screen", "add", "showme", "keys", "cams", "settings"]
        assert "cams" not in sheet(phone=False, studio=True)

    def test_with_no_script(self):
        assert sheet(words=0) == ["scripts", "plain", "check", "screen", "add", "showme", "settings"]


class TestAddADevice:
    """27 Dec 2026: the PIN had to be easy to see on the remote. One press, and it fills the screen."""

    def test_the_button_is_on_every_size_but_not_twice_in_studio(self):
        assert re.search(r'<button class="pill" id="add-device"[^>]*>Add a device</button>', PAGE)
        assert "add" in sheet() and "add" in sheet(phone=False) and "add" not in sheet(prompting=True) and "add" not in sheet(studio=True)
        assert re.search(r":is\([^)]*#add-device\) \{ display: none; \}", PAGE), "it is behind the three dots"

    def test_the_code_to_scan_never_holds_the_pin(self):
        look = between("$('add-device').addEventListener", "const accessDay")
        assert "qr: '/remote-qr.svg?t=' + Date.now()" in look
        assert "d.on !== false && !d.turn" in look, "over the internet, or not let in: it says where to look instead"
