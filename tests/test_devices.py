"""
Controllers, keyboards, clickers, pedals and headsets: what is connected
now, and pairing over Bluetooth from the menu. And the start screen's
way to recordings already made.
"""

from pathlib import Path

from autocue import devices
from autocue.devices import Bluetooth
from tests.test_recorder import Request, body
from tests.test_recorder import server as server  # noqa: F401 - the fixture

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html"

# As the Pi has it with an Xbox pad on a cable, a keyboard, a clicker and a mouse
PROC = """I: Bus=0000 Vendor=0000 Product=0000 Version=0000
N: Name="vc4-hdmi-0"
H: Handlers=kbd event0
B: KEY=10000 0 0 0 0

I: Bus=0003 Vendor=0d8c Product=0147 Version=0100
N: Name="C-Media Electronics Inc. USB Advanced Audio Device"
H: Handlers=kbd event4
B: KEY=1000000000 e000000000000 0

I: Bus=0003 Vendor=045e Product=02ea Version=0517
N: Name="Microsoft X-Box One S pad"
H: Handlers=event5 js0
B: KEY=7cdb000000000000 0 0 0 0

I: Bus=0003 Vendor=046d Product=c31c Version=0110
N: Name="Logitech USB Keyboard"
H: Handlers=sysrq kbd leds event6
B: KEY=1000000000007 ff9f207ac14057ff febeffdfffefffff fffffffffffffffe

I: Bus=0005 Vendor=2717 Product=0040 Version=0001
N: Name="Presenter R400"
H: Handlers=sysrq kbd event7
B: KEY=1000000000007 ff800000000007ff febeffdff3cfffff fffffffffffffffe

I: Bus=0003 Vendor=046d Product=c077 Version=0111
N: Name="Logitech USB Optical Mouse"
H: Handlers=mouse0 event8
B: KEY=ff0000 0 0 0 0
"""


def page() -> str:
    return PAGE.read_text(encoding="utf-8")


class TestWhatIsConnectedNow:
    def test_controllers_keyboards_clickers_and_mice_are_listed(self):
        assert devices.inputs(PROC) == [
            {"name": "Microsoft X-Box One S pad", "kind": "Game controller"},
            {"name": "Logitech USB Keyboard", "kind": "Keyboard, clicker or pedal"},
            {"name": "Presenter R400", "kind": "Keyboard, clicker or pedal"},
            {"name": "Logitech USB Optical Mouse", "kind": "Mouse"}]

    def test_the_screens_own_buttons_and_a_sound_cards_keys_are_not(self):
        names = [d["name"] for d in devices.inputs(PROC)]
        assert "vc4-hdmi-0" not in names and not any("Audio" in n for n in names)

    def test_nothing_there_and_not_on_a_pi(self, monkeypatch, tmp_path):
        assert devices.inputs("") == []
        monkeypatch.setattr(devices, "INPUTS", tmp_path / "none")
        assert devices.inputs() == []


class FakeCtl(Bluetooth):
    """bluetoothctl's answers, without it."""

    def __init__(self):
        super().__init__()
        self.asked = []
        self.paired_now = {"02:00:00:00:00:12": "Xbox Wireless Controller", "02:00:00:00:00:13": "ILCE-7M3"}
        self.seen = {**self.paired_now, "11:22:33:44:55:66": "AirTurn DUO", "02:00:00:00:00:16": "46-09-41-38-A3-19",
                     "02:00:00:00:00:15": "[TV] Samsung 7 Series (43)", "02:00:00:00:00:14": "ATH-M50xBT2"}
        self.icons = {"02:00:00:00:00:12": "input-gaming", "02:00:00:00:00:13": "camera-photo",
                      "11:22:33:44:55:66": "input-keyboard", "02:00:00:00:00:15": "video-display", "02:00:00:00:00:14": "audio-headset"}
        self.connected = set()
        self.fail = ""

    def available(self):
        return True

    async def _ask(self, *args, wait=20.0):
        self.asked.append(args)
        if args[0] == "devices":
            which = self.paired_now if args[1:] == ("Paired",) else \
                {a: n for a, n in self.seen.items() if a in self.connected} if args[1:] == ("Connected",) else self.seen
            return 0, "".join(f"Device {a} {n}\n" for a, n in which.items())
        if args[0] == "info":
            return 0, f"Device {args[1]}\n\tName: x\n" + (f"\tIcon: {self.icons[args[1]]}\n" if args[1] in self.icons else "")
        if args[0] == "pair":
            if self.fail:
                return 1, self.fail
            self.paired_now[args[1]] = self.seen[args[1]]
        if args[0] == "connect":
            self.connected.add(args[1])
        if args[0] == "remove":
            self.paired_now.pop(args[1], None)
        return 0, "ok"


class TestBluetooth:
    async def test_what_is_paired_leaves_the_cameras_out(self):
        """The cameras are paired in their own place: here it is what the prompter is worked by."""
        ctl = FakeCtl()
        assert await ctl.paired() == [{"address": "02:00:00:00:00:12", "name": "Xbox Wireless Controller",
                                       "kind": "Game controller", "connected": False}]

    async def test_looking_finds_what_says_what_it_is_and_is_not_paired(self):
        ctl = FakeCtl()
        found = await ctl.scan(seconds=1)
        assert found == [{"address": "11:22:33:44:55:66", "name": "AirTurn DUO", "kind": "Keyboard, clicker or pedal"},
                         {"address": "02:00:00:00:00:14", "name": "ATH-M50xBT2", "kind": "Headset"}]
        assert ("--timeout", "1", "scan", "on") in ctl.asked and ctl.busy == ""

    async def test_pairing_trusts_it_and_connects(self):
        """Trusted, it comes back by itself the next time it is switched on."""
        ctl = FakeCtl()
        assert await ctl.pair("11:22:33:44:55:66") == ""
        assert [a[0] for a in ctl.asked] == ["pair", "trust", "connect"]
        assert {"address": "11:22:33:44:55:66", "name": "AirTurn DUO", "kind": "Keyboard, clicker or pedal",
                "connected": True} in await ctl.paired()

    async def test_what_went_wrong_is_said(self):
        ctl = FakeCtl()
        ctl.fail = "Request passkey\n[agent] Enter passkey (number in 0-999999):\nFailed to pair: org.bluez.Error.AuthenticationFailed"
        assert await ctl.pair("11:22:33:44:55:66") == "It wants a code typed on it, which cannot be done from here"
        # Failing without asking for a code is not a code: it was not in pairing mode, or turned it down
        ctl.fail = "Failed to pair: org.bluez.Error.AuthenticationFailed"
        assert await ctl.pair("11:22:33:44:55:66") == "It did not pair. Is it still in pairing mode (its light flashing quickly)?"
        ctl.fail = "Attempting to pair\nIt took too long"
        assert await ctl.pair("11:22:33:44:55:66") == "It did not answer in time. Is it still in pairing mode?"
        assert [a[0] for a in ctl.asked] == ["pair", "pair", "pair"]


# A stand-in for bluetoothctl run as a session: it answers what it is told on its input as the real one does
SESSION = r"""
import sys
script = sys.argv[1]
agent = False
for line in sys.stdin:
    word = line.split()
    if not word:
        continue
    if word[0] == "agent":
        agent = True
        print("Agent registered", flush=True)
    elif word[0] == "pair":
        print("Attempting to pair with " + word[1], flush=True)
        if script == "confirm":
            print("[agent] Confirm passkey 123456 (yes/no): ", end="", flush=True)
            answer = sys.stdin.readline().strip()
            print("Pairing successful" if agent and answer == "yes" else "Failed to pair: org.bluez.Error.AuthenticationFailed", flush=True)
        elif script == "fail":
            print("Failed to pair: org.bluez.Error.AuthenticationFailed", flush=True)
        elif script == "silent":
            pass
    elif word[0] == "quit":
        break
"""


class TestThePairingSession:
    """Pairing is a session of bluetoothctl's own, so it has an agent to confirm the pairing with."""

    def ctl(self, tmp_path, script):
        import sys
        program = tmp_path / "fake_btctl.py"
        program.write_text(SESSION, encoding="utf-8")
        launcher = tmp_path / ("btctl.cmd" if sys.platform == "win32" else "btctl")
        if sys.platform == "win32":
            launcher.write_text(f'@"{sys.executable}" "{program}" {script}\r\n', encoding="utf-8")
        else:
            launcher.write_text(f'#!/bin/sh\nexec \"{sys.executable}\" \"{program}\" {script}\n', encoding="utf-8")
            launcher.chmod(0o755)
        ctl = Bluetooth()
        ctl.tool = str(launcher)
        return ctl

    async def test_a_controller_that_asks_for_a_confirm_is_paired(self, tmp_path):
        """The Xbox controller asks the Pi to confirm; run as one command bluetoothctl could not, and it failed."""
        code, said = await self.ctl(tmp_path, "confirm")._pair_session("02:00:00:00:00:12", 10)
        assert code == 0 and "Pairing successful" in said

    async def test_a_failure_is_passed_on(self, tmp_path):
        code, said = await self.ctl(tmp_path, "fail")._pair_session("02:00:00:00:00:12", 10)
        assert code == 1 and "Failed to pair" in said

    async def test_one_that_never_answers_is_given_up_on(self, tmp_path):
        code, said = await self.ctl(tmp_path, "silent")._pair_session("02:00:00:00:00:12", 2)
        assert code == 1 and said.endswith("It took too long")

    async def test_pair_goes_through_it(self, tmp_path):
        ctl = self.ctl(tmp_path, "fail")
        assert await ctl.pair("02:00:00:00:00:12") == "It did not pair. Is it still in pairing mode (its light flashing quickly)?"

    async def test_only_a_device_address_is_ever_passed_on(self):
        ctl = FakeCtl()
        for bad in ("", "nope", "11:22:33:44:55:66; reboot", "--help", "11:22:33:44:55"):
            assert await ctl.pair(bad) == "Not a device" and await ctl.forget(bad) == "Not a device"
            assert await ctl.connect(bad) == "Not a device"
        assert ctl.asked == []

    async def test_forgetting(self):
        ctl = FakeCtl()
        assert await ctl.forget("02:00:00:00:00:12") == "" and await ctl.paired() == []


class TestInThePrompter:
    async def test_the_screens_are_told_what_is_there(self, server, monkeypatch):
        server.bluetooth = FakeCtl()
        monkeypatch.setattr("autocue.server.control_devices", lambda: devices.inputs(PROC))
        state = body(await server._handle_devices(None))
        assert state["bluetooth"] is True and state["inputs"][0]["kind"] == "Game controller"
        assert [p["name"] for p in state["paired"]] == ["Xbox Wireless Controller"]

    async def test_looking_pairing_and_forgetting(self, server):
        server.bluetooth = FakeCtl()
        found = body(await server._handle_devices_scan(None))["found"]
        assert [f["name"] for f in found] == ["AirTurn DUO", "ATH-M50xBT2"]
        request = Request({"address": "11:22:33:44:55:66"})
        request.path = "/devices/pair"
        assert "AirTurn DUO" in [p["name"] for p in body(await server._handle_devices_do(request))["paired"]]
        request.path = "/devices/forget"
        assert "AirTurn DUO" not in [p["name"] for p in body(await server._handle_devices_do(request))["paired"]]
        bad = Request({"address": "x"})
        bad.path = "/devices/connect"
        assert (await server._handle_devices_do(bad)).status == 409

    async def test_with_no_bluetooth_it_says_so(self, server):
        server.bluetooth.tool = "no-such-program-anywhere"
        assert body(await server._handle_devices(None))["bluetooth"] is False
        assert (await server._handle_devices_scan(None)).status == 409


class TestTheMenu:
    def test_there_is_a_devices_group(self):
        html = page()
        assert '<button type="button" data-menu="devices">Devices</button>' in html
        assert '<div class="mx-group" id="mx-devices"></div>' in html
        assert "devices: '/devices'" in html and "devices: ['devices', 'sound']" in html

    def test_it_says_what_is_connected_and_whether_this_screen_has_the_controller(self):
        """Plugged in but not working, or not there at all: told apart at a glance."""
        html = page()
        assert "mxCard('devices', 'Connected now'," in html
        assert "'None yet: press a button on it'" in html and "navigator.getGamepads" in html

    def test_bluetooth_devices_are_found_paired_connected_and_forgotten_from_it(self):
        html = page()
        for press, path in (("'dev-scan'", "'/devices/scan'"), ("'dev-pair'", "'/devices/pair'"),
                            ("'dev-connect'", "'/devices/connect'"), ("'dev-forget'", "'/devices/forget'")):
            assert press in html and path in html, press
        assert "if (mxArmed('dev-forget:' + arg, 'devices'))" in html     # asked twice

    def test_the_help_says_what_works_with_no_setting_up(self):
        html = page()
        assert "Clickers and pedals" in html and "Page Up / Page Down or the arrow keys" in html


class TestClickersAndPedals:
    def test_left_and_right_arrows_work_as_up_and_down_do(self):
        """Some clickers and pedals send left and right, not Page Up and Page Down."""
        html = page()
        at = html.index("const KEY_DEFAULT = {")
        keys = html[at:html.index("};", at)]
        assert "back: ['ArrowUp', 'ArrowLeft']," in keys
        assert "on: ['ArrowDown', 'ArrowRight', 'PageDown']," in keys
        assert "again: ['b', 'Backspace', 'PageUp']," in keys


class TestTheController:
    def test_quick_adjustments_only_from_a_controller_laid_out_the_usual_way(self):
        """On one the browser does not know, a trigger at rest reads as a stick held over."""
        html = page()
        at = html.index("function padQuick(")
        assert "if (pad.mapping !== 'standard') continue;" in html[at:html.index("function handleTriggerScroll(", at)]


class TestRecordingsFromTheStartScreen:
    def test_there_is_a_button_for_them(self):
        """In the library, with the scripts (a view of its own): not a group of the menu."""
        html = page()
        assert '<button class="sb-btn" id="sb-library-btn" onclick="standbyScripts(true)">Library</button>' in html
        assert '<button class="sb-btn" data-view="recordings" onclick="scriptView(\'recordings\')">Recordings</button>' in html
        at = html.index("function standbyRecs(open)")
        assert "if (open) scriptViewMode = 'recordings';" in html[at:at + 200]
        assert 'data-menu="recordings"' not in html and "            recordings(d) {" not in html

    def test_each_says_when_it_was_and_can_be_carried_on_with(self):
        html = page()
        at = html.index("function recRow(")
        draw = html[at:html.index("function renderRecs()", at)]
        assert "toLocaleString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })" in draw
        assert 'data-act="open" data-stamp="${r.stamp}">Carry on with this one</button>' in draw
        assert "sendWs({ type: 'open_recording', stamp });" in html
