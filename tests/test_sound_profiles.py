"""
Sound profiles (HANDOVER-sound.md, Part D): a named set of every
cleaning setting and a room tone, by place. One Default out of the box;
the profile in use follows changes; choosing one brings back its
settings and room tone; saved in the settings file; noted in each
recording's session file; on both screens.
"""

import json
import time
from pathlib import Path

import numpy as np
import pytest

from autocue.profiles import DEFAULT, MOST, Profiles, safe_name
from autocue.wavs import wav_header

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
SETTINGS = {"auto": True, "preset": "voiceover", "engine": "deepfilter", "gaps": 10, "enhance": "off"}


def room_tone(path: Path, level: float = 0.001) -> Path:
    x = np.random.default_rng(3).normal(0, level, 48000 * 2).astype("<f4")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(wav_header(48000, len(x)) + x.tobytes())
    path.with_suffix(".json").write_text(json.dumps({"made": time.time() - 20 * 3600}))
    return path


@pytest.fixture
def made(tmp_path):
    p = Profiles(tmp_path / "profiles", tmp_path / "roomtone.wav")
    p.load(None, SETTINGS)
    return p, tmp_path


class TestOutOfTheBox:
    def test_one_default_profile_of_the_settings_as_they_are(self, made):
        """Nothing saved: one profile, Default, with the settings (less how the prompter works) and no room tone."""
        p, _ = made
        assert p.current == DEFAULT and list(p.items) == [DEFAULT]
        assert p.items[DEFAULT]["settings"] == {k: v for k, v in SETTINGS.items() if k != "auto"}
        assert p.items[DEFAULT]["room"] is False

    def test_saved_and_loaded_again(self, made):
        """What dump gives, load takes back, the profile in use included."""
        p, tmp = made
        p.save_as("Shed", {**SETTINGS, "gaps": 6})
        again = Profiles(tmp / "profiles", tmp / "roomtone.wav")
        again.load(json.loads(json.dumps(p.dump())), SETTINGS)
        assert again.current == "Shed" and again.items["Shed"]["settings"]["gaps"] == 6 and DEFAULT in again.items

    def test_a_bad_saved_section_falls_back_to_default(self, made):
        """Rubbish in the settings file: the Default profile, not a crash."""
        p, _ = made
        p.load({"current": "Nope", "list": {"": {"settings": {}}, "Bad": "x"}}, SETTINGS)
        assert list(p.items) == [DEFAULT] and p.current == DEFAULT


class TestChanges:
    def test_the_profile_in_use_follows_a_change(self, made):
        p, _ = made
        p.follow({**SETTINGS, "gaps": 15, "auto": False})
        assert p.items[DEFAULT]["settings"]["gaps"] == 15 and "auto" not in p.items[DEFAULT]["settings"]

    def test_save_as_takes_the_settings_and_the_room_tone(self, made):
        """Save as: the settings now and the room tone kept now, and it is then the one in use."""
        p, tmp = made
        room_tone(tmp / "roomtone.wav")
        assert p.save_as("  Home   office ", SETTINGS) == "Home office"
        assert p.current == "Home office" and p.items["Home office"]["room"]
        assert (tmp / "profiles" / "Home office.wav").read_bytes() == (tmp / "roomtone.wav").read_bytes()

    def test_choosing_brings_back_its_settings_and_room_tone(self, made):
        """Choosing a profile gives its settings, and its room tone is the one kept, fresh (it is that place's room)."""
        p, tmp = made
        room_tone(tmp / "roomtone.wav", 0.01)
        p.save_as("Shed", {**SETTINGS, "gaps": 6})
        (tmp / "roomtone.wav").unlink()
        p.use(DEFAULT)
        settings = p.use("Shed")
        assert settings["gaps"] == 6 and p.current == "Shed"
        from autocue.soundcheck import room_note
        assert room_note(tmp / "roomtone.wav")["fresh"]

    def test_a_room_tone_recorded_goes_to_the_profile_in_use(self, made):
        p, tmp = made
        room_tone(tmp / "roomtone.wav")
        p.keep_room()
        assert p.items[DEFAULT]["room"] and (tmp / "profiles" / "Default.wav").is_file()

    def test_rename_and_delete(self, made):
        """Renamed with its room tone; never the last one deleted; deleting the one in use moves to another."""
        p, tmp = made
        room_tone(tmp / "roomtone.wav")
        p.save_as("Shed", SETTINGS)
        assert p.rename("Shed", "Garden shed") == "Garden shed" and p.current == "Garden shed"
        assert (tmp / "profiles" / "Garden shed.wav").is_file() and not (tmp / "profiles" / "Shed.wav").exists()
        with pytest.raises(ValueError):
            p.rename("Garden shed", DEFAULT)
        p.delete("Garden shed")
        assert p.current == DEFAULT and not (tmp / "profiles" / "Garden shed.wav").exists()
        with pytest.raises(ValueError):
            p.delete(DEFAULT)

    def test_names_are_tidied_and_limited(self, made):
        p, _ = made
        assert safe_name("../../etc/passwd") == "etcpasswd" and safe_name("   ") == ""
        with pytest.raises(ValueError):
            p.save_as("  ", SETTINGS)
        for n in range(MOST - 1):
            p.save_as(f"Place {n}", SETTINGS)
        with pytest.raises(ValueError):
            p.save_as("One too many", SETTINGS)
        p.save_as("Place 3", SETTINGS)          # writing over one there already is allowed

    def test_unknown_names(self, made):
        p, _ = made
        with pytest.raises(KeyError):
            p.use("Nowhere")
        with pytest.raises(KeyError):
            p.delete("Nowhere")


class TestWired:
    def test_the_server_has_the_routes_and_follows_changes(self):
        text = (Path(__file__).parents[1] / "src" / "autocue" / "server.py").read_text(encoding="utf-8")
        assert "add_get('/profiles'" in text and "add_post('/profiles'" in text
        assert "self.profiles.follow(self.cleaning.settings)" in text and '"profiles": self.profiles.state()' in text

    def test_each_recording_notes_its_profile(self):
        text = (Path(__file__).parents[1] / "src" / "autocue" / "linecheck.py").read_text(encoding="utf-8")
        assert '"profile": self.profile' in text

    def test_on_the_phone(self):
        page = (STATIC / "remote.html").read_text(encoding="utf-8")
        for el in ("pf-pick", "pf-name", "pf-save", "pf-rename", "pf-delete", "sc-profile"):
            assert f'id="{el}"' in page
        assert "case 'profiles':" in page

    def test_on_the_prompter(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "mxPick('pf-pick'" in page and "'pf-new':" in page and "'pf-delete':" in page
        assert "extra: checkKeep" in page and "function checkKeep()" in page and "case 'profiles':" in page
