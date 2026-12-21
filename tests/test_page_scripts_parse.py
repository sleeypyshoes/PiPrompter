"""The pages' own scripts must parse: one slip (a name declared twice) stops the whole page.

On 2026-12-21 a second `const use` in the remote's click handler left the remote showing
"No script loaded" with nothing working. Each inline script is handed to Node's syntax
check; where Node is not installed (the Pi) the test is skipped.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
NODE = shutil.which("node")


def inline_scripts(html: str) -> list[str]:
    """The text of each <script> without a src, in order."""
    out = []
    for attrs, body in re.findall(r"<script([^>]*)>(.*?)</script>", html, flags=re.S | re.I):
        if "src=" in attrs:
            continue
        out.append(body)
    return out


@pytest.mark.skipif(NODE is None, reason="Node is not installed here")
@pytest.mark.parametrize("name", ["index.html", "remote.html", "edit.html"])
def test_every_inline_script_parses(name, tmp_path):
    """Each page's inline scripts pass `node --check`."""
    path = STATIC / name
    if not path.exists():
        pytest.skip(f"{name} is not in this tree")
    scripts = inline_scripts(path.read_text(encoding="utf-8"))
    assert scripts, f"{name} has no inline script"
    for n, body in enumerate(scripts):
        js = tmp_path / f"{path.stem}_{n}.js"
        js.write_text(body, encoding="utf-8")
        done = subprocess.run([NODE, "--check", str(js)], capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, f"{name} script {n}: {done.stderr.strip()[:600]}"


def test_the_finder_skips_scripts_loaded_from_files():
    """Only scripts written into the page are checked."""
    html = '<script src="x.js"></script><script>let a = 1;</script>'
    assert inline_scripts(html) == ["let a = 1;"]
