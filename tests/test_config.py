# Copyright © 2025 Ed Nutting
# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
Tests for configuration management, including scripts_folder functionality.
"""

import tempfile
from pathlib import Path

import pytest
import yaml

from autocue.config import (
    DEFAULT_CONFIG,
    Config,
    load_config,
    save_config,
)


def test_default_config_has_scripts_folder():
    """Verify scripts_folder is in default config."""
    assert "scripts_folder" in DEFAULT_CONFIG
    assert DEFAULT_CONFIG["scripts_folder"] is None


def test_load_config_with_scripts_folder():
    """Test loading config with scripts_folder set."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / ".autocue.yaml"
        test_scripts_path = Path(tmpdir) / "scripts"
        test_scripts_path.mkdir()

        # Write config with scripts_folder
        config_data = {
            "scripts_folder": str(test_scripts_path),
            "host": "127.0.0.1",
            "port": 8000,
        }
        with open(config_path, "w", encoding="utf-8") as f:
            yaml.dump(config_data, f)

        # Load and verify
        config = load_config(config_path)
        assert config["scripts_folder"] == str(test_scripts_path)


def test_load_config_without_scripts_folder():
    """Test loading config without scripts_folder uses default."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / ".autocue.yaml"

        # Write config without scripts_folder
        config_data = {
            "host": "127.0.0.1",
            "port": 8000,
        }
        with open(config_path, "w", encoding="utf-8") as f:
            yaml.dump(config_data, f)

        # Load and verify defaults to None
        config = load_config(config_path)
        assert config["scripts_folder"] is None


class TestPurpleToMidnight:
    """The look changed on 22 Dec 2026: a saved purple moves to Midnight once, and purple chosen after that stays."""

    SAVED = {"display": {"theme": "purple", "textColor": "#ABCDEF", "fontSize": 72}}

    def write(self, tmp_path, what):
        path = tmp_path / ".autocue.yaml"
        path.write_text(yaml.dump(what), encoding="utf-8")
        return path

    def test_a_saved_purple_moves_and_the_scripts_colours_stay(self, tmp_path):
        display = load_config(self.write(tmp_path, self.SAVED))["display"]
        assert (display["theme"], display["textColor"], display["fontSize"]) == ("midnight", "#ABCDEF", 72)

    def test_purple_chosen_afterwards_stays(self, tmp_path):
        path = self.write(tmp_path, self.SAVED)
        config = load_config(path)
        config["display"]["theme"] = "purple"
        assert save_config(config, path)
        assert load_config(path)["display"]["theme"] == "purple"

    def test_it_moves_until_something_is_saved(self, tmp_path):
        path = self.write(tmp_path, self.SAVED)
        assert [load_config(path)["display"]["theme"] for _ in range(2)] == ["midnight", "midnight"]
        save_config(load_config(path), path)
        assert load_config(path)["display"]["theme"] == "midnight"

    @pytest.mark.parametrize("theme", ["dark", "blue", "light"])
    def test_any_other_theme_is_left(self, tmp_path, theme):
        assert load_config(self.write(tmp_path, {"display": {"theme": theme}}))["display"]["theme"] == theme

    def test_an_odd_file_does_no_harm(self, tmp_path):
        assert load_config(self.write(tmp_path, {"display": None, "wordsPerLine": 3}))["wordsPerLine"] == 3
