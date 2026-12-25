"""Pictures the prompter draws itself are turned as multicam has them turned (its docs/prompter.md, 0.14 on); the footage never is."""

from pathlib import Path

import pytest
from aiohttp import web

from autocue import multicam_link

SRC = Path(multicam_link.__file__).parent


@pytest.mark.parametrize(("said", "turn"), [(0, 0), (90, 90), (180, 180), (270, 270), (None, 0), (45, 0), ("90", 0), (True, 0), (360, 0)])
def test_only_a_quarter_turn_is_believed(said, turn):
    assert multicam_link.camera_of({"id": "a", "rotation": said})["rotation"] == turn


def test_one_that_does_not_say_is_as_it_was():
    assert multicam_link.camera_of({"id": "a"})["rotation"] == 0


async def test_the_reviews_pictures_say_it_too():
    async def ping(_r):
        return web.json_response({"app": "multicam-viewer", "api": 4})

    async def state(_r):
        return web.json_response({"cameras": [{"id": "a", "rotation": 270, "state": {}}, {"id": "b", "state": {}}]})

    async def takes(_r):
        return web.json_response({"takes": [{"id": "t", "started": {"ts": 1000}, "ended": {"ts": 9000}}]})

    async def cameras(_r):
        return web.json_response({"cameras": [{"id": k, "frames": 5} for k in ("a", "b", "gone")]})
    app = web.Application()
    app.add_routes([web.get("/api/ping", ping), web.get("/api/state", state), web.get("/api/takes", takes),
                    web.get("/api/takes/t/cameras", cameras)])
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        got = await multicam_link.take_pictures(url, 0, 10_000)
        assert {c["id"]: c["rotation"] for c in got["takes"][0]["cameras"]} == {"a": 270, "b": 0, "gone": 0}
        assert [c["rotation"] for c in (await multicam_link.status(url))["cameras"]] == [270, 0]
    finally:
        await runner.cleanup()


def test_the_edit_knows_nothing_of_it():
    for path in (SRC / "conform").glob("*.py"):
        assert "rotation" not in path.read_text(encoding="utf-8").lower(), path.name
