"""
"A new session of its own", under a clip that is in a session already, asks before it moves anything. On 28 Dec 2026 it moved
one at a single press, by somebody who was looking for a way to delete it.
"""
import pytest

from tests.test_remote_tabs import STATIC, browser, look

FOOTAGE = """{ list: { line: 'All copied and safe', look: 'ok', count: '1 of 1 clip in', more: 0, rows: [{ name: 'C0129.MP4', camera: 'ILCE-7M4', state: 'safe',
  stamp: '2026-12-28_01-59-00', key: 'ILCE-7M4/C0129.MP4', to: 'Shoot 28 Dec', word: 'Copied and safe', about: 'ILCE-7M4' }] }, cards: [], older: [], for: [], unmatched: [] }"""
JOBS = "{ jobs: [{ stamp: '2026-12-28_01-59-00', name: 'Shoot 28 Dec', stages: {}, facts: {} }, { stamp: '2026-12-28_03-17-14', name: 'The red light', stages: {}, facts: {} }], available: [], paused: false }"

TRY = """(async () => {
  const sent = [], wait = () => new Promise(r => setTimeout(r, 60));
  window.fetch = async (url, how) => {
    if (how && how.method === 'POST') sent.push([String(url), JSON.parse(how.body)]);
    return new Response(JSON.stringify(String(url).startsWith('/jobs') ? JOBS : FOOTAGE), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  const box = () => document.getElementById('BOX');
  const choose = async to => { const s = box().querySelector('SELECT'); s.value = to; s.dispatchEvent(new Event('change', { bubbles: true })); await wait(); };
  const press = async words => { [...box().querySelectorAll('button')].find(b => b.textContent === words).click(); await wait(); };
  SHOW
  await wait();
  const out = {};
  await choose('new');
  out.asked = box().textContent; out.beforeYes = sent.length;
  await press('Leave it where it is');
  out.left = [sent.length, !!box().querySelector('SELECT')];
  await choose('new'); await press('Make a new session');
  out.yes = sent.splice(0);
  await choose('2026-12-28_03-17-14');
  out.straight = sent.splice(0);
  return JSON.stringify(out);
})()""".replace("JOBS", JOBS).replace("FOOTAGE", FOOTAGE)

PAGES = {
    "remote.html": ("fl-rows", "select[data-filed]", f"footage = {FOOTAGE}; jobs = {JOBS}; flOwn = ''; renderClips();"),
    "index.html": ("mx-footage", "select[data-clip]", f"mx.data.footage = {FOOTAGE}; mx.data.jobs = {JOBS}; mx.open.clips = true; mx.html.footage = undefined; mxRender('footage');"),
}


@pytest.mark.skipif(not browser(), reason="no browser to open the pages in")
@pytest.mark.parametrize("page", PAGES)
async def test_it_asks_first_and_the_other_sessions_do_not(page):
    box, select, show = PAGES[page]
    script = TRY.replace("BOX", box).replace("SELECT", select).replace("SHOW", show)
    got = await look(1200, 900, html=(STATIC / page).read_text(encoding="utf-8"), script=script)
    assert "Take it out of Shoot 28 Dec, into a new session of its own? Nothing is deleted." in got["asked"] and got["beforeYes"] == 0
    assert got["left"] == [0, True]
    clip = {"do": "move", "stamp": "2026-12-28_01-59-00", "key": "ILCE-7M4/C0129.MP4"}
    assert got["yes"] == [["/footage/clip", {**clip, "to": "new"}]]
    assert got["straight"] == [["/footage/clip", {**clip, "to": "2026-12-28_03-17-14"}]]
