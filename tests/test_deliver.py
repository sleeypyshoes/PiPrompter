"""Recordings sent on to Google Drive: the sign-in by code, and the deliver stage (rclone and Google stood in for)."""

import asyncio
import json
import re
import stat
import sys
from pathlib import Path

import pytest
from aiohttp import web

from autocue import deliver
from autocue.deliver import Delivery
from autocue.pipeline import Pipeline, Skip

STAMP = "2026-12-04_10-00-00"

# A stand-in for rclone: copies into a folder beside it, logs as rclone does, and keeps what it was asked
FAKE_RCLONE = r'''
import json, shutil, sys, fnmatch
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
with open(here / "calls.jsonl", "a") as f:
    f.write(json.dumps(args) + "\n")
if (here / "fail").exists():
    print(json.dumps({"level": "error", "msg": "couldn't list directory: quota exceeded"}), file=sys.stderr)
    sys.exit(3)
config = args[args.index("--config") + 1]
assert "refresh_token" in Path(config).read_text()
if "lsjson" in args:
    remote = args[-1].split(":", 1)[1]
    print(json.dumps([{"Name": p.name, "ID": "id-of-" + p.name, "IsDir": True} for p in (here / "drive" / remote).iterdir()]))
    sys.exit(0)
source, target = Path(args[args.index("copy") + 1]), here / "drive" / args[args.index("copy") + 2].split(":", 1)[1]
skip = [args[i + 1] for i, a in enumerate(args) if a == "--exclude"]
only = [args[i + 1] for i, a in enumerate(args) if a == "--include"]     # as rclone has it: named from the top, and nothing else
done = 0
for path in sorted(source.rglob("*")):
    rel = path.relative_to(source).as_posix()
    if path.is_dir() or any(fnmatch.fnmatch("/" + rel if s[0] == "/" else rel, s) or (s.endswith("/**") and rel.startswith(s[:-2])) for s in skip):
        continue
    if only and "/" + rel not in only:
        continue
    (target / rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, target / rel)
    done += path.stat().st_size
    print(json.dumps({"level": "notice", "msg": "stats", "stats": {"bytes": done}}), file=sys.stderr, flush=True)
'''


@pytest.fixture
def rig(tmp_path):
    media = tmp_path / "media"
    session = media / "sessions" / "2026-12-04 1000 Camera review"
    for rel, size in (("Camera review - Synced.xml", 500), ("Audio/run_01.wav", 9000), ("Session/run_01.wav", 9000), ("Session/clean_run_01.wav", 9), ("Session/enhanced_run_01.wav", 9),
                      ("Session/lines.jsonl", 100), ("shoot.json.lock", 0)):
        (session / rel).parent.mkdir(parents=True, exist_ok=True)
        (session / rel).write_bytes(bytes(size))
    footage = media / f"footage_{STAMP}"
    for rel, size in (("C0050.MP4", 50_000), ("C0050M01.XML", 200), ("Proxy/C0050S03.MP4", 4000)):
        (footage / rel).parent.mkdir(parents=True, exist_ok=True)
        (footage / rel).write_bytes(bytes(size))
    tool = tmp_path / "tool"
    tool.mkdir()
    (tool / "rclone.py").write_text(FAKE_RCLONE, encoding="utf-8")
    queue = Pipeline(media)
    queue.poll = 0.01
    queue.sync([{"stamp": STAMP, "name": "Camera review"}])
    queue.jobs[STAMP]["facts"]["session"] = str(session)
    delivery = Delivery(queue, lambda stamp: media / f"footage_{stamp}", None, tmp_path / "rclone.conf",
                        tmp_path / "client.json", [sys.executable, str(tool / "rclone.py")])

    async def online():
        return True
    delivery.online = online
    delivery.configure({"destination": "drive"})
    return delivery, queue, tool, tmp_path


def signed_in(delivery):
    delivery.save_client("123-abc.apps.googleusercontent.com", "GOCSPX-secret-secret")
    delivery._write_config(delivery._client(), {"access_token": "at", "refresh_token": "rt", "expires_in": 3600})


class TestSettings:
    def test_the_state_never_has_the_secret_or_the_sign_in(self, rig):
        delivery, queue, tool, tmp = rig
        assert delivery.state()["clientSaved"] is False and delivery.state()["signedIn"] is False
        signed_in(delivery)
        state = delivery.state()
        assert state["clientSaved"] is True and state["signedIn"] is True and state["rclone"] is True
        assert "secret" not in json.dumps(state) and '"rt"' not in json.dumps(state)
        if not sys.platform.startswith("win"):
            assert stat.S_IMODE((tmp / "rclone.conf").stat().st_mode) == 0o600
            assert stat.S_IMODE((tmp / "client.json").stat().st_mode) == 0o600
        conf = (tmp / "rclone.conf").read_text()
        assert "scope = drive.file" in conf and "client_id = 123-abc.apps.googleusercontent.com" in conf
        delivery.sign_out()
        assert delivery.state()["signedIn"] is False and delivery.state()["clientSaved"] is True

    def test_a_client_that_is_not_one_is_refused(self, rig):
        with pytest.raises(ValueError):
            rig[0].save_client("me@gmail.com", "hunter2hunter2")

    def test_sending_follows_the_edit_by_itself_only_with_somewhere_to_send(self, rig):
        delivery, queue, tool, tmp = rig
        assert queue.auto == {"deliver"}
        delivery.configure({"destination": "none"})
        assert queue.auto == set()
        delivery.configure({"destination": "drive", "auto": False, "folder": "Clients/ACME: shoots", "by_script": False})
        assert queue.auto == set() and delivery.settings["folder"] == "Clients/ACME shoots"
        assert delivery.remote({"name": "x"}, Path("2026-12-04 1000 Camera review")) == "Clients/ACME shoots/2026-12-04 1000 Camera review"


class TestSignIn:
    async def test_a_code_is_shown_and_the_sign_in_kept_once_it_is_typed(self, rig, monkeypatch, aiohttp_server=None):
        delivery, queue, tool, tmp = rig
        polls = []

        async def device(request):
            data = await request.post()
            assert data["scope"] == deliver.SCOPE and data["client_id"].endswith("googleusercontent.com")
            return web.json_response({"device_code": "dev-1", "user_code": "ABCD-EFGH", "verification_url": "https://www.google.com/device",
                                      "expires_in": 1800, "interval": 0.02})

        async def token(request):
            data = await request.post()
            polls.append(data["device_code"])
            if len(polls) < 3:
                return web.json_response({"error": "authorization_pending"}, status=428)
            assert data["client_secret"] == "GOCSPX-secret-secret"
            return web.json_response({"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3599, "token_type": "Bearer"})
        app = web.Application()
        app.router.add_post("/device", device)
        app.router.add_post("/token", token)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setattr(deliver, "GOOGLE", {"device": f"http://127.0.0.1:{port}/device", "token": f"http://127.0.0.1:{port}/token"})
        try:
            assert await delivery.begin_signin() == "Save a Google client ID and secret first"
            delivery.save_client("123-abc.apps.googleusercontent.com", "GOCSPX-secret-secret")
            assert await delivery.begin_signin() == ""
            shown = delivery.state()["signin"]
            assert shown["code"] == "ABCD-EFGH" and shown["url"] == "https://www.google.com/device" and "device" not in shown
            for _ in range(200):
                if delivery.signed_in():
                    break
                await asyncio.sleep(0.02)
            assert delivery.signed_in() and delivery.state()["signin"] is None and len(polls) == 3
            assert '"refresh_token": "rt-1"' in (tmp / "rclone.conf").read_text()
        finally:
            await runner.cleanup()


class TestSending:
    async def run(self, delivery, queue):
        return await delivery.work(queue.jobs[STAMP], queue)

    async def test_the_edit_goes_first_then_proxies_then_the_footage(self, rig):
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        said = await self.run(delivery, queue)
        calls = [json.loads(line) for line in (tool / "calls.jsonl").read_text().splitlines()]
        base = "drive:Autocue/Camera review/2026-12-04 1000 Camera review"
        assert [(c[c.index("copy") + 2] if "copy" in c else "lsjson " + c[-1]) for c in calls] == [
            base, "lsjson drive:Autocue/Camera review", base + "/Footage/Proxy", base + "/Footage"]
        sent = sorted(p.relative_to(tool / "drive").as_posix() for p in (tool / "drive").rglob("*") if p.is_file())
        root = "Autocue/Camera review/2026-12-04 1000 Camera review/"
        assert sent == [root + f for f in ("Audio/run_01.wav", "Camera review - Synced.xml", "Footage/C0050.MP4",
                                            "Footage/C0050M01.XML", "Footage/Proxy/C0050S03.MP4", "Session/lines.jsonl")]
        job = queue.jobs[STAMP]
        assert job["link"] == "https://drive.google.com/drive/folders/id-of-2026-12-04 1000 Camera review"
        assert said == "0.0 GB in Autocue/Camera review/2026-12-04 1000 Camera review"
        assert job["stages"]["deliver"]["progress"] == 1.0

    async def test_with_two_cameras_each_has_its_own_folder(self, rig):
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        footage = delivery.footage(STAMP)
        note = b'<Device manufacturer="Sony" modelName="%s" serialNo="1"/>'
        (footage / "C0050.MP4").write_bytes(bytes(50_000) + note % b"ILCE-7M4")
        (footage / "C0007.MP4").write_bytes(bytes(9_000) + note % b"ILCE-7M3")
        (footage / "C0007M01.XML").write_bytes(note % b"ILCE-7M3")
        (footage / "notes.txt").write_bytes(b"no camera's")
        await self.run(delivery, queue)
        root = tool / "drive" / "Autocue" / "Camera review" / "2026-12-04 1000 Camera review" / "Footage"
        sent = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        assert sent == ["Camera A (ILCE-7M4)/C0050.MP4", "Camera A (ILCE-7M4)/C0050M01.XML",
                        "Camera A (ILCE-7M4)/Proxy/C0050S03.MP4",
                        "Camera B (ILCE-7M3)/C0007.MP4", "Camera B (ILCE-7M3)/C0007M01.XML", "notes.txt"]
        assert queue.jobs[STAMP]["stages"]["deliver"]["progress"] == 1.0

    async def test_the_folder_is_shared_with_the_editors_once_the_edit_is_up(self, rig, monkeypatch):
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        asked = []

        async def token(request):
            data = await request.post()
            assert data["grant_type"] == "refresh_token" and data["refresh_token"] == "rt"
            return web.json_response({"access_token": "fresh"})

        async def permit(request):
            assert request.headers["Authorization"] == "Bearer fresh" and request.query["sendNotificationEmail"] == "true"
            body = await request.json()
            asked.append((request.match_info["id"], body["emailAddress"], body["role"]))
            return web.json_response({}, status=400 if body["emailAddress"].startswith("bad") else 200)
        app = web.Application()
        app.router.add_post("/token", token)
        app.router.add_post("/files/{id}/permissions", permit)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setattr(deliver, "GOOGLE", {"token": f"http://127.0.0.1:{port}/token", "files": f"http://127.0.0.1:{port}/files"})
        try:
            delivery.configure({"destination": "drive", "emails": "ed@example.com, bad@example.com; not an email", "role": "writer"})
            assert delivery.settings["emails"] == ["ed@example.com", "bad@example.com"]
            said = await self.run(delivery, queue)
            folder = "id-of-2026-12-04 1000 Camera review"
            assert asked == [(folder, "ed@example.com", "writer"), (folder, "bad@example.com", "writer")]
            assert queue.jobs[STAMP]["facts"]["shared"] == ["ed@example.com"]
            assert said.endswith("shared with 1, but couldn't share it with bad@example.com")
            await self.run(delivery, queue)                 # sent again: nobody is emailed twice
            assert [a[1] for a in asked].count("ed@example.com") == 1
        finally:
            await runner.cleanup()

    async def test_what_is_sent_and_how_fast_are_choices(self, rig):
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        delivery.configure({"destination": "drive", "clips": False, "proxies": False, "limit": 2.5})
        await self.run(delivery, queue)
        calls = [json.loads(line) for line in (tool / "calls.jsonl").read_text().splitlines()]
        copies = [c for c in calls if "copy" in c]
        assert len(copies) == 1 and copies[0][copies[0].index("--bwlimit") + 1] == "2.5M"
        assert not (tool / "drive" / "Autocue" / "Camera review" / "2026-12-04 1000 Camera review" / "Footage").exists()

    def timeline(self, delivery, queue, *clips):
        """An edit as it is written: naming the full clips where they lie on the prompter."""
        footage = delivery.footage(STAMP)
        note = b'<Device manufacturer="Sony" modelName="%s" serialNo="1"/>'
        for model, name in (("ILCE-7M4", "C0001.MP4"), ("ILCE-7M3", "C0001.MP4")):
            (footage / model / "Proxy").mkdir(parents=True, exist_ok=True)
            (footage / model / name).write_bytes(bytes(40_000 if model == "ILCE-7M4" else 9_000) + note % model.encode())
        (footage / "ILCE-7M4" / "Proxy" / "C0001S03.MP4").write_bytes(bytes(500))
        session = Path(queue.jobs[STAMP]["facts"]["session"])
        (session / "Review - Premiere.xml").write_text("<xmeml>" + "".join(
            f"<pathurl>file://localhost/home/my%20takes/footage_{STAMP}/{c}</pathurl>" for c in clips) +
            "<pathurl>file://localhost/x/Audio/run_01.wav</pathurl></xmeml>", encoding="utf-8")

    def copied(self, tool):
        return sorted(p.name for p in (tool / "drive").rglob("*.MP4")) if (tool / "drive").exists() else []

    async def test_an_edit_is_not_sent_without_the_clips_it_needs(self, rig):
        """Sending clips was off: the Drive got a project neither camera could be found from, and it said Sent."""
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        delivery.configure({"destination": "drive", "clips": False})
        self.timeline(delivery, queue, "ILCE-7M4/C0001.MP4", "ILCE-7M3/C0001.MP4")
        with pytest.raises(RuntimeError, match=r"full clips from the ILCE-7M3 and ILCE-7M4 \(1 MB\).*Ask again to send them too"):
            await self.run(delivery, queue)
        assert not (tool / "calls.jsonl").exists()                      # nothing at all went, not the edit either
        assert queue.jobs[STAMP]["facts"]["clips_held"] > 49_000
        await self.run(delivery, queue)                                 # pressed again: they go too, this once and after
        assert self.copied(tool).count("C0001.MP4") == 2
        assert "clips_held" not in queue.jobs[STAMP]["facts"] and delivery.settings["clips"] is False
        await self.run(delivery, queue)

    async def test_nor_with_a_clip_that_is_not_here(self, rig):
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        self.timeline(delivery, queue, "ILCE-7M4/C0001.MP4", "ILCE-7M3/C0001.MP4", "ILCE-7M3/C0009.MP4")
        with pytest.raises(RuntimeError, match="uses C0009.MP4, not on the prompter"):
            await self.run(delivery, queue)
        self.timeline(delivery, queue, "ILCE-7M4/C0001.MP4", "ILCE-7M3/C0001.MP4")
        (delivery.footage(STAMP) / "ILCE-7M3" / "C0001.MP4").unlink()   # the other camera's of that name is still here
        (delivery.footage(STAMP) / "ILCE-7M3" / "C0002.MP4").write_bytes(b"another")
        with pytest.raises(RuntimeError, match="uses C0001.MP4, not on the prompter"):
            await self.run(delivery, queue)
        assert not (tool / "calls.jsonl").exists()

    async def test_the_prompters_own_list_of_takes_never_holds_an_edit_up(self, rig):
        """It names the original sound, which is kept beside the recordings: every shoot was refused for it (25 Dec 2026)."""
        from autocue.shootfolder import tidy
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        self.timeline(delivery, queue, "ILCE-7M4/C0001.MP4")
        root = Path(queue.jobs[STAMP]["facts"]["session"])
        own = root / "Session"
        own.mkdir(exist_ok=True)
        (own / f"autocue_{STAMP}.xml").write_text("<xmeml><pathurl>run_01_10-00-02.wav</pathurl></xmeml>", encoding="utf-8")
        original = tmp / f"audio_{STAMP}" / "run_01_10-00-02.wav"
        original.parent.mkdir(exist_ok=True)
        for path in (own / original.name, original):
            path.write_bytes(b"sound")
        tidy(root, tmp, STAMP)
        assert "Sent" not in await self.run(delivery, queue)
        assert self.copied(tool).count("C0001.MP4") == 2

    async def test_with_clips_on_it_goes_without_a_word(self, rig):
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        self.timeline(delivery, queue, "ILCE-7M4/C0001.MP4", "ILCE-7M3/C0001.MP4")
        await self.run(delivery, queue)
        assert self.copied(tool).count("C0001.MP4") == 2 and "with_clips" not in queue.jobs[STAMP]["facts"]

    async def test_it_says_what_is_missing(self, rig):
        delivery, queue, tool, tmp = rig
        with pytest.raises(RuntimeError, match="Sign in"):
            await self.run(delivery, queue)
        signed_in(delivery)
        del queue.jobs[STAMP]["facts"]["session"]
        with pytest.raises(RuntimeError, match="Make the edit first"):
            await self.run(delivery, queue)
        delivery.configure({"destination": "none"})
        with pytest.raises(Skip):
            await self.run(delivery, queue)
        delivery.configure({"destination": "drive"})
        delivery.rclone = None
        import shutil
        if shutil.which("rclone") is None:
            with pytest.raises(RuntimeError, match="rclone is not installed"):
                await self.run(delivery, queue)

    async def test_rclones_own_reason_is_passed_on(self, rig):
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        (tool / "fail").write_text("")
        with pytest.raises(RuntimeError, match="quota exceeded"):
            await self.run(delivery, queue)

    async def test_it_waits_for_the_internet(self, rig):
        delivery, queue, tool, tmp = rig
        signed_in(delivery)
        looks = []

        async def online():
            looks.append(1)
            return len(looks) > 2
        delivery.online, delivery.wait = online, 0.01
        await self.run(delivery, queue)
        assert len(looks) >= 3 and (tool / "drive").is_dir()

    def test_the_remote_has_the_delivery_settings(self):
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        for needle in ('id="dl-dest"', "case 'delivery':", "/delivery/signin", 'id="dl-code"', 'type="password" id="dl-client-secret"'):
            assert needle in page

    def test_the_client_it_comes_with_needs_no_set_up(self, tmp_path, monkeypatch):
        """With a Google client built in, Sign in works with nothing saved, and a person's own client still wins."""
        from autocue import deliver
        from autocue.cloud import Drive
        kept = tmp_path / "client"
        assert deliver.client_of(kept) is None and deliver.own_client(kept) is False
        monkeypatch.setattr(deliver, "OURS", {"id": "ours.apps.googleusercontent.com", "secret": "ours-secret"})
        assert deliver.client_of(kept) == {"id": "ours.apps.googleusercontent.com", "secret": "ours-secret"}
        assert deliver.own_client(kept) is False
        assert Drive(config=tmp_path / "conf", client=kept)._client()["id"] == "ours.apps.googleusercontent.com"
        kept.write_text(json.dumps({"id": "mine.apps.googleusercontent.com", "secret": "my-own-secret"}), encoding="utf-8")
        assert deliver.client_of(kept)["id"] == "mine.apps.googleusercontent.com" and deliver.own_client(kept) is True
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        assert "$('dl-client-row').hidden = $('dl-client-how').hidden = !!d.clientSaved && !d.clientOwn;" in page

    def test_the_remote_says_where_a_google_client_comes_from(self):
        """Beside the client ID and secret boxes: the steps, each with its link to Google's own pages."""
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        how = page[page.index('id="dl-client-how"'):]
        how = how[:how.index("</details>")]
        assert page.index('id="dl-client-secret"') < page.index('id="dl-client-how"') < page.index('<div class="section-title">Transcripts</div>')
        for needle in ("Where do I get a Google client ID and secret?", "TVs and Limited Input devices", "Publish app",
                       "apis/library/drive.googleapis.com", "/auth/clients"):
            assert needle in how
        links = re.findall(r'href="([^"]+)"', how)
        assert len(links) == 5 and all(link.startswith("https://console.developers.google.com/") for link in links)
        assert how.count('target="_blank" rel="noopener"') == len(links)
        assert "Not set up yet: it needs a Google client ID and secret first" in page


class TestGoingEasyOnTheWiFi:
    """A big upload filled the Wi-Fi and the remote stalled for seconds: while a remote is open the upload holds back."""

    def test_the_rate_asked_of_rclone(self):
        from autocue.deliver import gentle_rate
        assert gentle_rate(0, 0, False) == "off" and gentle_rate(6, 9, False) == "6M"
        assert gentle_rate(0, 0, True) == "2M"              # no speed seen yet
        assert gentle_rate(0, 9, True) == "4.5M"            # half the best seen
        assert gentle_rate(3, 9, True) == "3M"              # never more than the limit set
        assert gentle_rate(0, 0.2, True) == "0.5M"          # and never to a standstill

    async def test_a_remote_in_view_is_what_eases_it(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        import time
        from autocue import server as srv
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "ssd"))
        assert server.delivery.eased() is False
        await server._on_here_message(srv.Screen(), {"type": "here"})
        assert server.delivery.eased() is True
        server.remote_seen = time.monotonic() - 60          # the remote was closed a minute ago
        assert server.delivery.eased() is False

    def test_the_remote_says_it_is_open_only_while_in_view(self):
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        assert "if (document.visibilityState === 'visible') send({ type: 'here', touch: navigator.maxTouchPoints > 1 });" in page
        assert "setInterval(here, 10000);" in page
