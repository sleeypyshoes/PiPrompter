"""
The remote's scripts and recordings menu: three tabs (chosen on 22 Dec 2026), one search,
names typed in place, a real Undo for a deleted script, and nothing deleted while it is in use.
"""

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from autocue import server as server_module
from autocue.drive_sync import DriveError, DriveSync
from autocue.pipeline import fresh
from autocue.server import WebServer, _safe_name, _Sending

PAGE = (Path(server_module.__file__).parent / "static" / "remote.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
STAMP = "2026-12-20_10-00-00"


class Socket:
    def __init__(self):
        self.sent = []

    async def send_json(self, message):
        self.sent.append(message)


@pytest.fixture
def server(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "show.md").write_text("# Show\n\nHello there.", encoding="utf-8")
    srv = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"), takes_dir=str(tmp_path / "takes"))
    srv.told = []

    async def capture(message):
        srv.told.append(message)

    srv.broadcast = capture  # type: ignore[method-assign]
    srv.saved_dir.mkdir(parents=True, exist_ok=True)
    (srv.saved_dir / "One.md").write_text("# One\n\nHello.", encoding="utf-8")
    out = srv.line_check.out_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / f"session_{STAMP}.json").write_text(json.dumps({
        "name": "One", "script": {"filename": "One.md", "source": "saved"}, "text": "# One\n\nHello.", "updated": 1, "lines": 1, "takes": 1}),
        encoding="utf-8")
    (out / f"lines_{STAMP}.jsonl").write_text("", encoding="utf-8")
    srv.pipeline.sync(srv.line_check.recordings())
    return srv


def recording(srv):
    return next((r for r in srv.line_check.recordings() if r["stamp"] == STAMP), None)


def warned(srv):
    return [m["message"] for m in srv.told if m["type"] == "recorder_warning"]


class TestRenaming:
    async def test_the_recordings_go_with_it(self, server):
        await server._on_rename_script_message(None, {"filename": "One.md", "name": "Two"})
        assert recording(server)["script"] == {"filename": "Two.md", "source": "saved"} and recording(server)["name"] == "Two"

    async def test_only_its_capitals(self, server):
        await server._on_rename_script_message(None, {"filename": "One.md", "name": "ONE"})
        assert [f.name for f in server.saved_dir.glob("*.md")] == ["ONE.md"]
        assert recording(server)["script"]["filename"] == "ONE.md"

    async def test_an_upload_keeps_to_the_folder_it_has_in_the_drive(self, server):
        job = server.pipeline.jobs[STAMP]
        job["stages"]["deliver"]["state"], job["link"] = "done", "https://drive.google.com/drive/folders/x"
        before = server.delivery.remote(job, Path("session"))
        for name in ("Two", "Three"):
            await server._on_rename_script_message(None, {"filename": recording(server)["script"]["filename"], "name": name})
            server.pipeline.sync(server.line_check.recordings())
        assert job["name"] == "Three" and job["link"] and server.delivery.remote(job, Path("session")) == before

    async def test_one_never_sent_goes_by_its_new_name(self, server):
        await server._on_rename_script_message(None, {"filename": "One.md", "name": "Two"})
        server.pipeline.sync(server.line_check.recordings())
        assert "sent_as" not in server.pipeline.jobs[STAMP]["facts"]


class TestDeletingAScript:
    async def test_undo_puts_it_back_with_its_recordings(self, server):
        await server._open_script("# One\n\nHello.", "One.md", "saved")
        await server._on_delete_script_message(None, {"filename": "One.md"})
        assert not (server.saved_dir / "One.md").exists() and server.loaded_script_filename is None
        await server._on_restore_script_message(None, {"filename": "One.md"})
        assert (server.saved_dir / "One.md").read_text(encoding="utf-8") == "# One\n\nHello."
        assert server.loaded_script_filename == "One.md" and recording(server)["script"]["filename"] == "One.md"

    async def test_its_name_taken_in_the_meantime(self, server):
        await server._on_delete_script_message(None, {"filename": "One.md"})
        (server.saved_dir / "One.md").write_text("another", encoding="utf-8")
        await server._on_restore_script_message(None, {"filename": "One.md"})
        assert (server.saved_dir / "One.md").read_text(encoding="utf-8") == "another"
        assert (server.saved_dir / "One 2.md").exists() and recording(server)["script"]["filename"] == "One 2.md"

    async def test_too_late(self, server, monkeypatch):
        await server._on_delete_script_message(None, {"filename": "One.md"})
        monkeypatch.setattr(server_module, "SCRIPT_UNDO_S", -1)
        await server._on_restore_script_message(None, {"filename": "One.md"})
        assert warned(server) and not (server.saved_dir / "One.md").exists()

    async def test_not_the_one_being_read(self, server):
        await server._open_script("# One\n\nHello.", "One.md", "saved")
        server.is_prompting = True
        await server._on_delete_script_message(None, {"filename": "One.md"})
        assert (server.saved_dir / "One.md").exists() and warned(server)

    def test_the_page_offers_undo_for_less_time_than_the_prompter_keeps_it(self):
        assert int(re.search(r"LIB_UNDO_MS = (\d+)", PAGE)[1]) == 10000 < server_module.SCRIPT_UNDO_S * 1000


class TestDeletingARecording:
    async def test_not_while_it_is_made_sent_or_copied(self, server, monkeypatch):
        deliver = server.pipeline.jobs[STAMP]["stages"]["deliver"]
        deliver.update(state="running")
        await server._on_delete_recording_message(None, {"stamp": STAMP})
        deliver.update(fresh())
        server.copying_out[STAMP] = 1
        await server._on_delete_recording_message(None, {"stamp": STAMP, "force": True})
        server.copying_out.clear()
        monkeypatch.setattr(type(server.line_check), "stamp", property(lambda self: STAMP))
        server.is_prompting = True
        await server._on_delete_recording_message(None, {"stamp": STAMP})
        assert recording(server) and len(warned(server)) == 3

    async def test_one_whose_copy_failed_can_be(self, server):
        server.pipeline.jobs[STAMP]["stages"]["ingest"].update(state="failed", asked=True)
        await server._on_delete_recording_message(None, {"stamp": STAMP})
        assert recording(server) is None and not warned(server)

    async def test_a_file_on_its_way_to_a_computer_counts_until_it_has_gone(self, tmp_path, monkeypatch):
        going, seen = {}, []

        async def sending(self, request):
            seen.append(going[STAMP])
            raise ConnectionResetError

        monkeypatch.setattr(server_module.web.FileResponse, "prepare", sending)
        with pytest.raises(ConnectionResetError):
            await _Sending(tmp_path / "x", STAMP, going).prepare(None)
        assert seen == [1] and going[STAMP] == 0


class TestCopying:
    async def test_a_copy_leaves_the_screen_alone(self, server):
        await server._open_script("# One\n\nHello.", "One.md", "saved")
        socket = Socket()
        await server._on_copy_script_message(socket, {"filename": "One.md", "source": "saved"})
        await server._on_copy_script_message(socket, {"filename": "show.md", "source": "extras"})
        assert [m["filename"] for m in socket.sent] == ["One copy.md", "show.md"] and server.loaded_script_filename == "One.md"
        assert (server.saved_dir / "show.md").read_text(encoding="utf-8") == "# Show\n\nHello there."


class Drive:
    def __init__(self):
        self.go, self.wrong = asyncio.Event(), ""

    async def list_files(self):
        await self.go.wait()
        if self.wrong:
            raise DriveError(self.wrong)
        return [{"id": "1", "name": "New one"}]

    async def get_file(self, file_id):
        return {"id": file_id, "text": "Hello"}


class TestGoogleDrive:
    async def test_asking_does_not_hold_the_menu_up(self, server, tmp_path):
        client, socket = Drive(), Socket()
        server.drive = DriveSync(client, tmp_path / "scripts", server.on_scripts_changed, on_state=server.on_drive_state)
        await asyncio.wait_for(server._on_refresh_scripts_message(socket, {}), 1)
        first = server.drive_task
        await asyncio.wait_for(server._on_refresh_scripts_message(socket, {}), 1)       # pressed again: the same check
        assert server.drive_task is first and socket.sent[0]["samples"]["drive"]["checking"]
        client.go.set()
        await first
        said = [m["drive"] for m in server.told if m["type"] == "drive_state"][-1]
        assert said == {"on": True, "checking": False, "problem": "", "ago": 0, "waiting": False} and (tmp_path / "scripts" / "New one.md").exists()

    @pytest.mark.parametrize("wrong, problem", [("cannot reach Google Drive: x", "offline"), ("HTTP 404 from Google Drive", "folder")])
    async def test_what_is_wrong_is_told_apart(self, server, tmp_path, wrong, problem):
        client = Drive()
        client.go.set()
        client.wrong = wrong
        server.drive = DriveSync(client, tmp_path / "scripts", server.on_scripts_changed, on_state=server.on_drive_state)
        assert not await server.drive.sync_once()
        assert server._get_sample_scripts()["drive"]["problem"] == problem
        assert [m for m in server.told if m["type"] == "drive_state"]

    def test_without_one(self, server):
        assert server._get_sample_scripts()["drive"]["on"] is False
        for words in ("Google Drive isn\\'t connected to this prompter.", "Is the prompter on the internet?", "Checking Google Drive…"):
            assert words in PAGE


class TestThePage:
    def test_two_tabs_one_search_one_new_and_one_import(self):
        menu = PAGE[PAGE.index('id="tab-scripts"'):PAGE.index('id="tab-settings"')]
        assert re.findall(r'role="tab" data-tab="(\w+)"', menu) == ["scripts", "recs"] and menu.count('id="lib-import"') == 1
        assert menu.count("<input") == 1 and re.findall(r'data-new="(\w+)"', menu) == ["script", "project"]       # folders of scripts became projects

    def test_nothing_the_old_menu_did_is_lost(self):
        for what in ("new_script", "project", "rename_folder", "delete_folder", "rename_script", "delete_script", "save_script_as",
                     "refresh_scripts", "load_sample", "new_recording", "open_recording", "delete_recording", "copy_script", "restore_script"):
            assert f"type: '{what}'" in PAGE, what
        assert "/scripts/download?source=" in PAGE and "dragstart" in PAGE and "data-copy-link" in PAGE

    def test_no_more_to_press_before_delete(self):
        assert "pop-more" not in PAGE and "<summary>More" not in PAGE

    def test_every_stage_has_its_words(self):
        from autocue.pipeline import STAGES
        for table in ("JOB_NAMES", "JOB_ASKS", "JOB_IDLE"):
            words = re.search(rf"const {table} = \{{(.+?)\}};", PAGE)[1]
            assert all(f"{stage}: '" in words for stage in STAGES), table

    @pytest.mark.skipif(NODE is None, reason="needs node")
    def test_a_name_is_checked_as_the_prompter_will_write_it(self):
        names = ["Lights: cheap", "  a/b\\c ", "...", "Four   cameras.", "x" * 80, 'say "hi"?', "Émile 2"]
        line = re.search(r"const libSafe = .+", PAGE)[0]
        out = subprocess.run([NODE, "-e", f"{line}\nconsole.log(JSON.stringify({json.dumps(names)}.map(libSafe)))"],
                             capture_output=True, text=True, encoding="utf-8", check=True).stdout
        assert json.loads(out) == [_safe_name(n) for n in names]
