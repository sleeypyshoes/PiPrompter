"""
Alt+Enter is full screen, on the prompter, the remote and the iPad's page (30 Dec): whatever has the focus, and nothing else is pressed.
"""

import pytest

from .test_remote_tabs import browser
from .test_text_fits import seen

START = """(async () => { const out = [], wait = ms => new Promise(r => setTimeout(r, ms)); await wait(1000);
  let full = false, two = false, left = 0;
  Object.defineProperty(screen, 'isExtended', { get: () => two }); Object.defineProperty(screen, 'availLeft', { get: () => left }); Object.defineProperty(screen, 'availTop', { get: () => 0 });
  Object.defineProperty(document, 'fullscreenElement', { get: () => full ? document.documentElement : null });
  document.documentElement.requestFullscreen = async () => { full = true; }; document.exitFullscreen = async () => { full = false; };
  // A press of the keys, and whether the page kept it for itself
  const keys = (on, more = {}) => { const e = new KeyboardEvent('keydown', { key: 'Enter', altKey: true, bubbles: true, cancelable: true, ...more }); on.dispatchEvent(e); return e.defaultPrevented; };
  """
END = " return JSON.stringify(out); })()"


async def look(tmp_path, monkeypatch, path, does):
    monkeypatch.setenv("DISPLAY", ":99")        # a computer, not a Pi's own screen
    return await seen(tmp_path, monkeypatch, path, 1400, 900, START + does + END)


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestAltEnter:
    """In and out of full screen from the keyboard."""

    @pytest.mark.parametrize("path", ["/", "/remote", "/prompter"])
    async def test_in_and_out_from_every_page(self, tmp_path, monkeypatch, path):
        """Held down it counts once, and with another key beside it not at all."""
        got = await look(tmp_path, monkeypatch, path, """out.push(keys(document.body), full); keys(document.body, { repeat: true }); out.push(full);
          keys(document.body); out.push(full); keys(document.body, { ctrlKey: true }); keys(document.body, { altKey: false }); out.push(full);""")
        assert got == [True, True, True, False, False]

    @pytest.mark.parametrize("path", ["/", "/remote"])
    async def test_it_types_and_presses_nothing(self, tmp_path, monkeypatch, path):
        """No key handler of the page hears it, in a box or on a button."""
        got = await look(tmp_path, monkeypatch, path, """let heard = 0; const box = document.body.appendChild(document.createElement('textarea'));
          box.addEventListener('keydown', () => heard++); out.push(keys(box), full, heard);""")
        assert got == [True, True, 0]

    async def test_the_presenters_screen_stays_full(self, tmp_path, monkeypatch):
        """On a second screen it goes full screen, and never leaves by these keys. On the main one it does."""
        got = await look(tmp_path, monkeypatch, "/", """two = true; left = 1920; keys(document.body); out.push(full); keys(document.body); out.push(full);
          left = 0; keys(document.body); out.push(full);""")
        assert got == [True, True, False]

    @pytest.mark.parametrize("path", ["/", "/remote"])
    async def test_in_studio_all_of_studio_goes(self, tmp_path, monkeypatch, path):
        """The page asks Studio, and leaves its own part as it was."""
        got = await look(tmp_path, monkeypatch, path, """window.IN_STUDIO = true; let asked = 0; window.studioFull = () => asked++;
          keys(document.body); out.push(asked, full);""")
        assert got == [1, False]
