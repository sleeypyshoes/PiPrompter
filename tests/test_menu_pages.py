"""
The menu's newer pages: buttons and keys that can be changed, themes,
a Delivery page in sections that fold, and pairing a controller that
cannot press Pair for itself.
"""

import re
from pathlib import Path

from autocue.config import DEFAULT_CONFIG, update_config_display
from tests.test_devices import FakeCtl
from tests.test_recorder import Request, body
from tests.test_recorder import server as server  # noqa: F401 - the fixture

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static"


def page(name: str = "index.html") -> str:
    return (PAGE / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


class TestButtonsAndKeys:
    def test_every_action_has_a_name_and_something_it_does(self):
        actions = set(re.findall(r"^            (\w+): '", between(page(), "const ACTIONS = {", "};"), re.M))
        run = set(re.findall(r"^            (\w+): \(\) =>", between(page(), "const RUN = {", "};"), re.M))
        assert actions == run and {"record", "stop", "edit", "again", "lines", "back", "on", "menu", "none"} <= actions

    def test_what_they_come_as_names_only_real_actions(self):
        html = page()
        actions = set(re.findall(r"^            (\w+): '", between(html, "const ACTIONS = {", "};"), re.M))
        pad = between(html, "const PAD_DEFAULT = {", "};")
        assert set(re.findall(r": '(\w+)'", pad)) <= actions
        keys = between(html, "const KEY_DEFAULT = {", "};")
        assert set(re.findall(r"(\w+): \[", keys)) <= actions

    def test_no_key_comes_with_two_jobs(self):
        keys = between(page(), "const KEY_DEFAULT = {", "};")
        each = re.findall(r"'((?:[^'\\]|\\.)+)'", keys)
        assert len(each) == len(set(each))

    def test_the_controllers_buttons_are_in_the_menu_each_with_its_job(self):
        """The controller has its own card, a list to choose from for each button."""
        html = page()
        assert "prompter: ['text', 'glass', 'words', 'help', 'keep']" in html
        draw = between(html, "            help() {", "            storage(d) {")
        assert "mxCard('help', 'Controller, with the script up', pad)" in draw
        assert "Object.keys(PAD_NAMES).forEach(b => { pad += mxPick('pad-' + b, PAD_NAMES[b], controls.pad[b], acts); });" in draw
        names = between(html, "const PAD_NAMES = {", "};")
        for button in ("0: 'A'", "1: 'B'", "2: 'X'", "3: 'Y'", "4: 'LB'", "5: 'RB'", "8: 'View'", "9: 'Menu'", "12: 'D-pad up'", "13: 'D-pad down'"):
            assert button in names, button
        assert "mxCard('help', 'Controller, in the menus'," in draw

    def test_a_button_given_another_job_is_kept(self):
        html = page()
        change = between(html, "// A controller's button given another job", "if (!el || !MX_SET[el.dataset.mx]")
        assert "el.dataset.mx.startsWith('pad-') && ACTIONS[el.value]" in change
        assert "controls.pad[el.dataset.mx.slice(4)] = el.value;" in change and "controlsSave();" in change
        save = between(html, "function controlsSave() {", "let previewing = false;")
        assert "sendWs({ type: 'settings', settings: { controls } });" in save
        assert "quickSave = setTimeout(saveConfig, 1500);" in save

    def test_a_key_is_chosen_by_pressing_it(self):
        html = page()
        draw = between(html, "            help() {", "            storage(d) {")
        assert "mxBtn('key-add', keyCapture === a ? 'Press a key now' : 'Add a key', a)" in draw
        assert "mxBtn('key-clear', 'Clear', a)" in draw
        take = between(html, "// A key being chosen for an action, in Buttons and keys", "// ---------------------------------------- the text")
        assert "if (['Shift', 'Control', 'Alt', 'Meta'].includes(key)) return;" in take
        assert "if (key !== 'Escape') {" in take
        # It can do one thing: it is taken from whatever had it
        assert "controls.keys[a] = controls.keys[a].filter(k => k !== key);" in take
        assert "controls.keys[action].push(key);" in take
        assert "}, true);" in take        # before anything else on the page hears the key

    def test_while_a_key_is_being_chosen_it_does_nothing_else(self):
        html = page()
        assert "if (keyCapture || !prompterActive() || editOpen()) return;" in html
        assert "if (keyCapture) { keyCapture = null; mx.html.help = undefined; mxRender('help'); return; }" in between(
            html, "function padBack() {", "function padScroll")

    def test_they_can_all_be_put_back(self):
        html = page()
        assert "mxBtn('controls-reset', 'Put every button and key back as it came')" in html
        assert "'controls-reset': () => { if (mxArmed('controls-reset:', 'help')) { controls = controlsFrom(null); controlsSave(); } }," in html

    def test_what_was_kept_is_made_whole_when_it_is_read(self):
        """A button or action missing from what was kept is as it came; nonsense is not taken."""
        made = between(page(), "function controlsFrom(kept) {", "let controls = controlsFrom(null);")
        assert "pad[b] = ACTIONS[a] ? a : PAD_DEFAULT[b];" in made
        assert "Array.isArray(k) ? k.filter(x => typeof x === 'string' && x).slice(0, 6) : KEY_DEFAULT[a].slice();" in made
        apply = between(page(), "function applySettings(s)", "function getSettings()")
        assert "controls = controlsFrom(s.controls);" in apply

    def test_the_keys_work_by_the_table(self):
        keys = between(page(), "let keyCapture = null;", "// A key being chosen for an action")
        assert "const action = Object.keys(controls.keys).find(a => controls.keys[a].includes(key));" in keys
        assert "if (e.ctrlKey || e.metaKey || e.altKey) return;" in keys
        assert "if (menuScope() && !['menu', 'stop', 'lines'].includes(action)) return;" in keys
        assert "RUN[action]();" in keys

    def test_they_are_saved_with_the_other_settings(self):
        """Whole lists replace whole lists: a key that was taken away stays away."""
        controls = {"pad": {"0": "good"}, "keys": {"record": ["k"], "again": []}}
        config = update_config_display(DEFAULT_CONFIG, {"controls": controls})  # type: ignore[typeddict-item]
        assert config["display"]["controls"] == controls
        again = update_config_display(config, {"controls": {"pad": {"0": "edit"}, "keys": {"record": [" "], "again": ["b"]}}})  # type: ignore[typeddict-item]
        assert again["display"]["controls"]["keys"] == {"record": [" "], "again": ["b"]}
        assert again["display"]["controls"]["pad"] == {"0": "edit"}

    async def test_the_prompter_passes_them_to_every_screen(self, server):
        controls = {"pad": {"1": "stop"}, "keys": {"stop": ["Escape", "q"]}}
        await server._on_settings_message(None, {"settings": {"controls": controls}})
        assert server.settings["controls"] == controls
        assert server.sent[-1]["type"] == "settings_updated" and server.sent[-1]["settings"]["controls"] == controls

    def test_clickers_and_pedals_are_told_how(self):
        draw = between(page(), "            help() {", "            storage(d) {")
        assert "One that sends other keys can be given its job above." in draw


class TestThemes:
    def test_midnight_is_what_it_comes_as(self):
        assert DEFAULT_CONFIG["display"]["theme"] == "midnight"

    def test_there_are_five_to_choose_from(self):
        html = page()
        choose = between(html, '<select class="setting-select" id="setting-theme" hidden>', "</select>")
        for value, name in (("midnight", "Midnight"), ("dark", "Dark"), ("light", "Light"), ("purple", "Purple"), ("blue", "Blue")):
            assert f'<option value="{value}">{name}</option>' in choose
            assert f"            {value}: {{ highlightColor: '#" in html

    def test_theme_comes_first_with_a_press_for_each(self):
        """It was under Text, below the bottom of the screen, and was not found (22 Dec 2026)."""
        remote = page("remote.html")
        html = page()
        assert "machine: ['theme', 'system']" in html        # the first thing under the first entry
        assert "Also sets the script's colours." in between(html, 'data-group="theme"', "</div>\n            </div>")
        settings = remote[remote.index('id="tab-settings"'):]
        # On the remote it is the first section under This machine (test_remote_tabs.py)
        assert settings.index('id="about"') < settings.index('class="section-title">Theme<') < settings.index('id="theme-box"')
        for text in (html, remote):
            pick = between(text, 'id="theme-pick">', "</div>")
            assert re.findall(r'data-theme="(\w+)"><i data-gg-theme="(\w+)"></i>(\w+)<', pick) == [
                (n.lower(), n.lower(), n) for n in ("Midnight", "Purple", "Dark", "Blue", "Light")]
            assert "pick.dispatchEvent(new Event('change', { bubbles: true }));" in text

    def test_a_theme_is_the_colours_of_every_screen(self):
        apply = between(page(), "function applySettings(s)", "function getSettings()")
        assert "const theme = THEMES[s.theme] ? s.theme : 'midnight';" in apply
        assert "root.dataset.ggTheme = theme;" in apply

    def test_choosing_one_sets_the_texts_four_colours_which_can_then_be_changed(self):
        html = page()
        chosen = between(html, "document.getElementById('setting-theme').addEventListener('change', e => {", "// Settings change handlers")
        assert "document.getElementById('setting-' + key).value = value;" in chosen
        assert "quickSave = setTimeout(saveConfig, 1500);" in chosen
        assert "theme: document.getElementById('setting-theme').value," in between(html, "function getSettings()", "const THEMES = {")

    def test_each_themes_colours_are_colours(self):
        themes = between(page(), "const THEMES = {", "};")
        rows = re.findall(r"(\w+): \{ highlightColor: '(#[0-9a-f]{6})', textColor: '(#[0-9a-f]{6})', "
                          r"dimColor: '(#[0-9a-f]{6})', backgroundColor: '(#[0-9a-f]{6})' \}", themes)
        assert [r[0] for r in rows] == ["midnight", "dark", "light", "purple", "blue"]
        # What it comes as is the midnight one, whole: the script's colours are those it had in purple
        assert rows[0][1:] == rows[3][1:] == tuple(DEFAULT_CONFIG["display"][k].lower() for k in ("highlightColor", "textColor", "dimColor", "backgroundColor"))

    def test_text_can_be_read_on_its_background(self):
        """The words against what is behind them: well apart in brightness, in every theme."""

        def light(colour: str) -> float:
            r, g, b = (int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
            return 0.2126 * r + 0.7152 * g + 0.0722 * b
        themes = between(page(), "const THEMES = {", "};")
        for name, high, text, _dim, back in re.findall(
                r"(\w+): \{ highlightColor: '(#\w+)', textColor: '(#\w+)', dimColor: '(#\w+)', backgroundColor: '(#\w+)' \}", themes):
            assert abs(light(text) - light(back)) > 0.6, name
            assert abs(light(high) - light(back)) > 0.25, name


class TestTheDeliveryPage:
    """Two ways a recording leaves the prompter, each folded away until wanted, with what it sets under plain headings."""

    def draw(self) -> str:
        return between(page(), "            delivery(d) {", "            cleaning(d) {")

    def test_it_says_what_it_is_for_first(self):
        assert "mxCard('delivery', 'Where finished sessions go'," in self.draw()
        assert "uploaded to Google Drive, fetched by a computer on this network, or both" in self.draw()

    def test_each_way_folds_and_says_how_it_stands(self):
        draw = self.draw()
        assert "mxFold('delivery', 'drive', 'Upload to Google Drive'," in draw
        assert "!on ? 'Off' : wrong ? 'On: needs setting up' : v.signedIn ? 'On: signed in' : 'On: not signed in'" in draw
        assert "mxFold('delivery', 'computer', 'Send to a computer', !h.on ? 'Off' : 'On: ' + (h.to || 'any computer that asks')," in draw

    def test_a_fold_opens_and_shuts_at_a_press(self):
        html = page()
        fold = between(html, "const mxFold = (group, key, title, summary, body) =>", "const mxSub =")
        assert 'data-mx="fold" data-arg="${key}"' in fold and "(mx.open[key] ? body : '')" in fold
        assert "'fold': arg => { mx.open[arg] = !mx.open[arg]; mxRedraw(); }," in html

    def test_the_settings_sit_under_plain_headings(self):
        draw = self.draw()
        for heading in ("Where it goes", "Who it is shared with", "Speed", "Which computer", "What is sent"):
            assert f"mxSub('{heading}')" in draw, heading

    def test_one_switch_turns_the_upload_on_and_the_rest_shows_only_then(self):
        draw = self.draw()
        assert "mxSwitch('dl-on', 'Upload finished sessions to Google Drive', on)" in draw
        assert "if (on) {" in draw
        assert "'dl-on': v => ['delivery', '/delivery', { destination: v ? 'drive' : 'none' }]," in page()

    def test_every_setting_it_had_is_still_there(self):
        draw = self.draw()
        for control in ("dl-folder", "dl-byscript", "dl-clips", "dl-proxies", "dl-emails", "dl-role", "dl-limit",
                        "ho-on", "ho-to", "ho-clips", "ho-proxies", "accounts-open"):
            assert f"'{control}'" in draw, control
        # The account itself is under Accounts and AI, with the others
        accounts = between(page(), "            accounts(d) {", "            system(d) {")
        for control in ("dl-signin", "dl-signout", "dl-client-id", "lc-key", "on-key"):
            assert f"'{control}'" in accounts, control

    def test_no_key_is_asked_for_on_the_screen(self):
        draw = between(page(), "            accounts(d) {", "            system(d) {")
        assert "client-secret" not in draw and "mxBtn('on-phone'," in draw


class TestPairingAControllerThatCannotPressPair:
    """It is plugged in by its cable, and is the only thing there to work the screen with."""

    async def test_the_first_controller_to_show_itself_is_paired(self):
        ctl = FakeCtl()
        ctl.seen["AA:BB:CC:00:00:01"] = "Xbox Wireless Controller"
        ctl.icons["AA:BB:CC:00:00:01"] = "input-gaming"
        assert await ctl.auto() == ("Xbox Wireless Controller", "")
        assert "AA:BB:CC:00:00:01" in ctl.paired_now and "AA:BB:CC:00:00:01" in ctl.connected
        assert ("trust", "AA:BB:CC:00:00:01") in ctl.asked

    async def test_nothing_else_is_paired_in_its_place(self):
        ctl = FakeCtl()                 # a pedal and a headset are showing themselves, and no controller
        name, problem = await ctl.auto(seconds=12)
        assert name == "" and problem.startswith("None showed itself.")
        assert set(ctl.paired_now) == {"02:00:00:00:00:12", "02:00:00:00:00:13"}
        assert len([a for a in ctl.asked if "scan" in a]) == 2            # it went on looking for as long as it was given

    async def test_one_that_will_not_pair_says_why(self):
        ctl = FakeCtl()
        ctl.seen["AA:BB:CC:00:00:01"] = "Pad"
        ctl.icons["AA:BB:CC:00:00:01"] = "input-gaming"
        ctl.fail = "Attempting to pair\nFailed to pair: org.bluez.Error.AuthenticationFailed"
        assert await ctl.auto() == ("", "It did not pair. Is it still in pairing mode (its light flashing quickly)?")

    async def test_only_a_kind_of_device_can_be_asked_for(self):
        ctl = FakeCtl()
        assert await ctl.auto("anything") == ("", "Not a kind of device") and ctl.asked == []

    async def test_over_the_web(self, server):
        server.bluetooth = FakeCtl()
        server.bluetooth.seen["AA:BB:CC:00:00:01"] = "Second pad"
        server.bluetooth.icons["AA:BB:CC:00:00:01"] = "input-gaming"
        state = body(await server._handle_devices_auto(Request({"kind": "Game controller"})))
        assert state["paired_now"] == "Second pad" and "Second pad" in [p["name"] for p in state["paired"]]
        # Nothing given: a controller is what is meant
        server.bluetooth.seen["AA:BB:CC:00:00:02"] = "Third pad"
        server.bluetooth.icons["AA:BB:CC:00:00:02"] = "input-gaming"
        assert body(await server._handle_devices_auto(Request()))["paired_now"] == "Third pad"

    async def test_it_says_when_it_cannot(self, server):
        server.bluetooth = FakeCtl()
        server.bluetooth.busy = "Pairing"
        busy = await server._handle_devices_auto(Request({}))
        assert busy.status == 409 and body(busy)["error"] == "Busy: Pairing"
        server.bluetooth.busy = ""
        none = await server._handle_devices_auto(Request({"kind": "Mouse"}))
        assert none.status == 409 and body(none)["error"].startswith("None showed itself.")
        server.bluetooth.tool = "no-such-program-anywhere"
        server.bluetooth.available = lambda: False
        assert (await server._handle_devices_auto(Request({}))).status == 409

    def test_the_menu_has_it_and_says_what_to_do(self):
        html = page()
        assert "mxBtns(mxBtn('dev-auto', 'Pair a controller by itself'))" in html
        assert "press the button below, unplug the cable, and hold the controller\\'s pairing button until its light flashes quickly" in html
        press = between(html, "'dev-auto': async () => {", "\n            },")
        assert "mxPost('devices', '/devices/auto', { kind: 'Game controller' }," in press

    def test_the_remote_can_do_it_all_too(self):
        """The phone works the prompter when nothing else can: it lists, pairs, connects and forgets."""
        remote = page("remote.html")
        assert '<div class="section-title">Devices</div>' in remote
        for path in ("'/devices'", "/devices/scan", "/devices/pair", "/devices/connect", "/devices/forget", "/devices/auto"):
            assert path in remote, path
        assert "unplug the cable, hold its pairing button until the light flashes quickly" in remote

    def test_the_remote_has_every_setting_of_the_sound_cleaning(self):
        from autocue.cleaning import CHOICES
        remote = page("remote.html")
        assert '<div class="section-title">Sound cleaning</div>' in remote
        names = between(remote, "const CLEAN_NAMES = {", "};")
        for key in CHOICES:
            assert f"        {key}: {{" in names, key
        for switch in ("auto", "learn", "clicks"):
            assert f"'{switch}'" in remote or f'data-clean="{switch}"' in remote, switch


class TestACameraBesideTheScript:
    def test_it_can_be_seen_with_a_tap_while_reading(self):
        """A tablet has no C key and no controller: the short menu shows the camera, and the next one, and none again."""
        menu = between(page(), 'id="overlay-actions"', 'id="overlay-all"')
        assert 'id="overlay-peek" onclick="toggleSettingsOverlay(); peekNext();"' in menu
