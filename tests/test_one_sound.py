"""
One sound at a time (one-sound.js and the server's half), and hearing a recording from its first word. On 27 December 2026 the
read and its cleaned sound played over each other, and a preview went on playing after Continue.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from autocue.cleancheck import first_loud
from autocue.linecheck import PLAY_LEAD, LineCheck
from autocue.server import SPEAKERS, WebServer

STATIC = Path(__file__).parent.parent / "src/autocue/static"
NODE = shutil.which("node")

PAGE = """
const fs = require('fs'), sent = [];
const node = () => ({ hidden: false, append() {}, setAttribute() {}, addEventListener(w, f) { this[w] = f; } });
const made = []; global.document = { createElement() { const n = node(); made.push(n); return n; } };
global.HTMLMediaElement = class {
    constructor() { this.paused = true; this.ended = false; this.muted = false; this.srcObject = null; this.on = {}; }
    addEventListener(w, f) { (this.on[w] = this.on[w] || []).push(f); }
    tell(w) { (this.on[w] || []).forEach(f => f()); }
    pause() { if (!this.paused) { this.paused = true; this.tell('pause'); } }
};
HTMLMediaElement.prototype.play = function () { this.paused = false; return Promise.resolve(); };
global.setTimeout = f => f();
const One = eval(fs.readFileSync(process.argv[1], 'utf8') + '; OneSound');
One.start(node(), m => sent.push(m));
const card = made[0], button = made[2], a = new HTMLMediaElement(), b = new HTMLMediaElement();
"""


def run(js):
    r = subprocess.run([NODE, "-e", PAGE + js, str(STATIC / "one-sound.js")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="needs node")
class TestOnAPage:
    def test_the_newest_is_heard(self):
        """Starting one stops the other, and there is a Stop while either plays."""
        assert run("""a.play(); const one = card.hidden; b.play(); const now = [a.paused, b.paused]; b.pause();
            console.log(JSON.stringify([one, now, card.hidden, sent.map(m => m.on)]))""") == [False, [True, False], True, [True, True, False]]

    def test_silent_and_live_ones_are_left(self):
        """A film with no sound, and somebody talking live, are no playback."""
        assert run("""a.muted = true; b.srcObject = {}; a.play(); b.play();
            console.log(JSON.stringify([a.paused, b.paused, card.hidden, sent]))""") == [False, False, True, []]

    def test_two_that_are_one(self):
        """Changing from the original to the cleaned plays both for a moment."""
        assert run("""a.oneSound = b.oneSound = 'x'; a.play(); b.play(); const both = [a.paused, b.paused]; a.pause();
            const still = card.hidden; b.pause(); console.log(JSON.stringify([both, still, card.hidden]))""") == [[False, False], False, True]

    def test_sound_made_another_way(self):
        """The comparing says so itself, and is stopped like the rest."""
        assert run("""let stopped = 0; One.begin('compare', () => { stopped++; }); a.play();
            console.log(JSON.stringify([stopped, a.paused]))""") == [1, False]

    def test_another_page_or_the_prompter_begins(self):
        """This one goes quiet, and its Stop is for that."""
        assert run("""a.play(); One.heard({ type: 'sounding', id: 'prompter' }); const now = [a.paused, card.hidden];
            One.heard({ type: 'sounding', id: '' }); console.log(JSON.stringify([now, card.hidden]))""") == [[True, False], True]

    def test_its_own_news_changes_nothing(self):
        """What the prompter says of this page itself."""
        assert run("""a.play(); One.heard({ type: 'sounding', id: sent[0].id }); console.log(JSON.stringify(a.paused))""") is False

    def test_stop(self):
        """The button stops this page and asks for the others to be; so does the prompter as a read begins."""
        assert run("""a.play(); button.click({ stopPropagation() {} }); const now = [a.paused, card.hidden, sent.at(-1).type];
            b.play(); One.heard({ type: 'stop_sound' }); console.log(JSON.stringify([now, b.paused, card.hidden]))""") == \
            [[True, True, "stop_sound"], True, True]


def test_both_pages_have_it():
    """Before anything on them that plays."""
    for name in ("index.html", "remote.html"):
        page = (STATIC / name).read_text(encoding="utf-8")
        assert page.index('src="/one-sound.js"') < page.index('src="/sound-pick.js"')
        assert "case 'sounding': case 'stop_sound': OneSound.heard(data);" in page and "OneSound.start(" in page


class Player:
    playing = False

    def stop(self):
        self.playing = False

    def state(self):
        return {"playing": self.playing}

    def play(self, _pieces, _at):
        self.playing = True
        return True


@pytest.fixture
def server(tmp_path):
    s = WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "media"))
    s.sent, s.review_player = [], Player()

    async def tell(message):
        s.sent.append(message)
    s.broadcast = tell
    return s


class TestOnThePrompter:
    async def test_a_page_begins(self, server):
        """The prompter's own speakers stop, and the other pages are told whose turn it is."""
        await server.play_pieces([{}], 0)
        assert server.sounding == SPEAKERS
        await server._on_sounding_message(None, {"on": True, "id": "abc"})
        assert not server.review_player.playing and server.sent[-1] == {"type": "sounding", "id": "abc"}
        await server._on_sounding_message(None, {"on": False, "id": "other"})
        assert server.sounding == "abc"
        await server._on_sounding_message(None, {"on": False, "id": "abc"})
        assert server.sounding == ""

    async def test_nobody_can_say_they_are_the_prompter(self, server):
        """Nor nobody."""
        for by in (SPEAKERS, "", None):
            await server._on_sounding_message(None, {"on": True, "id": by})
        assert server.sounding == "" and not server.sent

    async def test_going_on_after_a_pause_stops_a_preview(self, server):
        """What Continue does; pausing stops nothing."""
        server.is_prompting = True
        await server._on_pause_message(None, {"paused": True})
        assert not [m for m in server.sent if m["type"] == "stop_sound"]
        await server._on_sounding_message(None, {"on": True, "id": "abc"})
        await server._on_pause_message(None, {"paused": False})
        assert [m for m in server.sent if m["type"] == "stop_sound"] and server.sounding == ""

    async def test_stop_for_the_other_apps(self, server):
        """One address stops all of it, and says if there was any."""
        client = TestClient(TestServer(server.app))
        await client.start_server()
        try:
            server.review_player.playing = True
            assert await (await client.post("/sound/stop")).json() == {"stopped": True}
            assert await (await client.post("/sound/stop")).json() == {"stopped": False}
            assert (await client.get("/one-sound.js")).status == 200
        finally:
            await client.close()

    async def test_the_sign_that_it_is_recording(self, server):
        """Large on the glass as the read begins, but only when sound is really being kept."""
        server.is_prompting = True
        await server.listening_started()
        assert not [m for m in server.sent if m["type"] == "heard"]
        server.line_check.master = object()
        await server.listening_started()
        assert server.sent[-1] == {"type": "heard", "say": "Recording", "seconds": 2.0}


class TestFromTheFirstWord:
    def test_from_the_lines_of_the_read(self, tmp_path, monkeypatch):
        """Just before the earliest word of any line, by run."""
        check = LineCheck(tmp_path, None)
        takes = [{"master": "a/run_01.wav", "masterAt": 20.0, "audioLead": 0.5, "words": [["so", 100, 300]]},
                 {"master": "a/run_01.wav", "masterAt": 3.0, "audioLead": 0.2, "words": [["if", 0, 200]]},
                 {"master": "a/run_02.wav", "masterAt": 0.0, "words": []}, {"text": "no sound"}]
        monkeypatch.setattr(check, "_takes_of", lambda _stamp: takes)
        assert check.first_words("x") == {"a/run_01.wav": round(3.2 - PLAY_LEAD, 2), "a/run_02.wav": 0.0}

    def test_from_the_picture_when_there_are_none(self):
        """The first bar that is loud, and a little before; silence starts at the beginning."""
        assert first_loud({"seconds": 10.0, "have": {"raw": {"bars": [2, 3, 5, 80, 100]}}}) == 4.0
        assert first_loud({"seconds": 10.0, "have": {"raw": {"bars": [0, 0]}}}) == 0.0
