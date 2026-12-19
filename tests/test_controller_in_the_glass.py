"""
The controller with the screen flipped for the glass. The reflection turns the
menus back the right way, so every direction must do what it does with nothing
flipped (2026-12-19: up and down were swapped in the menu, through the glass).
"""

from pathlib import Path

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html"


def between(start: str, end: str) -> str:
    text = PAGE.read_text(encoding="utf-8")
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


def test_no_direction_is_swapped():
    step = between("function padStep(dir)", "function padMenuMove(")
    assert "padFlip" not in step and "? 'right' : 'left'" not in step


def test_the_stick_scrolls_the_same_way():
    assert "padFlip" not in between("function padScroll(", "function hintsRender(")


def test_places_are_taken_as_seen_in_the_glass():
    """On a flipped panel what is measured as higher is seen lower."""
    for part in (between("function padMenuMove(", "function padMove("), between("function padMove(", "function padFire(")):
        assert "padRect(" in part and "getBoundingClientRect" not in part
    rect = between("function padRect(el)", "function padDirection(")
    assert "flip.h ? [-r.right, -r.left]" in rect and "flip.v ? [-r.bottom, -r.top]" in rect
