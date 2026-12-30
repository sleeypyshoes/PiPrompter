"""
Studio on the prompter's own screen (static/glass.js): Home, the projects and their parts, prompter mode, what comes after
a recording, and the flip. In a real browser, with a pretend controller (29 Dec 2026: Home there led to Studio's page, which
has no controller and no mirroring, and nothing led back).
"""

import pytest

from autocue import signin

from .test_remote_tabs import browser
from .test_text_fits import seen

START = """(async () => { const out = [], wait = ms => new Promise(r => setTimeout(r, ms));
  await wait(1200); sessionStorage.clear(); localStorage.clear();
  const held = new Set(); let ts = performance.now() + 1e6;
  // Each turn of the controller's loop is made here
  window.requestAnimationFrame = () => 0;
  navigator.getGamepads = () => [{ index: 0, mapping: 'standard', axes: [0, 0, 0, 0], buttons: Array.from({ length: 17 }, (_, i) => ({ pressed: held.has(i), value: held.has(i) ? 1 : 0 })) }];
  const turn = (by = 17) => { ts += by; pollGamepads(ts); };
  const press = async (...keys) => { for (const i of keys) { held.add(i); turn(); held.delete(i); turn(); await wait(0); } };
  const hold = async i => { held.add(i); turn(); turn(400); turn(400); held.delete(i); turn(); await wait(80); };
  const A = 0, B = 1, MENU = 9, UP = 12, DOWN = 13, LEFT = 14, RIGHT = 15;
  const at = () => padNav.el && padNav.el.id, page = () => glass.showing() ? glass.page() : 'not shown', text = id => document.getElementById(id).textContent;
  const asked = [], real = sendWs; sendWs = m => { asked.push(m); }; const last = () => { const { type, ...m } = asked[asked.length - 1] || {}; return JSON.stringify(m); };
  const part = (id, name, more) => ({ id, name, kind: 'camera', day: '', recordings: 0, script: null, ...more }), op = { filename: 'Opening.md', source: 'saved', title: 'Opening' };
  let parts = [part('p1', 'Intro', { script: op, recordings: 2 }), part('p2', 'The field', { script: { ...op, filename: 'Field.md' } }), part('p3', 'Walk and talk')], filming = null;
  const arrive = current => pjArrived({ projects: [{ id: 'a', name: 'Potato history', group: '', studio: 's1', parts }, { id: 'b', name: 'Done one', group: '', studio: 's2', parts: [part('q1', 'All', { recordings: 1 })] },
    { id: 'z', name: 'Put away', group: '', archived: true, studio: 's3', parts: [part('z1', 'Old')] }], current: current || 'a', filming });
  const film = (p, from) => { filming = { project: 's1', part: p, from: from || 1, until: Date.now() + 1e6, in: 'a' }; arrive(); };
  const up = file => { scriptHtml = '<p>' + Array.from({ length: 9 }, (_, i) => `<span class="word" data-word-index="${i}">word</span>`).join(' ') + '</p>'; totalWords = 9; standbySee({ loadedScript: { filename: file, source: 'saved' } }); };
  const heard = sound => standbySee({ type: 'recorder_state', mode: 'video', backend: 'multicam', engine: { up: true }, cameras: [{ name: 'A' }, { name: 'B' }], sound });
  Object.assign(standby, { mode: 'video', backend: 'multicam', engineUp: true, cameras: [{ name: 'A' }, { name: 'B' }] }); arrive(); await wait(30);
  """
END = " return JSON.stringify(out); })()"


async def look(tmp_path, monkeypatch, does, width=1920, height=1080):
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "GORILLAGEAR_OWN_CAMERA"):
        monkeypatch.delenv(name, raising=False)
    return await seen(tmp_path, monkeypatch, "/", width, height, START + does + END)


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestStudioOnTheGlass:
    """Every page of it, reached and left with the controller."""

    async def test_home_says_what_is_next(self, tmp_path, monkeypatch):
        """The first part not recorded, of the project in use. What is put away isn't in it."""
        got = await look(tmp_path, monkeypatch, """out.push(page(), at(), text('gl-next'), text('gl-kit'), !!document.getElementById('studio-home').getClientRects().length);
          await press(DOWN); out.push(at()); await press(RIGHT, RIGHT); out.push(at()); await press(UP); out.push(at()); await press(B); out.push(page());""")
        assert got == ["home", "gl-next", "Next to record, in Potato historyThe fieldOpen", "Mic and camerasSound and 2 cameras", False,
                       "gl-projects", "gl-last", "gl-next", "home"]

    async def test_the_guide_can_be_opened_again(self, tmp_path, monkeypatch):
        """Show me how is on Home, for whoever is new to it, and the highlight is back on it once the guide is shut."""
        got = await look(tmp_path, monkeypatch, """const posts = [], f = fetch; fetch = (u, o) => { if (o && o.method === 'POST' && u === '/practice') posts.push(o.body); return f(u, o); };
          await press(UP); out.push(at()); await press(LEFT); out.push(at()); await press(A); await wait(150); out.push(posts[0]);
          showMe.arrived({ screen: 'welcome', step: -1 }); showMe.arrived({ screen: '' }); await wait(20); out.push(page(), at());""")
        assert got == ["gl-settings", "gl-how", '{"do":"show"}', "home", "gl-how"]

    async def test_projects_then_parts_and_back_where_you_were(self, tmp_path, monkeypatch):
        """Each project says how far it is. Back goes to the one just left."""
        got = await look(tmp_path, monkeypatch, """await press(DOWN, A); const rows = () => [...document.querySelectorAll('#gl-list .gl-row')].map(r => r.innerText.replace(/\\n+/g, ' | '));
          out.push(page(), at(), rows()); await press(A); out.push(page(), at(), rows()); await press(B); out.push(page(), at()); await press(DOWN, A); out.push(last(), text('gl-list').includes('Again'));
          await press(B); out.push(at()); await press(B); out.push(page(), at());""")
        assert got == ["projects", "gl-p-a", ["Potato history | 1 of 3 recorded", "Done one | All recorded", "Scripts | Every script, and new projects"],
                       "project", "gl-x-p2", ["1. Intro | Recorded | Again", "2. The field | Script ready | Record", "3. Walk and talk | No script | Record", "Change scripts, or add a part"],
                       "projects", "gl-p-a", '{"do":"choose","id":"b"}', True, "gl-p-b", "home", "gl-projects"]

    async def test_record_opens_prompter_mode_and_start_records(self, tmp_path, monkeypatch):
        """Not before the part's own script is up: the one before it is still there until then. A starts, B goes back."""
        got = await look(tmp_path, monkeypatch, """up('Opening.md'); await press(A); out.push(page(), last(), document.getElementById('gl-start').disabled);
          film('p2'); pjDone({ do: 'part_film', ok: true }); out.push(prompterActive()); up('Field.md'); await wait(20); out.push(prompterActive(), previewing, currentWordIndex, text('gl-up'), text('pad-hints').startsWith('A Start'));
          await press(B); out.push(prompterActive(), page(), at()); await press(A); pjDone({ do: 'part_film', ok: true }); out.push(previewing);
          await press(A); out.push(previewing, asked[asked.length - 1].type);""")
        assert got == ["ready", '{"do":"part_film","id":"a","part":"p2"}', True, False, True, True, 0, "StartBack to the projectThe fieldSound and 2 cameras", True,
                       False, "project", "gl-x-p2", True, False, "start_prompting"]

    async def test_after_it_the_next_part_or_again(self, tmp_path, monkeypatch):
        """The tick is claimed only once Studio has it."""
        got = await look(tmp_path, monkeypatch, """const run = on => standbySee({ type: 'prompting_state', prompting: on });
          await press(A); film('p2'); pjDone({ do: 'part_film', ok: true }); up('Field.md'); await wait(20); await press(A); run(true); heard(true); heard(false); leavePrompterView(); run(false); await wait(20);
          out.push(page(), at(), text('sb-glass')); parts[1].recordings = 1; arrive(); out.push(text('sb-glass').includes('Take 1 is saved: sound and 2 cameras.It has its tick in Potato history.'), at());
          await press(RIGHT); out.push(at()); await press(LEFT, A); out.push(page(), at());""")
        assert got == ["stopped", "gl-go", "The field is recordedTake 1: sound and 2 cameras.It gets its tick in Potato history once Studio has it.Next partRecord it againListen back",
                       True, "gl-go", "gl-again", "project", "gl-x-p3"]

    async def test_a_part_with_no_script_is_talked(self, tmp_path, monkeypatch):
        """Start, then Stop, and B does nothing while it records."""
        got = await look(tmp_path, monkeypatch, """await press(DOWN, A, A, DOWN, A); film('p3'); pjDone({ do: 'part_film', ok: true }); out.push(page(), at(), text('sb-glass').includes('Press Start and talk'));
          await press(A); out.push(last()); freeRender({ on: true, started: Date.now() / 1000 - 7 }); heard(true); out.push(page(), at(), text('gl-time')); await press(B); out.push(page()); await press(A); out.push(asked[asked.length - 1].type);
          freeRender({ on: false, phase: 'transcribing' }); out.push(page(), text('sb-glass').startsWith('Walk and talk is recorded'));""")
        assert got == ["ready", "gl-start", True, '{"mode":"new","target":""}', "reading", "gl-stop", "0:07", "reading", "stop_freestyle", "stopped", True]

    async def test_nothing_recorded_is_not_called_recorded(self, tmp_path, monkeypatch):
        """No microphone and no camera ever ran: it says so, and offers another go. A camera on its own counts."""
        got = await look(tmp_path, monkeypatch, """const run = on => standbySee({ type: 'prompting_state', prompting: on });
          await press(A); film('p2'); pjDone({ do: 'part_film', ok: true }); up('Field.md'); await wait(20); await press(A); run(true); heard(false); leavePrompterView(); run(false); await wait(20);
          out.push(page(), at(), text('sb-glass')); await press(RIGHT, A); out.push(page()); await press(B); out.push(page(), at());
          await press(A); pjDone({ do: 'part_film', ok: true }); await press(A); run(true); standbySee({ type: 'recorder_state', mode: 'video', cameras: [{ name: 'A', recording: true }], sound: false }); leavePrompterView(); run(false); await wait(20);
          out.push(text('sb-glass').startsWith('The field is recorded'));""")
        assert got == ["stopped", "gl-again", "Nothing was recordedNo microphone or camera was recording.Check they are plugged in and switched on, then try again.Try againMic and camerasBack to the project",
                       "kit", "stopped", "gl-again", True]

    async def test_talking_stays_on_its_own_page(self, tmp_path, monkeypatch):
        """The prompter's news of a freestyle opens the camera view on a computer, and not over this page."""
        got = await look(tmp_path, monkeypatch, """await press(DOWN, A, A, DOWN, A); film('p3'); pjDone({ do: 'part_film', ok: true }); await press(A);
          handleMessage({ type: 'prompting_state', prompting: true, paused: false, freestyle: true, sound: true }); freeRender({ on: true }); await wait(20); out.push(cams.open, page(), at());""")
        assert got == [False, "reading", "gl-stop"]

    async def test_record_pressed_on_a_phone_comes_here(self, tmp_path, monkeypatch):
        """Once for each press, and a press from before this screen started is let be."""
        got = await look(tmp_path, monkeypatch, """film('p3'); out.push(page(), at()); await press(B); film('p3'); out.push(page()); film('p3', 2); out.push(page());""")
        assert got == ["ready", "gl-start", "project", "ready"]

    async def test_without_studio_it_can_still_be_read(self, tmp_path, monkeypatch):
        """Only the tick needs Studio. Anything else it says no to leads back to the parts."""
        got = await look(tmp_path, monkeypatch, """await press(A); pjDone({ do: 'part_film', ok: false, why: "GORILLAGEAR Studio isn't open. It keeps the projects and their parts" }); out.push(asked[asked.length - 1].filename);
          up('Field.md'); await wait(20); out.push(previewing); await press(B, A); pjDone({ do: 'part_film', ok: false, why: 'Somebody is reading. Stop first' }); out.push(page(), at());""")
        assert got == ["Field.md", True, "project", "gl-x-p2"]

    async def test_a_script_that_does_not_come_up_is_said(self, tmp_path, monkeypatch):
        """Rather than another one shown in its place."""
        got = await look(tmp_path, monkeypatch, """up('Opening.md'); await press(A); pjDone({ do: 'part_film', ok: true }); const now = Date.now; Date.now = () => now() + 6000; glass.draw(); out.push(prompterActive(), text('sb-glass').includes("couldn't be put up"), at());""")
        assert got == [False, True, "gl-start"]

    async def test_one_flip_for_the_menus_and_the_script(self, tmp_path, monkeypatch):
        """Holding the menu button flips it on any page, a read too. Up on the controller stays up in the glass."""
        got = await look(tmp_path, monkeypatch, """const is = () => [document.body.classList.contains('menus-mirror-v'), document.getElementById('prompter-container').classList.contains('mirror-v')].join();
          settings = { ...getSettings(), mirrorVertical: true, mirrorHorizontal: false, mirrorMenus: false }; applySettings(settings); out.push(is()); await press(DOWN); out.push(at()); await press(UP); out.push(at());
          await hold(MENU); out.push(is(), page()); await hold(MENU); out.push(is()); standbyShow(false); await wait(550); out.push(text('gl-hint').includes('BBack')); await hold(MENU); out.push(is()); await press(B); out.push(page());
          up('Field.md'); isPaused = false; previewing = true; activatePrompterMode(0); await hold(MENU); out.push(is(), previewing); await press(MENU); out.push(previewing);""")
        assert got == ["true,true", "gl-projects", "gl-next", "false,false", "home", "true,true", True, "false,false", "home", "true,true", True, False]

    async def test_microphone_and_cameras(self, tmp_path, monkeypatch):
        """The sound page and the cameras' page open from here, and B comes back here."""
        got = await look(tmp_path, monkeypatch, """await press(DOWN, RIGHT, A); out.push(page(), at()); await press(DOWN, DOWN, DOWN); out.push(at()); const was = document.body.classList.contains('menus-mirror-v'); await press(A); out.push(document.body.classList.contains('menus-mirror-v') !== was, at());
          await press(UP, A); out.push(document.getElementById('sb-cams').hidden, page()); await press(B); out.push(page(), at()); await press(B); out.push(page(), at());""")
        assert got == ["kit", "gl-mode", "gl-flip", True, "gl-flip", False, "not shown", "kit", "gl-cams", "home", "gl-kit"]

    async def test_every_other_page_is_left_with_b(self, tmp_path, monkeypatch):
        """The scripts, the last recording and Settings: nowhere is a dead end."""
        got = await look(tmp_path, monkeypatch, """await press(DOWN, RIGHT, RIGHT, A); out.push(document.getElementById('sb-footage').hidden); await press(B); out.push(page(), at());
          await press(UP, UP, A); out.push(document.getElementById('editor-container').classList.contains('standby')); await press(B); out.push(page(), at());
          await press(DOWN); glass.home(); await press(DOWN, A, DOWN, DOWN, A); out.push(document.getElementById('sb-scripts').hidden); for (let i = 0; i < 4 && page() === 'not shown'; i++) await press(B); out.push(page(), at());""")
        assert got == [False, "home", "gl-last", False, "home", "gl-settings", False, "projects", "gl-scripts"]

    @pytest.mark.parametrize("width, height", [(1920, 1080), (1280, 720), (1280, 800), (1024, 600), (800, 480)])
    async def test_every_page_fits(self, tmp_path, monkeypatch, width, height):
        """Long names are cut short in their own place, nothing passes the edge, and nothing lies over the buttons' names."""
        got = await look(tmp_path, monkeypatch, """const long = 'The very long story of the potato and the mountain it came down from';
          parts = Array.from({ length: 12 }, (_, i) => part('p' + (i + 1), long + i, { script: op, recordings: i ? 0 : 1 })); arrive(); pj.projects[0].name = long; retakes.of = 12; review = { lines: [{ state: 'said' }] };
          battVlock = { available: true, percent: 88, minutes_left: 134, watts: 12, level: '' }; battUps = { available: true, battery: 93, plugged: true }; netNow = { available: true, connected: true, bars: 3, band: 5, signal: 70 }; battRender();
          const check = name => { const hint = document.getElementById('gl-hint').getBoundingClientRect(), list = document.getElementById('gl-list'), batt = document.getElementById('batt-float').getBoundingClientRect();
            if (batt.left < hint.right && batt.top < hint.bottom && batt.bottom > hint.top) out.push(name + ': battery over the hints');
            document.querySelectorAll('#sb-glass button, #sb-glass h1, #sb-glass p, #sb-glass .m').forEach(el => { if (list && list.contains(el)) return; const r = el.getBoundingClientRect(); if (r.right > innerWidth + 1 || r.left < 0 || r.bottom > hint.top + 1) out.push(name + ': ' + (el.id || el.className || el.tagName) + ' out'); }); };
          glass.home(); check('home'); await press(DOWN, A); check('projects'); await press(A); check('project'); for (let i = 0; i < 12; i++) await press(DOWN);
          const l = document.getElementById('gl-list').getBoundingClientRect(), f = padNav.el.getBoundingClientRect(); if (padNav.el.id !== 'gl-more' || f.bottom > l.bottom + 1) out.push('the last row is not reached');
          glass.home(); await press(DOWN, RIGHT, A); check('kit'); freeRender({ on: true, name: long }); check('reading'); freeRender({ on: false }); check('stopped');
          await press(B); film('p2'); check('ready');""", width, height)
        assert got == []


class TestTheFlipStaysOnTheGlass:
    """29 Dec 2026: the prompter's page on an iPad came up upside down, because the glass was flipped."""

    FLIPPED = """(async () => { await new Promise(r => setTimeout(r, 1200));
      applySettings({ ...settings, mirrorVertical: true, mirrorHorizontal: true, mirrorMenus: true });
      const script = document.getElementById('prompter-container').classList;
      return JSON.stringify(['page ' + document.body.classList.contains('menus-mirror-v') + ' ' + document.body.classList.contains('menus-mirror-h'),
        'script ' + script.contains('mirror-v') + ' ' + script.contains('mirror-h'),
        'saved ' + getSettings().mirrorVertical + ' ' + getSettings().mirrorHorizontal + ' ' + getSettings().mirrorMenus]); })()"""

    @pytest.mark.skipif(not browser(), reason="no browser here")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("host, turned", [("127.0.0.1", "true"), ("10.43.0.1", "false")])
    async def test_only_the_own_screen_is_turned(self, tmp_path, monkeypatch, host, turned):
        """Another device is the right way up, and still sends the glass's flip back as it was when it saves a setting."""
        monkeypatch.setattr(signin.SignIns, "needed", lambda self: False)          # a home where nobody has to be let in
        got = await seen(tmp_path, monkeypatch, "/", 1180, 820, self.FLIPPED, "--no-proxy-server",
                         "--host-resolver-rules=MAP 10.43.0.1 127.0.0.1", host=host)
        assert got == [f"page {turned} {turned}", f"script {turned} {turned}", "saved true true true"]


class TestTheCameraViewIsTurnedWhole:
    """30 Dec 2026: with the glass flipped, the bar over Multicam's pictures stayed as it was: at the bottom of the glass, upside down."""

    TURNED = """(async () => { await new Promise(r => setTimeout(r, 1200)); const view = document.getElementById('cams-view'); view.hidden = document.getElementById('cams-frame').hidden = false; const out = [];
      const way = id => { let x = 1, y = 1; for (let e = document.getElementById(id); e; e = e.parentElement) { const t = new DOMMatrix(getComputedStyle(e).transform); x *= Math.sign(t.a); y *= Math.sign(t.d); } return x + ' ' + y; };
      for (const [h, v, mirror] of [[false, false, 'text'], [false, true, 'text'], [true, false, 'text'], [true, true, 'text'], [false, true, 'off']]) {
        localStorage.setItem('autocue.camsMirror', mirror); applySettings({ ...settings, mirrorHorizontal: h, mirrorVertical: v, mirrorMenus: true });
        out.push(['cams-bar', 'cams-foot', 'cams-captions', 'cams-frame'].map(way).join(', ')); }
      localStorage.removeItem('autocue.camsMirror'); return JSON.stringify(out); })()"""

    @pytest.mark.skipif(not browser(), reason="no browser here")
    @pytest.mark.asyncio
    async def test_the_bar_goes_with_the_pictures(self, tmp_path, monkeypatch):
        """Bar, strip, captions and pictures are turned one way, at once when the flip changes. Only the pictures can be left out."""
        got = await seen(tmp_path, monkeypatch, "/", 1920, 1080, self.TURNED)
        assert got == [", ".join([way] * 4) for way in ("1 1", "1 -1", "-1 1", "-1 -1")] + ["1 -1, 1 -1, 1 -1, 1 1"]


class TestWhichScreenItIsFor:
    """The page itself says whether it is on the prompter's own screen."""

    @pytest.mark.parametrize("only, remote, host, glass", [(True, "127.0.0.1", "localhost", True), (False, "127.0.0.1", "localhost", False),
                                                          (True, "192.168.1.20", "192.168.1.5", False), (True, "127.0.0.1", "192.168.1.5", False)])
    def test_only_a_prompters_own(self, tmp_path, monkeypatch, only, remote, host, glass):
        """A phone, a tablet and a computer with a desktop keep the ready screen they have, whichever asked first."""
        from types import SimpleNamespace

        from autocue import server as srv
        from autocue import suite
        monkeypatch.setattr(suite, "only_screen", lambda: only)
        server = srv.WebServer(takes_dir=str(tmp_path), media_dir=str(tmp_path))
        ask = SimpleNamespace(remote=remote, url=SimpleNamespace(host=host), headers={}, cookies={})
        server._page(None, "index.html")
        page = server._page(ask, "index.html")
        assert (b"<html data-glass " in page.body) is glass
        assert b"data-glass " not in server._page(None, "index.html").body.split(b"<head>")[0]
