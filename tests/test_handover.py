"""A finished session fetched from the prompter over the network, into a folder ready to edit in."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from aiohttp import web

from autocue import handover
from autocue.conform import launcher, pull

STAMP = "2026-12-04_19-49-12"
XML = ('<?xml version="1.0"?><!DOCTYPE xmeml><xmeml version="4"><sequence><file id="f1"><pathurl>'
       'file://localhost/media/autocue/USB_Disk/Autocue/footage_2026-12-04_19-49-12/C0003.MP4</pathurl></file>'
       '<file id="f2"><pathurl>file://localhost/media/autocue/sessions/x/Audio/run_01%20a%20%26%20b.wav</pathurl></file>'
       '<file id="f3"><pathurl>file://localhost/media/elsewhere/gone.wav</pathurl></file></sequence></xmeml>')


def on_the_prompter(media: Path) -> tuple[Path, Path]:
    """A session folder as the Pi makes it from a template, and its footage beside it."""
    session = media / "sessions" / "2026-12-04 1949 Show"
    for inside, body in (("XML/Show - Premiere.xml", XML.encode()), ("Premiere/Show.prproj", b"blank project"),
                         ("Audio/run_01 a & b.wav", bytes(40_000)), ("MIsc/Report.txt", b"report"),
                         ("shoot.json.lock", b""), ("MIsc/Session/run_01.wav", bytes(90_000)), ("MIsc/Session/clean_run_01.wav", b"x"),
                         ("MIsc/Session/enhanced_run_01.wav", b"x"), ("MIsc/Session/lines.jsonl", b"{}"),
                         ("Open in Premiere (Windows).bat", b"@echo off")):
        (session / inside).parent.mkdir(parents=True, exist_ok=True)
        (session / inside).write_bytes(body)
    (session / "VIdeo").mkdir()
    footage = media / f"footage_{STAMP}"
    (footage / "Proxy").mkdir(parents=True)
    (footage / "C0003.MP4").write_bytes(bytes(range(256)) * 12_000)         # 3 MB, not all one byte
    (footage / "C0003M01.XML").write_bytes(b"<NonRealTimeMeta/>")
    (footage / "Proxy" / "C0003S03.MP4").write_bytes(bytes(70_000))
    (footage / "half.MP4.part").write_bytes(bytes(10))
    return session, footage


class TestWhatASessionIsMadeOf:
    def test_the_edit_first_then_proxies_then_clips_laid_out_as_the_template_has_it(self, tmp_path):
        session, footage = on_the_prompter(tmp_path)
        listed = [inside for inside, _ in handover.files(session, footage)]
        assert listed.index("XML/Show - Premiere.xml") < listed.index("VIdeo/Proxy/C0003S03.MP4") < listed.index("VIdeo/C0003.MP4")
        assert "VIdeo/C0003M01.XML" in listed and "Premiere/Show.prproj" in listed
        # The prompter's working sound stays behind, and nothing half-arrived is offered
        assert not any("Session/" in inside and inside.endswith(".wav") for inside in listed) and "MIsc/Session/lines.jsonl" in listed
        assert not any(inside.endswith(".part") for inside in listed)

    def test_with_two_cameras_each_has_its_own_folder_and_its_proxies_with_it(self, tmp_path):
        session, footage = on_the_prompter(tmp_path)
        note = b'<Device manufacturer="Sony" modelName="%s" serialNo="1"/>'
        (footage / "C0003.MP4").write_bytes(bytes(9000) + note % b"ILCE-7M4")
        (footage / "C0051.MP4").write_bytes(bytes(500) + note % b"ILCE-7M3")
        listed = dict(handover.files(session, footage))
        assert listed["VIdeo/Camera A (ILCE-7M4)/C0003.MP4"] == footage / "C0003.MP4"
        assert listed["VIdeo/Camera A (ILCE-7M4)/C0003M01.XML"] == footage / "C0003M01.XML"
        assert listed["VIdeo/Camera A (ILCE-7M4)/Proxy/C0003S03.MP4"] == footage / "Proxy" / "C0003S03.MP4"
        assert listed["VIdeo/Camera B (ILCE-7M3)/C0051.MP4"] == footage / "C0051.MP4"
        assert not any(inside.startswith("VIdeo/C0") or inside.endswith(".part") for inside in listed)

    def test_only_a_listed_file_is_ever_found(self, tmp_path):
        session, footage = on_the_prompter(tmp_path)
        (tmp_path / "secret.txt").write_text("no")
        assert handover.find(session, footage, "VIdeo/C0003.MP4") == footage / "C0003.MP4"
        for wanted in ("../secret.txt", "VIdeo/../../secret.txt", "MIsc/Session/run_01.wav", "/etc/passwd", ""):
            assert handover.find(session, footage, wanted) is None


class TestPointingTheTimelines:
    def test_each_file_is_named_where_it_now_lies_and_what_is_not_here_is_said(self, tmp_path):
        from urllib.parse import unquote
        from xml.sax.saxutils import unescape
        import re
        root = tmp_path / "down loads" / "Show"
        for inside, body in (("XML/Show.xml", XML.encode()), ("VIdeo/C0003.MP4", b"v"), ("Audio/run_01 a & b.wav", b"a"),
                             ("MIsc/Session/C0003.MP4", b"a working copy")):
            (root / inside).parent.mkdir(parents=True, exist_ok=True)
            (root / inside).write_bytes(body)
        assert launcher.point(root) == (1, {"gone.wav"}, {})
        urls = re.findall(r"<pathurl>([^<]*)</pathurl>", (root / "XML" / "Show.xml").read_text(encoding="utf-8"))
        # After the host comes a drive letter on Windows and the root on anything else
        tails = [unquote(unescape(u)[len("file://localhost/"):]) for u in urls[:2]]
        there = [Path(t if re.match(r"[A-Za-z]:", t) else "/" + t) for t in tails]
        assert there == [(root / "VIdeo" / "C0003.MP4").resolve(), (root / "Audio" / "run_01 a & b.wav").resolve()]
        assert urls[2].endswith("gone.wav")
        assert launcher.point(root) == (0, {"gone.wav"}, {})       # done again, nothing to change


@pytest.fixture
async def prompter(tmp_path, monkeypatch):
    """The real server's two routes, on a real port, over a session on disk."""
    import autocue.server as srv
    monkeypatch.setattr(srv, "load_config", lambda: {})
    monkeypatch.setattr(srv, "save_config", lambda config: True)
    media = tmp_path / "pi"
    session, footage = on_the_prompter(media)
    server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(media))

    def stage(state):
        return {"state": state, "asked": False, "progress": None, "message": ""}
    server.pipeline.jobs[STAMP] = {"stamp": STAMP, "name": "Show", "link": "", "facts": {"session": str(session)},
                                   "stages": {"ingest": stage("done"), "conform": stage("done"), "deliver": stage("waiting")}}
    server.pipeline.jobs["2026-12-05_10-00-00"] = {
        "stamp": "2026-12-05_10-00-00", "name": "Not made yet", "link": "", "facts": {},
        "stages": {"ingest": stage("done"), "conform": stage("waiting"), "deliver": stage("waiting")}}
    app = web.Application()
    app.router.add_get("/handover", server._handle_handover)
    app.router.add_get("/handover/file", server._handle_handover_file)
    app.router.add_get("/handover/settings", server._handle_handover_settings)
    app.router.add_post("/handover/settings", server._handle_handover_save)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", server, session, footage
    await runner.cleanup()


def off_thread(work, *args):
    return asyncio.get_event_loop().run_in_executor(None, work, *args)


class TestFetchedOverTheNetwork:
    async def test_the_whole_session_arrives_ready_to_edit(self, prompter, tmp_path):
        pi, server, session, footage = prompter
        found = await off_thread(pull.sessions, pi)
        assert [s["stamp"] for s in found] == [STAMP]           # one whose edit is not made is not offered
        said: list[str] = []
        root = await off_thread(lambda: pull.pull(pi, tmp_path / "Videos", say=said.append))
        assert root == tmp_path / "Videos" / "2026-12-04 1949 Show"
        assert (root / "VIdeo" / "C0003.MP4").read_bytes() == (footage / "C0003.MP4").read_bytes()
        assert (root / "VIdeo" / "Proxy" / "C0003S03.MP4").stat().st_size == 70_000
        assert (root / "Premiere" / "Show.prproj").read_bytes() == b"blank project"
        assert not (root / "MIsc" / "Session" / "run_01.wav").exists() and not list(root.rglob("*.part"))
        # The timeline names the clip and the sound on this computer; what the prompter never had is said
        text = (root / "XML" / "Show - Premiere.xml").read_text(encoding="utf-8")
        assert "footage_2026-12-04_19-49-12" not in text and "/VIdeo/C0003.MP4" in text
        assert any("gone.wav" in line for line in said) and any(line.startswith("Fetched") for line in said)
        # It is known to be here, though the timeline's size changed when it was pointed at this computer's files
        assert pull.settled(found[0], tmp_path / "Videos") is True

    async def test_an_edit_made_again_on_the_prompter_is_fetched_again_but_not_its_clips(self, prompter, tmp_path):
        pi, server, session, footage = prompter
        edits = tmp_path / "Videos"
        root = await off_thread(lambda: pull.pull(pi, edits, say=lambda line: None))
        (session / "XML" / "Show - Premiere.xml").write_text(XML.replace("gone.wav", "still-gone.wav"), encoding="utf-8")
        found = await off_thread(pull.sessions, pi)
        assert pull.settled(found[0], edits) is False
        said: list[str] = []
        await off_thread(lambda: pull.pull(pi, edits, say=said.append))
        assert "still-gone.wav" in (root / "XML" / "Show - Premiere.xml").read_text(encoding="utf-8")
        assert not any("C0003.MP4:" in line for line in said) and pull.settled(found[0], edits) is True

    async def test_fetched_again_nothing_is_copied_and_an_edit_in_the_project_is_kept(self, prompter, tmp_path):
        pi, server, session, footage = prompter
        edits = tmp_path / "Videos"
        root = await off_thread(lambda: pull.pull(pi, edits, say=lambda line: None))
        (root / "Premiere" / "Show.prproj").write_bytes(b"hours of editing, a different size")
        clip = root / "VIdeo" / "C0003.MP4"
        stamp = clip.stat().st_mtime_ns
        said: list[str] = []
        await off_thread(lambda: pull.pull(pi, edits, say=said.append))
        assert (root / "Premiere" / "Show.prproj").read_bytes() == b"hours of editing, a different size"
        assert clip.stat().st_mtime_ns == stamp
        assert not any("C0003.MP4:" in line for line in said)

    async def test_the_prompter_knows_when_a_computer_has_the_whole_of_it(self, prompter, tmp_path, monkeypatch):
        """One file is part of it; every file is the recording backed up, and that is kept with the recording."""
        import urllib.parse
        import urllib.request
        pi, server, session, footage = prompter
        monkeypatch.setattr(server.line_check, "recordings", lambda every=False: [{"stamp": STAMP, "name": "Show"}])
        assert (server._recordings()[0]["computer"], server._recordings()[0]["fetching"]) == ("", "")
        await off_thread(pull.sessions, pi)
        query = urllib.parse.urlencode({"stamp": STAMP, "path": "VIdeo/C0003.MP4", "name": "LAPTOP"})
        await off_thread(lambda: urllib.request.urlopen(f"{pi}/handover/file?{query}").read())
        assert (server._recordings()[0]["computer"], server._recordings()[0]["fetching"]) == ("", "LAPTOP")
        await off_thread(lambda: pull.pull(pi, tmp_path / "Videos", say=lambda line: None))
        assert (server._recordings()[0]["computer"], server._recordings()[0]["fetching"]) == (pull.NAME, "")
        had = server.pipeline.jobs[STAMP]["facts"]["computers"][pull.NAME]
        assert had["files"] == had["of"] > 1 and had["bytes"] > 0
        # It is in the queue's own file, so it is still known after a restart
        kept = json.loads(server.pipeline.file.read_text(encoding="utf-8"))
        assert kept["jobs"][STAMP]["facts"]["computers"][pull.NAME]["files"] == had["of"]

    async def test_a_fetch_that_was_cut_off_carries_on_from_where_it_stopped(self, prompter, tmp_path):
        pi, server, session, footage = prompter
        root = tmp_path / "Videos" / "2026-12-04 1949 Show"
        whole = (footage / "C0003.MP4").read_bytes()
        (root / "VIdeo").mkdir(parents=True)
        (root / "VIdeo" / "C0003.MP4.part").write_bytes(whole[:1_000_000])
        moved: list[int] = []
        query = f"stamp={STAMP}&path=VIdeo/C0003.MP4"
        await off_thread(lambda: pull.fetch_file(f"{pi}/handover/file?{query}", root / "VIdeo" / "C0003.MP4", len(whole), moved.append))
        assert sum(moved) == len(whole) - 1_000_000             # only the rest came over
        assert (root / "VIdeo" / "C0003.MP4").read_bytes() == whole

    async def test_a_file_that_is_not_listed_is_refused(self, prompter):
        import urllib.error
        import urllib.request
        pi, *_ = prompter
        for query in (f"stamp={STAMP}&path=../../secret", f"stamp={STAMP}&path=MIsc/Session/run_01.wav",
                      "stamp=2026-12-05_10-00-00&path=XML/Show.xml", "stamp=nope&path=x"):
            with pytest.raises(urllib.error.HTTPError) as refused:
                await off_thread(urllib.request.urlopen, f"{pi}/handover/file?{query}")
            assert refused.value.code == 404

    async def test_nothing_finished_is_said_plainly(self, prompter, tmp_path):
        pi, server, *_ = prompter
        server.pipeline.jobs[STAMP]["stages"]["conform"]["state"] = "running"
        with pytest.raises(pull.NothingReady, match="No finished edit"):
            await off_thread(lambda: pull.pull(pi, tmp_path / "Videos", say=lambda line: None))


class TestWhoItIsSentTo:
    """Sending to a computer is switched on and off on the prompter, which can name the one computer it goes to."""

    class Asked:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    async def test_switched_off_nothing_is_offered_and_the_computer_is_told_why(self, prompter, tmp_path):
        pi, server, session, footage = prompter
        state = json.loads((await server._handle_handover_save(self.Asked({"on": False}))).body)
        assert state["on"] is False
        said = await off_thread(pull.asked, pi)
        assert said["sessions"] == [] and "not sending to computers" in said["why"]
        with pytest.raises(pull.NothingReady, match="not sending to computers"):
            await off_thread(lambda: pull.pull(pi, tmp_path / "Videos", say=lambda line: None))
        import urllib.error
        import urllib.request
        with pytest.raises(urllib.error.HTTPError):
            await off_thread(urllib.request.urlopen, f"{pi}/handover/file?stamp={STAMP}&path=VIdeo/C0003.MP4")
        await server._handle_handover_save(self.Asked({"on": True}))
        assert len(await off_thread(pull.sessions, pi)) == 1

    async def test_only_the_computer_named_is_given_it(self, prompter, monkeypatch):
        pi, server, *_ = prompter
        monkeypatch.setattr(pull, "NAME", "EDIT-PC")
        assert len(await off_thread(pull.sessions, pi)) == 1
        await server._handle_handover_save(self.Asked({"to": "LAPTOP"}))
        said = await off_thread(pull.asked, pi)
        assert said["sessions"] == [] and "sends to LAPTOP" in said["why"]
        monkeypatch.setattr(pull, "NAME", "LAPTOP")
        assert len(await off_thread(pull.sessions, pi)) == 1
        # Both have asked, so both can be chosen in the remote
        state = json.loads((await server._handle_handover_settings(None)).body)
        assert sorted(c["name"] for c in state["computers"]) == ["EDIT-PC", "LAPTOP"] and state["to"] == "LAPTOP"

    async def test_what_goes_can_be_cut_down_and_what_was_fetched_is_shown(self, prompter, tmp_path, monkeypatch):
        pi, server, session, footage = prompter
        monkeypatch.setattr(pull, "NAME", "EDIT-PC")
        await server._handle_handover_save(self.Asked({"clips": False}))
        root = await off_thread(lambda: pull.pull(pi, tmp_path / "Videos", say=lambda line: None))
        assert (root / "VIdeo" / "Proxy" / "C0003S03.MP4").is_file() and not (root / "VIdeo" / "C0003.MP4").exists()
        state = json.loads((await server._handle_handover_settings(None)).body)
        fetched = state["computers"][0]["fetched"]
        assert state["computers"][0]["name"] == "EDIT-PC" and fetched[0]["name"] == "Show" and fetched[0]["bytes"] > 100_000

    def test_the_remote_has_the_section(self):
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        for needle in ('<div class="section-title">Send to computer</div>', 'id="ho-on"', 'id="ho-to"', "fetch('/handover/settings'",
                       "'Send to computer': { sw: 'ho-on'", ".row[hidden] { display: none; }"):
            assert needle in page, needle


class TestFindingThePrompter:
    """The computer finds the prompter by itself: a name that does not resolve on this PC is no longer the end of it."""

    def test_what_is_typed_becomes_a_whole_address(self):
        assert pull.address("") == ""
        assert pull.address(" 192.168.1.20 ") == "http://192.168.1.20:8000"
        assert pull.address("autocue.local:8000/") == "http://autocue.local:8000"
        assert pull.address("http://10.43.0.1:9000") == "http://10.43.0.1:9000"

    async def test_an_address_that_answers_is_used_and_one_that_does_not_is_passed_over(self, prompter, monkeypatch):
        pi, *_ = prompter
        monkeypatch.setattr(pull, "USUAL", ())
        assert await off_thread(pull.answers, pi) is True
        assert await off_thread(pull.answers, "http://127.0.0.1:9") is False
        assert await off_thread(lambda: pull.find(["", "http://127.0.0.1:9", pi], look=False)) == pi
        assert await off_thread(lambda: pull.find(["http://127.0.0.1:9"], look=False)) is None

    async def test_with_no_address_known_it_is_found_by_looking_round_the_network(self, prompter, monkeypatch):
        pi, *_ = prompter
        port = int(pi.rsplit(":", 1)[1])
        monkeypatch.setattr(pull, "USUAL", ())
        monkeypatch.setattr(pull, "PORT", port)
        monkeypatch.setattr(pull, "own_addresses", lambda: ["127.0.0.77"])
        assert await off_thread(pull.find) == f"http://127.0.0.1:{port}"

    async def test_the_window_is_told_how_far_a_fetch_has_got(self, prompter, tmp_path):
        pi, *_ = prompter
        steps = []
        await off_thread(lambda: pull.pull(pi, tmp_path / "Videos", say=lambda line: None,
                                           progress=lambda done, total, rate: steps.append((done, total))))
        assert steps and steps[-1][0] == steps[-1][1] > 100_000 and all(a[0] <= b[0] for a, b in zip(steps, steps[1:]))

    async def test_the_window_says_what_is_ready(self, prompter, tmp_path):
        from autocue.conform import app
        pi, *_ = prompter
        name, line, ready = await off_thread(app.newest, pi, tmp_path / "Videos")
        assert (name, ready) == ("Show", True) and "ready to fetch" in line
        await off_thread(lambda: pull.pull(pi, tmp_path / "Videos", say=lambda line: None))
        assert "already on this PC" in (await off_thread(app.newest, pi, tmp_path / "Videos"))[1]
        assert (await off_thread(app.newest, "http://127.0.0.1:9", tmp_path))[2] is False


class TestWhichTimelineToImport:
    """AnySync names its timeline "<shoot> synced.xml" in a shoot folder the two share: taken when there is none of ours."""

    def test_ours_first_then_anysyncs_and_never_our_synced_part(self, tmp_path):
        from autocue.conform.launcher import to_import
        xml = tmp_path / "XML"
        xml.mkdir()
        (xml / "Intro - Synced.xml").write_text("<xmeml/>", encoding="utf-8")
        assert to_import(tmp_path) is None
        (xml / "Intro synced.xml").write_text("<xmeml/>", encoding="utf-8")
        assert to_import(tmp_path).name == "Intro synced.xml"
        (xml / "Intro - Premiere.xml").write_text("<xmeml/>", encoding="utf-8")
        assert to_import(tmp_path).name == "Intro - Premiere.xml"

    @pytest.mark.skipif(not sys.platform.startswith("win"), reason="the launcher is for Windows")
    @pytest.mark.parametrize("there, told", [(["Intro synced.xml", "Intro - Synced.xml"], "  Intro synced.xml"),
                                             (["Intro synced.xml", "Intro - Premiere.xml"], "  Intro - Premiere.xml"),
                                             (["Intro - Synced.xml"], None)])
    def test_the_launcher_run_for_real_says_the_same(self, tmp_path, monkeypatch, there, told):
        import subprocess

        from autocue.conform.launcher import PREMIERE_BAT
        (tmp_path / "XML").mkdir()
        for name in there:
            (tmp_path / "XML" / name).write_text("<xmeml/>", encoding="utf-8")
        # With nothing opened on the desktop of whoever runs the tests
        (tmp_path / "run.ps1").write_text("function Start-Process { }\n" + PREMIERE_BAT.split("#POWERSHELL#")[-1], encoding="utf-8")
        monkeypatch.setenv("AUTOCUE_SELF", str(tmp_path / "Open in Premiere (Windows).bat"))
        done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "run.ps1")],
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        assert (told in done.stdout.splitlines()) if told else "File, Import" not in done.stdout


class TestTheLauncherOpensAPartsCut:
    """A recording filmed for a part has its Premiere project in the project's Premiere folder (AnySync writes it
    there and says its name in Misc/AnySync/cut.json): the launcher in the recording opens that one."""

    @staticmethod
    def run(folder, monkeypatch):
        """What the launcher says in that folder, and the project it would have opened."""
        import shutil
        import subprocess

        from autocue.conform.launcher import PREMIERE_BAT
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            pytest.skip("no PowerShell here")
        # With nothing opened on the desktop of whoever runs the tests
        stand_in = "function Start-Process { param($FilePath, $ArgumentList) if ($FilePath -like '*.prproj') { Write-Host ('OPENED ' + $FilePath) } }\n"
        script = folder.parent / "run.ps1"
        script.write_text(stand_in + PREMIERE_BAT.split("#POWERSHELL#")[-1], encoding="utf-8")
        monkeypatch.setenv("AUTOCUE_SELF", str(folder / "Open in Premiere (Windows).bat"))
        done = subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        return done.stdout

    @staticmethod
    def recording(tmp_path, name):
        """A recording in part 1 of a project, whose note says its cut is called `name`."""
        folder = tmp_path / "The Last Shot" / "1 Warm evening" / "2026-12-28 0311 Warm evening"
        (folder / "Misc" / "AnySync").mkdir(parents=True)
        (folder / "Misc" / "AnySync" / "cut.json").write_text(json.dumps({"format": "cut", "version": 1, "name": name}), encoding="utf-8")
        (tmp_path / "The Last Shot" / "Premiere").mkdir()
        for made in ("1 Warm evening", "1 Warm evening take 2", "The Last Shot"):
            (tmp_path / "The Last Shot" / "Premiere" / f"{made}.prproj").write_bytes(b"x")
        return folder

    @pytest.mark.parametrize("name", ["1 Warm evening", "1 Warm evening take 2"])
    def test_it_opens_the_cut_in_the_projects_premiere_folder(self, tmp_path, monkeypatch, name):
        """The part's cut, or its second recording's, is opened from the project's Premiere folder."""
        said = self.run(self.recording(tmp_path, name), monkeypatch)
        assert f"Opening the project: {name}.prproj" in said
        assert [line for line in said.splitlines() if line.startswith("OPENED ")] == [
            "OPENED " + str(tmp_path / "The Last Shot" / "Premiere" / f"{name}.prproj")]

    @pytest.mark.parametrize("name", ["The Last Shot", "1 Warm evening take x", "1 Warm evening take ", "..\\Premiere\\The Last Shot", ""])
    def test_a_name_that_is_not_the_parts_own_opens_nothing(self, tmp_path, monkeypatch, name):
        """A note naming another file, or carried in from elsewhere, is not gone by."""
        said = self.run(self.recording(tmp_path, name), monkeypatch)
        assert "No Premiere project in this folder" in said and "OPENED" not in said

    def test_a_project_inside_the_recording_comes_first(self, tmp_path, monkeypatch):
        """A recording with its own Premiere project, as all had before, opens that one."""
        folder = self.recording(tmp_path, "1 Warm evening")
        (folder / "Premiere").mkdir()
        (folder / "Premiere" / "Older.prproj").write_bytes(b"x")
        assert "Opening the project: Older.prproj" in self.run(folder, monkeypatch)

    def test_a_part_in_the_projects_recordings_folder(self, tmp_path, monkeypatch):
        """With the parts' folders tucked into Recordings, the cut is still the one in the project's Premiere folder."""
        import shutil
        folder = self.recording(tmp_path, "1 Warm evening")
        project = tmp_path / "The Last Shot"
        (project / "Recordings").mkdir()
        shutil.move(str(folder.parent), str(project / "Recordings" / "1 Warm evening"))
        said = self.run(project / "Recordings" / "1 Warm evening" / folder.name, monkeypatch)
        assert "OPENED " + str(project / "Premiere" / "1 Warm evening.prproj") in said.splitlines()

    def test_a_note_that_cannot_be_read_opens_nothing(self, tmp_path, monkeypatch):
        """A broken note is the same as none."""
        folder = self.recording(tmp_path, "1 Warm evening")
        (folder / "Misc" / "AnySync" / "cut.json").write_text("{not json", encoding="utf-8")
        assert "No Premiere project in this folder" in self.run(folder, monkeypatch)

    def test_the_launcher_says_where_it_looks(self):
        """Wherever the tests run, the launcher's text looks for the note and the project's Premiere folder."""
        from autocue.conform.launcher import PREMIERE_BAT
        assert "Misc\\AnySync\\cut.json" in PREMIERE_BAT and "'Premiere'" in PREMIERE_BAT
