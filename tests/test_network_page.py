"""
The Network page (static/network.js): what each network device on the Pi does, chosen on the prompter's own screen with the
controller (glass.js) and on the remote. In a real browser, with the real server and a pretend NetworkManager under it.
"""

import pytest

from autocue import netjobs, netwatch
from autocue import server as srv
from autocue.wifi import WiFi

from .test_netjobs import MACS, FakePi
from .test_remote_tabs import browser
from .test_studio_on_the_glass import look
from .test_text_fits import seen

pytestmark = pytest.mark.skipif(not browser(), reason="no browser to look with")

# Waits until something is so, and says so if it never is
UNTIL = """const until = async (f, what) => { for (let i = 0; i < 80; i++) { if (f()) return; await new Promise(r => setTimeout(r, 100)); } out.push('never: ' + what); };
  const $$ = s => [...document.querySelectorAll(s)];
"""
ROWS = "const rows = () => $$('#sb-glass .gl-row').map(r => r.innerText.replace(/\\n+/g, ' | '));"
OPEN = UNTIL + ROWS + "await until(() => document.getElementById('gl-net'), 'the button on Home');"


@pytest.fixture
def pi(monkeypatch):
    """A Pi with the hotspot on its adapter and the internet on its own chip."""
    made = FakePi()

    async def online():
        return True

    async def clients(_device):
        return 3
    monkeypatch.setattr(srv, "WiFi", lambda: WiFi(run=made, internet=online, available=True))
    monkeypatch.setattr(netwatch.NetWatch, "clients", staticmethod(clients))
    monkeypatch.setattr(netjobs, "RETRIES", (0, 0, 0))
    monkeypatch.setattr(netjobs.NetJobs.__init__, "__defaults__", (None, lambda d: d == "wlan1", MACS.get, netjobs.time.monotonic))
    return made


class TestOnThePromptersOwnScreen:
    """With the controller alone."""

    async def test_what_is_plugged_in_and_a_swap_that_is_kept(self, tmp_path, monkeypatch, pi):
        """From Home to the adapter, the warning, the change and Keep it."""
        got = await look(tmp_path, monkeypatch, OPEN + """out.push(text('gl-net')); await press(UP, LEFT, LEFT); out.push(at()); await press(A); out.push(page(), at(), rows());
          await press(A); out.push(page(), at(), rows()); await press(DOWN, A); await until(() => page() === 'netask', 'the warning'); out.push(at(), rows(), $$('.gl-say p').length > 2);
          await press(A); await until(() => page() === 'nettry', 'the change'); out.push(at(), rows(), /[12]:\\d\\d/.test(text('gl-left')), text('gl-hint').includes('Back')); await press(B); out.push(page());
          await press(A); await until(() => page() === 'net', 'kept'); await until(() => (rows()[0] || '').includes('Internet'), 'the new job'); out.push(rows().slice(0, 2));""")
        assert got == ["Network, hotspot on", "gl-net", "net", "gl-d-usb",
                       ["USB Wi-Fi adapter | Hotspot, 2.4 GHz, 3 joined", "The Pi's own Wi-Fi | Internet, on Home", "Network cable | Not plugged in",
                        "When clips are copied, upload on the adapter | On | Off", "How to join the hotspot | PiPrompter-Shoot"],
                       "netdev", "gl-j-hot", ["Hotspot | For the cameras, tablets and phones", "Internet | For uploads and Claude", "Off | Not used", "Band | 2.4 GHz, every camera | 5 GHz, faster"],
                       "gl-do", ["USB Wi-Fi adapter | Hotspot now | Internet", "The Pi's own Wi-Fi | Internet now | Hotspot"], True,
                       "gl-keep", ["Hotspot | 3 joined", "Internet | Working, on Home"], True, False, "nettry",
                       ["USB Wi-Fi adapter | Internet, on Home", "The Pi's own Wi-Fi | Hotspot, 2.4 GHz, 3 joined"]]
        assert pi.on == {"wlan0": "Shoot", "wlan1": "Home"}

    async def test_going_back_and_leaving_it(self, tmp_path, monkeypatch, pi):
        """B leaves the warning where you were, Go back undoes the change, and B leads home from every page."""
        got = await look(tmp_path, monkeypatch, OPEN + """await press(UP, LEFT, LEFT, A, A, DOWN, DOWN, A); await until(() => page() === 'netask', 'the warning'); await press(B); out.push(page(), at());
          await press(A); await until(() => page() === 'netask', 'the warning'); await press(A); await until(() => page() === 'nettry', 'the change'); out.push(rows()[0]);
          await press(RIGHT, A); await until(() => page() === 'net', 'back'); await until(() => (rows()[0] || '').includes('Hotspot'), 'as it was');
          await press(A); out.push(at()); await press(B); out.push(page(), at()); await press(B); out.push(page(), at());""")
        assert got == ["netdev", "gl-j-off", "Hotspot | Off", "gl-j-hot", "net", "gl-d-usb", "home", "gl-net"]
        assert pi.on == {"wlan0": "Home", "wlan1": "Shoot"}

    async def test_the_other_rows(self, tmp_path, monkeypatch, pi):
        """The upload switch, how to join, and which Wi-Fi."""
        pi.entries["Venue"] = pi.entry("Venue")
        got = await look(tmp_path, monkeypatch, OPEN + """await press(UP, LEFT, LEFT, A, DOWN, DOWN); out.push(at()); await press(A); await until(() => document.querySelector('#gl-after .y').textContent === 'Off', 'off');
          await press(DOWN, A); await until(() => page() === 'netjoin', 'how to join'); out.push($$('.gl-fact b').map(b => b.textContent)); await press(A); out.push(page(), at());
          await press(UP, UP, A, DOWN, DOWN); out.push(at()); await press(A); out.push(page(), rows()); await press(DOWN, A); await until(() => page() === 'netask', 'the warning'); out.push(rows());""")
        assert got == ["gl-after", ["PiPrompter-Shoot", "long:word", "http://10.43.0.1:8000/remote"], "net", "gl-join", "gl-wifi", "netwifi",
                       ["Home | On it now", "Venue | Saved"], ["Internet | Home now | Venue"]]

    async def test_the_adapter_came_out(self, tmp_path, monkeypatch, pi):
        """It says so, and offers the Pi's own Wi-Fi."""
        (tmp_path / "takes").mkdir()
        (tmp_path / "takes" / "network.json").write_text('{"kept": {"jobs": {"usb": "hot", "own": "net"}, "wifi": "Home", "band": "2.4"}}')
        del pi.on["wlan1"]
        got = await look(tmp_path, monkeypatch, OPEN + """out.push(text('gl-net')); await press(UP, LEFT, LEFT, A); out.push(at(), rows()[0]); await press(A); await until(() => page() === 'netask', 'the warning'); out.push(text('gl-do'), rows());""")
        assert got == ["Network, hotspot off", "gl-own", "USB Wi-Fi adapter | Not plugged in", "Change it", ["The Pi's own Wi-Fi | Internet now | Hotspot"]]

    async def test_a_computer_has_no_such_page(self, tmp_path, monkeypatch):
        """Nothing to choose, so no button."""
        monkeypatch.setattr(srv, "WiFi", lambda: WiFi(available=False))
        got = await look(tmp_path, monkeypatch, "await new Promise(r => setTimeout(r, 600)); out.push(!!document.getElementById('gl-net'));")
        assert got == [False]

    @pytest.mark.parametrize("width, height", [(1920, 1080), (1280, 800), (1024, 600), (800, 480)])
    async def test_every_page_fits(self, tmp_path, monkeypatch, pi, width, height):
        """With long names, the longest warnings and the last button in sight."""
        long = "The guest Wi-Fi of the very big hotel"
        pi.entries["Home"]["802-11-wireless.ssid"] = long
        pi.freq = "2437 MHz"            # and the warning that both are on one band
        pi.entries["Shoot"]["802-11-wireless.ssid"] = "PiPrompter Shoot of the big film"
        got = await look(tmp_path, monkeypatch, OPEN + """const check = name => { const hint = document.getElementById('gl-hint').getBoundingClientRect();
            $$('#sb-glass button, #sb-glass h1, #sb-glass p, #sb-glass .gl-row, #sb-glass .gl-fact b').forEach(el => { const r = el.getBoundingClientRect(); if (r.right > innerWidth + 1 || r.left < 0 || r.bottom > hint.top + 2) out.push(`${name}: ${el.id || el.textContent.slice(0, 30)} is outside`); });
            $$('#sb-glass .gl-say, #sb-glass .gl-read, #gl-list, #sb-glass h1').forEach(el => { if (el.scrollHeight > el.clientHeight + 2 && el.tagName !== 'H1' || el.scrollWidth > el.clientWidth + 2) out.push(`${name}: ${el.id || el.className || 'the title'} is cut`); }); };
          check('home'); await press(UP, LEFT, LEFT, A); check('net'); await press(A); check('device'); await press(DOWN, A); await until(() => page() === 'netask', 'the warning'); check('swap');
          await press(B, B, DOWN, A); check('own'); await press(B, UP, A); await press(DOWN, DOWN, DOWN, A); await until(() => page() === 'netask', 'the warning'); check('band');
          await press(A); await until(() => page() === 'nettry', 'the change'); check('try'); await press(A); await until(() => page() === 'net', 'kept'); await press(DOWN, DOWN, DOWN, A); await until(() => page() === 'netjoin', 'how to join'); check('join');""", width, height)
        assert got == []


REMOTE = "(async () => { const out = []; await new Promise(r => setTimeout(r, 1200));" + UNTIL + """
  document.querySelectorAll('.pw-tour, #guide').forEach(e => e.remove());
  const nj = (does, id) => $$('#net-jobs [data-nj="' + does + '"]').find(b => id === undefined || b.dataset.id === id), press = async (does, id) => { const b = nj(does, id); if (!b) out.push('no button ' + does + ' ' + (id || '')); else { b.click(); await new Promise(r => setTimeout(r, 60)); } };
  const words = () => document.getElementById('net-jobs').innerText.replace(/\\s+/g, ' ');
  openSettingsSection('Wi-Fi'); await until(() => nj('open', 'usb'), 'the devices');
"""


class TestOnTheRemote:
    """The same, on a phone."""

    async def test_a_swap_kept(self, tmp_path, monkeypatch, pi):
        """What it does now, what would change, and Keep it."""
        got = await seen(tmp_path, monkeypatch, "/remote", 390, 844, REMOTE + """out.push(words()); await press('open', 'usb'); out.push($$('#net-jobs [aria-pressed="true"] b').map(b => b.textContent)); await press('job', 'net');
          await until(() => nj('go'), 'the warning'); out.push(words().startsWith('SWAP THE TWO ROUND?') || words().startsWith('Swap the two round?')); await press('go'); await until(() => nj('keep'), 'the change'); out.push(document.getElementById('nj-left').textContent.length);
          await press('keep'); await until(() => nj('open', 'usb'), 'kept'); await until(() => nj('open', 'usb').innerText.includes('Internet'), 'the new job'); out.push(words().includes('Kept.'), document.documentElement.scrollWidth <= innerWidth);
          return JSON.stringify(out); })()""")
        assert "USB Wi-Fi adapter Hotspot, 2.4 GHz, 3 joined Change The Pi's own Wi-Fi Internet, on Home Change Network cable Not plugged in" in got[0]
        assert got[1:] == [["Hotspot", "2.4 GHz"], True, 4, True, True] and pi.on == {"wlan0": "Shoot", "wlan1": "Home"}

    async def test_it_never_locks_everyone_out(self, tmp_path, monkeypatch, pi):
        """Turning the last one off has no button here. How to join shows the password."""
        pi.on["wlan0"] = ""
        monkeypatch.setattr(srv.WebServer, "_own_screen", lambda *_: False)
        got = await seen(tmp_path, monkeypatch, "/remote", 390, 844, REMOTE + """await press('join'); await until(() => words().includes('long:word'), 'the password'); await press('open', 'usb'); await press('job', 'off'); await until(() => nj('drop'), 'the warning');
          out.push(!!nj('go'), words().includes("on the prompter's own screen")); await press('drop'); out.push(!!nj('open', 'usb')); return JSON.stringify(out); })()""")
        assert got == [False, True, True] and pi.on["wlan1"] == "Shoot"
