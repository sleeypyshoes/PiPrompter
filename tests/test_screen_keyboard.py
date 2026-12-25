"""
The keyboard on the prompter's own screen: for a Wi-Fi password or a word of
the script when there is only a controller. And no password box anywhere on
the page, so the Pi's browser never asks to save one in a pop-up that a
controller cannot answer.
"""

import re
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html"


def page() -> str:
    return PAGE.read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


class TestNoPasswordPopUp:
    def test_there_is_no_password_box(self):
        assert "type=\"password\"" not in page()
        assert "'password' : 'text'" not in page()


class TestTheKeys:
    def test_every_printable_character_can_be_typed(self):
        """A Wi-Fi password may hold any of them."""
        keys = between(page(), "const OSK_LETTERS", "const osk = {")
        missing = {chr(c) for c in range(33, 127)} - set(keys) - {chr(c) for c in range(65, 91)} - {chr(92)}
        assert not missing
        assert "String.fromCharCode(92)" in keys        # the backslash

    @pytest.mark.parametrize("name", ["OSK_LETTERS", "OSK_SYMBOLS"])
    def test_four_rows_of_ten(self, name):
        line = between(page(), f"const {name} = [", "];")
        rows = re.findall(r"'[^']*'|\"[^\"]*\"", line.split("[", 1)[1])
        assert [len(r) - 2 for r in rows] == [10, 10, 10, 9 if "fromCharCode" in line else 10]

    def test_the_controllers_buttons(self):
        assert ("const OSK_PAD = { 1: 'cancel', 2: 'delete', 3: 'space', 4: 'left', 5: 'right', "
                "8: 'symbols', 9: 'done', 10: 'shift' };") in page()


class TestWhereItOpens:
    def test_type_here(self):
        press = between(page(), "'type-here': arg => {", "};")
        assert "oskOpen(" in press and "mxTypedSave(arg, text)" in press

    def test_a_password_that_failed_can_be_put_right(self):
        assert "secret ? (mx.tried[id] || '')" in page()
        assert "mx.tried[id] = value;" in page()

    def test_a_text_box_under_the_controller(self):
        assert "oskOpen(" in between(page(), "function padActivate()", "function padAdjust(")

    def test_the_controller_works_it_before_anything_under_it(self):
        scope = between(page(), "function menuScope()", "function padItems(")
        assert scope.index("osk.open") < scope.index("editOpen()")

    def test_a_read_begun_elsewhere_closes_it(self):
        assert "if (!wasPrompting && data.prompting) oskClose(false);" in page()

    def test_it_is_mirrored_with_the_menus(self):
        assert "body.menus-mirror-h #osk, body.menus-mirror-h #pj-pop, body.menus-mirror-h #snd-pop, body.menus-mirror-h #clr-pop { transform: scaleX(-1); }" in page()
