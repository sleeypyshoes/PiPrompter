"""
Every package the prompter can use is named in pyproject.toml, the optional
ones as extras, and the Pi's installer installs them from there. A package
named only in the installer is one a fresh install by hand goes without.
"""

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
