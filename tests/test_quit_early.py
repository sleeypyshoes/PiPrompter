"""
Being told to quit while the prompter is still starting: its pages answer before it is ready, so it can be.
"""

import asyncio
import socket

import autocue.main as main_mod
from autocue.main import AutocueApp
from autocue.server import WebServer


class TestQuitWhileStarting:
    async def test_it_quits_when_told_to_before_it_is_ready(self, tmp_path, monkeypatch):
        """A signal that comes once the pages answer, and before the main loop runs, still ends it."""
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
        app = AutocueApp(transcription_config={"provider": "vosk", "model_id": "vosk-en-gb-small", "model_path": None},
                         host="127.0.0.1", port=port, takes_dir=str(tmp_path / "takes"))
        start = WebServer.start

        async def told_to_quit(server):
            await start(server)
            app.running = False             # what the signal's handler does
        monkeypatch.setattr(main_mod.WebServer, "start", told_to_quit)
        running = asyncio.create_task(app.start())
        await asyncio.wait({running}, timeout=5)
        ended = running.done()
        await app.stop()
        await running
        assert ended
