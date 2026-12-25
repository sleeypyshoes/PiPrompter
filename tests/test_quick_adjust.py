"""
Quick adjustments with the controller while reading, without the menu: the
text bigger or smaller, the reading line up or down, the text wider or
narrower. And a strip that says what the buttons do, at the start of a
read and while paused, so Pause is not a button to be hunted for.
"""

import re
from pathlib import Path

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html"


def page() -> str:
    return PAGE.read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


class TestOneStepOfASetting:
    def test_the_settings_that_can_be_nudged(self):
        quick = between(page(), "const QUICK = {", "};")
        assert "fontSize: { id: 'setting-fontSize', step: 4, name: 'Text size' }" in quick
        assert "eyeLine: { id: 'setting-eyeLine', step: 2, name: 'Reading line', unit: '%' }" in quick
        assert "sideMargin: { id: 'setting-sideMargin', step: 1, name: 'Side margin', unit: '%' }" in quick

    def test_a_step_stays_inside_what_the_setting_allows(self):
        adjust = between(page(), "function quickAdjust(what, way)", "function padQuick(")
        assert "const min = parseFloat(input.min), max = parseFloat(input.max);" in adjust
        assert "Math.min(max, Math.max(min," in adjust

    def test_it_goes_the_way_any_change_in_the_menu_does(self):
        """So the text is redrawn and the other screens are told, by the code that already does that."""
        adjust = between(page(), "function quickAdjust(what, way)", "function padQuick(")
        assert "input.dispatchEvent(new Event('change', { bubbles: true }));" in adjust

    def test_it_says_the_new_value(self):
        adjust = between(page(), "function quickAdjust(what, way)", "function padQuick(")
        assert "toast(q.name + ': ' + next + (q.unit || ''), 'info', 'quick');" in adjust

    def test_it_is_kept_for_next_time(self):
        """A seat stays where it was put: saved a moment after the last nudge."""
        adjust = between(page(), "function quickAdjust(what, way)", "function padQuick(")
        assert "clearTimeout(quickSave);" in adjust
        assert "quickSave = setTimeout(saveConfig, 2000);" in adjust


class TestTheController:
    def test_left_and_right_on_the_d_pad_are_the_text_size(self):
        quick = between(page(), "function padQuick(", "function handleTriggerScroll(")
        assert "if (pad.buttons[15] && pad.buttons[15].pressed) { what = 'fontSize'; way = 1; }" in quick
        assert "else if (pad.buttons[14] && pad.buttons[14].pressed) { what = 'fontSize'; way = -1; }" in quick

    def test_the_right_stick_moves_the_reading_line_and_the_width(self):
        quick = between(page(), "function padQuick(", "function handleTriggerScroll(")
        assert "{ what = 'eyeLine'; way = Math.sign(ry); }" in quick
        # Pushed right, the text gets wider: its margins smaller
        assert "{ what = 'sideMargin'; way = -Math.sign(rx); }" in quick

    def test_held_it_goes_on_stepping(self):
        quick = between(page(), "function padQuick(", "function handleTriggerScroll(")
        assert "quickHeld.next = ts + 400;" in quick and "quickHeld.next = ts + 150;" in quick

    def test_only_while_reading_and_not_in_a_menu(self):
        poll = between(page(), "function pollGamepads(ts)", "function padQuick(")
        assert "if (!scope && prompterActive() && !stickWait) padQuick(pads, ts);" in poll

    def test_the_buttons_do_what_the_table_says(self):
        """What each does is in the table of buttons and keys, which the menu can change."""
        poll = between(page(), "function pollGamepads(ts)", "function padQuick(")
        assert "} else if (prompterActive() && RUN[controls.pad[i]]) {" in poll
        assert "RUN[controls.pad[i]]();" in poll
        assert "GAMEPAD_BUTTONS" not in page()


class TestTheKeyboard:
    def test_plus_and_minus_are_the_text_size(self):
        keys = between(page(), "const KEY_DEFAULT = {", "};")
        assert "bigger: ['+', '=']" in keys and "smaller: ['-']" in keys
        run = between(page(), "const RUN = {", "};")
        assert "bigger: () => quickAdjust('fontSize', 1)," in run
        assert "smaller: () => quickAdjust('fontSize', -1)," in run


class TestTheStripOfHints:
    def test_it_shows_at_the_start_of_a_read_and_while_paused_and_before_recording(self):
        hints = between(page(), "function hintsRender()", "const battMini")
        assert "if (prompterActive() && !menuScope() && (previewing || isPaused || performance.now() < padNav.hintUntil))" in hints
        start = between(page(), "function activatePrompterMode(at = 0)", "function exitPrompter")
        assert "padNav.hintUntil = performance.now() + 8000;" in start

    def test_it_says_how_to_record_or_pause_first(self):
        hints = between(page(), "function hintsRender()", "const battMini")
        assert "part('record', 'Record') + part('stop', 'Back') + part('edit', 'Edit the text')" in hints
        assert "part('record', isPaused ? 'Resume' : 'Pause') + part('stop', 'Stop')" in hints
        for part in ("Text size", "Scroll", "Menu"):
            assert part in hints, part

    def test_it_names_the_buttons_as_they_are_set_now(self):
        """A controller's button if one is there, else the key: whichever has been given the job."""
        hints = between(page(), "function hintsRender()", "const battMini")
        assert "const b = Object.keys(controls.pad).find(n => controls.pad[n] === action);" in hints
        assert "if (pad && b !== undefined) return PAD_GLYPHS[b] || PAD_NAMES[b];" in hints
        assert "const k = (controls.keys[action] || [])[0];" in hints
        # Without a controller nothing else would draw it
        assert re.search(r"setInterval\(.*hintsRender.*, 500\);", hints)

    def test_the_help_in_the_menu_has_them_too(self):
        help_ = between(page(), "            help() {", "            storage(d) {")
        assert "mxFact('D-pad left / right', 'Text smaller / bigger')" in help_
        assert "mxFact('Right stick', 'Reading line up / down, text narrower / wider')" in help_
        actions = between(page(), "const ACTIONS = {", "};")
        assert "bigger: 'Text bigger'," in actions and "smaller: 'Text smaller'," in actions
