"""
Two sections of the phone remote's settings. Devices: what the prompter
is worked by (controllers, keyboards, clickers, pedals, mice, Bluetooth
headsets), with Bluetooth pairing done from the phone, since a controller
on a cable cannot pair itself from the prompter's own screen. And Sound
cleaning: every setting of the clean copy made of each recording's sound.
"""

import re
from pathlib import Path

REMOTE = Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html"


def remote() -> str:
    return REMOTE.read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


def settings_markup() -> str:
    return between(remote(), 'id="tab-settings"', "</section>")


def devices_code() -> str:
    return between(remote(), "let devices = null, dvFound = null, dvDoing = null;", "// ------------------------------------------------------- sound cleaning")


def cleaning_code() -> str:
    return between(remote(), "let cleaning = null;", "// -------------------------------------------------------------- storage")


class TestTheDevicesSection:
    def test_the_section_is_in_the_settings(self):
        """It has a status line for its shut line, and a place each for what is connected and for Bluetooth."""
        markup = settings_markup()
        assert '<div class="section-title">Devices</div>' in markup
        for ident in ('id="dv-status"', 'id="dv-now"', 'id="dv-bt"'):
            assert ident in markup, ident

    def test_it_has_a_group_and_a_line(self):
        """Filed under System, and its line says how it stands while it is shut."""
        page = remote()
        assert "['System', ['Battery', 'Devices', 'Wi-Fi', 'System']]," in page
        assert "'Devices': { sum: 'dv-status' }" in between(page, "const SEC_LINE", "(function groupSettings")

    def test_it_is_read_from_the_prompter(self):
        """At connection with the rest, and never over the answer to something asked meanwhile."""
        page = remote()
        fetch = between(page, "async function fetchDevices()", "async function devicesPost(")
        assert "const r = await fetch('/devices');" in fetch
        assert fetch.count("if (dvDoing) return;") == 2
        assert "fetchDevices();" in between(page, "sock.onopen = () => {", "sock.onclose")

    def test_what_is_connected_now_is_listed(self):
        """Each by its name and kind, or a line saying there is nothing."""
        draw = between(devices_code(), "function renderDevices()", "async function fetchDevices()")
        assert "dvHead('Connected now')" in draw
        assert "inputs.map(i => dvRow(i, escapeHtml(i.kind)))" in draw
        assert "Nothing is plugged in or connected" in draw

    def test_the_paired_devices_are_listed(self):
        """Each says whether it is connected, with Connect only when it is not, and Forget."""
        draw = between(devices_code(), "function renderDevices()", "async function fetchDevices()")
        assert "dvHead('Paired by Bluetooth')" in draw
        assert "${p.connected ? 'connected' : 'not connected'}" in draw
        assert "(p.connected ? '' : `<button class=\"small-btn\" type=\"button\" data-connect=" in draw
        assert "data-forget=" in draw and "Nothing paired yet" in draw

    def test_off_the_pi_the_bluetooth_parts_give_way(self):
        """Without Bluetooth there is nothing to pair: it says where to (a computer has its own settings for it), and draws no buttons."""
        draw = between(devices_code(), "function renderDevices()", "async function fetchDevices()")
        gone = ("if (!d.bluetooth) { dvPut('dv-bt', dvHead('Bluetooth') + `<div class=\"note\">${onComputer ? 'Pair Bluetooth devices in the computer’s own settings. "
                "They then work here.' : 'Only on the Pi'}</div>`); return; }")
        assert gone in draw
        assert draw.index(gone) < draw.index("dvHead('Paired by Bluetooth')")

    def test_adding_a_device_says_what_to_do(self):
        """One sentence on pairing mode, then the two ways: look for devices, or wait for a controller."""
        draw = between(devices_code(), "function renderDevices()", "async function fetchDevices()")
        assert "dvHead('Add a Bluetooth device')" in draw
        assert "Put the controller, keyboard, clicker, pedal, mouse or headset in pairing mode, then look for it." in draw
        assert "'Look for devices'" in draw and "'Pair a controller that is in pairing mode'" in draw
        assert "None found. Is it in pairing mode?" in draw
        assert 'data-pair="${escapeHtml(f.address)}"' in draw

    def test_nothing_is_said_of_a_search_before_one_is_made(self):
        """None found is for a search that found nothing, not for no search yet."""
        draw = between(devices_code(), "function renderDevices()", "async function fetchDevices()")
        assert "(dvFound === null ? '' : !dvFound.length ? '<div class=\"note\">None found. Is it in pairing mode?</div>'" in draw

    def test_looking_is_asked_of_the_prompter_and_says_how_long(self):
        """The search takes about 8 seconds, and what it found is kept to draw."""
        code = devices_code()
        assert "await devicesPost('/devices/scan', {}, 'Looking for devices (about 8 seconds)…');" in code
        assert "if (d.found) dvFound = d.found;" in code

    def test_pairing_connecting_and_forgetting_send_the_address(self):
        """Each has its own path, with the device's address."""
        code = devices_code()
        assert "devicesPost('/devices/pair', { address: pair }," in code
        assert "devicesPost('/devices/connect', { address: connect }," in code
        assert "devicesPost('/devices/forget', { address: forget }," in code

    def test_a_controller_in_pairing_mode_is_paired_by_itself(self):
        """It waits for a game controller, says so meanwhile, then names what it paired."""
        code = devices_code()
        assert ("const d = await devicesPost('/devices/auto', { kind: 'Game controller' }, "
                "'Waiting for a controller (up to 40 seconds)…');") in code
        assert "if (d) flash(`Paired ${d.paired_now || 'a controller'}`);" in code

    def test_forget_is_asked_twice(self):
        """The first press arms the button (it says Sure?); only the second forgets."""
        code = devices_code()
        ask = "if (!armed('dev:' + forget, renderDevices)) return;"
        assert ask in code
        assert code.index(ask) < code.index("devicesPost('/devices/forget'")
        draw = between(code, "function renderDevices()", "async function fetchDevices()")
        assert "const sure = armedKey === 'dev:' + p.address" in draw
        assert "${sure ? 'Sure?' : 'Forget'}" in draw and "small-btn${sure ? ' armed' : ''}" in draw

    def test_a_refusal_is_shown_as_the_remote_shows_them(self):
        """The prompter's own words (a 409) in the red flash; and its silence too."""
        post = between(devices_code(), "async function devicesPost(", "$('dv-bt').addEventListener")
        assert "if (!r.ok) { flash(d.error || 'That did not work', 'ng'); d = null; }" in post
        assert "catch (err) { flash('The prompter did not answer', 'ng'); }" in post

    def test_what_is_going_on_is_said_while_the_prompter_works(self):
        """The status line says it and the buttons wait, for this remote's own asking or another screen's."""
        code = devices_code()
        post = between(code, "async function devicesPost(", "$('dv-bt').addEventListener")
        assert post.index("dvDoing = { path, address: body.address, text };") < post.index("await fetch(path")
        assert post.index("dvDoing = null;") > post.index("await fetch(path")
        draw = between(code, "function renderDevices()", "async function fetchDevices()")
        assert "const doing = dvDoing ? dvDoing.text : d.busy ? d.busy + '…' : '';" in draw
        assert "const off = doing ? ' disabled' : '';" in draw

    def test_it_is_kept_fresh_while_it_is_open(self):
        """Read when the section is opened and every few seconds after, but only while it is in view."""
        page = remote()
        code = devices_code()
        assert "const devicesOpen = () => shown($('dv-status')) && !document.hidden;" in code
        opened = "$('dv-status').closest('.set-sec').querySelector('.sec-head').addEventListener('click', () => { if (devicesOpen()) fetchDevices(); });"
        assert opened in code
        assert "setInterval(() => { if (devicesOpen()) fetchDevices(); }, 5000);" in code
        # The sections are made by groupSettings: the line to open must be there before it is looked for
        assert page.index("(function groupSettings") < page.index(opened)

    def test_a_redraw_with_nothing_new_leaves_the_buttons_alone(self):
        """So a press that lands as the list is read again is not lost."""
        code = devices_code()
        assert "if (el._html !== html) { el.innerHTML = html; el._html = html; }" in code

    def test_what_the_prompter_names_is_escaped(self):
        """Names, kinds and addresses come from outside: none goes into the page as it came."""
        code = devices_code()
        assert '<div class="rec-name">${escapeHtml(d.name)}</div>' in code
        draw = between(code, "function renderDevices()", "async function fetchDevices()")
        assert "at = escapeHtml(p.address)" in draw and "escapeHtml(p.kind)" in draw and "escapeHtml(f.kind)" in draw
        for raw in ("${p.name}", "${p.kind}", "${p.address}", "${f.name}", "${f.kind}", "${f.address}", "${i.name}", "${i.kind}"):
            assert raw not in draw, raw


class TestTheSoundCleaningSection:
    SETTINGS = ("auto", "preset", "engine", "noise", "blend", "gaps", "tones", "learn", "rumble", "clicks", "plosives",
                "deess", "eq", "level", "breaths", "breath_db", "breath_keep", "loudness", "ceiling", "bits", "enhance", "strength", "echo", "check")

    def test_the_section_is_in_the_settings(self):
        """With the switch and the preset in the page itself: its shut line reads them."""
        markup = settings_markup()
        assert '<div class="section-title">Sound cleaning</div>' in markup
        # Top: Processing (the old "clean by itself" switch, three ways now), Profile and the sound check
        assert '<span class="lbl">Processing</span><select id="cl-processing" data-clean="processing"></select>' in markup
        assert 'id="pf-pick"' in markup and 'id="cl-soundcheck"' in markup and 'id="cl-auto"' not in markup
        assert '<span class="lbl">Preset</span><select id="cl-preset" data-clean="preset"></select>' in markup
        # The simple view, and the rest folded under More settings
        for key in ("noise_level", "breaths", "loudness", "enhance"):
            assert f'data-clean="{key}"' in markup, key
        assert 'id="cl-status"' in markup and '<div id="cl-more" hidden></div>' in markup and 'id="cl-more-btn"' in markup

    def test_it_has_a_group_and_a_line(self):
        """Filed under Post, with its own switch on its line and the preset beside it."""
        page = remote()
        assert "['Post', ['Footage', 'After filming', 'Sound cleaning', 'Card reader'," in page
        assert "'Sound cleaning': { sel: 'cl-processing', none: 'off', opt: 'cl-preset', off: 'Off: raw only' }" in between(page, "const SEC_LINE", "(function groupSettings")

    def test_it_starts_by_saying_what_cleaning_is(self):
        """In plain words, straight under the title."""
        markup = settings_markup()
        says = ('<div class="note">After each session the prompter makes a clean copy of the sound beside the original: '
                "noise, hum and rumble taken out, mouth clicks, pops and harsh S sounds softened, the level evened out "
                "and set to a standard loudness, and the gaps between words turned down. The original is never changed.</div>")
        assert says in markup
        assert markup.index('<div class="section-title">Sound cleaning</div>') < markup.index(says) < markup.index('id="cl-processing"')

    def test_it_says_when_nothing_can_be_cleaned(self):
        """Without ffmpeg on the prompter the settings do nothing, and without DeepFilterNet the classic remover works: the status line says which."""
        draw = between(cleaning_code(), "function renderCleaning()", "async function cleaningPost(")
        assert "$('cl-status').textContent = c.available === false ? 'ffmpeg is not installed on the prompter, so nothing can be cleaned.'" in draw
        assert ("(s.engine === 'deepfilter' && c.deepfilter === false ? 'DeepFilterNet is not installed on the prompter, "
                "so the classic noise remover is used.' : '')") in draw

    def test_the_settings_are_under_four_headings_in_order(self):
        """More settings: Noise, Voice, Breaths, Level and loudness, Enhanced, Output, each setting with its label."""
        rows = between(cleaning_code(), "const CLEAN_ROWS = [", "];")
        wanted = ["['Noise'],", "['engine', 'Noise remover'],", "['noise', 'Strength'],", "['blend', 'Mix back some of the original'],",
                  "['gaps', 'Turn down the gaps between words'],", "['tones', 'Hum and fan notes'],",
                  "['learn', 'Classic remover: learn the noise from the gaps between words'],",
                  "['rumble', 'Rumble filter'],", "['Voice'],", "['clicks', 'Mouth clicks'],", "['plosives', 'Soften pops (P and B)'],",
                  "['deess', 'De-ess (harsh S sounds)'],", "['eq', 'Tone'],", "['level', 'Even out the level'],",
                  "['Breaths'],", "['breath_db', 'Turn down by'],", "['Level and loudness'],",
                  "['ceiling', 'Peak ceiling'],", "['Enhanced clean online'],", "['Output'],", "['bits', 'The clean file'],",
                  "['check', 'Say when the sound of a session is cleaned'],"]
        places = [rows.index(w) for w in wanted]
        assert places == sorted(places)

    def test_each_setting_has_its_control(self):
        """A switch or a choice for every setting the prompter keeps, apart from mp3, which is not built yet."""
        page, code = remote(), cleaning_code()
        made = set(re.findall(r'data-clean="([a-z_]+)"', settings_markup()))
        made |= set(re.findall(r"^        \['([a-z_]+)', '", between(code, "const CLEAN_ROWS = [", "];"), re.M))
        assert made == (set(self.SETTINGS) - {"auto"}) | {"processing", "noise_level"}
        build = between(code, "$('cl-more').innerHTML", "async function fetchCleaning()")
        assert '`<select id="cl-${key}" data-clean="${key}"></select>`' in build
        assert '`<label class="switch"><input type="checkbox" id="cl-${key}" data-clean="${key}"><span></span></label>`' in build
        assert "mp3" not in code and "cl-mp3" not in page

    def test_the_choices_have_the_names_people_know_them_by(self):
        """The prompter sends values; the remote says them in words."""
        names = between(cleaning_code(), "const CLEAN_NAMES = {", "};")
        for line in (
            "preset: { voiceover: 'Voiceover', podcast: 'Podcast', tidy: 'Just tidy', post: 'Leave it for post', custom: 'Custom' },",
            "engine: { deepfilter: 'DeepFilterNet (best)', classic: 'Classic', off: 'Off' },",
            "noise: { auto: 'By itself', off: 'Off', very_light: 'Very light', light: 'Light', medium: 'Medium', strong: 'Strong' },",
            "blend: { 0: 'None', 5: '5%', 10: '10%', 20: '20%', 30: '30%' },",
            "gaps: { 0: 'Off', 6: '6 dB', 10: '10 dB', 15: '15 dB' },",
            "tones: { auto: 'Find and take out', off: 'Leave' },",
            "clicks: { off: 'Leave', light: 'Light', strong: 'Strong' },",
            "eq: { natural: 'Natural', warm: 'Warm', presence: 'Presence', radio: 'Radio' },",
            "rumble: { 0: 'Off', 60: '60 Hz', 80: '80 Hz', 100: '100 Hz' },",
            "deess: { off: 'Off', light: 'Light', strong: 'Strong' },",
            "level: { off: 'Off', gentle: 'Gentle', firm: 'Firm' },",
            "loudness: { 0: 'Leave as it is', '-14': '-14 LUFS (loud, for online video)', "
            "'-16': '-16 LUFS (voiceover and podcasts)', '-19': '-19 LUFS', '-23': '-23 LUFS (broadcast)' },",
            "ceiling: { '-1': '-1 dB', '-2': '-2 dB' },",
            "bits: { 24: 'WAV 24-bit', 32: 'WAV 32-bit float' },",
        ):
            assert line in names, line

    def test_a_choice_is_one_with_names_and_the_rest_are_switches(self):
        """Every choice the prompter offers has its names here, and the three switches have none."""
        code = cleaning_code()
        named = set(re.findall(r"^        ([a-z_]+): \{", between(code, "const CLEAN_NAMES = {", "};"), re.M))
        from autocue.cleaning import CHOICES, SWITCHES
        assert named == set(CHOICES) | {"noise_level"}
        assert set(self.SETTINGS) - named == {"auto", "learn", "plosives", "breath_keep", "check"} == set(SWITCHES) - {"mp3"}
        assert "processing" in named        # "auto" is set through Processing now

    def test_the_choices_offered_are_the_prompters(self):
        """The options are drawn from what the prompter says it can do, and the one in use is shown."""
        draw = between(cleaning_code(), "function renderCleaning()", "async function cleaningPost(")
        assert "const options = (choices[key] || []).map(v =>" in draw
        assert '`<option value="${escapeHtml(v)}">${escapeHtml(v in names ? names[v] : v)}</option>`' in draw
        assert "el.value = String(s[key]);" in draw
        assert "if (el.type === 'checkbox') { el.checked = !!s[key]; return; }" in draw

    def test_mouth_clicks_are_a_choice_now(self):
        """Leave, Light or Strong (they were a switch): no row of their own saying which."""
        code = cleaning_code()
        assert "cl-clicks-val" not in code

    def test_it_is_read_from_the_prompter(self):
        """At connection, with the rest of the settings."""
        page = remote()
        fetch = between(page, "async function fetchCleaning()", "function renderCleaning()")
        assert "const r = await fetch('/cleaning');" in fetch
        assert "cleaning = await r.json();" in fetch
        assert "fetchCleaning();" in between(page, "sock.onopen = () => {", "sock.onclose")

    def test_a_change_is_sent_and_the_answer_drawn(self):
        """One setting at a time; the prompter answers with all of them (a preset sets the rest)."""
        code = cleaning_code()
        post = between(code, "async function cleaningPost(body)", "document.querySelectorAll('[data-clean]').forEach(el => el.addEventListener")
        assert "const r = await fetch('/cleaning', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });" in post
        assert "cleaning = d; renderCleaning();" in post
        assert "if (value !== undefined) cleaningPost({ [key]: value });" in code

    def test_a_number_goes_back_as_a_number(self):
        """The prompter does not take "80" for 80: the value sent is the one it offered."""
        code = cleaning_code()
        assert "const value = el.type === 'checkbox' ? el.checked" in code
        assert ": ((cleaning && cleaning.choices && cleaning.choices[key]) || []).find(v => String(v) === el.value);" in code

    def test_a_refusal_is_shown_and_the_control_put_back(self):
        """The red flash, and the settings drawn again as the prompter has them."""
        post = between(cleaning_code(), "async function cleaningPost(body)", "document.querySelectorAll('[data-clean]').forEach(el => el.addEventListener")
        assert "if (!r.ok) { flash(d.error || 'That did not work', 'ng'); renderCleaning(); return; }" in post
        assert "catch (err) { flash('The prompter did not answer', 'ng'); renderCleaning(); }" in post

    def test_a_change_on_another_screen_redraws(self):
        """The prompter tells every screen: the websocket message is the same shape as the answer."""
        told = between(remote(), "case 'cleaning':", "break;")
        assert "cleaning = data;" in told and "renderCleaning();" in told


class TestBothSectionsAreThereInAudioMode:
    def test_neither_is_put_away_with_the_cameras(self):
        """Audio mode hides only what is about cameras and their cards."""
        page = remote()
        only = between(page, "const VIDEO_ONLY = [", "];")
        assert "'Devices'" not in only and "'Sound cleaning'" not in only
        assert "const VIDEO_ONLY = ['Camera Control', 'USB Webcam', 'Footage', 'Card reader', 'Camera Wi-Fi'];" in page

    def test_each_is_a_section_of_its_own_by_the_name_the_mode_goes_by(self):
        """A section is hidden by its title: these two are titles, and each has a group to go in."""
        page = remote()
        titles = re.findall(r'<div class="section-title">(?:<span>)?([^<]+)', settings_markup())
        groups = between(page, "const SET_GROUPS", "(function groupSettings")
        for name in ("Devices", "Sound cleaning"):
            assert titles.count(name) == 1, name
            assert f"'{name}'" in groups, name


class TestTheHouseStyle:
    def test_no_em_dash_in_either_section(self):
        """The owner finds they read as machine-written: the sentence is written another way."""
        markup = settings_markup()
        for part in (devices_code(), cleaning_code(),
                     between(markup, '<div class="section-title">Sound cleaning</div>', '<div class="section-title">Delivery</div>'),
                     between(markup, '<div class="section-title">Devices</div>', '<div class="section-title">System</div>')):
            assert chr(0x2014) not in part
