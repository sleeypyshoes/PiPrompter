"""The version that is running is said in Settings, on the prompter and the remote (22 Dec 2026: it was said nowhere)."""

import re
from pathlib import Path

import pytest

import autocue

STATIC = Path(autocue.__file__).parent / "static"
ROOT = Path(__file__).parent.parent


def test_written_in_one_place():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dynamic = ["version"]' in text and '\nversion = "' not in text
    assert re.fullmatch(r"\d+\.\d+\.\d+", autocue.__version__)


@pytest.mark.parametrize("page", ["index.html", "remote.html"])
def test_each_settings_screen_asks_what_runs(page):
    text = (STATIC / page).read_text(encoding="utf-8")
    assert text.count('id="about"') == 1 and "ask('/system'), ask('/multicam')" in text
    assert autocue.__version__ not in re.findall(r"PiPrompter (\d+\.\d+\.\d+)", text)      # never typed into a page
    init = text[text.index("case 'init':"):][:80]
    assert "versionSay();" in init


def test_the_menu_builder_leaves_it_first():
    text = (STATIC / "remote.html").read_text(encoding="utf-8")
    settings = text[text.index('id="tab-settings"'):]
    assert settings.index('id="about"') < settings.index('class="section-title"')
