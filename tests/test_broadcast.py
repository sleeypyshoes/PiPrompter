"""
Sending to the screens: a phone that has stopped reading must not hold up
the prompter, screens may join and leave at any moment, and a bad message
or a handler that raises must not cost a screen its connection.
"""

import asyncio
import json
import socket

import aiohttp
import pytest
from aiohttp import web

import autocue.server as server_mod
from autocue.server import Screen, WebServer

BIG = "x" * 60_000


@pytest.fixture
async def live(tmp_path, monkeypatch):
    """The real server's /ws on a real port."""
    monkeypatch.setattr(server_mod, "load_config", lambda: {})
    monkeypatch.setattr(server_mod, "save_config", lambda config: True)
    server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"),
                       scripts_folder=str(tmp_path / "scripts"))
    app = web.Application()
    app.router.add_get("/ws", server._handle_websocket)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    session = aiohttp.ClientSession()
    yield server, port, session
    await session.close()
    await runner.cleanup()


async def until(condition, seconds=5.0):
    for _ in range(int(seconds / 0.02)):
        if condition():
            return True
        await asyncio.sleep(0.02)
    return False


async def reader(session, port, server):
    """A screen that reads: everything it is sent lands in .got."""
    before = len(server.websockets)
    ws = await session.ws_connect(f"http://127.0.0.1:{port}/ws")
    got: list[dict] = []

    async def read():
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                got.append(json.loads(msg.data))
    task = asyncio.create_task(read())
    assert await until(lambda: len(server.websockets) == before + 1)
    ws.got, ws.task = got, task
    return ws


async def stalled(port, server):
    """A phone that joins and then never reads: a raw socket with a small buffer."""
    before = len(server.websockets)
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    sock.connect(("127.0.0.1", port))
    sock.sendall(b"GET /ws HTTP/1.1\r\nHost: prompter\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n")
    assert await until(lambda: len(server.websockets) == before + 1)
    return sock


class TestAScreenThatStopsReading:
    async def test_it_holds_up_nobody_and_is_dropped(self, live, monkeypatch):
        """Before, the send to it waited for ever and every other screen got nothing more."""
        server, port, session = live
        monkeypatch.setattr(Screen, "SEND_TIMEOUT", 0.4)
        good = await reader(session, port, server)
        sock = await stalled(port, server)
        try:
            for n in range(150):                         # 9 MB: far more than its buffers hold
                await asyncio.wait_for(server.broadcast({"type": "takes", "n": n, "pad": BIG}), 1.0)
            assert await until(lambda: len([m for m in good.got if m["type"] == "takes"]) == 150, 10.0)
            assert [m["n"] for m in good.got if m["type"] == "takes"] == list(range(150))   # all of them, in order
            assert await until(lambda: len(server.websockets) == 1)                          # the stalled one is gone
        finally:
            sock.close()
            await good.close()

    async def test_a_screen_may_join_while_a_send_is_waiting(self, live, monkeypatch):
        """Before, the set of screens changing under a waiting send raised out of broadcast."""
        server, port, session = live
        monkeypatch.setattr(Screen, "SEND_TIMEOUT", 5.0)
        sock = await stalled(port, server)
        try:
            for n in range(100):
                await asyncio.wait_for(server.broadcast({"type": "takes", "n": n, "pad": BIG}), 1.0)
            late = await reader(session, port, server)
            await asyncio.wait_for(server.broadcast({"type": "takes", "n": "after"}), 1.0)
            assert await until(lambda: any(m.get("n") == "after" for m in late.got))
            await late.close()
        finally:
            sock.close()

    async def test_a_screen_that_never_answers_the_ping_is_dropped(self, live, monkeypatch):
        """A locked phone goes quiet without closing: the heartbeat finds it."""
        server, port, session = live
        monkeypatch.setattr(Screen, "HEARTBEAT", 0.4)
        sock = await stalled(port, server)
        try:
            assert await until(lambda: not server.websockets, 3.0)
        finally:
            sock.close()

    def test_the_heartbeat_is_one_a_locked_phone_is_dropped_by_in_about_20_s(self):
        assert 5.0 <= Screen.HEARTBEAT <= 15.0


class TestTheLineToOneScreen:
    async def test_a_waiting_position_is_replaced_by_the_newest(self):
        """A screen that is behind needs only where the reader is now. Takes are never dropped."""
        screen = Screen()
        await screen.send_json({"type": "position", "wordIndex": 1})
        await screen.send_json({"type": "takes", "n": 1})
        await screen.send_json({"type": "position", "wordIndex": 2})
        await screen.send_json({"type": "takes", "n": 2})
        await screen.send_json({"type": "position", "wordIndex": 3})
        assert list(screen._line) == [{"type": "position", "wordIndex": 3}, {"type": "takes", "n": 1},
                                         {"type": "takes", "n": 2}]

    async def test_too_far_behind_and_it_is_dropped(self, monkeypatch):
        monkeypatch.setattr(Screen, "MAX_WAITING", 3)
        screen = Screen()
        for n in range(3):
            await screen.send_json({"type": "takes", "n": n})
        with pytest.raises(ConnectionResetError):
            await screen.send_json({"type": "takes", "n": 3})
        assert "behind" in screen.dropped
        with pytest.raises(ConnectionResetError):          # and broadcast forgets it
            await screen.send_json({"type": "takes", "n": 4})

    async def test_what_is_sent_arrives_in_the_order_it_was_sent(self, live):
        """Replies to one screen and messages to all of them share the one line."""
        server, port, session = live
        screen = await reader(session, port, server)
        (ws,) = server.websockets
        for n in range(20):
            await (ws.send_json if n % 2 else server.broadcast)({"type": "takes", "n": n})
        assert await until(lambda: len([m for m in screen.got if m["type"] == "takes"]) == 20)
        assert [m["type"] for m in screen.got[:2]] == ["recorder_state", "init"]
        assert [m["n"] for m in screen.got if m["type"] == "takes"] == list(range(20))
        await screen.close()

    async def test_a_message_that_cannot_be_written_is_skipped(self, live, capsys):
        server, port, session = live
        screen = await reader(session, port, server)
        await server.broadcast({"type": "takes", "bad": object()})
        await server.broadcast({"type": "takes", "n": "fine"})
        assert await until(lambda: any(m.get("n") == "fine" for m in screen.got))
        assert len(server.websockets) == 1 and "could not be sent" in capsys.readouterr().out
        await screen.close()


class TestWhatAScreenSends:
    async def test_a_bad_message_is_skipped_and_the_screen_stays(self, live, capsys):
        """Before, text that was not JSON closed the socket."""
        server, port, session = live
        screen = await reader(session, port, server)
        await screen.send_str("this is not json")
        await screen.send_str("[1, 2, 3]")
        await screen.send_json({"type": "pause", "paused": True})
        assert await until(lambda: any(m["type"] == "paused" for m in screen.got))
        assert len(server.websockets) == 1 and not screen.closed
        assert "Not a message" in capsys.readouterr().out
        await screen.close()

    async def test_a_handler_that_raises_is_logged_and_the_screen_stays(self, live, monkeypatch, capsys):
        server, port, session = live

        async def boom(ws, data):
            raise RuntimeError("the reset fell over")
        monkeypatch.setattr(server, "_on_reset_message", boom)
        screen = await reader(session, port, server)
        await screen.send_json({"type": "reset"})
        await screen.send_json({"type": "pause", "paused": True})
        assert await until(lambda: any(m["type"] == "paused" for m in screen.got))
        assert len(server.websockets) == 1 and not screen.closed
        out = capsys.readouterr()
        assert "'reset' failed: RuntimeError: the reset fell over" in out.out and "Traceback" in out.err
        await screen.close()
