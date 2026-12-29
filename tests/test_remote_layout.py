"""
The remote as one page (29 Dec 2026: "it's quite squished in the middle now"): the script has the page, what is chosen from
drops down over it, the cameras can be beside it, and the same menu is behind the three dots on every size.
"""

import pytest

from .test_parts_on_the_glass import END, REMOTE
from .test_remote_tabs import browser
from .test_text_fits import seen

BOX = """const box = id => { const r = document.getElementById(id).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round); }, vis = id => document.getElementById(id).checkVisibility(), hit = id => document.getElementById(id).click();
  const settle = () => wait(400), escape = () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
  """


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestOnePage:
    async def look(self, tmp_path, monkeypatch, does, width=1440, height=900):
        return await seen(tmp_path, monkeypatch, "/remote", width, height, REMOTE + BOX + does + END)

    async def test_the_script_has_the_page(self, tmp_path, monkeypatch):
        """All of the width with the cameras away, and nothing of the lists or the settings."""
        got = await self.look(tmp_path, monkeypatch, "camsBeside(false); await settle(); const p = box('preview-wrap'); out.push(p[0], p[2] === innerWidth, vis('tab-scripts'), vis('tab-settings'));")
        assert got == [0, True, False, False]

    async def test_the_chooser_says_what_is_up_and_drops_the_list(self, tmp_path, monkeypatch):
        """Over the script, which stays as it was. A press beside it or Escape puts it away."""
        got = await self.look(tmp_path, monkeypatch, """state.loadedScript = { filename: 'Opening.md', source: 'saved' }; arrive(); renderTitle(); const was = box('preview-wrap').join();
          out.push(document.getElementById('script-title').textContent, document.getElementById('pick-of').textContent, document.querySelector('#pick .chg i').textContent);
          hit('pick'); await settle(); out.push(vis('tab-scripts'), box('preview-wrap').join() === was, document.getElementById('pick').getAttribute('aria-expanded'), document.activeElement.id); escape(); out.push(vis('tab-scripts'), document.activeElement.id);
          hit('pick'); document.getElementById('preview').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })); out.push(vis('tab-scripts'));
          hit('pick'); document.querySelector('nav [data-view=free]').click(); out.push(vis('tab-scripts'), vis('free-box')); hit('pick'); hit('pick'); out.push(vis('free-box'));""")
        assert got == ["Opening", "Potato history · 1 min", "Change", True, True, "true", "lib-find", False, "pick", False, False, True, True]

    async def test_with_nothing_open_it_says_choose(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """state.loadedScript = null; setScriptHtml(''); arrive(null, ''); renderTitle(); out.push(document.getElementById('script-title').textContent, document.querySelector('#pick .chg i').textContent);
          document.querySelector('[data-empty=talk]').click(); out.push(vis('free-box'));""")
        assert got == ["No script open", "Choose", True]

    async def test_a_read_begun_elsewhere_is_what_shows(self, tmp_path, monkeypatch):
        """From the glass, the controller or a key, while this page had the freestyle up."""
        got = await self.look(tmp_path, monkeypatch, "phoneGo('free'); state.prompting = true; phoneStatus(); out.push(vis('preview'), vis('free-box'));")
        assert got == [True, False]

    async def test_the_settings_come_in_from_the_side(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """hit('ph-more'); out.push(vis('ph-sheet')); document.querySelector('[data-more=settings]').click(); await settle(); out.push(vis('tab-settings'), box('tab-settings')[2] === innerWidth, vis('preview'), vis('ph-sheet'));
          document.querySelector('#tab-settings .ph-back').click(); out.push(vis('tab-settings'));""")
        assert got == [True, True, True, True, False, False]

    async def test_picking_a_script_puts_the_list_away(self, tmp_path, monkeypatch):
        """A moment after, so that a second click in the same place still names it."""
        got = await self.look(tmp_path, monkeypatch, """arrive(); hit('pick'); state.loadedScript = { filename: 'Opening.md', source: 'saved' }; libPick(libKey({ filename: 'Opening.md', source: 'saved' })); out.push(phoneAt); await settle(); out.push(phoneAt);""")
        assert got == ["scripts", "read"]

    @pytest.mark.parametrize("width, height, way", [(1440, 900, "right"), (1024, 600, "right"), (820, 1180, "top"), (390, 844, "top")])
    async def test_the_cameras_are_beside_the_script(self, tmp_path, monkeypatch, width, height, way):
        """A column on its right, or a strip above it held upright: neither covers the other, and the choice is kept."""
        got = await self.look(tmp_path, monkeypatch, """if (besideOn()) hit('cams-side'); await settle(); out.push(vis('cam-stage')); hit('cams-side'); await settle(); const c = box('cam-stage'), s = box('preview-wrap');
          out.push(vis('cam-stage'), vis('cams-page'), s[2] <= c[0] ? 'right' : c[3] <= s[1] ? 'top' : 'over', c[2] <= innerWidth, s[3] - s[1] > 150, remembered('pp-cams-beside'));""", width, height)
        assert got == [False, True, False, way, True, True, "1"]

    async def test_their_own_page_has_them_whole(self, tmp_path, monkeypatch):
        """Multicam's controls are put away beside the script, and given back there if they were out."""
        got = await self.look(tmp_path, monkeypatch, """const told = []; Object.defineProperty(document.getElementById('cam-frame'), 'contentWindow', { value: { postMessage: m => { if ('on' in m) told.push(m.on); } } }); mcam.origin = 'http://x'; mcam.ready = true; mcam.clean = false;
          camsBeside(true); out.push(...told); mcam.clean = true; hit('cams-wide'); out.push(vis('tab-live')); Object.assign(mcam, { origin: 'http://x', ready: true, clean: true }); camsPlain(); out.push(...told); hit('cams-wide'); out.push(vis('tab-live'));""")
        assert got == [True, False, True, False, True]


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestTheListByProject:
    async def look(self, tmp_path, monkeypatch, does, width=1440, height=900):
        lines = """const lines = () => [...document.querySelectorAll('#lib-list .pj')].map(e => e.querySelector('.n').textContent + (e.classList.contains('shut') ? '' : ' (open)') + ' ' + e.querySelector('.c').textContent.trim()); phoneGo('scripts');
          """
        return await seen(tmp_path, monkeypatch, "/remote", width, height, REMOTE + BOX + lines + does + END)

    async def test_every_project_is_a_line_and_the_one_in_use_is_open(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """arrive(); out.push(...lines(), vis('lib-pick'), document.querySelectorAll('#lib-list .pj-in .pt').length); parts.forEach(x => x.recordings = 1); arrive(); out.push(lines()[0]);
          document.querySelector('[data-proj=a] .m').click(); out.push(lines()[0]);""")
        assert got == ["Potato history (open) 2 of 3 left", "Other ", "No project ", False, 3, "Potato history (open) All recorded", "Potato history All recorded"]

    async def test_pressing_another_uses_it(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """arrive(); document.querySelector('[data-proj=b] .m').click(); out.push(last()); pjWait = null; arrive(null, 'b'); out.push(...lines());""")
        assert got == ['{"do":"choose","id":"b"}', "Potato history 2 of 3 left", "Other (open) ", "No project "]

    async def test_a_parts_script_is_said_once(self, tmp_path, monkeypatch):
        """On the part's line, whose menu puts it on the prompter. Those of no part are under Other scripts."""
        got = await self.look(tmp_path, monkeypatch, """arrive(); const names = () => [...document.querySelectorAll('#lib-list [data-script]')].map(e => e.dataset.script); out.push(names().length); state.samples.saved.push({ name: 'Spare', filename: 'Spare.md', source: 'saved', project: 'a' }); renderLib();
          out.push(names().join(), document.querySelector('#lib-list .r.h').textContent); document.querySelector('[data-part=p1] [data-do=row-menu]').click(); [...document.querySelectorAll('#row-menu button')].find(b => b.textContent.startsWith('Put')).click(); out.push(asked[asked.length - 1].filename);""")
        assert got == [0, "saved/Spare.md", "Other scripts", "Opening.md"]

    async def test_with_no_projects_it_is_as_it_was(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, "pjArrived({ projects: [], groups: [], current: '', filming: null }); out.push(lines().length, vis('lib-pick'));")
        assert got == [0, True]
