"""
One window as the prompter or as the remote, and back (25 Dec 2026: opened from Studio, PiPrompter came up as
the prompter with no way to the remote).
"""

import re
from pathlib import Path

import pytest

import autocue

from .test_remote_tabs import browser
from .test_text_fits import seen

STATIC = Path(autocue.__file__).parent / "static"
FRAME = """(async () => { const out = [], wait = ms => new Promise(r => setTimeout(r, ms)), frame = document.createElement('iframe');
  frame.style.cssText = 'position:fixed;inset:0;width:100%;height:100%'; document.body.append(frame);
  const go = async to => { frame.src = to; await wait(1800); }, at = () => frame.contentWindow.location.pathname, press = async id => { frame.contentDocument.getElementById(id).click(); await wait(1800); };
  """
END = " return JSON.stringify(out); })()"


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestOneWindowIsEither:
    async def test_there_and_back(self, tmp_path, monkeypatch):
        """The ready screen's Remote button, and the remote's Prompter button."""
        got = await seen(tmp_path, monkeypatch, "/prompter", 1440, 900, FRAME
                         + "await go('/'); await press('sb-to-remote'); out.push(at()); await press('to-screen'); out.push(at());" + END)
        assert got == ["/remote", "/"]

    async def test_a_read_brings_the_prompters_own_window_back(self, tmp_path, monkeypatch):
        """The script has to show somewhere, so a read that starts takes the window back to it."""
        got = await seen(tmp_path, monkeypatch, "/prompter", 1440, 900, FRAME
                         + """await go('/'); await press('sb-to-remote'); frame.contentWindow.eval("handleMessage({ type: 'prompting_state', prompting: true })"); await wait(1500); out.push(at());""" + END)
        assert got == ["/"]

    async def test_a_remote_that_was_never_the_prompter_stays(self, tmp_path, monkeypatch):
        """A phone's remote, or a second window: a read is what it is there to watch."""
        got = await seen(tmp_path, monkeypatch, "/prompter", 1440, 900, FRAME
                         + """await go('/remote'); frame.contentWindow.eval("handleMessage({ type: 'prompting_state', prompting: true })"); await wait(1500); out.push(at());""" + END)
        assert got == ["/remote"]

    @pytest.mark.parametrize("width, height", [(1920, 1080), (1024, 600), (1400, 600)])
    async def test_the_top_line_fits_at_its_longest(self, tmp_path, monkeypatch, width, height):
        """The pill, how it stands and four buttons, with the longest words each can have."""
        got = await seen(tmp_path, monkeypatch, "/", width, height, """(async () => { const out = [], $ = id => document.getElementById(id); await new Promise(r => setTimeout(r, 1200)); standbyShow(true);
          $('sb-kicker').textContent = 'Ready: sound only'; $('sb-full').hidden = $('studio-home').hidden = false; $('sb-full').textContent = 'Exit full screen';
          const all = ['sb-side', 'sb-kicker', 'studio-home', 'sb-to-remote', 'sb-show-me', 'sb-full'].map(id => [id, $(id).getBoundingClientRect()]);
          all.forEach(([id, r], i) => { if (r.right > innerWidth * 0.985 || i && r.left < all[i - 1][1].right) out.push(id); });
          const line = $('sb-top').getBoundingClientRect(), title = $('sb-title').getBoundingClientRect(); if (title.top - line.bottom < innerHeight * 0.035) out.push('title close'); return JSON.stringify(out); })()""")
        assert got == []


class TestTheLookIsStudios:
    """25 Dec 2026: everything should really match Studio's front page. Filled, not outlined; no small capitals."""

    @pytest.mark.parametrize("page", ["index.html", "remote.html", "edit.html"])
    def test_no_capitals_or_outlined_buttons(self, page):
        html = (STATIC / page).read_text(encoding="utf-8")
        css = html[html.index("<style>"):html.index("</style>")]
        assert "text-transform: uppercase" not in css
        rule = {"index.html": ".sb-btn", "remote.html": ".ctl", "edit.html": "#find-btn"}[page]
        body = re.search(r"\n\s*" + re.escape(rule) + r" \{([^}]*)\}", css)[1]
        assert "background: var(--gg-raised)" in body and "transparent" in body
