"""
A project's parts on the prompter's own screen, in a real browser with the controller's highlight (26 Dec 2026: Record
in Studio opened the prompter with every script and not the project just made, so nothing could be added to it there).
"""

import pytest

from .test_remote_tabs import browser
from .test_text_fits import seen

START = """(async () => { const out = [], wait = ms => new Promise(r => setTimeout(r, ms)), at = () => padNav.el && padNav.el.id;
  const showing = () => ['main', 'scripts'].filter(p => !document.getElementById('sb-' + p).hidden).join(), text = id => document.getElementById(id).textContent;
  const type = t => [...t].forEach(c => window.dispatchEvent(new KeyboardEvent('keydown', { key: c === '|' ? 'Enter' : c, cancelable: true })));
  await wait(1200); sessionStorage.removeItem('autocue.filming'); standbyShow(true); padNav.scope = menuScope(); padFocus(document.getElementById('sb-start'));
  const asked = []; sendWs = m => asked.push(m); const last = () => { const { type, ...m } = asked[asked.length - 1]; return JSON.stringify(m); };
  standby.samples = { samples: [{ name: 'Welcome', filename: 'welcome.md', source: 'samples' }], saved: [{ name: 'Opening', filename: 'Opening.md', source: 'saved', project: 'a' },
    { name: 'Bikes', filename: 'Bikes.md', source: 'saved', project: '' }], drive: { on: true }, importable: [{ id: 'd1', title: 'Spuds', path: [] }, { id: 'd2', title: 'Chips', path: [] }] };
  const part = (id, name, more) => ({ id, name, kind: 'camera', day: '', recordings: 0, script: null, ...more }), op = { filename: 'Opening.md', source: 'saved', title: 'Opening' };
  let parts = [part('p1', 'Intro', { script: op, recordings: 2 }), part('p2', 'The field'), part('p3', 'Walk and talk', { kind: 'freestyle', day: '2026-12-28' })];
  const arrive = (filming, current) => pjArrived({ projects: [{ id: 'a', name: 'Potato history', group: '', studio: 's1', parts }, { id: 'b', name: 'Other', group: '' }], current: current === undefined ? 'a' : current, filming: filming || null });
  const film = (p, from) => ({ project: 's1', part: p, from: from || 1, until: Date.now() + 1e6, in: 'a' });
  const rows = () => [...document.querySelectorAll('.sb-part')].map(e => e.querySelector('b').textContent + ' | ' + e.querySelector('small').textContent + ' | ' + [...e.querySelectorAll('button')].map(b => b.textContent).join(', '));
  """
END = " return JSON.stringify(out); })()"


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestPartsOnTheGlass:
    async def look(self, tmp_path, monkeypatch, does, width=1920, height=1080):
        return await seen(tmp_path, monkeypatch, "/", width, height, START + does + END)

    async def test_the_project_opens_at_its_parts(self, tmp_path, monkeypatch):
        """In order, each with its script or without, then the project's own scripts. The first not filmed yet is next."""
        got = await self.look(tmp_path, monkeypatch, """arrive(); standbyPick(); out.push(...rows(), at(), text('sb-scripts-where'),
          [...document.querySelectorAll('#sb-list .sb-script .sb-row-name')].map(e => e.textContent).join());""")
        assert got == ["1. Intro | Opening · 2 recordings | Change script, Record more", "2. The field | No script yet | Add a script, Record",
                       "3. Walk and talk | Freestyle · Mon 28 Dec | Record", "pt-script-p2", "Potato history", "Opening"]

    async def test_a_project_only_here_is_as_it_was(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, "arrive(null, 'b'); standbyPick(); out.push(rows().length, !!document.getElementById('pt-new'), text('sb-list').includes('Welcome'));")
        assert got == [0, False, True]

    async def test_a_project_with_no_parts_yet_offers_one(self, tmp_path, monkeypatch):
        """And the new part is next to be pressed once Studio has it."""
        got = await self.look(tmp_path, monkeypatch, """parts = []; arrive(); standbyPick(); document.getElementById('pt-new').click(); type('Outro|'); out.push(last());
          pjDone({ do: 'part_make', ok: true, id: 'p9' }); parts = [part('p9', 'Outro')]; arrive(); out.push(at());""")
        assert got == ['{"do":"part_make","id":"a","name":"Outro"}', "pt-script-p9"]

    async def test_film_this_in_studio_leads_to_adding_the_script(self, tmp_path, monkeypatch):
        """Pressed in Studio for a part with none: the prompter opens in that project. Once for each press."""
        got = await self.look(tmp_path, monkeypatch, """arrive(null, 'b'); out.push(showing()); arrive(film('p2')); out.push(showing(), at(), rows()[1], text('sb-filming'));
          standbyScripts(false); arrive(film('p2')); out.push(showing()); arrive(film('p2', 2)); out.push(showing()); arrive(film('p1', 3)); out.push(showing(), at());""")
        assert got == ["main", "scripts", "pt-script-p2", "2. The field | Ready to record · No script yet | Add a script, Start without",
                       "For The field. No script for it yet", "main", "scripts", "main", "sb-start"]

    async def test_one_press_of_record_is_enough(self, tmp_path, monkeypatch):
        """With the part up and no script, the row starts without one instead of asking for Record again. A freestyle part has Start."""
        got = await self.look(tmp_path, monkeypatch, """arrive(film('p2')); document.getElementById('pt-film-p2').click(); out.push(JSON.stringify(asked[asked.length - 1]));
          parts[1].kind = 'voiceover'; arrive(film('p2')); document.getElementById('pt-film-p2').click(); out.push(JSON.stringify(asked[asked.length - 1]));
          arrive(film('p3', 2)); out.push(showing(), at(), document.getElementById('sb-start').disabled); document.getElementById('sb-start').click(); out.push(JSON.stringify(asked[asked.length - 1]));""")
        assert got == ['{"type":"start_freestyle","mode":"new","target":""}', '{"type":"start_freestyle","mode":"new","target":"","sound":true}',
                       "main", "sb-start", False, '{"type":"start_freestyle","mode":"new","target":""}']

    async def test_somebody_reading_is_not_taken_away_from_it(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, "arrive(); prompterActive = () => true; arrive(film('p2')); out.push(showing());")
        assert got == ["main"]

    async def test_a_new_script_for_the_part_being_filmed_goes_up(self, tmp_path, monkeypatch):
        """Written with the controller, saved for that part, and filmed: Start is next."""
        got = await self.look(tmp_path, monkeypatch, """const posts = []; mxPost = async (g, path, body) => { posts.push(path, body.part, body.project); return { filename: 'Hi.md', source: 'saved', title: 'Hi' }; };
          arrive(film('p2')); padActivate(); out.push(text('pj-pop').includes('A script for The field'), at()); padActivate(); type('Hi|'); type('Hello'); oskDo('done'); await wait(100);
          out.push(...posts, last()); parts[1].script = op; arrive(film('p2', 2)); pjDone({ do: 'part_film', ok: true }); out.push(showing(), at());""")
        assert got == [True, "pt-write", "/scripts", "p2", "a", '{"do":"part_film","id":"a","part":"p2"}', "main", "sb-start"]

    async def test_one_from_google_drive(self, tmp_path, monkeypatch):
        """One script for one part: choosing another takes its place."""
        got = await self.look(tmp_path, monkeypatch, """arrive(); standbyPick(); padActivate(); document.getElementById('pt-import').click();
          document.getElementById('pj-imp-d1').click(); document.getElementById('pj-imp-d2').click(); out.push(document.querySelectorAll('#pj-list .now').length); document.getElementById('pj-import').click(); out.push(last());
          pjDone({ do: 'import', ok: true }); out.push(!!pjPop, at());""")
        assert got == [1, '{"do":"import","items":[{"id":"d2"}],"part":"p2"}', False, "pt-film-p2"]

    async def test_one_that_is_here_and_none(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """arrive(); standbyPick(); padActivate(); out.push(!!document.getElementById('pt-none'), [...document.querySelectorAll('#pj-list [data-ptpick]')].map(b => b.textContent).join());
          document.querySelector('[data-ptpick]').click(); out.push(last()); pjDone({ do: 'part_script', ok: true }); out.push(at());
          document.getElementById('pt-script-p1').click(); document.getElementById('pt-none').click(); out.push(last()); pjDone({ do: 'part_script', ok: true }); out.push(at());""")
        assert got == [False, "Opening,Bikes", '{"do":"part_script","id":"a","part":"p2","script":{"filename":"Opening.md","source":"saved","title":"Opening"}}',
                       "pt-film-p2", '{"do":"part_script","id":"a","part":"p1","script":null}', "pt-script-p1"]

    async def test_finishing_and_why_not(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """arrive(film('p2')); document.getElementById('pt-finish').click(); out.push(last()); pjDone({ do: 'part_finish', ok: true }); arrive();
          out.push(!!document.getElementById('pt-finish'), document.getElementById('sb-filming').hidden); document.getElementById('pt-film-p2').click(); pjDone({ do: 'part_film', ok: false, why: "GORILLAGEAR Studio isn't open" });
          out.push(text('toasts').includes("Studio isn't open"));""")
        assert got == ['{"do":"part_finish"}', False, True, True]

    async def test_the_controller_gets_to_every_button(self, tmp_path, monkeypatch):
        """Down the parts and across each one, with none skipped."""
        got = await self.look(tmp_path, monkeypatch, """arrive(film('p2')); padFocus(document.getElementById('pt-script-p1')); const go = d => { padMove(menuScope(), d); return at(); };
          out.push(go('right'), go('down'), go('left'), go('down'), go('down'), go('right'));""")
        assert got[:4] == ["pt-film-p1", "pt-film-p2", "pt-script-p2", "pt-film-p3"] and got[4] in ("pt-new", "pt-finish") and got[5] == "pt-finish"

    @pytest.mark.parametrize("width, height", [(1920, 1080), (1280, 800), (1024, 600)])
    async def test_long_names_fit(self, tmp_path, monkeypatch, width, height):
        """Nothing goes off the side, under a button or over the row at the top, however long the names."""
        got = await self.look(tmp_path, monkeypatch, """const long = 'Everything about potatoes from the Andes to the chip shop and back again, twice over'; parts = [part('p1', long, { script: { ...op, title: long }, recordings: 12 }), part('p2', long)];
          arrive(film('p2')); const box = e => e.getBoundingClientRect();
          for (const row of document.querySelectorAll('.sb-part')) { const r = box(row), w = box(row.querySelector('.sb-part-words')), b = [...row.querySelectorAll('button')];
            if (r.right > innerWidth || w.right > box(b[0]).left + 1 || b.some(x => box(x).right > r.right || x.scrollWidth > x.clientWidth + 1)) out.push('row'); }
          standbyScripts(false); renderStandby(); const k = box(document.getElementById('sb-filming'));
          for (const id of ['sb-side', 'sb-kicker', 'studio-home', 'sb-to-remote', 'sb-show-me', 'sb-full']) { const e = document.getElementById(id), o = e && box(e); if (o && o.width && k.right > o.left + 1 && k.left < o.right && k.bottom > o.top + 1 && k.top < o.bottom - 1) out.push('top over ' + id); }
          if (k.right > innerWidth) out.push('top off');""", width, height)
        assert got == []


REMOTE = START.split("  await wait(1200);")[0].split("  const showing")[0] + """
  await wait(1200); sessionStorage.removeItem('autocue.filmingRemote'); lib.tab = 'scripts';
  const asked = []; send = m => { asked.push(m); return true; }; const last = () => { const { type, ...m } = asked[asked.length - 1]; return JSON.stringify(m); };
  state.samples = { samples: [], folders: [], saved: [{ name: 'Opening', filename: 'Opening.md', source: 'saved', project: 'a' }, { name: 'Bikes', filename: 'Bikes.md', source: 'saved', project: '' }],
    drive: { on: true }, importable: [{ id: 'd1', title: 'Spuds', path: [] }, { id: 'd2', title: 'Chips', path: [] }] };
  const part = (id, name, more) => ({ id, name, kind: 'camera', day: '', recordings: 0, script: null, ...more }), op = { filename: 'Opening.md', source: 'saved', title: 'Opening' };
  let parts = [part('p1', 'Intro', { script: op, recordings: 2 }), part('p2', 'The field'), part('p3', 'Walk and talk', { kind: 'freestyle', day: '2026-12-28' })];
  const arrive = (filming, current) => pjArrived({ projects: [{ id: 'a', name: 'Potato history', group: '', studio: 's1', parts }, { id: 'b', name: 'Other', group: '' }], current: current === undefined ? 'a' : current, filming: filming || null });
  const film = (p, from) => ({ project: 's1', part: p, from: from || 1, until: Date.now() + 1e6, in: 'a' });
  const press = (what, id) => document.querySelector(`#tab-scripts [data-pt="${what}"]` + (id ? `[data-id="${id}"]` : '')).click(), pick = (what, id) => document.querySelector(`#lib-sheet [data-pj="${what}"]` + (id ? `[data-id="${id}"]` : '')).click();
  const rows = () => [...document.querySelectorAll('#lib-list .pt')].map(e => [...e.querySelectorAll('.n > *, .a')].map(x => x.textContent).join(' | '));
  """


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestPartsOnTheRemote:
    async def look(self, tmp_path, monkeypatch, does, width=1440, height=900):
        return await seen(tmp_path, monkeypatch, "/remote", width, height, REMOTE + does + END)

    async def test_the_parts_come_first_in_the_project(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """arrive(film('p2')); out.push(...rows(), document.querySelector('#lib-pick small').textContent);
          press('finish'); out.push(last()); pjDone({ do: 'part_finish', ok: true }); arrive(null, 'b'); out.push(rows().length);""")
        assert got == ["1. Intro | Opening · 2 recordings | Record more", "2. The field | Ready to record · Add a script | Start without",
                       "3. Walk and talk | Freestyle · Mon 28 Dec | Record", "Recording into The field", '{"do":"part_finish"}', 0]

    async def test_starting_without_a_script(self, tmp_path, monkeypatch):
        """The part is up already: the row starts, and doesn't ask Studio for it again."""
        got = await self.look(tmp_path, monkeypatch, """arrive(film('p2')); press('film', 'p2'); out.push(JSON.stringify(asked.filter(m => m.type === 'start_freestyle')), asked.some(m => m.do === 'part_film'));""")
        assert got == ['[{"type":"start_freestyle","mode":"new","target":""}]', False]

    async def test_a_part_added_and_filmed(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """arrive(); press('new'); document.getElementById('pj-name').value = 'Outro'; pick('pt-make'); out.push(last()); pjDone({ do: 'part_make', ok: true, id: 'p4' }); out.push(!!sheet);
          press('film', 'p1'); out.push(last()); pjDone({ do: 'part_film', ok: false, why: "GORILLAGEAR Studio isn't open" }); out.push(document.body.textContent.includes("GORILLAGEAR Studio isn't open"));
          pjWait = null; const n = asked.length; state.prompting = true; press('film', 'p1'); out.push(asked.length - n);""")
        assert got == ['{"do":"part_make","id":"a","name":"Outro"}', False, '{"do":"part_film","id":"a","part":"p1"}', True, 0]

    async def test_a_script_for_it_every_way(self, tmp_path, monkeypatch):
        """A new one, one from Google Drive, one that is here, and none."""
        got = await self.look(tmp_path, monkeypatch, """arrive(); press('open', 'p2'); pick('pt-write'); out.push(JSON.stringify(asked[asked.length - 1]));
          press('open', 'p2'); pick('pt-import'); pick('tick', 'd1'); pick('tick', 'd2'); pick('import'); out.push(last()); pjDone({ do: 'import', ok: true, undo: 1 }); out.push(!!sheet);
          press('open', 'p2'); pick('pt-pick'); out.push(last()); pjDone({ do: 'part_script', ok: true }); out.push(!!sheet);
          press('open', 'p1'); pick('pt-none'); out.push(last()); pjDone({ do: 'part_script', ok: true });
          arrive(film('p2')); press('open', 'p2'); pick('pt-pick'); pjDone({ do: 'part_script', ok: true }); out.push(last());""")
        assert got == ['{"type":"new_script","folder":"","part":"p2"}', '{"do":"import","items":[{"id":"d2"}],"part":"p2"}', False,
                       '{"do":"part_script","id":"a","part":"p2","script":{"filename":"Opening.md","source":"saved","title":"Opening"}}', False,
                       '{"do":"part_script","id":"a","part":"p1","script":null}', '{"do":"part_film","id":"a","part":"p2"}']

    MENU = """const ev = (e, type, more) => { const b = e.getBoundingClientRect(); return e.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, clientX: b.left + 20, clientY: b.top + 10, ...more })); };
          const partRow = id => document.querySelector(`#lib-list [data-part="${id}"] .m`), items = () => [...document.querySelectorAll('#row-menu button')].map(b => b.textContent).join(', '), choose = t => [...document.querySelectorAll('#row-menu button')].find(b => b.textContent === t).click();
          const twice = e => { e.scrollIntoView({ block: 'nearest' }); const b = e.getBoundingClientRect(), on = { bubbles: true, cancelable: true, clientX: b.left + 20, clientY: b.top + 10 }; e.dispatchEvent(new MouseEvent('click', { ...on, detail: 1 })); document.elementFromPoint(on.clientX, on.clientY).dispatchEvent(new MouseEvent('click', { ...on, detail: 2 })); };
          """

    async def test_a_right_click_opens_the_menu(self, tmp_path, monkeypatch):
        """29 Dec 2026: it was the browser's own here, and Studio's menu on every other page. With Shift it is still the browser's."""
        got = await self.look(tmp_path, monkeypatch, self.MENU + """arrive(); out.push(ev(partRow('p1'), 'contextmenu'), items()); ev(partRow('p3'), 'contextmenu'); out.push(items());
          document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); out.push(document.getElementById('row-menu').hidden, ev(partRow('p1'), 'contextmenu', { shiftKey: true }), document.getElementById('row-menu').hidden);
          ev(partRow('p1'), 'contextmenu'); choose('Record more'); out.push(last()); pjWait = null; ev(partRow('p2'), 'contextmenu'); choose('Add a script'); out.push(sheet.part);""")
        assert got == [False, "Record more, Put its script on the prompter, Change its script, Rename, Delete", "Record, Rename, Delete", True, True, True, '{"do":"part_film","id":"a","part":"p1"}', "p2"]

    async def test_deleting_from_the_menu_asks_first(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, self.MENU + """arrive(); const n = asked.length; ev(partRow('p1'), 'contextmenu'); choose('Delete'); out.push(asked.length - n, document.querySelector('#row-menu p').textContent, items());
          choose('Keep it'); out.push(asked.length - n); ev(partRow('p1'), 'contextmenu'); choose('Delete'); choose('Delete'); out.push(last());""")
        assert got == [0, "2 recordings of it go with it. You can restore it from the recycle bin.", "Keep it, Delete", 0, '{"do":"part_remove","id":"a","part":"p1"}']

    async def test_a_double_click_names_it(self, tmp_path, monkeypatch):
        """A part, which the first click opened; a script, as before; and the project in use."""
        got = await self.look(tmp_path, monkeypatch, self.MENU + """const box = () => document.getElementById('lib-ren'), enter = (b, t) => { b.value = t; b.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })); };
          state.samples.saved = [{ name: 'Spare', title: 'Spare', filename: 'Spare.md', source: 'saved', folder: '', path: [], project: 'a' }]; arrive(); phoneGo('scripts'); await wait(200);
          twice(partRow('p1')); out.push(!!sheet, box().value); enter(box(), 'Start'); out.push(last(), !!box()); twice(partRow('p3')); out.push(box().value); lib.ren = null; renderLib();
          twice(document.querySelector('#lib-list [data-script]')); out.push(box().value); lib.ren = null; renderLib();
          twice(document.querySelector('#lib-list [data-proj=a] .m')); out.push(document.getElementById('pj-name').value); enter(document.getElementById('pj-name'), 'Spuds'); out.push(last());""")
        assert got == [False, "Intro", '{"do":"part_rename","id":"a","part":"p1","name":"Start"}', False, "Walk and talk", "Spare", "Potato history", '{"do":"rename","id":"a","name":"Spuds"}']

    async def test_quick_record_with_nothing_open(self, tmp_path, monkeypatch):
        """29 Dec 2026: with no script open there was no telling how to record one without a project."""
        got = await self.look(tmp_path, monkeypatch, """state.loadedScript = null; setScriptHtml(''); arrive(null, 'a'); const says = () => document.getElementById('preview').textContent, on = q => document.querySelector(`#preview [data-empty=${q}]`);
          out.push(says().includes('Pick a part of Potato history'), on('part').textContent); on('part').click(); out.push(last()); pjWait = null; on('loose').click(); out.push(last()); pjWait = null; arrive(null, '');
          out.push(says().includes('Quick record'), says().includes('in a project later'), document.querySelector('#lib-pick .chg').textContent); on('choose').click(); out.push(lib.all, lib.tab);""")
        assert got[0] is True and got[2] == '{"do":"part_film","id":"a","part":"p2"}' and got[3] == '{"do":"choose","id":""}'
        assert got[4:] == [True, True, "Choose", True, "scripts"]

    async def test_film_this_in_studio_opens_the_scripts_there(self, tmp_path, monkeypatch):
        """Shown inside Studio, once for each press. A remote of its own is left where it is."""
        got = await self.look(tmp_path, monkeypatch, """lib.tab = 'recs'; arrive(film('p2')); out.push(lib.tab); window.IN_STUDIO = true; arrive(film('p2')); out.push(lib.tab); arrive(film('p2', 2)); out.push(lib.tab, phoneAt);""", 420, 860)
        assert got == ["recs", "recs", "scripts", "scripts"]

    @pytest.mark.parametrize("width, height", [(1440, 900), (1024, 600), (360, 740)])
    async def test_long_names_fit(self, tmp_path, monkeypatch, width, height):
        got = await self.look(tmp_path, monkeypatch, """const long = 'Everything about potatoes from the Andes to the chip shop and back again, twice over'; parts = [part('p1', long, { script: { ...op, title: long }, recordings: 12 }), part('p2', long)];
          phoneGo('scripts'); arrive(film('p2')); await wait(500); const box = e => e.getBoundingClientRect(), list = box(document.getElementById('lib-list')); out.push(rows().length);
          for (const e of document.querySelectorAll('#lib-list .pt .a, #lib-list .pt-foot .a')) { const b = box(e); if (!b.width || b.right > list.right + 1 || e.scrollWidth > e.clientWidth + 1) out.push(e.textContent); }
          for (const e of document.querySelectorAll('#lib-list .pt')) if (box(e.querySelector('.n')).right > box(e.querySelector('.a')).left + 1) out.push('words under the button');""", width, height)
        assert got == [2]


# Enough scripts for folders: two of the project's own, and the others in projects, in a folder of the disk, in none and put away
MANY = """const s = (name, project, folder) => ({ name, title: name, filename: (folder ? folder + '/' : '') + name + '.md', source: 'saved', folder: folder || '', path: folder ? [folder] : [], project: project || '' });
  const many = [s('Outro', 'a'), s('Opening', 'a'), s('Bench 10', 'b'), s('Bench 2', 'b'), s('Bench 1', 'b'), s('Old one', 'c'), s('Loose'), s('Lost'), s('Sponsor', '', 'Adverts'), s('Hire', '', 'Adverts'), s('Gravel', 'd'), s('Road', 'd')];
  const projects = [{ id: 'a', name: 'Potato history', group: '', studio: 's1', parts: parts }, { id: 'b', name: 'Workshop', group: 'g' }, { id: 'c', name: 'Last year', group: 'archive', archived: true }, { id: 'd', name: 'Bikes', group: '' }];
  const arriveMany = () => pjArrived({ projects, groups: [{ id: 'g', name: 'Films' }, { id: 'archive', name: 'Archive', archive: true }], current: 'a', filming: null });
  const looked = []; const realFetch = window.fetch; window.fetch = (url, o) => String(url).startsWith('/scripts/find') ? (looked.push(decodeURIComponent(String(url).split('q=')[1])), Promise.resolve(new Response(JSON.stringify({ found: /potato|mind/.test(url) ? [{ filename: 'Road.md', source: 'saved', line: 'Mind the potato on the road' }] : [] })))) : realFetch(url, o);
  """


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestOtherScriptsInFolders:
    """27 Dec 2026: choosing a part's script showed every other script in one long list."""

    async def remote(self, tmp_path, monkeypatch, does, width=1440, height=900):
        return await seen(tmp_path, monkeypatch, "/remote", width, height, REMOTE + MANY + """state.samples.saved = many; state.samples.importable = [{ id: 'd1', title: 'Potato extra', path: [] }]; phoneGo('scripts'); arriveMany(); press('open', 'p2');
          const its = () => [...document.querySelectorAll('#lib-sheet .its .r')].map(e => (e.classList.contains('in') ? '  ' : '') + [...e.querySelectorAll('.n > *, .c')].map(x => x.textContent).join(' | '));
          const find = async t => { const b = document.getElementById('pj-find'); b.focus(); b.value = t; b.dispatchEvent(new Event('input', { bubbles: true })); await wait(400); };
          """ + does + END)

    async def glass(self, tmp_path, monkeypatch, does):
        return await seen(tmp_path, monkeypatch, "/", 1920, 1080, START + MANY + """standby.samples = { ...standby.samples, saved: many }; arriveMany(); standbyPick(); document.getElementById('pt-script-p2').click();
          const its = () => [...document.querySelectorAll('#pj-list > *')].map(e => (e.classList.contains('in') ? '  ' : '') + (e.querySelector('.n') ? [...e.children].map(x => x.textContent).filter(Boolean).join(' | ') : e.textContent));
          """ + does + END)

    FOLDERS = ["Adverts | 2", "Bikes | 2", "Workshop | Films | 3", "Unsorted | 2", "Archive | 1"]

    async def test_folders_shut_with_the_archive_last(self, tmp_path, monkeypatch):
        """The project's own scripts are there to press; the rest are a folder for each project. One opened stays open."""
        got = await self.remote(tmp_path, monkeypatch, "out.push(...its().slice(2)); pick('pt-fold', 'p:b'); arriveMany(); out.push(...its().slice(8, 12)); pick('pt-fold', 'p:b'); out.push(its().length);")
        assert got == ["In Potato history", "Opening", "Outro", "Other scripts", *self.FOLDERS, "Workshop | Films | 3", "  Bench 1", "  Bench 2", "  Bench 10", 11]

    async def test_the_one_chosen_is_in_view(self, tmp_path, monkeypatch):
        """The folder that has the part's script now is open."""
        got = await self.remote(tmp_path, monkeypatch, "parts[1].script = { filename: 'Loose.md', source: 'saved', title: 'Loose' }; arriveMany(); out.push(...its().filter(x => x.startsWith(' ')));")
        assert got == ["  Loose | Chosen", "  Lost"]

    async def test_a_few_are_all_shown(self, tmp_path, monkeypatch):
        """No folder to open first when there is little to look through, and no search. The Archive stays shut."""
        got = await self.remote(tmp_path, monkeypatch, "state.samples.saved = many.slice(4, 8).concat(many[0]); arriveMany(); out.push(...its().slice(5), !!document.getElementById('pj-find'));")
        assert got == ["Workshop | Films | 1", "  Bench 1", "Unsorted | 2", "  Loose", "  Lost", "Archive | 1", False]

    async def test_searched_by_name_project_and_words(self, tmp_path, monkeypatch):
        """Any order of words, in every folder at once, then in what is said, then in Google Drive. What is typed stays typed."""
        got = await self.remote(tmp_path, monkeypatch, """await find('10 workshop'); out.push(...its()); await find('potato'); out.push(...its(), looked.join(), document.activeElement.id, document.activeElement.value);
          pick('pt-import'); out.push(sheet.find, sheet.part); PJ_DO.back(); press('open', 'p2'); await find('zebra'); out.push(document.querySelector('#lib-sheet .none').textContent);
          await find('potato'); pick('pt-pick', 's:Road.md'); out.push(last());""")
        assert got == ["Bench 10 | Workshop",
                       "Opening | Potato history", "Outro | Potato history", "In the words", "Road | Mind the potato on the road", "Look in Google Drive | One more there, not imported",
                       "10 workshop,potato", "pj-find", "potato", "potato", "p2", got[-2],
                       '{"do":"part_script","id":"a","part":"p2","script":{"filename":"Road.md","source":"saved","title":"Road"}}']

    async def test_the_library_finds_words_too(self, tmp_path, monkeypatch):
        got = await self.remote(tmp_path, monkeypatch, """pjClose(); document.getElementById('lib-find').value = 'mind'; renderLib(); await wait(400);
          out.push(...[...document.querySelectorAll('#lib-list .n')].map(e => [...e.children].map(x => x.textContent).join(' | ')));""")
        assert got == ["In the words", "Road | Mind the potato on the road"]

    @pytest.mark.parametrize("width, height", [(1440, 900), (360, 740)])
    async def test_it_fits(self, tmp_path, monkeypatch, width, height):
        """Nothing runs off the side, with long names, shut, open or searched."""
        got = await self.remote(tmp_path, monkeypatch, """const long = 'Everything about potatoes from the Andes to the chip shop and back again'; projects[3].name = many[10].name = many[10].title = long; if (PHONE.matches) phoneGo('scripts'); arriveMany(); pick('pt-fold', 'p:d'); await wait(300);
          const over = () => { const r = document.getElementById('lib-sheet').getBoundingClientRect(); return [...document.querySelectorAll('#lib-sheet *')].filter(e => { const b = e.getBoundingClientRect(); return b.width && (b.right > r.right + 1 || b.left < r.left - 1) && !e.closest('.n'); }).length; };
          out.push(over()); await find('e'); out.push(over());""", width, height)
        assert got == [0, 0]

    async def test_the_same_on_the_prompter(self, tmp_path, monkeypatch):
        """With the controller alone: a folder is opened, the highlight stays on it, and one in it is chosen."""
        got = await self.glass(tmp_path, monkeypatch, """out.push(...its().slice(2)); const fold = document.getElementById('pt-fold-' + encodeURIComponent('p:b')); padFocus(fold); padActivate(); out.push(...its().slice(8, 12), at());
          document.getElementById('pt-pick-' + encodeURIComponent('saved|Bench 2.md')).click(); out.push(last());""")
        assert got == ["In Potato history", "Opening", "Outro", "Other scripts", "▸ Adverts | 2 scripts", "▸ Bikes | 2 scripts", "▸ Workshop | Films · 3 scripts", "▸ Unsorted | 2 scripts", "▸ Archive | 1 script",
                       "▾ Workshop | Films · 3 scripts", "  Bench 1", "  Bench 2", "  Bench 10", "pt-fold-p%3Ab",
                       '{"do":"part_script","id":"a","part":"p2","script":{"filename":"Bench 2.md","source":"saved","title":"Bench 2"}}']

    async def test_searched_on_the_prompter(self, tmp_path, monkeypatch):
        got = await self.glass(tmp_path, monkeypatch, """padFocus(document.getElementById('pj-find')); padActivate(); type('potato|'); await wait(400); out.push(...its(), at(), text('pj-find'));
          document.getElementById('pt-all').click(); out.push(its().length, at());""")
        assert got == ["Opening | Potato history", "Outro | Potato history", "In the words", "Road | Mind the potato on the road", "pj-find", "Search: potato", 11, "pj-find"]
