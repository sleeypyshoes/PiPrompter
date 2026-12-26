"""
A project's parts on the prompter's own screen, in a real browser with the controller's highlight (26 Dec 2026: Film this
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
        assert got == ["1. Intro | Opening · 2 recordings | Change script, Film more", "2. The field | No script yet | Add a script, Film this",
                       "3. Walk and talk | Freestyle · Mon 28 Dec | Film this", "pt-script-p2", "Potato history", "Opening"]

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
        assert got == ["main", "scripts", "pt-script-p2", "2. The field | Filming now · No script yet | Add a script, Film this",
                       "Filming The field, Potato history. No script for it yet", "main", "scripts", "main", "sb-start"]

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
        assert got == [False, "Opening,BikesUnsorted", '{"do":"part_script","id":"a","part":"p2","script":{"filename":"Opening.md","source":"saved","title":"Opening"}}',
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
        assert got == ["1. Intro | Opening · 2 recordings | Film more", "2. The field | Filming now · Add a script | Film this",
                       "3. Walk and talk | Freestyle · Mon 28 Dec | Film this", "Filming The field", '{"do":"part_finish"}', 0]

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

    async def test_film_this_in_studio_opens_the_scripts_there(self, tmp_path, monkeypatch):
        """Shown inside Studio, once for each press. A remote of its own is left where it is."""
        got = await self.look(tmp_path, monkeypatch, """lib.tab = 'recs'; arrive(film('p2')); out.push(lib.tab); window.IN_STUDIO = true; arrive(film('p2')); out.push(lib.tab); arrive(film('p2', 2)); out.push(lib.tab, phoneAt);""", 420, 860)
        assert got == ["recs", "recs", "scripts", "scripts"]

    @pytest.mark.parametrize("width, height", [(1440, 900), (1024, 600), (360, 740)])
    async def test_long_names_fit(self, tmp_path, monkeypatch, width, height):
        got = await self.look(tmp_path, monkeypatch, """const long = 'Everything about potatoes from the Andes to the chip shop and back again, twice over'; parts = [part('p1', long, { script: { ...op, title: long }, recordings: 12 }), part('p2', long)];
          if (PHONE.matches) phoneGo('scripts'); arrive(film('p2')); await wait(500); const box = e => e.getBoundingClientRect(), list = box(document.getElementById('lib-list')); out.push(rows().length);
          for (const e of document.querySelectorAll('#lib-list .pt .a, #lib-list .pt-foot .a')) { const b = box(e); if (!b.width || b.right > list.right + 1 || e.scrollWidth > e.clientWidth + 1) out.push(e.textContent); }
          for (const e of document.querySelectorAll('#lib-list .pt')) if (box(e.querySelector('.n')).right > box(e.querySelector('.a')).left + 1) out.push('words under the button');""", width, height)
        assert got == [2]
