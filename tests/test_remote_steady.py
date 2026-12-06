"""
The remote's Said view holds still while a read goes on. Each line of the
script has a row to itself, so a line that changes (its words as they were
said, a tick, a flag) moves no other line's words; and what is in view is
put back where it was after each redraw.
"""

from pathlib import Path

REMOTE = Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html"


def remote() -> str:
    return REMOTE.read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


class TestEachLineHasARowToItself:
    def test_a_break_before_each_line_takes_no_room_of_its_own(self):
        assert "#preview .said.brk { display: block; height: 0; }" in remote()

    def test_the_breaks_go_before_every_line_that_follows_another_in_its_paragraph(self):
        rows = between(remote(), "function lineRows()", "function renderSaid()")
        assert "if (p < 0 || !endsSentence(wordEls[p]) || blockOf(wordEls[p]) !== blockOf(el)) continue;" in rows
        assert "brk.className = 'said brk';" in rows
        assert "brk.contentEditable = 'false';" in rows
        assert "el.before(brk);" in rows

    def test_only_in_the_said_view_and_before_the_lines_are_drawn(self):
        """The Script view is the script as written; and a line as said goes after its break, not before it."""
        draw = between(remote(), "function renderSaid()", "// Claude goes through the read")
        assert "if (view === 'said') lineRows();" in draw
        assert draw.index("if (view === 'said') lineRows();") < draw.index("for (const line of groupLines())")

    def test_they_are_cleared_with_the_rest_and_are_no_part_of_the_script(self):
        page = remote()
        assert "preview.querySelectorAll('.said, .said-line').forEach(n => n.remove());" in page
        assert "if (node.classList.contains('said')) return '';" in page

    def test_a_lines_marks_stay_in_one_piece(self):
        chip = between(remote(), "#preview .said.chip {", "}")
        assert "white-space: nowrap;" in chip


class TestWhatIsInViewStaysPut:
    def test_the_place_is_held_across_a_redraw(self):
        draw = between(remote(), "function renderSaid()", "// Claude goes through the read")
        assert "const keep = holdPlace();" in draw
        assert draw.index("const keep = holdPlace();") < draw.index("clearSaid();")
        assert draw.index("keep();\n        if (following) scrollToReader(true);") > draw.index("markHead();")

    def test_it_is_held_when_there_is_nothing_to_draw_too(self):
        draw = between(remote(), "function renderSaid()", "// Claude goes through the read")
        assert "if (lineCheck.stale || !wordEls.length) { markHead(); keep(); return; }" in draw

    def test_the_word_being_read_is_kept_where_it_was_if_it_is_in_view(self):
        """What changes is nearly always above it: held by the top of the view, the reader's own line would move."""
        hold = between(remote(), "function holdPlace()", "function lineRows()")
        assert "const head = currentEl();" in hold
        assert "if (at.height && at.bottom > box.top && at.top < box.bottom) { mark = head; was = at.top; }" in hold
        assert hold.index("mark = head;") < hold.index("for (const el of wordEls)")

    def test_otherwise_the_first_word_showing_is(self):
        hold = between(remote(), "function holdPlace()", "function lineRows()")
        assert "if (at.height && at.bottom > box.top) { mark = el; was = at.top; break; }" in hold
        assert "preview.scrollTop += now.top - was;" in hold
        # A line shown as it was said stands in for its hidden script words
        assert "el._said && el._said.isConnected ? el._said : el" in hold


class TestTheTallyAboveTheScriptHoldsStillToo:
    """It used to appear at the first line and grow as links were added, pushing the whole script down."""

    def test_it_is_there_from_the_start_of_a_read(self):
        lines = between(remote(), "function renderLines()", "function renderLineCheck()")
        assert "list.hidden = !lines.length && !reading;" in lines
        assert "No lines read yet" in lines
        state = between(remote(), "case 'prompting_state':", "case 'paused':")
        assert "renderLines();" in state

    def test_it_is_one_row_with_no_downloads_while_reading(self):
        lines = between(remote(), "function renderLines()", "function renderLineCheck()")
        assert "list.classList.toggle('reading', reading);" in lines
        assert "if (reading) { list.innerHTML = tally; return; }" in lines
        page = remote()
        assert "#lines-list.reading { flex-wrap: nowrap; }" in page
        assert "#lines-list.reading .line-tally { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }" in page


class TestALineIsSeenToBeLoggedAtOnce:
    def test_a_line_waiting_for_its_accurate_words_says_so(self):
        """Before, nothing showed until the words came back: the reader could not tell it was kept."""
        draw = between(remote(), "function renderSaid()", "// Claude goes through the read")
        assert "} else if (take.online === 'waiting') {" in draw
        assert 'class="tag wait"' in draw and "Recorded. Its accurate words are on their way" in draw

    def test_the_wait_and_the_tick_are_one_width(self):
        """So the tick takes the dots' place without moving anything."""
        assert "#preview .tag.ok, #preview .tag.wait { display: inline-block; min-width: 16px; text-align: center; }" in remote()
