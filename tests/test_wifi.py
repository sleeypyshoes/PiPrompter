"""
Tests for the Wi-Fi settings (wifi.py), with nmcli replaced by a fake
that records commands and answers like NetworkManager.
"""

import asyncio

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
        if "GENERAL.CONNECTION,IP4.ADDRESS" in a:
            return 0, f"GENERAL.CONNECTION:{self.connection}\nIP4.ADDRESS[1]:192.168.1.50/24\n", ""
        if a[:2] == ["-g", "802-11-wireless.ssid"]:
            return 0, "Autocue\n", ""
        if "ACTIVE,SSID" in a:
            return 0, "no:Other\nyes:Home\n", ""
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
        w.connect("Home")
        await w._task
        assert has_call(nm, "connection", "up", "id", "Home")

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
        await make(nm).forget("Home")
        assert has_call(nm, "connection", "delete", "id", "Home")

    async def test_cannot_forget_hotspot_or_unknown(self, nm):
        """The hotspot profile can't be deleted from the phone."""
        for name in (HOTSPOT, "Nope"):
            with pytest.raises(WiFiError):
                await make(nm).forget(name)


class TestServerRoutes:
    def test_wifi_routes_registered(self, tmp_path):
        from autocue.server import WebServer
        srv = WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"))
        paths = {r.resource.canonical for r in srv.app.router.routes()}
        assert {"/wifi", "/wifi/scan", "/wifi/connect", "/wifi/forget", "/wifi/hotspot"} <= paths
