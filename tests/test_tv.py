"""
A television as a screen (26 Dec 2026: "run multicam and the script and all that stuff on a TV without having to plug
anything in"). The page at /tv holds the script and the cameras, and is worked with a TV's remote.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_prompter_screens import rig  # noqa: F401  (the real server, with one device let in)

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
NODE = shutil.which("node")
PAGE, CODE = ((STATIC / name).read_text(encoding="utf-8") for name in ("tv.html", "tv.js"))


class TestWhoGetsThePage:
    async def test_a_tv_that_is_in_gets_the_page_and_its_code(self, rig):  # noqa: F811
        """The page, and the script it runs, are served to a device that was let in."""
        async with rig.http.get(rig.base + "/tv", headers=rig.known) as r:
            assert r.status == 200 and "What should this TV show?" in await r.text()
        async with rig.http.get(rig.base + "/tv.js", headers=rig.known) as r:
            assert r.status == 200 and r.content_type == "text/javascript"

    async def test_one_that_is_not_in_is_shown_how_to_ask(self, rig):  # noqa: F811
        """It stands behind the same door as the rest, and the app knows the prompter by the title."""
        async with rig.http.get(rig.base + "/tv", headers={"Host": rig.known["Host"]}) as r:
            text = await r.text()
            assert "Ask to come in" in text and "<title>PiPrompter" in text

    async def test_from_the_internet_the_pin_comes_first(self, rig):  # noqa: F811
        """The internet entrance asks for its own PIN before this page too."""
        async with rig.http.get(rig.public + "/tv", allow_redirects=False) as r:
            assert r.status == 302 and r.headers["Location"] == "/pin"


class TestThePage:
    def test_nothing_an_old_tv_cannot_read(self):
        """TVs keep the browser they were sold with: one ?. and an old one runs none of the page."""
        code = re.sub(r"/\*.*?\*/|(?m:^\s*//.*$)", "", CODE, flags=re.S)
        assert not re.search(r"\?\.[A-Za-z_(\[]|\?\?|\|\|=|&&=|\.replaceAll\(|\.at\(-", code)

    @pytest.mark.skipif(NODE is None, reason="Node is not installed here")
    def test_the_code_parses(self):
        """No syntax error, which would leave the TV with an empty page."""
        r = subprocess.run([NODE, "--check", str(STATIC / "tv.js")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr

    def test_every_part_the_code_asks_for_is_on_the_page(self):
        """A renamed id would stop the whole page."""
        assert set(re.findall(r"\$\('([\w-]+)'\)", CODE)) <= set(re.findall(r'id="([\w-]+)"', PAGE))

    def test_the_frames_never_take_the_presses(self):
        """A frame with the focus would swallow the remote's arrows."""
        assert all('tabindex="-1"' in tag for tag in re.findall(r"<iframe[^>]*>", PAGE))

    @pytest.mark.skipif(NODE is None, reason="Node is not installed here")
    @pytest.mark.parametrize("agent, name", [
        ("Mozilla/5.0 (Linux; Android 9; AFTSS Build/PS7717; wv) Chrome/120.0 Mobile Safari/537.36", "TV"),
        ("Mozilla/5.0 (Linux; Android 9; Any Build/X; wv) Chrome/120.0 GorillagearTV/0.1.0", "TV"),
        ("Mozilla/5.0 (Web0S; Linux/SmartTV) Chrome/94.0", "TV"),
        ("Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/120.0 Mobile", "Pixel 8"),
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)", "iPhone")])
    def test_it_asks_to_come_in_by_the_name_tv(self, agent, name):
        """The person who presses Allow is told it is a TV; phones keep the names they had."""
        source = (STATIC / "camera-access.js").read_text(encoding="utf-8")
        source = source[source.index("function deviceName()"):]
        run = f"Object.defineProperty(globalThis, 'navigator', {{ value: {{ userAgent: {agent!r}, maxTouchPoints: 5 }} }}); {source}; console.log(deviceName())"
        r = subprocess.run([NODE, "-e", run], capture_output=True, text=True)
        assert r.stdout.strip() == name, r.stderr
