"""Messages are small cards in the corner that can be closed, on the prompter and the remote alike.

The user, 22 Dec 2026: the square box in the middle of the screen could not be got rid of. One piece of
code, the same in both pages; run here in node with a stand-in for the page.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).parent.parent / "src" / "autocue" / "static"
GLASS, REMOTE = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "remote.html"))
NODE = shutil.which("node")


def block(page):
    at = page.index("// ---- messages: small cards")
    return "\n".join(line.strip() for line in page[at:page.index("// ---- end of messages")].splitlines())


STAGE = r"""
let now = 0, reading = false, jobs = [];
const setTimeout = (f, ms) => { const j = { f, at: now + ms }; jobs.push(j); return j; };
const clearTimeout = j => { jobs = jobs.filter(x => x !== j); };
const pass = ms => { now += ms; for (const j of jobs.filter(x => x.at <= now)) { clearTimeout(j); j.f(); } };
const make = () => ({ kids: [], attrs: {}, on: {}, hidden: false, className: '', textContent: '', offsetWidth: 360,
    style: { setProperty() {} }, append(...k) { k.forEach(x => { x.up = this; this.kids.push(x); }); },
    remove() { this.up.kids = this.up.kids.filter(x => x !== this); },
    setAttribute(a, v) { this.attrs[a] = v; }, addEventListener(t, f) { this.on[t] = f; } });
const box = make(), window = { innerWidth: 1920, innerHeight: 1080, addEventListener() {} };
const document = { getElementById: () => box, createElement: make, querySelectorAll: () => [] };
const TOAST_CLEAR = '';
const toastReading = () => reading;
const says = () => box.kids.filter(k => !k.hidden).map(k => k.kids[0].textContent);
"""


def run(body):
    if not NODE:
        pytest.skip("needs node")
    done = subprocess.run([NODE, "-"], input=STAGE + block(GLASS) + "\nconsole.log(JSON.stringify((() => {" + body + "})()))",
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_both_pages_have_the_same_code():
    assert block(GLASS) == block(REMOTE)


def test_nothing_is_left_of_the_boxes_in_the_middle():
    for page in (GLASS, REMOTE):
        assert '<div id="toasts">' in page
        for old in ('id="notice"', 'id="take-flash"', 'id="flash"', "showFlash(", " notice("):
            assert old not in page, old


@pytest.mark.parametrize(("level", "gone"), [("ok", 4000), ("info", 4000), ("warning", 6000)])
def test_each_goes_after_its_time(level, gone):
    assert run(f"toast('a', '{level}'); pass({gone - 1}); const b = says(); pass(1); return [b, says()];") == [["a"], []]


def test_an_error_stays_until_it_is_closed():
    assert run("toast('a', 'error'); pass(9e6); const b = says(); box.kids[0].on.click({ stopPropagation() {} });"
               "return [b, says()];") == [["a"], []]


def test_the_same_message_again_starts_its_time_again():
    assert run("toast('a'); pass(3000); toast('a'); pass(3000); return says();") == ["a"]


def test_a_key_takes_over_the_card_that_is_there():
    assert run("toast('Mic lost', 'error', 'mic'); toast('Mic back', 'ok', 'mic'); const b = says(); pass(4000); return [b, says()];") \
        == [["Mic back"], []]


def test_at_most_three_and_an_error_is_the_last_to_be_pushed_out():
    assert run("toast('e', 'error'); toast('b'); toast('c'); toast('d'); return says();") == ["e", "c", "d"]
    assert run("for (const t of 'abcd') toast(t, 'error'); return says();") == ["b", "c", "d"]


def test_closing_takes_the_newest_and_says_when_there_was_none():
    assert run("toast('a'); toast('b'); return [toastClose(), says(), toastClose(), toastClose()];") == [True, ["a"], True, False]


def test_an_error_in_a_read_rests_and_is_not_what_b_closes():
    assert run("reading = true; toast('a', 'error'); pass(7999); const b = says(); pass(1); return [b, says(), toastClose(), toasts.length];") \
        == [["a"], [], False, 1]
    assert "if (!reading) toasts.forEach(t => { t.el.hidden = false; });" in GLASS      # back after the read


def test_multicams_messages_are_text_with_a_known_level():
    out = run("toastFromMulticam({ id: 7, kind: 'warning', text: '<b>x</b>' }); toastFromMulticam({ id: 8, kind: 'made up', text: '<b>x</b>' });"
              "toastFromMulticam({ id: 9, kind: 'ok', text: { a: 1 } }); return [says(), box.kids.map(k => k.className)];")
    assert out == [["<b>x</b>"], ["toast info"]]
    assert "innerHTML" not in block(GLASS)


def test_only_multicams_own_frame_can_send_one():
    for page, check in ((GLASS, "e.source !== camsFrame().contentWindow || !d) return;"), (REMOTE, "e.origin !== mcam.origin || !d) return;")):
        assert 0 < page.index(check) < page.index("if (d.type === 'multicam-toast') { toastFromMulticam(d); return; }")
        assert "e.source.postMessage({ type: 'multicam-host', toasts: true, recordFloat: false" in page


def test_b_is_for_what_is_open_before_it_is_for_a_message():
    behind = GLASS.split("function toastBehindMenu()")[1].split("function ")[0]
    for what in ("osk.open", "padNav.editing", "editOpen()", "prompterActive()"):
        assert what in behind
    assert "else if (i === 1) { if (toastBehindMenu() || (!offKeep() && !toastClose())) padBack(); }" in GLASS
