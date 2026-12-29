"""Several people in one room with a microphone each (room.py), and Studio's way to it (/api/room)."""

import asyncio
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest

from autocue import audio, room, wavs
from autocue import server as srv
from autocue.room import Refused, Room, Talker, people_of

RATE = 48000
BOX = "Four Input Box: USB Audio (hw:1,0)"
TWO = [{"name": "Sam", "channel": 1, "camera": "cam-sam"}, {"name": "Alex", "channel": 3, "camera": "cam-alex"}]


class Box:
    """A pretend interface: what sounddevice opens, and says it has."""

    def __init__(self, monkeypatch, inputs=4):
        self.inputs, self.there, self.stream = inputs, True, None
        monkeypatch.setattr(room, "input_devices", self.devices)
        monkeypatch.setattr(srv, "input_devices", self.devices)
        monkeypatch.setattr(audio.sd, "query_devices", lambda *a, **k: {"name": BOX, "max_input_channels": inputs, "default_samplerate": RATE})
        monkeypatch.setattr(audio.sd, "check_input_settings", self.check)
        monkeypatch.setattr(audio.sd, "RawInputStream", self.open)
        monkeypatch.setattr(audio.sd, "_terminate", lambda: None)
        monkeypatch.setattr(audio.sd, "_initialize", lambda: None)

    def devices(self):
        return [{"index": 5, "name": BOX, "channels": self.inputs}] if self.there else []

    def check(self, channels, dtype, **_):
        if channels != self.inputs or dtype != np.float32:
            raise ValueError("only whole, as many interfaces are")

    def open(self, callback, **_):
        self.callback = callback
        self.stream = SimpleNamespace(start=lambda: None, stop=lambda: None, close=lambda: None)
        return self.stream

    def play(self, *levels, blocks=1):
        """Tenths of a second of a steady level on each input."""
        for _ in range(blocks):
            self.callback(np.tile(np.array(levels, dtype=np.float32), (RATE // 10, 1)).tobytes(), RATE // 10, None, None)


@pytest.fixture
def box(monkeypatch):
    yield Box(monkeypatch)
    audio.hold_devices(False)


@pytest.fixture
def two(box):
    r = Room()
    r.open(BOX, TWO, "cam-wide")
    yield r
    r.close()


class TestRecording:
    def test_a_file_each_exactly_in_step(self, two, box, tmp_path):
        """Each person's own input, sample for sample, all beginning with the same block."""
        two.record(str(tmp_path), 1)
        box.play(0.1, 0.9, 0.3, 0.9, blocks=5)
        files = two.stop()
        assert [f["file"] for f in files] == ["Sam mic/Sam mic 1.wav", "Alex mic/Alex mic 1.wav"]
        for f, level in zip(files, (0.1, 0.3), strict=False):
            rate, sound = wavs.read_wav(tmp_path / f["file"])
            assert rate == RATE and len(sound) == RATE // 2 and np.allclose(sound, level, atol=1e-6)
        assert files[0]["started"] == files[1]["started"] and abs(files[0]["started"] - time.time()) < 5

    def test_the_microphones_stay_on_for_the_next_take(self, two, box, tmp_path):
        """And a take never goes over another."""
        for take in (1, 2, 2):
            two.record(str(tmp_path), take)
            box.play(0, 0, 0, 0)
            two.stop()
        assert sorted(p.name for p in (tmp_path / "Sam mic").iterdir()) == ["Sam mic 1.wav", "Sam mic 2 part 2.wav", "Sam mic 2.wav"]

    def test_a_pulled_cable_keeps_what_there_is_and_goes_on_in_a_new_file(self, two, box, tmp_path):
        """The first part is whole, the person is told, and it carries on by itself."""
        two.record(str(tmp_path), 1)
        box.play(0.2, 0, 0.2, 0, blocks=3)
        box.there = False
        later = time.monotonic() + 3
        two.mics.last_callback -= 3
        two.step(later)
        assert "cable" in two.state()["problem"] and two.recording and wavs.wav_seconds(tmp_path / "Sam mic/Sam mic 1.wav") == pytest.approx(0.3)
        two.step(later + 1)
        assert two.mics is None
        box.there = True
        two.step(later + 2.1)
        assert not two.state()["problem"]
        box.play(0.2, 0, 0.2, 0, blocks=2)
        assert [f["file"] for f in two.stop()][::2] == ["Sam mic/Sam mic 1.wav", "Sam mic/Sam mic 1 part 2.wav"]
        assert wavs.wav_seconds(tmp_path / "Sam mic/Sam mic 1 part 2.wav") == pytest.approx(0.2)

    def test_what_it_refuses(self, two, box, tmp_path):
        """No folder, twice, and other microphones in the middle. A name can be put right meanwhile."""
        for folder in ("", "shoots", str(tmp_path / "gone")):
            with pytest.raises(Refused):
                two.record(folder, 1)
        two.record(str(tmp_path), 1)
        with pytest.raises(Refused):
            two.record(str(tmp_path), 1)
        with pytest.raises(Refused):
            two.open(BOX, TWO[:1])
        two.open(BOX, [{**TWO[0], "name": "Samira"}, TWO[1]])
        assert two.recording and [f["file"] for f in two.stop()][0] == "Sam mic/Sam mic 1.wav"


class TestOpening:
    def test_a_device_that_is_gone_or_has_too_few(self, box):
        """Said in words, and nothing is left half open."""
        r = Room()
        for device, people, said in (("Other", TWO, "isn't connected"), (BOX, [{"name": "Sam", "channel": 5}], "4 inputs only")):
            with pytest.raises(Refused, match=said):
                r.open(device, people)
            assert not r.on

    @pytest.mark.parametrize("people", [None, [], [{"name": "", "channel": 1}], [{"name": "A"}], [{"name": "A", "channel": True}],
                                        [{"name": "A", "channel": 1}, {"name": "B", "channel": 1}], [{"name": "A", "channel": n} for n in range(1, 10)]])
    def test_people_that_make_no_sense(self, people):
        """Everyone has a name and a microphone nobody else has."""
        with pytest.raises(Refused):
            people_of(people)

    def test_names_become_folders_that_every_computer_can_have(self):
        """Never a way out of the shoot's folder, and never one folder for two people."""
        got = [p["folder"] for p in people_of([{"name": n, "channel": i + 1} for i, n in enumerate(["../..", "Al/ex", "sam", "Sam", "Sam"])])]
        assert got == ["Someone mic", "Al ex mic", "sam mic", "Sam mic 2", "Sam mic 3"]

    def test_left_alone_it_closes_but_never_while_it_records(self, two, tmp_path):
        """Studio may stop without saying so."""
        two.record(str(tmp_path), 1)
        two.mics.last_callback = later = time.monotonic() + 60
        two.step(later)
        assert two.on
        two.stop()
        two.step(later)
        assert not two.on and two.mics is None

    def test_portaudio_is_not_restarted_under_it(self, two, monkeypatch):
        """That would end the recording."""
        monkeypatch.setattr(audio.sd, "_terminate", lambda: pytest.fail("restarted"))
        audio.rescan_devices()


def talk(talker, script, now=0.0):
    """Plays (seconds, dB at each microphone) and says who it had talking after each."""
    said = []
    for seconds, levels in script:
        for _ in range(round(seconds * 10)):
            now += 0.1
            talker.note(list(levels), now)
        said.append((talker.who, talker.speaking, talker.together))
    return said


QUIET = (1.0, (-60, -60))
SAM, ALEX = (-20, -32), (-33, -21)      # each is heard at the other's microphone too


class TestWhoIsTalking:
    def test_it_follows_the_one_who_talks(self):
        """Though both microphones hear both."""
        assert talk(Talker(2), [QUIET, (3, SAM), QUIET, (3, ALEX)]) == [(None, False, False), (0, True, False), (0, False, False), (1, True, False)]

    def test_a_short_yes_changes_nothing(self):
        """Somebody agreeing isn't taking over."""
        assert talk(Talker(2), [QUIET, (3, SAM), (0.4, ALEX), (1, SAM)])[-1][0] == 0

    def test_a_microphone_turned_up_more_isnt_always_the_one(self):
        """Each is measured above its own quiet: Alex's is turned up by 15 dB, and hears Sam louder than Sam's own does."""
        assert [who for who, *_ in talk(Talker(2), [(1, (-60, -45)), (3, (-20, -17)), (1, (-60, -45)), (3, (-33, -6))])] == [None, 0, 0, 1]

    def test_a_gated_microphone(self):
        """A wireless one that is silent between words has no advantage from it."""
        assert talk(Talker(2), [(1, (-100, -60)), (3, (-34, -20))])[-1][0] == 1

    def test_two_at_once(self):
        """Taking turns quickly is both of them, and one of them again a little later."""
        both = [(0.4, SAM), (0.4, ALEX)] * 6
        said = talk(Talker(2), [QUIET, (4, SAM), *both, (5, SAM)])
        assert said[-2][2] and said[-1] == (0, True, False)

    def test_alone(self):
        """One person is always the one."""
        assert talk(Talker(1), [(1, (-60,)), (2, (-20,))])[-1] == (0, True, False)


class TestTheCamera:
    def test_whose_it_is(self, two):
        """The person's own, the wide one for two at once, and none before anybody has spoken."""
        assert two.cameras() == {}
        two.talker.who = 1
        assert two.cameras() == {"camera": "cam-alex", "wide": "cam-wide"}
        two.talker.together = True
        assert two.cameras()["camera"] == "cam-wide"
        two.talker.together, two.people[1]["camera"] = False, ""
        assert two.cameras()["camera"] == "cam-wide"
        two.wide = ""
        assert two.cameras() == {}

    def test_levels_for_the_page(self, two, box):
        """In dB, with a warning when it is too loud."""
        box.play(0.1, 0, 1.0, 0)
        two.step()
        sam, alex = two.state()["people"]
        assert (sam["level"], sam["too_loud"], alex["level"], alex["too_loud"]) == (-20, False, 0, True)


def studio_asks(what, body=None, method="POST", origin=None, query=None):
    async def said():
        return body or {}
    return SimpleNamespace(remote="127.0.0.1", method=method, headers={"Origin": origin} if origin else {}, json=said, match_info={"what": what},
                           query=query or {}, url=SimpleNamespace(host="127.0.0.1", port=8000))


@pytest.fixture
def server(tmp_path, monkeypatch, box):
    monkeypatch.setattr(srv, "load_config", lambda: {})
    s = srv.WebServer(takes_dir=tmp_path / "takes")
    s.media_dir = s.line_check.clips_dir = tmp_path
    yield s
    s.room.close()


class TestStudiosWay:
    async def test_from_opening_to_the_files(self, server, box, tmp_path):
        """The prompter's own meter lets go first, and says that it is recording to the other apps."""
        opened = await server._handle_room_do(studio_asks("open", {"device": BOX, "people": TWO}))
        assert opened.status == 200 and not server.meter_wanted()
        assert (await server._handle_room_do(studio_asks("record", {"folder": str(tmp_path), "take": 1}))).status == 200
        assert "recording" in server._busy_with()
        box.play(0.1, 0, 0.1, 0)
        said = json.loads((await server._handle_room_do(studio_asks("stop"))).text)
        assert len(said["files"]) == 2 and said["on"] and not server._busy_with()
        await server._handle_room_do(studio_asks("close"))
        await asyncio.sleep(0.15)
        assert not server.room.on and server._room_task.done()

    async def test_the_level_meters_show_the_loudest(self, server, box):
        """What the remote and the cameras' page ask for (/level) is the room's own microphones while it has them."""
        await server._handle_room_do(studio_asks("open", {"device": BOX, "people": TWO}))
        box.play(0.01, 0, 0.5, 0)
        server.room.step()
        said = server.level()
        assert said["open"] and not said["missing"] and said["state"] == "Working"
        assert said["now"] == max(server.room._levels) > min(server.room._levels)
        await server._handle_room_do(studio_asks("close"))
        assert not server.room.on and server.level()["open"] is False

    async def test_the_devices(self, server):
        """With how many inputs each has."""
        said = json.loads((await server._handle_room(studio_asks("", method="GET", query={"devices": "1"}))).text)
        assert said["devices"] == [{"name": BOX, "label": "Four Input Box: USB Audio", "inputs": 4}]

    async def test_an_ipads_own_microphone(self, server, monkeypatch):
        """It is shown as the iPad's, and chosen by the name it has always had."""
        monkeypatch.setenv("GORILLAGEAR_DEVICE", "iPad")
        monkeypatch.setattr(srv, "input_devices", lambda: [{"index": 0, "name": "This phone's microphone", "channels": 1}])
        said = json.loads((await server._handle_room(studio_asks("", method="GET", query={"devices": "1"}))).text)
        assert said["devices"] == [{"name": "This phone's microphone", "label": "This iPad's microphone", "inputs": 1}]

    async def test_never_in_a_read(self, server):
        """The read keeps its microphone."""
        server.is_prompting = True
        assert (await server._handle_room_do(studio_asks("open", {"device": BOX, "people": TWO}))).status == 409 and not server.room.on

    async def test_the_first_welcome_does_not_hold_the_microphone(self, server):
        """On a new computer the welcome is on the screen until somebody presses it. Only the lesson's read listens."""
        server.practice.screen = "welcome"
        assert (await server._handle_room_do(studio_asks("open", {"device": BOX, "people": TWO}))).status == 200
        server.room.close()
        server.practice.screen = "read"
        assert (await server._handle_room_do(studio_asks("open", {"device": BOX, "people": TWO}))).status == 409

    async def test_a_web_page_cannot(self, server):
        """Only a program on this computer."""
        for do, what in ((server._handle_room_do, "open"), (server._handle_room, "")):
            assert (await do(studio_asks(what, origin="http://evil.example"))).status == 403

    async def test_the_cameras_starting_make_no_freestyle_shoot(self, server, monkeypatch):
        """REC ALL is part of the podcast, which Studio keeps."""
        async def started(*_):
            pytest.fail("started")
        monkeypatch.setattr(server.free, "start", started)
        await server._handle_room_do(studio_asks("open", {"device": BOX, "people": TWO}))
        await server.free.cameras_recording(True)

    async def test_multicam_is_told_whose_camera(self, server, monkeypatch):
        """At every change, whatever records the prompter's own shoots; and the prompter's own microphone says nothing meanwhile."""
        told = []

        async def speech(url, speaking, quiet_for, **cameras):
            told.append((speaking, cameras))
            return True
        monkeypatch.setattr(srv.multicam_link, "speech", speech)
        await server._handle_room_do(studio_asks("open", {"device": BOX, "people": TWO, "wide": "w"}))
        assert server._heard() is None
        await asyncio.sleep(0.25)
        assert told == [], "nobody has spoken"
        talker = server.room.talker
        for talker.who in (0, 1):
            talker.speaking = True
            await asyncio.sleep(0.25)
        assert told == [(True, {"camera": "cam-sam", "wide": "w"}), (True, {"camera": "cam-alex", "wide": "w"})]

    async def test_the_sound_only_version_is_made_in_the_background(self, server, monkeypatch, tmp_path):
        """And how it went is there to ask for, also when it went wrong."""
        async def make(root, said, tell):
            tell("making")
            await asyncio.sleep(0.05)
            if said.get("name") == "bad":
                raise srv.podmix.MixProblem("No sound")
            return {"file": "x.m4a", "seconds": 3, "intro": 0}
        monkeypatch.setattr(srv.podmix, "make", make)
        assert (await server._handle_room_do(studio_asks("mix", {"folder": "nowhere"}))).status == 409
        for name, end in (("good", "done"), ("bad", "failed")):
            assert (await server._handle_room_do(studio_asks("mix", {"folder": str(tmp_path), "name": name}))).status == 200
            assert (await server._handle_room_do(studio_asks("mix", {"folder": str(tmp_path)}))).status == 409, "one at a time"
            await asyncio.sleep(0.1)
            said = json.loads((await server._handle_room(studio_asks("", method="GET"))).text)["mix"]
            assert said["state"] == end and said["folder"] == str(tmp_path)
