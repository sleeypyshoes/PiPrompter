"""The installed copy (packaging/start.py), and the speech model that comes with it."""

import importlib.util
import json
import os
import socket
import sys
from pathlib import Path

import pytest

from autocue import suite
from autocue.config import load_config
from autocue.providers import is_model_downloaded
from autocue.providers.vosk_provider import VoskProvider, model_folder

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def start(tmp_path, monkeypatch):
    """packaging/start.py, with a home and a shared folder of the test's own."""
    monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "Studio"))
    monkeypatch.setenv("PIPROMPTER_HOME", str(tmp_path / "PiPrompter"))
    spec = importlib.util.spec_from_file_location("start", ROOT / "packaging/start.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestInstalledCopy:
    def test_the_first_start_makes_settings_and_later_ones_leave_them(self, start, tmp_path, monkeypatch):
        """British English, and this computer alone until somebody at it lets phones in; whatever the person has set stays."""
        monkeypatch.chdir(tmp_path)
        start.first_settings()
        made = load_config()
        assert made["transcription"]["model_id"] == "vosk-en-gb-small" and made["host"] == "0.0.0.0"
        assert made["network"] == {"others": False}
        (tmp_path / ".autocue.yaml").write_text("host: 127.0.0.1\n", encoding="utf-8")
        start.first_settings()
        assert load_config()["host"] == "127.0.0.1"
        assert load_config()["network"] == {"others": True}       # a copy from before the switch, and the Pi: as they were

    def test_a_new_computer_asks_for_no_pin_and_one_with_multicam_goes_on_asking(self, start, tmp_path, monkeypatch):
        """The settings file it writes itself isn't taken for an older PiPrompter's."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
        monkeypatch.chdir(tmp_path)
        switch = tmp_path / "Studio/security.json"
        start.first_settings()
        assert json.loads(switch.read_text(encoding="utf-8"))["pin_required"] is False
        switch.unlink()
        (tmp_path / ".autocue.yaml").unlink()
        (tmp_path / "home/.multicam").mkdir(parents=True)
        (tmp_path / "home/.multicam/config.json").write_text("{}", encoding="utf-8")
        start.first_settings()
        assert not switch.exists()

    def test_a_port_in_use_is_passed_over(self, start, monkeypatch):
        """Another program on the first port doesn't stop it."""
        with socket.socket() as taken:
            taken.bind(("0.0.0.0", 0))
            taken.listen()
            port = taken.getsockname()[1]
            monkeypatch.setattr(start, "PORTS", range(port, port + 5))
            assert start.free_port() in range(port + 1, port + 5)

    def test_a_second_start_goes_to_the_open_copy(self, start, monkeypatch):
        """And one that never answers is not joined by a second."""
        monkeypatch.setattr(start, "hold_mutex", lambda: False)
        monkeypatch.setattr(start, "open_port", lambda: 8003)
        assert start.which_port() == 8003
        monkeypatch.setattr(start, "open_port", lambda: 0)
        assert start.which_port(wait=0) == 0

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows holds a mutex, not a file")
    def test_only_one_copy_holds_the_place(self, start, tmp_path):
        """A second program sees that the first is open, until it lets go."""
        import fcntl
        (tmp_path / "PiPrompter").mkdir()
        assert start.hold_mutex() and start.hold_mutex()
        with open(tmp_path / "PiPrompter/.running", "w", encoding="utf-8") as second:
            with pytest.raises(OSError):
                fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)
            start._mutex.close()
            fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)
            start._mutex = None
            assert not start.hold_mutex()

    def test_a_mac_app_uses_the_macs_own_certificates(self, start, monkeypatch):
        """Unless others were chosen; other systems are left alone."""
        monkeypatch.setattr(start.Path, "is_file", lambda self: True)
        monkeypatch.setenv("SSL_CERT_FILE", "mine")
        monkeypatch.setattr(sys, "platform", "darwin")
        start.certificates()
        assert os.environ["SSL_CERT_FILE"] == "mine"
        monkeypatch.delenv("SSL_CERT_FILE")
        start.certificates()
        assert os.environ.pop("SSL_CERT_FILE") == "/etc/ssl/cert.pem"
        monkeypatch.setattr(sys, "platform", "linux")
        start.certificates()
        assert "SSL_CERT_FILE" not in os.environ

    def test_the_log_is_begun_again_when_it_is_big(self, start, tmp_path, monkeypatch):
        """One old log is kept beside the new one."""
        monkeypatch.setattr(sys, "stdout", sys.stdout)
        monkeypatch.setattr(sys, "stderr", sys.stderr)
        monkeypatch.setattr(start, "LOG_MOST", 10)
        (tmp_path / "piprompter.log").write_text("a long story", encoding="utf-8")
        start.log_to(tmp_path)
        sys.stdout.close()
        assert (tmp_path / "piprompter-before.log").read_text(encoding="utf-8") == "a long story"


class TestModelThatCameWithIt:
    def test_it_is_used_unless_one_was_downloaded(self, tmp_path, monkeypatch):
        """The folder the installer brought is looked in after the person's own."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
        monkeypatch.setenv("AUTOCUE_MODELS", str(tmp_path / "came"))
        name = VoskProvider.MODELS["vosk-en-gb-small"]["dir"]
        assert not is_model_downloaded("vosk", "vosk-en-gb-small")
        assert model_folder(name) == tmp_path / "home/.cache/autocue/models" / name     # where a download will put it
        (tmp_path / "came" / name).mkdir(parents=True)
        assert is_model_downloaded("vosk", "vosk-en-gb-small") and model_folder(name) == tmp_path / "came" / name
        assert VoskProvider.download_model("vosk-en-gb-small") == str(tmp_path / "came" / name)      # and is not downloaded again
        (tmp_path / "home/.cache/autocue/models" / name).mkdir(parents=True)
        assert model_folder(name) == tmp_path / "home/.cache/autocue/models" / name


class TestUninstalled:
    def test_only_its_own_entry_goes(self, start):
        """Another copy's entry in the suite's list stays."""
        ours = suite.Presence([os.path.abspath("PiPrompter.exe")])
        ours.installed_file.parent.mkdir(parents=True)
        ours.installed_file.write_text(json.dumps({"launch": ["/another/copy"]}), encoding="utf-8")
        ours.uninstalled()
        assert ours.installed_file.exists()
        ours.installed_file.write_text(json.dumps({"launch": ours.launch}), encoding="utf-8")
        ours.uninstalled()
        assert not ours.installed_file.exists()
