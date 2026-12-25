"""
A camera beside the sound in the review, the Freestyle list with the controller, and RT
(HANDOVER-multicam-reply-4.md, 2026-12-21).

Multicam (api 2, 0.12.0) keeps small pictures of every camera while it records, timed by the clock.
The prompter works out the clock time of the moment playing (`wall`) and the page shows the picture
multicam kept for it, one camera at a time.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web

from autocue import multicam_link
from autocue.linecheck import LineCheck
from autocue.review_player import ReviewPlayer, pieces_from

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"


def page():
    return (STATIC / "index.html").read_text(encoding="utf-8")


class TestTheClock:
    def test_a_take_in_a_master_is_timed_from_the_masters_start(self):
        fake = SimpleNamespace(masters=[{"file": "audio_x/run_01.wav", "started": 1000.0}], master=None)
        take = {"master": "audio_x/run_01.wav", "masterAt": 12.5, "at": 9999.0, "duration": 3.0}
        assert LineCheck.file_wall(fake, take) == 1012.5

    def test_without_a_master_it_comes_from_the_takes_own_times(self):
        fake = SimpleNamespace(masters=[], master=None)
        take = {"at": 2000.0, "duration": 4.0, "audioLead": 0.5}
        assert LineCheck.file_wall(fake, take) == 1995.5

    def test_pieces_carry_their_clock_time(self, tmp_path):
        (tmp_path / "a.wav").write_bytes(b"x")
        timeline = {"segments": [{"id": 1, "sentence": 0, "from": 0.2, "length": 2.0, "wall": 1000.2},
                                 {"id": 2, "sentence": 1, "from": 0.1, "length": 1.0, "wall": 1500.1}]}
        assert [p["wall"] for p in pieces_from(timeline, lambda i: tmp_path / "a.wav")] == [1000.2, 1500.1]

    def test_the_player_says_the_clock_time_of_where_it_is(self):
        player = ReviewPlayer()
        player.pieces = [{"id": 1, "sentence": 0, "from": 0, "length": 2.0, "at": 0.0, "wall": 1000.0},
                         {"id": 2, "sentence": 1, "from": 0, "length": 2.0, "at": 2.0, "wall": 1500.0}]
        player._at = 2.5
        assert player.state()["wall"] == 1500500     # ms: half a second into the second piece
        player.pieces[1]["wall"] = None
        assert player.state()["wall"] is None


async def engine(api=2, takes=None, cams=None, keeps=True):
    app = web.Application()

    async def ping(_r):
        return web.json_response({"app": "multicam-viewer", "version": "0.12.0", "api": api})

    async def listed(_r):
        return web.json_response({"ok": True, "takes": takes or []})

    async def cameras(r):
        return web.json_response({"ok": True, "cameras": (cams or {}).get(r.match_info["id"], [])})

    async def kept(_r):
        return web.json_response({"ok": True, "on": keeps})

    app.router.add_get("/api/take_pictures", kept)
    app.router.add_get("/api/ping", ping)
    app.router.add_get("/api/takes", listed)
    app.router.add_get("/api/takes/{id}/cameras", cameras)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


class TestMulticamsPictures:
    def test_only_takes_overlapping_the_read_are_listed_with_their_cameras(self):
        async def go():
            takes = [{"id": "new", "started": {"ts": 50_000}, "ended": {"ts": 60_000}},
                     {"id": "ours", "started": {"ts": 10_000}, "ended": {"ts": 20_000}},
                     {"id": "old", "started": {"ts": 1_000}, "ended": {"ts": 2_000}}]
            cams = {"ours": [{"id": "a", "name": "Wide", "first_ts": 10_100, "last_ts": 19_900, "frames": 140},
                             {"id": "b", "name": "Close", "frames": 0}]}
            runner, url = await engine(takes=takes, cams=cams)
            try:
                return await multicam_link.take_pictures(url, 9_000, 21_000)
            finally:
                await runner.cleanup()
        got = asyncio.run(go())
        assert got["up"] and got["api"] == 2
        assert [t["id"] for t in got["takes"]] == ["ours"]
        assert [c["id"] for c in got["takes"][0]["cameras"]] == ["a"]     # a camera with no pictures is left out

    @pytest.mark.parametrize("on, said", [(False, "Review copies are off (multicam: Tools)"), (True, "")])
    def test_none_kept_because_they_are_switched_off_there_is_said(self, on, said):
        async def go():
            runner, url = await engine(api=3, takes=[{"id": "t", "started": {"ts": 10}, "ended": {"ts": 20}}], keeps=on)
            try:
                return await multicam_link.take_pictures(url, 0, 30)
            finally:
                await runner.cleanup()
        assert asyncio.run(go())["problem"] == said

    def test_an_older_multicam_says_why(self):
        async def go():
            runner, url = await engine(api=1)
            try:
                return await multicam_link.take_pictures(url, 0, 1)
            finally:
                await runner.cleanup()
        got = asyncio.run(go())
        assert got["takes"] == [] and "0.12" in got["problem"]

    def test_no_engine_never_raises(self):
        got = asyncio.run(multicam_link.take_pictures("http://127.0.0.1:9", 0, 1, timeout=1))
        assert not got["up"] and got["problem"]


class TestThePage:
    def test_the_review_shows_a_camera_by_the_clock(self):
        html = page()
        assert '<button type="button" id="sb-rcam" onclick="reviewCamNext()" hidden' in html
        assert "/proxy/frame?ts=${Math.round(wall)}" in html
        assert "'No camera picture for this read'" in html
        assert "if (!document.getElementById('sb-review').hidden && rcam.base) { reviewCamNext(); return; }" in html

    def test_the_freestyle_list_moves_with_the_controller(self):
        html = page()
        assert "if (cams.open && !pick.hidden && scope.id !== 'cam-ask') {" in html      # one who asks to come in goes before it
        assert "scope = pick;       // the naming panel" in html

    def test_rt_goes_to_the_freestyle_button_and_starts_nothing(self):
        html = page()
        assert "else if (!camsTheirs()) camsToRecord();" in html
        assert "if (i === 7) { camsToRecord(); return; }" in html
        body = html.split("function camsToRecord() {")[1].split("\n        }")[0]
        assert "sendWs" not in body and "padFocus(document.getElementById('cams-rec'));" in body

    def test_every_id_on_the_page_is_used_once(self):
        """Two elements with one id: the second is never found (the review's camera box once shared the Camera row's)."""
        import collections
        import re
        for name in ("index.html", "remote.html"):
            # The fixed markup: a script's templates may offer one id in places only one of which shows
            html = re.sub(r"<script.*?</script>", "", (STATIC / name).read_text(encoding="utf-8"), flags=re.S)
            twice = [k for k, n in collections.Counter(re.findall(r'\sid="([^"$]+)"', html)).items() if n > 1]
            assert twice == [], (name, twice)
