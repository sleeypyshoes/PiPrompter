"""
The main loop must outlive its own faults: a speech model that will not
load, or anything raised on a pass of the loop, is logged and told to the
screens, and the server stays up.
"""

import asyncio

import pytest

import autocue.main as main_mod
import autocue.server as server_mod
from autocue.main import AutocueApp
from autocue.server import WebServer


@pytest.fixture
async def running(tmp_path, monkeypatch):
    """The real app and server (no port, no microphone), its loop running."""
    monkeypatch.setattr(server_mod, "load_config", lambda: {})
    monkeypatch.setattr(server_mod, "save_config", lambda config: True)
    monkeypatch.setattr(main_mod, "load_config", lambda: {})
    monkeypatch.setattr(main_mod, "sound_cards", lambda: None)
    monkeypatch.setattr(main_mod, "rescan_devices", lambda: None)

    async def no_audio(self, quiet=False, silent=False):
        return False
    monkeypatch.setattr(AutocueApp, "_start_audio", no_audio)
    app = AutocueApp(takes_dir=str(tmp_path / "takes"))
    app.server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"),
                           scripts_folder=str(tmp_path / "scripts"))
    sent: list[dict] = []

    async def capture(message):
        sent.append(message)
    app.server.broadcast = capture  # type: ignore[method-assign]
    app.sent = sent
    app.running = True
    app.task = asyncio.create_task(app._process_loop())
    await asyncio.sleep(0.05)
    yield app
    app.running = False
    app.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await app.task


def of_type(app, kind):
    return [m for m in app.sent if m.get("type") == kind]


class TestTheSpeechModelWillNotLoad:
    async def test_start_says_so_and_goes_back_to_ready(self, running, monkeypatch):
        """Pressing Start with the model missing used to end the process."""
        def missing(**kwargs):
            raise FileNotFoundError("no model in the models folder")
        monkeypatch.setattr(main_mod, "Transcriber", missing)
        await running.server._on_start_prompting_message(None, {})
        assert running.server.is_prompting
        await asyncio.sleep(0.3)
        assert not running.task.done()                                       # the server is still up
        assert not running.server.is_prompting and running.transcriber is None
        assert [m["status"] for m in of_type(running, "model_loading_status")] == ["loading", "error"]
        assert of_type(running, "prompting_state")[-1]["prompting"] is False
        assert "no model in the models folder" in of_type(running, "error")[-1]["message"]

    async def test_start_works_once_the_model_is_there(self, running, monkeypatch):
        """After the failure, the next Start loads the model as usual."""
        class Model:
            def reset(self):
                pass

        calls = []

        def sometimes(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise FileNotFoundError("not yet")
            return Model()
        monkeypatch.setattr(main_mod, "Transcriber", sometimes)
        monkeypatch.setattr(AutocueApp, "_apply_vocabulary", lambda self: None)
        await running.server._on_start_prompting_message(None, {})
        await asyncio.sleep(0.3)
        await running.server._on_start_prompting_message(None, {})
        await asyncio.sleep(0.3)
        assert running.server.is_prompting and isinstance(running.transcriber, Model)
        assert of_type(running, "model_loading_status")[-1]["status"] == "ready"

    async def test_the_screens_are_told_it_is_listening_only_once_the_model_is_loaded(self, running, monkeypatch):
        """The clock and ON AIR started at the press of Start, seconds before anything could be heard."""
        class Model:
            def reset(self):
                pass
        monkeypatch.setattr(main_mod, "Transcriber", lambda **kwargs: Model())
        monkeypatch.setattr(AutocueApp, "_apply_vocabulary", lambda self: None)
        await running.server._on_start_prompting_message(None, {})
        assert not running.server.is_listening and of_type(running, "listening") == []
        await asyncio.sleep(0.3)
        kinds = [m["type"] for m in running.sent]
        ready = max(i for i, m in enumerate(running.sent) if m.get("status") == "ready")
        assert kinds.index("prompting_state") < ready < kinds.index("listening")
        # No microphone here (none could be opened): said, so the screens can say so
        assert of_type(running, "listening") == [{"type": "listening", "microphone": False}]
        assert running.server.is_listening
        await running.server._on_stop_prompting_message(None, {})
        assert not running.server.is_listening

    async def test_a_model_that_will_not_load_is_never_called_listening(self, running, monkeypatch):
        def missing(**kwargs):
            raise FileNotFoundError("no model")
        monkeypatch.setattr(main_mod, "Transcriber", missing)
        await running.server._on_start_prompting_message(None, {})
        await asyncio.sleep(0.3)
        assert of_type(running, "listening") == [] and not running.server.is_listening


class TestAFaultInTheLoop:
    async def test_it_is_told_to_the_screens_and_the_loop_carries_on(self, running, monkeypatch, capsys):
        """One bad pass: logged with where it came from, said on the screens, and the next pass runs."""
        passes = []

        def tick(self):
            passes.append(1)
            if len(passes) == 1:
                raise RuntimeError("the recorder fell over")
        monkeypatch.setattr(AutocueApp, "_master_tick", tick)
        await asyncio.sleep(0.4)
        assert not running.task.done() and len(passes) > 3
        errors = of_type(running, "error")
        assert len(errors) == 1 and "the recorder fell over" in errors[0]["message"]
        out = capsys.readouterr()
        assert "[LOOP] RuntimeError: the recorder fell over" in out.out and "Traceback" in out.err

    async def test_the_same_fault_again_and_again_is_waited_out_not_shouted(self, running, monkeypatch):
        """A fault on every pass slows the loop down and is not sent to the screens each time."""
        passes = []

        def tick(self):
            passes.append(1)
            raise RuntimeError("still broken")
        monkeypatch.setattr(AutocueApp, "_master_tick", tick)
        await asyncio.sleep(1.0)
        assert not running.task.done()
        assert 2 <= len(passes) <= 8                    # backing off: 0.05, 0.1, 0.2, 0.4 s and so on
        assert len(of_type(running, "error")) == 1

    @pytest.mark.parametrize("name", ["_check_audio_hotplug", "_meter_tick"])
    async def test_every_tick_is_inside_the_guard(self, running, monkeypatch, name):
        """The microphone watch and the meter cannot end the loop either."""
        async def boom(self):
            raise RuntimeError(name)
        monkeypatch.setattr(AutocueApp, name, boom)
        await asyncio.sleep(0.15)
        assert not running.task.done()
        assert name in of_type(running, "error")[-1]["message"]

    async def test_the_line_check_cannot_end_it(self, running, monkeypatch):
        async def boom(words):
            raise RuntimeError("line check")
        monkeypatch.setattr(running.server.line_check, "tick", boom)
        await asyncio.sleep(0.15)
        assert not running.task.done() and "line check" in of_type(running, "error")[-1]["message"]

    async def test_being_cancelled_still_ends_it(self, running):
        """Shutting down is not a fault."""
        running.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running.task
        assert of_type(running, "error") == []
        running.task = asyncio.create_task(asyncio.sleep(10))      # something for the fixture to cancel


class TestTheScreensSayIt:
    def test_both_pages_show_an_error_message(self):
        from pathlib import Path
        static = Path(server_mod.__file__).parent / "static"
        assert "case 'error':\n                case 'recorder_warning':\n                    if (data.message) toast(data.message, data.type === 'error' ? 'error' : 'warning');" in (
            static / "index.html").read_text(encoding="utf-8")
        assert "case 'error':\n                if (data.message) flash(data.message, 'ng');" in (
            static / "remote.html").read_text(encoding="utf-8")


class TestTheLoopRests:
    """With nothing running it turns slowly (an idle Pi paid for a hundred turns a second); asked for anything, at once."""

    @staticmethod
    def turns(app, monkeypatch):
        count = [0]
        was = app._master_tick

        def tick():
            count[0] += 1
            was()
        monkeypatch.setattr(app, "_master_tick", tick)
        return count

    async def test_slowly_with_nothing_running_quickly_with_the_mic_open(self, running, monkeypatch):
        monkeypatch.setattr(main_mod, "IDLE_REST", 0.1)
        monkeypatch.setattr(main_mod, "BUSY_REST", 0.001)
        await asyncio.sleep(0.1)
        count = self.turns(running, monkeypatch)
        await asyncio.sleep(0.5)
        idle = count[0]
        assert 1 <= idle <= 8
        running.server.is_prompting = True
        running.server.loop_wake.set()
        count[0] = 0
        await asyncio.sleep(0.5)
        running.server.is_prompting = False
        assert count[0] > 2 * idle

    @pytest.mark.parametrize("ask", ["start", "stop", "freestyle", "meter", "reset", "jump"])
    async def test_whatever_is_asked_is_seen_at_once(self, running, monkeypatch, ask):
        """The longest rest is made five seconds here, so only being woken can explain a quick answer."""
        monkeypatch.setattr(main_mod, "IDLE_REST", 5.0)
        await asyncio.sleep(0.15)               # into a long rest
        server = running.server
        count = self.turns(running, monkeypatch)
        seen = asyncio.Event()

        async def begin(*a, **k):
            seen.set()
            server.is_prompting = False
            return False
        monkeypatch.setattr(running, "_initialize_audio_and_transcriber", begin)
        if ask == "start":
            await server._on_start_prompting_message(None, {})
            await asyncio.wait_for(seen.wait(), 1.0)
        elif ask == "freestyle":
            assert await server.free.start("multicam")          # as REC ALL in multicam does
            await asyncio.wait_for(seen.wait(), 1.0)
        elif ask == "stop":
            await server._on_stop_prompting_message(None, {})
        elif ask == "meter":
            server._keep_mic_open()
        elif ask == "reset":
            await server._on_reset_message(None, {})
        else:
            await server._on_jump_to_message(None, {"wordIndex": 0})
        await asyncio.sleep(0.2)
        assert count[0] >= 1 or seen.is_set()
