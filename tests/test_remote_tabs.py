"""
What each tab of the phone and computer remote shows. From 0.9.0 to 0.11.2 the theme sat above all five of Settings' tabs:
anything there without a section-title above it belongs to no tab, and so shows on every one.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
PAGE = (STATIC / "remote.html").read_text(encoding="utf-8")

SETTINGS = {
    "Capture": ["Audio", "Sound check", "Mode", "Camera Control", "USB Webcam"],
    "Voice": ["Voice tracking", "Voice control", "Speech model", "What was said", "Tidy with Claude"],
    "Post": ["Footage", "After filming", "Sound cleaning", "Card reader", "Camera Wi-Fi", "Delivery", "Send to computer", "Storage"],
    "Display": ["Phone or tablet as prompter", "Theme", "Text", "Layout", "Glass", "Colours"],
    "System": ["Battery", "Devices", "Wi-Fi", "System"],
}
ON_EVERY_ONE = ["set-nav", "about"]     # the tabs themselves, and the version


class Settings(HTMLParser):
    """The things straight inside the settings' scroll, in order: (id, class, the words of a title)."""

    VOID = {"br", "hr", "img", "input", "meta", "link", "use"}

    def __init__(self):
        super().__init__()
        self.inside, self.depth, self.found = False, 0, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if not self.inside:
            self.inside = tag == "div" and a.get("class") == "scroll"
            return
        if self.depth == 0:
            self.found.append([a.get("id", ""), a.get("class", ""), ""])
        if tag not in self.VOID:
            self.depth += 1

    def handle_endtag(self, tag):
        if self.inside and tag not in self.VOID:
            self.depth -= 1
            self.inside = self.depth >= 0

    def handle_data(self, data):
        if self.inside and self.depth and self.found[-1][1] == "section-title" and not self.found[-1][2]:
            self.found[-1][2] = data.strip()


def test_every_setting_belongs_to_a_tab():
    parser = Settings()
    parser.feed(PAGE[PAGE.index('id="tab-settings"'):])
    first = next(i for i, f in enumerate(parser.found) if f[1] == "section-title")
    assert [f[0] for f in parser.found[:first]] == ["about"], "above the first title it shows on every tab"
    titles = [f[2] for f in parser.found if f[1] == "section-title"]
    groups = re.findall(r"\['(\w+)', \[('[^\]]*')\]\]", PAGE[PAGE.index("const SET_GROUPS"):PAGE.index("const SEC_LINE")])
    assert {name: re.findall(r"'([^']+)'", names) for name, names in groups} == SETTINGS
    assert sorted(titles) == sorted(n for names in SETTINGS.values() for n in names)


def browser() -> str:
    places = [shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome", "msedge")]
    places += [os.path.join(os.environ.get(root, ""), "Microsoft", "Edge", "Application", "msedge.exe") for root in ("ProgramFiles(x86)", "ProgramFiles")]
    return next((p for p in places if p and Path(p).is_file()), "")


SEEN = """(() => {
  const v = e => { if (!e || !e.checkVisibility({checkVisibilityCSS: true})) return false; const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const names = e => [...e.children].filter(v).map(c => c.id || c.className);
  const out = {};
  const wide = innerWidth >= 1000;
  for (const view of wide ? ['read', 'cams', 'read'] : ['read', 'free', 'cams', 'review', 'scripts', 'settings']) {
    document.querySelector(`nav button[data-view="${view}"]`).click();
    out[view] = Object.fromEntries([...document.querySelectorAll('main > .tab')].filter(v).map(t => [t.id, names(t)]));
  }
  const scroll = document.querySelector('#tab-settings .scroll');
  out.settings = [...document.querySelectorAll('#set-nav button')].map(b => {
    b.click();
    return [b.textContent, [...scroll.children].filter(c => !c.classList.contains('set-group') && (v(c) || c.id === 'about')).map(c => c.id),
            [...scroll.querySelectorAll('.set-sec')].filter(v).map(s => s.dataset.sec)];
  });
  return JSON.stringify(out);
})()"""


async def look(width: int, height: int, agent: str = "", html: str = PAGE, script: str = SEEN) -> dict:
    """The remote in a real browser with no prompter behind it: what each tab shows."""
    async def page(_request):
        return web.Response(text=html, content_type="text/html")
    app = web.Application()
    app.router.add_get("/remote", page)
    app.router.add_static("/gg", STATIC / "gg")
    app.router.add_get("/sound-page.js", lambda _r: web.FileResponse(STATIC / "sound-page.js"))
    app.router.add_get("/cameras-page.js", lambda _r: web.FileResponse(STATIC / "cameras-page.js"))
    app.router.add_get("/camera-access.js", lambda _r: web.FileResponse(STATIC / "camera-access.js"))
    app.router.add_get("/sound-pick.js", lambda _r: web.FileResponse(STATIC / "sound-pick.js"))
    app.router.add_get("/clearing.js", lambda _r: web.FileResponse(STATIC / "clearing.js"))
    app.router.add_get("/show-me.js", lambda _r: web.FileResponse(STATIC / "show-me.js"))
    app.router.add_get("/studio-home.js", lambda _r: web.FileResponse(STATIC / "studio-home.js"))
    app.router.add_get("/prompter-screens.js", lambda _r: web.FileResponse(STATIC / "prompter-screens.js"))
    app.router.add_get("/script-folders.js", lambda _r: web.FileResponse(STATIC / "script-folders.js"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    folder = tempfile.mkdtemp(prefix="remote-tabs-")
    args = [browser(), "--headless=new", "--no-first-run", "--disable-extensions", "--remote-debugging-port=0", f"--user-data-dir={folder}",
            f"--window-size={width},{height}", *([f"--user-agent={agent}"] if agent else []), "about:blank"]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        args.insert(1, "--no-sandbox")
    shown = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
                        got = await asyncio.wait_for(ws.receive_json(), 20)
                        if got.get("id") == n:
                            return got.get("result", {})
                await ask("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=width < 1000)
                await ask("Page.navigate", url=f"http://127.0.0.1:{port}/remote")
                for _ in range(100):
                    ready = await ask("Runtime.evaluate", expression="document.readyState === 'complete' && !!document.getElementById('set-nav')")
                    if ready.get("result", {}).get("value"):
                        break
                    await asyncio.sleep(0.1)
                return json.loads((await ask("Runtime.evaluate", expression=script, awaitPromise=True))["result"]["value"])
    finally:
        shown.terminate()
        shown.wait(10)
        await runner.cleanup()
        for _ in range(10):         # the browser lets go of its folder a little after it has gone
            shutil.rmtree(folder, ignore_errors=True)
            if not Path(folder).exists():
                break
            await asyncio.sleep(0.3)


ANDROID = ("Mozilla/5.0 (Linux; Android 16; Pixel 9; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/140.0 "
           "Mobile Safari/537.36 PiPrompterApp/1.0")


@pytest.mark.skipif(not browser(), reason="no browser to open the remote in")
class TestInABrowser:
    @pytest.mark.parametrize("agent", ["", ANDROID], ids=["phone", "android app"])
    async def test_a_phone_shows_one_tab_at_a_time_and_each_setting_in_its_own(self, agent):
        seen = await look(400, 860, agent)
        assert [list(seen[v]) for v in ("read", "free", "cams", "review", "scripts")] == [
            ["tab-live"], ["tab-live"], ["tab-cams"], ["tab-live"], ["tab-scripts"]]
        assert "preview-wrap" in seen["read"]["tab-live"] and "free-box" not in seen["read"]["tab-live"]
        assert seen["free"]["tab-live"] == ["free-box"] and "controls" not in seen["review"]["tab-live"]
        self.settings(seen)

    async def test_a_computer_has_the_scripts_and_the_settings_beside_the_reading(self):
        seen = await look(1440, 900)
        assert list(seen["read"]) == ["tab-live", "tab-scripts", "tab-settings"] and list(seen["cams"]) == ["tab-cams"]
        self.settings(seen)

    @staticmethod
    def settings(seen):
        assert {name: secs for name, _loose, secs in seen["settings"]} == SETTINGS
        assert all(loose == ON_EVERY_ONE for _name, loose, _secs in seen["settings"])
