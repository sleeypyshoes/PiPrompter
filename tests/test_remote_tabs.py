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

SETTINGS = {        # by the names of GORILLAGEAR Studio's Settings, and in its order
    "This machine": ["Theme", "Battery", "System"],
    "Wi-Fi and devices": ["Wi-Fi", "Devices"],
    "Storage": ["Storage"],
    "After filming": ["Footage", "After filming", "Card reader", "Camera Wi-Fi", "Delivery", "Send to computer"],
    "Accounts and AI": ["Google Drive", "Tidy with Claude", "Transcripts", "Enhanced sound online"],
    "Prompter": ["Text", "Layout", "Glass", "Colours", "Phone or tablet as prompter", "Voice tracking", "Voice control", "What was said", "Speech model"],
    "Sound": ["Audio", "Sound check", "Sound cleaning"],
    "Cameras and lights": ["Mode", "Camera Control", "USB Webcam"],
}
ON_EVERY_ONE = []     # with an entry open there is only what is in it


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
    assert [f[0] for f in parser.found[:first]] == ["about", "film-box"], "above the first title it shows on every tab"
    titles = [f[2] for f in parser.found if f[1] == "section-title"]
    groups = re.findall(r"\['([^']+)', \[('[^\]]*')\]\]", PAGE[PAGE.index("const SET_GROUPS"):PAGE.index("const SEC_LINE")])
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
  const wide = innerWidth >= 1120;
  for (const view of wide ? ['cams', 'scripts', 'read'] : ['read', 'free', 'cams', 'review', 'scripts', 'settings']) {
    document.querySelector(`nav button[data-view="${view}"]`).click();
    out[view] = Object.fromEntries([...document.querySelectorAll('main > .tab')].filter(v).map(t => [t.id, names(t)]));
  }
  const scroll = document.querySelector('#tab-settings .scroll');
  if (wide) phoneGo('settings');
  out.settings = [...document.querySelectorAll('#set-nav button')].map(b => {
    b.click();
    return [b.textContent, [...scroll.children].filter(c => !c.classList.contains('set-group') && v(c)).map(c => c.id),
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
    app.router.add_get("/real", lambda _r: web.Response(text=PAGE, content_type="text/html"))      # for a page that shows it in a frame
    app.router.add_static("/gg", STATIC / "gg")
    app.router.add_get("/in-studio.js", lambda _r: web.FileResponse(STATIC / "in-studio.js"))
    app.router.add_get("/sound-page.js", lambda _r: web.FileResponse(STATIC / "sound-page.js"))
    app.router.add_get("/cameras-page.js", lambda _r: web.FileResponse(STATIC / "cameras-page.js"))
    app.router.add_get("/camera-access.js", lambda _r: web.FileResponse(STATIC / "camera-access.js"))
    app.router.add_get("/add-device.js", lambda _r: web.FileResponse(STATIC / "add-device.js"))
    app.router.add_get("/sound-pick.js", lambda _r: web.FileResponse(STATIC / "sound-pick.js"))
    app.router.add_get("/one-sound.js", lambda _r: web.FileResponse(STATIC / "one-sound.js"))
    app.router.add_get("/listen.js", lambda _r: web.FileResponse(STATIC / "listen.js"))
    app.router.add_get("/clearing.js", lambda _r: web.FileResponse(STATIC / "clearing.js"))
    app.router.add_get("/quiet-mic.js", lambda _r: web.FileResponse(STATIC / "quiet-mic.js"))
    app.router.add_get("/show-me.js", lambda _r: web.FileResponse(STATIC / "show-me.js"))
    app.router.add_get("/studio-home.js", lambda _r: web.FileResponse(STATIC / "studio-home.js"))
    app.router.add_get("/prompter-screens.js", lambda _r: web.FileResponse(STATIC / "prompter-screens.js"))
    app.router.add_get("/script-folders.js", lambda _r: web.FileResponse(STATIC / "script-folders.js"))
    for part in ("network.js", "glass.js", "lent.js", "glass.css", "studio-pixels.png"):
        app.router.add_get("/" + part, lambda _r, part=part: web.FileResponse(STATIC / part))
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
                answer = await ask("Runtime.evaluate", expression=script, awaitPromise=True)
                assert "value" in answer["result"], answer
                return json.loads(answer["result"]["value"])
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

    @pytest.mark.parametrize("width, height", [(668, 1057), (1037, 668), (1098, 760)], ids=["iPad mini", "iPad mini on its side", "11 inch iPad on its side"])
    async def test_a_tablet_shows_one_thing_at_a_time(self, width, height):
        """Beside Studio's menu an iPad hasn't the width for three columns (28 Dec 2026: "really messy, really cramped")."""
        shown = await look(width, height, script="""(() => {
          const out = {};
          for (const v of ['read', 'scripts', 'review', 'settings']) {
            document.querySelector(`nav button[data-view="${v}"]`).click();
            out[v] = [...document.querySelectorAll('main > .tab')].filter(t => t.checkVisibility()).map(t => [t.id, Math.round(t.getBoundingClientRect().width)]);
          }
          return JSON.stringify(out);
        })()""")
        assert shown == {"read": [["tab-live", width]], "scripts": [["tab-scripts", width]], "review": [["tab-live", width]], "settings": [["tab-settings", width]]}

    async def test_a_computer_has_one_page_with_the_scripts_and_the_settings_over_it(self):
        """29 Dec 2026: the script was squeezed between two lists. Each now comes over the page when it is asked for."""
        seen = await look(1440, 900)
        assert list(seen["read"]) == ["tab-live"] and list(seen["scripts"]) == ["tab-live", "tab-scripts"] and list(seen["cams"]) == ["tab-cams"]
        self.settings(seen)

    @staticmethod
    def settings(seen):
        assert {name: secs for name, _loose, secs in seen["settings"]} == SETTINGS
        assert all(loose == ON_EVERY_ONE for _name, loose, _secs in seen["settings"])

    async def test_what_is_changed_while_filming_is_beside_the_script(self):
        """Each works the setting's own control, and All settings opens the list where there is no Studio to."""
        seen = await look(1440, 900, script="""(() => {
          const $ = id => document.getElementById(id), size = document.querySelector('[data-setting="fontSize"]'), mirror = document.querySelector('[data-setting="mirrorHorizontal"]');
          const was = +size.value, out = {}; phoneGo('settings');
          $('fb-more').click(); out.larger = +size.value - was;
          $('fb-less').click(); out.back = +size.value - was;
          const before = mirror.checked; $('fb-mirror').click(); out.mirror = mirror.checked !== before;
          openSettingsSection('Glass');
          out.open = [...document.querySelectorAll('.set-group')].filter(g => !g.hidden).map(g => g.querySelector('.set-name').textContent);
          out.box = $('film-box').checkVisibility();
          document.querySelector('.set-group:not([hidden]) .set-back').click();
          out.list = $('set-nav').checkVisibility() && $('film-box').checkVisibility();
          return JSON.stringify(out);
        })()""")
        assert seen == {"larger": 2, "back": 0, "mirror": True, "open": ["Prompter"], "box": False, "list": True}


IN_STUDIO = """<!DOCTYPE html><title>Studio</title><body style="margin:0"><i id="set-nav"></i><script>
  const said = [];
  addEventListener('message', e => said.push(e.data));
  const frame = src => { const f = Object.assign(document.createElement('iframe'), { name: 'studio', src, width: 1300, height: 900 }); document.body.append(f);
    return new Promise(done => { f.onload = () => done(f); }); };
  const until = async ok => { for (let i = 0; i < 80 && !ok(); i++) await new Promise(r => setTimeout(r, 50)); return !!ok(); };
</script>"""


@pytest.mark.skipif(not browser(), reason="no browser to open the remote in")
class TestInStudiosSettings:
    """GORILLAGEAR Studio has one Settings, and shows this page's in it: what the two say to each other is in Studio's README."""

    async def test_its_settings_are_all_studio_shows(self):
        """One entry at a time, every section open, with its height, and a list of them for the search."""
        seen = await look(1440, 900, html=IN_STUDIO, script="""(async () => {
          const f = await frame('/real?settings=sound'), d = f.contentDocument, out = {};
          const show = (settings, find = '') => f.contentWindow.postMessage({ type: 'studio', shown: true, settings, find }, '*');
          const secs = () => [...d.querySelectorAll('.set-sec')].filter(s => s.checkVisibility()).map(s => s.dataset.sec + (s.classList.contains('open') ? '' : ' shut'));
          show('sound'); await until(() => secs().length);
          out.sound = secs();
          show('machine'); await until(() => secs()[0] === 'Battery'); out.machine = secs();
          show('clips'); await until(() => secs()[0] === 'Footage'); out.clips = secs();
          said.length = 0; show('prompter', 'Glass'); await until(() => said.some(m => m.at !== undefined));
          out.at = said.some(m => m.at > 100); out.tall = said.some(m => m.height > 1000);
          out.left = ['header', 'nav', '#film-box', '#set-nav', '.set-back'].filter(s => d.querySelector(s).checkVisibility());
          out.kept = localStorage.getItem('autocue-settings-open');
          return JSON.stringify(out);
        })()""")
        assert seen["sound"] == ["Audio", "Sound check", "Sound cleaning"]
        assert seen["machine"] == ["Battery", "System"] and seen["clips"] == ["Footage"]       # the theme is Studio's own
        assert seen["at"] and seen["tall"] and seen["left"] == [] and seen["kept"] is None

    async def test_beside_the_script_is_only_what_changes_while_filming(self):
        """With a Studio that has the one Settings. In an older one they all stay here."""
        seen = await look(1440, 900, html=IN_STUDIO, script="""(async () => {
          const f = await frame('/real'), d = f.contentDocument, out = {}, v = s => d.querySelector(s).checkVisibility();
          f.contentWindow.eval("phoneGo('settings')"); f.contentWindow.postMessage({ type: 'studio', shown: true, go: '' }, '*'); await new Promise(r => setTimeout(r, 200));
          out.older = [v('#set-nav'), v('#fb-all')];
          f.contentWindow.postMessage({ type: 'studio', shown: true, go: '', settings: true }, '*'); await until(() => !v('#set-nav'));
          out.now = [v('#set-nav'), v('#film-box'), v('#fb-all')];
          d.getElementById('fb-all').click(); f.contentWindow.openSettingsSection('Sound check');
          await until(() => said.filter(m => m.type === 'studio-open').length === 2);
          out.asked = said.filter(m => m.type === 'studio-open').map(m => [m.settings, m.find]);
          return JSON.stringify(out);
        })()""")
        assert seen == {"older": [True, False], "now": [False, True, True], "asked": [["prompter", ""], ["sound", "Sound check"]]}
