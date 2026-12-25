"""The Wi-Fi indicator beside the batteries (netwatch.py, 2026-12-21, the user's request).

Bars for the signal, the band (5 GHz or 2.4 GHz), and what is wrong if anything: no Wi-Fi,
packets lost to the router, a weak signal, no internet. Read from nmcli and a few pings; sent to
both screens as ``{"type": "net"}`` when something shown changes.
"""

import asyncio
from pathlib import Path

from autocue import netwatch
from autocue.netwatch import NetWatch, band, bars, parse_ping

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
SRC = Path(__file__).parents[1] / "src" / "autocue"

DEVICE = ("GENERAL.DEVICE:wlan0\nGENERAL.TYPE:wifi\nGENERAL.CONNECTION:Home\nIP4.ADDRESS[1]:192.168.1.50/24\nIP4.GATEWAY:192.168.1.1\n"
          "IP4.ROUTE[1]:dst = 0.0.0.0/0, nh = 192.168.1.1, mt = 600\n")
LIST_5 = "yes:Home:5220 MHz:44:78:270 Mbit/s\nno:Home:2427 MHz:4:80:130 Mbit/s\nno:Other:2412 MHz:1:30:54 Mbit/s\n"
LIST_24 = "no:Home:5220 MHz:44:60:270 Mbit/s\nyes:Home:2427 MHz:4:80:130 Mbit/s\n"
PING_OK = "4 packets transmitted, 4 received, 0% packet loss, time 760ms\nrtt min/avg/max/mdev = 1.2/2.5/4.0/0.9 ms\n"
PING_BAD = "4 packets transmitted, 2 received, 50% packet loss, time 760ms\nrtt min/avg/max/mdev = 1.2/90.0/200.0/80.0 ms\n"


def fake(device=DEVICE, listing=LIST_5, ping=PING_OK, internet=True, clock=None):
    async def run(*args):
        if args[-2:] == ("device", "show"):
            return 0, device, ""
        if "list" in args:
            return 0, listing, ""
        if "--active" in args:
            return 0, "Home:wlan0\n", ""
        return 1, "", ""

    async def pinger(host):
        return ping

    async def online():
        return internet

    t = [0.0]
    return NetWatch(run=run, ping=pinger, internet=online, available=True, clock=clock or (lambda: t[0]))


def read(w):
    return asyncio.run(w.read())


class TestTheReadings:
    def test_bars_follow_the_signal(self):
        """Four bars as phones show them; none with no signal."""
        assert [bars(s) for s in (None, 0, 10, 30, 50, 75, 100)] == [0, 0, 1, 2, 3, 4, 4]

    def test_the_band_from_the_frequency(self):
        assert band(2427) == "2.4" and band(5220) == "5" and band(5955) == "6" and band(None) == ""

    def test_ping_output_is_read(self):
        assert parse_ping(PING_BAD) == (4, 2, 90.0)
        assert parse_ping("") == (0, 0, None)


class TestTheState:
    def test_a_good_5_ghz_link(self):
        """Name, band, channel, signal, speed, no loss, internet: nothing to warn of."""
        s = read(fake())
        assert s["connected"] and not s["hotspot"]
        assert (s["ssid"], s["band"], s["channel"], s["signal"], s["bars"], s["rate"]) == ("Home", "5", 44, 78, 4, 270)
        assert s["loss"] == 0 and s["ms"] == 2 and s["internet"] is True
        assert (s["level"], s["note"]) == ("", "")

    def test_lost_packets_are_amber(self):
        """What the signal alone never showed: a strong link losing half its pings."""
        s = read(fake(ping=PING_BAD))
        assert s["loss"] == 50 and s["level"] == "low" and s["note"] == "Losing 50% of packets"

    def test_on_2_4_with_5_in_range_says_so_quietly(self):
        s = read(fake(listing=LIST_24))
        assert s["band"] == "2.4" and s["fiveInRange"]
        assert (s["level"], s["note"]) == ("", "On 2.4 GHz; 5 GHz is in range")

    def test_a_weak_signal(self):
        s = read(fake(listing="yes:Home:5220 MHz:44:25:54 Mbit/s\n"))
        assert s["bars"] == 1 and s["level"] == "low" and s["note"] == "Weak signal"

    def test_no_internet(self):
        s = read(fake(internet=False))
        assert s["internet"] is False and s["level"] == "low" and s["note"] == "No internet"

    def test_no_wifi_is_red(self):
        s = read(fake(device="GENERAL.DEVICE:wlan0\nGENERAL.TYPE:wifi\nGENERAL.CONNECTION:\n"))
        assert not s["connected"] and s["bars"] == 0 and s["loss"] is None
        assert (s["level"], s["note"]) == ("critical", "No Wi-Fi")

    def test_the_hotspot_is_its_own_state(self):
        s = read(fake(device=DEVICE.replace("Home", "autocue-hotspot")))
        assert s["hotspot"] and not s["connected"] and s["internet"] is False
        assert (s["level"], s["note"]) == ("", "On its own hotspot")

    def test_where_nothing_reads_it_it_is_not_shown(self):
        """The PC, or anywhere without nmcli: the pages hide the row."""
        assert asyncio.run(NetWatch(available=False).read()) == {"available": False}


class TestTwoAdapters:
    def test_the_sign_is_the_main_one_with_the_standby_apart(self):
        """It said 2.4 GHz while the traffic went over 5 (22 Dec 2026): it read the built-in one by name."""
        main = DEVICE.replace("wlan0", "wlan1").replace("Home", "home-5ghz").replace(".50", ".77").replace("600", "100")
        w = fake(device=main + DEVICE.replace("Home", "home-standby"))
        plain = w.nmcli

        async def run(*args):
            return (0, LIST_24, "") if "list" in args and "wlan0" in args else await plain(*args)
        w.nmcli = run
        s = read(w)
        assert s["band"] == "5" and s["address"] == "192.168.1.77" and s["ssid"] == "Home"
        assert s["standby"] == {"band": "2.4", "address": "192.168.1.50"}


class TestKeepingItLight:
    def test_pings_and_the_internet_check_are_spaced_out(self):
        """Four pings every 15 s and the internet once a minute, not at every reading."""
        t = [0.0]
        pings, checks = [], []
        w = fake(clock=lambda: t[0])
        real_ping, real_net = w.ping, w.internet

        async def ping(host):
            pings.append(host)
            return await real_ping(host)

        async def online():
            checks.append(1)
            return await real_net()
        w.ping, w.internet = ping, online
        for t[0] in (0, 10, 20, 30, 40, 50, 60):
            read(w)
        assert len(pings) == 4 and len(checks) == 2

    def test_only_the_last_minute_counts(self):
        """A bad patch drops out of the loss once four good rounds follow it."""
        t = [0.0]
        w = fake(ping=PING_BAD, clock=lambda: t[0])
        read(w)

        async def good(host):
            return PING_OK
        w.ping = good
        for t[0] in (15, 30, 45, 60):
            read(w)
        assert w.loss() == 0

    def test_a_wobbling_ping_time_alone_sends_nothing(self):
        a = {"loss": 0, "ms": 2}
        assert NetWatch._shown(a) == NetWatch._shown({"loss": 0, "ms": 30})

    def test_the_watch_tells_the_screens_once_per_change(self, monkeypatch):
        sent = []

        async def broadcast(msg):
            sent.append(msg)
        w = fake()
        w.broadcast = broadcast
        monkeypatch.setattr(netwatch, "EVERY", 0)

        async def go():
            task = asyncio.create_task(w.run())
            await asyncio.sleep(0.05)
            task.cancel()
        asyncio.run(go())
        assert len(sent) == 1 and sent[0]["type"] == "net" and sent[0]["band"] == "5"


class TestTheServer:
    def test_wired_in(self):
        code = (SRC / "server.py").read_text(encoding="utf-8")
        assert "self.app.router.add_get('/net', self._handle_net)" in code
        assert '"net": self.net.last,' in code
        assert "self.net_task = asyncio.create_task(self.net.run())" in code


class TestTheScreens:
    def test_the_prompter_has_a_wifi_row_with_the_batteries(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        assert '<div class="bf-row" id="bf-net" hidden><span class="bf-name">Wi-Fi</span><span class="bf-wifi">' in html
        assert "case 'net':\n                    netNow = data;" in html
        assert "const c = netRow();" in html and "!(a || b || c)" in html

    def test_the_corner_is_a_faint_strip_while_reading(self):
        """In the way of the script (the user, 21 Dec): small, no names, dim; amber or red stays bright."""
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "#batt-float.mini .bf-name { display: none; }" in html
        assert "#batt-float.mini .bf-row { opacity: 0.4; }" in html
        assert "#batt-float.mini .bf-row.low, #batt-float.mini .bf-row.critical { opacity: 1; }" in html
        assert "const battMini = () => prompterActive() || previewing;" in html

    def test_the_band_says_ghz_not_5g(self):
        """'5G' reads as the phone network (the user, 2026-12-21): '5 GHz' on both screens."""
        prompter = (STATIC / "index.html").read_text(encoding="utf-8")
        remote = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert "n.band + ' GHz'" in prompter and "n.band + ' GHz'" in remote
        assert "n.band + 'G'" not in prompter + remote

    def test_the_remote_has_a_pill_that_opens_the_wifi_settings(self):
        html = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert '<span class="pill" id="net-pill"' in html and '<div id="net-facts"></div>' in html
        assert "$('net-pill').addEventListener('click', () => openSettingsSection('Wi-Fi'));" in html
        assert "if (data.net) renderNet(data.net);" in html and "case 'net':\n                renderNet(data);" in html
