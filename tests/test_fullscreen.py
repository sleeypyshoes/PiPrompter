"""
Full screen is the whole page's (22 Dec 2026): with only multicam's frame
full screen, the Freestyle menu opened behind it and Record seemed dead.
The contract is multicam's docs/prompter.md, "Full screen".
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import autocue

STATIC = Path(autocue.__file__).parent / "static"
PAGES = {name: (STATIC / name).read_text(encoding="utf-8") for name in ("index.html", "remote.html")}
FIRST = "const fullEl = "
LAST = "document.addEventListener('webkitfullscreenchange', fullTell);"
NODE = shutil.which("node")


def script(page):
    text = PAGES[page]
    lines = text[text.index(FIRST):text.index(LAST) + len(LAST)].splitlines()
    return "\n".join(line.strip() for line in lines)


def run(page, body):
    if not NODE:
        pytest.skip("needs node")
    js = """
const calls = [], heard = {}; let told = 0, refuse = false;
const fullTell = () => { told++; };
const root = { requestFullscreen() { calls.push('in'); if (refuse) return Promise.reject(new TypeError('no')); document.fullscreenElement = root; heard.fullscreenchange(); return Promise.resolve(); } };
const document = { documentElement: root, fullscreenElement: null, fullscreenEnabled: true,
    exitFullscreen() { calls.push('out'); document.fullscreenElement = null; heard.fullscreenchange(); return Promise.resolve(); },
    addEventListener(t, f) { heard[t] = f; } };
""" + script(page) + "\n(async () => {" + body + "\n})().then(r => console.log(JSON.stringify(r)));"
    done = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_both_pages_have_the_same_lines():
    assert script("index.html") == script("remote.html")


@pytest.mark.parametrize("page", PAGES)
class TestThePage:
    def test_goes_in_and_out_at_once_and_says_so(self, page):
        """`calls` is read before anything is waited for: a browser allows it only straight from the press."""
        out = run(page, "fullPage(true); const a = [...calls]; const t = told; fullPage(false); return [a, t, calls, told];")
        assert out == [["in"], 1, ["in", "out"], 2]

    def test_a_refusal_is_told_too(self, page):
        out = run(page, "refuse = true; fullPage(true); await new Promise(r => setTimeout(r, 5)); return [calls, told, fullEl()];")
        assert out == [["in"], 1, None]

    def test_asked_for_what_it_is_already_it_only_says_so(self, page):
        assert run(page, "fullPage(false); return [calls, told];") == [[], 1]

    def test_a_browser_that_cannot_is_no_error(self, page):
        assert run(page, "delete root.requestFullscreen; fullPage(true); return [calls, told];") == [[], 1]

    def test_only_an_older_multicams_own_frame_is_brought_out(self, page):
        out = run(page, "fullUncover(); document.fullscreenElement = root; fullUncover(); const a = [...calls];"
                        "document.fullscreenElement = { id: 'frame' }; fullUncover(); return [a, calls];")
        assert out == [[], ["out"]]

    def test_only_multicams_own_frame_is_listened_to(self, page):
        text = PAGES[page]
        guard = "e.source !== camsFrame().contentWindow" if page == "index.html" else "e.origin !== mcam.origin"
        assert 0 < text.index(guard) < text.index("d.type === 'multicam-fullscreen')")

    def test_nothing_else_asks_for_full_screen(self, page):
        assert PAGES[page].count("requestFullscreen") == script(page).count("requestFullscreen")


class TestTheRemotesButton:
    """22 Dec 2026: the button should "just be there at all times", in the top bar, on every section and any screen."""

    REMOTE = PAGES["remote.html"]

    def test_one_button_last_in_the_heading_and_for_no_layout_only(self):
        head = self.REMOTE[self.REMOTE.index("<header>"):self.REMOTE.index("</header>")]
        assert head.count('id="full-btn"') == 1 == self.REMOTE.count('id="full-btn"')
        assert head.rstrip().endswith("</button>") and "<button" not in head[head.index('id="full-btn"'):]
        assert "ph-full" not in self.REMOTE

    def test_hidden_only_where_the_browser_cannot_and_in_the_android_app(self):
        assert "$('full-btn').hidden = !fullCan() || inApp;" in self.REMOTE
        assert "'PiPrompterApp' in window || /\\bPiPrompterApp\\//.test(navigator.userAgent)" in self.REMOTE
        assert self.REMOTE.count("$('full-btn').hidden =") == 1

    def test_a_phone_on_its_side_keeps_it_with_the_cameras(self):
        """The heading goes there to leave the pictures the height: the button doesn't."""
        assert "body.cams-open > header > :not(#full-btn) { display: none !important; }" in self.REMOTE

    def test_the_sides_come_back_as_they_were(self):
        told = self.REMOTE[self.REMOTE.index("function fullTell()"):self.REMOTE.index("function fullSide(")]
        assert "if (on !== was) { fullSide('left', false); fullSide('right', false); }" in told

    def test_f_alone_is_still_follow(self):
        keys = self.REMOTE[self.REMOTE.index("case 'f': case 'F':"):][:60]
        assert "followNow()" in keys and "e.key !== 'F11'" in self.REMOTE
