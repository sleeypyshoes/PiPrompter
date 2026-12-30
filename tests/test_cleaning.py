"""
Sound cleaning: a run's recording made into a clean one beside it.

What ffmpeg is told is built from the settings, and checked here
everywhere. The cleaning of real sound needs ffmpeg, so those tests run
on the Pi and are skipped where there is none.
"""

import asyncio
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest

from autocue import cleaning
from autocue.cleaning import DEFAULTS, PRESETS, Cleaner, clean_path, is_clean, note_path, settings_of
from autocue.pipeline import OPTIONAL, STAGES, Pipeline, Skip
from autocue.wavs import read_wav, wav_header

A = "2026-12-06_10-00-00"
FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg (the Pi has it)")


async def settle(check, seconds=3.0):
    end = asyncio.get_event_loop().time() + seconds
    while not check():
        assert asyncio.get_event_loop().time() < end, "it never happened"
        await asyncio.sleep(0.01)


def write(path: Path, samples: np.ndarray, rate: int = 48000, bits: int = 32) -> Path:
    samples = samples.astype(np.float32)
    if bits == 32:
        raw = samples.astype("<f4").tobytes()
    else:
        whole = np.clip(np.round(samples * 8388607), -8388608, 8388607).astype("<i4")
        raw = whole.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    path.write_bytes(wav_header(rate, len(samples), 1, bits) + raw)
    return path


def a_read(rate: int = 48000, seconds: float = 12.0, noise: float = 0.003, seed: int = 1) -> np.ndarray:
    """
    Something like a read: hiss all the way through, a hum under it, and
    bursts of a voice-like sound (a few tones and some breath, rising and
    falling) with pauses between. The first two seconds and 6 to 8 s are
    pauses.
    """
    rng = np.random.default_rng(seed)
    t = np.arange(int(rate * seconds)) / rate
    voice = sum(np.sin(2 * np.pi * f * t + i) / (i + 1) for i, f in enumerate((180, 360, 720, 1440, 2600)))
    # With breath in it (never the same twice): tones alone repeat, and where one read lies against another cannot be told
    voice = (voice + 0.6 * rng.standard_normal(len(t))) * 0.12 * (0.6 + 0.4 * np.sin(2 * np.pi * 3.1 * t))
    speaking = ((t >= 2) & (t < 6)) | ((t >= 8) & (t < seconds - 1))
    hum = 0.004 * np.sin(2 * np.pi * 50 * t)
    return (voice * speaking + hum + noise * rng.standard_normal(len(t))).astype(np.float32)


def level(x: np.ndarray) -> float:
    return float(10 * np.log10(np.mean(x.astype(np.float64) ** 2) + 1e-12))


LOOK = {"rate": 48000, "frames": 480000, "floor": -52.0, "speech": -20.0, "quiet": 96000}


def graph(args: list[str]) -> str:
    return args[args.index("-filter_complex") + 1]


class TestTheSettings:
    def test_out_of_the_box(self):
        """Seamless: it cleans by itself, with the voiceover preset, to -16 LUFS, into a 24-bit file."""
        s = settings_of(None)
        assert s == DEFAULTS
        assert s["auto"] is True and s["preset"] == "voiceover" and s["noise"] == "auto" and s["learn"] is True
        assert (s["rumble"], s["clicks"], s["deess"], s["level"]) == (80, "light", "light", "gentle")
        assert (s["loudness"], s["ceiling"], s["bits"], s["mp3"]) == (-16, -1, 24, False)

    def test_anything_wrong_in_the_file_is_as_out_of_the_box(self):
        s = settings_of({"noise": "loads", "rumble": 55, "auto": "yes", "bits": 8, "loudness": True, "other": 1})
        assert s == DEFAULTS and "other" not in s
        assert settings_of("nonsense") == DEFAULTS and settings_of([1, 2]) == DEFAULTS

    def test_a_whole_number_sent_as_a_fraction_is_kept_as_the_whole_number(self):
        s = settings_of({"loudness": -19.0, "rumble": 100.0})
        assert s["loudness"] == -19 and isinstance(s["loudness"], int) and s["rumble"] == 100

    def test_changing_one_setting_turns_the_preset_to_custom(self):
        s = settings_of(DEFAULTS, {"deess": "strong"})
        assert s["preset"] == "custom" and s["deess"] == "strong" and s["rumble"] == 80

    def test_what_a_preset_does_not_set_leaves_it_be(self):
        s = settings_of(DEFAULTS, {"auto": False, "bits": 32, "mp3": True})
        assert s["preset"] == "voiceover" and (s["auto"], s["bits"], s["mp3"]) == (False, 32, True)

    def test_choosing_a_preset_sets_all_it_has(self):
        custom = settings_of(DEFAULTS, {"deess": "strong", "loudness": -23, "auto": False})
        s = settings_of(custom, {"preset": "tidy"})
        assert s["preset"] == "tidy" and {k: s[k] for k in PRESETS["tidy"]} == PRESETS["tidy"]
        assert s["auto"] is False and s["processing"] == "manual"     # not the preset's to set
        back = settings_of(s, {"preset": "voiceover"})
        assert {**back, "auto": True, "processing": "auto"} == DEFAULTS

    def test_a_saved_preset_name_that_no_longer_fits_reads_as_custom(self):
        assert settings_of({"preset": "podcast", "level": "off"})["preset"] == "custom"
        assert settings_of({"preset": "podcast", **PRESETS["podcast"]})["preset"] == "podcast"

    def test_custom_can_be_chosen_and_changes_nothing_else(self):
        s = settings_of(DEFAULTS, {"preset": "custom"})
        assert s == {**DEFAULTS, "preset": "custom"}

    def test_every_preset_is_made_of_choices_there_are(self):
        for name, preset in PRESETS.items():
            assert name in cleaning.CHOICES["preset"]
            assert settings_of({"preset": name, **preset})["preset"] == name, name


class TestALookAtTheRecording:
    def test_the_noise_the_speech_and_the_quietest_second(self, tmp_path):
        path = write(tmp_path / "run.wav", a_read())
        look = cleaning.survey(path)
        assert look["rate"] == 48000 and look["frames"] == 48000 * 12
        assert -52 < look["floor"] < -44          # the hiss and the hum
        assert -25 < look["speech"] < -15
        assert look["quiet"] is not None
        at = look["quiet"] / 48000
        assert at <= 1.0 or 6.0 <= at <= 7.0 or at >= 11.0, at      # inside a pause, the whole second of it

    def test_twenty_four_bit_reads_the_same(self, tmp_path):
        a = cleaning.survey(write(tmp_path / "a.wav", a_read()))
        b = cleaning.survey(write(tmp_path / "b.wav", a_read(), bits=24))
        assert a["frames"] == b["frames"] and abs(a["floor"] - b["floor"]) < 0.5 and a["quiet"] == b["quiet"]

    def test_no_second_of_it_is_still(self, tmp_path):
        """Talking all the way through: there is nothing to learn the noise from."""
        rate = 48000
        t = np.arange(rate * 6) / rate
        busy = 0.1 * np.sin(2 * np.pi * 220 * t) * (0.2 + 0.8 * (np.sin(2 * np.pi * 2.3 * t) > 0.9))
        busy += 0.001 * np.random.default_rng(2).standard_normal(len(t))
        assert cleaning.survey(write(tmp_path / "busy.wav", busy))["quiet"] is None

    def test_a_muted_stretch_is_not_taken_for_the_noise(self, tmp_path):
        """Nothing at all (the mic muted) has no noise in it to learn."""
        sound = a_read()
        sound[: 48000 * 2] = 0
        look = cleaning.survey(write(tmp_path / "muted.wav", sound))
        assert look["quiet"] is not None and look["quiet"] >= 48000 * 2
        assert look["floor"] > -60

    def test_silence_and_too_short(self, tmp_path):
        look = cleaning.survey(write(tmp_path / "none.wav", np.zeros(48000 * 4)))
        assert look["frames"] == 48000 * 4 and look["floor"] is None and look["quiet"] is None
        short = cleaning.survey(write(tmp_path / "short.wav", a_read(seconds=2.0)))
        assert short["quiet"] is None and short["frames"] == 96000

    def test_a_long_recording_is_read_a_minute_at_a_time(self, tmp_path):
        rate = 8000
        sound = 0.01 * np.random.default_rng(3).standard_normal(rate * 130)
        sound[rate * 100: rate * 101] *= 0.05                   # the quiet second, in the second minute
        look = cleaning.survey(write(tmp_path / "long.wav", sound, rate=rate))
        assert look["frames"] == rate * 130 and abs(look["quiet"] - rate * 100) <= rate // 10

    def test_not_a_wav(self, tmp_path):
        (tmp_path / "x.wav").write_bytes(b"hello")
        with pytest.raises(ValueError):
            cleaning.survey(tmp_path / "x.wav")


class TestHowMuchNoiseToTakeOff:
    def test_by_name(self):
        for name, db in (("off", 0), ("light", 6), ("medium", 12), ("strong", 20)):
            assert cleaning.strength({**DEFAULTS, "noise": name}, LOOK) == db

    def test_by_itself_it_goes_by_the_recording(self):
        """A good recording is hardly touched; a noisy one gets the most."""
        auto = {**DEFAULTS, "noise": "auto"}
        assert cleaning.strength(auto, {**LOOK, "floor": -70.0, "speech": -20.0}) == 6
        assert cleaning.strength(auto, {**LOOK, "floor": -55.0, "speech": -20.0}) == 12
        assert cleaning.strength(auto, {**LOOK, "floor": -34.7, "speech": -23.1}) == 20     # the first real one, 6 Dec
        assert cleaning.strength(auto, {**LOOK, "floor": None, "speech": None}) == 6


class TestWhatFfmpegIsTold:
    def test_the_first_pass_in_order(self):
        """From the raw file: the rumble filter twice (24 dB an octave), a notch per tone, clicks gently and harder."""
        args = cleaning.first(DEFAULTS, Path("run.wav"), [Path("a"), Path("b")], LOOK, [41.0, 50.0])
        g = graph(args)
        order = ["highpass=f=80,highpass=f=80", "bandreject=f=41:width_type=h:width=2", "bandreject=f=50:width_type=h:width=2",
                 "asplit[a][b]", "[a]adeclick=t=8,", "[b]adeclick=t=4,"]
        places = [g.index(part) for part in order]
        assert places == sorted(places), g
        assert g.count("apad=whole_len=480000,atrim=end_sample=480000") == 2
        assert args[args.index("[x]") + 1: args.index("[x]") + 6] == ["-c:a", "pcm_f32le", "-f", "f32le", "a"]
        assert args[args.index("[y]") + 1: args.index("[y]") + 6] == ["-c:a", "pcm_f32le", "-f", "f32le", "b"]

    def test_the_gentler_two_turn_a_hum_down_and_do_not_cut_it_out(self):
        for noise, depth in (("very_light", ":m=0.5"), ("light", ":m=0.5"), ("auto", ""), ("strong", "")):
            g = graph(cleaning.first({**DEFAULTS, "noise": noise}, Path("r"), [Path("a"), Path("b")], LOOK, [50.0, 100.0]))
            assert "bandreject=f=50:width_type=h:width=2," in g         # under the voice: all of it, whatever is asked
            assert re.search(r"bandreject=f=100:width_type=h:width=[\d.]+([^,\[]*)", g)[1] == depth, noise

    def test_the_rumble_filter_is_two_stages(self):
        for hz in (60, 80, 100):
            g = graph(cleaning.first({**DEFAULTS, "rumble": hz}, Path("r"), [Path("a"), Path("b")], LOOK, []))
            assert g.count(f"highpass=f={hz}") == 2
        assert "highpass" not in graph(cleaning.first({**DEFAULTS, "rumble": 0}, Path("r"), [Path("a"), Path("b")], LOOK, []))

    def test_clicks_strong_and_off(self):
        g = graph(cleaning.first({**DEFAULTS, "clicks": "strong"}, Path("r"), [Path("a"), Path("b")], LOOK, []))
        assert "[a]adeclick=t=6," in g and "[b]adeclick=t=3," in g
        off = cleaning.first({**DEFAULTS, "clicks": "off"}, Path("r"), [Path("a"), Path("b")], LOOK, [])
        assert "adeclick" not in graph(off) and "asplit" not in graph(off) and off.count("-map") == 1

    def test_the_pass_after_the_engine_in_order(self):
        args = cleaning.heavy({**DEFAULTS, "eq": "presence"}, Path("c"), Path("pre"), LOOK)
        g = graph(args)
        order = ["deesser=i=0.3", "equalizer=f=4000", "aformat=sample_rates=48000,apad=whole_len=480000",
                 "atrim=end_sample=480000", "loudnorm=print_format=json"]
        places = [g.index(part) for part in order]
        assert places == sorted(places), g
        assert "afftdn" not in g
        assert args[4:12] == ["-f", "f32le", "-ar", "48000", "-ac", "1", "-i", "c"]
        assert "-nostdin" in args and args[-3:] == ["-f", "null", "-"]
        assert args[args.index("pre") - 4: args.index("pre")] == ["-c:a", "pcm_f32le", "-f", "f32le"]

    def test_the_classic_noise_reduction_learns_from_the_gaps(self):
        """The gaps between words go first, are learnt from, and are cut off again with the filter's own delay."""
        args = cleaning.heavy(DEFAULTS, Path("c"), Path("pre"), LOOK, classic=12, clip=(Path("clip"), 72000))
        assert args[4:20] == ["-f", "f32le", "-ar", "48000", "-ac", "1", "-i", "clip",
                              "-f", "f32le", "-ar", "48000", "-ac", "1", "-i", "c"]
        g = graph(args)
        assert g.startswith("[0:a]aformat=sample_rates=48000[n];[n][1:a]concat=n=2:v=0:a=1,aformat=sample_rates=48000,")
        assert "asendcmd=c='0.0 afftdn sn start',asendcmd=c='1.500000 afftdn sn stop',afftdn=nr=12:nf=-52.0:rf=-70.0," in g
        assert f"atrim=start_sample={72000 + 1200},asetpts=PTS-STARTPTS" in g
        assert "tn=1" not in g

    def test_the_floor_under_the_noise_is_set(self):
        """Left as it comes (-38 dB) the reduction did next to nothing on a noisy run: it goes below the noise."""
        g = graph(cleaning.heavy(DEFAULTS, Path("r"), Path("p"), {**LOOK, "floor": -34.7}, classic=20))
        assert "afftdn=nr=20:nf=-34.7:rf=-60.7" in g
        low = graph(cleaning.heavy(DEFAULTS, Path("r"), Path("p"), {**LOOK, "floor": -90.0}, classic=20))
        assert "nf=-80.0:rf=-80.0" in low
        loud = graph(cleaning.heavy(DEFAULTS, Path("r"), Path("p"), {**LOOK, "floor": -5.0}, classic=6))
        assert "nf=-20.0:rf=-32.0" in loud

    def test_with_nothing_to_learn_from_the_noise_is_followed(self):
        args = cleaning.heavy(DEFAULTS, Path("c"), Path("pre"), LOOK, classic=12)
        g = graph(args)
        assert args.count("-i") == 1 and g.startswith("[0:a]aformat=sample_rates=48000,")
        assert "afftdn=nr=12:nf=-52.0:rf=-70.0:tn=1" in g and "asendcmd" not in g and "concat" not in g
        assert "atrim=start_sample=1200,asetpts=PTS-STARTPTS" in g

    def test_the_delay_taken_off_goes_with_the_rate(self):
        for rate, delay in ((44100, 1102), (48000, 1200), (96000, 2400)):
            g = graph(cleaning.heavy(DEFAULTS, Path("r"), Path("p"), {**LOOK, "rate": rate}, classic=6))
            assert f"atrim=start_sample={delay}," in g and f"aformat=sample_rates={rate}" in g

    def test_each_part_is_left_out_when_off(self):
        bare = {**DEFAULTS, "deess": "off", "eq": "natural"}
        g = graph(cleaning.heavy(bare, Path("r"), Path("p"), LOOK))
        assert g == ("[0:a]aformat=sample_rates=48000,aformat=sample_rates=48000,apad=whole_len=480000,"
                     "atrim=end_sample=480000,asplit[t][m];[m]loudnorm=print_format=json[z]")
        assert "deesser=i=0.6" in graph(cleaning.heavy({**bare, "deess": "strong"}, Path("r"), Path("p"), LOOK))
        assert "afftdn=nr=6" in graph(cleaning.heavy(bare, Path("r"), Path("p"), LOOK, classic=6))

    def test_the_tone(self):
        for name, parts in cleaning.EQ.items():
            g = graph(cleaning.heavy({**DEFAULTS, "eq": name}, Path("r"), Path("p"), LOOK))
            assert all(part in g for part in parts), name
        assert cleaning.EQ["natural"] == []

    def test_the_level(self):
        gentle = cleaning.even(DEFAULTS, 9.5, -16)
        assert gentle == ["volume=9.50dB", "acompressor=threshold=0.25119:ratio=2:attack=15:release=200",
                          "alimiter=limit=0.8913:attack=5:release=50:level=0:latency=1"]
        firm = cleaning.even({**DEFAULTS, "level": "firm", "ceiling": -2}, -3, -16, trim=1.25)
        assert firm == ["volume=-3.00dB", "acompressor=threshold=0.12589:ratio=3:attack=15:release=200",
                        "volume=1.25dB", "alimiter=limit=0.7943:attack=5:release=50:level=0:latency=1"]
        assert cleaning.even({**DEFAULTS, "level": "off"}, 2, -16) == [
            "volume=2.00dB", "alimiter=limit=0.8913:attack=5:release=50:level=0:latency=1"]

    def test_the_limiter_is_told_to_keep_in_step(self):
        """Without `latency` it passed sound on 219 samples late at 44.1 kHz."""
        assert "latency=1" in cleaning.even(DEFAULTS, 0, -16)[-1]

    def test_the_last_pass_keeps_the_rate_and_the_exact_length(self):
        args = cleaning.finish(DEFAULTS, Path("pre"), Path("out"), {**LOOK, "rate": 44100, "frames": 3470670}, ["volume=1.00dB"])
        assert graph(args) == ("[0:a]aformat=sample_rates=44100,volume=1.00dB,aformat=sample_rates=44100,"
                               "apad=whole_len=3470670,atrim=end_sample=3470670,asplit[t][m];[m]loudnorm=print_format=json[z]")
        assert args[args.index("out") - 6: args.index("out")] == ["-ar", "44100", "-c:a", "pcm_s24le", "-f", "wav"]
        assert args[4:12] == ["-f", "f32le", "-ar", "44100", "-ac", "1", "-i", "pre"]
        float32 = cleaning.finish({**DEFAULTS, "bits": 32}, Path("pre"), Path("out"), LOOK, [])
        assert "pcm_f32le" in float32 and "apad=whole_len=480000," in graph(float32)
        bare = cleaning.finish(DEFAULTS, Path("pre"), Path("out"), LOOK, [], bare=True)
        assert bare[bare.index("out") - 4: bare.index("out")] == ["-c:a", "pcm_f32le", "-f", "f32le"]

    def test_the_rate_is_held_wherever_samples_are_counted(self):
        """
        The loudness meter works at 192 kHz, and ffmpeg ran the compressor before it at that rate too:
        the padding and the cut, counted in samples, then made a 12 s file 2.8 s long.
        """
        pin = "aformat=sample_rates=44100"
        look = {**LOOK, "rate": 44100, "frames": 529200}
        last = graph(cleaning.finish(DEFAULTS, Path("pre"), Path("out"), look, cleaning.even(DEFAULTS, 8, -16)))
        assert last.startswith(f"[0:a]{pin},volume=") and f"latency=1,{pin},apad=whole_len=529200,atrim=end_sample=529200," in last
        learnt = graph(cleaning.heavy(DEFAULTS, Path("r"), Path("p"), look, classic=12, clip=(Path("n"), 44100)))
        assert learnt.startswith(f"[0:a]{pin}[n];") and f"concat=n=2:v=0:a=1,{pin}," in learnt
        assert f"deesser=i=0.3,{pin},apad=whole_len=529200" in learnt
        early = graph(cleaning.first(DEFAULTS, Path("r"), [Path("a"), Path("b")], look, []))
        assert early.startswith(f"[0:a]{pin},highpass") and f"adeclick=t=8,{pin},apad=whole_len=529200" in early

    def test_the_loudness_is_read_from_what_ffmpeg_prints(self):
        said = 'x\n[Parsed_loudnorm_3 @ 0x1]\n{\n\t"input_i" : "-29.11",\n\t"input_tp" : "-2.59",\n\t"target_offset" : "3.06"\n}\n[out#0] done'
        assert cleaning.loudness(said) == -29.11
        assert cleaning.loudness('{\n"input_i" : "-inf"\n}') is None
        assert cleaning.loudness("nothing of the kind") is None and cleaning.loudness("") is None


class FakeClean:
    """Stands in for ffmpeg: writes a clean file and says what it was asked."""

    def __init__(self):
        self.calls = []
        self.words = []
        self.breaths = []
        self.between = None

    async def __call__(self, src, dst, settings, tell=None, ffmpeg="ffmpeg", words=None, deepfilter=None, lines=None, breaths=None):
        self.calls.append((src.name, dict(settings)))
        self.words.append(words)
        self.breaths.append(breaths)
        tell(0.5, "Cleaning")
        if self.between:
            self.between()
        dst.write_bytes(b"clean " + src.read_bytes())
        return {"loudness": -16.0, "noise": 12, "breaths": {"found": 1, "at": [[1.25, 1.5]]}}


class FakeTakes:
    """Stands in for the take log: word times by run, and the breaths it was told."""

    def __init__(self, said):
        self.said, self.breaths = said, {}

    def speech_in_runs(self, stamp):
        return self.said if stamp == A else {}

    def lines_in_runs(self, stamp):
        return {}

    def note_breaths(self, stamp, run, breaths, how=""):
        self.breaths[run] = breaths
        return True


@pytest.fixture
async def rig(tmp_path):
    audio = tmp_path / f"audio_{A}"
    audio.mkdir()
    runs = [audio / "run_01_10-00-01.wav", audio / "run_02_10-05-00.wav"]
    for n, run in enumerate(runs):
        run.write_bytes(b"raw %d" % n)
    queue = Pipeline(tmp_path)
    queue.poll = 0.01
    queue.sync([{"stamp": A, "name": "First"}])
    there = list(runs)
    cleaner = Cleaner(queue, lambda stamp: [r for r in there if r.is_file()] if stamp == A else [])
    cleaner.tool, cleaner.cleaner = sys.executable, FakeClean()
    queue.start()
    yield queue, cleaner, there
    await queue.stop()


class TestTheCleanStage:
    def test_it_is_a_stage_of_its_own_before_the_footage(self):
        assert STAGES == ("clean", "enhance", "ingest", "conform", "sync", "deliver") and OPTIONAL == {"clean", "enhance"}

    async def test_each_run_gets_a_clean_file_beside_it_and_the_raw_is_untouched(self, rig):
        queue, cleaner, runs = rig
        before = [r.read_bytes() for r in runs]
        assert queue.ask(A, "clean") == ""
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        assert queue.jobs[A]["stages"]["clean"]["message"] == "2 runs cleaned"
        assert [r.read_bytes() for r in runs] == before
        for run in runs:
            assert clean_path(run).name == "clean_" + run.name and clean_path(run).parent == run.parent
            assert clean_path(run).read_bytes() == b"clean " + run.read_bytes()
            note = json.loads(note_path(run).read_text())
            assert note["settings"] == cleaning.sound_of(DEFAULTS) and note["report"]["loudness"] == -16.0
            assert is_clean(run, DEFAULTS)
        assert queue.jobs[A]["facts"]["clean"] == 2
        assert cleaner.cleaned(A) == {r.name: clean_path(r) for r in runs}

    async def test_each_run_is_told_when_its_words_were_said(self, rig):
        """From the take log, by the run's name as the session file has it; a run with none goes by the level."""
        queue, cleaner, runs = rig
        cleaner.takes = FakeTakes({f"audio_{A}/{runs[0].name}": [(1.0, 2.0)]})
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        assert cleaner.cleaner.words == [[(1.0, 2.0)], None]

    async def test_where_the_breaths_are_is_kept_and_used_again(self, rig):
        """Kept in the session file through the take log; a change of treatment needs no new search."""
        queue, cleaner, runs = rig
        cleaner.takes = FakeTakes({})
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        assert cleaner.takes.breaths == {f"audio_{A}/{r.name}": [[1.25, 1.5]] for r in runs}
        assert cleaner.cleaner.breaths == [None, None]          # first time: looked for
        cleaner.configure(cleaner.settings, {"breaths": "replace"})
        queue.ask(A, "clean")
        await settle(lambda: len(cleaner.cleaner.calls) == 4 and queue.jobs[A]["stages"]["clean"]["state"] == "done")
        assert cleaner.cleaner.breaths[2:] == [[(1.25, 1.5)], [(1.25, 1.5)]]

    async def test_breaths_found_before_a_run_changed_are_looked_for_again(self, rig):
        queue, cleaner, runs = rig
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        runs[0].write_bytes(b"raw 0 and more")
        queue.ask(A, "clean")
        await settle(lambda: len(cleaner.cleaner.calls) == 3 and queue.jobs[A]["stages"]["clean"]["state"] == "done")
        assert cleaner.cleaner.breaths[2] is None

    async def test_a_take_log_that_cannot_be_read_does_not_stop_the_cleaning(self, rig):
        queue, cleaner, _ = rig

        class Broken(FakeTakes):
            def speech_in_runs(self, stamp):
                raise ValueError("damaged")
        cleaner.takes = Broken({})
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        assert cleaner.cleaner.words == [None, None]

    async def test_a_clean_file_is_not_taken_for_a_run(self, rig):
        """Its name does not begin run_: what is sent, fetched or cleared by that name leaves it alone."""
        _, _, runs = rig
        assert not clean_path(runs[0]).name.startswith("run_") and clean_path(runs[0]).suffix == ".wav"

    async def test_asked_again_only_what_is_not_clean_is_done(self, rig):
        queue, cleaner, runs = rig
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["message"] == "Already clean")
        assert len(cleaner.cleaner.calls) == 2
        third = runs[0].with_name("run_03_10-09-00.wav")
        third.write_bytes(b"raw 2")
        runs.append(third)
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["message"] == "1 run cleaned")
        assert [c[0] for c in cleaner.cleaner.calls] == [runs[0].name, runs[1].name, third.name]

    async def test_with_the_settings_changed_it_is_all_done_again(self, rig):
        queue, cleaner, runs = rig
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        cleaner.configure(cleaner.settings, {"auto": False, "mp3": True})      # nothing that changes the clean file
        assert is_clean(runs[0], cleaner.settings)
        cleaner.configure(cleaner.settings, {"noise": "strong"})
        assert not is_clean(runs[0], cleaner.settings)
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["message"] == "2 runs cleaned")
        assert cleaner.cleaner.calls[-1][1]["noise"] == "strong" and is_clean(runs[0], cleaner.settings)

    async def test_a_run_recorded_meanwhile_is_cleaned_too(self, rig):
        queue, cleaner, runs = rig
        third = runs[0].with_name("run_03_10-09-00.wav")

        def another():
            if third not in runs:
                third.write_bytes(b"raw 2")
                runs.append(third)
        cleaner.cleaner.between = another
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        assert queue.jobs[A]["stages"]["clean"]["message"] == "3 runs cleaned" and clean_path(third).is_file()

    async def test_how_far_along_it_is(self, rig):
        queue, cleaner, runs = rig
        seen = []
        cleaner.cleaner.between = lambda: seen.append(dict(queue.jobs[A]["stages"]["clean"]))
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        assert [(s["progress"], s["message"]) for s in seen] == [(0.25, "Cleaning: run 1 of 2"), (0.75, "Cleaning: run 2 of 2")]

    async def test_a_run_whose_file_changed_is_cleaned_again(self, rig):
        queue, cleaner, runs = rig
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        runs[0].write_bytes(b"raw 0, and more of it")
        assert not is_clean(runs[0], DEFAULTS) and is_clean(runs[1], DEFAULTS)

    async def test_nothing_to_clean(self, tmp_path):
        queue = Pipeline(tmp_path)
        queue.sync([{"stamp": A, "name": "First"}])
        cleaner = Cleaner(queue, lambda stamp: [])
        with pytest.raises(Skip, match="No sound kept to clean"):
            await cleaner.work(queue.jobs[A], queue)

    async def test_no_ffmpeg_says_so(self, rig):
        queue, cleaner, _ = rig
        cleaner.tool = "no-such-program-anywhere"
        assert cleaner.state()["available"] is False
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "failed")
        assert queue.jobs[A]["stages"]["clean"]["message"] == "ffmpeg is not installed, so the sound cannot be cleaned"

    async def test_a_failure_leaves_no_half_made_file_and_can_be_tried_again(self, rig):
        queue, cleaner, runs = rig

        async def broken(src, dst, settings, tell=None, ffmpeg="ffmpeg", **kw):
            raise RuntimeError("ffmpeg: the disk is full")
        good, cleaner.cleaner = cleaner.cleaner, broken
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "failed")
        assert not clean_path(runs[0]).exists() and not note_path(runs[0]).exists()
        cleaner.cleaner = good
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")


class TestTheRestOfTheJobDoesNotWaitForIt:
    @pytest.fixture
    async def queue(self, tmp_path):
        q = Pipeline(tmp_path)
        q.poll = 0.01
        q.sync([{"stamp": A, "name": "First"}])
        ran = []

        def worker(name, fail=False):
            async def work(job, queue):
                ran.append(name)
                if fail:
                    raise RuntimeError("no")
            return work
        q.ran, q.worker = ran, worker
        for name in ("ingest", "conform", "deliver"):
            q.register(name, worker(name))
        q.start()
        yield q
        await q.stop()

    async def test_asking_for_the_edit_does_not_ask_for_the_cleaning(self, queue):
        queue.register("clean", queue.worker("clean"))
        queue.ask(A, "conform")
        await settle(lambda: queue.jobs[A]["stages"]["conform"]["state"] == "done")
        assert queue.ran == ["ingest", "conform"]
        assert queue.jobs[A]["stages"]["clean"] == {"state": "waiting", "asked": False, "progress": None, "message": ""}

    async def test_with_nobody_to_clean_the_rest_goes_on(self, queue):
        queue.ask(A, "deliver")
        await settle(lambda: queue.jobs[A]["stages"]["deliver"]["state"] == "done")
        assert queue.ran == ["ingest", "conform", "deliver"] and queue.jobs[A]["stages"]["clean"]["state"] == "waiting"

    async def test_cleaning_that_failed_holds_nothing_up(self, queue):
        queue.register("clean", queue.worker("clean", fail=True))
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "failed")
        queue.ask(A, "ingest")
        await settle(lambda: queue.jobs[A]["stages"]["ingest"]["state"] == "done")
        assert queue.jobs[A]["stages"]["clean"]["state"] == "failed"       # and not tried again by the ask for footage

    async def test_asked_for_together_the_cleaning_goes_before_the_edit(self, queue):
        """So the edit made after it has the clean sound to use."""
        queue.register("clean", queue.worker("clean"))
        queue.ask(A, "conform")
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["conform"]["state"] == "done")
        assert sorted(queue.ran[:2]) == ["clean", "ingest"] and queue.ran[2:] == ["conform"]        # the copying goes beside it

    async def test_cleaning_done_does_not_start_the_footage_by_itself(self, queue):
        queue.register("clean", queue.worker("clean"))
        queue.auto.update({"conform", "deliver"})
        queue.ask(A, "clean")
        await settle(lambda: queue.jobs[A]["stages"]["clean"]["state"] == "done")
        await asyncio.sleep(0.05)
        assert queue.ran == ["clean"]


@needs_ffmpeg
class TestRealSound:
    """With ffmpeg itself: what comes out, measured."""

    @pytest.fixture(scope="class")
    def made(self, tmp_path_factory):
        folder = tmp_path_factory.mktemp("clean")
        out = {}
        for rate in (44100, 48000):
            raw = write(folder / f"run_{rate}.wav", a_read(rate=rate), rate=rate, bits=24 if rate == 44100 else 32)
            digest = hashlib.sha256(raw.read_bytes()).hexdigest()
            said = []
            report = asyncio.run(cleaning.clean(raw, clean_path(raw), {**DEFAULTS, "engine": "classic", "noise": "medium"},
                                                tell=lambda done, words: said.append((done, words))))
            out[rate] = (raw, digest, report, said)
        return out

    def test_the_raw_file_is_untouched_and_nothing_is_left_lying_about(self, made):
        for raw, digest, _, _ in made.values():
            assert hashlib.sha256(raw.read_bytes()).hexdigest() == digest
            assert sorted(p.name for p in raw.parent.iterdir() if raw.stem in p.name) == [clean_path(raw).name, raw.name]

    def test_the_same_rate_and_the_exact_length(self, made):
        for rate, (raw, _, report, _) in made.items():
            got_rate, clean = read_wav(clean_path(raw))
            assert got_rate == rate and len(clean) == len(read_wav(raw)[1]) and report["rate"] == rate
            head = clean_path(raw).read_bytes()[:64]
            assert int.from_bytes(head[34:36], "little") == 24          # a 24-bit file, out of the box

    def test_it_is_in_step_with_the_raw(self, made):
        """So the two lie on a pair of tracks: within a couple of samples, at both rates."""
        for rate, (raw, _, _, _) in made.items():
            a, b = read_wav(raw)[1].astype(np.float64), read_wav(clean_path(raw))[1].astype(np.float64)
            n = 1 << 17
            start = rate * 8

            def band(x):
                f, hz = np.fft.rfft(x), np.fft.rfftfreq(n, 1 / rate)
                f[(hz < 300) | (hz > 3000)] = 0
                return f
            c = np.fft.irfft(band(b[start:start + n]) * np.conj(band(a[start:start + n])))
            lag = int(np.argmax(np.abs(c)))
            lag = lag - n if lag > n // 2 else lag
            assert abs(lag) <= 2, (rate, lag)

    def test_the_noise_is_down_and_the_speech_is_up(self, made):
        for rate, (raw, _, report, _) in made.items():
            a, b = read_wav(raw)[1], read_wav(clean_path(raw))[1]
            pause, speech = slice(int(rate * 6.3), int(rate * 7.7)), slice(rate * 9, rate * 10)
            before, after = level(a[speech]) - level(a[pause]), level(b[speech]) - level(b[pause])
            # 12 dB asked for, and the hum goes too; evening out the level takes a little of the gap back
            assert after >= before + 6, (rate, before, after)
            assert report["noise"] == 12 and report["learnt"] is True

    def test_the_loudness_and_the_ceiling(self, made):
        for raw, _, report, _ in made.values():
            assert abs(report["loudness"] - (-16)) <= 1.0, report
            assert report["was"] is not None and report["was"] < -16
            assert float(np.abs(read_wav(clean_path(raw))[1]).max()) <= 10 ** (-1 / 20) + 0.01

    def test_it_says_how_far_along_it_is(self, made):
        for _, _, _, said in made.values():
            done = [d for d, _ in said]
            assert done == sorted(done) and done[0] == 0.0 and 0.9 < done[-1] <= 1.0
            assert [w for _, w in said if w][0] == "Listening for the noise" and said[-1][1] == "Writing the clean file"

    def test_left_as_it_is_with_everything_off_it_is_the_same_sound(self, tmp_path):
        raw = write(tmp_path / "run.wav", a_read())
        off = {**DEFAULTS, **PRESETS["post"], "bits": 32}
        report = asyncio.run(cleaning.clean(raw, clean_path(raw), off))
        a, b = read_wav(raw)[1], read_wav(clean_path(raw))[1]
        assert len(a) == len(b) and float(np.abs(a - b).max()) < 1e-4
        assert report["noise"] == 0 and report["learnt"] is False

    def test_a_failure_says_why_and_leaves_nothing(self, tmp_path):
        raw = write(tmp_path / "run.wav", a_read(seconds=4.0))
        with pytest.raises(RuntimeError, match="ffmpeg"):
            asyncio.run(cleaning.clean(raw, tmp_path / "no such folder" / "clean.wav", DEFAULTS))
        assert [p.name for p in tmp_path.iterdir()] == ["run.wav"]


# ------------------------------------------------------------ in the prompter

from types import SimpleNamespace  # noqa: E402

from tests.test_audio_mode import read_a_line  # noqa: E402
from tests.test_recorder import Request, body  # noqa: E402
from tests.test_recorder import server as server  # noqa: E402, F401 - the fixture


async def a_run(server, name="run_01_10-00-00.wav"):
    """A read with its master kept, as the audio side leaves it at Stop."""
    check = server.line_check
    if not check.results:
        await read_a_line(server)
    assert check.audio_dir is not None
    check.audio_dir.mkdir(parents=True, exist_ok=True)
    path = write(check.audio_dir / name, a_read(seconds=3.0))
    check.results[-1]["master"] = f"{check.audio_dir.name}/{name}"
    check.begin_master(SimpleNamespace(path=path, began=None, rate=48000, seconds=3.0, bits=32))
    check.end_master()
    return path


class TestInThePrompter:
    async def test_the_settings_are_told_to_the_screens(self, server):
        state = body(await server._handle_cleaning(None))
        assert state["settings"] == {**DEFAULTS, "noise_level": "standard"} and state["presets"] == PRESETS
        assert state["choices"]["loudness"] == [0, -14, -16, -19, -23]
        assert state["available"] is (FFMPEG is not None)

    async def test_a_change_is_saved_and_told(self, server):
        state = body(await server._handle_cleaning_save(Request({"deess": "strong", "bits": 32})))
        assert state["settings"]["deess"] == "strong" and state["settings"]["preset"] == "custom"
        shown = {k: v for k, v in state["settings"].items() if k != "noise_level"}      # worked out for the screens, not kept
        assert server.saved["cleaning"] == shown and server.cleaning.settings == shown
        told = [m for m in server.sent if m["type"] == "cleaning"]
        assert told and told[-1]["settings"]["bits"] == 32
        back = body(await server._handle_cleaning_save(Request({"preset": "voiceover"})))
        assert back["settings"] == {**DEFAULTS, "bits": 32, "noise_level": "standard"}

    async def test_what_is_saved_is_read_at_the_start(self, server, tmp_path):
        from autocue.server import WebServer
        server.saved["cleaning"] = {"auto": False, "noise": "strong"}
        again = WebServer(samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes2"))
        assert again.cleaning.settings["auto"] is False and again.cleaning.settings["noise"] == "strong"
        assert again.cleaning.settings["preset"] == "custom"

    async def test_a_bad_request_changes_nothing(self, server):
        for bad in (None, [1], "x"):
            assert (await server._handle_cleaning_save(Request(bad))).status == 400
        assert "cleaning" not in server.saved

    async def test_the_stage_is_there_to_be_asked_for(self, server):
        state = body(await server._handle_jobs(None))
        assert state["stages"] == ["clean", "enhance", "ingest", "conform", "sync", "deliver"] and "clean" in state["available"]
        assert "enhance" in state["available"]

    async def test_a_recordings_runs_are_found_by_its_session_file(self, server):
        path = await a_run(server)
        stamp = server.line_check.stamp
        assert server._masters(stamp) == [path]
        assert server._masters("2001-01-01_00-00-00") == [] and server._masters("../etc") == []
        path.unlink()
        assert server._masters(stamp) == []

    async def test_the_cleaning_is_told_when_the_words_were_said(self, server):
        await a_run(server)
        check = server.line_check
        take = check.results[-1]
        take.update(masterAt=0.5, audioLead=0.25, words=[["hello", 0, 300]])
        assert server.cleaning.takes.speech_in_runs(check.stamp) == {take["master"]: [(0.75, 1.05)]}
        assert server.cleaning.state()["deepfilter"] is (server.cleaning.deepfilter is not None)

    async def test_a_finished_run_is_cleaned_by_itself(self, server):
        await a_run(server)
        stage = server.pipeline.jobs[server.line_check.stamp]["stages"]["clean"]
        assert stage["state"] == "waiting" and stage["asked"] is True

    async def test_not_with_clean_by_itself_off(self, server):
        await server._handle_cleaning_save(Request({"auto": False}))
        await a_run(server)
        server.pipeline.sync(server.line_check.recordings())
        stage = server.pipeline.jobs[server.line_check.stamp]["stages"]["clean"]
        assert stage["state"] == "waiting" and stage["asked"] is False

    async def test_a_run_with_no_take_in_it_is_kept_and_nothing_is_asked(self, server):
        await read_a_line(server)
        check = server.line_check
        check.audio_dir.mkdir(parents=True, exist_ok=True)
        path = write(check.audio_dir / "run_01_10-00-00.wav", a_read(seconds=3.0))
        check.begin_master(SimpleNamespace(path=path, began=None, rate=48000, seconds=3.0, bits=32))
        check.end_master()
        server.pipeline.sync(check.recordings())
        assert path.is_file() and check.masters and server.pipeline.jobs[check.stamp]["stages"]["clean"]["asked"] is False

    def test_a_take_log_by_itself_needs_nobody_to_tell(self, tmp_path):
        from autocue.linecheck import LineCheck

        async def nobody(message):
            return None
        assert LineCheck(tmp_path, nobody).master_kept is None


STATIC = Path(__file__).parent.parent / "src" / "autocue" / "static"


class TestTheScreensNameTheStage:
    def test_the_remote(self):
        remote = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert "const JOB_NAMES = { clean: 'Sound', enhance: 'Enhanced sound', ingest: 'Footage', conform: 'Edit', sync: 'All cameras', deliver: 'Sent' };" in remote
        assert "const JOB_ASKS = { clean: 'Clean sound', enhance: 'Enhance online (sends the sound to Auphonic)', ingest: 'Ingest now', conform: 'Make edit', sync: 'Sync all cameras', deliver: 'Send to editor' };" in remote
        assert "const JOB_IDLE = { clean: 'not cleaned', enhance: 'not made', ingest: 'not in yet', conform: 'not made', sync: 'not synced', deliver: 'not sent' };" in remote
        assert "clean: 'Cleaning the sound', enhance: 'Enhancing the sound', ingest: 'Bringing footage in'" in remote
        assert "if (done('clean')) return { cls: 'done', text: 'Sound cleaned' };" in remote

    def test_the_prompters_list_of_recordings(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        draw = page[page.index("function recRow("):page.index("function renderRecs()")]
        assert "const names = { clean: 'Sound', enhance: 'Enhanced', ingest: 'Footage', conform: 'Edit', sync: 'All cameras', deliver: 'Google Drive' };" in draw
        assert "const ask = { clean: 'Clean the sound', enhance: 'Enhance online (Auphonic)', ingest: 'Copy the footage', conform: 'Make the edit', sync: 'Sync all cameras',\n                deliver: job && job.facts && job.facts.clips_held ? " in draw
        assert "await mxPost('recordings', '/jobs', { stamp, stage: act.dataset.act })" in page

    def test_the_ready_screens_sound_row_says_how_the_cleaning_is_going(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        now = page[page.index("function footageNow()"):page.index("function renderNow()")]
        assert 'const clean = stage("clean"),' in now
        row = now[now.index("if (audio) {"):now.index("const told =")]
        for words in ('". Cleaning " + Math.round((clean.progress || 0) * 100) + "%"', '". Cleaned"', '". Waiting to be cleaned"',
                      'clean.message || "The cleaning failed"'):
            assert words in row, words
        assert 'clean.state === "failed" ? "bad"' in row

    def test_this_recordings_pane_has_a_row_and_a_button_for_it(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert '<span class="ft-name">Sound</span><span class="ft-val" id="sb-ft-sound"></span>' in page
        assert '<button class="sb-btn ft-act" id="sb-ft-clean" onclick="footageDo(\'clean\')">Clean</button>' in page
        now = page[page.index("function footageNow()"):page.index("function renderNow()")]
        for words in ('row("Cleaning" + pct(clean), "busy", clean)', 'row("Cleaned", "")',
                      '"Waiting to be cleaned"', '"Recorded, not cleaned yet"'):
            assert words in now, words
        render = page[page.index("function renderFootage()"):page.index("async function footageDo(")]
        assert 'idle(n.clean) && n.can.includes("clean")' in render


class TestTheSettingsOnThePrompter:
    """What sound cleaning is, and every setting of it, in the menu's own group."""

    def page(self) -> str:
        return (STATIC / "index.html").read_text(encoding="utf-8")

    def test_it_is_under_sound_in_the_menu(self):
        page = self.page()
        assert "sound: ['sound', 'cleaning']" in page        # under Sound, after the microphone
        assert '<div class="mx-group" id="mx-cleaning"></div>' in page
        assert "cleaning: '/cleaning'" in page and "cleaning: ['cleaning', 'delivery']" in page

    def test_it_says_what_it_is(self):
        draw = self.page()
        draw = draw[draw.index("            cleaning(d) {"):draw.index("            help() {")]
        assert "mxCard('cleaning', 'Sound'," in draw
        assert "makes a clean copy of the sound beside the original" in draw
        assert "The original is never changed." in draw
        assert "'ffmpeg is not installed on the prompter, so nothing can be cleaned.'" in draw

    def test_every_setting_is_there(self):
        page = self.page()
        draw = page[page.index("            cleaning(d) {"):page.index("            help() {")]
        # "auto" is now Processing (after each recording, only when Clean is pressed, or off)
        for switch in ("cl-learn", "cl-plosives", "cl-breath_keep", "cl-check"):
            assert f"mxSwitch('{switch}'," in draw, switch
        for choice in [*cleaning.CHOICES, "noise_level"]:
            assert f"pick('{choice}'," in draw, choice
            assert f"'cl-{choice}': v => ['cleaning', '/cleaning', {{ {choice}: " in page, choice
        # The simple view, then More settings folded, in groups
        assert "mxCard('cleaning', 'The sound'," in draw and "mxFold('cleaning', 'clean-more', 'More settings'," in draw
        for group in ("Noise", "Breaths", "Mouth noise", "Tone", "Level and loudness", "Enhanced clean online", "Output"):
            assert f"mxSub('{group}')" in draw, group

    def test_the_choices_are_the_servers_and_every_one_has_a_name(self):
        draw = self.page()
        draw = draw[draw.index("            cleaning(d) {"):draw.index("            help() {")]
        assert "(choices[key] || []).map(v => [v, names[v] !== undefined ? names[v] : String(v)])" in draw
        for key, values in cleaning.CHOICES.items():
            at = draw.index(f"pick('{key}',")
            names = draw[at:draw.index("})", at)]
            for value in values:
                assert f"{value}: '" in names or f"'{value}': '" in names or f"{value}: c." in names, (key, value)

    def test_numbers_go_as_numbers(self):
        page = self.page()
        for key in ("rumble", "loudness", "ceiling", "bits"):
            assert f"'cl-{key}': v => ['cleaning', '/cleaning', {{ {key}: Number(v) }}]" in page, key

    def test_a_change_from_another_screen_shows_here(self):
        page = self.page()
        assert "case 'cleaning':\n                    mx.data.cleaning = data;\n                    mxRender('cleaning');" in page
