"""
How the pages move (static/motion.js): quick, for show only, and not at all where the device asks for that. In a real
browser: a button acts at once whatever is moving, and without the file everything works the same.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from aiohttp import web

import autocue
import autocue.server as srv

from .test_remote_tabs import browser
from .test_text_fits import seen

STATIC = Path(autocue.__file__).parent / "static"
MOTION = (STATIC / "motion.js").read_text(encoding="utf-8")
PAGES = {name: (STATIC / name).read_text(encoding="utf-8") for name in ("index.html", "remote.html")}
STILL = "--force-prefers-reduced-motion"

START = """
  const wait = ms => new Promise(r => setTimeout(r, ms)), out = {}, el = id => document.getElementById(id);
  const until = async f => { for (let i = 0; i < 100 && !f(); i++) await wait(50); };
  await until(() => typeof ws !== 'undefined' && ws && ws.readyState === 1); await wait(700);
  const moving = () => document.getAnimations().filter(a => a.playState === 'running' && a.effect.getComputedTiming().duration > 0 && a.effect.target.id !== 'script-display');
"""

REMOTE = "(async () => {" + START + """
  const steady = async on => { send({ type: 'mover', how: on ? 'steady' : 'voice' }); await until(() => mover.steady === on); };
  const thumb = () => { const b = el('mover-how'), on = b.querySelector('.on'); if (!b.dataset.moSlide) return null;
    return Math.abs(parseFloat(b.style.getPropertyValue('--mo-x')) - on.offsetLeft) < 1 && Math.abs(parseFloat(b.style.getPropertyValue('--mo-w')) - on.offsetWidth) < 1; };
  await steady(false); await wait(400);
  out.motion = !!window.Motion; out.thumb = [thumb()];
  const moved = [];
  const see = name => { for (const a of moving()) moved.push([name, a.effect.getComputedTiming().duration, a.effect.getComputedTiming().iterations]); };
  // The choice
  await steady(true); await new Promise(requestAnimationFrame); see('thumb'); out.thumb.push(thumb());
  out.filled = getComputedStyle(el('mover-steady')).backgroundColor; await steady(false); await wait(350);
  // A sheet that is on its way out is shut, and what is under it can be pressed
  phoneSheet(true); await new Promise(requestAnimationFrame); see('sheet'); out.open = !el('ph-sheet').hidden; await wait(350);
  phoneSheet(false); await new Promise(requestAnimationFrame);
  const r = el('start-btn').getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  out.under = el('start-btn').contains(hit);
  // A press is sent in the same moment, with all that still moving
  const real = ws.send.bind(ws), sent = []; ws.send = m => { sent.push(JSON.parse(m).type); real(m); };
  hit.click(); out.sent = [...sent];
  await until(() => state.prompting); out.stop = el('start-btn').textContent.trim() + ' ' + el('start-btn').classList.contains('stop'); see('stop');
  sent.length = 0; el('pause-btn').click(); out.paused = [...sent]; await until(() => state.paused); out.resume = el('pause-btn').textContent.includes('Resume'); see('pause');
  el('pause-btn').click(); await until(() => !state.paused); await wait(300);
  // The highlight is on the word from the first moment
  highlight(1, true); await wait(300); highlight(2); see('word');
  out.word = wordEls[2].classList.contains('current') && !wordEls[1].classList.contains('current');
  sent.length = 0; el('start-btn').click(); out.stopped = [...sent]; await until(() => !state.prompting); await wait(300);
  // A section of the settings, and a tab
  phoneGo('settings'); see('tab'); el('set-nav').children[5].click(); const h = [...document.querySelectorAll('.sec-head')].find(x => x.checkVisibility()); h.click(); await new Promise(requestAnimationFrame); see('fold');
  await wait(400); out.fold = h.nextElementSibling.offsetHeight === h.nextElementSibling.scrollHeight && h.nextElementSibling.offsetHeight > 40;
  h.click(); await wait(400); out.shut = getComputedStyle(h.nextElementSibling).display;
  await wait(200); out.left = moving().length; out.moved = moved;
  return JSON.stringify(out);
})()"""

GLASS = "(async () => {" + START + """
  const moved = [], see = name => { for (const a of moving()) moved.push([name, a.effect.getComputedTiming().duration, a.effect.getComputedTiming().iterations]); };
  standbyScripts(true); await new Promise(requestAnimationFrame); see('library'); out.library = !el('sb-scripts').hidden; standbyScripts(false);
  standbyShow(false); await new Promise(requestAnimationFrame); see('settings'); standbyShow(true); await wait(400);
  el('osk').hidden = false; await wait(400); el('osk').hidden = true; await new Promise(requestAnimationFrame); see('pop');
  out.gone = padShown(el('osk')); await wait(400); out.display = getComputedStyle(el('osk')).display;
  const real = ws.send.bind(ws), sent = []; ws.send = m => { sent.push(JSON.parse(m).type); real(m); };
  ws.send(JSON.stringify({ type: 'start_prompting' })); await until(() => prompterActive()); await wait(500);
  toggleSettingsOverlay(); await new Promise(requestAnimationFrame); see('menu'); out.menu = el('settings-panel').classList.contains('overlay'); toggleSettingsOverlay();
  out.moved = moved;
  return JSON.stringify(out);
})()"""


def css():
    return MOTION[MOTION.index("const css = `"):MOTION.index("}`;")]


class TestTheFile:
    def test_both_pages_load_it_and_neither_needs_it(self):
        for page in PAGES.values():
            assert page.count('<script src="/motion.js"></script>') == 1
            for at in re.finditer(r"Motion\.\w+", page):
                assert "window.Motion &&" in page[max(0, at.start() - 60):at.start()] or "if (window.Motion" in page[max(0, at.start() - 60):at.start()]

    def test_the_glass_can_be_turned_round(self):
        """The menus are mirrored with `transform`, so nothing here may set it."""
        assert "transform:" not in css().replace("transform-origin:", "")

    def test_nothing_goes_on_for_ever_or_costs_the_pi_a_blur(self):
        for word in ("infinite", "blur(", "box-shadow", "will-change", "transitionend", "animationend"):
            assert word not in MOTION.replace("animation-iteration-count", ""), word

    def test_a_held_button_is_as_big_to_the_finger_as_it_was(self):
        assert "inset: -4%" in css()

    def test_the_scripts_scrolling_is_not_in_it(self):
        assert "script-display" not in MOTION and "scrollTop" not in MOTION and "scrollTo" not in MOTION


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestInABrowser:
    def acts(self, out):
        assert out["open"] and out["under"] and out["sent"] == ["start_prompting"] and out["paused"] == ["pause"] and out["stopped"] == ["stop_prompting"]
        assert out["stop"].startswith("■Stop") and out["stop"].endswith("true") and out["resume"] and out["word"] and out["fold"] and out["shut"] == "none"

    async def test_the_remote_moves_and_acts_at_once(self, tmp_path, monkeypatch):
        out = await seen(tmp_path, monkeypatch, "/remote", 390, 844, REMOTE)
        self.acts(out)
        assert out["thumb"] == [True, True]
        assert {m[0] for m in out["moved"]} >= {"thumb", "sheet", "stop", "pause", "word", "tab", "fold"}
        assert all(m[1] <= 300 and m[2] == 1 for m in out["moved"]), out["moved"]
        assert out["left"] == 0

    async def test_with_reduced_motion_nothing_moves_and_all_of_it_works(self, tmp_path, monkeypatch):
        out = await seen(tmp_path, monkeypatch, "/remote", 390, 844, REMOTE, STILL)
        self.acts(out)
        assert out["moved"] == [] and out["thumb"] == [None, None]
        assert out["filled"] != "rgba(0, 0, 0, 0)"          # the choice is shown by the button itself

    async def test_without_the_file_all_of_it_works(self, tmp_path, monkeypatch):
        real = srv.WebServer._handle_scroll_script

        async def gone(self, request):
            if request.path == "/motion.js":
                raise web.HTTPNotFound()
            return await real(self, request)
        monkeypatch.setattr(srv.WebServer, "_handle_scroll_script", gone)
        out = await seen(tmp_path, monkeypatch, "/remote", 390, 844, REMOTE)
        self.acts(out)
        assert not out["motion"] and out["filled"] != "rgba(0, 0, 0, 0)"

    @pytest.mark.parametrize("flags", [(), (STILL,)], ids=["moving", "still"])
    async def test_the_prompters_screen(self, tmp_path, monkeypatch, flags):
        out = await seen(tmp_path, monkeypatch, "/", 1280, 720, GLASS, *flags)
        assert out["library"] and out["menu"] and out["display"] == "none"
        assert out["gone"] is False, "a controller could land on a panel that is on its way out"
        if flags:
            assert out["moved"] == []
        else:
            assert {m[0] for m in out["moved"]} >= {"library", "settings", "pop", "menu"}
            assert all(m[1] <= 600 for m in out["moved"]), out["moved"]
