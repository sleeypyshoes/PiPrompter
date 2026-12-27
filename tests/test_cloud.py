"""
The projects kept in the person's own cloud (cloud.py): each device puts up one small file of what it knows, reads the
other devices', and never writes over another's. Tried against a stand-in for Google Drive's web API.
"""

import hashlib
import json
import os
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from autocue import cloud
from autocue.server import WebServer

FOLDER = "application/vnd.google-apps.folder"


class PretendDrive:
    """As much of Google Drive's web API as cloud.py uses, kept in memory. `seen` counts what was asked of it."""

    def __init__(self) -> None:
        self.files: dict[str, dict] = {}
        self.seen = {"token": 0, "list": 0, "read": 0, "write": 0, "made": 0}
        self.refuse = False
        self.app = web.Application()
        self.app.router.add_post("/token", self.token)
        self.app.router.add_get("/files", self.listing)
        self.app.router.add_post("/files", self.make)
        self.app.router.add_get("/files/{id}", self.read)
        self.app.router.add_post("/upload", self.upload)
        self.app.router.add_patch("/upload/{id}", self.replace)
        self.app.router.add_put("/whole/{token}", self.whole)
        self.waiting: dict[str, dict] = {}

    def put(self, parent: str, name: str, data: bytes | None = None) -> str:
        key = f"f{len(self.files) + 1}"
        self.files[key] = {"id": key, "name": name, "parent": parent, "data": data, "made": len(self.files)}
        return key

    def _allowed(self, request: web.Request) -> None:
        if request.headers.get("Authorization") != "Bearer pass-1":
            raise web.HTTPUnauthorized()

    async def token(self, request: web.Request) -> web.Response:
        self.seen["token"] += 1
        data = await request.post()
        if self.refuse or data.get("refresh_token") != "kept" or data.get("client_id") != "c.apps.googleusercontent.com":
            return web.json_response({"error": "invalid_grant", "error_description": "Token has been expired or revoked."}, status=400)
        return web.json_response({"access_token": "pass-1", "expires_in": 3600})

    def _shown(self, f: dict) -> dict:
        data = f["data"]
        more = {"mimeType": FOLDER} if data is None else {"mimeType": "application/json", "size": str(len(data)), "md5Checksum": hashlib.md5(data).hexdigest()}
        return {"id": f["id"], "name": f["name"], "createdTime": f"2026-12-27T10:00:{f['made']:02d}Z", **more}

    async def listing(self, request: web.Request) -> web.Response:
        self._allowed(request)
        self.seen["list"] += 1
        parent = request.query["q"].split("'")[1]
        return web.json_response({"files": [self._shown(f) for f in sorted(self.files.values(), key=lambda f: f["made"]) if f["parent"] == parent]})

    async def make(self, request: web.Request) -> web.Response:
        self._allowed(request)
        self.seen["made"] += 1
        said = await request.json()
        assert said["mimeType"] == FOLDER
        return web.json_response({"id": self.put(said["parents"][0], said["name"])})

    async def read(self, request: web.Request) -> web.Response:
        self._allowed(request)
        self.seen["read"] += 1
        assert request.query.get("alt") == "media"
        data = self.files[request.match_info["id"]]["data"]
        span = request.headers.get("Range")
        if span:
            start = int(span.split("=")[1].split("-")[0])
            return web.Response(status=206, body=data[start:], headers={"Content-Range": f"bytes {start}-{len(data) - 1}/{len(data)}"})
        return web.Response(body=data)

    def _begin(self, request: web.Request, what: dict) -> web.Response:
        token = f"t{len(self.waiting) + 1}"
        self.waiting[token] = what
        return web.Response(headers={"Location": f"{self.base}/whole/{token}"})

    async def whole(self, request: web.Request) -> web.Response:
        """The second half of a resumable upload: the file itself, sent to the place the first half answered with."""
        what = self.waiting.pop(request.match_info["token"])
        data = await request.read()
        assert int(request.headers["Content-Length"]) == len(data)
        self.seen["write"] += 1
        if "id" in what:
            self.files[what["id"]]["data"] = data
            return web.json_response({"id": what["id"]})
        return web.json_response({"id": self.put(what["parents"][0], what["name"], data)})

    async def upload(self, request: web.Request) -> web.Response:
        self._allowed(request)
        self.seen["write"] += 1
        if request.query.get("uploadType") == "resumable":
            return self._begin(request, await request.json())
        assert request.query.get("uploadType") == "multipart"
        reader = await request.multipart()
        about = json.loads(await (await reader.next()).text())
        data = bytes(await (await reader.next()).read())
        return web.json_response({"id": self.put(about["parents"][0], about["name"], data)})

    async def replace(self, request: web.Request) -> web.Response:
        self._allowed(request)
        if request.query.get("uploadType") == "resumable":
            return self._begin(request, {"id": request.match_info["id"]})
        self.seen["write"] += 1
        self.files[request.match_info["id"]]["data"] = await request.read()
        return web.json_response({"id": request.match_info["id"]})

    def named(self, name: str) -> list[dict]:
        return [f for f in self.files.values() if f["name"] == name]


@pytest.fixture
async def pretend():
    drive = PretendDrive()
    server = TestServer(drive.app)
    await server.start_server()
    drive.base = str(server.make_url("")).rstrip("/")
    yield drive
    await server.close()


def device(tmp_path: Path, pretend: PretendDrive, name: str = "laptop", signed_in: bool = True) -> cloud.Orders:
    """One device's side: its own sign-in files, the same Drive."""
    home = tmp_path / name
    home.mkdir(exist_ok=True)
    if signed_in:
        (home / "rclone.conf").write_text('[drive]\ntype = drive\ntoken = {"access_token": "old", "refresh_token": "kept"}\n', encoding="utf-8")
        (home / "client").write_text(json.dumps({"id": "c.apps.googleusercontent.com", "secret": "s" * 20}), encoding="utf-8")
    drive = cloud.Drive(home / "rclone.conf", home / "client", {"token": pretend.base + "/token", "files": pretend.base + "/files"}, pretend.base + "/upload")
    return cloud.Orders(drive, lambda: "Autocue")


def shoots(tmp_path: Path, pretend: PretendDrive, name: str = "tablet") -> cloud.CloudShoots:
    """One device's side of the recordings in the cloud."""
    return cloud.CloudShoots(device(tmp_path, pretend, name).drive, lambda: "Autocue")


STAMP = "2026-12-27_10-00-00"


def recording(tmp_path: Path, stamp: str = STAMP, sound: bytes = b"RIFF" + b"\x01" * 3000) -> tuple[dict, dict[str, Path]]:
    """A recording as the prompter lists one that isn't edited yet, with where its files are."""
    folder = tmp_path / "recordings"
    (folder / f"audio_{stamp}").mkdir(parents=True, exist_ok=True)
    files = {f"lines_{stamp}.jsonl": b'{"line": 1}\n', f"audio_{stamp}/take_001.wav": sound, f"session_{stamp}.json": b'{"name": "Intro", "takes": 1}'}
    for inside, data in files.items():
        (folder / inside).write_bytes(data)
    entry = {"stamp": stamp, "name": "Intro", "takes": 1, "for": {"project": "s1", "part": "p1", "project_name": "Potato history", "part_name": "Intro"},
             "number": 1, "files": [{"path": inside, "size": len(data)} for inside, data in files.items()]}
    return entry, {inside: folder / inside for inside in files}


SHARED = {"version": 1, "projects": [{"id": "s1", "name": "Potato history"}], "windows": [], "recordings": {}, "changed": {"project/s1": 5}}


class TestADevicesFileInTheCloud:
    async def test_the_first_look_makes_the_folders_and_puts_this_devices_file_up(self, tmp_path, pretend):
        """Verify a device's first exchange makes Autocue/Studio/Devices and its own file there, and reads nobody else's."""
        laptop = device(tmp_path, pretend)
        assert await laptop.exchange("laptop-1", "My laptop", SHARED) == []
        assert [f["name"] for f in sorted(pretend.files.values(), key=lambda f: f["made"])] == ["Autocue", "Studio", "Devices", "laptop-1.json"]
        up = json.loads(pretend.named("laptop-1.json")[0]["data"])
        assert up["format"] == "studio-device" and up["device"] == "laptop-1" and up["name"] == "My laptop" and up["shared"] == SHARED
        assert laptop.state()["signedIn"] and laptop.state()["at"] > 0 and laptop.state()["problem"] == ""
        assert laptop.state()["folder"] == "Autocue/Studio"

    async def test_a_second_device_reads_the_first_and_the_first_then_reads_it(self, tmp_path, pretend):
        """Verify two devices signed in to one Drive each get what the other put up, and neither writes the other's file."""
        laptop, tablet = device(tmp_path, pretend, "laptop"), device(tmp_path, pretend, "tablet")
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        theirs = {**SHARED, "projects": SHARED["projects"] + [{"id": "s2", "name": "Bike review"}]}
        got = await tablet.exchange("tablet-1", "My iPad", theirs)
        assert [(o["device"], o["name"], o["shared"]) for o in got] == [("laptop-1", "My laptop", SHARED)]
        back = await laptop.exchange("laptop-1", "My laptop", SHARED)
        assert [(o["device"], o["shared"]) for o in back] == [("tablet-1", theirs)]
        assert len(pretend.named("Devices")) == 1 and len(pretend.named("laptop-1.json")) == 1 and len(pretend.named("tablet-1.json")) == 1
        assert json.loads(pretend.named("laptop-1.json")[0]["data"])["shared"] == SHARED

    async def test_nothing_is_sent_or_fetched_again_while_nothing_has_changed(self, tmp_path, pretend):
        """Verify a look with nothing new only lists the folder: no upload, no download."""
        laptop, tablet = device(tmp_path, pretend, "laptop"), device(tmp_path, pretend, "tablet")
        await tablet.exchange("tablet-1", "My iPad", SHARED)
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        before = dict(pretend.seen)
        assert len(await laptop.exchange("laptop-1", "My laptop", SHARED)) == 1
        assert {k: pretend.seen[k] - before[k] for k in before} == {"token": 0, "list": 1, "read": 0, "write": 0, "made": 0}

    async def test_a_change_here_replaces_this_devices_file_and_a_change_there_is_read(self, tmp_path, pretend):
        """Verify a changed list is put in the same file (never a second one), and the other device reads the new one."""
        laptop, tablet = device(tmp_path, pretend, "laptop"), device(tmp_path, pretend, "tablet")
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        await tablet.exchange("tablet-1", "My iPad", SHARED)
        newer = {**SHARED, "changed": {"project/s1": 9}}
        await laptop.exchange("laptop-1", "My laptop", newer)
        assert len(pretend.named("laptop-1.json")) == 1
        assert (await tablet.exchange("tablet-1", "My iPad", SHARED))[0]["shared"] == newer

    async def test_its_file_is_put_back_if_it_was_taken_out_of_the_drive(self, tmp_path, pretend):
        """Verify a device whose file is gone from the Drive puts it up again though its list hasn't changed."""
        laptop = device(tmp_path, pretend)
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        del pretend.files[pretend.named("laptop-1.json")[0]["id"]]
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        assert len(pretend.named("laptop-1.json")) == 1


class TestWhatIsLeftAlone:
    async def test_files_that_are_no_devices_are_not_read(self, tmp_path, pretend):
        """Verify a file that isn't a device's (another name, not JSON, another format, far too big) is passed over."""
        laptop = device(tmp_path, pretend)
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        folder = pretend.named("Devices")[0]["id"]
        pretend.put(folder, "notes.txt", b"hello")
        pretend.put(folder, "not json.json", b"{")
        pretend.put(folder, "broken.json", b"{")
        pretend.put(folder, "other.json", json.dumps({"format": "something else", "shared": {}}).encode())
        pretend.put(folder, "list.json", json.dumps([1, 2]).encode())
        pretend.put(folder, "huge.json", b" " * (cloud.MOST + 1))
        pretend.put(folder, "sub", None)
        assert await laptop.exchange("laptop-1", "My laptop", SHARED) == []

    async def test_of_two_files_of_one_device_the_older_counts(self, tmp_path, pretend):
        """Verify a second file of the same name (two sign-ups at one moment) is not read as another device."""
        laptop = device(tmp_path, pretend)
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        folder = pretend.named("Devices")[0]["id"]
        for n in (1, 2):
            pretend.put(folder, "tablet-1.json", json.dumps({"format": "studio-device", "name": f"iPad {n}", "shared": {"version": n}}).encode())
        assert [(o["name"], o["shared"]) for o in await laptop.exchange("laptop-1", "My laptop", SHARED)] == [("iPad 1", {"version": 1})]

    async def test_of_two_folders_of_one_name_the_older_is_used(self, tmp_path, pretend):
        """Verify that where the Drive has two Devices folders, every device uses the one made first."""
        laptop, tablet = device(tmp_path, pretend, "laptop"), device(tmp_path, pretend, "tablet")
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        first = pretend.named("Devices")[0]
        pretend.put(first["parent"], "Devices", None)
        await tablet.exchange("tablet-1", "My iPad", SHARED)
        assert pretend.named("tablet-1.json")[0]["parent"] == first["id"]

    @pytest.mark.parametrize("name", ["", "../up", "a/b", "has space", "x" * 65, ".hidden"])
    async def test_a_device_name_that_could_reach_elsewhere_is_refused(self, tmp_path, pretend, name):
        """Verify a device's name is only ever letters, figures, - and _, so its file is in the folder and nowhere else."""
        laptop = device(tmp_path, pretend)
        with pytest.raises(cloud.CloudError):
            await laptop.exchange(name, "x", SHARED)
        assert not pretend.files


class TestWhenItCantBeDone:
    async def test_not_signed_in_says_so_and_asks_google_nothing(self, tmp_path, pretend):
        """Verify a device with no sign-in is told so, and nothing is asked of Google."""
        laptop = device(tmp_path, pretend, signed_in=False)
        with pytest.raises(cloud.CloudError, match="Not signed in"):
            await laptop.exchange("laptop-1", "My laptop", SHARED)
        assert pretend.seen["token"] == 0 and not laptop.state()["signedIn"] and "Not signed in" in laptop.state()["problem"]

    async def test_a_sign_in_google_no_longer_takes_says_to_sign_in_again(self, tmp_path, pretend):
        """Verify a sign-in that Google has ended gives words that say to sign in again."""
        pretend.refuse = True
        laptop = device(tmp_path, pretend)
        with pytest.raises(cloud.CloudError, match="Sign in to Google Drive again"):
            await laptop.exchange("laptop-1", "My laptop", SHARED)

    async def test_no_internet_says_so_and_the_next_look_works(self, tmp_path, pretend):
        """Verify a Drive that can't be reached gives a reason, keeps the last good time, and is tried afresh next time."""
        laptop = device(tmp_path, pretend)
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        was, good = laptop.at, dict(laptop.drive.urls)
        laptop.drive.urls = {**good, "files": "http://127.0.0.1:9/files"}
        with pytest.raises(cloud.CloudError, match="couldn't be reached"):
            await laptop.exchange("laptop-1", "My laptop", SHARED)
        assert laptop.at == was and laptop.state()["problem"]
        laptop.drive.urls = good
        assert await laptop.exchange("laptop-1", "My laptop", SHARED) == [] and laptop.state()["problem"] == ""

    async def test_a_pass_that_ran_out_is_asked_for_again(self, tmp_path, pretend):
        """Verify that when Google's short pass has run out, a new one is fetched with the kept sign-in."""
        laptop = device(tmp_path, pretend)
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        laptop.drive._access = (laptop.drive._access[0], 0.0, laptop.drive._access[2])
        await laptop.exchange("laptop-1", "My laptop", SHARED)
        assert pretend.seen["token"] == 2


@pytest.fixture
async def prompter(tmp_path, pretend):
    """The prompter's own server, with its cloud pointed at the stand-in Drive."""
    web_server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"))
    web_server.cloud = device(tmp_path, pretend)
    web_server.cloud_shoots = cloud.CloudShoots(web_server.cloud.drive, lambda: "Autocue")
    client = TestClient(TestServer(web_server.app, host="127.0.0.1"))
    await client.start_server()
    client.web = web_server
    yield client
    await client.close()


HERE = {"Host": "127.0.0.1"}


class TestStudioAsksThePrompter:
    async def test_studio_on_this_computer_gets_the_other_devices(self, prompter, tmp_path, pretend):
        """Verify POST /cloud/orders puts this device's list up and answers with the others' and how it went."""
        await device(tmp_path, pretend, "tablet").exchange("tablet-1", "My iPad", SHARED)
        r = await prompter.post("/cloud/orders", json={"device": "laptop-1", "name": "My laptop", "shared": SHARED}, headers=HERE)
        said = await r.json()
        assert r.status == 200 and [o["device"] for o in said["others"]] == ["tablet-1"]
        assert said["signedIn"] and said["at"] > 0 and said["problem"] == "" and len(pretend.named("laptop-1.json")) == 1

    @pytest.mark.parametrize("headers", [{"Origin": "http://127.0.0.1:8070"}, {"Host": "evil.example"}])
    async def test_a_web_page_cannot_ask(self, prompter, pretend, headers):
        """Verify only Studio on this computer may ask: a page in a browser, or a name that isn't this computer's, is refused."""
        r = await prompter.post("/cloud/orders", json={"device": "laptop-1", "name": "x", "shared": SHARED}, headers=headers)
        assert r.status in (401, 403) and not pretend.files

    @pytest.mark.parametrize("body", [{}, {"device": "laptop-1"}, {"device": 5, "shared": {}}, {"device": "laptop-1", "shared": []}, []])
    async def test_nonsense_is_refused(self, prompter, pretend, body):
        """Verify a body without a device and what it knows is refused before Google is asked anything."""
        r = await prompter.post("/cloud/orders", json=body, headers=HERE)
        assert r.status == 400 and not pretend.files

    async def test_not_signed_in_is_said_in_words(self, prompter, tmp_path, pretend):
        """Verify a prompter with no Drive sign-in answers 409 with the reason, and GET /cloud says the same."""
        prompter.web.cloud = device(tmp_path, pretend, "bare", signed_in=False)
        r = await prompter.post("/cloud/orders", json={"device": "laptop-1", "name": "x", "shared": SHARED}, headers=HERE)
        said = await r.json()
        assert r.status == 409 and "Not signed in" in said["error"] and said["signedIn"] is False
        state = await (await prompter.get("/cloud", headers=HERE)).json()
        assert state["signedIn"] is False and "Not signed in" in state["problem"] and state["folder"] == "Autocue/Studio"


def given(tmp_path: Path, name: str, text: str, project: str = "s1", at: float | None = None) -> tuple[str, str, Path]:
    """A saved script on a device, as scripts_to_give is told of it."""
    path = tmp_path / "saved" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if at is not None:
        os.utime(path, (at, at))
    return project, name, path


def theirs(name: str, text: str, changed: int = 2_000_000_000_000, project: str = "s1") -> list[dict]:
    """What another device's file says of one script."""
    return [{"device": "tablet-1", "scripts": [{"project": project, "name": name, "text": text, "changed": changed}]}]


class TestScriptsToGive:
    def test_a_script_is_given_with_its_words_and_when_it_changed(self, tmp_path):
        """Verify a device's script is carried with its project, name, text and the time it last changed."""
        said = cloud.scripts_to_give([given(tmp_path, "Intro.md", "Hello potatoes", at=1_700_000_000)])
        assert said == [{"project": "s1", "name": "Intro.md", "text": "Hello potatoes", "changed": 1_700_000_000_000, "base": ""}]

    def test_the_order_does_not_change_by_itself(self, tmp_path):
        """Verify the same scripts give the same list whatever order they were found in, so nothing is sent twice."""
        a, b = given(tmp_path, "B.md", "b"), given(tmp_path, "A.md", "a")
        assert cloud.scripts_to_give([a, b]) == cloud.scripts_to_give([b, a])

    def test_one_too_long_or_unreadable_is_left_out(self, tmp_path):
        """Verify a script that is too long, isn't text, or has gone is left out and the others still go."""
        long = given(tmp_path, "Long.md", "x" * (cloud.SCRIPT_MOST + 1))
        odd = given(tmp_path, "Odd.md", "")
        odd[2].write_bytes(b"\xff\xfe\x00nonsense\xff")
        gone = ("s1", "Gone.md", tmp_path / "saved" / "Gone.md")
        assert [s["name"] for s in cloud.scripts_to_give([long, odd, gone, given(tmp_path, "Fine.md", "fine")])] == ["Fine.md"]

    def test_all_of_them_together_stay_under_the_most(self, tmp_path, monkeypatch):
        """Verify that once a device's scripts would be too much for its file, the rest are left out."""
        monkeypatch.setattr(cloud, "SCRIPTS_MOST", 10)
        said = cloud.scripts_to_give([given(tmp_path, "A.md", "123456"), given(tmp_path, "B.md", "123456"), given(tmp_path, "C.md", "12")])
        assert [s["name"] for s in said] == ["A.md", "C.md"]

    @pytest.mark.parametrize("name", ["../up.md", "/abs.md", "a//b.md", "con:trol.md", "notes.exe", "x\\y.md", " lead.md", ""])
    def test_a_name_that_could_reach_elsewhere_is_not_a_script(self, name):
        """Verify only a plain script name under the saved scripts counts: nothing that leaves the folder, and only .md or .txt."""
        assert cloud.script_name(name) is None

    def test_a_script_in_a_folder_keeps_its_folder(self):
        """Verify a script in a folder of the saved scripts is known by its folder and name."""
        assert cloud.script_name("Potato history/Intro.md") == "Potato history/Intro.md" and cloud.script_name("Notes.TXT") == "Notes.TXT"


class TestTakingScripts:
    def test_a_script_that_is_not_here_comes_in(self, tmp_path):
        """Verify another device's script is written under the saved scripts, and is said to be new."""
        marks: dict[str, str] = {}
        wrote = cloud.take_scripts(theirs("Potato history/Intro.md", "Hello"), tmp_path, marks, lambda sid: sid == "s1")
        target = tmp_path / "Potato history" / "Intro.md"
        assert wrote == [("s1", target, True)] and target.read_text(encoding="utf-8") == "Hello" and "Potato history/Intro.md" in marks

    def test_a_project_this_prompter_does_not_have_waits(self, tmp_path):
        """Verify a script of a project Studio hasn't told this prompter of is not written yet."""
        assert cloud.take_scripts(theirs("Intro.md", "Hello"), tmp_path, {}, lambda sid: False) == [] and not list(tmp_path.iterdir())

    def test_one_that_is_the_same_is_left_and_remembered(self, tmp_path):
        """Verify a script with the same words here is not written again, and is remembered as agreed."""
        _, _, path = given(tmp_path, "Intro.md", "Hello")
        marks: dict[str, str] = {}
        assert cloud.take_scripts(theirs("Intro.md", "Hello"), path.parent, marks, lambda sid: True) == [] and marks

    def test_one_that_came_and_was_not_touched_is_brought_up_to_date(self, tmp_path):
        """Verify a script that came from the cloud and wasn't changed here takes the other device's newer words."""
        marks: dict[str, str] = {}
        cloud.take_scripts(theirs("Intro.md", "Hello", 1_000), tmp_path, marks, lambda sid: True)
        os.utime(tmp_path / "Intro.md", (1_700_000_000, 1_700_000_000))
        wrote = cloud.take_scripts(theirs("Intro.md", "Hello again"), tmp_path, marks, lambda sid: True)
        assert wrote == [("s1", tmp_path / "Intro.md", False)] and (tmp_path / "Intro.md").read_text(encoding="utf-8") == "Hello again"

    def test_one_changed_here_is_never_replaced(self, tmp_path):
        """Verify a script changed here since it came keeps this device's words, whatever the other device says."""
        marks: dict[str, str] = {}
        cloud.take_scripts(theirs("Intro.md", "Hello", 1_000), tmp_path, marks, lambda sid: True)
        (tmp_path / "Intro.md").write_text("My own words", encoding="utf-8")
        assert cloud.take_scripts(theirs("Intro.md", "Hello again"), tmp_path, marks, lambda sid: True) == []
        assert (tmp_path / "Intro.md").read_text(encoding="utf-8") == "My own words"

    def test_a_change_made_on_top_of_what_is_here_comes_in(self, tmp_path):
        """Verify the device that wrote a script takes another device's change to it, made on top of its own words."""
        _, _, path = given(tmp_path, "Intro.md", "Hello", at=1_900_000_000)
        change = theirs("Intro.md", "Hello, and more", 1_000)
        change[0]["scripts"][0]["base"] = hashlib.sha256(b"Hello").hexdigest()
        marks: dict[str, str] = {}
        assert len(cloud.take_scripts(change, path.parent, marks, lambda sid: True)) == 1
        assert path.read_text(encoding="utf-8") == "Hello, and more"
        assert cloud.scripts_to_give([("s1", "Intro.md", path)], marks)[0]["base"] == hashlib.sha256(b"Hello, and more").hexdigest()

    def test_one_changed_on_both_devices_stays_as_it_is_on_each(self, tmp_path):
        """Verify that when both devices changed a script from the same words, neither one's words are replaced."""
        marks: dict[str, str] = {}
        cloud.take_scripts(theirs("Intro.md", "Hello", 1_000), tmp_path, marks, lambda sid: True)
        (tmp_path / "Intro.md").write_text("Hello from here", encoding="utf-8")
        change = theirs("Intro.md", "Hello from there")
        change[0]["scripts"][0]["base"] = hashlib.sha256(b"Hello").hexdigest()
        assert cloud.take_scripts(change, tmp_path, marks, lambda sid: True) == []
        assert (tmp_path / "Intro.md").read_text(encoding="utf-8") == "Hello from here"

    def test_one_that_was_here_before_and_says_something_else_is_left(self, tmp_path):
        """Verify two devices' different scripts of one name each keep their own: nothing was ever agreed."""
        _, _, path = given(tmp_path, "Intro.md", "Mine")
        assert cloud.take_scripts(theirs("Intro.md", "Theirs"), path.parent, {}, lambda sid: True) == []
        assert path.read_text(encoding="utf-8") == "Mine"

    def test_an_older_one_does_not_replace_ours(self, tmp_path):
        """Verify the other device's older words don't replace the newer ones that are here."""
        marks: dict[str, str] = {}
        cloud.take_scripts(theirs("Intro.md", "Newer", 5_000), tmp_path, marks, lambda sid: True)
        assert cloud.take_scripts(theirs("Intro.md", "Older", 1_000), tmp_path, marks, lambda sid: True) == []
        assert (tmp_path / "Intro.md").read_text(encoding="utf-8") == "Newer"

    def test_one_taken_out_here_is_not_put_back(self, tmp_path):
        """Verify a script deleted here doesn't come back as it was, and does come back once it changes elsewhere."""
        marks: dict[str, str] = {}
        cloud.take_scripts(theirs("Intro.md", "Hello"), tmp_path, marks, lambda sid: True)
        (tmp_path / "Intro.md").unlink()
        assert cloud.take_scripts(theirs("Intro.md", "Hello"), tmp_path, marks, lambda sid: True) == []
        assert len(cloud.take_scripts(theirs("Intro.md", "Hello, changed"), tmp_path, marks, lambda sid: True)) == 1

    def test_of_two_devices_the_newer_words_count(self, tmp_path):
        """Verify that when two other devices carry one script, the one changed last is taken."""
        others = theirs("Intro.md", "Old", 1_000) + theirs("Intro.md", "New", 2_000)
        cloud.take_scripts(others, tmp_path, {}, lambda sid: True)
        assert (tmp_path / "Intro.md").read_text(encoding="utf-8") == "New"

    @pytest.mark.parametrize("script", [
        {"project": "s1", "name": "../../evil.md", "text": "x", "changed": 1},
        {"project": "s1", "name": "run.sh", "text": "x", "changed": 1},
        {"project": "s1", "name": "Intro.md", "text": 5, "changed": 1},
        {"project": 5, "name": "Intro.md", "text": "x", "changed": 1},
        {"project": "s1", "name": "Intro.md", "text": "x" * 200_001, "changed": 1},
        "nonsense",
    ])
    def test_nonsense_from_the_cloud_writes_nothing(self, tmp_path, script):
        """Verify a script entry that is malformed, too long, or names a place outside the saved scripts writes nothing."""
        inside = tmp_path / "in"
        inside.mkdir()
        assert cloud.take_scripts([{"device": "x", "scripts": [script]}, {"device": "y", "scripts": "no"}], inside, {}, lambda sid: True) == []
        assert not list(inside.iterdir()) and [p.name for p in tmp_path.iterdir()] == ["in"]


class TestScriptsBetweenTwoPrompters:
    async def test_a_script_made_on_one_device_is_in_the_project_on_the_other(self, prompter, tmp_path, pretend):
        """Verify a script in a project on the tablet arrives in the laptop's saved scripts, in the same project."""
        tablet = device(tmp_path, pretend, "tablet")
        mine = cloud.scripts_to_give([given(tmp_path, "Intro.md", "Hello potatoes")])
        await tablet.exchange("tablet-1", "My iPad", SHARED, mine)
        server = prompter.web
        server.projects.from_studio([{"id": "s1", "name": "Potato history", "parts": []}])
        r = await prompter.post("/cloud/orders", json={"device": "laptop-1", "name": "My laptop", "shared": SHARED}, headers=HERE)
        said = await r.json()
        assert r.status == 200 and said["scripts"] == 1 and "scripts" not in said["others"][0]
        here = server.saved_dir / "Intro.md"
        assert here.read_text(encoding="utf-8") == "Hello potatoes"
        assert [path for _key, path in server.projects.scripts_in(server.projects.by_studio("s1")["id"])] == [here]

    async def test_this_devices_scripts_go_up_with_its_list(self, prompter, pretend):
        """Verify the scripts of a Studio project on this device are in its file in the cloud, and scripts of no project aren't."""
        server = prompter.web
        server.projects.from_studio([{"id": "s1", "name": "Potato history", "parts": []}])
        server.saved_dir.mkdir(parents=True, exist_ok=True)
        (server.saved_dir / "Intro.md").write_text("Hello", encoding="utf-8")
        (server.saved_dir / "Loose.md").write_text("Not in a project", encoding="utf-8")
        server.projects.put_script(server._saved_ref(server.saved_dir / "Intro.md"), server.projects.by_studio("s1")["id"])
        await prompter.post("/cloud/orders", json={"device": "laptop-1", "name": "My laptop", "shared": SHARED}, headers=HERE)
        up = json.loads(pretend.named("laptop-1.json")[0]["data"])
        assert [(s["project"], s["name"], s["text"]) for s in up["scripts"]] == [("s1", "Intro.md", "Hello")]

    async def test_it_goes_there_and_back_without_being_sent_again(self, prompter, tmp_path, pretend):
        """Verify a script that came from the tablet is carried by the laptop too, and nothing is written twice."""
        tablet = device(tmp_path, pretend, "tablet")
        mine = cloud.scripts_to_give([given(tmp_path, "Intro.md", "Hello potatoes")])
        await tablet.exchange("tablet-1", "My iPad", SHARED, mine)
        prompter.web.projects.from_studio([{"id": "s1", "name": "Potato history", "parts": []}])
        body = {"device": "laptop-1", "name": "My laptop", "shared": SHARED}
        assert (await (await prompter.post("/cloud/orders", json=body, headers=HERE)).json())["scripts"] == 1
        assert (await (await prompter.post("/cloud/orders", json=body, headers=HERE)).json())["scripts"] == 0
        back = (await tablet.exchange("tablet-1", "My iPad", SHARED, mine))[0]["scripts"]
        assert [(s["name"], s["text"]) for s in back] == [("Intro.md", "Hello potatoes")]
        assert cloud.take_scripts([{"scripts": back}], tmp_path / "saved", {}, lambda sid: True) == []


class TestARecordingInTheCloud:
    async def test_it_goes_up_whole_with_what_it_is_last(self, tmp_path, pretend):
        """Verify a recording's files go into Shoots/<device>/<stamp>/ under their own places, and about.json says what it is."""
        tablet = shoots(tmp_path, pretend)
        entry, paths = recording(tmp_path)
        assert await tablet.up("tablet-1", "My iPad", [(entry, paths)]) == {}
        folder = pretend.named(STAMP)[0]
        inside = {f["name"]: f["data"] for f in pretend.files.values() if f["parent"] == folder["id"]}
        assert set(inside) == {*paths, "about.json"} and inside[f"audio_{STAMP}/take_001.wav"] == paths[f"audio_{STAMP}/take_001.wav"].read_bytes()
        about = json.loads(inside["about.json"])
        assert about["device"] == "tablet-1" and about["device_name"] == "My iPad" and about["for"]["part"] == "p1"
        assert max(pretend.files.values(), key=lambda f: f["made"])["name"] == "about.json"

    async def test_a_device_that_filmed_nothing_makes_no_folder(self, tmp_path, pretend):
        """Verify a device with no recording to send asks nothing of the Drive and leaves no folder there."""
        assert await shoots(tmp_path, pretend).up("tablet-1", "My iPad", []) == {} and not pretend.files and pretend.seen["token"] == 0

    async def test_the_screens_can_say_what_is_going_up_and_when_it_is_all_there(self, tmp_path, pretend):
        """Verify the state names the recording while it goes up, counts the ones in the cloud after, and keeps a failure's reason."""
        tablet = shoots(tmp_path, pretend)
        seen = []
        real = tablet.drive.put_file

        async def watched(*a, **k):
            seen.append(dict(tablet.state()))
            return await real(*a, **k)
        tablet.drive.put_file = watched
        assert tablet.state() == {"sending": "", "waiting": 0, "up": 0, "problem": ""}
        await tablet.up("tablet-1", "My iPad", [recording(tmp_path), recording(tmp_path, "2026-12-27_11-00-00")])
        assert seen[0]["sending"] == "Intro" and seen[0]["waiting"] == 1 and seen[-1]["waiting"] == 0
        assert tablet.state() == {"sending": "", "waiting": 0, "up": 2, "problem": ""}
        pretend.refuse, tablet.drive._access = True, None
        with pytest.raises(cloud.CloudError):
            await tablet.up("tablet-1", "My iPad", [recording(tmp_path, "2026-12-27_12-00-00")])
        assert tablet.state()["sending"] == "" and "Sign in" in tablet.state()["problem"]

    async def test_it_is_not_sent_twice(self, tmp_path, pretend):
        """Verify a recording that is up as it is here is not sent again, by this run or after a restart."""
        entry, paths = recording(tmp_path)
        tablet = shoots(tmp_path, pretend)
        await tablet.up("tablet-1", "My iPad", [(entry, paths)])
        wrote = pretend.seen["write"]
        await tablet.up("tablet-1", "My iPad", [(entry, paths)])
        await shoots(tmp_path, pretend).up("tablet-1", "My iPad", [(entry, paths)])
        assert pretend.seen["write"] == wrote + 1 and len(pretend.named("about.json")) == 1      # only what it is, again, after the restart

    async def test_one_that_grew_is_brought_up_to_date_in_place(self, tmp_path, pretend):
        """Verify a file that changed here replaces its own copy in the cloud, and no second one is made."""
        tablet = shoots(tmp_path, pretend)
        await tablet.up("tablet-1", "My iPad", [recording(tmp_path)])
        entry, paths = recording(tmp_path, sound=b"RIFF" + b"\x02" * 5000)
        await tablet.up("tablet-1", "My iPad", [(entry, paths)])
        sound = pretend.named(f"audio_{STAMP}/take_001.wav")
        assert len(sound) == 1 and len(sound[0]["data"]) == 5004

    async def test_another_device_sees_it_only_once_it_is_whole(self, tmp_path, pretend):
        """Verify the laptop lists the tablet's recording with its files once about.json is there, and not before."""
        tablet, laptop = shoots(tmp_path, pretend), shoots(tmp_path, pretend, "laptop")
        entry, paths = recording(tmp_path)
        await tablet.up("tablet-1", "My iPad", [(entry, paths)])
        seen = await laptop.there("laptop-1")
        assert [(r["stamp"], r["name"], r["device_name"], r["bytes"]) for r in seen] == [(STAMP, "Intro", "My iPad", sum(f["size"] for f in entry["files"]))]
        assert laptop.file(STAMP, f"session_{STAMP}.json") and laptop.file(STAMP, "about.json") is None and laptop.file(STAMP, "../x") is None
        about = pretend.named("about.json")[0]
        del pretend.files[about["id"]]
        assert await laptop.there("laptop-1") == []

    async def test_a_device_does_not_list_its_own(self, tmp_path, pretend):
        """Verify the device that filmed a recording isn't offered it back."""
        tablet = shoots(tmp_path, pretend)
        await tablet.up("tablet-1", "My iPad", [recording(tmp_path)])
        assert await tablet.there("tablet-1") == []

    async def test_one_with_a_file_missing_or_cut_short_is_not_listed(self, tmp_path, pretend):
        """Verify a recording whose file in the cloud isn't the size it should be is left until it is."""
        tablet, laptop = shoots(tmp_path, pretend), shoots(tmp_path, pretend, "laptop")
        await tablet.up("tablet-1", "My iPad", [recording(tmp_path)])
        pretend.named(f"audio_{STAMP}/take_001.wav")[0]["data"] = b"RIFF"
        assert await laptop.there("laptop-1") == []

    async def test_taking_it_over_leaves_word_and_it_is_not_sent_again(self, tmp_path, pretend):
        """Verify the device that takes a recording over leaves word, the one that filmed it is told, and nothing is deleted."""
        tablet, laptop = shoots(tmp_path, pretend), shoots(tmp_path, pretend, "laptop")
        entry, paths = recording(tmp_path)
        await tablet.up("tablet-1", "My iPad", [(entry, paths)])
        await laptop.there("laptop-1")
        files = len(pretend.files)
        assert await laptop.taken(STAMP, "My laptop") and await laptop.taken(STAMP, "My laptop")
        assert len(pretend.files) == files + 1 and len(pretend.named(f"taken-{STAMP}.json")) == 1
        assert await tablet.up("tablet-1", "My iPad", [(entry, paths)]) == {STAMP: "My laptop"}
        assert (await laptop.there("laptop-1"))[0]["taken_by"] == {"name": "My laptop"}
        assert not await laptop.taken("2020-01-01_00-00-00", "My laptop")

    async def test_not_signed_in_says_so(self, tmp_path, pretend):
        """Verify a device with no sign-in is told so when it lists or sends recordings."""
        drive = device(tmp_path, pretend, "nobody", signed_in=False).drive
        with pytest.raises(cloud.CloudError, match="Not signed in"):
            await cloud.CloudShoots(drive, lambda: "Autocue").there("x")

    async def test_folders_that_are_not_ours_are_passed_over(self, tmp_path, pretend):
        """Verify folders in Shoots that aren't a device's or a recording's, and an about.json that isn't ours, are passed over."""
        tablet, laptop = shoots(tmp_path, pretend), shoots(tmp_path, pretend, "laptop")
        await tablet.up("tablet-1", "My iPad", [recording(tmp_path)])
        top, mine = pretend.named("Shoots")[0]["id"], pretend.named("tablet-1")[0]["id"]
        pretend.put(top, "has space")
        odd = pretend.put(mine, "2026-12-27_11-00-00")
        pretend.put(odd, "about.json", b"not json")
        pretend.put(mine, "Holiday")
        assert [r["stamp"] for r in await laptop.there("laptop-1")] == [STAMP]


class TestTakingOverFromTheCloud:
    async def test_the_prompter_answers_for_the_cloud_as_another_machine_would(self, prompter, tmp_path, pretend):
        """Verify /cloud/handover lists the other device's recording, a file of it comes through whole, and a break is carried on from."""
        entry, paths = recording(tmp_path)
        await shoots(tmp_path, pretend).up("tablet-1", "My iPad", [(entry, paths)])
        said = await (await prompter.get("/cloud/handover", headers=HERE)).json()
        assert said["sessions"] == [] and [r["stamp"] for r in said["raw"]] == [STAMP]
        wav = f"audio_{STAMP}/take_001.wav"
        r = await prompter.get("/cloud/handover/file", params={"raw": STAMP, "path": wav}, headers=HERE)
        assert r.status == 200 and await r.read() == paths[wav].read_bytes()
        r = await prompter.get("/cloud/handover/file", params={"raw": STAMP, "path": wav}, headers={**HERE, "Range": "bytes=3000-"})
        assert r.status == 206 and await r.read() == paths[wav].read_bytes()[3000:]
        assert (await prompter.get("/cloud/handover/file", params={"raw": STAMP, "path": "about.json"}, headers=HERE)).status == 404
        r = await prompter.post("/cloud/handover/taken", json={"stamp": STAMP}, headers=HERE)
        assert r.status == 200 and len(pretend.named(f"taken-{STAMP}.json")) == 1

    @pytest.mark.parametrize("path", ["/cloud/handover", "/cloud/handover/file?raw=x&path=y"])
    async def test_a_web_page_cannot_ask(self, prompter, path):
        """Verify only this computer itself reads the cloud through the prompter: a page in a browser is refused."""
        assert (await prompter.get(path, headers={"Origin": "http://evil.example"})).status in (401, 403)
        assert (await prompter.post("/cloud/handover/taken", json={"stamp": STAMP}, headers={"Host": "evil.example"})).status in (401, 403)

    async def test_the_cloud_is_offered_to_fetch_from_only_while_it_is_on(self, prompter, monkeypatch):
        """Verify "Your Google Drive" is among the places to fetch from once Studio keeps the projects in the cloud, and not before."""
        monkeypatch.setattr("autocue.server.fetching_others", lambda: [])
        assert (await (await prompter.get("/fetch/others", headers=HERE)).json())["others"] == []
        await prompter.post("/cloud/orders", json={"device": "laptop-1", "name": "My laptop", "shared": SHARED}, headers=HERE)
        assert (await (await prompter.get("/fetch/others", headers=HERE)).json())["others"] == [{"address": "cloud", "name": "Your Google Drive", "kind": "cloud"}]

    async def test_what_is_there_names_the_project_and_counts_it(self, prompter, tmp_path, pretend):
        """Verify asking what the cloud has to fetch gives the project the recording was filmed for, as for another machine."""
        await shoots(tmp_path, pretend).up("tablet-1", "My iPad", [recording(tmp_path)])
        said = await (await prompter.get("/fetch/there", params={"from": "cloud"}, headers=HERE)).json()
        assert said.get("from") == "cloud", said
        assert said["projects"] == [{"id": "s1", "name": "Potato history", "finished": 0, "unfinished": 1}]
