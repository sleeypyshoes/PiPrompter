"""The job queue for what is done with a recording afterwards, and where recordings are kept."""

import asyncio
import json
import time
from pathlib import Path

import pytest

from autocue import storage
from autocue.linecheck import prune_audio
from autocue.pipeline import NotYet, Pipeline, Skip

RECS = [{"stamp": "2026-12-04_10-00-00", "name": "First"}, {"stamp": "2026-12-04_11-00-00", "name": "Second"}]
A, B = RECS[0]["stamp"], RECS[1]["stamp"]


async def settle(check, seconds=2.0):
    end = asyncio.get_event_loop().time() + seconds
    while not check():
        assert asyncio.get_event_loop().time() < end, "it never happened"
        await asyncio.sleep(0.01)


@pytest.fixture
async def queue(tmp_path):
    q = Pipeline(tmp_path)
    q.poll = 0.01
    q.sync(RECS)
    q.start()
    yield q
    await q.stop()


class TestJobs:
    def test_a_job_for_each_recording_and_none_for_one_that_has_gone(self, tmp_path):
        q = Pipeline(tmp_path)
        assert q.sync(RECS) is True and q.sync(RECS) is False
        state = q.state()
        assert [j["stamp"] for j in state["jobs"]] == [B, A] and state["available"] == []
        assert all(s == {"state": "waiting", "asked": False, "progress": None, "message": ""}
                   for j in state["jobs"] for s in j["stages"].values())
        q.sync(RECS[1:])
        assert list(q.jobs) == [B] and list(json.loads((tmp_path / "jobs.json").read_text())["jobs"]) == [B]

    def test_nothing_can_be_asked_of_a_stage_nobody_does(self, tmp_path):
        q = Pipeline(tmp_path)
        q.sync(RECS)
        assert q.ask(A, "ingest") == "Nothing is set up to do that yet"
        assert q.ask("nope", "ingest") == "No such session" and q.unfinished() == set()

    async def test_a_stage_runs_and_says_how_it_went(self, queue):
        seen = []

        async def ingest(job, q):
            q.report(job, "ingest", 0.5, "Copying 1 of 2")
            seen.append((job["stamp"], job["stages"]["ingest"]["state"], job["stages"]["ingest"]["progress"]))
            return "2 clips from the card"
        queue.register("ingest", ingest)
        assert queue.ask(A, "ingest") == "" and queue.unfinished() == {A}
        await settle(lambda: queue.jobs[A]["stages"]["ingest"]["state"] == "done")
        assert seen == [(A, "running", 0.5)]
        assert queue.jobs[A]["stages"]["ingest"] == {"state": "done", "asked": False, "progress": 1.0,
                                                     "message": "2 clips from the card"}
        assert queue.unfinished() == set() and queue.jobs[B]["stages"]["ingest"]["state"] == "waiting"

    async def test_the_stages_before_are_done_first_and_one_at_a_time(self, queue):
        """In order for each recording, and one at a time but for the copying, which has a turn of its own."""
        order, going, together = [], [], []

        def worker(name):
            async def work(job, q):
                going.append((job["stamp"], name))
                together.append(list(going))
                await asyncio.sleep(0.02)
                order.append((job["stamp"], name))
                going.remove((job["stamp"], name))
            return work
        queue.register("ingest", worker("ingest"))
        queue.register("deliver", worker("deliver"))        # nobody makes the edit: that stage is passed over
        queue.ask(B, "deliver")
        queue.ask(A, "deliver")
        await settle(lambda: all(queue.jobs[s]["stages"]["deliver"]["state"] == "done" for s in (A, B)))
        for stamp in (A, B):
            assert [name for s, name in order if s == stamp] == ["ingest", "deliver"]
        assert [s for s, name in order if name == "deliver"] == [A, B] and [s for s, name in order if name == "ingest"] == [A, B]
        assert all(len({s for s, _n in now}) == len(now) and len({n for _s, n in now}) == len(now) for now in together)
        assert queue.jobs[A]["stages"]["conform"] == {"state": "skipped", "asked": False, "progress": None,
                                                      "message": "Not set up"}

    async def test_copying_does_not_wait_for_an_edit(self, queue):
        """A card was held up by the edit of an older recording (30 Dec 2026). The recording being edited itself is left alone till then."""
        edited, copied = asyncio.Event(), []

        async def edit(job, q):
            await edited.wait()

        async def ingest(job, q):
            copied.append(job["stamp"])
        queue.register("ingest", ingest)
        queue.register("conform", edit)
        queue.ask(A, "conform")
        await settle(lambda: queue.jobs[A]["stages"]["conform"]["state"] == "running")
        queue.ask(A, "ingest")
        queue.ask(B, "ingest")
        await settle(lambda: queue.jobs[B]["stages"]["ingest"]["state"] == "done")
        assert queue.jobs[A]["stages"]["conform"]["state"] == "running" and copied == [A, B]
        edited.set()
        await settle(lambda: queue.jobs[A]["stages"]["ingest"]["state"] == "done")
        assert copied == [A, B, A]

    async def test_a_recordings_clips_come_in_while_its_sound_is_cleaned(self, queue):
        """Cleaning can take as long as the recording. Its edit waits for both, and throwing it away stops both."""
        async def long(job, q):
            await asyncio.sleep(60)
        for stage in ("clean", "ingest", "conform"):
            queue.register(stage, long)
        for stage in ("clean", "conform"):
            queue.ask(A, stage)
        stages = queue.jobs[A]["stages"]
        await settle(lambda: stages["clean"]["state"] == stages["ingest"]["state"] == "running")
        assert stages["conform"]["state"] == "waiting"
        await queue.drop(A)
        assert not queue.at_work(A) and {st["state"] for st in stages.values()} == {"waiting"}

    async def test_one_of_two_side_by_side_is_called_off_and_the_other_goes_on(self, queue):
        """Throwing a recording away stops only its own work, and stopping stops both, to be carried on with."""
        async def long(job, q):
            await asyncio.sleep(60)
        queue.jobs[B]["stages"]["ingest"]["state"] = "done"
        queue.register("ingest", long)
        queue.register("conform", long)
        queue.ask(A, "ingest")
        queue.ask(B, "conform")
        running = lambda: {(s, n) for s, j in queue.jobs.items() for n, st in j["stages"].items() if st["state"] == "running"}      # noqa: E731
        await settle(lambda: running() == {(A, "ingest"), (B, "conform")})
        await queue.drop(A)
        assert running() == {(B, "conform")} and not queue.at_work(A)
        queue.ask(A, "ingest")
        await settle(lambda: len(running()) == 2)
        await queue.stop()
        assert running() == set() and queue.unfinished() == {A, B}

    async def test_a_failure_is_kept_and_can_be_tried_again(self, queue):
        tries = []

        async def deliver(job, q):
            tries.append(1)
            if len(tries) == 1:
                raise RuntimeError("No internet")
            raise Skip("Nothing to send")
        queue.register("deliver", deliver)
        queue.ask(A, "deliver")
        await settle(lambda: queue.jobs[A]["stages"]["deliver"]["state"] == "failed")
        assert queue.jobs[A]["stages"]["deliver"]["message"] == "No internet" and queue.unfinished() == {A}
        await asyncio.sleep(0.05)
        assert len(tries) == 1                              # not tried again by itself
        queue.ask(A, "deliver")
        await settle(lambda: queue.jobs[A]["stages"]["deliver"]["state"] == "skipped")
        assert queue.jobs[A]["stages"]["deliver"]["message"] == "Nothing to send" and queue.unfinished() == set()

    async def test_nothing_runs_while_the_prompter_does(self, tmp_path):
        prompting, told, ran = [True], [], []

        async def changed(state):
            told.append(state["paused"])

        async def ingest(job, q):
            ran.append("began")
            prompting[0] = True                 # Start is pressed in the middle of it
            await q.clear()
            ran.append("carried on")
        q = Pipeline(tmp_path, changed, lambda: prompting[0])
        q.poll = 0.01
        q.sync(RECS)
        q.register("ingest", ingest)
        q.start()
        q.ask(A, "ingest")
        await asyncio.sleep(0.08)
        assert ran == [] and q.state()["paused"] is True and True in told
        prompting[0] = False
        await settle(lambda: ran == ["began"])
        await asyncio.sleep(0.05)
        assert ran == ["began"] and q.jobs[A]["stages"]["ingest"]["state"] == "running"
        prompting[0] = False
        await settle(lambda: q.jobs[A]["stages"]["ingest"]["state"] == "done")
        assert ran == ["began", "carried on"]
        await q.stop()

    async def test_a_restart_carries_on_with_what_was_running(self, tmp_path):
        began = asyncio.Event()

        async def deliver(job, q):
            began.set()
            await asyncio.sleep(60)
        q = Pipeline(tmp_path)
        q.sync(RECS)
        q.register("deliver", deliver)
        q.start()
        q.ask(A, "deliver")
        await asyncio.wait_for(began.wait(), 2)
        # The power goes: what is on the disk says it was running
        assert json.loads((tmp_path / "jobs.json").read_text())["jobs"][A]["stages"]["deliver"]["state"] == "running"
        kept = (tmp_path / "jobs.json").read_text()
        await q.stop()
        (tmp_path / "jobs.json").write_text(kept)
        again = Pipeline(tmp_path)
        stage = again.jobs[A]["stages"]["deliver"]
        assert stage["state"] == "waiting" and stage["asked"] is True and again.unfinished() == {A}
        done = []

        async def finish(job, q):
            done.append(job["stamp"])
        again.register("deliver", finish)
        again.start()
        await settle(lambda: done == [A])
        await again.stop()


class TestStorage:
    MOUNTS = ("/dev/mmcblk0p2 / ext4 rw,noatime 0 0\n"
              "/dev/sda1 /media/autocue/T7\\040Shield exfat rw,nosuid,nodev 0 0\n"
              "/dev/sdb1 /media/autocue/CARD exfat ro,nosuid 0 0\n"
              "tmpfs /run/user/1000 tmpfs rw 0 0\n")

    def test_the_drives_plugged_in_that_can_be_written_to(self):
        found = storage.drives(self.MOUNTS)
        assert [d["path"] for d in found] == ["/media/autocue/T7 Shield"] and found[0]["name"] == "T7 Shield"

    def test_the_folder_asked_for_is_used_if_it_is_there(self, tmp_path):
        drive = tmp_path / "drive"
        drive.mkdir()
        assert storage.choose(None, "takes") == ("takes", "")
        assert storage.choose(str(drive / "Autocue"), "takes") == (str(drive / "Autocue"), "")
        assert (drive / "Autocue").is_dir() and not list((drive / "Autocue").iterdir())

    def test_a_drive_that_is_not_plugged_in_falls_back_to_the_card(self, tmp_path):
        folder, why = storage.choose(str(tmp_path / "gone" / "Autocue"), "takes")
        assert folder == "takes" and "not plugged in" in why and not (tmp_path / "gone").exists()

    def test_a_drive_not_yet_mounted_is_mounted_at_start_up(self):
        calls = []

        class Ran:
            def __init__(self, out="", code=0):
                self.stdout, self.returncode = out, code

        def run(command, **_):
            calls.append(command)
            if command[0] == "lsblk":
                return Ran(json.dumps({"blockdevices": [
                    {"name": "mmcblk0", "path": "/dev/mmcblk0", "tran": "mmc", "children": [
                        {"name": "mmcblk0p2", "path": "/dev/mmcblk0p2", "fstype": "ext4", "mountpoint": "/"}]},
                    {"name": "sda", "path": "/dev/sda", "tran": "usb", "children": [
                        {"name": "sda1", "path": "/dev/sda1", "fstype": "exfat", "mountpoint": None},
                        {"name": "sda2", "path": "/dev/sda2", "fstype": "exfat", "mountpoint": "/media/autocue/B"}]}]}))
            return Ran()
        assert storage.mount_drives(run) == ["/dev/sda1"]
        # Looked at first without a way to write to it, in case it is a camera's card: then as a drive to record on
        mount = ["udisksctl", "mount", "--no-user-interaction", "-b", "/dev/sda1"]
        assert calls[0][0] == "lsblk" and calls[1] == [*mount, "-o", "ro"] and calls[2][1] == "unmount" and calls[3:] == [mount]

    def test_a_cameras_card_is_never_mounted_to_write_to_at_start_up(self, tmp_path):
        (tmp_path / "DCIM" / "DJI_001").mkdir(parents=True)
        calls = []

        class Ran:
            returncode, stdout, stderr = 0, "", ""

        def run(command, **options):
            calls.append(command)
            ran = Ran()
            ran.stdout = (json.dumps({"blockdevices": [{"name": "sda", "path": "/dev/sda", "tran": "usb", "children": [
                {"name": "sda1", "path": "/dev/sda1", "fstype": "exfat", "mountpoint": None}]}]}) if command[0] == "lsblk"
                else f"Mounted /dev/sda1 at {tmp_path}")
            return ran
        storage.mount_drives(run)
        assert len(calls) == 2 and calls[1][-2:] == ["-o", "ro"]

    def test_sound_with_work_still_to_do_is_not_cleared_away(self, tmp_path):
        stamps = [f"2026-12-0{n}_10-00-00" for n in (1, 2, 3)]
        for stamp in stamps:
            (tmp_path / f"audio_{stamp}").mkdir()
            (tmp_path / f"audio_{stamp}" / "take.wav").write_bytes(bytes(1_000_000))
        later = time.time() + 400 * 86400
        gone = prune_audio(tmp_path, 1.5, tmp_path / f"audio_{stamps[2]}", held={stamps[0]}, sent=dict.fromkeys(stamps, later), now=later)
        assert [p.name for p in gone] == [f"audio_{stamps[1]}"] and (tmp_path / f"audio_{stamps[0]}").is_dir()


class TestInTheServer:
    @pytest.fixture
    def server(self, tmp_path, monkeypatch):
        import autocue.server as srv
        self.saved = {}
        monkeypatch.setattr(srv, "load_config", lambda: dict(self.saved))
        monkeypatch.setattr(srv, "save_config", lambda c: self.saved.update(c) or True)
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "ssd"))
        server.sent = []

        async def capture(message):
            server.sent.append(message)
        server.broadcast = capture
        return server

    class Asked:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    async def test_recordings_go_to_the_media_folder_and_scripts_stay(self, server, tmp_path):
        assert server.line_check.out_dir == tmp_path / "ssd" and server.saved_dir == tmp_path / "takes" / "scripts"
        assert server.pipeline.file == tmp_path / "ssd" / "jobs.json"
        state = json.loads((await server._handle_media(None)).body)
        assert state["folder"] == str((tmp_path / "ssd").resolve()) and state["onCard"] is False

    async def test_a_drive_is_chosen_for_the_next_restart(self, server, tmp_path, monkeypatch):
        drive = {"path": str(tmp_path / "T7"), "name": "T7", "free": 9e11, "total": 1e12, "writable": True}
        monkeypatch.setattr(storage, "drives", lambda: [drive])
        r = await server._handle_media_save(self.Asked({"path": "/media/elsewhere"}))
        assert r.status == 404 and "media" not in self.saved
        r = await server._handle_media_save(self.Asked({"path": drive["path"]}))
        assert self.saved["media"]["folder"] == str(tmp_path / "T7" / "Autocue")
        assert json.loads(r.body)["pending"] is True and server.line_check.out_dir == tmp_path / "ssd"
        await server._handle_media_save(self.Asked({"path": ""}))
        assert self.saved["media"]["folder"] is None

    async def test_jobs_follow_the_recordings_and_are_asked_for_over_the_web(self, server, monkeypatch):
        monkeypatch.setattr(server.line_check, "recordings", lambda every=False: RECS)
        state = json.loads((await server._handle_jobs(None)).body)
        assert [j["name"] for j in state["jobs"]] == ["Second", "First"]
        r = await server._handle_jobs_ask(self.Asked({"stamp": A, "stage": "polish"}))
        assert r.status == 409 and json.loads(r.body)["error"] == "No such session"

        async def ingest(job, q):
            await asyncio.sleep(60)
        server.pipeline.register("ingest", ingest)
        r = await server._handle_jobs_ask(self.Asked({"stamp": A, "stage": "ingest"}))
        assert r.status == 200 and server.sent[-1]["type"] == "jobs" and server.line_check.held() == {A}
        # What is queued for a recording doesn't stop it being deleted
        await server._on_delete_recording_message(None, {"stamp": A})
        assert server.sent[-1]["type"] != "recorder_warning"

    async def test_the_edit_is_made_from_the_footage_that_was_brought_in(self, server, tmp_path, monkeypatch):
        from autocue.conform import cli
        from autocue.pipeline import Skip
        job = {"stamp": A, "name": "First", "stages": {s: {"state": "waiting", "asked": False, "progress": None, "message": ""}
                                                        for s in ("ingest", "conform", "deliver")}, "facts": {}}
        with pytest.raises(Skip, match="No footage"):
            await server._conform_work(job, server.pipeline)
        footage = server.footage.target(A)
        footage.mkdir(parents=True)
        (footage / "C0001.MP4").write_bytes(b"x")
        with pytest.raises(RuntimeError, match="can't be read"):
            await server._conform_work(job, server.pipeline)
        # The session is the one open: its edit is bundled, synced with the footage, and the bundle cleared away
        bundle = tmp_path / "ssd" / "autocue_x.zip"
        bundle.parent.mkdir(parents=True, exist_ok=True)
        bundle.write_bytes(b"zip")
        server.line_check.results = [{"id": 1}]
        monkeypatch.setattr(type(server.line_check), "stamp", property(lambda self: A))

        async def bundled(check=None):
            return bundle
        monkeypatch.setattr(server, "_edit_bundle", bundled)
        seen = {}

        from autocue.conform import apart

        async def make(source, edits, cameras, say, **more):
            seen.update(source=source, edits=edits, cameras=cameras)
            say("Session First: 5 takes, 5 with sound.")
            say("Camera A, C0001.MP4: 3 takes, 3 takes found by sound.")
            say("Camera A, C0002.MP4: 1 take, 1 take found by sound.")
            say("Camera A, C0003.MP4: NOT PLACED. None of the takes was found in its sound.")
            root = edits / "2026-12-04 1000 First"
            root.mkdir(parents=True)
            return root
        monkeypatch.setattr(apart, "make", make)
        said = await server._conform_work(job, server.pipeline)
        assert said == "4 of 5 takes found by sound in 2 clips"
        assert seen == {"source": bundle, "edits": tmp_path / "ssd" / "sessions", "cameras": [f"A={footage}"]}
        root = tmp_path / "ssd" / "sessions" / "2026-12-04 1000 First"
        assert job["facts"]["session"] == str(root) and not bundle.exists()
        assert "THE CAMERAS" not in (root / "READ ME FIRST.txt").read_text(encoding="utf-8")

        # Two cameras: each clip goes to its own camera, and a take both found is counted once
        bundle.write_bytes(b"zip")
        import shutil
        shutil.rmtree(root)
        note = b'<Device manufacturer="Sony" modelName="%s" serialNo="1"/>'
        (footage / "C0001.MP4").write_bytes(bytes(9000) + note % b"ILCE-7M4")
        (footage / "C0051.MP4").write_bytes(bytes(100) + note % b"ILCE-7M3")

        async def two(source, edits, cameras, say, **more):
            seen.update(cameras=cameras)
            say("Session First: 2 takes, 2 with sound.")
            say("Camera A, C0001.MP4: 2 takes, 2 takes found by sound.")
            say("Camera B, C0051.MP4: 1 takes, 1 take found by sound.")
            made = edits / "2026-12-04 1000 First"
            made.mkdir(parents=True)
            return made
        monkeypatch.setattr(apart, "make", two)
        said = await server._conform_work(job, server.pipeline)
        assert said == "2 of 2 takes found by sound in 2 clips from 2 cameras"
        assert seen["cameras"] == [f"A={footage / 'C0001.MP4'}", f"B={footage / 'C0051.MP4'}"]
        read_me = (root / "READ ME FIRST.txt").read_text(encoding="utf-8")
        assert "Camera A is the ILCE-7M4." in read_me and "Camera B is the ILCE-7M3." in read_me
        assert "Synced.xml" in (root / "READ ME FIRST.txt").read_text(encoding="utf-8")

    def test_the_edit_follows_the_footage_by_itself_unless_switched_off(self, server):
        assert server.pipeline.auto == {"conform", "sync"} and "conform" in server.pipeline.workers
        server.footage.configure({"edit": False})
        assert server.pipeline.auto == {"sync"}

    def test_the_remote_shows_them(self):
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        # A session is one line; what was done with it, and what can be, is in its pop-up
        for needle in ('id="rec-pop"', "function recStatus(r)", "function renderPop()", 'data-pop="${r.stamp}"',
                       "Needs attention", "function recBody(r)", "Delete session"):
            assert needle in page, needle
        assert "job-chip" not in page
        for needle in ('id="job-bar"', "case 'jobs':", 'id="media-drive"', "fetch('/media'", "Send to editor"):
            assert needle in page


STAMP = "2026-12-04_17-37-30"


def recording(folder, stamp=STAMP, name="New script"):
    """A recording as it lies in a prompter's folder: its takes, sound, copied clips and edit folder."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"session_{stamp}.json").write_text(json.dumps({"name": name, "takes": 2, "text": "x"}), encoding="utf-8")
    (folder / f"lines_{stamp}.jsonl").write_text("", encoding="utf-8")
    day, clock = stamp.split("_")
    for rel, n in ((f"audio_{stamp}/run_01.wav", 3000), (f"footage_{stamp}/C0050.MP4", 50_000),
                   (f"sessions/{day} {clock[:2]}{clock[3:5]} {name}/Edit.xml", 700)):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(bytes(n))


class TestWhatIsKept:
    """The storage view: what each recording takes, clearing parts of it, and looking at a drive's files."""

    def test_each_recording_and_the_room_its_parts_take(self, tmp_path):
        recording(tmp_path)
        recording(tmp_path, "2026-12-03_09-00-00", "Older")
        found = storage.kept(tmp_path)
        assert [r["stamp"] for r in found] == [STAMP, "2026-12-03_09-00-00"]
        assert (found[0]["sound"], found[0]["footage"], found[0]["edit"], found[0]["total"]) == (3000, 50_000, 700, 53_700)
        assert found[0]["name"] == "New script" and found[0]["takes"] == 2
        assert storage.kept(tmp_path / "nowhere") == []

    def test_a_part_is_cleared_and_the_rest_stays(self, tmp_path):
        recording(tmp_path)
        recording(tmp_path, "2026-12-03_09-00-00", "Older")
        assert storage.clear(tmp_path, STAMP, "footage") == 50_000
        left = storage.kept(tmp_path)[0]
        assert (left["sound"], left["footage"], left["edit"]) == (3000, 0, 700)
        assert storage.clear(tmp_path, STAMP, "all") >= 3700
        assert [r["stamp"] for r in storage.kept(tmp_path)] == ["2026-12-03_09-00-00"]
        assert storage.kept(tmp_path)[0]["total"] == 53_700             # the other recording is whole
        for bad in ("../x", "2026-12-04", ""):
            with pytest.raises(ValueError):
                storage.clear(tmp_path, bad, "all")
        with pytest.raises(ValueError):
            storage.clear(tmp_path, STAMP, "everything")

    def test_a_folder_is_listed_biggest_first_and_only_in_its_place(self, tmp_path):
        drive = tmp_path / "drive"
        (drive / "Old shoots" / "a").mkdir(parents=True)
        (drive / "Old shoots" / "a" / "big.mov").write_bytes(bytes(9000))
        (drive / "notes.txt").write_bytes(bytes(40))
        found = storage.listing(drive, [str(drive)])
        assert [(e["name"], e["dir"], e["size"]) for e in found] == [("Old shoots", True, 9000), ("notes.txt", False, 40)]
        assert storage.listing(tmp_path, [str(drive)]) is None
        assert storage.listing(drive / ".." / "..", [str(drive)]) is None
        assert storage.listing(drive / "Old shoots", [str(drive)], budget=-1)[0]["size"] is None   # no time to count it

    def test_deleting_keeps_to_the_drive_and_off_the_recordings(self, tmp_path):
        drive, other = tmp_path / "drive", tmp_path / "other"
        (drive / "Old shoots").mkdir(parents=True)
        (drive / "Old shoots" / "big.mov").write_bytes(bytes(9000))
        recording(drive / "Autocue")
        other.mkdir()
        (other / "keep.txt").write_bytes(b"x")
        roots, own = [str(drive)], [str(drive / "Autocue")]
        for path in (drive, other / "keep.txt", drive / ".." / "other" / "keep.txt", drive / "Autocue",
                     drive / "Autocue" / f"audio_{STAMP}"):
            with pytest.raises(ValueError):
                storage.delete(path, roots, own)
        with pytest.raises(ValueError, match="no longer there"):
            storage.delete(drive / "gone", roots, own)
        assert storage.delete(drive / "Old shoots", roots, own) == 9000
        assert not (drive / "Old shoots").exists() and (other / "keep.txt").exists()
        assert storage.kept(drive / "Autocue")[0]["total"] == 53_700


class TestStorageOverTheWeb:
    @pytest.fixture
    def server(self, tmp_path, monkeypatch):
        import autocue.server as srv
        drive = tmp_path / "USB_Disk"
        recording(drive / "Autocue")
        recording(tmp_path / "takes", "2026-12-03_09-00-00", "Older")
        (drive / "Other").mkdir()
        (drive / "Other" / "film.mov").write_bytes(bytes(8000))
        monkeypatch.setattr(storage, "drives", lambda mounts=None: [
            {"path": str(drive), "name": "USB_Disk", "free": 42_000_000_000, "total": 256_000_000_000, "writable": True}])
        monkeypatch.setattr(srv, "load_config", lambda: {})
        monkeypatch.setattr(srv, "save_config", lambda config: True)
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(drive / "Autocue"))
        server.drive = drive
        return server

    class Asked:
        def __init__(self, body=None, query=None):
            self.body, self.query = body, query or {}

        async def json(self):
            return self.body

    async def test_the_places_and_what_is_in_them(self, server, tmp_path):
        state = json.loads((await server._handle_storage(None)).body)
        card, drive = state["places"]
        assert card["kind"] == "card" and card["active"] is False and [r["name"] for r in card["recordings"]] == ["Older"]
        assert drive["name"] == "USB_Disk" and drive["active"] is True and drive["kept"] == 53_700
        assert drive["recordings"][0]["footage"] == 50_000 and drive["recordings"][0]["sent"] is False

    async def test_clearing_over_the_web(self, server, tmp_path):
        drive = str(server.drive)
        server.is_prompting = True
        r = await server._handle_storage_clear(self.Asked({"place": drive, "stamp": STAMP, "part": "footage"}))
        assert r.status == 409 and "Stop the prompter" in json.loads(r.body)["error"]
        server.is_prompting = False
        r = await server._handle_storage_clear(self.Asked({"place": "/media/nope", "stamp": STAMP, "part": "footage"}))
        assert r.status == 404
        r = await server._handle_storage_clear(self.Asked({"place": drive, "stamp": STAMP, "part": "footage"}))
        out = json.loads(r.body)
        assert r.status == 200 and out["freed"] == 50_000 and out["places"][1]["recordings"][0]["footage"] == 0
        # A recording left on the card is cleared there, though the drive is the one in use
        card = str((tmp_path / "takes").resolve())
        r = await server._handle_storage_clear(self.Asked({"place": card, "stamp": "2026-12-03_09-00-00", "part": "all"}))
        assert r.status == 200 and json.loads(r.body)["places"][0]["recordings"] == []
        r = await server._handle_storage_clear(self.Asked({"place": drive, "stamp": STAMP, "part": "all"}))
        assert json.loads(r.body)["places"][1]["recordings"] == [] and server.line_check.recordings() == []

    async def test_browsing_and_deleting_over_the_web(self, server, tmp_path):
        drive = server.drive
        r = await server._handle_storage_browse(self.Asked(query={"path": str(drive)}))
        seen = json.loads(r.body)
        assert seen["deletable"] is True and {e["name"] for e in seen["entries"]} == {"Autocue", "Other"}
        r = await server._handle_storage_browse(self.Asked(query={"path": str(tmp_path / "takes")}))
        assert json.loads(r.body)["deletable"] is False         # the card can be looked at, not deleted from
        assert (await server._handle_storage_browse(self.Asked(query={"path": str(tmp_path)}))).status == 404
        for path in (drive / "Autocue", tmp_path / "takes" / "session_2026-12-03_09-00-00.json", drive):
            assert (await server._handle_storage_delete(self.Asked({"path": str(path)}))).status == 409
        r = await server._handle_storage_delete(self.Asked({"path": str(drive / "Other")}))
        assert r.status == 200 and json.loads(r.body)["freed"] == 8000 and not (drive / "Other").exists()


class TestWaitingForAClip:
    """An edit asked for before a camera's clip is in: nothing is wrong, so it is not a failure, and it goes by itself."""

    async def test_it_waits_and_goes_once_the_clip_is_in(self, queue):
        ready, asked = [], []

        async def conform(job, q):
            asked.append(job["stamp"])
            if not ready:
                raise NotYet("Waiting for the A7III's clip", ["A7III"])
            return "Made"
        queue.register("conform", conform)
        assert queue.ask(A, "conform") == ""
        stage = queue.jobs[A]["stages"]["conform"]
        await settle(lambda: stage.get("waits"))
        assert (stage["state"], stage["message"], stage["asked"]) == ("waiting", "Waiting for the A7III's clip", False)
        await asyncio.sleep(0.1)
        assert asked == [A]             # not tried over and over meanwhile
        ready.append(1)
        queue.come(B)
        await asyncio.sleep(0.1)
        assert asked == [A]             # another recording's clip is not this one's
        queue.come(A)
        await settle(lambda: stage["state"] == "done")
        assert asked == [A, A] and stage["message"] == "Made" and "waits" not in stage

    async def test_a_clip_coming_in_starts_nothing_that_was_not_waiting_for_it(self, queue):
        ran = []

        async def conform(job, q):
            ran.append(job["stamp"])
            return ""
        queue.register("conform", conform)
        queue.come(A)
        await asyncio.sleep(0.1)
        assert ran == [] and queue.jobs[A]["stages"]["conform"]["state"] == "waiting"


class TestWhatWentWrong:
    """What a failed stage says is for the person, not for whoever wrote the program."""

    def test_the_systems_own_words_are_put_plainly(self):
        from autocue.pipeline import in_words
        assert in_words(FileNotFoundError(2, "No such file or directory", "/private/var/Studio.app/Studio")) == "Studio couldn't be found"
        assert in_words(OSError(28, "No space left on device")) == "There is no room left to work in"
        assert in_words(PermissionError(13, "Permission denied", "/x/clip.mov")) == "clip.mov couldn't be opened: it isn't allowed"

    def test_words_of_our_own_are_left_alone(self):
        from autocue.pipeline import in_words
        assert in_words(OSError("The drive has gone")) == "The drive has gone"
        assert in_words(RuntimeError("No sound")) == "No sound"
        assert in_words(ValueError()) == "ValueError"


class TestFailuresFromAnOlderVersion:
    """What a failure kept on the disk says and does after an update."""

    APP = "[Errno 2] No such file or directory: '/private/var/containers/Bundle/Application/E43A/Studio.app/Studio'"

    @staticmethod
    def kept(tmp_path, said):
        stages = {"clean": {"state": "done"}, "ingest": {"state": "done"}, "conform": {"state": "failed", "asked": True, "message": said}}
        (tmp_path / "jobs.json").write_text(json.dumps({"jobs": {A: {"name": "New script", "stages": stages}}}))
        return Pipeline(tmp_path)

    async def test_an_edit_an_ipad_refused_goes_again_by_itself(self, tmp_path, monkeypatch):
        """The edit could never be made in that version: the update makes it, with nothing to press."""
        monkeypatch.setenv("GORILLAGEAR_ONE_PROGRAM", "1")
        made = asyncio.Event()

        async def conform(job, q):
            made.set()
            return "Ready"
        q = self.kept(tmp_path, self.APP)
        q.sync(RECS)
        q.register("conform", conform)
        q.start()
        try:
            await asyncio.wait_for(made.wait(), 2)
            await asyncio.sleep(0.05)
            assert q.jobs[A]["stages"]["conform"]["state"] == "done"
        finally:
            await q.stop()

    def test_elsewhere_it_stays_failed_in_plain_words(self, tmp_path, monkeypatch):
        """On a computer the same words mean something else, so nothing starts by itself."""
        monkeypatch.delenv("GORILLAGEAR_ONE_PROGRAM", raising=False)
        stage = self.kept(tmp_path, self.APP).jobs[A]["stages"]["conform"]
        assert (stage["state"], stage["message"]) == ("failed", "Studio couldn't be found")

    def test_other_failures_wait_for_the_person(self, tmp_path, monkeypatch):
        """A missing clip, or no room, is not put right by an update."""
        monkeypatch.setenv("GORILLAGEAR_ONE_PROGRAM", "1")
        for said, now in (("[Errno 2] No such file or directory: '/x/C0001.MP4'", "C0001.MP4 couldn't be found"),
                          ("[Errno 28] No space left on device", "There is no room left to work in"), ("No sound", "No sound")):
            stage = self.kept(tmp_path, said).jobs[A]["stages"]["conform"]
            assert (stage["state"], stage["message"]) == ("failed", now)
