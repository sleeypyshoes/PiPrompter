"""
Whose the controller is on a computer with a second screen (30 Dec): the presenter's, for the prompter that fills that screen.
A browser gives a controller to every page in sight, so the prompter in Studio's page, or in a window, has to leave it alone.
"""

import pytest

from .test_remote_tabs import browser
from .test_text_fits import seen

START = """(async () => { const out = [], wait = ms => new Promise(r => setTimeout(r, ms)); await wait(1000);
  const held = new Set(); let ts = performance.now() + 1e6, full = false, two = true, left = 1920;
  window.requestAnimationFrame = () => 0;
  navigator.getGamepads = () => [{ index: 0, mapping: 'standard', axes: [0, 0, 0, 0], buttons: Array.from({ length: 17 }, (_, i) => ({ pressed: held.has(i), value: 0 })) }];
  Object.defineProperty(screen, 'isExtended', { get: () => two }); Object.defineProperty(screen, 'availLeft', { get: () => left }); Object.defineProperty(screen, 'availTop', { get: () => 0 });
  Object.defineProperty(document, 'fullscreenElement', { get: () => full ? document.documentElement : null });
  const turn = () => { ts += 17; pollGamepads(ts); };
  // Whether a press of the D-pad does anything: the highlight comes up
  const works = async () => { padNav.el = null; held.add(13); turn(); held.delete(13); turn(); await wait(0); return !!padNav.el; };
  """
END = " return JSON.stringify(out); })()"


async def look(tmp_path, monkeypatch, does):
    monkeypatch.setenv("DISPLAY", ":99")        # a computer, not a Pi's own screen
    return await seen(tmp_path, monkeypatch, "/", 1920, 1080, START + does + END)


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestTheControllerIsThePresenters:
    """It works the prompter that fills the second screen, and no other."""

    async def test_only_full_screen_on_the_second_screen(self, tmp_path, monkeypatch):
        """In a window there, and full screen on the main one, it does nothing. A screen left of the main one counts too."""
        got = await look(tmp_path, monkeypatch, """out.push(await works()); full = true; out.push(await works());
          left = 0; out.push(await works()); left = -1920; out.push(await works());""")
        assert got == [False, True, False, True]

    async def test_with_one_screen_it_works_as_it_always_has(self, tmp_path, monkeypatch):
        """In a window or full screen."""
        got = await look(tmp_path, monkeypatch, "two = false; left = 0; out.push(await works()); full = true; out.push(await works());")
        assert got == [True, True]

    async def test_a_button_held_on_the_way_is_not_a_press(self, tmp_path, monkeypatch):
        """Held as the script goes full screen, it does nothing until it is let go and pressed again."""
        got = await look(tmp_path, monkeypatch, """held.add(0); turn(); full = true; padNav.lastUse = 0; turn(); out.push(!!padNav.lastUse);
          held.delete(0); turn(); held.add(0); turn(); out.push(!!padNav.lastUse);""")
        assert got == [False, True]

    async def test_it_cannot_leave_full_screen_by_itself(self, tmp_path, monkeypatch):
        """There the controller would stop working, and only the laptop could bring it back."""
        got = await look(tmp_path, monkeypatch, """full = true; const has = () => padItems(menuScope()).some(el => el.id === 'sb-full');
          out.push(has()); two = false; out.push(has());""")
        assert got == [False, True]

    async def test_the_laptops_own_page_is_not_turned(self, tmp_path, monkeypatch):
        """With the glass flipped, menus too, the prompter in Studio's page stays the right way up. The one on the glass is turned."""
        got = await look(tmp_path, monkeypatch, """const flip = () => { applySettings({ ...settings, mirrorVertical: true, mirrorMenus: true }); return document.body.classList.contains('menus-mirror-v'); };
          out.push(flip()); window.IN_STUDIO = true; out.push(flip()); two = false; out.push(flip());""")
        assert got == [True, False, True]
