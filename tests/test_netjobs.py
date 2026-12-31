"""
Choosing what each network device on the Pi does (netjobs.py): the hotspot, the internet or nothing. With a pretend
NetworkManager that keeps saved entries and what every device is on, as the real one does.
"""

import json
from types import SimpleNamespace

import pytest

import autocue.netjobs as mod
from autocue.netjobs import HOT, NET, OFF, SPARE, NetJobs, shift
from autocue.wifi import HOTSPOT, WiFi, WiFiError

MACS = {"wlan0": "AA:00", "wlan1": "AA:01"}


class FakePi:
    """NetworkManager on a Pi with a USB adapter (wlan1) and its own chip (wlan0)."""

    def __init__(self):
        self.entries = {
            "Shoot": self.entry("PiPrompter-Shoot", mode="ap", band="bg", iface="wlan1", psk="long:word", address="10.43.0.1/24"),
            HOTSPOT: self.entry("Autocue", mode="ap", band="bg", priority="-10", address="10.42.0.1/24"),
            "Home": self.entry("Home"),
        }
        self.on = {"wlan0": "Home", "wlan1": "Shoot"}
        self.cable = ""
        self.freq = "5180 MHz"      # of the Wi-Fi it joins, where the entry doesn't say
        self.fails = set()          # (entry, device) that won't come up
        self.calls = []

    @staticmethod
    def entry(ssid, mode="infrastructure", band="", iface="", mac="", priority="10", psk="", address=""):
        return {"802-11-wireless.ssid": ssid, "802-11-wireless.mode": mode, "802-11-wireless.band": band, "802-11-wireless.channel": "0",
                "802-11-wireless.mac-address": mac, "connection.interface-name": iface, "connection.autoconnect": "yes",
                "connection.autoconnect-priority": priority, "802-11-wireless-security.psk": psk, "ipv4.addresses": address}

    def fits(self, name, device):
        e = self.entries[name]
        return e["802-11-wireless.mac-address"] in ("", MACS[device]) and e["connection.interface-name"] in ("", device)

    def show(self):
        out = ""
        for n, (device, name) in enumerate(self.on.items()):
            out += f"GENERAL.DEVICE:{device}\nGENERAL.TYPE:wifi\nGENERAL.HWADDR:{MACS[device]}\nGENERAL.CONNECTION:{name}\n".replace("AA:", "AA\\:")
            if name and self.entries[name]["802-11-wireless.mode"] == "ap":
                out += f"IP4.ADDRESS[1]:{self.entries[name]['ipv4.addresses']}\nIP4.GATEWAY:\n"
            elif name:
                out += f"IP4.ADDRESS[1]:192.168.1.{50 + n}/24\nIP4.GATEWAY:192.168.1.1\nIP4.ROUTE[1]:dst = 0.0.0.0/0, nh = 192.168.1.1, mt = {600 + n}\n"
            out += "\n"
        return out + "GENERAL.DEVICE:usb0\nGENERAL.TYPE:ethernet\nIP4.ADDRESS[1]:10.0.0.1/24\n\nGENERAL.DEVICE:eth0\nGENERAL.TYPE:ethernet\n" \
            + (f"IP4.ADDRESS[1]:{self.cable}/24\n" if self.cable else "")

    async def __call__(self, *args):
        self.calls.append(args)
        a = list(args)
        if a[:1] == ["--wait"]:
            a = a[2:]
        if a[-2:] == ["device", "show"]:
            return 0, self.show(), ""
        if "NAME,TYPE" in a:
            return 0, "\n".join(n + ":802-11-wireless" for n in self.entries), ""
        if "NAME,DEVICE" in a:
            return 0, "\n".join(f"{n}:{d}" for d, n in self.on.items() if n), ""
        if "ACTIVE,FREQ" in a:
            name = self.on.get(a[a.index("ifname") + 1], "")
            band = self.entries[name]["802-11-wireless.band"] if name else ""
            return 0, f"no:2412 MHz\nyes:{ {'a': '5180 MHz', 'bg': '2437 MHz'}.get(band, self.freq)}" if name else "", ""
        if "ACTIVE,SSID" in a:
            name = self.on.get(a[a.index("ifname") + 1], "")
            return 0, f"yes:{self.entries[name]['802-11-wireless.ssid']}" if name else "", ""
        if "-g" in a or a[:2] == ["-t", "-f"]:
            fields = a[a.index("-g" if "-g" in a else "-f") + 1].split(",")
            e = self.entries.get(a[-1])
            if e is None:
                return 10, "", "Error: no such connection"
            if "-g" in a:
                return 0, "\n".join(e.get(f, "").replace(":", "\\:") for f in fields) + "\n", ""
            return 0, "\n".join(f + ":" + e.get(f, "").replace(":", "\\:") for f in fields), ""
        if a[:2] == ["connection", "modify"]:
            name, rest = (a[3], a[4:]) if a[2] == "id" else (a[2], a[3:])
            self.entries[name].update(zip(rest[::2], rest[1::2], strict=True))
        elif a[:2] == ["connection", "clone"]:
            self.entries[a[4]] = dict(self.entries[a[3]])
        elif a[:2] == ["connection", "add"]:
            made = self.entry("", mode="ap", band="bg")
            made.update({k: v for k, v in zip(a[2::2], a[3::2], strict=True) if "." in k})
            made["802-11-wireless.ssid"] = a[a.index("ssid") + 1]
            self.entries[a[a.index("con-name") + 1]] = made
        elif a[:2] == ["connection", "up"]:
            name, device = a[3], a[5]
            if (name, device) in self.fails or not self.fits(name, device):
                return 4, "", "Error: Connection activation failed"
            for d, n in self.on.items():        # one entry is on one device at a time
                if n == name:
                    self.on[d] = ""
            self.on[device] = name
        elif a[:2] == ["device", "connect"]:            # the best saved one there is for it
            best = [n for n, e in self.entries.items() if e["802-11-wireless.mode"] != "ap" and self.fits(n, a[2])]
            self.on[a[2]] = next(iter(best), "")
        elif a[:2] == ["device", "disconnect"]:
            self.on[a[2]] = ""
        return 0, "", ""


@pytest.fixture
def pi(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    return FakePi()


@pytest.fixture
def jobs(pi, tmp_path):
    return make(pi, tmp_path)


def make(pi, tmp_path, joined=3):
    async def online():
        return True

    async def clients(_device):
        return joined
    now = [1000.0]
    made = NetJobs(WiFi(run=pi, internet=online, available=True), clients, tmp_path / "network.json", usb=lambda d: d == "wlan1", mac=MACS.get, clock=lambda: now[0])
    made.test_clock = now
    return made


async def change(jobs, screen=True, address="", **ask):
    """A press, and the change it makes."""
    await jobs.attempt(ask, address, screen)
    await jobs._task


async def doing(jobs):
    return {d["id"]: d["job"] for d in (await jobs.state())["devices"]}


class TestWhoDoesWhat:
    """One hotspot and one way to the internet."""

    @pytest.mark.parametrize("before, press, after", [
        ((HOT, NET), ("usb", NET), (NET, HOT)),         # they swap
        ((HOT, NET), ("own", HOT), (NET, HOT)),
        ((HOT, NET), ("usb", OFF), (OFF, NET)),
        ((OFF, NET), ("usb", NET), (NET, OFF)),
        ((OFF, HOT), ("usb", HOT), (HOT, NET)),         # what was the hotspot is free for the internet
        ((NET, SPARE), ("usb", HOT), (HOT, NET)),       # the spare one takes over
        ((NET, SPARE), ("own", NET), (SPARE, NET)),
        ((NET, SPARE), ("own", HOT), (NET, HOT)),
    ])
    def test_a_job_taken_leaves_the_old_one(self, before, press, after):
        """Whoever had the job gets the one that is free now."""
        assert shift(dict(zip(("usb", "own"), before, strict=True)), *press) == dict(zip(("usb", "own"), after, strict=True))

    def test_a_pi_with_no_adapter(self):
        """One device does one thing."""
        assert shift({"own": NET}, "own", HOT) == {"own": HOT}


class TestWhatThePageShows:
    """Every device by where it is plugged in, and what it is doing."""

    async def test_a_hotspot_made_by_hand_is_known(self, jobs):
        """Under any name: it is a network of the Pi's own, and not a Wi-Fi it has joined."""
        s = await jobs.state("10.43.0.23")
        assert [(d["name"], d["say"]) for d in s["devices"]] == [("USB Wi-Fi adapter", "Hotspot, 2.4 GHz, 3 joined"), ("The Pi's own Wi-Fi", "Internet, on Home")]
        assert s["hotspot"] == {"on": True, "name": "PiPrompter-Shoot", "address": "10.43.0.1"} and s["here"] == "usb"
        assert s["cable"] == {"in": False, "say": "Not plugged in"} and s["saved"] == ["Home"] and not s["missing"]

    async def test_a_cable(self, pi, jobs):
        """Shown while it is in. The USB plug to a computer is not one."""
        pi.cable = "192.168.1.9"
        assert (await jobs.state())["cable"] == {"in": True, "say": "Plugged in"}

    async def test_how_to_join(self, jobs):
        """The name, the password as it is typed, and where the remote is."""
        assert await jobs.join_facts() == {"name": "PiPrompter-Shoot", "password": "long:word", "address": "10.43.0.1"}

    async def test_only_on_the_pi(self, tmp_path):
        """Windows and Mac choose their own networks."""
        s = await NetJobs(WiFi(available=False), None, tmp_path / "n").state()
        assert not s["available"]


class TestWhatWouldChange:
    """Said before anything is done."""

    async def test_a_swap(self, jobs):
        """Both devices, who drops off, and that it comes back by itself."""
        p = await jobs.plan({"device": "usb", "job": NET}, screen=True)
        assert p["title"] == "Swap the two round?" and p["allowed"]
        assert p["changes"] == [{"name": "USB Wi-Fi adapter", "was": "Hotspot", "to": "Internet"}, {"name": "The Pi's own Wi-Fi", "was": "Internet", "to": "Hotspot"}]
        assert p["warnings"][0] == {"text": "The 3 devices on the hotspot will drop off for a moment.", "bad": True}

    async def test_the_phone_that_asks_is_told_about_itself(self, jobs):
        """It is on the hotspot that is about to end."""
        p = await jobs.plan({"device": "usb", "job": OFF}, "10.43.0.23")
        said = [w["text"] for w in p["warnings"]]
        assert p["title"] == "Turn the hotspot off?" and p["drops"] and said[0] == "The device you're holding is on the hotspot, so it will be cut off."
        assert said[1] == "To get back in, join Home and open http://192.168.1.50:8000/remote."

    async def test_a_phone_on_the_wifi_is_told_too(self, jobs):
        """The device it comes in by is about to do something else."""
        p = await jobs.plan({"device": "own", "job": OFF}, "192.168.1.20")
        assert p["drops"] and any("reaches the Pi over Home" in w["text"] for w in p["warnings"])

    async def test_everything_off_only_on_the_prompters_own_screen(self, pi, jobs):
        """Nobody could turn it on again from anywhere else."""
        pi.on["wlan0"] = ""
        assert not (await jobs.plan({"device": "usb", "job": OFF}, "10.43.0.23"))["allowed"]
        with pytest.raises(WiFiError, match="own screen"):
            await jobs.attempt({"device": "usb", "job": OFF}, "10.43.0.23")
        assert pi.on["wlan1"] == "Shoot"
        await change(jobs, device="usb", job=OFF)
        assert pi.on == {"wlan0": "", "wlan1": ""} and pi.entries["Shoot"]["connection.autoconnect"] == "no"

    async def test_5_ghz_and_older_cameras(self, jobs):
        """The A7 III can't see it."""
        p = await jobs.plan({"band": "5"}, screen=True)
        assert p["changes"] == [{"name": "Hotspot", "was": "2.4 GHz", "to": "5 GHz"}] and any("A7 III" in w["text"] for w in p["warnings"])

    async def test_a_network_with_no_password_yet(self, jobs):
        """Is joined first, where it can be typed."""
        with pytest.raises(WiFiError, match="password"):
            await jobs.plan({"wifi": "Venue"})


class TestChangingIt:
    """Tried, then kept or gone back from."""

    async def test_a_swap_keeps_the_name_and_password(self, pi, jobs):
        """The same entry on the other device, found by what the device was made with, as numbers can swap at a restart."""
        await change(jobs, device="usb", job=NET)
        assert pi.on == {"wlan0": "Shoot", "wlan1": "Home"} and jobs.phase == "try" and jobs.left() == 120
        e = pi.entries["Shoot"]
        assert (e["802-11-wireless.ssid"], e["802-11-wireless-security.psk"]) == ("PiPrompter-Shoot", "long:word")
        assert (e["802-11-wireless.mac-address"], e["connection.interface-name"], e["connection.autoconnect-priority"]) == ("AA:00", "", "100")
        assert pi.entries[HOTSPOT]["connection.autoconnect"] == "no"            # no second one after a restart
        jobs.keep()
        jobs.test_clock[0] += 500
        await jobs.tick()
        assert jobs.phase == "" and await doing(jobs) == {"usb": NET, "own": HOT} and jobs.kept["jobs"] == {"usb": NET, "own": HOT}

    async def test_nobody_keeps_it(self, pi, jobs):
        """After two minutes all is as it was, the saved entries too."""
        before = json.loads(json.dumps(pi.entries))
        await change(jobs, device="usb", job=NET)
        jobs.test_clock[0] += 119
        await jobs.tick()
        assert jobs.phase == "try"
        jobs.test_clock[0] += 1
        await jobs.tick()
        await jobs._task
        assert pi.on == {"wlan0": "Home", "wlan1": "Shoot"} and pi.entries == before and jobs.note.startswith("Nobody pressed Keep it")
        assert jobs.phase == "" and not jobs.kept and "undo" not in json.loads(jobs.notes.read_text())

    async def test_not_in_the_middle_of_a_take(self, pi, jobs):
        """Somebody records on it: it works, and is left until they stop."""
        await change(jobs, device="usb", job=NET)
        jobs.busy = lambda: "Not while you're recording. Stop first"
        jobs.test_clock[0] += 500
        await jobs.tick()
        assert jobs.phase == "try"
        with pytest.raises(WiFiError):
            await jobs.attempt({"band": "5"}, screen=True)

    async def test_go_back(self, pi, jobs):
        """At once, when it is asked for."""
        await change(jobs, band="5")
        assert pi.entries["Shoot"]["802-11-wireless.band"] == "a" and pi.entries["Shoot"]["802-11-wireless.channel"] == "36"
        await jobs.back()
        await jobs._task
        assert pi.entries["Shoot"]["802-11-wireless.band"] == "bg" and pi.on["wlan1"] == "Shoot" and jobs.note == "Back to how it was."

    async def test_off_and_on_again_is_the_same_hotspot(self, pi, jobs):
        """With two saved ones, the one that was on: the cameras know that name. Going back finds it too."""
        await change(jobs, device="usb", job=OFF)
        await jobs.back()
        await jobs._task
        assert pi.on["wlan1"] == "Shoot"
        await change(jobs, device="usb", job=OFF)
        jobs.keep()
        await change(jobs, device="usb", job=HOT)
        assert pi.on["wlan1"] == "Shoot"

    async def test_one_that_fails_goes_back_by_itself(self, pi, jobs):
        """The Pi's own chip won't run the hotspot: nobody has to wait two minutes for that."""
        pi.fails = {("Shoot", "wlan0")}
        await change(jobs, device="usb", job=NET)
        assert pi.on == {"wlan0": "Home", "wlan1": "Shoot"} and jobs.phase == "" and not jobs.wifi.busy
        assert jobs.note == "That didn't work (the hotspot couldn't be started), so it went back to how it was."

    async def test_a_restart_before_keep(self, pi, jobs, tmp_path):
        """What to go back to is on the drive."""
        await change(jobs, device="usb", job=NET)
        again = make(pi, tmp_path)
        await again.start()
        assert pi.on == {"wlan0": "Home", "wlan1": "Shoot"} and again.phase == "" and "restarted" in again.note

    async def test_a_network_saved_for_the_other_device(self, pi, jobs):
        """It is copied for this one, with its password."""
        pi.entries["Home"].update({"802-11-wireless.mac-address": "AA:00", "802-11-wireless-security.psk": "secret"})
        await change(jobs, device="usb", job=NET)
        copy = pi.entries[pi.on["wlan1"]]
        assert copy["802-11-wireless.ssid"] == "Home" and copy["802-11-wireless.mac-address"] == "AA:01" and copy["802-11-wireless-security.psk"] == "secret"

    async def test_no_hotspot_saved_yet(self, pi, jobs):
        """One is made, with a password of its own."""
        del pi.entries["Shoot"], pi.entries[HOTSPOT]
        pi.on["wlan1"] = ""
        await change(jobs, device="usb", job=HOT)
        made = pi.entries[HOTSPOT]
        assert pi.on["wlan1"] == HOTSPOT and made["802-11-wireless.ssid"] == "PiPrompter" and len(made["802-11-wireless-security.psk"]) >= 12

    async def test_the_adapter_that_was_a_standby(self, pi, jobs):
        """At home both are on the Wi-Fi. The other one can be the one used without either leaving it."""
        pi.on = {"wlan0": "Home", "wlan1": "Home"}
        assert await doing(jobs) == {"usb": SPARE, "own": NET}
        await change(jobs, device="usb", job=NET)
        assert ("device", "modify", "wlan1", "ipv4.route-metric", "50") in pi.calls and not any("disconnect" in c for c in pi.calls)

    async def test_a_pi_with_only_its_own(self, pi, jobs):
        """The hotspot switch, as it has always been, and back."""
        del pi.on["wlan1"], pi.entries["Shoot"]
        p = await jobs.plan({"device": "own", "job": HOT}, screen=True)
        assert p["title"] == "Turn the hotspot on?" and any("Uploads" in w["text"] for w in p["warnings"])
        await change(jobs, device="own", job=HOT)
        assert pi.on == {"wlan0": HOTSPOT}
        jobs.keep()
        await change(jobs, device="own", job=NET)
        assert pi.on == {"wlan0": "Home"}
        assert (pi.entries[HOTSPOT]["connection.autoconnect"], pi.entries[HOTSPOT]["connection.autoconnect-priority"]) == ("yes", "-10")


class TestWhatTheRealPiDoes:
    """Seen on it while its hotspot was set up by hand, 29 Dec 2026."""

    async def test_a_second_hotspot_that_started_by_itself(self, pi, jobs):
        """With no known Wi-Fi in range the Pi's own chip runs its old one beside the adapter's. The cameras' one is the hotspot."""
        pi.on["wlan0"] = HOTSPOT
        s = await jobs.state()
        assert [d["job"] for d in s["devices"]] == [HOT, OFF] and s["devices"][1]["say"].startswith("A second hotspot") and s["hotspot"]["name"] == "PiPrompter-Shoot"
        await change(jobs, device="own", job=HOT)
        assert pi.on["wlan0"] == "Shoot"            # with the name and password the cameras know

    async def test_an_entry_tied_to_an_adapter_that_is_gone(self, pi, jobs):
        """The travel router's was, to an older adapter: neither device could have joined it."""
        pi.entries["Travel"] = pi.entry("Travel", mac="AA:99", psk="router")
        await change(jobs, wifi="Travel")
        now = pi.entries[pi.on["wlan0"]]
        assert now["802-11-wireless.ssid"] == "Travel" and now["802-11-wireless-security.psk"] == "router" and pi.on["wlan1"] == "Shoot"

    async def test_both_on_one_band_is_said(self, pi, jobs):
        """The internet fell to under 1 Mbit/s with both on 2.4 GHz. Said on the page, and before a change that would do it."""
        assert (await jobs.state())["clash"] == ""
        assert any("will both be on 5 GHz" in w["text"] for w in (await jobs.plan({"band": "5"}))["warnings"])
        pi.freq = "2437 MHz"
        assert "both on 2.4 GHz" in (await jobs.state())["clash"]
        assert not any("both" in w["text"] for w in (await jobs.plan({"band": "5"}))["warnings"])

    async def test_the_internet_keeps_off_the_hotspots_band(self, pi, jobs):
        """A network saved for each band is joined on the other one, whichever is usually first."""
        pi.entries.update({"T24": pi.entry("Travel", band="bg", priority="20"), "T5": pi.entry("Travel", band="a", priority="10")})
        await change(jobs, wifi="Travel")
        assert pi.on["wlan0"] == "T5"

    async def test_the_hotspot_is_never_told_to_scan(self, pi, jobs):
        """Under any name: looking for networks would take the cameras off it."""
        await jobs.wifi.scan()
        await jobs.wifi._automatic(device="wlan0")
        looks = [c for c in pi.calls if "rescan" in c or c[-2:] == ("--rescan", "yes")]
        assert looks and all("wlan0" in c for c in looks)

    async def test_joining_never_takes_the_hotspot_down(self, pi, jobs):
        """Whatever its entry is called, and also when the network can't be joined."""
        pi.on["wlan0"] = ""
        pi.fails = {("Home", "wlan0")}
        await jobs.wifi._join("Home", "", False)
        assert pi.on["wlan1"] == "Shoot" and not jobs.wifi.last_result["ok"]
        assert not any("up" in c and HOTSPOT in c for c in pi.calls)


class TestAnAdapterThatComesOut:
    """It ran the hotspot, and somebody pulled it."""

    async def test_it_is_said_and_it_comes_back(self, pi, jobs):
        """The hotspot starts again on it once it is in."""
        await change(jobs, device="usb", job=NET)
        jobs.keep()
        await change(jobs, device="usb", job=HOT)
        jobs.keep()
        del pi.on["wlan1"]
        assert (await jobs.state())["missing"] and not await jobs.mend()
        pi.on.update(wlan1="", wlan0=HOTSPOT)        # and the Pi's own chip started its old one meanwhile
        assert await jobs.mend() and pi.on["wlan1"] == "Shoot" and not (await jobs.state())["missing"]

    async def test_nothing_is_mended_that_nobody_chose(self, pi, jobs):
        """Before the page is used, all of it is as it was."""
        pi.on["wlan1"] = ""
        assert not await jobs.mend() and pi.on["wlan1"] == ""


class TestUploadingOnTheAdapter:
    """After filming the faster one takes the internet, and gives it back."""

    async def test_there_and_back(self, pi, jobs):
        """Not while clips are still coming in, and not back between two uploads."""
        assert not await jobs.uploads(True, True) and not await jobs.uploads(False, False)
        assert await jobs.uploads(True, False) and pi.on == {"wlan0": "Shoot", "wlan1": "Home"}
        assert (await jobs.state())["lent"] and "undo" not in jobs.data
        assert not await jobs.uploads(False, False) and not await jobs.uploads(True, False) and not await jobs.uploads(False, False) and not await jobs.uploads(False, False)
        assert await jobs.uploads(False, False) and pi.on == {"wlan0": "Home", "wlan1": "Shoot"} and not (await jobs.state())["lent"]

    async def test_switched_off(self, pi, jobs):
        """Then it stays as it is, also after a restart."""
        jobs.lend(False)
        assert not await jobs.uploads(True, False) and pi.on["wlan1"] == "Shoot" and not json.loads(jobs.notes.read_text())["after"]

    async def test_it_does_not_work_there(self, pi, jobs):
        """The adapter can't join: all stays as it was, and it isn't tried over and over."""
        pi.fails = {("Home", "wlan1")}
        assert not await jobs.uploads(True, False) and pi.on == {"wlan0": "Home", "wlan1": "Shoot"}
        pi.calls.clear()
        assert not await jobs.uploads(True, False) and not pi.calls

    async def test_the_upload_stops_for_it(self, pi, jobs):
        """It is told before the network goes."""
        seen = []

        async def pause():
            seen.append(dict(pi.on))
        jobs.pause = pause
        await jobs.uploads(True, False)
        assert seen == [{"wlan0": "Home", "wlan1": "Shoot"}]


class TestJoiningANetworkByHand:
    """The Wi-Fi settings use the device that was chosen for the internet."""

    async def test_not_with_the_one_that_is_the_hotspot(self, pi, jobs):
        """With the internet off, a network is joined with the other device and the hotspot stays."""
        pi.on = {"wlan0": "", "wlan1": "Shoot"}
        await jobs.wifi._join("Home", "", False)
        assert pi.on == {"wlan0": "Home", "wlan1": "Shoot"} and jobs.wifi.last_result["ok"]

    async def test_the_hotspot_is_not_a_saved_network(self, jobs):
        """It can't be forgotten or joined from the list."""
        assert await jobs.wifi.saved() == ["Home"] and (await jobs.wifi.status())["hotspotOn"]


class TestInTheServer:
    """What the pages ask, and who may."""

    def server(self, tmp_path):
        from autocue.server import WebServer
        return WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"), media_dir=str(tmp_path / "m"))

    async def test_the_routes(self, tmp_path):
        """All there, and a wrong press is answered in words."""
        srv = self.server(tmp_path)
        paths = {r.resource.canonical for r in srv.app.router.routes()}
        assert {"/network", *("/network/" + d for d in ("plan", "try", "keep", "back", "after", "join"))} <= paths

        async def body():
            return {}
        got = await srv._handle_network_do(SimpleNamespace(json=body, path="/network/keep", remote="10.43.0.2", url=SimpleNamespace(host="x"), transport=None))
        assert got.status == 400 and "nothing to keep" in got.text.lower()

    def test_left_alone_while_recording(self, tmp_path):
        """Cameras are on that hotspot."""
        srv = self.server(tmp_path)
        assert srv._network_busy() == ""
        srv.is_prompting = True
        assert "recording" in srv._network_busy()

    def test_a_pause_between_two_set_ups_is_not_the_end(self, tmp_path):
        """The adapter stays the hotspot until nobody has been at the controls for ten minutes."""
        import time
        srv = self.server(tmp_path)
        srv.last_activity = time.monotonic() - 300
        assert srv.wifi_quiet() and not srv._filming_over()
        srv.last_activity -= 400
        assert srv._filming_over()

    def test_an_upload_waits_for_the_change(self, tmp_path):
        """It is held while the network changes, and then goes on."""
        srv = self.server(tmp_path)
        job = {"stamp": "s", "facts": {}, "stages": {"deliver": {"state": "waiting", "asked": True}}}
        assert not srv.pipeline.held(job)
        srv.network.phase = "doing"
        assert srv.pipeline.held(job)

