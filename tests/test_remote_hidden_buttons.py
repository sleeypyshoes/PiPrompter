"""
A button the remote hides is not seen: "That went wrong" stood there with no
freestyle recording (22 Dec 2026), as .ctl's own display won over hidden.
"""

import re
from pathlib import Path

import autocue

PAGE = (Path(autocue.__file__).parent / "static" / "remote.html").read_text(encoding="utf-8")


def test_a_hidden_control_is_hidden():
    style = PAGE[:PAGE.index("</style>")]
    assert re.search(r"^\s*\.ctl \{[^}]*display: flex", style, re.M)
    assert re.search(r"^\s*\.ctl\[hidden\] \{ display: none; \}", style, re.M)


def test_that_went_wrong_is_for_a_shoot_only():
    assert re.search(r'<button class="ctl" id="free-mark"[^>]* hidden>', PAGE)
    assert "$('free-mark').hidden = !free.on;" in PAGE
