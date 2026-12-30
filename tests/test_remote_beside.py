"""
The remote with the cameras beside the script (29 Dec 2026, from Suhail's first real try of it): the line between the two is
dragged, A− and A+ size the text on this page, and the sound's level is always in sight.
"""

import pytest
from tests.test_text_fits import seen

START = """(async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms)), $ = id => document.getElementById(id), out = {};
  for (let i = 0; i < 100 && !document.querySelector('#preview .word'); i++) await wait(100);
  const at = id => { const r = $(id).getBoundingClientRect(); return { x: r.left, y: r.top, w: Math.round(r.width), h: Math.round(r.height), right: r.right, bottom: r.bottom }; };
"""
DRAG = START + """
  if (!document.body.classList.contains('cams-beside')) camsBeside(true);
  $('cams-drag').setPointerCapture = () => {};
  const up = innerHeight > innerWidth && innerWidth < 1120, big = () => up ? at('tab-cams').h : at('tab-cams').w;
  const ev = (type, x, y) => $('cams-drag').dispatchEvent(new PointerEvent(type, { bubbles: true, clientX: x, clientY: y, pointerId: 1 }));
  const drag = by => { const r = at('cams-drag'); ev('pointerdown', r.x + 5, r.y + 5); ev('pointermove', r.x + 5 - (up ? 0 : by), r.y + 5 + (up ? by : 0)); ev('pointerup', 0, 0); };
  const key = k => $('cams-drag').dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));
  await wait(200); const first = big();
  drag(60); out.by = big() - first; out.kept = parseFloat(localStorage.getItem(up ? 'pp-cams-h' : 'pp-cams-w')) > 0;
  const c = at('tab-cams'), l = at('tab-live'); out.meet = Math.abs(up ? c.bottom - l.y : l.right - c.x) < 2;
  drag(5000); const s = at('start-btn'), t = at('tab-live'); out.start = s.w > 0 && s.x >= t.x - 1 && s.right <= t.right + 1 && s.bottom <= t.bottom + 1;
  drag(-5000); out.least = big(); const least = big(); key(up ? 'ArrowDown' : 'ArrowLeft'); out.key = big() > least;
  key('Enter'); out.back = big() === first && !localStorage.getItem(up ? 'pp-cams-h' : 'pp-cams-w');
  return JSON.stringify(out); })()"""


@pytest.mark.parametrize("width,height", [(1440, 900), (1024, 768), (768, 1024), (390, 844), (844, 390)])
async def test_the_line_between_the_script_and_the_cameras_is_dragged(tmp_path, monkeypatch, width, height):
    """Either side, kept on this device, never so far that Start is out of reach. The arrow keys move it, Enter puts it back."""
    out = await seen(tmp_path, monkeypatch, "/remote", width, height, DRAG)
    assert abs(out.pop("by") - 60) <= 1 and out.pop("least") >= 120
    assert out == {"kept": True, "meet": True, "start": True, "key": True, "back": True}


SIZES = START + """
  const px = () => parseFloat(getComputedStyle($('preview')).fontSize), glass = () => +document.querySelector('[data-setting="fontSize"]').value;
  const a = px(), g = glass(), wide = innerWidth >= 1120;
  $('ph-more').click(); out.here = !!document.querySelector('[data-size="here"]');
  const press = (of, by) => document.querySelector(`[data-size="${of}"][data-by="${by}"]`).click();
  if (wide) $('hd-more').click(); else press('here', 1);
  out.larger = px() > a; out.glassLeft = glass() === g; out.kept = parseFloat(localStorage.getItem('pp-read-size'));
  const b = px(); press('glass', 1); out.glass = glass() - g; out.pageLeft = px() === b; out.stays = !$('ph-sheet').hidden;
  for (let i = 0; i < 20; i++) $('hd-less').click(); out.least = px() / a; out.stops = $('hd-less').disabled;
  return JSON.stringify(out); })()"""


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
async def test_a_minus_and_a_plus_size_the_text_on_this_page(tmp_path, monkeypatch, width, height):
    """They changed the prompter's glass and nothing here. The glass's own size is in the same menu, by its name."""
    out = await seen(tmp_path, monkeypatch, "/remote", width, height, SIZES)
    assert out.pop("least") == pytest.approx(0.6, abs=0.01)
    assert out == {"here": width < 1120, "larger": True, "glassLeft": True, "kept": 1.15, "glass": 2, "pageLeft": True, "stays": True, "stops": True}


SOUND = START + """
  const say = l => { loudShow({ open: true, now: -20, peak: -12, clipping: false, missing: false, lent: false, state: 'Working', ...l }); return $('sound-bar').querySelector('.say').textContent; };
  clearTimeout(loud.timer); loud.busy = true;
  out.shown = $('sound-bar').checkVisibility();
  out.says = [say({}), say({ clipping: true }), say({ missing: true, open: false }), say({ lent: true, open: false }), say({ state: 'Too quiet' })];
  $('sound-bar').click(); await wait(300); out.opens = [...document.querySelectorAll('.set-group')].some(g => !g.hidden && g.checkVisibility());
  return JSON.stringify(out); })()"""


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
async def test_the_level_is_in_sight(tmp_path, monkeypatch, width, height):
    """It was only in the sound's settings. Pressing it opens them."""
    out = await seen(tmp_path, monkeypatch, "/remote", width, height, SOUND)
    assert out == {"shown": True, "says": ["-12 dB", "Too loud", "No microphone", "In use by Studio", "Too quiet"], "opens": True}


FOLLOW = START + """
  $('preview').insertAdjacentHTML('beforeend', '<div style="height: 3000px"></div>');      // long enough to scroll
  camsBeside(true); await wait(300);
  state.prompting = true; phoneStatus(); followNow(); await wait(200);
  const v = $('preview'), away = () => { v.dispatchEvent(new WheelEvent('wheel', { bubbles: true })); v.scrollTop = v.scrollHeight; };
  out.follows = following && v.scrollTop < 5;
  away(); await wait(200); out.leaves = !following && $('follow-btn').checkVisibility();
  const r = $('follow-btn').getBoundingClientRect(), top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  out.reached = top && top.id;
  top.click(); await wait(300);           // straight after the scroll, while a trackpad would still be running on
  out.back = following && !$('follow-btn').checkVisibility(); out.moved = v.scrollTop < v.scrollHeight - v.clientHeight - 20;
  return JSON.stringify(out); })()"""


@pytest.mark.parametrize("width,height", [(1440, 900), (1120, 760), (1024, 768), (390, 844)])
async def test_follow_reader_can_be_pressed(tmp_path, monkeypatch, width, height):
    """On a wide screen the script was drawn over the button and took its presses (30 Dec 2026, on a shoot). It also has to
    hold when pressed straight after scrolling away."""
    out = await seen(tmp_path, monkeypatch, "/remote", width, height, FOLLOW)
    assert out == {"follows": True, "leaves": True, "reached": "follow-btn", "back": True, "moved": True}


LISTEN = START + """
  const b = $('listen-btn'), real = window.fetch, word = () => b.textContent.trim(); let to = null, asked = 0, cut = 0;
  window.fetch = (url, o) => { if (!String(url).startsWith('/listen.pcm')) return real(url, o); asked++; o.signal.addEventListener('abort', () => cut++);
    return Promise.resolve(new Response(new ReadableStream({ start(c) { to = c; } }), { headers: { 'X-Rate': '16000' } })); };
  const send = (level, seconds) => { to.enqueue(new Uint8Array(new Int16Array(16000 * seconds).fill(level * 32767).buffer)); return wait(80); };
  clearTimeout(loud.timer); loud.busy = true; loudShow({ open: true, now: -20, peak: -12, state: 'Working' });
  const r = at('listen-btn'), s = at('sound-bar'); out.sight = b.checkVisibility() && r.right <= innerWidth && s.right <= r.x + 1 && s.w > 150;
  out.off = word(); b.click(); await wait(50); out.first = [word(), asked];
  b.click(); await wait(100); await send(.3, .1); out.second = [word(), asked, b.getAttribute('aria-pressed')];
  out.settings = $('mic-listen').textContent;
  b.click(); await wait(50); out.stopped = [word(), cut];
  b.click(); await wait(100); out.again = [word(), asked];
  await send(1, 1); await send(.2, .1); await send(1, 1); out.loudSpeech = word();
  await send(1, 1); out.howl = [word(), cut, [...document.querySelectorAll('.toast.warning')].some(t => t.textContent.includes('howl'))];
  return JSON.stringify(out); })()"""


@pytest.mark.parametrize("width,height", [(1440, 900), (1024, 768), (390, 844), (844, 390)])
async def test_the_microphone_is_heard_from_the_level_in_one_place(tmp_path, monkeypatch, width, height):
    """It was only in the settings. The first press asks for headphones, later ones don't, and a howl ends it by itself."""
    out = await seen(tmp_path, monkeypatch, "/remote", width, height, LISTEN)
    assert out == {"sight": True, "off": "Listen", "first": ["Headphones in?", 0], "second": ["Listening", 1, "true"],
                   "settings": "🎧 Stop listening", "stopped": ["Listen", 1], "again": ["Listening", 2], "loudSpeech": "Listening",
                   "howl": ["Listen", 2, True]}
