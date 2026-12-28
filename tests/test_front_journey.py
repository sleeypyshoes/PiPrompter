"""
From the ready screen to reading, in a real browser with the controller's highlight (25 Dec 2026: choosing a
project left you where you were, and nothing said that the script came next).
"""

import pytest

from .test_remote_tabs import browser
from .test_text_fits import seen

START = """(async () => { const out = [], wait = ms => new Promise(r => setTimeout(r, ms)), at = () => padNav.el && (padNav.el.id || padNav.el.className);
  const showing = () => ['main', 'scripts', 'check', 'cams'].filter(p => !document.getElementById('sb-' + p).hidden).join();
  await wait(1200); standbyShow(true); padNav.scope = menuScope(); padFocus(document.getElementById('sb-start'));
  const sent = [], real = ws.send.bind(ws); ws.send = t => { sent.push(JSON.parse(t)); real(t); };
  """
END = " return JSON.stringify(out); })()"
SCRIPTS = """standby.samples = { samples: [], saved: [{ name: 'One', filename: 'One.md', source: 'saved', project: 'a' },
    { name: 'Two', filename: 'Two.md', source: 'saved', project: 'b' }, { name: 'Three', filename: 'Three.md', source: 'saved', project: 'b' }] };
  pjArrived({ projects: [{ id: 'a', name: 'Alone' }, { id: 'b', name: 'Both' }, { id: 'c', name: 'Bare' }], current: 'b' });
  """


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestFromTheTileToStart:
    async def look(self, tmp_path, monkeypatch, does):
        return await seen(tmp_path, monkeypatch, "/", 1920, 1080, START + does + END)

    async def test_one_press_chooses_a_script_and_start_is_next(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, SCRIPTS + """scriptViewMode = 'recordings'; document.getElementById('sb-script').click(); out.push(showing(), scriptViewMode);
          [...document.querySelectorAll('#sb-list .sb-script')].find(b => b.textContent.includes('Three')).click(); out.push(showing(), at(), sent.find(m => m.type === 'load_sample').filename);""")
        assert got == ["scripts", "folders", "main", "sb-start", "Three.md"]

    async def test_more_opens_it_out_and_does_not_choose_it(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, SCRIPTS + """standbyPick(); document.querySelector('#sb-list .sb-more').click();
          out.push(showing(), document.querySelectorAll('.sb-script-more').length, sent.some(m => m.type === 'load_sample'));""")
        assert got == ["scripts", 1, False]

    async def test_a_project_opens_its_scripts_or_its_only_one(self, tmp_path, monkeypatch):
        choose = """const choose = id => { pjOpen(); pjWait = { do: 'choose', was: pj.current, id }; pjDone({ do: 'choose', ok: true }); };
          standbyPick(); choose('c'); out.push(showing(), document.getElementById('sb-list').textContent.startsWith('No scripts in Bare yet'), at());
          choose('b'); out.push(showing(), document.querySelectorAll('#sb-list .sb-script').length, at().includes('sb-script'));
          choose('a'); out.push(showing(), at(), sent.find(m => m.type === 'load_sample').filename);
          standbyRecs(true); choose('b'); choose('a'); out.push(showing());"""
        got = await self.look(tmp_path, monkeypatch, SCRIPTS + choose)
        assert got == ["scripts", True, "sb-new", "scripts", 2, True, "main", "sb-start", "One.md", "scripts"]

    async def test_the_sound_page_is_inside_microphone_and_cameras(self, tmp_path, monkeypatch):
        got = await self.look(tmp_path, monkeypatch, """document.getElementById('sb-mode').click(); await wait(600); out.push(showing(), at());
          document.getElementById('sb-cp-sound').click(); out.push(showing()); padBack(); out.push(showing(), at()); padBack(); out.push(showing(), at());""")
        assert got == ["cams", "sb-cp-sound", "check", "cams", "sb-cp-sound", "main", "sb-mode"]

    async def test_with_the_keyboard_enter_goes_on_too(self, tmp_path, monkeypatch):
        """No controller: the same things are ready for Enter."""
        got = await self.look(tmp_path, monkeypatch, SCRIPTS + """padNav.el.classList.remove('pad-focus'); padNav.el = null;
          const on = () => document.activeElement.id || document.activeElement.className.replace('sb-btn ', ''); standbyPick(); out.push(on());
          pjOpen(); out.push(on()); pjClose(); document.querySelector('#sb-list .sb-script').click(); out.push(on());""")
        assert got == ["sb-script", "pj-to-b", "sb-start"]

    async def test_a_sound_only_freestyle_shows_the_microphone_and_no_cameras(self, tmp_path, monkeypatch):
        """The camera pane came up, and the screen said Multicam (28 Dec 2026). A filmed one after it has the cameras again."""
        got = await self.look(tmp_path, monkeypatch, """const shown = id => document.getElementById(id).getClientRects().length > 0, name = () => document.getElementById('cams-side-multicam').textContent;
          const asked = []; const real_ = window.fetch; window.fetch = (u, o) => { if (u === '/multicam') asked.push(u); return real_(u, o); };
          camsShow(true); await wait(500); out.push(shown('cams-sound'), name(), asked.length); freePickOpen(); document.getElementById('free-sound').click();
          out.push(sent.find(m => m.type === 'start_freestyle').sound); await wait(1500);
          out.push(free.on, free.sound, shown('cams-sound'), shown('cams-frame'), shown('cams-down'), shown('cams-mirror'), name(), document.getElementById('cams-sound-is').textContent,
            document.getElementById('cams-sound-say').textContent.length > 0, document.getElementById('cams-rec').textContent.includes('Stop'), asked.length);
          camsShow(false); Object.assign(free, { on: false }); standby.mode = 'video'; camsShow(true, false); await wait(500); out.push(shown('cams-sound'), name(), asked.length);
          camsShow(false); standby.mode = 'audio'; menuForMode(); camsShow(true); await wait(300); out.push(shown('cams-sound'), document.getElementById('sb-side-multicam').textContent, asked.length);""")
        assert got == [False, "Multicam", 1, True, True, True, True, False, False, False, "Freestyle", "Recording sound only", True, True, 1,
                       False, "Multicam", 2, True, "Freestyle", 2]

    async def test_with_the_cameras_off_the_sound_page_is_there_at_once(self, tmp_path, monkeypatch):
        """The page was all but empty, with the sound a press further on (25 Dec 2026)."""
        got = await self.look(tmp_path, monkeypatch, """Object.defineProperty(window, 'MODE', { get: () => standby.mode }); const sound = () => soundShown() && document.getElementById('sb-sound').parentElement.id;
          const press = async id => { document.getElementById(id).click(); await wait(900); };
          await press('sb-mode'); out.push(sound(), padShown(document.getElementById('sb-cp-sound')));
          await press('sb-cp-audio'); out.push(standby.mode, showing(), sound(), padShown(document.getElementById('sb-cp-sound')));
          padBack(); out.push(showing(), sound(), at()); await press('sb-mode'); out.push(sound());
          document.getElementById('sb-sc-out-change').click(); padBack(); out.push(showing()); padBack(); out.push(showing());
          standbyCheck(true); out.push(showing()); await wait(600);
          await press('sb-cp-video'); out.push(standby.mode, showing(), sound()); await press('sb-cp-sound'); out.push(showing(), sound());
          padBack(); out.push(showing(), sound());""")
        assert got == [False, True, "audio", "cams", "sb-cp-sound-here", False, "main", False, "sb-mode", "sb-cp-sound-here", "cams", "main",
                       "cams", "video", "cams", False, "check", "sb-check", "cams", False]

    @pytest.mark.parametrize("width, height", [(1920, 1080), (1280, 800), (1024, 600), (1920, 940), (1400, 600)])
    async def test_the_bottom_row_fits_with_everything_on_it(self, tmp_path, monkeypatch, width, height):
        """How the script moves is beside Start and Settings, and the tiles are in the middle (25 Dec 2026)."""
        got = await seen(tmp_path, monkeypatch, "/", width, height, START + """const box = id => document.getElementById(id).getBoundingClientRect();
          const hit = (a, b) => { const A = box(a), B = box(b); return A.width && B.width && A.left < B.right - 1 && B.left < A.right - 1 && A.top < B.bottom - 1 && B.top < A.bottom - 1; };
          for (const redo of [0, 2]) for (const review of [false, true]) for (const steady of [false, true]) {
            retakes.of = redo; renderStandby(); document.getElementById('sb-review-btn').hidden = !review; document.getElementById('sb-speed').hidden = !steady;
            for (const id of ['sb-qr', 'sb-pin']) document.getElementById(id).hidden = false;
            const say = [redo, review, steady, ''].join(' '), all = ['sb-start', 'sb-redos', 'sb-review-btn', 'sb-settings-btn', 'sb-mover', 'sb-qr', 'sb-pin', 'sb-mode', 'sb-sub', 'sb-show-me'];
            all.forEach((a, i) => { const r = box(a); if (r.right > innerWidth * (a === 'sb-show-me' ? 0.985 : 0.945) || r.bottom > innerHeight) out.push(say + a + ' out'); all.slice(i + 1).forEach(b => { if (hit(a, b)) out.push(say + a + ' over ' + b); }); });
            const at = (box('sb-mode').top + box('sb-mode').bottom) / 2 / innerHeight; if (!redo && Math.abs(at - 0.5) > 0.04) out.push(say + 'tiles at ' + at);
            const words = document.querySelector('#sb-join span'); if (words.scrollWidth > words.parentElement.clientWidth) out.push(say + 'words by the code cut');
            if (!redo && box('sb-mover').top < box('sb-start').top - innerHeight * 0.05) out.push(say + 'not beside Start');
          }""" + END)
        assert got == []

    ACCESS = """const own = window.fetch, asked = [], json = d => Promise.resolve(new Response(JSON.stringify(d)));
          window.fetch = (u, o) => { if (u === '/remote-address') return json({ url: 'http://192.168.1.5:8000/remote', door: 'http://192.168.1.5:8070/' }); if (u !== '/camera-access') return own(u, o);
            if (o && o.method === 'POST') { asked.push(JSON.parse(o.body)); access = { turn: 'x', on: false, others: true }; } return json(access); };
          const pin = document.getElementById('sb-pin'), box = () => document.querySelector('.addd'), words = () => box() ? box().innerText.replace(/\\s+/g, ' ') : ''; document.getElementById('sb-qr').hidden = false;
          """

    async def test_the_controller_gets_to_the_pin_and_shows_it(self, tmp_path, monkeypatch):
        """The PIN couldn't be found without going into Multicam's settings (25 Dec 2026), and had to be easier to see (27 Dec): right from
        Start, one press, and it fills the screen. It makes way for a device that asks to come in, and for a read."""
        got = await self.look(tmp_path, monkeypatch, "let access = { turn: 'x', on: true, pin: '481207' };" + self.ACCESS + """
          await pinButton(); out.push(pin.textContent, !!box()); for (let i = 0; i < 6 && at() !== 'sb-pin'; i++) padMove(menuScope(), 'right');
          out.push(at()); padActivate(); await wait(400); const big = box().querySelector('output'), r = big.getBoundingClientRect();
          out.push(big.textContent, r.height > innerHeight * 0.18 && r.right <= innerWidth, /192.168.1.5:8070/.test(words()));
          box().querySelector('[data-add=close]').click(); await wait(100); out.push(!!box());
          access.pin = '48120736'; await pinButton(true); await wait(400); const wide = box().querySelector('output').getBoundingClientRect(); out.push(wide.right <= innerWidth && wide.left > 0);
          document.getElementById('cam-ask').hidden = false; await wait(500); out.push(!!box()); document.getElementById('cam-ask').hidden = true;
          access = { turn: 'x', on: false }; await pinButton(true); await wait(400); out.push(/No PIN needed/.test(words()));""")
        assert got == ["Add a device", False, "sb-pin", "481207", True, True, False, True, False, True]

    async def test_a_computer_on_its_own_offers_to_let_phones_connect(self, tmp_path, monkeypatch):
        """A new Windows or Mac copy answers itself alone: no code to scan until phones are let in, then the code is back."""
        got = await self.look(tmp_path, monkeypatch, "let access = { turn: 'x', on: false, others: false };" + self.ACCESS + """
          const code = document.querySelector('#sb-remote .sb-code'), address = document.getElementById('sb-address'), there = el => el.style.display !== 'none';
          await pinButton(); out.push(pin.textContent, pin.hidden, there(code), there(address), pin.scrollWidth <= pin.clientWidth);
          await pinButton(true); await wait(400); out.push(JSON.stringify(asked)); box().querySelector('[data-add=can]').click(); await wait(500);
          out.push(JSON.stringify(asked), /No PIN needed/.test(words()), there(code), there(address));""")
        assert got == ["Add a device", False, False, False, True, "[]", '[{"do":"others","on":true}]', True, True, True]
