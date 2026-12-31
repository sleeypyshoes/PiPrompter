"""
A phone or computer asks to come in, and the card on the prompter's own screen is answered with the controller (asked for on
2026-12-25: "I can't click allow or not allow using the Xbox controller"). The real page, with a pretend controller.
"""

from __future__ import annotations

import pytest

from .test_remote_tabs import STATIC, browser, look

PAGE = (STATIC / "index.html").read_text(encoding="utf-8")

SCRIPT = """(async () => {
  const out = {}, posts = [], framed = [], held = new Set();
  // The page's own clock and frames stand still: each turn of the controller's loop is made here
  let now = Date.now(), ts = performance.now() + 1000;
  Date.now = () => now;
  window.requestAnimationFrame = () => 0;
  window.fetch = async (url, o) => {
    if (o && o.body && String(url) === '/camera-access') posts.push(JSON.parse(o.body));
    return { ok: true, status: 200, json: async () => ({}) };
  };
  navigator.getGamepads = () => [{ index: 0, mapping: 'standard', axes: [0, 0, 0, 0],
    buttons: Array.from({ length: 17 }, (_, i) => ({ pressed: held.has(i), value: held.has(i) ? 1 : 0 })) }];
  const turn = () => { ts += 17; pollGamepads(ts); };
  const press = async i => { held.add(i); turn(); held.delete(i); turn(); for (let n = 0; n < 5; n++) await null; await new Promise(r => setTimeout(r, 0)); turn(); };
  const A = 0, B = 1, RB = 5, LEFT = 14, RIGHT = 15;
  const on = () => padNav.el && padNav.el.textContent, up = () => !document.getElementById('cam-ask').hidden;
  const asks = (...ids) => { access.state({ asks: ids.map(id => ({ id, number: 42, name: 'Laptop', all: true })) }); now += 1000; turn(); };
  const take = name => { out[name] = posts.splice(0); };
  document.getElementById('loading-overlay').style.display = 'none';

  await press(LEFT);
  const before = padNav.el;
  asks('one');
  out.first = on();
  await press(LEFT); out.left = on();
  await press(RIGHT); out.right = on();
  await press(LEFT); await press(A); take('allow');
  out.gone = !up(); out.back = !!before && padNav.el === before;

  asks('two'); await press(LEFT); await press(RIGHT); await press(A); take('not now');
  asks('three'); await press(LEFT); await press(B); take('b');

  // Two at once: the second isn't let in by a second press meant for the first
  asks('four', 'five'); await press(LEFT); await press(A); out.next = on(); await press(A); take('two at once');
  now += 1000; await press(A); take('and the second');

  // A press at the moment the card comes is for what was there before
  access.state({ asks: [{ id: 'six', number: 1, name: 'x' }] }); turn(); await press(A); take('too soon');
  access.state({ asks: [] }); turn();

  // The glass turns the messages: left is still left as it is read
  document.getElementById('toasts').classList.add('mh');
  asks('seven'); await press(RIGHT); out.mirrored = on(); await press(LEFT); out.mirroredBack = on();
  document.getElementById('toasts').classList.remove('mh'); access.state({ asks: [] }); turn();

  // Over the camera view, with the controller in multicam's page: the card first, and then that page again
  cams.open = cams.ready = cams.inFrame = true;
  camsFrame().contentWindow.postMessage = m => framed.push(m.action); turn(); padFocus(null);
  asks('eight'); await press(LEFT); await press(RB); out.camera = framed.splice(0); await press(A); take('cameras');
  await press(RIGHT); out.cameraBack = framed.splice(0);
  cams.open = cams.ready = cams.inFrame = false; turn();

  // Typing goes on: the card waits for the keyboard to close
  oskOpen({ label: 'x', value: '' }); asks('nine'); out.typing = menuScope().id; oskClose(false); turn(); out.typed = menuScope().id;
  return JSON.stringify(out);
})()"""


@pytest.mark.skipif(not browser(), reason="no browser to run it in")
async def test_the_controller_answers_who_asks_to_come_in():
    """Every way the card is reached and answered, and where the controller is afterwards."""
    seen = await look(1920, 1080, html=PAGE, script=SCRIPT)
    assert (seen["first"], seen["left"], seen["right"]) == ("Not now", "Allow", "Not now")
    assert seen["allow"] == [{"do": "allow", "id": "one"}] and seen["gone"] and seen["back"]
    assert seen["not now"] == [{"do": "decline", "id": "two"}] and seen["b"] == [{"do": "decline", "id": "three"}]
    assert seen["two at once"] == [{"do": "allow", "id": "four"}] and seen["next"] == "Not now"
    assert seen["and the second"] == [{"do": "decline", "id": "five"}]
    assert seen["too soon"] == []
    assert (seen["mirrored"], seen["mirroredBack"]) == ("Not now", "Allow")
    assert len(seen["camera"]) == 1         # the live switcher's button still reaches multicam, the direction doesn't
    assert seen["cameras"] == [{"do": "allow", "id": "eight"}] and seen["cameraBack"] == ["right"]
    assert (seen["typing"], seen["typed"]) == ("osk", "cam-ask")


LENDING = """(async () => {
  const out = {}, posts = [], held = new Set();
  let ts = performance.now() + 1000, asks = [{ id: 'm1', name: 'Desktop' }], using = [];
  window.requestAnimationFrame = () => 0;
  const real = window.fetch;
  window.fetch = async (url, o) => {
    if (String(url) !== '/multicam/lending') return real(url, o);
    if (o && o.body) { posts.push(JSON.parse(o.body)); asks = []; using = [{ id: 'm1', name: 'Desktop', camera: 'c', camera_name: 'this iPad\u2019s front camera', recording: true, since: 0 }]; }
    return { ok: true, status: 200, json: async () => ({ asks, using, device: 'iPad', url: 'http://127.0.0.1:1', port: 1 }) };
  };
  navigator.getGamepads = () => [{ index: 0, mapping: 'standard', axes: [0, 0, 0, 0],
    buttons: Array.from({ length: 17 }, (_, i) => ({ pressed: held.has(i), value: held.has(i) ? 1 : 0 })) }];
  const turn = () => { ts += 17; pollGamepads(ts); };
  const press = i => { held.add(i); turn(); held.delete(i); turn(); };
  const until = async what => { for (let n = 0; n < 100 && !what(); n++) await new Promise(r => setTimeout(r, 50)); };
  document.getElementById('loading-overlay').style.display = 'none';
  press(14);
  document.dispatchEvent(new Event('visibilitychange'));
  await until(() => document.querySelector('.lent-ask'));
  out.asks = document.querySelector('.lent-ask h2').textContent;
  turn(); out.first = padNav.el && padNav.el.textContent;
  press(15); out.right = padNav.el.textContent;
  press(0);
  await until(() => document.querySelector('.lent-line'));
  out.gone = !document.querySelector('.lent-ask'); out.line = document.querySelector('.lent-line').textContent; out.posts = posts;
  return JSON.stringify(out);
})()"""


@pytest.mark.skipif(not browser(), reason="no browser to run it in")
async def test_the_controller_answers_a_machine_that_asks_for_the_cameras():
    """The question (lent.js) starts on Not now, one direction and A allow it, and then the screen says that it is used."""
    seen = await look(1920, 1080, html=PAGE, script=LENDING)
    assert seen["asks"] == "Let Desktop use this iPad’s cameras?"
    assert (seen["first"], seen["right"]) == ("Not now", "Allow")
    assert seen["posts"] == [{"do": "allow", "id": "m1"}] and seen["gone"]
    assert "Desktop is recording with this iPad’s front camera" in seen["line"]
