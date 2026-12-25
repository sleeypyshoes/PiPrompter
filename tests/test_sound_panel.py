"""
The Sound panel (HANDOVER-sound.md, Part G): Processing three ways (after
each recording, only when Clean is pressed, off: raw only), the simple
view's one Noise control, More settings folded in groups, and the
Enhanced row with Enhance now in the ready screen's "This recording".
"""

import asyncio
from pathlib import Path

import pytest

from autocue.cleaning import DEFAULTS, NOISE_LEVELS, Cleaner, noise_level, settings_of
from autocue.pipeline import Pipeline, Skip

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"


class TestProcessing:
    def test_after_each_recording_out_of_the_box(self):
        assert DEFAULTS["processing"] == "auto" and DEFAULTS["auto"] is True

    def test_the_old_switch_and_the_new_choice_stay_in_step(self):
        """Processing sets the old auto switch; the old switch still works (the ready screen's knob sends it)."""
        assert settings_of({}, {"processing": "manual"})["auto"] is False
        assert settings_of({}, {"processing": "off"})["auto"] is False
        assert settings_of({}, {"processing": "auto"})["auto"] is True
        assert settings_of({}, {"auto": False})["processing"] == "manual"
        assert settings_of({"processing": "manual"}, {"auto": True})["processing"] == "auto"
        assert settings_of({"processing": "off"}, {"auto": False})["processing"] == "off"     # off stays off

    def test_settings_saved_before_it_read_as_they_were(self):
        """A settings file with auto false and no processing: only when Clean is pressed."""
        assert settings_of({"auto": False})["processing"] == "manual"
        assert settings_of({"auto": True})["processing"] == "auto"

    def test_off_cleans_nothing(self, tmp_path):
        """Processing off: the clean stage skips, saying why."""
        cleaner = Cleaner(Pipeline(tmp_path), lambda stamp: [tmp_path / "run_01.wav"])
        cleaner.configure({}, {"processing": "off"})
        with pytest.raises(Skip, match="raw only"):
            asyncio.run(cleaner.work({"stamp": "s"}, cleaner.pipeline))

    def test_off_enhances_nothing_and_the_edit_is_raw(self):
        enhance = (Path(__file__).parents[1] / "src" / "autocue" / "enhance.py").read_text(encoding="utf-8")
        assert 'if settings.get("processing") == "off":\n            raise Skip("Sound processing is off: raw only")' in enhance
        server = (Path(__file__).parents[1] / "src" / "autocue" / "server.py").read_text(encoding="utf-8")
        assert 'if self.cleaning.settings.get("processing") == "off":\n            asked = "raw"' in server       # but for one kept by hand (test_clean_check.py)
        assert 'self.pipeline.wanted.add("enhance")' not in server      # it is never done but when it is asked for

    def test_a_profile_does_not_carry_it(self):
        """Processing is how the prompter works, not how a place sounds."""
        from autocue.profiles import NOT_KEPT
        assert "processing" in NOT_KEPT and "noise_level" in NOT_KEPT


class TestTheNoiseControl:
    def test_each_level_sets_the_strength_and_the_gaps_together(self):
        for name, sets in NOISE_LEVELS.items():
            s = settings_of({}, {"noise_level": name})
            assert {k: s[k] for k in sets} == sets and noise_level(s) == name

    def test_standard_is_the_voiceover_presets(self):
        """Out of the box it reads Standard, and choosing Standard keeps the preset."""
        assert noise_level(DEFAULTS) == "standard"
        assert settings_of({}, {"noise_level": "standard"})["preset"] == "voiceover"
        assert settings_of({}, {"noise_level": "strong"})["preset"] == "custom"

    def test_anything_else_is_custom(self):
        assert noise_level(settings_of({}, {"noise": "medium"})) == "custom"

    def test_it_is_shown_not_kept(self, tmp_path):
        """The screens get it with the settings and among the choices; the settings themselves do not keep it."""
        cleaner = Cleaner(Pipeline(tmp_path), lambda stamp: [])
        state = cleaner.state()
        assert state["settings"]["noise_level"] == "standard" and "noise_level" not in cleaner.settings
        assert state["choices"]["noise_level"] == ["very_gentle", "gentle", "standard", "strong", "custom"]
        assert set(state["noiseSays"]) == set(state["choices"]["noise_level"])


class TestThisRecording:
    def page(self):
        return (STATIC / "index.html").read_text(encoding="utf-8")

    def test_an_enhanced_row_with_enhance_now(self):
        page = self.page()
        assert 'id="sb-ft-r-enhanced"' in page and 'id="sb-ft-enhanced"' in page and "footageDo('enhance')" in page
        assert 'enhance: "enhance"' in page and 'btn("sb-ft-enhance"' in page
        assert "rows: { sound, enhanced, footage, edit, sent, pc }" in page

    def test_it_says_off_waiting_done_or_what_went_wrong(self):
        page = self.page()
        row = page[page.index("const enhanced = !open"):page.index('row("Not yet", "off");', page.index("const enhanced = !open"))]
        for words in ('"Enhancing" + pct(enhance)', 'row("Done", "")',
                      'enhance.message || "The enhanced clean failed"', 'row("Off", "off")', 'row("Waiting its turn", "busy")'):
            assert words in row, words


class TestTheMenu:
    def test_top_simple_and_more(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        draw = page[page.index("            cleaning(d) {"):page.index("            help() {")]
        assert draw.index("pick('processing'") < draw.index("mxPick('pf-pick'") < draw.index("mxBtn('sc-open', 'Sound check')")
        assert draw.index("mxBtn('sc-open'") < draw.index("pick('preset'") < draw.index("pick('noise_level'") < draw.index("mxFold(")
        assert "'sc-open': () =>" in page and "mxPick('cl-versions'" in page

    def test_the_phone_folds_more_settings_and_remembers(self):
        remote = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert "localStorage.setItem('autocue.cleanMore'" in remote and 'id="cl-more" hidden' in remote
        assert "processing: { auto: 'After each session', manual: 'Only when I press Clean', off: 'Off: raw only' }," in remote
