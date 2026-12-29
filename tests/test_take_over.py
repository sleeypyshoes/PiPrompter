"""
A shoot begun on one machine and carried on with on another: a recording whose edit isn't made (filmed on a tablet
out on location, say, where the cameras' cards never go in) is handed over as it is, with multicam's logs of which
camera rolled when, and the prompter that takes it over does the rest: the cards go in there.
"""

import asyncio
import json
import time
from pathlib import Path

import pytest
from aiohttp import web

from autocue import fetching, handover, projectfolder
from autocue.conform import pull

STAMP = "2026-12-27_11-30-00"
FOR = {"project": "s1", "part": "p2", "project_name": "Potato history", "part_name": "The famine"}
STUDIO = [{"id": "s1", "name": "Potato history", "parts": [{"id": "p1", "name": "Intro"}, {"id": "p2", "name": "The famine"}]}]
SESSION = f"session_{STAMP}.json"


def filmed(folder: Path, stamp: str = STAMP, film: dict | None = FOR, name: str = "The famine") -> None:
    """A recording as the prompter leaves it when the reading stops: its session, its lines, its sound and multicam's log of its take."""
    take = f"take-{stamp[-8:]}"
    about = {"name": name, "takes": 1, "lines": 1, "updated": 1, "script": {"filename": "famine.md", "source": "saved"},
             "events": [{"event": "take_started", "id": take, "t": 1.0}, {"event": "switch", "take": take, "camera": "wide", "t": 4.0},
                        {"event": "take_ended", "id": take, "t": 9.0}], **({"for": film} if film else {})}
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"session_{stamp}.json").write_text(json.dumps(about), encoding="utf-8")
    (folder / f"lines_{stamp}.jsonl").write_text(json.dumps({"line": 1, "text": "In 1845 the blight came."}) + "\n", encoding="utf-8")
    (folder / f"cutlist_{stamp}.csv").write_text("line,start,end\n1,1.0,9.0\n", encoding="utf-8")
    (folder / f"audio_{stamp}").mkdir(exist_ok=True)
    (folder / f"audio_{stamp}" / "run_01.wav").write_bytes(bytes(30_000))
    (folder / "multicam_takes").mkdir(exist_ok=True)
    (folder / "multicam_takes" / f"{take}.json").write_text(json.dumps({"id": take, "cameras": ["wide", "close"], "ended": 9.0}), encoding="utf-8")
    (folder / "multicam_takes" / "clocks.json").write_text(json.dumps({take: {"ipad": 120}}), encoding="utf-8")


def a_server(tmp_path: Path, name: str, monkeypatch):
    import autocue.server as srv
    monkeypatch.setattr(srv, "load_config", lambda: {})
    monkeypatch.setattr(srv, "save_config", lambda config: True)
    return srv.WebServer(takes_dir=str(tmp_path / name / "takes"), media_dir=str(tmp_path / name / "media"))


@pytest.fixture
async def tablet(tmp_path, monkeypatch):
    """The prompter on the machine the shoot was on, on a real port: one recording of The famine, its edit not made."""
    server = a_server(tmp_path, "tablet", monkeypatch)
    server.projects.from_studio(STUDIO)
    filmed(Path(server.line_check.out_dir))
    server.pipeline.sync(server._recordings_into())
    app = web.Application()
    app.router.add_get("/handover", server._handle_handover)
    app.router.add_get("/handover/file", server._handle_handover_file)
    app.router.add_post("/handover/taken", server._handle_handover_taken)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}", server
    await runner.cleanup()


@pytest.fixture
def laptop(tmp_path, monkeypatch):
    """The prompter that takes over, which Studio has told of the same project."""
    server = a_server(tmp_path, "laptop", monkeypatch)
    server.projects.from_studio(STUDIO)
    return server


def off_thread(work):
    return asyncio.get_event_loop().run_in_executor(None, work)


async def raw(pi: str) -> list[dict]:
    return (await off_thread(lambda: pull.asked(pi))).get("raw") or []


async def fetched(server, pi, project="s1", everything=False):
    """Press Fetch and wait for it to end."""
    server.fetching = fetching.Fetching(server)
    assert server.fetching.start(pi, project, everything, asyncio.get_running_loop()) is None
    until = time.monotonic() + 20
    while server.fetching.state()["going"] and time.monotonic() < until:
        await asyncio.sleep(0.05)
    return server.fetching.state()


class TestAnUnfinishedRecordingIsOffered:
    async def test_it_is_listed_with_its_files_and_its_session_file_last(self, tablet):
        """What it was filmed for, where its part comes in the order, and how far apart the clocks were, go with it."""
        pi, _ = tablet
        (only,) = await raw(pi)
        assert [f["path"] for f in only["files"]] == [f"lines_{STAMP}.jsonl", f"cutlist_{STAMP}.csv", f"audio_{STAMP}/run_01.wav",
                                                      "multicam_takes/take-11-30-00.json", SESSION]
        assert only["stamp"] == STAMP and only["name"] == "The famine" and only["for"] == FOR and only["number"] == 2
        assert only["clocks"] == {"take-11-30-00": {"ipad": 120}} and only["bytes"] == sum(f["size"] for f in only["files"])

    async def test_one_whose_edit_is_made_is_a_finished_one_and_not_offered_twice(self, tablet, tmp_path):
        pi, server = tablet
        root = tmp_path / "shoot"
        root.mkdir()
        job = server.pipeline.jobs[STAMP]
        job["stages"]["conform"]["state"], job["facts"]["session"] = "done", str(root)
        said = await off_thread(lambda: pull.asked(pi))
        assert said["raw"] == [] and [s["stamp"] for s in said["sessions"]] == [STAMP]

    async def test_one_that_is_being_read_is_not_offered(self, tablet):
        """Its files are still being written."""
        pi, server = tablet
        server.line_check.file = Path(server.line_check.out_dir) / f"lines_{STAMP}.jsonl"
        server.line_check.in_session, server.is_prompting = True, True
        assert await raw(pi) == []

    @pytest.mark.parametrize("stage", ["ingest", "conform"])
    async def test_one_whose_clips_are_being_copied_or_edit_made_is_not_offered(self, tablet, stage):
        pi, server = tablet
        server.pipeline.jobs[STAMP]["stages"][stage]["state"] = "running"
        assert await raw(pi) == []

    async def test_one_that_was_cleared_is_not_offered(self, tablet):
        pi, server = tablet
        server.pipeline.jobs[STAMP]["facts"]["cleared"] = True
        assert await raw(pi) == []

    async def test_nothing_is_offered_with_send_to_computer_off(self, tablet):
        pi, server = tablet
        server._handover = {**handover.DEFAULTS, "on": False}
        said = await off_thread(lambda: pull.asked(pi))
        assert said.get("raw") is None and said["off"] is True

    async def test_clips_it_has_already_are_listed_before_its_session_file(self, tablet):
        """A tablet's own camera films into the recording's folder: those clips go with it."""
        pi, server = tablet
        clips = server.shoots.clips(STAMP, wanted=True)
        (clips / "iPad").mkdir()
        (clips / "iPad" / "C0001.MP4").write_bytes(bytes(5000))
        (only,) = await raw(pi)
        paths = [f["path"] for f in only["files"]]
        assert "Footage/iPad/C0001.MP4" in paths and paths[-1] == SESSION

    @pytest.mark.parametrize("wanted", ["", "../config.json", f"audio_{STAMP}/../session_other.json", "multicam_takes/clocks.json",
                                        "session_2026-01-01_00-00-00.json", "projects.json", "/etc/passwd", f"audio_{STAMP}"])
    async def test_only_a_listed_file_is_ever_given(self, tablet, wanted):
        _, server = tablet
        assert handover.find_raw(Path(server.line_check.out_dir), STAMP, None, wanted) is None

    def test_a_stamp_that_is_none_lists_nothing(self, tmp_path):
        filmed(tmp_path)
        assert handover.raw(tmp_path, "../" + STAMP) == [] and handover.raw(tmp_path, "2026-01-01_00-00-00") == []


class TestWhereEachFileGoes:
    @pytest.mark.parametrize("inside, place", [
        (SESSION, ("folder", SESSION)), (f"lines_{STAMP}.jsonl", ("folder", f"lines_{STAMP}.jsonl")),
        (f"audio_{STAMP}/run_01.wav", ("folder", f"audio_{STAMP}/run_01.wav")),
        ("multicam_takes/take-1.json", ("folder", "multicam_takes/take-1.json")), ("Footage/iPad/C0001.MP4", ("clips", "iPad/C0001.MP4"))])
    def test_what_a_recording_is_made_of(self, inside, place):
        assert pull.raw_place(STAMP, inside) == place

    @pytest.mark.parametrize("inside", [
        "", None, "config.json", "projects.json", "session_2026-01-01_00-00-00.json", f"audio_{STAMP}", f"audio_{STAMP}/../config.json",
        "../x", "/etc/passwd", "C:/x", f"audio_{STAMP}\\..\\x", "multicam_takes/clocks.json", "multicam_takes/a/b.json", "Footage",
        "Footage/../x.mp4", f"audio_{STAMP}/run.wav.part", "audio_2026-01-01_00-00-00/run_01.wav"])
    def test_anything_else_the_other_machine_lists_goes_nowhere(self, inside):
        """Whatever it says, nothing is written outside the recording."""
        assert pull.raw_place(STAMP, inside) is None

    def test_a_stamp_that_is_none_goes_nowhere(self):
        assert pull.raw_place("../" + STAMP, SESSION) is None


class TestWhichAreAProjects:
    LISTED = {"raw": [{"stamp": "2026-12-27_12-00-00", "files": [], "for": {"project": "s2", "project_name": "Chips"}},
                      {"stamp": STAMP, "files": [], "for": FOR}, {"stamp": "2026-12-26_09-00-00", "files": [], "project": "Potato History"},
                      {"stamp": "not one", "files": []}, "nonsense"]}

    def test_by_studios_id_or_by_name_the_oldest_first(self):
        assert [r["stamp"] for r in pull.raw_of(self.LISTED, "s1")] == [STAMP]
        assert [r["stamp"] for r in pull.raw_of(self.LISTED, "potato history")] == ["2026-12-26_09-00-00", STAMP]

    def test_all_of_them_when_no_project_is_named(self):
        assert [r["stamp"] for r in pull.raw_of(self.LISTED)] == ["2026-12-26_09-00-00", STAMP, "2026-12-27_12-00-00"]

    def test_no_name_is_no_project_and_an_older_prompter_lists_none(self):
        assert pull.raw_of(self.LISTED, " ") == [] and pull.raw_of({}) == []


class TestTakenOver:
    async def test_every_file_comes_into_the_prompters_own_folder(self, tablet, tmp_path):
        pi, _ = tablet
        (entry,) = await raw(pi)
        here = tmp_path / "here"
        assert await off_thread(lambda: pull.pull_raw(pi, here, entry, say=lambda text: None)) is True
        assert sorted(p.relative_to(here).as_posix() for p in here.rglob("*") if p.is_file()) == sorted(
            [SESSION, f"lines_{STAMP}.jsonl", f"cutlist_{STAMP}.csv", f"audio_{STAMP}/run_01.wav", "multicam_takes/take-11-30-00.json",
             "multicam_takes/clocks.json"])
        assert json.loads((here / SESSION).read_text())["for"] == FOR
        assert json.loads((here / "multicam_takes" / "take-11-30-00.json").read_text())["cameras"] == ["wide", "close"]

    async def test_the_clocks_of_its_takes_are_added_to_the_ones_kept_here(self, tablet, tmp_path):
        """What this prompter measured itself is not replaced."""
        pi, _ = tablet
        (entry,) = await raw(pi)
        here = tmp_path / "here"
        (here / "multicam_takes").mkdir(parents=True)
        (here / "multicam_takes" / "clocks.json").write_text(json.dumps({"take-old": {"pi": 5}, "take-11-30-00": {"ipad": 7}}))
        await off_thread(lambda: pull.pull_raw(pi, here, entry, say=lambda text: None))
        assert json.loads((here / "multicam_takes" / "clocks.json").read_text()) == {"take-old": {"pi": 5}, "take-11-30-00": {"ipad": 7}}

    async def test_the_session_file_comes_last(self, tablet, tmp_path, monkeypatch):
        """The prompter here knows a recording by its session file: it must not see half of one."""
        pi, _ = tablet
        (entry,) = await raw(pi)
        order, real = [], pull.fetch_file

        def noted(url, target, size, moved=lambda n: None):
            order.append(target.name)
            real(url, target, size, moved)
        monkeypatch.setattr(pull, "fetch_file", noted)
        await off_thread(lambda: pull.pull_raw(pi, tmp_path / "here", entry, say=lambda text: None))
        assert order[-1] == SESSION and len(order) == 5

    async def test_broken_off_it_is_no_recording_yet_and_is_carried_on_with(self, tablet, tmp_path, monkeypatch):
        """A tablet stops answering when its Studio leaves the screen."""
        pi, server = tablet
        (entry,) = await raw(pi)
        here, real, calls = tmp_path / "here", pull.fetch_file, []

        def breaks(url, target, size, moved=lambda n: None):
            calls.append(target.name)
            if len(calls) == 3:
                raise OSError("timed out")
            real(url, target, size, moved)
        monkeypatch.setattr(pull, "fetch_file", breaks)
        with pytest.raises(OSError):
            await off_thread(lambda: pull.pull_raw(pi, here, entry, say=lambda text: None))
        assert not pull.here_already(here, STAMP) and "taken_by" not in server.pipeline.jobs[STAMP]["facts"]
        monkeypatch.setattr(pull, "fetch_file", real)
        fetched_again = []
        assert await off_thread(lambda: pull.pull_raw(pi, here, entry, say=lambda text: None, moved=fetched_again.append)) is True
        assert pull.here_already(here, STAMP) and sum(fetched_again) == entry["bytes"]

    async def test_taken_a_second_time_nothing_comes_twice(self, tablet, tmp_path):
        pi, _ = tablet
        (entry,) = await raw(pi)
        here = tmp_path / "here"
        await off_thread(lambda: pull.pull_raw(pi, here, entry, say=lambda text: None))
        (here / SESSION).write_text(json.dumps({"name": "Changed here", "for": FOR}))
        said = []
        assert await off_thread(lambda: pull.pull_raw(pi, here, entry, say=said.append)) is False
        assert said == [] and json.loads((here / SESSION).read_text())["name"] == "Changed here"

    async def test_the_machine_it_came_from_is_told_and_says_so(self, tablet, tmp_path):
        """So that the work isn't done in two places. Nothing there is removed."""
        pi, server = tablet
        (entry,) = await raw(pi)
        await off_thread(lambda: pull.pull_raw(pi, tmp_path / "here", entry, say=lambda text: None))
        job = server.pipeline.jobs[STAMP]
        assert job["facts"]["taken_by"]["name"] == pull.NAME
        assert job["notes"]["ingest"] == [f"Taken over by {pull.NAME}, which does the rest"]
        assert (Path(server.line_check.out_dir) / SESSION).is_file()
        assert (await raw(pi))[0]["taken_by"]["name"] == pull.NAME

    async def test_one_listed_without_its_session_file_is_refused(self, tablet, tmp_path):
        pi, _ = tablet
        (entry,) = await raw(pi)
        entry["files"] = entry["files"][:-1]
        with pytest.raises(OSError):
            await off_thread(lambda: pull.pull_raw(pi, tmp_path / "here", entry, say=lambda text: None))
        assert not (tmp_path / "here").exists()

    async def test_a_file_listed_outside_the_recording_is_left(self, tablet, tmp_path):
        pi, _ = tablet
        (entry,) = await raw(pi)
        entry["files"].insert(0, {"path": "../config.json", "size": 3})
        await off_thread(lambda: pull.pull_raw(pi, tmp_path / "here", entry, say=lambda text: None))
        assert not (tmp_path / "config.json").exists()

    async def test_telling_it_of_a_recording_that_is_none_changes_nothing(self, tablet):
        pi, server = tablet

        def tell():
            with pytest.raises(OSError), pull.opened(f"{pi}/handover/taken?name=Laptop", 5, body={"stamp": "2026-01-01_00-00-00"}) as r:
                r.read()
        await off_thread(tell)
        assert "taken_by" not in server.pipeline.jobs[STAMP]["facts"]


class TestFetchPressedForAShootFromAnotherDevice:
    async def test_the_recording_is_this_prompters_own_in_its_project_and_part(self, tablet, laptop):
        """From here After filming does as it is set: the cards go in on this machine."""
        pi, _ = tablet
        state = await fetched(laptop, pi)
        assert state["error"] == "" and state["taken"] == 1 and state["said"] == "Fetched: 1 recording to carry on with here."
        assert [r["stamp"] for r in laptop.line_check.recordings()] == [STAMP]
        job = laptop.pipeline.jobs[STAMP]
        assert laptop.projects.of_recording(STAMP) == laptop.projects.by_studio("s1")["id"] and job["facts"]["taken_from"] == pi
        for _ in range(100):
            if laptop.shoots.root(STAMP) is not None:
                break
            await asyncio.sleep(0.05)
        root = laptop.shoots.root(STAMP)
        assert projectfolder.under(Path(laptop.media_dir), root) == ("Potato history", "2 The famine")
        assert (root / "Misc" / "Session" / "takes" / "take-11-30-00.json").is_file()

    async def test_its_own_clips_come_into_its_footage(self, tablet, laptop):
        pi, server = tablet
        clips = server.shoots.clips(STAMP, wanted=True)
        (clips / "iPad").mkdir()
        (clips / "iPad" / "C0001.MP4").write_bytes(bytes(5000))
        state = await fetched(laptop, pi)
        assert state["error"] == ""
        assert (laptop.shoots.clips(STAMP) / "iPad" / "C0001.MP4").stat().st_size == 5000

    async def test_a_project_studio_here_doesnt_know_keeps_its_folder_by_its_id(self, tablet, tmp_path, monkeypatch):
        """Studio finds the project by that folder and offers to add it."""
        pi, _ = tablet
        alone = a_server(tmp_path, "alone", monkeypatch)
        state = await fetched(alone, pi)
        assert state["error"] == "" and state["taken"] == 1
        for _ in range(100):
            if alone.shoots.root(STAMP) is not None:
                break
            await asyncio.sleep(0.05)
        (folder,) = projectfolder.projects(Path(alone.media_dir))
        assert projectfolder.about(folder) == {"id": "s1", "name": "Potato history"} and alone.shoots.root(STAMP).parent.parent.parent == folder
        assert alone.shoots.root(STAMP).parent.name == "2 The famine"         # numbered as on the machine it came from

    async def test_everything_brings_recordings_of_no_project_too(self, tablet, laptop):
        pi, server = tablet
        filmed(Path(server.line_check.out_dir), "2026-12-27_12-45-00", None, "Shed tour")
        server.pipeline.sync(server._recordings_into())
        only = await fetched(laptop, pi)
        assert only["taken"] == 1 and len(laptop.line_check.recordings()) == 1
        state = await fetched(laptop, pi, "", everything=True)
        assert state["error"] == "" and state["taken"] == 1 and {r["stamp"] for r in laptop.line_check.recordings()} == {STAMP, "2026-12-27_12-45-00"}

    async def test_fetched_again_it_says_everything_is_here(self, tablet, laptop):
        pi, _ = tablet
        await fetched(laptop, pi)
        state = await fetched(laptop, pi)
        assert state["error"] == "" and state["taken"] == 0 and state["said"] == "Everything there is here already."

    async def test_a_project_with_nothing_there_is_said_plainly(self, tablet, laptop):
        pi, _ = tablet
        state = await fetched(laptop, pi, "Chips")
        assert state["going"] is False and "Chips" in state["error"]

    def test_neither_a_project_nor_everything_is_refused(self):
        assert fetching.Fetching(object()).start("http://10.0.0.9:8000", "") == "Which project?"


class TestWhenTheOtherDeviceGoesQuiet:
    async def test_it_waits_and_carries_on_when_it_answers_again(self, tablet, laptop, monkeypatch):
        pi, _ = tablet
        real, calls = pull.pull_raw, []

        def asleep_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("timed out")
            return real(*args, **kwargs)
        monkeypatch.setattr(pull, "pull_raw", asleep_once)
        monkeypatch.setattr(fetching, "AGAIN", 0.01)
        state = await fetched(laptop, pi)
        assert state["error"] == "" and state["taken"] == 1 and len(calls) == 2

    async def test_after_long_enough_it_says_how_to_carry_on(self, tablet, laptop, monkeypatch):
        """Nothing is lost: pressing Fetch again carries on from where it stopped."""
        pi, _ = tablet

        def asleep(*args, **kwargs):
            raise OSError("timed out")
        monkeypatch.setattr(pull, "pull_raw", asleep)
        monkeypatch.setattr(fetching, "AWAY", 0.0)
        state = await fetched(laptop, pi)
        assert state["going"] is False and "keep it on the screen" in state["error"] and "carries on" in state["error"]

    async def test_a_machine_that_never_answered_is_said_at_once(self, laptop, monkeypatch):
        monkeypatch.setattr(fetching, "AGAIN", 0.01)
        state = await fetched(laptop, "http://127.0.0.1:9")
        assert state["going"] is False and "Couldn't reach" in state["error"]


class TestWhatIsThereToFetch:
    async def test_each_project_with_what_is_finished_and_what_is_to_carry_on_with(self, tablet):
        """Asked before anything is copied, for the person to choose from."""
        pi, server = tablet
        filmed(Path(server.line_check.out_dir), "2026-12-27_12-45-00", None, "Shed tour")
        server.pipeline.sync(server._recordings_into())
        said = await off_thread(lambda: fetching.there(pi))
        assert said["from"] == pi and said["projects"] == [{"id": "s1", "name": "Potato history", "finished": 0, "unfinished": 1}]
        assert said["loose"] == {"finished": 0, "unfinished": 1} and said["bytes"] > 60_000 and "error" not in said

    async def test_a_machine_that_gives_nothing_says_why(self, tablet):
        pi, server = tablet
        server._handover = {**handover.DEFAULTS, "on": False}
        said = await off_thread(lambda: fetching.there(pi))
        assert said["projects"] == [] and "Send to computer" in said["error"]

    @pytest.mark.parametrize("typed", ["", "http://example.com:8000", "ftp://10.0.0.2", None])
    def test_only_a_machine_on_this_network_is_ever_asked(self, typed):
        assert fetching.there(typed) == {"error": "That isn't the address of a machine on this network"}

    async def test_one_that_doesnt_answer_is_said_plainly(self):
        said = await off_thread(lambda: fetching.there("http://127.0.0.1:9"))
        assert "Couldn't reach" in said["error"]


class TestOtherPromptersOnTheNetwork:
    def test_with_no_network_there_are_none(self, monkeypatch):
        monkeypatch.setattr(pull, "own_addresses", lambda: [])
        assert fetching.others() == []

    def test_this_computer_itself_is_never_one_of_them(self, monkeypatch):
        """And a machine that is no prompter isn't either."""
        asked = []
        monkeypatch.setattr(pull, "own_addresses", lambda: ["192.0.2.7"])

        def no_answer(where, timeout=0):
            asked.append(where[0])
            raise OSError("nobody there")
        monkeypatch.setattr(fetching.socket, "create_connection", no_answer)
        assert fetching.others() == [] and len(asked) == 253 and "192.0.2.7" not in asked
