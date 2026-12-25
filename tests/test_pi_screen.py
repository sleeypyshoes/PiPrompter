"""The Pi's own screen with windows (tools/pi-screen): the scripts, run with stand-ins for systemd and the browser."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

TOOLS = Path(__file__).parent.parent / "tools" / "pi-screen"
pytestmark = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="for the Pi")


@pytest.fixture
def pi(tmp_path):
    """A folder of stand-in programs, and a way to run one of the scripts with them."""
    programs = tmp_path / "bin"
    programs.mkdir()

    def stand_in(name, body):
        (programs / name).write_text(f"#!/bin/bash\n{body}\n")
        (programs / name).chmod(0o755)

    stand_in("id", "echo ${AS:-0}")
    stand_in("labwc", "exit 0")
    stand_in("apt-get", f"echo apt >> {tmp_path}/log")
    # Stays up unless BREAKS is set and the windows file is there
    stand_in("systemctl", f"""echo "$*" >> {tmp_path}/log
broken() {{ [ -n "$BREAKS" ] && [ -e "$SYSTEMD_DIR/autocue-kiosk.service.d/windows.conf" ]; }}
case "$1" in
    cat) [ -z "$MISSING" ];;
    is-active|restart) ! broken;;
    show) echo 0;;
esac""")
    stand_in("chromium", 'printf "%s\\n" "$@"')

    def run(script, *args, **env):
        return subprocess.run(["bash", str(TOOLS / script), *args], capture_output=True, text=True, timeout=30, env={
            "PATH": f"{programs}:{os.environ['PATH']}", "HOME": str(tmp_path), "SYSTEMD_DIR": str(tmp_path / "systemd"),
            "WAIT": "1", "SETTLE": "0", **env})

    run.file = tmp_path / "systemd" / "autocue-kiosk.service.d" / "windows.conf"
    run.log = tmp_path / "log"
    return run


class TestScreen:
    def test_windows_and_back_to_plain(self, pi):
        """One file is added beside the service, and "plain" takes it away."""
        assert pi("screen.sh").stdout.strip() == "plain"
        done = pi("screen.sh", "windows")
        assert done.returncode == 0, done.stderr
        lines = pi.file.read_text().splitlines()
        # The service's own command is cleared first: systemd refuses two
        assert "ExecStart=" in lines and lines[-1].endswith("session.sh") and lines.index("ExecStart=") == len(lines) - 2
        assert pi("screen.sh").stdout.strip() == "windows"
        assert "apt" not in pi.log.read_text().split()
        assert pi("screen.sh", "plain").returncode == 0
        assert not pi.file.exists()

    def test_a_screen_that_does_not_start_is_put_back(self, pi):
        """A prompter must never be left dark: it returns to how it was, and says so."""
        done = pi("screen.sh", "windows", BREAKS="1")
        assert done.returncode == 1
        assert "back to how it was" in done.stderr
        assert not pi.file.exists()

    def test_nothing_is_changed_without_the_service_or_sudo(self, pi):
        """Checked before anything is written."""
        assert pi("screen.sh", "windows", MISSING="1").returncode == 1
        assert pi("screen.sh", "windows", AS="1000").returncode == 1
        assert pi("screen.sh", "sideways").returncode == 2
        assert not pi.file.exists()


class TestOpen:
    def test_the_prompter_can_leave_full_screen(self, pi):
        """--kiosk has no way back to a window."""
        said = pi("open.sh", "prompter").stdout.splitlines()
        assert "--start-fullscreen" in said and "--kiosk" not in said
        assert "--app=http://127.0.0.1:8000/" in said

    def test_the_others_are_windows_with_a_profile_each(self, pi):
        """A second page in the prompter's own profile would join its browser."""
        for page, address in (("remote", "8000/remote"), ("multicam", "8080/")):
            said = pi("open.sh", page).stdout.splitlines()
            assert f"--app=http://127.0.0.1:{address}" in said and "--start-fullscreen" not in said
            assert any(a.startswith("--user-data-dir=") and a.endswith(page) for a in said)

    def test_an_unknown_page_is_refused(self, pi):
        """It says what it knows."""
        assert pi("open.sh", "kitchen").returncode == 2
