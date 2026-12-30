"""
Tests for the Wi-Fi settings (wifi.py), with nmcli replaced by a fake
that records commands and answers like NetworkManager.
"""


import pytest

import autocue.wifi as wifi_mod
from autocue.wifi import HOTSPOT, WiFi, WiFiError, _nm_error, split_terse


class FakeNM:
    def __init__(self):
        self.calls = []
        self.saved = ["Home", "Studio:5G"]
        self.connection = "Home"
        self.fail_connect = ""

    link = ""          # "autocue-link:wlan1" when a second adapter runs the Pi's own network
    second = ""        # what a second adapter, wlan1, is joined to
    entry = {}         # name: (ssid, band, mac, priority) where it isn't an ordinary one
    freq = "2427 MHz"

    def show(self):
        def one(device, mac, connection, address, metric):
            own = connection in ("", HOTSPOT, "autocue-link")
            return (f"GENERAL.DEVICE:{device}\nGENERAL.TYPE:wifi\nGENERAL.HWADDR:{mac}\nGENERAL.CONNECTION:{connection}\n"
                    + (f"IP4.ADDRESS[1]:{address}/24\n" if connection else "")
                    + ("IP4.GATEWAY:\n" if own else f"IP4.GATEWAY:192.168.1.1\nIP4.ROUTE[1]:dst = 192.168.1.0/24, nh = 0.0.0.0, mt = {metric}\n"
                       f"IP4.ROUTE[2]:dst = 0.0.0.0/0, nh = 192.168.1.1, mt = {metric}\n") + "\n")
        out = one("wlan1", "AA\\:01", self.second, "192.168.1.77", 100) if self.second else ""
        return out + one("wlan0", "AA\\:00", self.connection, "192.168.1.50", 600) + "GENERAL.DEVICE:tun0\nGENERAL.TYPE:tun\nIP4.ADDRESS[1]:100.1.1.1/32\n"

    async def __call__(self, *args):
        self.calls.append(args)
        a = list(args)
        if a[:3] == ["-t", "-f", "NAME,TYPE"]:
            lines = [n.replace(":", "\\:") + ":802-11-wireless" for n in self.saved]
            lines += [f"{HOTSPOT}:802-11-wireless", "Wired:802-3-ethernet"]
            return 0, "\n".join(lines), ""
        if "NAME,DEVICE" in a:
            return 0, f"Home:wlan0\n{self.link}\n", ""
        if a[:2] == ["-g", "IP4.ADDRESS"]:
            return 0, "10.43.0.1/24\n", ""
        if a[:2] == ["-g", "802-11-wireless.ssid"] and a[-1] == "autocue-link":
            return 0, "Autocue-5G\n", ""
        if a[-2:] == ["device", "show"]:
            return 0, self.show(), ""
        if a[-4:-1] == ["connection", "show", "id"]:
            ssid, band, mac, priority = self.entry.get(a[-1], (a[-1], "", "", 10))
            return 0, (f"802-11-wireless.ssid:{ssid}\n802-11-wireless.band:{band}\n802-11-wireless.mac-address:{mac}\n"
                       f"connection.interface-name:\nconnection.autoconnect:yes\nconnection.autoconnect-priority:{priority}\n"), ""
        if a[:2] == ["-g", "connection.autoconnect-priority"]:
            return 0, "-10\n", ""
        if "SSID,FREQ" in a:
            return 0, f"Home:2427 MHz\nHome:{self.freq}\n", ""
        if a[:2] == ["-g", "802-11-wireless.ssid"]:
            return 0, "Autocue\n", ""
        if "ACTIVE,SSID" in a:
            on = self.second if "wlan1" in a else self.connection
            return 0, f"no:Other\nyes:{self.entry.get(on, (on,))[0]}\n", ""
        if "IN-USE,SSID,SIGNAL,SECURITY" in a:
            return 0, ("*:Home:70:WPA2\n:Home:40:WPA2\n:Cafe:55:\n:Autocue:99:WPA2\n"
                       ":Studio\\:5G:80:WPA2 WPA3\n::30:WPA2\n"), ""
        if "connect" in a and "wifi" in a or a[2:4] == ["connection", "up"]:
            if self.fail_connect:
                return 4, "", self.fail_connect
            return 0, "Device 'wlan0' successfully activated", ""
        return 0, "", ""


@pytest.fixture
def nm(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(wifi_mod.asyncio, "sleep", no_sleep)
    return FakeNM()


def make(nm, internet=True):
    async def check():
        return internet
    return WiFi(run=nm, internet=check, available=True)


def has_call(nm, *parts):
    return any(all(p in c for p in parts) for c in nm.calls)


class TestParsing:
    def test_split_terse_escaped_colons(self):
        """nmcli -t escapes ':' inside values as '\\:'."""
        assert split_terse("Studio\\:5G:802-11-wireless") == ["Studio:5G", "802-11-wireless"]
        assert split_terse("a::c") == ["a", "", "c"]

    def test_error_messages_readable(self):
        """nmcli errors become short messages for the phone."""
        assert _nm_error("Error: Connection activation failed: Secrets were required") == "wrong password?"
        assert "isn't allowed" in _nm_error("Error: Not authorized to control networking.")
        assert _nm_error("Error: No network with SSID 'x' found.") == "network not found"


class TestASecondAntenna:
    """With a second adapter running the Pi's own network, the first radio is never taken off the studio's Wi-Fi."""

    async def test_its_network_is_shown_and_the_hotspot_switch_is_refused(self, nm):
        nm.link = "autocue-link:wlan1"
        wifi = make(nm)
        st = await wifi.status()
        assert st["link"] == {"ssid": "Autocue-5G", "address": "10.43.0.1"} and not st["hotspot"]
        # The network the Pi has joined is read from the first radio alone
        assert st["ssid"] == "Home" and has_call(nm, "ACTIVE,SSID", "ifname", "wlan0")
        nm.calls.clear()
        with pytest.raises(WiFiError, match="Autocue-5G.*10.43.0.1:8000/remote"):
            await wifi.hotspot(True)
        assert not has_call(nm, "connection", "modify") and not has_call(nm, "connection", "up")
        await wifi.hotspot(False)           # back to automatic is always allowed
        assert has_call(nm, "connection", "modify", "-10")

    async def test_without_one_the_hotspot_works_as_before(self, nm):
        wifi = make(nm)
        assert (await wifi.status())["link"] is None
        await wifi.hotspot(True)
        assert has_call(nm, "connection", "modify", "100")

    async def test_back_from_the_hotspot_it_keeps_looking_for_the_wifi(self, nm):
        """Just after being a hotspot the radio sees no networks: it looks again before giving up."""
        wifi = make(nm)
        tries = []

        async def run(*args):
            nm.calls.append(args)
            if "connect" in args and "device" in args:
                tries.append(args)
                return (0 if len(tries) == 3 else 4), "", ""
            return 0, "", ""
        wifi.run = run
        await wifi._automatic(drop_hotspot=True)
        assert len(tries) == 3 and not any(c[:3] == ("connection", "up", HOTSPOT) for c in nm.calls)

    async def test_with_no_known_network_it_is_the_hotspot_again(self, nm):
        """Nothing known in range after every look: the hotspot comes back, so the Pi can still be reached."""
        wifi = make(nm)

        async def run(*args):
            nm.calls.append(args)
            return (4 if "connect" in args and "device" in args else 0), "", ""
        wifi.run = run
        await wifi._automatic(drop_hotspot=True)
        assert sum(1 for c in nm.calls if "rescan" in c) == len(wifi.RETRIES)
        assert nm.calls[-1][:3] == ("connection", "up", HOTSPOT)

    async def test_a_link_profile_that_is_not_up_does_not_count(self, nm):
        nm.link = "autocue-link:"
        assert await make(nm).link() is None


class TestStatus:
    async def test_connected(self, nm):
        """Shows the network, address, internet and saved networks (not the hotspot)."""
        st = await make(nm).status()
        assert st["available"] and not st["hotspot"]
        assert st["ssid"] == "Home" and st["address"] == "192.168.1.50"
        assert st["internet"] is True
        assert st["saved"] == ["Home", "Studio:5G"]
        assert st["hotspotSsid"] == "Autocue"

    async def test_hotspot(self, nm):
        """On the hotspot there is no internet to check."""
        nm.connection = HOTSPOT
        st = await make(nm).status()
        assert st["hotspot"] and st["internet"] is False and st["ssid"] == ""

    async def test_not_on_pi(self):
        """Without nmcli (this PC) the settings say so instead of failing."""
        st = await WiFi(available=False).status()
        assert st["available"] is False


class TestScan:
    async def test_scan_list(self, nm):
        """One entry per network, strongest signal kept, connected first; the
        Pi's own hotspot and hidden (nameless) networks are left out."""
        nets = await make(nm).scan()
        assert [n["ssid"] for n in nets] == ["Home", "Studio:5G", "Cafe"]
        assert nets[0]["inUse"] and nets[0]["signal"] == 70
        assert nets[2]["secure"] is False

    async def test_an_adapter_running_a_hotspot_is_never_told_to_scan(self, nm):
        """Looking for networks scans with the free adapter only: the cameras' hotspot is left alone."""
        nm.connection, nm.second = "Home", "autocue-link"
        await make(nm).scan()
        assert has_call(nm, "wlan0", "--rescan", "yes")
        assert has_call(nm, "wlan1", "--rescan", "no") and not has_call(nm, "wlan1", "yes")

    async def test_with_only_a_hotspot_nothing_scans(self, nm):
        """One adapter, and it is the hotspot: what it knows is read, and no scan is asked for."""
        nm.connection = HOTSPOT
        await make(nm).scan()
        assert has_call(nm, "wlan0", "--rescan", "no") and not has_call(nm, "--rescan", "yes")


class TestConnect:
    async def test_join_new_network(self, nm):
        """A new network is joined with its password and set to win over the hotspot."""
        w = make(nm)
        w.connect("Cafe", "password1")
        assert w.busy
        await w._task
        assert not w.busy
        assert has_call(nm, "device", "wifi", "connect", "Cafe", "password", "password1")
        assert has_call(nm, "modify", "Cafe", "connection.autoconnect-priority", "10")
        assert w.last_result["ok"]

    async def test_join_saved_network_without_password(self, nm):
        """A saved network is brought up from its saved profile."""
        w = make(nm)
        w.connect("Studio:5G")
        await w._task
        assert has_call(nm, "connection", "up", "id", "Studio:5G")

    async def test_failed_join_goes_back_to_automatic(self, nm):
        """A wrong password: the profile is removed, the Pi falls back
        (known network or hotspot) and the reason is kept for the phone."""
        nm.fail_connect = "Error: Connection activation failed: Secrets were required, but not provided."
        w = make(nm)
        w.connect("Cafe", "wrongpass")
        await w._task
        assert w.last_result["ok"] is False
        assert "wrong password" in w.last_result["message"]
        assert has_call(nm, "connection", "delete", "id", "Cafe")
        assert has_call(nm, "device", "connect", "wlan0")

    def test_short_password_refused(self, nm):
        """WPA passwords are at least 8 characters."""
        with pytest.raises(WiFiError):
            make(nm).connect("Cafe", "short")

    async def test_one_join_at_a_time(self, nm):
        """A second join while one runs is refused."""
        w = make(nm)
        w.connect("Cafe", "password1")
        with pytest.raises(WiFiError):
            w.connect("Home")
        await w._task


class TestForget:
    async def test_forget_saved(self, nm):
        await make(nm).forget("Studio:5G")
        assert has_call(nm, "connection", "delete", "id", "Studio:5G")

    async def test_cannot_forget_hotspot_or_unknown(self, nm):
        """The hotspot profile can't be deleted from the phone."""
        for name in (HOTSPOT, "Nope"):
            with pytest.raises(WiFiError):
                await make(nm).forget(name)


def two(nm):
    """As the Pi has been since 22 Dec 2026: a TP-Link on 5 GHz that carries the traffic, and the built-in one standing by."""
    nm.saved = ["Home", "home-5ghz", "home-24ghz", "home-standby", "Cafe"]
    nm.entry = {"home-5ghz": ("Home", "a", "AA\\:01", 20), "home-24ghz": ("Home", "bg", "AA\\:01", 10),
                "home-standby": ("Home", "bg", "AA\\:00", 30)}
    nm.connection, nm.second = "home-standby", "home-5ghz"
    return nm


class TestTwoAdapters:
    async def test_the_one_the_traffic_uses_is_the_main_one(self, nm):
        st = await make(two(nm)).status()
        assert st["address"] == "192.168.1.77" and st["standby"] == {"ssid": "Home", "address": "192.168.1.50"}
        assert st["ssid"] == "Home" and not st["hotspot"] and not st["hotspotOn"]
        assert st["saved"] == ["Cafe", "Home"]          # a network once, however many entries it has

    async def test_by_its_route_and_not_by_its_name(self, nm):
        """The numbers can swap at a restart."""
        two(nm)
        out = nm.show().replace("wlan1", "x").replace("wlan0", "wlan1").replace("x", "wlan0")
        found = wifi_mod.parse_radios(out)
        assert wifi_mod.main_radio(found).device == "wlan0" and wifi_mod.standby_radio(found).device == "wlan1"

    async def test_unplugged_the_standby_is_the_main_one(self, nm):
        two(nm).second = ""
        st = await make(nm).status()
        assert st["address"] == "192.168.1.50" and st["standby"] is None

    async def test_the_network_in_use_cannot_be_forgotten_or_joined_again(self, nm):
        w = make(two(nm))
        with pytest.raises(WiFiError, match="using Home now"):
            await w.forget("Home")
        w.connect("Home", "another password")
        await w._task
        assert w.last_result["message"] == "Already on Home"
        assert not any(c[0] == "connection" and c[1] in ("delete", "modify", "up") for c in nm.calls)

    async def test_a_new_network_moves_the_main_one_and_leaves_the_standby(self, nm):
        w = make(two(nm))
        w.connect("Studio", "password1")
        await w._task
        assert has_call(nm, "connect", "Studio", "ifname", "wlan1") and has_call(nm, "modify", "Studio", "ipv4.route-metric", "100")
        assert not any("wlan0" in c for c in nm.calls)

    async def test_a_failed_one_goes_back_and_starts_no_hotspot(self, nm):
        w = make(two(nm))

        async def run(*args):
            code, out, err = await nm(*args)
            return (4, "", "Secrets were required") if "connect" in args else (code, out, err)
        w.run = run
        w.connect("Studio", "password1")
        await w._task
        assert not w.last_result["ok"] and has_call(nm, "device", "connect", "wlan1")
        assert not any(c[:3] == ("connection", "up", HOTSPOT) for c in nm.calls)

    async def test_a_new_password_is_proved_before_the_entries_get_it(self, nm):
        two(nm).connection = nm.second = "Cafe"         # away from Home, whose password was changed
        w = make(nm)
        nm.fail_connect = "Secrets were required"
        w.connect("Home", "password2")
        await w._task
        assert not has_call(nm, "802-11-wireless-security.psk") and has_call(nm, "delete", "Home (new)")
        assert not any(c[:4] == ("connection", "delete", "id", "Home") for c in nm.calls)
        nm.fail_connect = ""
        w.connect("Home", "password2")
        await w._task
        for name in ("home-5ghz", "home-24ghz", "home-standby"):
            assert has_call(nm, "modify", name, "802-11-wireless-security.psk", "password2")

    async def test_a_saved_one_tries_5_ghz_first(self, nm):
        two(nm).second = "Cafe"
        w = make(nm)
        w.connect("Home")
        await w._task
        ups = [c for c in nm.calls if "up" in c]
        assert "home-5ghz" in ups[0] and "wlan1" in ups[0] and len(ups) == 1


async def none_on_it(_device):
    return 0


class TestPuttingItRight:
    async def test_back_to_5_ghz_when_it_is_there(self, nm):
        two(nm).second = "home-24ghz"
        nm.freq = "5220 MHz"
        w = make(nm)
        assert await w.tidy(none_on_it) == "back to 5 GHz"
        assert has_call(nm, "connection", "up", "home-5ghz", "wlan1")

    async def test_not_while_it_is_out_of_range_and_less_often_each_time(self, nm, monkeypatch):
        two(nm).second = "home-24ghz"
        t = [1000.0]
        monkeypatch.setattr(wifi_mod.time, "monotonic", lambda: t[0])
        w, tries = make(nm), []
        for t[0] in range(1000, 1000 + 3 * 3600, 60):
            nm.calls.clear()
            await w.tidy(none_on_it)
            if has_call(nm, "rescan"):
                tries.append((t[0] - 1000) // 60)
        assert tries == [0, 5, 20, 80, 140] and not has_call(nm, "up")

    async def test_nothing_to_do_on_5_ghz_or_with_no_other_way_in(self, nm):
        w = make(two(nm))
        assert await w.tidy(none_on_it) == "" and not has_call(nm, "rescan")
        nm.connection, nm.second = "", "home-24ghz"
        assert await w.tidy(none_on_it) == "" and not has_call(nm, "rescan")

    async def test_a_hotspot_nobody_asked_for_gives_the_standby_back(self, nm):
        two(nm).connection = HOTSPOT
        w = make(nm)
        st = await w.status()
        assert st["hotspotOn"] and not st["hotspot"] and st["ssid"] == "Home"

        async def one_on_it(_device):
            return 1
        assert await w.tidy(one_on_it) == ""            # a phone is using it
        assert await w.tidy(none_on_it) and has_call(nm, "device", "connect", "wlan0")

    async def test_the_only_way_in_is_left_alone(self, nm):
        nm.connection = HOTSPOT
        assert await make(nm).tidy(none_on_it) == ""


class TestTheServer:
    def test_the_address_for_a_camera_is_the_main_one_first(self, monkeypatch):
        from autocue import ftpin
        monkeypatch.setattr(ftpin.sys, "platform", "linux")
        monkeypatch.setattr(ftpin.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "192.168.1.60 100.64.1.2 192.168.1.77 fd7a::1 \n"}))
        monkeypatch.setattr(ftpin, "main_address", lambda: "192.168.1.77")
        assert ftpin.addresses() == ["192.168.1.77", "192.168.1.60"]

    def test_the_wifi_is_left_alone_while_anything_is_going_on(self, tmp_path):
        import time

        from autocue.server import WebServer
        srv = WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"))
        assert not srv.wifi_quiet()             # somebody was at the controls just now
        srv.last_activity = time.monotonic() - 600
        assert srv.wifi_quiet()
        srv.is_prompting = True
        assert not srv.wifi_quiet()


class TestServerRoutes:
    def test_wifi_routes_registered(self, tmp_path):
        from autocue.server import WebServer
        srv = WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"))
        paths = {r.resource.canonical for r in srv.app.router.routes()}
        assert {"/wifi", "/wifi/scan", "/wifi/connect", "/wifi/forget", "/wifi/hotspot"} <= paths
