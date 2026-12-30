"""
No text is cut, covered or outside its box, on any page of the prompter's screen or of the remote on a phone, with the
longest message each can show ("Still getting some formatting issues like this", 22 Dec 2026: the rows of a recording
were a fixed height, and a message on two lines had its second line sliced through).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

import autocue.server as srv
import autocue.soundpage as soundpage

from . import test_left_out
from .test_remote_tabs import browser
from .text_fits import CUT, LONGEST

# Where a line may end in "...": the ready screen's, whose whole message is a press away
KNOWN = ["#sb-last-more", "#sb-now-name", ".sb-tile .st-txt", ".cp-mic .say", "#sb-script-proj", "#sb-script-more", "#script-title", "#pick-of"]

WALK = """
  const out = [], wait = ms => new Promise(r => setTimeout(r, ms));
  const look = name => { for (const b of %s(%s)) if (!out.some(o => o.endsWith(b))) out.push(name + ': ' + b); };
""" % (CUT, json.dumps(KNOWN))      # noqa: UP031 - braces everywhere

GLASS = "(async () => {" + WALK + """
  await wait(1200);
  for (const c of ['photo', 'wait', 'fail']) {
    window.CASE = c;
    standbyShow(true); standbyFootage(true); await footageLoad(); await wait(150); look('Edit ready, ' + c);
    const list = document.getElementById('sb-ft-steps'); list.scrollTop = list.scrollHeight; look('Edit ready, its end, ' + c);
    standbyFootage(false); await wait(100); look('Ready, ' + c);
    standbyRecs(true); await wait(200); look('Recordings, ' + c); document.querySelector('.sb-rec-row').click(); await wait(200); look('A recording, ' + c);
    standbyScripts(false); standbyCheck(true); await wait(900); look('Sound, ' + c);
    document.getElementById('sb-sc-out-change').click(); await wait(200); look('Headphones, ' + c); standbyCheck(false); standbyCheck(false); standbyCams(false);
  }
  for (const c of ['photo', 'wait', 'fail', 'busy']) {
    window.CASE = c; standbyCams(true); await wait(500); look('Cameras, ' + c);
    document.getElementById('sb-cp-test').click(); await wait(200); look('Camera test, ' + c); standbyCams(false); standbyCams(false);
    if (c === 'busy') continue;
    standbyStart(); await wait(500); readStrip(); look('The strip over the script, ' + c); exitPrompter(); standbyShow(true); await wait(200);
  }
  // With the cameras off the whole Sound page is on the same page
  window.MODE = standby.mode = 'audio';
  for (const c of ['photo', 'wait', 'fail']) {
    window.CASE = c; standbyCams(true); await wait(900); look('Sound only, ' + c);
    document.getElementById('sb-sc-out-change').click(); await wait(200); look('Sound only, headphones, ' + c); standbyCams(false); standbyCams(false);
  }
  window.MODE = standby.mode = 'video';
  standbyScripts(true); scriptView('folders'); await wait(200); look('Library'); standbyScripts(false);
  standbyReview(true); await wait(300); look('Review'); standbyReview(false); standbyShow(false);
  for (const b of document.querySelectorAll('#menu-nav [data-menu]')) { menuGroup(b.dataset.menu); await wait(350); look('Settings, ' + b.textContent); }
  return JSON.stringify(out);
})()"""

PHONE = "(async () => {" + WALK + """
  const grow = document.createElement('style');
  grow.textContent = 'html, body { -webkit-text-size-adjust: BIG% !important; text-size-adjust: BIG% !important; }';
  document.head.append(grow); await wait(1200);
  const tab = v => document.querySelector(`nav button[data-view="${v}"]`).click();
  for (const c of ['photo', 'wait', 'fail']) {
    window.CASE = c; await fetchJobs();
    for (const v of ['read', 'free', 'cams', 'review', 'scripts']) { tab(v); await wait(200); look(v + ', ' + c); }
    openPop(recordings[0].stamp); await wait(150); look('A recording, ' + c); closePop();
    openSettingsSection('Audio'); await wait(900); look('Audio, ' + c);
  }
  for (const c of ['photo', 'wait', 'fail', 'busy']) {
    window.CASE = c; tab('read'); await wait(700); tab('cams'); await wait(700); look('Cameras, ' + c);
    document.getElementById('cp-test').click(); await wait(200); look('Camera test, ' + c);
    const p = document.getElementById('cams-page'); p.scrollTop = p.scrollHeight; await wait(50); look('Camera test, its end, ' + c);
    document.getElementById('cp-back')?.click();      // none in the middle of a test: Stop is there
  }
  tab('settings');
  for (const b of document.querySelectorAll('#set-nav button')) {
    b.click(); await wait(100); look(b.textContent);
    for (const s of [...document.querySelectorAll('#tab-settings .set-sec')].filter(s => s.checkVisibility())) { openSettingsSection(s.dataset.sec); await wait(120); look(s.dataset.sec); }
  }
  return JSON.stringify(out);
})()"""

# The Sound page with the longest messages and every word a little wider
WIDER = "(async () => {" + WALK + """
  await wait(1200);
  const wide = document.createElement('style'), page = document.getElementById('sb-sound'); document.head.append(wide);
  for (const c of ['photo', 'wait', 'fail']) {
    window.CASE = c; standbyShow(true); standbyCheck(true); await wait(900);
    for (const by of [0, 0.01, 0.02, 0.03, 0.04]) {
      wide.textContent = `#sb-sound * { letter-spacing: ${by}em !important; }`; await wait(60); look(`${c}, ${by}em wider`);
      if (page.scrollHeight > page.clientHeight + 1) out.push(`${c}, ${by}em wider: ${page.scrollHeight - page.clientHeight}px too tall`);
      for (const card of page.children) if (card.scrollHeight > card.clientHeight + 1) out.push(`${c}, ${by}em wider: ${card.id} is cut`);
      for (const body of page.querySelectorAll('.sp-body')) if (body.checkVisibility() && body.scrollHeight > body.clientHeight + 1) out.push(`${c}, ${by}em wider: ${body.id} is cut`);
    }
    standbyCheck(false); standbyCheck(false);
  }
  return JSON.stringify(out);
})()"""

# The rows as they were: squashed into the room there was
OLD_ROWS = """(async () => { const s = document.createElement('style'); s.textContent = '#sb-ft-steps > * { flex: 0 1 auto !important; }'; document.head.append(s); })();"""


async def seen(tmp_path, monkeypatch, path: str, width: int, height: int, script: str, *flags: str,
               host: str = "127.0.0.1") -> list[str]:
    """What the finder finds, on a prompter with one recording, in a real browser."""
    own = dict(os.environ)          # the browser keeps its own home
    config: dict = {"footage": {"edit": False}}
    for module in (srv, soundpage):
        monkeypatch.setattr(module, "load_config", lambda: json.loads(json.dumps(config)))
        monkeypatch.setattr(module, "save_config", lambda c: True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "takes"))
    await server._open_script("Fit the shelf.\n\nMark the wall twice.\n", "Shelf.md", "samples")
    check = server.line_check
    check.write_in_thread = False
    check.start_session(fresh=True)
    test_left_out.take(check, 0)
    test_left_out.take(check, 1)
    check._save()
    server.pipeline.sync(server._recordings_into())
    runner = web.AppRunner(server.app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    folder = tempfile.mkdtemp(prefix="text-fits-")
    args = [browser(), "--headless=new", "--no-first-run", "--disable-extensions", "--mute-audio", "--remote-debugging-port=0",
            f"--user-data-dir={folder}", f"--window-size={width},{height}", *flags, "about:blank"]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        args.insert(1, "--no-sandbox")
    shown = subprocess.Popen(args, env=own, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        where = Path(folder) / "DevToolsActivePort"
        for _ in range(150):
            if where.is_file() and where.read_text().strip():
                break
            await asyncio.sleep(0.2)
        debug = where.read_text().split()[0]
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{debug}/json") as r:
                target = next(t for t in await r.json(content_type=None) if t["type"] == "page")
            async with s.ws_connect(target["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                n = 0

                async def ask(method, **params):
                    nonlocal n
                    n += 1
                    await ws.send_json({"id": n, "method": method, "params": params})
                    while True:
                        got = await asyncio.wait_for(ws.receive_json(), 90)
                        if got.get("id") == n:
                            return got.get("result", {})
                await ask("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=width < 1000)
                await ask("Page.enable")
                await ask("Page.addScriptToEvaluateOnNewDocument", source=LONGEST)
                await ask("Page.navigate", url=f"http://{host}:{port}{path}")
                for _ in range(100):
                    ready = await ask("Runtime.evaluate", expression="document.readyState === 'complete' && location.port !== ''")
                    if ready.get("result", {}).get("value"):
                        break
                    await asyncio.sleep(0.1)
                answer = await ask("Runtime.evaluate", expression=script, awaitPromise=True)
                assert "value" in answer["result"], answer
                return json.loads(answer["result"]["value"])
    finally:
        shown.terminate()
        shown.wait(10)
        await runner.cleanup()
        for _ in range(10):
            shutil.rmtree(folder, ignore_errors=True)
            if not Path(folder).exists():
                break
            await asyncio.sleep(0.3)


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestNothingIsCut:
    async def test_on_the_glass(self, tmp_path, monkeypatch):
        assert await seen(tmp_path, monkeypatch, "/", 1920, 1080, GLASS) == []

    async def test_the_sound_page_has_room_to_spare(self, tmp_path, monkeypatch):
        """Another system draws letters a little wider (Windows, 26 Dec 2026: the line under Hear yourself was sliced): nothing is cut then either."""
        assert await seen(tmp_path, monkeypatch, "/", 1920, 1080, WIDER) == []

    @pytest.mark.parametrize("width, height, big", [(360, 640, 100), (360, 640, 130), (412, 915, 115)])
    async def test_on_a_phone(self, tmp_path, monkeypatch, width, height, big):
        assert await seen(tmp_path, monkeypatch, "/remote", width, height, PHONE.replace("BIG", str(big))) == []

    async def test_it_would_have_been_found(self, tmp_path, monkeypatch):
        """The rows as they were, with what was on the glass in the photo."""
        found = await seen(tmp_path, monkeypatch, "/", 1920, 1080, OLD_ROWS + GLASS)
        assert any("Edit ready, photo" in f and "No edit made" in f for f in found) and any('"Edit"' in f for f in found), found
