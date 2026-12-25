"""
The computer's page while a read is looked over (22 Dec 2026): the script has the room. The freestyle's box folds to a row,
the buttons are a slim row, the keys are behind a "?", and nothing lies over the script. Measured in a browser by hand.
"""

from pathlib import Path

PAGE = (Path(__file__).parents[1] / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
WIDE = PAGE[PAGE.index("    @media (min-width: 1000px) {"):PAGE.index("</style>")]


def test_the_rows_over_the_script_share_one_and_lie_on_none_of_it():
    assert '<div id="top-bar"><div id="job-bar" hidden></div><div id="lines-list"></div></div>' in PAGE
    assert "#top-bar { flex: none; display: flex; flex-wrap: wrap;" in WIDE
    assert "#over-bar { order: 0; position: static; flex: none;" in WIDE


def test_slim_only_with_a_read_to_look_over_and_never_during_one():
    assert "document.body.classList.toggle('slim', !state.prompting && !!(lineCheck.results || []).length);" in PAGE
    assert "body.slim #deck" not in WIDE       # the bar is one size, so Stop is where Start was
    assert "body.reading:not(.filming) #free-box { display: none; }" in WIDE


def test_the_freestyles_box_folds_by_itself_once_one_is_made_and_is_left_as_it_was_put():
    fold = PAGE[PAGE.index("    function freeFold(set) {"):PAGE.index("    function renderFree(d) {")]
    assert "localStorage.setItem('autocue.freeFolded', set ? '1' : '0')" in fold
    assert "const folded = !free.on && !busy &&" in fold            # never while one records or is being made
    assert "freeFold(free.phase === 'done' && ['recording', 'transcribing', 'tidying'].includes(was) ? true : undefined);" in PAGE
    # What opens is over the bar with the button that starts and stops, which stays where it is
    assert PAGE.index('<div id="free-box">') < PAGE.index('<div id="deck">')


def test_the_keys_are_behind_a_question_mark():
    assert '<div class="keys" id="keys" hidden>' in PAGE and "$('keys').hidden = !$('keys').hidden;" in PAGE
    phone = PAGE[:PAGE.index("    @media (min-width: 1000px) {")]
    assert ".side-tabs, .keys, #keys-btn, #free-fold { display: none; }" in phone


def test_a_phone_says_what_each_button_starts():
    assert 'content: "Reads this script";' in PAGE and 'content: "No script: just talk";' in PAGE
