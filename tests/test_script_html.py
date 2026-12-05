"""
HTML typed into a script is shown as typed and read as words. It never
becomes a tag on the screens: a script comes from a file, a paste or Drive
and is shown on the prompter and every remote.
"""

import html
import re

from autocue.server import WordIndexingHTMLParser, render_script_with_word_indices
from autocue.tracker import ScriptTracker


def shown(page: str) -> str:
    """The text a browser would show for this HTML."""
    return html.unescape(re.sub(r"<[^>]+>", "", page))


class TestHtmlInAScript:
    def test_a_tag_in_a_script_cannot_run_anything(self):
        """This ran JavaScript on the prompter and the remote."""
        page, _, _ = render_script_with_word_indices(
            "Hello <img src=x onerror=alert(1)> world\n\n<script>alert(2)</script>")
        assert "<img" not in page and "<script" not in page
        assert "onerror" in shown(page) and "alert(2)" in shown(page)       # there to be seen, as text

    def test_angle_bracket_text_shows_as_typed_and_is_tracked(self):
        """It showed as "Press to continue" and the word was lost."""
        page, total, parsed = render_script_with_word_indices("Press <Enter> to continue")
        assert shown(page).strip() == "Press <Enter> to continue"
        assert [t.text for t in parsed.raw_tokens] == ["Press", "<Enter>", "to", "continue"] and total == 4
        assert page.count('class="word"') == 4

    def test_less_than_and_greater_than_and_an_ampersand(self):
        page, _, parsed = render_script_with_word_indices("3 < 5 and 7 > 2, R&D & more")
        assert shown(page).strip() == "3 < 5 and 7 > 2, R&D & more"
        assert [t.text for t in parsed.raw_tokens] == ["3", "<", "5", "and", "7", ">", "2,", "R&D", "&", "more"]
        assert page.count('class="word"') == 10

    def test_markdown_still_works(self):
        page, _, _ = render_script_with_word_indices(
            "# Title\n\nSome **bold** and *slanted* words\n\n- one\n- two\n\n> quoted")
        for tag in ("<h1>", "<strong>", "<em>", "<li>", "<blockquote>"):
            assert tag in page, tag

    def test_the_tracker_reads_the_same_words_as_the_screen(self):
        text = "Press <Enter> to continue, then 3 < 5"
        _, _, parsed = render_script_with_word_indices(text)
        tracker = ScriptTracker(text)
        assert [t.text for t in tracker.parsed_script.raw_tokens] == [t.text for t in parsed.raw_tokens]

    def test_a_link_cannot_carry_script(self):
        page, _, _ = render_script_with_word_indices("[one](javascript:alert(1)) and [two](http://example.com)")
        assert "javascript:" not in page and 'href="#"' in page
        assert 'href="http://example.com"' in page

    def test_a_quote_in_a_title_cannot_break_out_of_its_attribute(self):
        """The title was written back out unescaped, so a quote in it ended the attribute."""
        page, _, _ = render_script_with_word_indices('[two](http://example.com "say \\" onmouseover=\\"x")')
        tag = re.search(r"<a [^>]*>", page).group(0)
        assert re.findall(r' ([a-z]+)="', tag) == ["href", "title"]       # two attributes, and no third

    def test_handlers_are_left_out_of_tags(self):
        attrs = WordIndexingHTMLParser._attrs(
            [("href", "http://x"), ("onclick", "x()"), ("title", 'a"b'), ("open", None), ("src", " JavaScript:x")])
        assert attrs == ' href="http://x" title="a&quot;b" open src="#"'
