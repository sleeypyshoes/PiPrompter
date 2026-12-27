"""Rolling cameras with the prompter: the Sony Bluetooth backend against a fake camera."""

import asyncio
import json

from pathlib import Path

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

    async def test_as_many_cameras_as_wanted(self, server):
        """No fixed number, each under the first letter that is free."""
        for n in (1, 3, 4, 5, 6):
            await server._handle_recorder_pair(Request({"address": f"AA:BB:CC:DD:EE:0{n}"}))
        names = [c["name"] for c in server.saved["recorder"]["cameras"]]
        assert names == ["A", "B", "C", "D", "E"]
        assert [c.name for c in server.recorder.cameras] == names
        await server._handle_recorder_forget(Request({"address": "AA:BB:CC:DD:EE:03"}))
        await server._handle_recorder_pair(Request({"address": "AA:BB:CC:DD:EE:07"}))
        assert sorted(c["name"] for c in server.saved["recorder"]["cameras"]) == names
        assert [recorder.letter(i) for i in (0, 25, 26, 27, 52)] == ["A", "Z", "AA", "AB", "BA"]
        await server.recorder.close()

    async def test_the_screens_show_cameras_and_rec(self, server):
        remote = (await server._handle_remote(None)).text
        for piece in ('id="cam-backend"', 'id="cam-scan"', 'id="rec-pill"', "/recorder/pair", "recorder_warning"):
            assert piece in remote, piece
        prompter = (await server._handle_index(None)).text
        assert 'id="rec-badge"' in prompter and "recorder_state" in prompter


# ------------------------------------------------------------------ USB capture

class FakeFfmpeg:
    """ffmpeg as the recorder sees it: what it prints, its file, and q to stop."""

    def __init__(self, args, picture=True):
        self.args, self.returncode = args, None
        self.stderr = asyncio.StreamReader()
        self.stdin = self
        self.typed = b""
        self._gone = asyncio.Event()
        # The preview is read from a pipe: there is no file to stand in for
        piped = str(args[-1]).startswith("pipe:")
        target = Path(args[-1])
        if "matroska" in args:
            self.stderr.feed_data(b"Input #0, video4linux2,v4l2, from '/dev/video0':\n"
                                  b"  Duration: N/A, start: 1796354762.199686, bitrate: 622080 kb/s\n"
                                  b"Input #1, alsa, from 'plughw:CARD=ILCE7M4':\n  Duration: N/A, start: 1796354762.208286\n")
            if picture:
                if not piped:
                    target.write_bytes(b"x" * 200_000)
                self.stderr.feed_data(b"frame=   12 fps=0.0 q=-0.0 size=       0KiB time=00:00:00.48\r")
            else:
                self.stderr.feed_data(b"/dev/video0: Device or resource busy\n")
                self.finish(1)
        else:
            if not piped:
                target.write_bytes(b"mov")
            self.finish(0)

    def write(self, data):
        self.typed += data
        if b"q" in data:
            self.finish(0)

    async def drain(self):
        return None

    def finish(self, code):
        if self.returncode is None:
            self.returncode = code
            self.stderr.feed_eof()
            self._gone.set()

    def kill(self):
        self.finish(-9)

    async def wait(self):
        await self._gone.wait()
        return self.returncode


def usb(tmp_path, found=True, picture=True, free=50e9, sound=True):
    from autocue.recorder import UsbCapture
    log: list[dict] = []
    ran: list[FakeFfmpeg] = []

    async def changed():
        return None

    async def spawn(args):
        ran.append(FakeFfmpeg(args, picture))
        return ran[-1]
    camera = {"video": "/dev/video0", "name": "ILCE-7M4", "sound": "ILCE7M4"} if found else None
    rec = UsbCapture({"megabits": 10, "sound": sound}, lambda name, event, **more: log.append({"camera": name, "event": event, **more}),
                     changed, tmp_path / "clips", find=lambda: camera, spawn=spawn, free=lambda folder: free)
    rec.confirm, rec.log_kept, rec.ran = 1.0, log, ran
    return rec


class TestUsbCapture:
    def test_finds_the_camera_among_the_pis_own_devices(self, tmp_path):
        from autocue.recorder import find_capture
        sys = tmp_path / "class"
        usbdev = tmp_path / "devices" / "usb2" / "2-2"
        for node, name, index, device in (("video10", "bcm2835-codec-decode", "0", tmp_path / "devices" / "soc" / "codec"),
                                          ("video1", "ILCE-7M4", "1", usbdev / "2-2:1.2"),
                                          ("video0", "ILCE-7M4", "0", usbdev / "2-2:1.2")):
            (sys / node / "device").mkdir(parents=True)
            (sys / node / "name").write_text(name + "\n")
            (sys / node / "index").write_text(index + "\n")
            device.mkdir(parents=True, exist_ok=True)
            (sys / node / "device").rmdir()
            try:
                (sys / node / "device").symlink_to(device, target_is_directory=True)
            except OSError:
                pytest.skip("no symlinks here")
        (usbdev / "2-2:1.0" / "sound" / "card4").mkdir(parents=True)
        (usbdev / "2-2:1.0" / "sound" / "card4" / "id").write_text("ILCE7M4\n")
        assert find_capture(sys) == {"video": "/dev/video0", "name": "ILCE-7M4", "sound": "ILCE7M4"}
        assert find_capture(tmp_path / "nothing") is None

    async def test_a_roll_is_a_clip_stamped_by_the_pis_clock(self, tmp_path):
        rec = usb(tmp_path)
        await rec.connect()
        assert await rec.roll() == [] and rec.state()["recording"] is True
        args = rec.ran[0].args
        assert args[args.index("-b:v") + 1] == "10M" and "plughw:CARD=ILCE7M4" in args and "h264_v4l2m2m" in args
        assert args[args.index("-fps_mode") + 1] == "cfr" and args[args.index("-pix_fmt") + 1] == "yuv420p"
        assert await rec.cut() == [] and rec.ran[0].typed == b"q"
        for _ in range(50):
            await asyncio.sleep(0.01)
            if not rec.state()["wrapping"]:
                break
        events = {e["event"]: e for e in rec.log_kept}
        assert events["recording"]["t"] == 1796354762.2          # when ffmpeg said the first frame was taken
        clip = events["clip"]
        assert clip["t"] == 1796354762.2 and clip["file"].startswith("usb_") and clip["file"].endswith(".mov")
        assert [p.name for p in (tmp_path / "clips").iterdir()] == [clip["file"]]     # rewrapped, the raw file gone
        assert rec.state()["cameras"][0] == {"name": "USB", "address": "usb", "connected": True, "recording": False,
                                             "error": "", "device": "ILCE-7M4", "sound": True}
        await rec.close()

    async def test_the_cameras_delay_comes_off_the_stamp(self, tmp_path):
        rec = usb(tmp_path)
        rec.delay = 0.15
        assert await rec.roll() == []
        assert [e["t"] for e in rec.log_kept if e["event"] == "recording"] == [1796354762.05]
        await rec.close()

    async def test_the_cameras_own_sound_is_left_out_unless_asked_for(self, tmp_path):
        rec = usb(tmp_path, sound=False)
        assert await rec.roll() == [] and "alsa" not in rec.ran[0].args and rec.state()["cameras"][0]["sound"] is False
        await rec.close()

    async def test_no_camera_no_picture_or_no_room_is_said_not_shown_as_recording(self, tmp_path):
        rec = usb(tmp_path, found=False)
        assert await rec.roll() == ["USB"] and "No camera on USB" in rec.state()["cameras"][0]["error"]
        rec = usb(tmp_path, picture=False)
        assert await rec.roll() == ["USB"] and rec.state()["recording"] is False
        assert "in use" in rec.state()["cameras"][0]["error"] and not [e for e in rec.log_kept if e["event"] == "recording"]
        rec = usb(tmp_path, free=1e9)
        assert await rec.roll() == ["USB"] and "nearly full" in rec.state()["cameras"][0]["error"] and not rec.ran

    async def test_the_cable_pulled_ends_the_clip_and_keeps_it(self, tmp_path):
        rec = usb(tmp_path)
        assert await rec.roll() == []
        rec.ran[0].finish(1)
        for _ in range(50):
            await asyncio.sleep(0.01)
            if not rec.recording and not rec.wrapping:
                break
        assert rec.state()["recording"] is False and "feed stopped" in rec.state()["cameras"][0]["error"]
        assert [e["event"] for e in rec.log_kept][-2:] == ["stopped", "clip"]
        assert len(list((tmp_path / "clips").glob("usb_*.mov"))) == 1
        assert await rec.cut() == []

    async def test_a_recording_left_by_a_power_cut_is_finished_at_the_next_start(self, tmp_path):
        (tmp_path / "clips").mkdir()
        (tmp_path / "clips" / "usb_2026-12-04_01-00-00.mkv").write_bytes(b"raw")
        rec = usb(tmp_path)
        await rec.connect()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if not rec.wrapping:
                break
        assert [p.name for p in (tmp_path / "clips").iterdir()] == ["usb_2026-12-04_01-00-00.mov"]
        await rec.close()

    async def test_the_prompter_rolls_it_and_the_clip_goes_with_the_recording(self, server, tmp_path):
        ran: list[FakeFfmpeg] = []

        async def spawn(args):
            ran.append(FakeFfmpeg(args))
            return ran[-1]
        server.recorder_usb = {"find": lambda: {"video": "/dev/video0", "name": "ILCE-7M4", "sound": "ILCE7M4"},
                               "spawn": spawn, "free": lambda folder: 50e9}
        state = body(await server._handle_recorder_save(Request({"backend": "usb"})))
        assert state["backend"] == "usb" and state["cameras"][0]["connected"] is True and "usb" in state["backends"]
        assert server.saved["line_check"]["keep_audio"] is True
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        await server._recorder_task
        assert server.recorder.state()["recording"] is True and "alsa" not in ran[0].args      # the picture only, as set
        await server._on_stop_prompting_message(None, {})
        await server._recorder_task
        for _ in range(50):
            await asyncio.sleep(0.01)
            if not server.recorder.state()["wrapping"]:
                break
        clips = server.line_check.state()["clips"]
        assert len(clips) == 1 and clips[0]["camera"] == "USB" and clips[0]["ready"] is True
        name = clips[0]["file"]

        class Asked:
            match_info = {"name": name}
        assert (await server._handle_clip(Asked())).status == 200
        Asked.match_info = {"name": "../config.yaml"}
        assert (await server._handle_clip(Asked())).status == 404
        # Both: the camera's own card over Bluetooth as well, each camera named in the state
        await server._handle_recorder_pair(Request({"address": ONE}))
        state = server.recorder.state()
        assert state["backend"] == "both" and [c["name"] for c in state["cameras"]] == ["A", "USB"]
        await server.recorder.close()


class FakeFeed:
    """ffmpeg sending small JPEGs: two frames, then it waits to be stopped."""

    def __init__(self, args):
        self.args, self.returncode = args, None
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(b"\xff\xd8one\xff\xd9\xff\xd8tw")
        self.stdout.feed_data(b"o\xff\xd9\xff\xd8part")
        self._gone = asyncio.Event()

    def terminate(self):
        self.returncode = 0
        self.stdout.feed_eof()
        self._gone.set()

    kill = terminate

    async def wait(self):
        await self._gone.wait()
        return self.returncode


class TestPreview:
    def feed(self, found=True):
        from autocue.recorder import Preview
        ran: list[FakeFeed] = []

        async def spawn(args):
            ran.append(FakeFeed(args))
            return ran[-1]
        preview = Preview(find=lambda: {"video": "/dev/video0", "name": "ILCE-7M4", "sound": ""} if found else None, spawn=spawn)
        preview.ran = ran
        return preview

    async def test_frames_come_while_somebody_watches_and_stop_when_nobody_does(self):
        preview = self.feed()
        assert preview.latest() is None and not preview.ran       # nobody has asked: the camera is left alone
        preview.want()
        await asyncio.sleep(0.05)
        assert preview.latest() == b"\xff\xd8two\xff\xd9" and preview.ran[0].args[-1] == "pipe:1"
        preview.idle = 0.1
        await asyncio.sleep(0.5)
        assert preview.ran[0].returncode == 0 and preview._task is None
        preview.want()
        await asyncio.sleep(0.05)
        assert len(preview.ran) == 2
        await preview.hold()

    async def test_a_recording_takes_the_camera_and_feeds_the_preview_itself(self, tmp_path):
        preview = self.feed()
        preview.want()
        await asyncio.sleep(0.05)
        rec = usb(tmp_path, sound=False)
        rec.preview = preview
        assert await rec.roll() == []
        assert preview.ran[0].returncode == 0 and preview.held        # let go of before the recording began
        assert rec.ran[0].args[-1] == "pipe:1" and rec.ran[0].args.count("-map") == 2
        preview.want()
        await asyncio.sleep(0.05)
        assert len(preview.ran) == 1                                    # no second reader of the camera
        assert await rec.cut() == []
        await asyncio.sleep(0.05)
        assert not preview.held and len(preview.ran) == 2               # still watched: its own feed again
        await preview.hold()
        await rec.close()

    async def test_the_remote_gets_the_frame_or_the_reason(self, server):
        ran: list[FakeFeed] = []

        async def spawn(args):
            ran.append(FakeFeed(args))
            return ran[-1]
        server.preview.find, server.preview.spawn = (lambda: None), spawn
        assert (await server._handle_preview(None)).status == 503
        await asyncio.sleep(0.05)
        response = await server._handle_preview(None)
        assert response.status == 503 and response.text == "No camera on USB"
        await server.preview.hold()
        server.preview.release()
        server.preview.find = lambda: {"video": "/dev/video0", "name": "ILCE-7M4", "sound": ""}
        server.preview.want()
        await asyncio.sleep(0.05)
        response = await server._handle_preview(None)
        assert response.status == 200 and response.body == b"\xff\xd8two\xff\xd9" and response.content_type == "image/jpeg"
        await server.preview.hold()

    async def test_the_mic_is_passed_on_only_to_those_listening(self, server):
        server.hear(b"\x01\x00" * 10, 16000)                            # nobody listening: nothing kept
        queue: asyncio.Queue = asyncio.Queue(2)
        server.listeners.add(queue)
        for n in range(3):
            server.hear(bytes([n]) * 4, 16000)
        assert [queue.get_nowait(), queue.get_nowait()] == [b"\x01" * 4, b"\x02" * 4]      # the oldest was dropped


class TestACameraThatIsAlreadyLinked:
    """An A7 III links itself to the Pi again once paired, and is then not found by looking: it is reached by its place in BlueZ."""

    def test_where_the_pis_bluetooth_keeps_it(self):
        from autocue import recorder
        assert recorder.bluez_path("02:00:00:00:00:13") == "/org/bluez/hci0/dev_02_00_00_00_00_13"

    def test_it_is_only_tried_on_the_pi(self, monkeypatch):
        from autocue import recorder
        monkeypatch.setattr(recorder.sys, "platform", "win32")
        assert recorder.bluez_device("02:00:00:00:00:13") is None
        pytest.importorskip("bleak")            # the Bluetooth library is only on the Pi
        monkeypatch.setattr(recorder.sys, "platform", "linux")
        known = recorder.bluez_device("02:00:00:00:00:13")
        assert known.address == "02:00:00:00:00:13" and known.details["path"].endswith("dev_02_00_00_00_00_13")


class TestADropToldLate:
    async def test_an_old_connections_drop_does_not_end_the_new_one(self):
        """Each connection has its own flag. The callback used to look the flag up when called, and found the new one."""
        camera = FakeCamera(ONE)
        rec, log = rig(camera)
        await rec.connect()
        await settle()
        first = camera.on_drop
        camera.drop()                          # really gone: it comes back by itself
        for _ in range(20):
            await asyncio.sleep(0.01)
        assert camera.on_drop is not first and rec.cameras[0].connected
        events = len(log)
        first()                                # the old connection says so again, late
        await settle()
        assert rec.cameras[0].connected and len(log) == events
        await rec.close()
