"""
The projects kept in the person's own cloud (cloud.py): each device puts up one small file of what it knows, reads the
other devices', and never writes over another's. Tried against a stand-in for Google Drive's web API.
"""

import hashlib
import json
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
        return web.Response(body=self.files[request.match_info["id"]]["data"])

    async def upload(self, request: web.Request) -> web.Response:
        self._allowed(request)
        self.seen["write"] += 1
        assert request.query.get("uploadType") == "multipart"
        reader = await request.multipart()
        about = json.loads(await (await reader.next()).text())
        data = bytes(await (await reader.next()).read())
        return web.json_response({"id": self.put(about["parents"][0], about["name"], data)})

    async def replace(self, request: web.Request) -> web.Response:
        self._allowed(request)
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
