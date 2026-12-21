"""
The better offline cleaning (HANDOVER-sound.md, Part A): the gaps
between words, steady tones, plosives, clicks by place, DeepFilterNet,
the steeper rumble filter and the gaps turned down after the level.

The parts that need ffmpeg or DeepFilterNet itself are skipped where
they are not installed.
"""

import asyncio
import json
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

from autocue import cleaning, deepfilter, finding, shaping
from autocue.cleaning import DEFAULTS, PRESETS, clean_path, settings_of
from autocue.wavs import read_wav
from tests.test_cleaning import FFMPEG, a_read, level, needs_ffmpeg, write

DEEPFILTER = deepfilter.find()
needs_deepfilter = pytest.mark.skipif(DEEPFILTER is None or FFMPEG is None, reason="needs DeepFilterNet and ffmpeg")
RATE = 48000
OFF = {**PRESETS["post"], "bits": 32}       # nothing done: each test turns on what it is about


def settings(**change):
    return {**DEFAULTS, **OFF, **change}


def spectrum_at(x: np.ndarray, rate: int, hz: float) -> float:
    """Level (dB) of a frequency in a stretch of sound."""
    n = len(x)
    f = np.abs(np.fft.rfft(x * np.hanning(n)))
    k = int(round(hz * n / rate))
    return float(20 * np.log10(f[max(0, k - 2):k + 3].max() + 1e-12))


# ------------------------------------------------------------------ settings

class TestTheNewSettings:
    def test_out_of_the_box_deepfilter_at_full_strength_and_the_gaps_down_10_db(self):
        """the user's choice after the listen of 21 Dec: DeepFilterNet, nothing of the raw mixed back."""
        s = settings_of(None)
        assert (s["engine"], s["noise"], s["blend"]) == ("deepfilter", "auto", 0)
        assert (s["rumble"], s["tones"], s["plosives"], s["clicks"], s["eq"], s["gaps"]) == (80, "auto", True, "light", "natural", 10)

    def test_the_presets(self):
        assert PRESETS["podcast"]["gaps"] == 6 and PRESETS["podcast"]["plosives"] is True
        assert PRESETS["tidy"]["plosives"] is False and PRESETS["tidy"]["gaps"] == 0
        post = PRESETS["post"]
        assert post["engine"] == "off" and post["rumble"] == 0 and post["clicks"] == "off" and post["gaps"] == 0
        assert post["loudness"] == 0 and post["level"] == "off" and post["tones"] == "off"

    def test_the_blend_can_be_anything_offered(self):
        assert settings_of(DEFAULTS, {"blend": 10})["blend"] == 10
        assert settings_of(DEFAULTS, {"blend": 10})["preset"] == "custom"
        assert settings_of(DEFAULTS, {"blend": 11})["blend"] == 0

    def test_clicks_saved_as_on_or_off_still_read(self):
        """Saved before there were three ways: on is Light."""
        assert settings_of({"clicks": True})["clicks"] == "light" and settings_of({"clicks": True})["preset"] == "voiceover"
        assert settings_of({"clicks": False})["clicks"] == "off"

    def test_a_preset_saved_before_its_new_settings_keeps_its_name(self):
        """Just tidy, saved with the settings it had then, is still Just tidy (its gaps not turned down)."""
        old = {"preset": "tidy", "noise": "light", "learn": True, "rumble": 60, "clicks": False, "deess": "off",
               "level": "off", "loudness": 0, "ceiling": -1}
        s = settings_of(old)
        assert s["preset"] == "tidy" and s["gaps"] == 0 and s["plosives"] is False

    def test_the_engine(self):
        tool = ["deep-filter"]
        assert cleaning.engine_of(DEFAULTS, tool) == "deepfilter"
        assert cleaning.engine_of(DEFAULTS, None) == "classic"          # not installed: the classic one does it
        assert cleaning.engine_of({**DEFAULTS, "engine": "classic"}, tool) == "classic"
        assert cleaning.engine_of({**DEFAULTS, "engine": "off"}, tool) == "off"
        assert cleaning.engine_of({**DEFAULTS, "noise": "off"}, tool) == "off"


# ---------------------------------------------------------- gaps between words

class TestTheGapsBetweenWords:
    def test_from_the_words(self):
        """Gaps of a quarter second or more, less 60 ms beside each word; to the ends of the recording."""
        words = [(1.0, 1.5), (1.6, 2.0), (3.0, 3.5)]
        assert shaping.gaps_from_words(words, 5000, 1000) == [(0, 940), (2060, 2940), (3560, 5000)]

    def test_words_out_of_order_or_overlapping(self):
        assert shaping.gaps_from_words([(3.0, 3.5), (1.0, 2.1), (2.0, 2.2)], 4000, 1000) == [(0, 940), (2260, 2940), (3560, 4000)]

    def test_no_words(self):
        assert shaping.gaps_from_words([], 4000, 1000) == []

    def test_from_the_level(self):
        """Three tenths or more well under the speech, less a tenth each side; at the ends, to the end."""
        db = np.array([-60] * 5 + [-20] * 4 + [-60] * 3 + [-20] * 2 + [-60] * 2 + [-20] + [-60] * 4, dtype=float)
        power = 10 ** (db / 10)
        gaps = shaping.gaps_from_level(power, 100, len(db) * 100, -60.0, -20.0)
        assert gaps == [(0, 400), (1000, 1100), (1800, 2100)]

    def test_which_tenths_lie_inside(self):
        got = shaping.inside([(150, 520)], 100, 8)
        assert list(got) == [False, False, True, True, True, False, False, False]

    def test_the_weights_turn_smoothly_and_are_the_same_a_piece_at_a_time(self):
        spans = [(100, 300), (500, 520)]
        w = shaping.weights(0, 700, spans, 40)
        assert w[0] == 0 and w[99] == 0 and w[300] == 0 and w[699] == 0
        assert np.all(w[140:260] == 1) and 0 < w[100] < 0.1 and 0 < w[299] < 0.1
        assert np.all(np.diff(w[100:140]) > 0)
        assert w[510] == pytest.approx(1.0, abs=0.1) and w[500] < 0.2      # too short for 40 each side: half of it
        pieces = np.concatenate([shaping.weights(0, 250, spans, 40), shaping.weights(250, 450, spans, 40)])
        assert np.array_equal(pieces, w)

    def test_the_gain_never_goes_to_silence(self):
        g = shaping.gain_curve(0, 400, [(0, 400)], 10, 20)
        assert g[200] == pytest.approx(10 ** (-10 / 20), rel=1e-5) and g.min() > 0.3

    def test_the_take_log_says_when_the_words_were_said_in_each_run(self, tmp_path):
        from autocue.linecheck import LineCheck

        async def nobody(message):
            return None
        stamp = "2026-12-06_10-00-00"
        run, other = f"audio_{stamp}/run_01_10-00-01.wav", f"audio_{stamp}/run_02_10-05-00.wav"
        takes = [
            {"id": 1, "sentence": 0, "master": run, "masterAt": 2.0, "audioLead": 0.5,
             "words": [["hello", 0, 400], ["there", 500, 900]], "duration": 1.0},
            {"id": 2, "sentence": 1, "master": run, "masterAt": 10.0, "audioLead": 0.25, "duration": 2.0},   # no words
            {"id": 3, "sentence": 2, "master": other, "masterAt": 1.0, "duration": 3.0},                    # none in its run
            {"id": 4, "sentence": 3, "duration": 1.0},                                                       # no run
        ]
        (tmp_path / f"session_{stamp}.json").write_text(json.dumps({"masters": []}))
        (tmp_path / f"lines_{stamp}.jsonl").write_text("\n".join(json.dumps(t) for t in takes) + "\n{broken\n")
        check = LineCheck(tmp_path, nobody)
        said = check.speech_in_runs(stamp)
        assert list(said) == [run]
        assert said[run] == [(2.5, 2.9), (3.0, 3.4), (10.25, 12.25)]
        assert check.speech_in_runs("../x") == {} and check.speech_in_runs("2001-01-01_00-00-00") == {}


# ----------------------------------------------------------------------- tones

def a_hum(seconds=12.0, tones=(41.0, 47.0, 53.0), seed=4):
    """A read over a fan: hiss, three steady low notes, and the voice in bursts."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(RATE * seconds)) / RATE
    noise = 0.002 * rng.standard_normal(len(t)) + sum(0.004 * np.sin(2 * np.pi * f * t + i) for i, f in enumerate(tones))
    voice = sum(np.sin(2 * np.pi * f * t + i) / (i + 1) for i, f in enumerate((180, 360, 720, 1440, 2600)))
    voice = (voice + 0.6 * rng.standard_normal(len(t))) * 0.12 * (0.6 + 0.4 * np.sin(2 * np.pi * 3.1 * t))
    speaking = ((t >= 2) & (t < 6)) | ((t >= 8) & (t < seconds - 1))
    return (voice * speaking + noise).astype(np.float32)


class TestSteadyTones:
    def test_a_fans_notes_are_found(self, tmp_path):
        """As in Test 6: 41, 47 and 53 Hz."""
        path = write(tmp_path / "run.wav", a_hum())
        found = finding.find_tones(path, cleaning.survey(path))
        for hz in (41.0, 47.0, 53.0):
            assert any(abs(f - hz) <= 1.0 for f in found), (hz, found)
        assert len(found) <= 6

    def test_mains_hum(self, tmp_path):
        path = write(tmp_path / "run.wav", a_hum(tones=(50.0, 100.0, 150.0)))
        found = finding.find_tones(path, cleaning.survey(path))
        assert sorted(round(f) for f in found)[:3] == [50, 100, 150], found

    def test_none_in_plain_hiss(self, tmp_path):
        path = write(tmp_path / "run.wav", a_hum(tones=()))
        assert finding.find_tones(path, cleaning.survey(path)) == []

    def test_the_notch_is_narrow(self):
        assert finding.notch_width(41) == 2.0 and finding.notch_width(500) == 10.0


# -------------------------------------------------------------------- plosives

def with_a_thump(at=8.0):
    x = a_hum(tones=())
    n = int(0.04 * RATE)
    s = int(at * RATE)
    x[s:s + n] += (0.35 * np.sin(2 * np.pi * 45 * np.arange(n) / RATE) * np.hanning(n)).astype(np.float32)
    return x


class TestPlosives:
    def test_a_thump_at_a_words_start_is_found(self, tmp_path):
        path = write(tmp_path / "run.wav", with_a_thump())
        look = cleaning.survey(path)
        found = finding.find_plosives(path, look, starts=[2 * RATE, 8 * RATE])
        assert len(found) == 1 and found[0][0] <= 8 * RATE + int(0.02 * RATE) <= found[0][1], found
        assert found[0][1] - found[0][0] >= int(0.08 * RATE)

    def test_found_with_no_words_written_down(self, tmp_path):
        path = write(tmp_path / "run.wav", with_a_thump())
        found = finding.find_plosives(path, cleaning.survey(path))
        assert len(found) == 1 and abs(found[0][0] - 8 * RATE) < 0.05 * RATE, found

    def test_a_voiced_word_with_low_notes_that_carry_on_is_not_one(self, tmp_path):
        """A deep voice starting a word: its low notes (here 70 Hz) jump up as a pop does, but go on."""
        x = a_hum(tones=())
        t = np.arange(len(x)) / RATE
        x += (0.08 * np.sin(2 * np.pi * 70 * t) * ((t >= 8) & (t < 11))).astype(np.float32)
        path = write(tmp_path / "run.wav", x)
        assert finding.find_plosives(path, cleaning.survey(path), starts=[2 * RATE, 8 * RATE]) == []

    def test_none_where_there_is_none(self, tmp_path):
        path = write(tmp_path / "run.wav", a_hum(tones=()))
        assert finding.find_plosives(path, cleaning.survey(path), starts=[2 * RATE, 8 * RATE]) == []

    def test_one_away_from_any_word_start_is_left(self, tmp_path):
        path = write(tmp_path / "run.wav", with_a_thump(at=4.0))
        assert finding.find_plosives(path, cleaning.survey(path), starts=[2 * RATE, 8 * RATE]) == []

    def test_treated_there_and_nowhere_else(self, tmp_path):
        x = with_a_thump()
        raw = tmp_path / "x.f32"
        raw.write_bytes(x.astype("<f4").tobytes())
        span = (8 * RATE - 480, 8 * RATE + int(0.11 * RATE))
        assert shaping.treat_stretches(raw, [span], RATE, finding.PLOSIVE_CUT) == 1
        y = np.fromfile(raw, dtype="<f4")
        assert len(y) == len(x)
        here = slice(8 * RATE, 8 * RATE + int(0.04 * RATE))
        assert spectrum_at(x[here], RATE, 45) - spectrum_at(y[here], RATE, 45) >= 15
        away = np.r_[0:span[0] - 3000, span[1] + 3000:len(x)]
        assert np.array_equal(x[away], y[away])

    def test_the_high_pass_does_not_move_the_sound(self):
        t = np.arange(4800) / RATE
        x = np.sin(2 * np.pi * 1000 * t).astype(np.float32)
        y = shaping.highpass(x, RATE, 150.0)
        assert np.abs(x[1000:3800] - y[1000:3800]).max() < 0.01


# -------------------------------------------------------- DeepFilterNet's runner

FAKE = textwrap.dedent("""
    import sys, wave
    from pathlib import Path
    import numpy as np
    from autocue.wavs import read_wav
    args = sys.argv[1:]
    if "--fail" in str(Path(args[-1]).parent):
        sys.exit("panicked: something")
    out = Path(args[args.index("-o") + 1]); out.mkdir(parents=True, exist_ok=True)
    rate, x = read_wav(Path(args[-1]))
    assert rate == 48000, rate
    open(out.parent / "told.txt", "w").write(" ".join(args[:-1]))
    y = np.clip(np.round(x[:-1440] * 0.5 * 32767), -32768, 32767).astype("<i2")
    w = wave.open(str(out / Path(args[-1]).name), "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
    w.writeframes(y.tobytes()); w.close()
""")


@pytest.fixture
def fake_tool(tmp_path):
    script = tmp_path / "fake_df.py"
    script.write_text(FAKE)
    return [sys.executable, str(script)]


class TestRunningDeepFilterNet:
    def test_it_comes_back_the_same_length_with_its_gain_taken_off(self, tmp_path, fake_tool):
        x = (0.05 * np.sin(2 * np.pi * 300 * np.arange(RATE * 2) / RATE)).astype(np.float32)
        src, dst = tmp_path / "in.f32", tmp_path / "out.f32"
        src.write_bytes(x.astype("<f4").tobytes())
        said = []
        facts = asyncio.run(deepfilter.run(fake_tool, src, dst, RATE, len(x), tell=said.append))
        y = np.fromfile(dst, dtype="<f4")
        assert len(y) == len(x)
        # Raised to -1 dBFS on the way in, so its 16-bit file keeps the detail; taken back down after
        assert np.abs(y[:-1440] - 0.5 * x[:-1440]).max() < 2e-5
        assert np.all(y[-1440:] == 0)        # the end it leaves off, filled with silence
        assert said[-1] == 1.0 and "took" in facts
        assert not (tmp_path / ".out.f32.df").exists()          # its working folder is cleared away

    def test_the_most_it_takes_off_and_some_of_the_sound_mixed_back(self, tmp_path, fake_tool):
        x = (0.1 * np.sin(2 * np.pi * 300 * np.arange(RATE) / RATE)).astype(np.float32)
        src, dst = tmp_path / "in.f32", tmp_path / "out.f32"
        src.write_bytes(x.astype("<f4").tobytes())
        seen = tmp_path / "seen"

        async def go():
            # The fake writes what it was told beside its output folder: keep a copy before it is cleared away
            import autocue.deepfilter as d
            real = d.shutil.rmtree

            def keep(path, ignore_errors=False):
                told = Path(path) / "told.txt"
                if told.exists():
                    seen.write_text(told.read_text())
                real(path, ignore_errors=ignore_errors)
            d.shutil.rmtree = keep
            try:
                return await deepfilter.run(fake_tool, src, dst, RATE, len(x), limit=20, blend=0.1)
            finally:
                d.shutil.rmtree = real
        asyncio.run(go())
        y = np.fromfile(dst, dtype="<f4")
        assert np.abs(y[:-1440] - (0.9 * 0.5 + 0.1) * x[:-1440]).max() < 5e-5
        told = seen.read_text().split()
        assert "-D" in told and told[told.index("-a") + 1] == "20"

    @needs_ffmpeg
    def test_another_rate_goes_to_48_khz_and_back(self, tmp_path, fake_tool):
        rate = 44100
        x = (0.05 * np.sin(2 * np.pi * 300 * np.arange(rate * 2) / rate)).astype(np.float32)
        src, dst = tmp_path / "in.f32", tmp_path / "out.f32"
        src.write_bytes(x.astype("<f4").tobytes())
        asyncio.run(deepfilter.run(fake_tool, src, dst, rate, len(x), ffmpeg=FFMPEG))
        y = np.fromfile(dst, dtype="<f4")
        assert len(y) == len(x)
        mid = slice(rate // 2, rate)
        assert np.abs(y[mid] - 0.5 * x[mid]).max() < 1e-3          # in step: no shift from going there and back

    def test_a_failure_says_so_and_leaves_nothing(self, tmp_path, fake_tool):
        src, dst = tmp_path / "x--fail.f32", tmp_path / "out--fail.f32"
        src.write_bytes(np.zeros(RATE, dtype="<f4").tobytes())
        with pytest.raises(RuntimeError, match="DeepFilterNet: panicked"):
            asyncio.run(deepfilter.run(fake_tool, src, dst, RATE, RATE))
        assert sorted(p.name for p in tmp_path.iterdir()) == ["fake_df.py", "x--fail.f32"]

    def test_where_it_is_looked_for(self, tmp_path, monkeypatch):
        tool = tmp_path / "deep-filter"
        tool.write_bytes(b"")
        monkeypatch.setenv("AUTOCUE_DEEPFILTER", str(tool))
        assert deepfilter.find() == [str(tool)]


# --------------------------------------------------------------- the whole chain

def run_clean(tmp_path, sound, s, rate=RATE, **kw):
    raw = write(tmp_path / "run.wav", sound, rate=rate)
    report = asyncio.run(cleaning.clean(raw, clean_path(raw), s, ffmpeg=FFMPEG, **kw))
    return raw, read_wav(raw)[1], read_wav(clean_path(raw))[1], report


@needs_ffmpeg
class TestTheChain:
    def test_the_rumble_filter_takes_much_more_off_below_it(self, tmp_path):
        """24 dB an octave: 41 Hz under an 80 Hz filter comes down 20 dB or more (12 dB an octave took 11)."""
        t = np.arange(RATE * 4) / RATE
        x = (0.1 * np.sin(2 * np.pi * 41 * t) + 0.1 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
        _, a, b, _ = run_clean(tmp_path, x, settings(rumble=80))
        mid = slice(RATE, 3 * RATE)
        drop41 = spectrum_at(a[mid], RATE, 41) - spectrum_at(b[mid], RATE, 41)
        drop1k = spectrum_at(a[mid], RATE, 1000) - spectrum_at(b[mid], RATE, 1000)
        assert drop41 - drop1k >= 20, (drop41, drop1k)

    def test_a_fans_notes_are_notched_out(self, tmp_path):
        _, a, b, report = run_clean(tmp_path, a_hum(tones=(120.0, 240.0)), settings(tones="auto"))
        assert any(abs(f - 120) <= 1 for f in report["tones"]) and any(abs(f - 240) <= 1 for f in report["tones"])
        pause = slice(int(6.3 * RATE), int(7.7 * RATE))
        assert spectrum_at(a[pause], RATE, 120) - spectrum_at(b[pause], RATE, 120) >= 15

    def test_the_gaps_between_words_are_turned_down_after_the_level(self, tmp_path):
        """By the amount asked (here 10 dB), the speech left alone; from the words written down."""
        words = [(2.0 + i * 0.5, 2.0 + i * 0.5 + 0.45) for i in range(8)] + [(8.0 + i * 0.5, 8.0 + i * 0.5 + 0.45) for i in range(6)]
        s = settings(level="gentle", loudness=-16, gaps=10)
        (tmp_path / "down").mkdir()
        (tmp_path / "flat").mkdir()
        _, a, b, report = run_clean(tmp_path / "down", a_read(), s, words=words)
        flat = run_clean(tmp_path / "flat", a_read(), {**s, "gaps": 0}, words=words)[2]
        pause, speech = slice(int(6.3 * RATE), int(7.7 * RATE)), slice(9 * RATE, 10 * RATE)
        assert level(flat[pause]) - level(b[pause]) == pytest.approx(10, abs=1.0)
        assert level(flat[speech]) == pytest.approx(level(b[speech]), abs=0.3)
        assert len(b) == len(a) and report["lowered"] == 10 and report["gaps"]["from"] == "words"
        before, after = report["floor_gaps"]["before"], report["floor_gaps"]["after"]
        assert before is not None and after is not None

    def test_with_no_words_the_gaps_come_from_the_level(self, tmp_path):
        _, _, _, report = run_clean(tmp_path, a_read(), settings(gaps=6))
        assert report["gaps"]["from"] == "level" and report["gaps"]["count"] >= 2 and report["lowered"] == 6

    def test_clicks_by_place_and_plosives_keep_it_the_same_length(self, tmp_path):
        _, a, b, report = run_clean(tmp_path, with_a_thump(), settings(clicks="strong", plosives=True))
        assert len(a) == len(b) and report["plosives"] == 1 and report["clicks"] == "strong"
        assert report["plosives_at"] and abs(report["plosives_at"][0] - 8.0) < 0.05
        quiet = np.r_[0:int(1.8 * RATE)]
        # The harder remover in the gaps takes a little off the hiss itself, never adds to it
        assert level(a[quiet]) - 2.0 <= level(b[quiet]) <= level(a[quiet]) + 0.2

    def test_leave_it_for_post_is_the_same_sound(self, tmp_path):
        _, a, b, report = run_clean(tmp_path, a_read(), settings())
        assert len(a) == len(b) and float(np.abs(a - b).max()) < 1e-4
        assert report["engine"] == "off" and report["gaps"]["from"] == "level"

    def test_the_classic_engine_learns_from_the_gaps(self, tmp_path):
        words = [(2.0, 5.9), (8.0, 10.9)]
        _, a, b, report = run_clean(tmp_path, a_read(), settings(engine="classic", noise="medium", learn=True, rumble=80), words=words)
        assert report["engine"] == "classic" and report["learnt"] is True and report["noise"] == 12
        pause, speech = slice(int(6.3 * RATE), int(7.7 * RATE)), slice(9 * RATE, 10 * RATE)
        assert (level(b[speech]) - level(b[pause])) - (level(a[speech]) - level(a[pause])) >= 6

    def test_deepfilter_failing_hands_the_work_to_the_classic_one(self, tmp_path, fake_tool):
        raw = write(tmp_path / "run--fail.wav", a_read(seconds=6.0))
        report = asyncio.run(cleaning.clean(raw, clean_path(raw), settings(engine="deepfilter", noise="auto"),
                                            ffmpeg=FFMPEG, deepfilter=fake_tool))
        assert report["engine"] == "classic" and "panicked" in report["fallback"]
        assert len(read_wav(clean_path(raw))[1]) == len(read_wav(raw)[1])


def in_step(a, b, rate, low=1000, high=4000):
    """
    How far the clean sound lies from the raw, in samples. Measured above
    1 kHz: below it the rumble filter (two stages) and DeepFilterNet turn
    the phase by 2 or 3 samples' worth (measured 21 Dec), which moves
    nothing in time.
    """
    n = 1 << 17
    start = rate * 8

    def band(x):
        f, hz = np.fft.rfft(x), np.fft.rfftfreq(n, 1 / rate)
        f[(hz < low) | (hz > high)] = 0
        return f
    c = np.fft.irfft(band(b[start:start + n].astype(np.float64)) * np.conj(band(a[start:start + n].astype(np.float64))))
    lag = int(np.argmax(np.abs(c)))
    return lag - n if lag > n // 2 else lag


@needs_deepfilter
class TestWithDeepFilterNet:
    """With the real program: out of the box, at both rates."""

    @pytest.fixture(scope="class")
    def made(self, tmp_path_factory):
        folder = tmp_path_factory.mktemp("df")
        out = {}
        for rate in (44100, 48000):
            raw = write(folder / f"run_{rate}.wav", a_read(rate=rate), rate=rate, bits=24 if rate == 44100 else 32)
            report = asyncio.run(cleaning.clean(raw, clean_path(raw), DEFAULTS, ffmpeg=FFMPEG, deepfilter=DEEPFILTER))
            out[rate] = (raw, report)
        return out

    def test_it_is_used_and_nothing_is_left_lying_about(self, made):
        for raw, report in made.values():
            assert report["engine"] == "deepfilter" and report["noise"] == 100 and report["blend"] == 0
            assert sorted(p.name for p in raw.parent.iterdir() if raw.stem in p.name) == sorted([clean_path(raw).name, raw.name])

    def test_the_same_length_and_in_step(self, made):
        for rate, (raw, _) in made.items():
            a, b = read_wav(raw)[1], read_wav(clean_path(raw))[1]
            assert len(a) == len(b)
            assert abs(in_step(a, b, rate)) <= 2

    def test_far_less_noise_between_the_words(self, made):
        for rate, (raw, report) in made.items():
            a, b = read_wav(raw)[1], read_wav(clean_path(raw))[1]
            pause, speech = slice(int(rate * 6.3), int(rate * 7.7)), slice(rate * 9, rate * 10)
            before, after = level(a[speech]) - level(a[pause]), level(b[speech]) - level(b[pause])
            assert after >= before + 15, (rate, before, after)
            assert abs(report["loudness"] - (-16)) <= 1.0


# ---------------------------------------------------------------------- breaths

def band_noise(n, low, high, seed):
    """Noise with only the frequencies between low and high in it."""
    rng = np.random.default_rng(seed)
    f = np.fft.rfft(rng.standard_normal(n))
    hz = np.fft.rfftfreq(n, 1 / RATE)
    f[(hz < low) | (hz > high)] = 0
    x = np.fft.irfft(f, n)
    return x / np.sqrt(np.mean(x ** 2))


def with_a_breath(at=7.3, seconds=0.4, size=0.012, s_sound=False, seed=7):
    """
    A read (pauses 0 to 2 s and 6 to 8 s) with a breath in the second
    pause, a rise and fall of breathy noise between 1 and 6 kHz, ending
    well before the voice comes back. `s_sound`: a soft "s" (4 to 8 kHz)
    running straight into the voice at 8 s, which is not a breath.
    """
    x = a_read().astype(np.float64)
    n = int(seconds * RATE)
    s = int(at * RATE)
    x[s:s + n] += size * band_noise(n, 1000, 6000, seed) * np.hanning(n) * np.sqrt(2)
    if s_sound:
        m = int(0.15 * RATE)
        x[8 * RATE - m:8 * RATE] += 0.02 * band_noise(m, 4000, 8000, seed + 1) * np.hanning(2 * m)[:m] * np.sqrt(2)
    return x.astype(np.float32)


WORDS = [(2.0 + i * 0.5, 2.0 + i * 0.5 + 0.45) for i in range(8)] + [(8.0 + i * 0.5, 8.0 + i * 0.5 + 0.45) for i in range(6)]
BREATH = slice(int(7.4 * RATE), int(7.6 * RATE))           # the middle of it


def breaths_in(path, words=WORDS):
    look = cleaning.survey(path)
    gaps, _ = cleaning.gaps_of(look, words)
    return finding.find_breaths(path, look, gaps if words else cleaning.quiet_enough(look))


class TestFindingBreaths:
    def test_a_breath_in_a_pause_is_found(self, tmp_path):
        found = breaths_in(write(tmp_path / "run.wav", with_a_breath()))
        assert len(found) == 1, found
        a, b = found[0]
        assert 7.25 * RATE <= a <= 7.45 * RATE and 7.55 * RATE <= b <= 7.75 * RATE

    def test_found_with_no_words_written_down(self, tmp_path):
        found = breaths_in(write(tmp_path / "run.wav", with_a_breath()), words=None)
        assert len(found) == 1 and abs(found[0][0] - 7.35 * RATE) < 0.12 * RATE, found

    def test_a_soft_s_running_into_a_word_is_not_one(self, tmp_path):
        found = breaths_in(write(tmp_path / "run.wav", with_a_breath(s_sound=True)), words=None)
        assert all(b < 7.85 * RATE for _, b in found), found
        assert len(found) == 1

    def test_none_in_plain_hiss(self, tmp_path):
        assert breaths_in(write(tmp_path / "run.wav", a_read())) == []

    def test_too_long_to_be_a_breath(self, tmp_path):
        """A second and a half of breathy noise is something else (wind, a page turned)."""
        assert breaths_in(write(tmp_path / "run.wav", with_a_breath(at=6.2, seconds=1.5))) == []

    def test_too_short(self, tmp_path):
        assert breaths_in(write(tmp_path / "run.wav", with_a_breath(seconds=0.08))) == []

    def test_only_looked_for_where_it_is_allowed(self, tmp_path):
        path = write(tmp_path / "run.wav", with_a_breath())
        assert finding.find_breaths(path, cleaning.survey(path), [(0, 2 * RATE)]) == []

    def test_on_a_real_recording(self):
        """Test 6 run 2, the user over his PC fan: a few found, each a breath's length."""
        real = Path(__file__).parents[2] / "takes" / "cleaning-test" / "Test 6 run 2 - raw.wav"
        if not real.is_file():
            pytest.skip("Test 6 is on the PC only")
        look = cleaning.survey(real)
        found = finding.find_breaths(real, look, cleaning.quiet_enough(look))
        assert 1 <= len(found) <= 10
        assert all(0.15 <= (b - a) / look["rate"] <= 0.8 for a, b in found)


class TestTreatingBreaths:
    def test_the_breath_before_a_long_line_can_be_kept(self):
        breaths = [(int(1.0 * RATE), int(1.4 * RATE)), (int(5.0 * RATE), int(5.4 * RATE))]
        lines = [(1.7, 25), (5.6, 8)]
        assert cleaning.kept_breaths(breaths, lines, RATE) == [breaths[0]]
        assert cleaning.kept_breaths(breaths, [(9.0, 30)], RATE) == []
        assert cleaning.kept_breaths(breaths, None, RATE) == []

    def test_the_last_step_leaves_breaths_as_their_own_treatment_made_them(self):
        """The gaps are turned down, but not the breaths in them: Leave leaves them, and none goes down twice."""
        gaps = [(0, 4 * RATE)]
        breaths = [(int(1.0 * RATE), int(1.5 * RATE))]
        g = cleaning.final_gain(0, 4 * RATE, gaps, 10, breaths, RATE)
        assert g[int(1.25 * RATE)] == pytest.approx(1.0)
        assert g[int(3.0 * RATE)] == pytest.approx(10 ** -0.5, abs=1e-4)
        assert g.min() >= 10 ** -0.5 - 1e-4

    def test_the_rest_is_left_alone(self, tmp_path):
        x = with_a_breath().astype(np.float32)
        src, out = tmp_path / "a.f32", tmp_path / "b.f32"
        src.write_bytes(x.astype("<f4").tobytes())
        cleaning.treat_breaths(src, out, [(int(7.3 * RATE), int(7.7 * RATE))], "reduce", 10, None, RATE, len(x))
        y = np.fromfile(out, dtype="<f4")
        away = np.r_[0:int(7.2 * RATE), int(7.8 * RATE):len(x)]
        assert len(y) == len(x) and np.array_equal(x[away], y[away])
        assert level(x[BREATH]) - level(y[BREATH]) == pytest.approx(10, abs=0.5)


@needs_ffmpeg
class TestBreathsInTheChain:
    def clean(self, tmp_path, name, **s):
        (tmp_path / name).mkdir()
        return run_clean(tmp_path / name, with_a_breath(), settings(**s), words=WORDS)

    def test_turned_down_by_the_amount_asked(self, tmp_path):
        _, _, left, r0 = self.clean(tmp_path, "leave", breaths="leave")
        _, raw, down, report = self.clean(tmp_path, "down", breaths="reduce", breath_db=10)
        assert len(down) == len(raw)
        # The breath is 6 dB or so over the hiss, which is not turned down: it comes down most of the way to it
        assert level(left[BREATH]) - level(down[BREATH]) >= 5
        speech = slice(9 * RATE, 10 * RATE)
        assert level(left[speech]) == pytest.approx(level(down[speech]), abs=0.1)
        b = report["breaths"]
        assert (b["found"], b["treated"], b["how"], b["db"]) == (1, 1, "reduce", 10)
        assert r0["breaths"]["found"] == 1 and r0["breaths"]["treated"] == 0
        assert 7.2 <= b["at"][0][0] <= 7.5

    def test_replaced_with_the_room_never_silence(self, tmp_path):
        _, raw, room, report = self.clean(tmp_path, "room", breaths="replace")
        pause = slice(int(6.3 * RATE), int(7.1 * RATE))
        assert report["breaths"]["how"] == "replace"
        assert abs(level(room[BREATH]) - level(raw[pause])) <= 3
        assert level(room[BREATH]) > level(raw[pause]) - 6

    def test_found_but_left_in_leave_it_for_post(self, tmp_path):
        _, raw, out, report = self.clean(tmp_path, "post")
        assert report["breaths"]["found"] == 1 and report["breaths"]["treated"] == 0
        assert float(np.abs(raw - out).max()) < 1e-4

    def test_kept_before_a_long_line(self, tmp_path):
        (tmp_path / "k").mkdir()
        _, _, _, report = run_clean(tmp_path / "k", with_a_breath(), settings(breaths="reduce", breath_keep=True),
                                    words=WORDS, lines=[(8.0, 24)])
        assert report["breaths"]["kept"] == 1 and report["breaths"]["treated"] == 0

    def test_breaths_given_are_not_looked_for_again(self, tmp_path, monkeypatch):
        def no(*a, **k):
            raise AssertionError("looked for again")
        monkeypatch.setattr(cleaning, "find_breaths", no)
        (tmp_path / "g").mkdir()
        _, _, _, report = run_clean(tmp_path / "g", with_a_breath(), settings(breaths="reduce"), words=WORDS,
                                    breaths=[(7.3, 7.7)])
        assert report["breaths"]["found"] == 1 and report["breaths"]["at"] == [[7.3, 7.7]]


class TestBreathsInTheTakeLog:
    STAMP = "2026-12-06_10-00-00"

    def check(self, tmp_path):
        from autocue.linecheck import LineCheck

        async def nobody(message):
            return None
        run = f"audio_{self.STAMP}/run_01_10-00-01.wav"
        takes = [{"id": 1, "sentence": 0, "master": run, "masterAt": 2.0, "audioLead": 0.5, "text": "One two three.", "duration": 1.0},
                 {"id": 2, "sentence": 1, "master": run, "masterAt": 9.0, "text": " ".join(["word"] * 22), "duration": 5.0}]
        (tmp_path / f"session_{self.STAMP}.json").write_text(json.dumps({"masters": [{"file": run, "at": 1.0}]}))
        (tmp_path / f"lines_{self.STAMP}.jsonl").write_text("\n".join(json.dumps(t) for t in takes) + "\n")
        return LineCheck(tmp_path, nobody), run

    def test_where_each_line_begins_and_how_long_it_is(self, tmp_path):
        check, run = self.check(tmp_path)
        assert check.lines_in_runs(self.STAMP) == {run: [(2.5, 3), (9.0, 22)]}
        assert check.lines_in_runs("../x") == {}

    def test_the_breaths_go_into_the_session_file(self, tmp_path):
        check, run = self.check(tmp_path)
        assert check.note_breaths(self.STAMP, run, [[1.25, 1.5]]) is True
        about = json.loads((tmp_path / f"session_{self.STAMP}.json").read_text())
        assert about["masters"][0]["breaths"] == [[1.25, 1.5]] and about["masters"][0]["at"] == 1.0
        assert check.note_breaths(self.STAMP, "audio_x/run_09.wav", []) is False
        assert check.note_breaths("../x", run, []) is False
