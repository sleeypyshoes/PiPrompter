"""
Every package the prompter can use is named in pyproject.toml, the optional
ones as extras, and the Pi's installer installs them from there. A package
named only in the installer is one a fresh install by hand goes without.
"""

import importlib.metadata
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
INSTALLER = ROOT.parent / "pi" / "install.sh"


def extras() -> dict[str, list[str]]:
    tomllib = pytest.importorskip("tomllib")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return project["project"]["optional-dependencies"]


class TestOptionalPackages:
    def test_receiving_over_wifi_is_an_extra_as_the_cameras_are(self):
        """pyftpdlib was installed by the Pi's installer and named nowhere else."""
        named = extras()
        assert any(p.startswith("pyftpdlib") for p in named["ftp"])
        assert any(p.startswith("bleak") for p in named["recorder"])
        assert any(p.startswith("anthropic") for p in named["director"])

    def test_every_optional_import_has_its_extra(self):
        """A module that is imported inside a try, or only when used, is in some extra."""
        named = " ".join(p for group in extras().values() for p in group)
        for module in ("pyftpdlib", "bleak", "anthropic"):
            assert module in named, module

    def test_the_installer_installs_the_extras_and_names_no_package_itself(self):
        if not INSTALLER.exists():
            pytest.skip("the Pi's installer is not beside this copy")
        script = INSTALLER.read_text(encoding="utf-8")
        for extra in ("recorder", "ftp", "director"):
            assert f'install -q -e "$REPO[{extra}]"' in script, extra
        installs = [line for line in script.splitlines() if re.search(r"\bpip\" install\b", line)]
        for line in installs:
            assert not re.search(r"install -q (\"?)(bleak|pyftpdlib|anthropic)", line), line


class TestLicences:
    def test_the_accurate_engine_has_its_licence_text(self):
        """A part with no licence text stops the build of the Windows and Mac apps, minutes in: find out here."""
        spec = importlib.util.spec_from_file_location("third_party", ROOT / "packaging/third_party.py")
        third_party = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(third_party)
        for name in ("sherpa-onnx", "sherpa-onnx-core"):
            try:
                part = importlib.metadata.distribution(name)
            except importlib.metadata.PackageNotFoundError:
                pytest.skip("the accurate engine isn't installed")
            assert "Apache License" in third_party.package(part)[2]


class TestLint:
    def test_ruff_finds_nothing_in_the_source(self):
        """Kept clean: a finding is fixed, or excused on its own line with the reason."""
        import subprocess
        import sys
        pytest.importorskip("ruff")
        done = subprocess.run([sys.executable, "-m", "ruff", "check", "src/autocue", "--output-format", "concise"],
                              cwd=ROOT, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout[-3000:]

    def test_ruff_comes_with_the_development_tools(self):
        assert any(p.startswith("ruff") for p in extras()["dev"])


class TestLogo:
    def test_the_icon_has_every_size_windows_asks_for(self):
        """Windows blurs the nearest size it finds, and pixel art shows it."""
        data = (ROOT / "packaging/piprompter.ico").read_bytes()
        count = int.from_bytes(data[4:6], "little")
        sizes = {data[6 + 16 * i] or 256 for i in range(count)}
        assert sizes == {16, 24, 32, 48, 64, 256}
