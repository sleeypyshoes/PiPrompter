"""
The buttons over the script on a screen held upright (27 Dec 2026, an iPad: "It's overlapping": "Not recording" sat
under Reads and Menu). In a real browser, at each width, nothing covers anything and nothing runs off the side.
"""

from __future__ import annotations

import pytest

from .test_remote_tabs import browser
from .test_text_fits import seen

LOOK = """(async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms)), out = [];
  await wait(1200);
  const look = name => {
    document.body.classList.add('mouse');
    const all = [...document.querySelectorAll('#topbar > *, #status, #voice-badge, #mover-bar, #read-strip')].filter(e => e.checkVisibility()).map(e => ({ id: e.id, r: e.getBoundingClientRect() }));
    for (const id of ['status', 'mover-bar', 'prompter-settings-btn']) if (!all.some(a => a.id === id)) out.push(`${name}: no ${id}`);
    all.forEach((a, i) => {
      if (a.r.left < -0.5 || a.r.right > innerWidth + 0.5) out.push(`${name}: ${a.id} runs off the side`);
      for (const b of all.slice(i + 1)) if (!(a.id === 'status' && b.id === 'voice-badge') && a.r.left < b.r.right - 1 && b.r.left < a.r.right - 1 && a.r.top < b.r.bottom - 1 && b.r.top < a.r.bottom - 1) out.push(`${name}: ${a.id} and ${b.id} overlap`);
    });
    const at = id => all.find(a => a.id === id).r;
    const rows = new Set([...document.querySelectorAll('#topbar > *')].filter(e => e.checkVisibility()).map(e => Math.round(e.getBoundingClientRect().top)));
    if (innerWidth >= 656 && rows.size > 1) out.push(`${name}: the buttons take ${rows.size} rows`);
    if (innerWidth >= 960 && Math.abs(at('status').top - at('exit-btn').top) > 3) out.push(`${name}: the status left the first row`);
    if (innerWidth >= 960 && at('mover-bar').top < at('exit-btn').bottom) out.push(`${name}: the second row joined the first`);
  };
  document.getElementById('fullscreen-btn').style.display = innerWidth < 960 ? 'none' : '';       // not there on an iPad in Studio
  standbyShow(false); activatePrompterMode(); await wait(400);
  for (const voice of [false, true]) for (const steady of [false, true]) for (const strip of [false, true]) for (const preview of [true, false]) {
    document.getElementById('mover-bar').classList.toggle('steady', steady);
    document.getElementById('voice-badge').hidden = !voice;       // voice control is on
    document.getElementById('mover-speed').textContent = '150 wpm';
    document.body.classList.toggle('cam-strip', strip);
    document.getElementById('prompter-container').classList.toggle('preview', preview);
    document.getElementById('status-text').textContent = preview ? 'Not recording' : 'No microphone';
    document.getElementById('peek-btn').hidden = false;       // the longest it gets: a camera is connected
    look([innerWidth, voice ? 'Hey Studio' : 'no voice control', steady ? 'steady' : 'voice', strip ? 'strip' : 'no strip', preview ? 'preview' : 'reading'].join(', '));
  }
  return JSON.stringify(out);
})()"""


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestTopOfTheScript:
    @pytest.mark.parametrize("width, height", [(390, 760), (656, 1000), (744, 1133), (834, 1194), (960, 600), (1024, 768), (1920, 1080)])
    async def test_nothing_overlaps(self, tmp_path, monkeypatch, width, height):
        """656 is an iPad mini held upright, beside Studio's menu."""
        assert await seen(tmp_path, monkeypatch, "/", width, height, LOOK) == []

    @pytest.mark.parametrize("camera, there", [("{ name: 'A', connected: true, say: '' }", True), ("{ name: 'A', connected: false, say: '' }", False), ("", False)])
    async def test_a_camera_is_one_press_away(self, tmp_path, monkeypatch, camera, there):
        """The button for a camera beside the script is there only while a camera is connected."""
        script = """(async () => { await new Promise(r => setTimeout(r, 1200)); standbyShow(false); activatePrompterMode(); document.body.classList.add('mouse');
          camsPage.say = () => ({ mode: 'video', cameras: [CAMERA] }); readStrip(); let pressed = 0; window.peekNext = () => pressed++;
          const b = document.getElementById('peek-btn'), seen = b.checkVisibility(); if (seen) b.click(); return JSON.stringify([seen, pressed]); })()"""
        assert await seen(tmp_path, monkeypatch, "/", 656, 1000, script.replace("CAMERA", camera)) == [there, int(there)]
