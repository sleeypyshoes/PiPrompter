"""
The ready screen's three big tiles, as asked for on 25 Dec 2026: the project and its script, the microphone
with the cameras, and the last session. Each says how it stands, and pressing it does what is written along its bottom.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import autocue

PAGE = (Path(autocue.__file__).parent / "static" / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
NODE = shutil.which("node")


def between(start, end):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end, i)]


TILES = between('<div id="sb-tiles">', '<div id="sb-now">')


class TestThePage:
    def test_three_and_what_each_does(self):
        assert re.findall(r'<button class="sb-btn sb-tile" id="([\w-]+)"', TILES) == ["sb-script", "sb-mode", "sb-footage-btn"]
        for act in ("standbyPick()", "standbyCams(true)", "standbyFootage(true)"):
            assert f'onclick="{act}"' in TILES
        assert ">Choose a script</span>" in TILES and ">Set up</span>" in TILES and 'id="sb-mic-level"' in TILES and ">Open</span>" in TILES

    def test_everything_else_is_still_on_the_screen(self):
        foot = between('<div id="sb-foot">', '<div id="sb-review"')
        for name in ("sb-start", "sb-redos", "sb-review-btn", "sb-settings-btn", "sb-qr"):
            assert f'id="{name}"' in foot
        assert 'id="sb-url"' in between('<div id="sb-title">', '<div id="sb-tiles">')

    def test_the_highlight_starts_on_start(self):
        assert "items.find(el => el.matches('#sb-start, .btn-primary'))" in between("function padDefault(", "function padKeyOf(")


def ready(change=""):
    """What the tiles say, with four cameras there and a finished edit, then `change`"""
    if not NODE:
        pytest.skip("needs node")
    js = r"""
const els = {}; const make = id => { const c = new Set(); return { id, textContent: '', innerHTML: '', title: '', className: '', hidden: false, disabled: false,
  classList: { toggle: (n, on) => on ? c.add(n) : c.delete(n), contains: n => n === 'standby' || c.has(n) } }; };
const document = { getElementById: id => els[id] = els[id] || make(id) };
let scriptHtml = '<p>x</p>', totalWords = 300, missingAudioName = null, currentAudioDevice = 1, audioDevices = [{ index: 1, name: 'DJI MIC MINI: USB Audio' }];
let retakes = { of: 0 }, voiceOn = false, tileEar = '', onComputer = false;
const glass = { on: false };        // Studio's Home, on the prompter's own screen (test_studio_on_the_glass.py)
const pj = { current: 'p' }, pjName = () => 'Spring launch', ptNow = () => null, ptBare = () => false, ptFree = () => null;
const standbyTitle = () => 'A script', etaWords = () => '', FT_CARD = { copied: 'copied' };
const standby = { mode: 'video', backend: 'multicam', engineUp: true, cameras: [['Wide', 90], ['Close', 65], ['Nano', 74], ['Action', 80]].map(([name, battery]) => ({ name, battery, connected: true })) };
const rec = stages => { mx.data.recordings = { recordings: [{ stamp: 's', name: 'Read', current: true, lines: 9 }] }; mx.data.jobs = { jobs: [{ stamp: 's', name: 'Read', stages }] }; };
const mx = { data: { footage: { cards: [], card: true } } };
rec({ ingest: { state: 'done' }, conform: { state: 'done' } });
CODE
CHANGE
renderStandby();
const say = id => document.getElementById(id).textContent, dot = id => document.getElementById(id).className.replace('sb-dot', '').trim();
console.log(JSON.stringify({ script: [say('sb-script-proj'), say('sb-script-more')], ready: say('sb-ready'), mic: [say('sb-mic'), dot('sb-mic-dot')], cam: [say('sb-cam'), dot('sb-cam-dot')],
  last: [say('sb-last'), say('sb-last-more'), dot('sb-last-dot')] }));
"""
    code = "\n".join((between("const MIC_WAITS", "let tileEar"), between("function micShort(mic) {", "function standbyAll()"), between("function camIssue(c) {", "        // Video (the cameras roll)"),
                      between("function footageNow() {", "        // What the prompter is busy with now")))
    js = js.replace("CODE", code, 1).replace("CHANGE", change, 1)
    done = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


class TestWhatTheySay:
    def test_all_well(self):
        assert ready() == {"script": ["Spring launch", "A script"], "ready": "Ready", "mic": ["DJI MIC MINI", ""],
                           "cam": ["4 cameras, lowest 65%", ""], "last": ["Edit ready", "Footage copied", ""]}

    def test_voice_control_is_on(self):
        """The microphone's tile says that "Hey Studio" is listened for, only while it is."""
        assert ready("voiceOn = true;")["mic"] == ["DJI MIC MINI · Hey Studio on", ""]

    def test_no_script(self):
        assert ready("totalWords = 0;")["script"] == ["Spring launch", "No script chosen"]

    @pytest.mark.parametrize("heard, mic, dot, word", [
        ("Working", "DJI MIC MINI", "", "Ready"), ("Listening", "DJI MIC MINI", "", "Ready"), ("Too quiet", "Too quiet: DJI MIC MINI", "warn", "Ready"),
        ("Too loud", "Too loud: DJI MIC MINI", "bad", "Check the mic"), ("No sound", "No sound: DJI MIC MINI", "bad", "Check the mic"),
        ("Waiting for a mic", "Waiting for a mic: DJI MIC MINI", "warn", "Check the mic"), ("Level at zero", "Level at zero: DJI MIC MINI", "warn", "Check the mic")])
    def test_how_the_microphone_sounds(self, heard, mic, dot, word):
        said = ready(f"tileEar = '{heard}';")
        assert said["mic"] == [mic, dot] and said["ready"] == word

    def test_no_microphone(self):
        assert ready("audioDevices = [];")["mic"] == ["No mic. Scroll by hand", "bad"]
        said = ready("missingAudioName = 'DJI';")
        assert said["mic"] == ["Not plugged in", "bad"] and said["ready"] == "Check the mic"

    def test_sound_only(self):
        """Cameras that are off are never something to look at."""
        said = ready("standby.mode = 'audio'; standby.cameras[0].connected = false;")
        assert said["ready"] == "Sound only" and said["cam"] == ["Cameras off", "off"]

    def test_multicam_not_running(self):
        said = ready("standby.engineUp = false;")
        assert said["cam"] == ["Multicam isn't running", "bad"] and said["ready"] == "Check cameras"

    def test_a_camera_missing_is_named(self):
        assert ready("standby.cameras[2].connected = false;")["cam"] == ["Nano not connected", "bad"]
        assert ready("standby.cameras.forEach(c => c.connected = false);")["cam"] == ["None of 4 cameras connected", "bad"]
        assert ready("standby.cameras.length = 1; standby.cameras[0].connected = false;")["cam"] == ["Camera not connected", "bad"]
        assert ready("standby.cameras[0].battery = 9; standby.cameras[1].battery = 5;")["cam"][0] == "Wide: battery 9%  +1"

    def test_one_camera(self):
        assert ready("standby.cameras.length = 1;")["cam"] == ["1 camera, 90%", ""]

    def test_no_cameras_set_up(self):
        for none in ("standby.cameras = [];", "standby.backend = 'off';"):
            said = ready(none)
            assert said["cam"] == ["No cameras yet", "off"] and said["ready"] == "Sound only"

    def test_no_recording(self):
        assert ready("mx.data = {};")["last"] == ["Checking", "", "off"]
        assert ready("mx.data.recordings = { recordings: [] };")["last"] == ["None yet", "", "off"]
        assert ready("mx.data.recordings = { recordings: [{ stamp: 'z' }] };")["last"][0] == "None open"

    def test_lines_to_read_again(self):
        assert ready("retakes.of = 2;")["last"] == ["Edit ready", "2 lines to redo", "bad"]
        assert ready("retakes.of = 1;")["last"][1] == "1 line to redo"

    def test_how_far_it_has_got(self):
        assert ready("rec({});")["last"] == ["Recorded", "Not copied yet: plug the camera in", "off"]
        assert ready("rec({ ingest: { state: 'running', progress: .42 } });")["last"] == ["Copying 42%", "", "busy"]        # over Wi-Fi
        cable = "mx.data.footage.cards = [{ name: 'A7III', state: 'copying' }]; rec({ ingest: { state: 'running', progress: .42 } });"
        assert ready(cable)["last"] == ["Copying 42%", "Keep the camera plugged in", "busy"]
        assert ready("rec({ ingest: { state: 'done' } });")["last"] == ["Copied", "No edit yet", ""]
        assert ready("rec({ ingest: { state: 'done' }, conform: { state: 'running', progress: .3 } });")["last"] == ["Making edit", "30%", "busy"]
        assert ready("standby.mode = 'audio'; rec({ clean: { state: 'done' } });")["last"] == ["Recorded", "9 lines. Cleaned", ""]

    def test_a_failure_comes_before_lines_to_read_again(self):
        said = ready("retakes.of = 2; rec({ ingest: { state: 'failed', message: 'The card came out' } });")
        assert said["last"] == ["Copy failed", "The card came out", "bad"]
        assert ready("rec({ conform: { state: 'failed', message: 'No room' } });")["last"] == ["Edit failed", "The recording is safe. No room", "bad"]


def test_a_long_name_does_not_move_the_tiles_or_hide_what_is_being_done():
    """The line under the tiles wrapped with a long name, and moved them up (found 22 Dec 2026)."""
    from pathlib import Path

    import autocue
    html = (Path(autocue.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
    assert "#sb-main #sb-now-text { display: flex; max-width: 60vw; white-space: pre; }" in html
    assert "#sb-now-name { overflow: hidden; text-overflow: ellipsis; min-width: 0; }" in html
    assert "say(found.j.name, `: ${JOB_DOING[found.name] || found.name}${pct}${etaWords(found.s)}`);" in html
