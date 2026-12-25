"""
The look: the shared GorillaGear theme (static/gg), copied in whole and used by its names. Only the
script on the glass keeps colours of its own, the presenter's.
"""

import hashlib
import re
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

import autocue
from autocue.server import WebServer

STATIC = Path(autocue.__file__).parent / "static"
THEME = (STATIC / "gg" / "gg-theme.css").read_text(encoding="utf-8")
GLASS = (STATIC / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
REMOTE = (STATIC / "remote.html").read_text(encoding="utf-8").replace("\r\n", "\n")
TYPED = re.compile(r"#[0-9a-fA-F]{3,8}\b(?=[^{}]*[;}])|rgba?\(")


def style(html):
    css = html[html.index("<style>"):html.index("</style>")]
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


class TestTheCopy:
    def test_it_is_not_edited_here(self):
        first, body = THEME.replace("\r\n", "\n").split("\n", 1)
        stamp = re.match(r"/\* gorilla-gear-theme (\S+) sha256:([0-9a-f]{16})", first)
        assert stamp and hashlib.sha256(body.encode()).hexdigest()[:16] == stamp[2], \
            "gg-theme.css was changed here. Change it in the gorilla-gear-theme repo and copy it in again."

    def test_all_it_loads_is_here_and_nothing_is_from_the_internet(self):
        names = re.findall(r'url\("([^"]+)"\)', THEME)
        assert names and all((STATIC / "gg" / n).is_file() for n in names)
        for name in ("gg-LICENSE-Inter.txt", "gg-LICENSE-Jost.txt"):
            assert (STATIC / "gg" / name).is_file()


class TestTheGlass:
    def test_every_name_used_is_one_the_theme_has(self):
        used = set(re.findall(r"--gg-[\w-]+", GLASS))
        assert used and used <= set(re.findall(r"(--gg-[\w-]+):", THEME))

    def test_no_typed_in_colour_but_the_scripts(self):
        left = []
        for rule in re.findall(r"[^{}]+\{[^{}]*\}", style(GLASS)):
            where = rule.split("{")[0].strip()
            script = where.startswith((":root", "#script-display", ".word", ".script-line", "#eye-line"))
            code = where in (".sb-code img", "#phone-pop img")        # a code is scanned: white in every theme
            if TYPED.search(rule) and not script and not code:
                left.append(where)
        assert left == []

    def test_the_script_keeps_the_presenters_colours_and_font(self):
        for rule in ("color: var(--text-color);", "font-family: var(--font-family);", "font-size: var(--font-size);"):
            assert rule in GLASS[GLASS.index("        #script-display {"):GLASS.index("        #eye-line {")]
        assert "--gg-" not in GLASS[GLASS.index("        .script-line {"):GLASS.index("        #retake-badge {")]

    def test_the_theme_chosen_is_the_pages(self):
        assert '<html lang="en" data-gg-theme="midnight">' in GLASS
        names = set(re.findall(r'\[data-gg-theme="(\w+)"\]', THEME))
        assert names == {"midnight", "purple", "dark", "blue", "light"}
        for page in (GLASS, REMOTE):        # Midnight was chosen, 22 Dec 2026: first, and the others beside it
            assert re.findall(r'<option value="(midnight|purple|dark|blue|light)">', page) == ["midnight", "purple", "dark", "blue", "light"]

    def test_the_buttons_over_the_cameras_are_light_on_black_in_every_theme(self):
        assert '<div id="cams-bar" class="gg-on-picture">' in GLASS

    def test_boxes_over_the_script_or_a_picture_have_light_words_in_every_theme(self):
        for name in ("batt-float", "peek", "status", "topbar", "retake-badge", "transcript", "cams-foot", "cams-captions", "cams-down"):
            assert f'<div id="{name}" data-gg-theme="dark"' in GLASS, name

    def test_the_focus_ring_is_the_only_yellow(self):
        ring = GLASS[GLASS.index("        .pad-focus {"):]
        assert "outline: 3px solid var(--gg-focus) !important;" in ring[:ring.index("}")]
        for rule in re.findall(r"[^{}]+\{[^{}]*--gg-focus[^{}]*\}", style(GLASS)):
            assert "pad-focus" in rule

    def test_signed_on_the_ready_screen_and_nowhere_else(self):
        assert GLASS.count('class="gg-lockup"') == 1
        ready = GLASS[GLASS.index('<div id="sb-main">'):GLASS.index('<div id="sb-review"')]
        assert '<b>PiPrompter</b><span>by <i class="gg-wordmark"' in ready

    def test_the_signature_is_beside_the_code_and_gives_way_to_the_buttons(self):
        """Above the code it looked cramped (22 Dec 2026). Beside it, it is hidden rather than crowded when Retakes takes the room."""
        foot = GLASS[GLASS.index('<div id="sb-remote">'):]
        assert foot.index("gg-lockup") < foot.index('id="sb-qr"')
        css = style(GLASS)
        assert "#sb-main .gg-lockup { flex: none;" in css and "container-type: inline-size" in css
        assert "@container (max-width: 32.5vw) { #sb-main .gg-lockup { display: none; } }" in css


@pytest.fixture
async def site(tmp_path):
    server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"))
    runner = web.AppRunner(server.app)
    await runner.setup()
    listener = web.TCPSite(runner, "127.0.0.1", 0)
    await listener.start()
    async with aiohttp.ClientSession() as session:
        yield session, f"http://127.0.0.1:{listener._server.sockets[0].getsockname()[1]}"
    await runner.cleanup()


class TestServed:
    @pytest.mark.parametrize("name,kind", [("gg-theme.css", "text/css"), ("gg-inter-latin-400-normal.woff2", "font/woff2"),
                                           ("gg-wordmark.svg", "image/svg+xml")])
    async def test_its_files(self, site, name, kind):
        session, base = site
        async with session.get(base + "/gg/" + name) as r:
            assert r.status == 200 and r.headers["Content-Type"] == kind
            assert await r.read() == (STATIC / "gg" / name).read_bytes()

    @pytest.mark.parametrize("name", ["gg-LICENSE-Inter.txt", "index.html", "..%2Findex.html", "gg-nothing.css"])
    async def test_and_nothing_else(self, site, name):
        session, base = site
        async with session.get(base + "/gg/" + name) as r:
            assert r.status == 404


class TestTheRemote:
    @pytest.mark.parametrize("page", ["remote.html", "edit.html"])
    def test_only_the_themes_names(self, page):
        html = (STATIC / page).read_text(encoding="utf-8").replace("\r\n", "\n")
        used = set(re.findall(r"--gg-[\w-]+", html)) - {"--gg-"}
        assert used and used <= set(re.findall(r"(--gg-[\w-]+):", THEME))
        assert not re.search(r"var\(--(accent|bg|panel2?|border|text|dim|mono|green|red)\)", html)
        assert [r for r in re.findall(r"[^{}]+\{[^{}]*\}", style(html)) if TYPED.search(r)] == []
        assert '<link rel="stylesheet" href="/gg/gg-theme.css">' in html
        assert "gg-lockup" not in html                    # a working screen isn't signed

    def test_the_remote_wears_the_theme_set_on_the_prompter(self):
        html = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert "applyTheme(s.theme);" in html[html.index("function applySettingsToForm(s) {"):][:120]


class TestReading:
    def test_dark_words_get_the_light_background_chosen_for_them(self):
        """In the Light theme the script was near-black on black (found 22 Dec 2026). Light words stay on plain black."""
        assert "lightOf(s.textColor) < lightOf(s.backgroundColor) ? s.backgroundColor : 'var(--gg-picture)'" in GLASS
        box = GLASS[GLASS.index("        #prompter-container {"):]
        assert "background: var(--page, var(--gg-picture));" in box[:box.index("}")]

    def test_the_retake_note_is_not_behind_the_band(self):
        band = GLASS[GLASS.index("#prompter-container.active::before {"):]
        note = GLASS[GLASS.index("        #retake-badge {"):]
        layer = [int(re.search(r"z-index: (\d+)", part[:part.index("}")])[1]) for part in (band, note)]
        assert layer[1] > layer[0]
