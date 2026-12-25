"""
A new script made on the prompter's own screen, in a real browser: until 25 Dec 2026 only the remote could make one.
"""

import pytest

from .test_remote_tabs import browser
from .test_text_fits import seen

START = """(async () => { const out = [], wait = ms => new Promise(r => setTimeout(r, ms)), at = () => padNav.el && padNav.el.id;
  const showing = () => ['main', 'scripts'].filter(p => !document.getElementById('sb-' + p).hidden).join(), press = i => padMenuButton(i);
  const label = () => osk.open ? document.getElementById('osk-label').textContent : '';
  const until = async f => { for (let i = 0; i < 60 && !f(); i++) await wait(100); return !!f(); };
  const text = async f => (await (await fetch('/scripts/download?source=saved&filename=' + encodeURIComponent(f))).text());
  await wait(1200); standbyShow(true); padNav.scope = menuScope(); padFocus(document.getElementById('sb-start'));
  const type = t => [...t].forEach(c => window.dispatchEvent(new KeyboardEvent('keydown', { key: c === '|' ? 'Enter' : c, cancelable: true })));
  const paste = t => { const d = new DataTransfer(); d.setData('text/plain', t); window.dispatchEvent(new ClipboardEvent('paste', { clipboardData: d, cancelable: true })); };
  standbyPick(); """
END = " return JSON.stringify(out); })()"


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestNewScript:
    async def look(self, tmp_path, monkeypatch, does, width=1920, height=1080):
        return await seen(tmp_path, monkeypatch, "/", width, height, START + does + END)

    async def test_with_only_the_controller(self, tmp_path, monkeypatch):
        """A name, the words, and it is on screen with Start next."""
        got = await self.look(tmp_path, monkeypatch, """padFocus(document.getElementById('sb-new')); press(0); out.push(label());
          const key = k => { padFocus([...document.querySelectorAll('#osk [data-osk-key]')].find(b => b.textContent === k)); press(0); };
          key('h'); key('i'); press(9); out.push(label(), !!padNav.el && document.getElementById('osk').contains(padNav.el));
          key('g'); key('o'); press(9);
          out.push(await until(() => standby.loaded && standby.loaded.filename === 'hi.md'), showing(), at(), await text('hi.md'));""")
        assert got == ["What is the new script called?", "The words of “hi”", True, True, "main", "sb-start", "# hi\n\ngo"]

    async def test_with_a_keyboard_and_pasting(self, tmp_path, monkeypatch):
        """Lines stay lines in the words, and become spaces in a name. A heading of its own is not given a second one."""
        got = await self.look(tmp_path, monkeypatch, """scriptNew(); paste('My\\r\\nvideo'); type('|'); type('One|'); paste('two\\r\\nthree'); oskDo('done');
          await until(() => showing() === 'main'); out.push(await text('My video.md'));
          standbyPick(); scriptNew(); type('Own|'); paste('# Mine\\n\\nHello'); oskDo('done'); await until(() => showing() === 'main'); out.push(await text('Own.md'));""")
        assert got == ["# My video\n\nOne\ntwo\nthree", "# Mine\n\nHello"]

    async def test_cancelled_it_is_kept_for_next_time(self, tmp_path, monkeypatch):
        """B by mistake doesn't lose a script typed with a controller. No name makes nothing."""
        got = await self.look(tmp_path, monkeypatch, """padFocus(document.getElementById('sb-new')); scriptNew(); type('Long'); press(9); type('Many words'); press(1);
          out.push(osk.open, at(), standbyAll().some(s => s.source === 'saved')); scriptNew(); out.push(osk.text); press(9); out.push(osk.text); press(9);
          await until(() => showing() === 'main'); out.push(await text('Long.md')); standbyPick(); scriptNew(); out.push(osk.text); press(9); out.push(osk.open, scriptMaking);""")
        assert got == [False, "sb-new", False, "Long", "Many words", "# Long\n\nMany words", "", False, False]

    async def test_no_words_yet_and_the_same_name_again(self, tmp_path, monkeypatch):
        """Named here and written on the remote. A second of the name never goes over the first."""
        got = await self.look(tmp_path, monkeypatch, """for (const words of ['', 'Second']) { standbyPick(); scriptNew(); type('Intro|'); type(words); oskDo('done'); await until(() => showing() === 'main'); }
          out.push(await text('Intro.md'), await text('Intro 2.md'));""")
        assert got == ["# Intro\n\n", "# Intro\n\nSecond"]

    async def test_into_the_folder_and_project_in_use(self, tmp_path, monkeypatch):
        """It goes where you are looking, and into the project chosen."""
        got = await self.look(tmp_path, monkeypatch, """sendWs({ type: 'new_folder', name: 'Bikes' }); await wait(300); sendWs({ type: 'new_script', folder: 'Bikes', name: 'Old' });
          await until(() => standbyAll().some(s => s.folder === 'Bikes')); pjAsk({ do: 'make', name: 'Trek' }, 'Trek', true); await until(() => pj.current); pjAll = true;
          standbyScripts(true); scriptOpen(['Bikes']); scriptNew(); type('New|'); type('Hi'); oskDo('done');
          await until(() => standbyAll().some(s => s.filename === 'Bikes/New.md')); const s = standbyAll().find(s => s.filename === 'Bikes/New.md'); out.push(!!s && pjName(s.project));""")
        assert got == ["Trek"]

    @pytest.mark.parametrize("width, height", [(1920, 1080), (1280, 800), (1024, 600)])
    async def test_the_buttons_fit(self, tmp_path, monkeypatch, width, height):
        """Back, Import and New script side by side, none cut or over another."""
        got = await self.look(tmp_path, monkeypatch, """const r = ['sb-scripts-back', 'sb-import', 'sb-new'].map(i => document.getElementById(i)).map(e => [e.getBoundingClientRect(), e.scrollWidth <= e.clientWidth + 1]);
          out.push(r.every(([b, fits], i) => fits && b.width > 0 && b.right <= innerWidth && b.bottom <= innerHeight && (!i || r[i - 1][0].right <= b.left)));""", width, height)
        assert got == [True]
