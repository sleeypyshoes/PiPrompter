"""An edit has every camera in it, or says which it has not: none is made, and nothing sent, that only looks finished."""

import json
import threading

import numpy as np
import pytest
from tests.test_conform import make_mp4, session, write_wav  # noqa: F401 - session is a fixture

from autocue.conform import apart, cli, media, sync
from autocue.safefile import clear_parts, write_safely

A = "2026-12-04_01-00-00"


def speechlike(seconds, rate, seed=7):
    """Bursts of noise with gaps, the same at any rate (made at 48 kHz, band limited, and read off)."""
    rng = np.random.default_rng(seed)
    n = int(seconds * 48000)
    x = np.convolve(rng.standard_normal(n), np.hanning(24) / 12, "same") * (np.sin(np.arange(n) / 48000 * 5.1) > -0.3)
    return np.interp(np.arange(int(seconds * rate)) / rate, np.arange(n) / 48000, x * 4000)


class TestAMicAtAnyRate:
    @pytest.mark.parametrize("rate", [16000, 44100, 48000, 88200, 96000])
    def test_a_sound_keeps_its_length_and_pitch(self, rate):
        tone = np.sin(2 * np.pi * 440 * np.arange(rate * 10) / rate).astype(np.float32)
        heard = media._mono(tone, rate)
        assert abs(len(heard) / media.RATE - 10) < 0.001
        assert abs(np.argmax(np.abs(np.fft.rfft(heard))) / 10 - 440) < 0.2

    @pytest.mark.parametrize("rate", [44100, 48000, 88200, 96000])
    def test_a_line_is_found_in_a_cameras_clip(self, rate, tmp_path):
        """At 44.1 kHz it came out 8% fast, and no take was found in any clip (22 Dec 2026)."""
        clip = media._mono(speechlike(60, 48000).astype(np.float32), 48000)
        path = tmp_path / "run_01.wav"
        write_wav(path, speechlike(60, rate), rate)
        for at in (3.0, 27.5, 52.0):
            found = sync.find(media.wav_audio(path, at, 4.0), clip)
            assert abs(found.seconds - at) < 0.02 and found.strength > sync.SURE


def rolled_by(folder, *names):
    about = folder / f"session_{A}.json"
    told = json.loads(about.read_text(encoding="utf-8"))
    told["events"] = [{"t": told.get("t", 1.0) + n, "camera": name, "event": "recording"} for n, name in enumerate(names)]
    about.write_text(json.dumps(told), encoding="utf-8")


def says(folder, clip, model):
    note = folder / f"{clip}M01.XML"
    text = (folder / "C0001M01.XML").read_text(encoding="utf-8")
    note.write_text(text.replace("<VideoFormat>", f'<Device manufacturer="Sony" modelName="{model}"/><VideoFormat>', 1), encoding="utf-8")


def strangers(folder, name="C0009.MP4"):
    make_mp4(folder / name, np.random.default_rng(99).standard_normal(48000 * 40) * 3000)
    return folder / name


def quiet(line):
    pass


class TestNoEditThatOnlyLooksFinished:
    def test_no_camera_found_is_no_edit_and_the_last_one_stands(self, session):  # noqa: F811
        folder, _, _ = session
        cli.make(folder, cameras=[f"A={folder / 'C0001.MP4'}"], say=quiet, without=[])
        made = (folder / "Show - Synced.xml").read_bytes()
        wrong = strangers(folder)
        with pytest.raises(cli.Missing, match="No edit made: none of the reads was heard") as told:
            cli.make(folder, cameras=[f"A={wrong}"], say=quiet, without=[])
        assert told.value.cameras == [] and (folder / "Show - Synced.xml").read_bytes() == made

    def test_one_camera_not_found_is_named_and_can_be_gone_without(self, session):  # noqa: F811
        folder, _, _ = session
        says(folder, "C0009", "ILCE-7M3")
        wrong = strangers(folder)
        both = [f"A={folder / 'C0001.MP4'}", f"B={wrong}"]
        with pytest.raises(cli.Missing, match="ILCE-7M3's clips don't line up .* make it without it") as told:
            cli.make(folder, cameras=both, say=quiet, without=[])
        assert told.value.cameras == ["ILCE-7M3"] and not (folder / "Show - Synced.xml").exists()
        cli.make(folder, cameras=both, say=quiet, without=["ILCE-7M3"])
        assert (folder / "Show - Synced.xml").is_file()

    def test_a_camera_that_recorded_and_has_no_clips_here_is_named(self, session):  # noqa: F811
        folder, _, _ = session
        says(folder, "C0001", "ILCE-7M4")
        rolled_by(folder, "A7IV", "A7III")
        with pytest.raises(cli.Missing, match="the A7III recorded, but its clips aren't in yet") as told:
            cli.make(folder, cameras=[f"A={folder / 'C0001.MP4'}"], say=quiet, without=[])
        assert told.value.cameras == ["A7III"]
        rolled_by(folder, "A7IV")
        cli.make(folder, cameras=[f"A={folder / 'C0001.MP4'}"], say=quiet, without=[])

    def test_clips_that_do_not_say_whose_they_are_hold_nothing_up(self, session):  # noqa: F811
        folder, _, _ = session
        rolled_by(folder, "Left", "Right")
        cli.make(folder, cameras=[f"A={folder / 'C0001.MP4'}"], say=quiet, without=[])

    async def test_it_comes_back_from_the_other_process(self, session, tmp_path):  # noqa: F811
        folder, _, _ = session
        says(folder, "C0009", "ILCE-7M3")
        both = [f"A={folder / 'C0001.MP4'}", f"B={strangers(folder)}"]
        with pytest.raises(cli.Missing) as told:
            await apart.make(folder, edits=tmp_path, cameras=both, say=quiet, without=[])
        assert told.value.cameras == ["ILCE-7M3"]
        assert await apart.make(folder, edits=tmp_path, cameras=both, say=quiet, without=["ILCE-7M3"]) == folder


class TestOnThePrompter:
    @pytest.fixture
    def server(self, tmp_path, monkeypatch):
        import autocue.server as srv
        monkeypatch.setattr(srv, "load_config", lambda: {})
        monkeypatch.setattr(srv, "save_config", lambda config: True)
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "ssd"))

        async def unheard(message):
            pass
        server.broadcast = unheard
        return server

    async def test_it_is_not_sent_until_it_is_whole_or_asked_for_again(self, server, tmp_path, monkeypatch):
        bundle, footage = tmp_path / "b.zip", server.footage.target(A)
        footage.mkdir(parents=True)
        (footage / "C0001.MP4").write_bytes(b"x" * 100)
        queue = server.pipeline
        queue.sync([{"stamp": A, "name": "First"}])
        server.line_check.results = [{"id": 1}]
        monkeypatch.setattr(server.line_check, "recordings", lambda every=False: [{"stamp": A, "name": "First"}])
        monkeypatch.setattr(type(server.line_check), "stamp", property(lambda self: A))

        async def bundled(check=None):
            bundle.write_bytes(b"zip")
            return bundle
        monkeypatch.setattr(server, "_edit_bundle", bundled)
        asked = []

        async def make(source, edits, cameras, say, without, **more):
            asked.append(list(without))
            if "A7III" not in without:
                raise cli.Missing("No edit made: the A7III recorded", ["A7III"])
            say("Session First: 5 takes, 5 with sound.")
            say("Camera A, C0001.MP4: 5 takes, 5 takes found by sound.")
            (edits / "First").mkdir(parents=True, exist_ok=True)
            return edits / "First"
        monkeypatch.setattr(apart, "make", make)
        job, sent = queue.jobs[A], []
        job["stages"]["ingest"].update(state="done")

        async def send(job, q):
            sent.append(job["stamp"])
            return "Sent"
        queue.register("deliver", send)
        queue.auto = {"deliver"}
        import asyncio

        async def over():
            for _ in range(3000):
                await asyncio.sleep(0.01)
                if not queue.at_work(A):
                    return
        queue.start()
        queue.ask(A, "conform")
        await over()
        assert job["stages"]["conform"]["state"] == "failed"
        assert job["stages"]["conform"]["message"] == "No edit made of “First”: the A7III recorded"          # it says of which
        assert not sent and "session" not in job["facts"]
        queue.ask(A, "conform")
        await over()
        await queue.stop()
        assert asked == [[], ["A7III"]] and sent == [A]
        assert job["stages"]["conform"]["message"] == "5 of 5 takes found by sound in 1 clip, without the A7III"
        assert "edit_missing" not in job["facts"]           # asked anew the next time

    async def test_nothing_is_sent_to_be_enhanced_but_what_it_is_asked_for(self, server):
        """Switching it on, then making an edit, sent an old freestyle away and spent credit (22 Dec 2026)."""
        server.cleaning.settings.update(enhance="auphonic", processing="manual")
        server._enhance_wanted()
        server.pipeline.sync([{"stamp": A, "name": "First"}])
        for stage in ("ingest", "conform", "deliver"):
            server.pipeline.ask(A, stage)
        assert server.pipeline.jobs[A]["stages"]["enhance"]["asked"] is False
        server.pipeline.ask(A, "enhance")
        assert server.pipeline.jobs[A]["stages"]["enhance"]["asked"] is True


class TestTwoSavesAtOnce:
    def test_neither_takes_the_others_file(self, tmp_path):
        target, wrong = tmp_path / "lines_1.jsonl", []

        def save(n):
            for _ in range(40):
                try:
                    write_safely(target, f"{n}\n" * 200)
                except PermissionError:
                    pass            # Windows will not replace a file being replaced; the Pi will
                except OSError as e:
                    wrong.append(e)
        threads = [threading.Thread(target=save, args=(n,)) for n in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert not [e for e in wrong if isinstance(e, FileNotFoundError)]
        assert len(set(target.read_text().split())) == 1
        (tmp_path / "lines_1.jsonl.99.part").write_text("cut off")
        (tmp_path / "lines_1.jsonl.part").write_text("from before")
        clear_parts(tmp_path, ("lines_*.jsonl",))
        assert [p.name for p in tmp_path.iterdir()] == ["lines_1.jsonl"]

    def test_a_look_at_the_recordings_does_not_take_a_save_away(self, tmp_path):
        """The list was asked for while the takes were being written, and "couldn't write the log" was the end of them."""
        from autocue.linecheck import LineCheck
        check = LineCheck(tmp_path, None)
        left, being_written = tmp_path / "lines_1.jsonl.part", tmp_path / "lines_2.jsonl.7.part"
        left.write_text("cut off by the power")
        check.recordings()
        assert not left.exists()
        being_written.write_text("half a save")
        check.recordings()
        assert being_written.exists()


def test_the_mic_is_opened_at_48_khz_when_it_can():
    """An adapter that calls 44.1 kHz its own rate and does both is asked for the cameras' rate."""
    from autocue.audio import AudioCapture
    info = {"max_input_channels": 1, "default_samplerate": 44100}
    assert AudioCapture(full=True)._candidate_settings(info)[0][0] == 48000
    assert AudioCapture(full=True, rate=44100)._candidate_settings(info)[0][0] == 44100
    assert 44100 in [rate for rate, *_ in AudioCapture(full=True)._candidate_settings(info)]


