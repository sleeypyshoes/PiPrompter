"""Rolling cameras with the prompter: the Sony Bluetooth backend against a fake camera."""

import asyncio
import json

import pytest

from autocue import recorder
from autocue.server import WebServer


class FakeCamera:
    """A camera's link: record toggles, and the camera says what it is doing."""

    def __init__(self, address, recording=False, deaf=False, reachable=True, announce=False):
        self.address, self.recording = address, recording
        self.deaf, self.reachable, self.announce = deaf, reachable, announce
        self.written: list[bytes] = []
        self.on_status = self.on_drop = None

    async def connect(self, on_status, on_drop):
        if not self.reachable:
            raise OSError("not in range")
        self.on_status, self.on_drop = on_status, on_drop
        if self.announce:
            self.say()

    def say(self):
        self.on_status(bytes([0x02, 0xD5, 0x20 if self.recording else 0x00]))

    async def write(self, data):
        self.written.append(bytes(data))
        if data == recorder.RECORD_UP and not self.deaf:     # acts on the release
            self.recording = not self.recording
            self.say()

    async def disconnect(self):
        self.on_status = None

    def drop(self):
        self.on_drop()


def rig(*cameras, **kwargs):
    links = {c.address: c for c in cameras}
    log: list[tuple[str, str]] = []
    changes: list[int] = []

    async def changed():
        changes.append(1)
    rec = recorder.SonyBle([{"name": "ABC"[i], "address": c.address} for i, c in enumerate(cameras)],
                           lambda name, event: log.append((name, event)), changed,
                           link=lambda address: links[address], **kwargs)
    rec.confirm, rec.retry = 0.2, 0.02
    return rec, log


async def settle():
    for _ in range(6):
        await asyncio.sleep(0.01)


ONE, TWO = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"


class TestSonyProtocol:
    def test_status_notifications(self):
        """Only the recording notification is read, and only as the camera gives it."""
        assert recorder.parse_status(bytes([0x02, 0xD5, 0x20])) is True
        assert recorder.parse_status(bytes([0x02, 0xD5, 0x00])) is False
        assert recorder.parse_status(bytes([0x02, 0x3F, 0x20])) is None      # focus
        assert recorder.parse_status(b"") is None

    def test_advertisement(self):
        """A Sony camera's advertisement gives its model code and whether it is open to pairing."""
        open_ = bytes([0x03, 0x00, 0x64, 0x00, 0x45, 0x31, 0x22, 0xEF, 0x00])
        shut = bytes([0x03, 0x00, 0x64, 0x00, 0x45, 0x31, 0x22, 0xAF, 0x00])
        assert recorder.parse_advert(open_) == {"model": "E1", "pairing": True}
        assert recorder.parse_advert(shut)["pairing"] is False
        assert recorder.parse_advert(bytes([0x01, 0x00, 0x64, 0x00, 0x45, 0x31])) is None    # not a camera
        assert recorder.parse_advert(bytes([0x03, 0x00, 0x64, 0x00, 0x45, 0x31]))["pairing"] is None

    def test_off_does_nothing(self):
        off = recorder.make({"backend": "nonsense"}, lambda *_: None, None)
        assert off.name == "off" and off.state()["recording"] is False


class TestRolling:
    async def test_roll_and_cut_go_by_what_the_camera_says(self):
        a, b = FakeCamera(ONE), FakeCamera(TWO)
        rec, log = rig(a, b)
        await rec.connect()
        await settle()
        assert rec.state()["recording"] is False and all(c["connected"] for c in rec.state()["cameras"])
        assert await rec.roll() == []
        assert a.recording and b.recording and rec.state()["recording"] is True
        assert a.written == [recorder.RECORD_DOWN, recorder.RECORD_UP]
        assert [e for n, e in log if n == "A"] == ["connected", "roll_sent", "recording"]
        assert await rec.cut() == []
        assert not a.recording and rec.state()["recording"] is False
        assert [e for n, e in log if n == "A"][-2:] == ["stop_sent", "stopped"]
        await rec.close()

    async def test_a_camera_that_does_not_confirm_is_named(self):
        a, b = FakeCamera(ONE), FakeCamera(TWO, deaf=True)
        rec, _ = rig(a, b)
        await rec.connect()
        await settle()
        assert await rec.roll() == ["B"]
        state = rec.state()
        assert state["recording"] is False and state["rolling"] == 1         # no REC unless every camera says so
        assert state["cameras"][1]["error"] == "did not start recording"
        await rec.close()

    async def test_a_camera_already_recording_is_not_stopped_by_the_roll(self):
        """Record is a toggle: a camera that says it is rolling is left alone."""
        a = FakeCamera(ONE, recording=True, announce=True)
        rec, _ = rig(a)
        await rec.connect()
        await settle()
        assert await rec.roll() == [] and a.written == [] and a.recording
        await rec.close()

    async def test_a_camera_rolling_unannounced_is_put_right(self):
        """It was rolling but had not said: the press stops it, it says so, and a second press starts it."""
        a = FakeCamera(ONE, recording=True)
        rec, log = rig(a)
        await rec.connect()
        await settle()
        assert await rec.roll() == [] and a.recording
        assert [e for _, e in log] == ["connected", "roll_sent", "stopped", "roll_sent", "recording"]
        await rec.close()

    async def test_cut_never_presses_a_camera_that_has_not_said_it_is_recording(self):
        a = FakeCamera(ONE)
        rec, _ = rig(a)
        await rec.connect()
        await settle()
        assert await rec.cut() == [] and a.written == [] and not a.recording
        await rec.close()

    async def test_a_dropped_camera_comes_back_without_a_blind_press(self):
        a = FakeCamera(ONE)
        rec, log = rig(a)
        await rec.connect()
        await settle()
        await rec.roll()
        sent = len(a.written)
        a.drop()
        await settle()
        await asyncio.sleep(0.1)
        await settle()
        camera = rec.state()["cameras"][0]
        assert camera["connected"] and camera["recording"] is None           # back, state unknown
        assert len(a.written) == sent and ("A", "disconnected") in log
        await rec.close()

    async def test_an_unreachable_camera_is_reported_and_retried(self):
        a = FakeCamera(ONE, reachable=False)
        rec, _ = rig(a)
        await rec.connect()
        await settle()
        assert rec.state()["cameras"][0]["error"] == "not in range"
        assert await rec.roll() == ["A"]
        a.reachable = True
        await asyncio.sleep(0.1)
        assert rec.state()["cameras"][0]["connected"]
        await rec.close()

    async def test_the_single_press(self):
        a = FakeCamera(ONE)
        rec, _ = rig(a, press="single")
        await rec.connect()
        await settle()
        await rec.roll()
        assert a.written == [recorder.RECORD_UP] and a.recording
        await rec.close()


class Request:
    def __init__(self, body=None):
        self.body = body

    async def json(self):
        if self.body is None:
            raise ValueError("no body")
        return self.body


@pytest.fixture
def server(tmp_path, monkeypatch):
    saved: dict = {}
    monkeypatch.setattr("autocue.server.load_config", lambda: json.loads(json.dumps(saved)))
    monkeypatch.setattr("autocue.server.save_config", lambda config: saved.update(json.loads(json.dumps(config))) or True)
    srv = WebServer(samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))
    sent: list[dict] = []

    async def capture(message):
        sent.append(message)
    srv.broadcast = capture
    srv.sent, srv.saved = sent, saved
    srv.cameras = {}

    def link(address):
        return srv.cameras.setdefault(address, FakeCamera(address))
    srv.recorder_link = link
    paired: list[str] = []

    async def pair(address):
        paired.append(address)
        return (True, "") if address != TWO else (False, "The camera was not seen. Is it showing its pairing screen?")

    async def forget(address):
        paired.remove(address)
    srv.recorder_pair, srv.recorder_forget, srv.paired = pair, forget, paired
    return srv


def body(response):
    return json.loads(response.body)


class TestServer:
    async def test_off_by_default(self, server):
        state = body(await server._handle_recorder(None))
        assert state["backend"] == "off" and state["cameras"] == []
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        await server._on_stop_prompting_message(None, {})
        await server._recorder_task
        assert not [m for m in server.sent if m["type"] == "recorder_warning"]

    async def test_pair_roll_with_the_prompter_and_keep_the_times(self, server):
        response = await server._handle_recorder_pair(Request({"address": ONE.lower()}))
        state = body(response)
        assert state["backend"] == "sony_ble" and [c["name"] for c in state["cameras"]] == ["A"]
        assert server.saved["recorder"]["cameras"] == [{"name": "A", "address": ONE}]
        assert server.saved["line_check"]["keep_audio"] is True              # the clips are synced by the takes' sound
        await settle()
        # A failed pairing says why and adds nothing
        failed = await server._handle_recorder_pair(Request({"address": TWO}))
        assert failed.status == 502 and "pairing screen" in body(failed)["error"]
        assert len(server.saved["recorder"]["cameras"]) == 1
        assert (await server._handle_recorder_pair(Request({"address": "rm -rf"}))).status == 400
        # Rename it
        await server._handle_recorder_save(Request({"address": ONE, "name": "Wide"}))
        await settle()
        camera = server.cameras[ONE]
        # Start rolls, Stop cuts
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        await server._recorder_task
        assert camera.recording
        assert [m for m in server.sent if m["type"] == "recorder_state"][-1]["recording"] is True
        check = server.line_check
        sentence = check.sentences[0]
        check.on_position(sentence.first_raw)
        check.on_position(sentence.last_raw + 1)
        await check.tick(None, flush=True)
        await server._on_stop_prompting_message(None, {})
        await server._recorder_task
        assert not camera.recording
        about = json.loads((check.out_dir / f"session_{check.stamp}.json").read_text(encoding="utf-8"))
        assert about["version"] == 1 and about["recorder"] == "sony_ble"
        assert about["cameras"] == [{"name": "Wide", "address": ONE}]
        assert [e["event"] for e in about["events"] if e["event"] != "connected"] == [
            "roll_sent", "recording", "stop_sent", "stopped"]
        assert all(e["camera"] == "Wide" and e["t"] > 1e9 for e in about["events"] if e["event"] != "connected")
        assert about["files"]["lines"] == check.file.name
        # The times come back with the recording
        stamp = check.stamp
        check.close()
        assert check.events == [] and check.adopt(stamp) and len(check.events) >= 4
        # Not while prompting
        server.is_prompting = True
        assert (await server._handle_recorder_forget(Request({"address": ONE}))).status == 409
        server.is_prompting = False
        state = body(await server._handle_recorder_forget(Request({"address": ONE})))
        assert state["cameras"] == [] and server.paired == [TWO]
        await server.recorder.close()

    async def test_a_camera_that_does_not_roll_is_warned_of_by_name(self, server):
        server.cameras[ONE] = FakeCamera(ONE, deaf=True)
        await server._handle_recorder_pair(Request({"address": ONE}))
        server.recorder.confirm = 0.1
        await settle()
        await server._on_script_message(None, {"text": "One two three."})
        await server._on_start_prompting_message(None, {})
        await server._recorder_task
        warning = [m for m in server.sent if m["type"] == "recorder_warning"][-1]
        assert warning["message"] == "Camera A is not recording" and server.is_prompting
        await server.recorder.close()

    async def test_three_cameras_at_most(self, server):
        for n in (1, 3, 4):
            await server._handle_recorder_pair(Request({"address": f"AA:BB:CC:DD:EE:0{n}"}))
        names = [c["name"] for c in server.saved["recorder"]["cameras"]]
        assert names == ["A", "B", "C"]
        assert (await server._handle_recorder_pair(Request({"address": "AA:BB:CC:DD:EE:05"}))).status == 400
        await server.recorder.close()

    async def test_the_screens_show_cameras_and_rec(self, server):
        remote = (await server._handle_remote(None)).text
        for piece in ('id="cam-backend"', 'id="cam-scan"', 'id="rec-pill"', "/recorder/pair", "recorder_warning"):
            assert piece in remote, piece
        prompter = (await server._handle_index(None)).text
        assert 'id="rec-badge"' in prompter and "recorder_state" in prompter
