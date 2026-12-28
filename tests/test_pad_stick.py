"""
The right stick lent to multicam, to move its focus point over a picture (asked for on 2026-12-22: "I should be able to
use one of the analog sticks to move the cursor around and select my focus"). multicam asks for it from inside our frame
and gives it back; every button stays the prompter's.
"""

from __future__ import annotations

import pytest

from .test_remote_tabs import STATIC, browser, look

PAGE = (STATIC / "index.html").read_text(encoding="utf-8")
STICK = PAGE[PAGE.index("const STICK_LEND_ZONE"):PAGE.index("// Quick adjustments while reading, with no menu:")]

# The real code, with a pretend frame and controller round it
BENCH = """<!DOCTYPE html><div id="set-nav"></div><script>
const sent = [], out = {}; let reading = false, ts = 0;
const cams = { open: true, ready: true, inFrame: true }, padNav = { lastUse: 0 };
const camsFrame = () => ({ contentWindow: { postMessage: m => sent.push(m) } });
const prompterActive = () => reading;
@@STICK@@
const pad = (x, y, mapping = 'standard') => ({ mapping, axes: [0, 0, x, y] });
const bar = { id: 'cams-bar' };
const run = (pads, n = 1, scope = bar) => { let r; for (let i = 0; i < n; i++) { ts += 16.7; r = stickSend(pads, scope, ts); } return r; };
const take = name => { out[name] = sent.splice(0); };
</script>""".replace("@@STICK@@", STICK)

SCRIPT = """(() => {
  run([pad(1, 0)], 10); take('not asked for');
  stickLend(true); run([pad(0.1, 0.1)], 10); take('at rest');
  out.lent = run([pad(1, 0)], 60); take('a second held right');
  run([pad(0, 0)], 30); take('let go');
  run([pad(-0.59, 0)], 1); take('half left');
  run([pad(0, 1)], 3, { id: 'osk' }); take('our keyboard over it');
  run([pad(0, 1)], 3); take('and gone');
  run([pad(1, 1, '')], 6); take('an odd controller');
  run([pad(0, 1)], 3); sent.length = 0; reading = true; out.reading = run([pad(0, 1)], 5); take('a read starts'); out.wait = stickWait; reading = false;
  run([pad(0, 1)], 5); take('after it');
  stickLend(true); run([pad(1, 0)], 3); sent.length = 0; stickLend(false, true); take('given back'); stickLend(false, true); take('twice');
  reading = true; stickLend(true); run([pad(1, 0)], 5); take('asked for in a read'); reading = false;
  cams.ready = false; stickLend(true); run([pad(1, 0)], 5); take('asked for before it is ready'); cams.ready = true;
  for (const [on, kind] of [[window, 'blur'], [window, 'pagehide'], [document, 'visibilitychange']]) {
    stickLend(true); run([pad(1, 0)], 5); sent.length = 0;
    on.dispatchEvent(new Event(kind)); on.dispatchEvent(new Event(kind)); take(kind);
  }
  return JSON.stringify(out);
})()"""

ZERO = {"type": "multicam-pad", "action": "stick", "x": 0, "y": 0}
BACK = {"type": "multicam-pad-capture", "stick": "right", "on": False}


@pytest.mark.skipif(not browser(), reason="no browser to run it in")
async def test_the_stick_is_lent_and_given_back():
    seen = await look(1200, 800, html=BENCH, script=SCRIPT)
    assert seen["not asked for"] == [] == seen["at rest"]
    held = seen["a second held right"]
    assert seen["lent"] is True and 24 <= len(held) <= 31 and all(m == {**ZERO, "x": 1} for m in held)
    assert seen["let go"] == [ZERO]         # one, and then nothing
    assert [m["x"] for m in seen["half left"]] == [-0.5]
    assert seen["our keyboard over it"] == [ZERO] and seen["and gone"][0] == {**ZERO, "y": 1}
    assert seen["an odd controller"] == [ZERO]
    # A read has the stick back at once, and it does nothing here until it has been let go
    assert seen["a read starts"] == [ZERO, BACK] and seen["reading"] is False and seen["wait"] is True and seen["after it"] == []
    assert seen["given back"] == [ZERO] and seen["twice"] == []
    # Looked away from while it is held: the point stops there and then, and is told so once
    assert seen["blur"] == seen["pagehide"] == seen["visibilitychange"] == [ZERO]
    assert seen["asked for in a read"] == [] == seen["asked for before it is ready"]


def test_only_its_own_frame_may_ask_and_every_way_out_ends_the_loan():
    listener = PAGE[PAGE.index("e.source !== camsFrame().contentWindow || !d) return;"):]
    ask = "if (d.type === 'multicam-pad-capture') { if (d.stick === 'right' && typeof d.on === 'boolean') stickLend(d.on, true); return; }"
    assert ask in listener and PAGE.count("stickLend(d.on") == 1
    ready = listener[listener.index("if (d.ready) {"):]
    assert ready.index("stickLend(false, true);") < ready.index("cams.ready = true;") and "padStick: true" in ready
    shut = PAGE[PAGE.index("async function camsShow(open, sound)"):]
    assert shut.index("stickLend(false);") < shut.index("cams.open = false;")
    gone = PAGE[PAGE.index("'gamepaddisconnected'"):]
    assert "if (!Array.from(navigator.getGamepads()).some(Boolean)) stickLend(false);" in gone[:250]


def test_the_stick_does_nothing_else_meanwhile():
    poll = PAGE[PAGE.index("function pollGamepads(ts)"):PAGE.index("const STICK_LEND_ZONE")]
    assert poll.index("if (lent || stickWait) scrollY = 0;") < poll.index("camsPad('scroll'")
    assert "if (!scope && prompterActive() && !stickWait) padQuick(pads, ts);" in poll
    # The buttons are read before the stick is looked at: Record, Stop and Back work as they did
    assert poll.index("padMenuButton(i);") < poll.index("stickSend(")
