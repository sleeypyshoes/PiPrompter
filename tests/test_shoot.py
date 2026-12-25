"""shoot.json, the index of a shoot folder (shoot.py), multicam's take logs in it (takelogs.py), and where things go."""

import json
import zipfile
from pathlib import Path

import pytest
from aiohttp import web

from autocue import shoot, storage, suite, takelogs
from autocue.conform import cameras, cli
from autocue.linecheck import LineCheck

from .test_conform import session  # noqa: F401 - forty seconds of a camera's sound with four takes in it

STAMP = "2026-12-04_01-00-00"
TAKE = "20261204-010000"
LOG = json.dumps({"id": TAKE, "started": {"ts": 1}, "ended": {"ts": 2}, "cameras": [], "events": [], "new": "kept as it is"}, indent=3).encode()


def put(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TestTheIndex:
    def test_it_says_what_the_contract_says(self, tmp_path):
        put(tmp_path / "Misc/Session/session_x.json", b"{}")
        put(tmp_path / f"Misc/Session/takes/{TAKE}.json", LOG)
        put(tmp_path / "Audio/run.wav")
        camera = {"id": "a1", "kind": "camera", "name": "Wide", "folder": "Footage/Wide"}
        assert shoot.index(tmp_path, "Intro", {"fps": 25.0, "masters": [{"started": 1798047194.215}], "text": "Secret"}, [], [camera], {"pc": -140}) == ""
        text = (tmp_path / "shoot.json").read_text(encoding="utf-8")
        said = json.loads(text)
        assert (said["format"], said["version"], said["name"], said["fps"], said["made_by"]["app"]) == ("shoot", 1, "Intro", 25, "piprompter")
        assert said["started"]["ts"] == 1798047194215 and "T" in said["started"]["at"] and len(said["id"]) == 36
        assert said["devices"] == [camera, {"id": "prompter-mic", "kind": "recorder", "name": "Prompter mic", "folder": "Audio"}]
        assert said["takes"] == [{"id": TAKE, "name": "Intro", "log": f"Misc/Session/takes/{TAKE}.json"}]
        assert said["sessions"] == ["Misc/Session/session_x.json"] and said["clocks"] == {"pc": -140} and "Secret" not in text

    def test_made_again_it_keeps_its_id_and_what_other_apps_put_in(self, tmp_path):
        wide = {"id": "a1", "kind": "camera", "name": "Wide", "folder": "Footage/Wide"}
        shoot.write(tmp_path, "Intro", 1.7e9, 25, [wide], [{"id": "t", "name": "Intro"}], ["a.json"], {"one": 1})
        was = json.loads((tmp_path / "shoot.json").read_text())
        was.update({"x-anysync": {"a": 1}, "name": "Renamed"})
        was["devices"][0]["colour"] = "red"
        was["devices"].append({"id": "lav", "kind": "recorder", "name": "Lav", "folder": "Audio/Lav"})
        (tmp_path / "shoot.json").write_text(json.dumps(was))
        shoot.write(tmp_path, "Intro", 1.8e9, 50, [{**wide, "id": "camera-a", "name": "Wider"}], [{"id": "t", "name": "Intro"}], ["a.json", "b.json"], {"two": 2})
        now = json.loads((tmp_path / "shoot.json").read_text())
        assert now["id"] == was["id"] and now["name"] == "Renamed" and now["started"] == was["started"] and now["x-anysync"] == {"a": 1}
        assert now["devices"] == [{**wide, "name": "Wider", "colour": "red"}, was["devices"][1]]
        assert len(now["takes"]) == 1 and now["sessions"] == ["a.json", "b.json"] and now["clocks"] == {"one": 1, "two": 2}

    def test_a_newer_versions_is_left_alone_and_said(self, tmp_path):
        text = json.dumps({"format": "shoot", "version": 2, "id": "x"})
        (tmp_path / "shoot.json").write_text(text)
        assert "Made by a newer version, please update" in shoot.write(tmp_path, "Intro", 1.7e9, 25, [], [], [])
        assert (tmp_path / "shoot.json").read_text() == text

    def test_a_damaged_one_is_kept_under_another_name(self, tmp_path):
        (tmp_path / "shoot.json").write_text("{half")
        assert "shoot (not read).json" in shoot.write(tmp_path, "Intro", 1.7e9, 25, [], [], [])
        assert (tmp_path / "shoot (not read).json").read_text() == "{half" and shoot.load(tmp_path)["name"] == "Intro"

    @pytest.mark.parametrize("said, ok", [("Footage/Wide", True), (".", True), ("../other", False), ("Footage/../../x", False), ("/etc", False),
                                          ("C:/x", False), ("C:x", False), ("a\\b", False), ("", False), (5, False)])
    def test_no_path_leads_out_of_the_folder(self, said, ok, tmp_path):
        assert (shoot.inside(tmp_path, said) is not None) is ok


class TestWhereThingsGo:
    def test_a_new_folder_has_the_shared_names_and_the_clips_timelines_too(self, tmp_path):
        where = cli.places(tmp_path)
        assert (where["xml"], where["session"], where["report"]) == (tmp_path / "XML", tmp_path / "Misc/Session", tmp_path / "Misc/Report.txt")
        for name in ("TIMELINES", "Other", "clips", "Sound"):
            (tmp_path / name).mkdir()
        where = cli.places(tmp_path)
        assert [where[k].relative_to(tmp_path).parts[0] for k in ("xml", "session", "footage", "audio")] == ["TIMELINES", "Other", "clips", "Sound"]

    def test_a_folder_from_before_keeps_its_own_layout(self, tmp_path):
        put(tmp_path / f"Session/session_{STAMP}.json")
        put(tmp_path / "Show - Premiere.xml")
        where = cli.places(tmp_path)
        assert (where["xml"], where["session"], where["subtitles"]) == (tmp_path, tmp_path / "Session", tmp_path / "Subtitles")

    def test_whose_a_folder_is_can_be_told_in_every_layout(self, tmp_path):
        for n, inside in enumerate(("", "Session/", "Misc/Session/")):
            put(tmp_path / str(n) / f"{inside}session_{STAMP}.json")
            assert storage.whose(tmp_path / str(n)) == {STAMP}


class TestTheEditsFolder:
    def test_an_edit_has_its_index_with_the_take_logs_and_goes_on_from_it(self, session, tmp_path_factory, monkeypatch):  # noqa: F811
        """The clips stay in the prompter's own footage folder; the index says where they will be."""
        folder, *_ = session
        media = tmp_path_factory.mktemp("media")
        footage = media / f"footage_{STAMP}"
        for name in ("C0001.MP4", "C0001M01.XML"):
            put(footage / "Wide" / name, (folder / name).read_bytes())
            (folder / name).unlink()
        cameras.note(footage, "Wide", {"id": "cam", "name": "Wide", "model": "", "multicam": "a1b2"})
        bundle = media / "autocue.zip"
        with zipfile.ZipFile(bundle, "w") as z:
            for path in folder.iterdir():
                z.write(path, path.name)
            z.writestr(f"takes/{TAKE}.json", LOG)
            z.writestr(f"edit_{STAMP}.json", json.dumps({"clocks": {"studio-pc": 12}}))
        for _ in range(2):
            root = cli.make(bundle, edits=media / "sessions", cameras=cli.by_camera(footage)[0], say=lambda line: None)
            said = json.loads((root / "shoot.json").read_text(encoding="utf-8"))
            assert (root / f"Misc/Session/takes/{TAKE}.json").read_bytes() == LOG           # multicam's own bytes
            assert said["devices"][0] == {"id": "a1b2", "kind": "camera", "name": "Wide", "folder": "Footage"}
            assert said["takes"][0]["id"] == TAKE and said["clocks"] == {"studio-pc": 12} and said["sessions"] == [f"Misc/Session/session_{STAMP}.json"]
            assert all(shoot.inside(root, d["folder"]) for d in said["devices"]) and len(said["devices"]) == 2
            assert "Line number" not in json.dumps(said)                                    # nothing of the script
        assert storage.edit_folder(media, STAMP) == root


class TestTheTakeLogs:
    @pytest.fixture
    async def multicam(self, monkeypatch):
        logs, asked = {TAKE: LOG}, []

        async def take(request):
            asked.append(request.match_info["id"])
            data = logs.get(request.match_info["id"])
            return web.Response(body=data, content_type="application/json") if data else web.Response(status=404)

        async def ping(_request):
            return web.json_response({"app": "multicam-viewer", "machine": "studio-pc", "ts": 1_000_000})
        app = web.Application()
        app.router.add_get("/api/takes/{id}.json", take)
        app.router.add_get("/api/ping", ping)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}", logs, asked
        await runner.cleanup()

    async def test_a_log_is_kept_byte_for_byte_and_fetched_once(self, multicam, tmp_path):
        url, _, asked = multicam
        assert await takelogs.keep(url, tmp_path, [TAKE]) == [TAKE] and await takelogs.keep(url, tmp_path, [TAKE]) == []
        assert (tmp_path / f"{TAKE}.json").read_bytes() == LOG and asked == [TAKE]
        assert takelogs.clocks(tmp_path, [TAKE]) == {}                      # the same computer: one clock

    async def test_how_far_apart_two_computers_clocks_are(self, multicam, tmp_path, monkeypatch):
        url, _, _ = multicam
        monkeypatch.setattr(takelogs, "urlparse", lambda _url: type("U", (), {"hostname": "10.0.0.9"}))
        await takelogs.keep(url, tmp_path, [TAKE], now=lambda: 1002.5)      # ours says 1002.5 s, its 1000 s
        assert takelogs.clocks(tmp_path, [TAKE]) == {"studio-pc": 2500}
        monkeypatch.setattr(suite, "machine", lambda: "studio-pc")
        (tmp_path / f"{TAKE}.json").unlink()
        (tmp_path / takelogs.CLOCKS).unlink()
        await takelogs.keep(url, tmp_path, [TAKE], now=lambda: 1002.5)
        assert takelogs.clocks(tmp_path, [TAKE]) == {}

    async def test_a_take_still_going_an_older_multicam_and_none_at_all_are_no_trouble(self, multicam, tmp_path):
        url, logs, _ = multicam
        logs["going"] = json.dumps({"id": "going", "ended": None}).encode()
        logs["other"], logs["page"] = LOG, b"<html>"
        assert await takelogs.keep(url, tmp_path, ["going", "other", "page", "gone", "../x"]) == [] and not list(tmp_path.iterdir())
        assert await takelogs.keep("http://127.0.0.1:9", tmp_path, [TAKE]) == []

    def test_the_takes_a_recordings_events_speak_of(self):
        events = [{"event": "take_started", "id": "a"}, {"event": "switch", "take": "a"}, {"event": "switch", "take": "b"}, {"event": "take_ended", "id": None},
                  {"event": "take_ended", "id": "../c"}, {"event": "clip", "id": "d"}, "x"]
        assert takelogs.ids(events) == ["a", "b"]

    def test_deleting_a_recording_deletes_its_logs_but_not_one_another_has_too(self, tmp_path):
        check = LineCheck(tmp_path, None)
        for stamp, takes in ((STAMP, ("one", "both")), ("2026-12-04_02-00-00", ("both",))):
            put(tmp_path / f"session_{stamp}.json", json.dumps({"version": 1, "name": "x", "events": [{"event": "take_ended", "id": t} for t in takes]}).encode())
            put(tmp_path / f"lines_{stamp}.jsonl", b"")
        for t in ("one", "both"):
            put(tmp_path / takelogs.FOLDER / f"{t}.json", LOG)
        assert check.delete_recording(STAMP)
        assert [p.stem for p in (tmp_path / takelogs.FOLDER).iterdir()] == ["both"]
