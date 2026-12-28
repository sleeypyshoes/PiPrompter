"""
The bar of controls on the remote (25 Dec 2026: "it looks slapdash": Freestyle sat alone on a row, and so did My
voice / Steady speed). In a real browser, at each size, in each state: no row of odds and ends, nothing that jumps, and
nothing too small for a finger.
"""

from __future__ import annotations

import pytest

from .test_remote_tabs import browser
from .test_text_fits import seen

STATES = """(async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms)), out = {};
  const until = async f => { for (let i = 0; i < 100 && !f(); i++) await wait(50); await wait(300); };
  await until(() => typeof ws !== 'undefined' && ws && ws.readyState === 1 && wordEls.length);
  const look = name => {
    out[name] = [...document.querySelectorAll('#deck button, #free-go button, #mover-voice-say')].filter(e => e.checkVisibility()).map(e => {
      const r = e.getBoundingClientRect();
      return { id: e.id, x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), off: !!e.disabled,
               cut: e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1, out: r.left < 0 || r.right > innerWidth || r.bottom > innerHeight,
               top: e.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)) }; });
  };
  const steady = async on => { send({ type: 'mover', how: on ? 'steady' : 'voice' }); await until(() => mover.steady === on); };
  await steady(false); look('ready');
  await steady(true); look('ready, steady'); await steady(false);
  $('start-btn').click(); await until(() => state.prompting && document.body.classList.contains('reading')); look('recording');
  $('pause-btn').click(); await until(() => state.paused); look('paused');
  $('pause-btn').click(); await until(() => !state.paused);
  await steady(true); look('steady'); await steady(false);
  $('start-btn').click(); await until(() => !state.prompting && !document.body.classList.contains('reading'));
  if (innerWidth < 1120) document.querySelector('nav button[data-view="free"]').click();
  await wait(200); look('before a freestyle');
  $('free-btn').click(); await until(() => free.on && document.body.classList.contains('filming')); look('freestyle');
  await wait(1200); $('free-btn').click(); await until(() => !free.on);
  return JSON.stringify(out);
})()"""

SIZES = [(360, 740), (412, 915), (667, 375), (844, 390), (668, 1057), (820, 1180), (1024, 700), (1037, 668), (1180, 820), (1440, 900), (1920, 1080)]


def rows(buttons):
    """The buttons by the row they are in."""
    found = {}
    for b in buttons:
        found.setdefault(next((y for y in found if abs(y - (b["y"] + b["h"] / 2)) < 12), b["y"] + b["h"] / 2), []).append(b)
    return list(found.values())


def where(buttons, but=()):
    return {b["id"]: (b["x"], b["y"], b["w"], b["h"]) for b in buttons if b["id"] not in but}


@pytest.mark.skipif(not browser(), reason="no browser to look with")
@pytest.mark.parametrize("width, height", SIZES)
async def test_the_bar_in_every_state(tmp_path, monkeypatch, width, height):
    states = await seen(tmp_path, monkeypatch, "/remote", width, height, STATES)
    assert len(states) == 7
    wide = width >= 1120
    for name, buttons in states.items():
        ids = {b["id"] for b in buttons}
        for b in buttons:
            told = f"{b['id']} when {name} at {width}x{height}: {b}"
            assert not b["out"] and not b["cut"], told
            assert b["id"] == "mover-voice-say" or b["w"] >= 44 and b["h"] >= 44, told
            assert b["off"] or b["top"], "covered: " + told
        for row in rows(buttons):
            assert len(row) > 1 or row[0]["w"] > (0.4 if wide else 0.9) * width, f"{row[0]['id']} is alone in its row when {name} at {width}x{height}"
        assert ("free-btn" if "freestyle" in name else "start-btn") in ids

    # The choice, and the speed, have one place whatever is chosen
    speed = ("mover-speed", "mover-voice-say", "mover-down", "mover-up")
    assert where(states["recording"]) == where(states["paused"])
    assert where(states["recording"], speed) == where(states["steady"], speed)
    assert where(states["ready"], speed) == where(states["ready, steady"], speed)
    at = {n: {b["id"]: b for b in s} for n, s in states.items()}
    if wide:        # one bar: nothing in it moves from Start to Stop
        assert where(states["ready"]) == where(states["recording"])
        assert at["recording"]["free-btn"]["off"] and at["ready"]["pause-btn"]["off"] and not at["ready"]["free-btn"]["off"]
        stop = at["freestyle"]["free-btn"]
        assert (stop["x"], stop["y"]) == (at["ready"]["start-btn"]["x"], at["ready"]["start-btn"]["y"])
    # What starts and stops is the biggest there is
    for name in ("ready", "recording", "paused", "steady"):
        size = {b["id"]: b["w"] * b["h"] for b in states[name] if not b["id"].startswith("mover")}
        assert size["start-btn"] == max(size.values()), name
