"""
Software update (updates.py) and the launcher that goes back by itself (pi/launcher.py), with made-up releases from a
GitHub of our own on this computer. The programs in them are tiny stand-ins, but the folders, the signature, the
downloads, the processes and the changing over are the real thing. Sudden loss of power is a process stopped dead at
each thing it writes.
"""

import asyncio
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from contextlib import suppress
from pathlib import Path

import pytest
from aiohttp import web

from autocue import __version__, releases, updates
from autocue.releases import ReleaseError
from autocue.updates import Updates, at_home

from .test_releases import new_key, signed

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "pi" / "launcher.py"
OLD, NEW = {"piprompter": __version__, "multicam": "0.15.0"}, {"piprompter": "1.1.0", "multicam": "0.16.0"}
pytestmark = pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="no ssh-keygen here")

# Either program: says its version, and misbehaves if asked to by a file beside it
PROGRAM = '''
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
here = Path(__file__).resolve().parent
version = (here / "VERSION").read_text().strip()
how = (here / "HOW").read_text().strip() if (here / "HOW").exists() else "good"
def main():
    port = int(sys.argv[sys.argv.index("--port") + 1])
    (Path(os.environ["PIPROMPTER_HOME"]) / f"pid-{port}").write_text(str(os.getpid()))
    if how == "crash": sys.exit(3)
    if how == "hang": time.sleep(600)
    if how == "spoil":
        Path(os.environ["PIPROMPTER_HOME"], "settings.yaml").write_text("spoilt")
        sys.exit(3)
    said = "9.9.9" if how == "wrong" else version
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(json.dumps({"version": said}).encode())
        def log_message(self, *a): pass
    class Server(HTTPServer):
        allow_reuse_address = os.name == "posix"
    for _ in range(50):
        try: s = Server(("127.0.0.1", port), H); break
        except OSError: time.sleep(0.1)
    if how == "faint": s.timeout = 0.2; end = time.time() + 1; [s.handle_request() for _ in iter(lambda: time.time() < end, False)]; sys.exit(3)
    s.serve_forever()
if __name__ == "__main__": main()
'''
TRIAL = '''
import sys
from pathlib import Path
here = Path(__file__).resolve().parent
how = (here / "HOW").read_text().strip() if (here / "HOW").exists() else "good"
if how == "untried": sys.exit("it does not start")
print("works", "9.9.9" if how == "liar" else (here / "VERSION").read_text().strip())
'''
# multicam's installer and its "use", as its linux-release branch has them, as far as we rely on them
INSTALLER = '''
import argparse, hashlib, json, os, shutil, sys, zipfile
from pathlib import Path
ap = argparse.ArgumentParser(); ap.add_argument("--root", type=Path); sub = ap.add_subparsers(dest="cmd")
p = sub.add_parser("install"); p.add_argument("zip", type=Path); p.add_argument("--sha256")
sub.add_parser("use").add_argument("version")
a = ap.parse_args()
if a.cmd == "install":
    assert hashlib.sha256(a.zip.read_bytes()).hexdigest() == a.sha256
    z = zipfile.ZipFile(a.zip); v = z.read("multicam-viewer/multicam/VERSION").decode().strip()
    f = a.root / "releases" / v; shutil.rmtree(f, ignore_errors=True); f.mkdir(parents=True)
    z.extractall(f / "x"); os.replace(f / "x" / "multicam-viewer", f / "app")
    if (f / "app/multicam/HOW").exists() and (f / "app/multicam/HOW").read_text() == "untried": shutil.rmtree(f); sys.exit(3)
    py = f / ("venv/bin/python" if os.name == "posix" else "venv/Scripts/python.exe"); py.parent.mkdir(parents=True); py.write_text("")
    (f / "release.json").write_text(json.dumps({"version": v}))
else:
    (a.root / "used").open("a").write(a.version + "\\n")
    if os.name == "posix":
        os.symlink(a.root / "releases" / a.version, a.root / "new"); os.replace(a.root / "new", a.root / "current")
    else: (a.root / "current").write_text(a.version)
'''
# What systemd does for multicam: stop the one running, start the one "current" points at
SYSTEMD = '''
import os, signal, subprocess, sys
from pathlib import Path
home, port = Path(os.environ["PIPROMPTER_HOME"]), sys.argv[1]
try: os.kill(int((home / f"pid-{port}").read_text()), signal.SIGTERM)
except (OSError, ValueError): pass
link = home / "multicam/current"
v = Path(os.readlink(link)).name if os.name == "posix" else link.read_text().strip()
subprocess.Popen([sys.executable, str(home / "multicam/releases" / v / "app/multicam/program.py"), "--port", port],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def says(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/version", timeout=1) as r:
            return json.load(r)["version"]
    except (OSError, ValueError):
        return ""


def until(what, seconds=25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.1)
    return False


def files_of(app, ver, how):
    if app == "piprompter":
        top = f"piprompter-{ver}/"
        files = {"src/autocue/__init__.py": "", "src/autocue/main.py": PROGRAM, "src/autocue/trial.py": TRIAL,
                 "src/autocue/VERSION": ver, "pi/requirements.lock": "", "pi/wheels/none": ""}
        at = "src/autocue/HOW"
    else:
        top = "multicam-viewer/"
        files = {"multicam/VERSION": ver, "multicam/program.py": PROGRAM, "install-linux.py": INSTALLER}
        at = "multicam/HOW"
    return {top + n: t for n, t in ({**files, at: how} if how else files).items()}


def archive(app, ver, how=""):
    out, files = io.BytesIO(), files_of(app, ver, how)
    if app == "piprompter":
        with tarfile.open(fileobj=out, mode="w:gz") as t:
            for name, text in files.items():
                m = tarfile.TarInfo(name)
                m.size = len(text.encode())
                t.addfile(m, io.BytesIO(text.encode()))
    else:
        with zipfile.ZipFile(out, "w") as z:
            for name, text in files.items():
                z.writestr(name, text)
    return out.getvalue()


class Pi:
    """A home folder as the Pi's will be, with the old pair in it."""

    def __init__(self, home):
        self.home, self.ports = home, {"piprompter": free_port(), "multicam": free_port()}
        (home / "systemd.py").write_text(SYSTEMD)
        self.settings = home / "settings.yaml"
        self.settings.write_text("display: {theme: midnight}\n")
        self.env = {**os.environ, "PIPROMPTER_HOME": str(home), "PIPROMPTER_LIMIT": "12", "PIPROMPTER_STEADY": "1.5", "PIPROMPTER_SETTLED": "4",
                    "PIPROMPTER_RESTART": json.dumps([sys.executable, str(home / "systemd.py"), str(self.ports["multicam"])])}
        self.env.pop("PYTHONPATH", None)
        self.launched = []
        for app, ver in OLD.items():
            self.put(app, ver)
            self.point(app, ver)

    def root(self, app):
        return self.home / ("apps/piprompter" if app == "piprompter" else "multicam/releases")

    def link(self, app):
        return self.home / ("apps/piprompter/current" if app == "piprompter" else "multicam/current")

    def point(self, app, ver):
        if os.name == "posix":
            self.link(app).unlink(missing_ok=True)
            os.symlink(self.root(app) / ver, self.link(app))
        else:
            self.link(app).write_text(ver)

    def pointed(self):
        read = (lambda p: Path(os.readlink(p)).name) if os.name == "posix" else (lambda p: p.read_text())
        return {app: read(self.link(app)) for app in OLD}

    def put(self, app, ver, how=""):
        """Installed by hand: the updater's own installing is tested elsewhere."""
        folder = self.root(app) / ver
        for name, text in files_of(app, ver, how).items():
            f = folder / ("" if app == "piprompter" else "app") / name.split("/", 1)[1]
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        python = folder / ("venv/bin/python" if os.name == "posix" else "venv/Scripts/python.exe")
        if app == "piprompter":
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(folder / "venv")], check=True)
            site = next((folder / "venv").glob("lib/python*/site-packages" if os.name == "posix" else "Lib/site-packages"))
            (site / "p.pth").write_text(str(folder / "src"))
        else:
            python.parent.mkdir(parents=True)
            python.write_text("")
        (folder / (".complete" if app == "piprompter" else "release.json")).write_text("{}")

    def multicam_up(self):
        subprocess.run(json.loads(self.env["PIPROMPTER_RESTART"]), env=self.env, check=True)
        assert until(lambda: says(self.ports["multicam"]))

    def ready(self, to=NEW, was=OLD, settings=True):
        copy = self.home / "copy.yaml"
        shutil.copy(self.settings, copy)
        (self.home / "apps/update.json").write_text(json.dumps({
            "phase": "ready", "from": was, "to": to, "back": False, "settings": [[str(copy), str(self.settings)]] if settings else [],
            "ask": {app: f"http://127.0.0.1:{p}/version" for app, p in self.ports.items()}}))

    def state(self):
        return json.loads((self.home / "apps/update.json").read_text())

    def start(self, wrapper=()):
        p = subprocess.Popen([sys.executable, *(wrapper or [str(LAUNCHER)]), "--port", str(self.ports["piprompter"])], env=self.env,
                             stdout=(self.home / "log").open("ab"), stderr=subprocess.STDOUT)
        self.launched.append(p)
        return p

    def kill_programs(self, *apps):
        for app in apps or OLD:
            with suppress(OSError, ValueError):
                os.kill(int((self.home / f"pid-{self.ports[app]}").read_text()), signal.SIGTERM)

    def end(self):
        for p in self.launched:
            if p.poll() is None:
                p.kill()
        self.kill_programs()

    def running(self):
        return {app: says(p) for app, p in self.ports.items()}


@pytest.fixture
def pi(tmp_path):
    p = Pi(tmp_path)
    yield p
    p.end()
    print((tmp_path / "log").read_text(errors="replace") if (tmp_path / "log").exists() else "")


class TestLauncher:
    def test_it_starts_the_version_current_points_at(self, pi):
        pi.start()
        assert until(lambda: says(pi.ports["piprompter"]) == OLD["piprompter"])

    def test_a_good_update_goes_in_and_stays(self, pi):
        for app, ver in NEW.items():
            pi.put(app, ver)
        pi.multicam_up()
        pi.ready()
        p = pi.start()
        assert until(lambda: pi.state()["phase"] == "done")
        assert pi.running() == NEW == pi.pointed() and p.poll() is None
        assert (pi.home / "multicam/used").read_text().split() == ["0.16.0"]       # by multicam's own command

    @pytest.mark.parametrize("app,how,why", [
        ("piprompter", "crash", "kept stopping"), ("piprompter", "hang", "in time"), ("piprompter", "wrong", "in time"),
        ("piprompter", "faint", "kept stopping"), ("multicam", "crash", "in time"), ("multicam", "wrong", "in time")])
    def test_a_bad_one_goes_back_by_itself(self, pi, app, how, why):
        """Either program failing puts both back."""
        for a, ver in NEW.items():
            pi.put(a, ver, how if a == app else "")
        pi.multicam_up()
        pi.ready()
        pi.start()
        assert until(lambda: pi.state()["phase"] == "undone", 40)
        assert why in pi.state()["why"]
        assert until(lambda: pi.running() == OLD) and pi.pointed() == OLD

    def test_once_settled_the_launcher_lets_go(self, pi):
        """Ten minutes on (4 seconds here) a stop is only a stop: no going back to an old version months later."""
        pi.put("piprompter", "1.1.0")
        pi.ready({"piprompter": "1.1.0"}, {"piprompter": __version__})
        p = pi.start()
        assert until(lambda: pi.state().get("settled"))
        pi.kill_programs("piprompter")
        assert until(lambda: p.poll() is not None) and pi.state()["phase"] == "done"

    def test_settings_it_spoilt_are_put_back(self, pi):
        pi.put("piprompter", "1.1.0", "spoil")
        pi.ready({"piprompter": "1.1.0"}, {"piprompter": __version__})
        pi.start()
        assert until(lambda: pi.state()["phase"] == "undone", 40)
        assert "midnight" in pi.settings.read_text() and until(lambda: says(pi.ports["piprompter"]) == __version__)

    def test_a_full_card_does_not_stop_it_going_back(self, pi):
        """Once changed over nothing more can be written in its note, and the new version is no good."""
        pi.put("piprompter", "1.1.0", "crash")
        pi.ready({"piprompter": "1.1.0"}, {"piprompter": __version__}, settings=False)
        full = pi.home / "full.py"
        full.write_text(f"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("launcher", {str(LAUNCHER)!r}); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
real, count = m.save_state, 0
def save(state):
    global count
    count += 1
    if count > 1: raise OSError(28, "No space left on device")
    real(state)
m.save_state = save
sys.exit(m.main())
""")
        pi.start([str(full)])
        assert until(lambda: says(pi.ports["piprompter"]) == __version__, 40) and pi.pointed()["piprompter"] == __version__

    def test_only_multicam_changing(self, pi):
        pi.put("multicam", "0.16.0")
        pi.multicam_up()
        pi.ready({"multicam": "0.16.0"}, {"multicam": "0.15.0"})
        pi.start()
        assert until(lambda: pi.state()["phase"] == "done")
        assert pi.running() == {"piprompter": __version__, "multicam": "0.16.0"}

    def test_a_half_made_version_is_never_changed_to(self, pi):
        for app, ver in NEW.items():
            pi.put(app, ver)
        (pi.root("multicam") / "0.16.0" / "release.json").unlink()
        pi.multicam_up()
        pi.ready()
        pi.start()
        assert until(lambda: pi.state()["phase"] == "undone") and until(lambda: pi.running() == OLD)

    @pytest.mark.parametrize("text", ["", "{", "[]", '{"phase": "trial"}', '{"phase": "ready", "to": 5}', '{"phase": "undo"}'])
    def test_a_damaged_note_never_stops_it_starting(self, pi, text):
        (pi.home / "apps/update.json").write_text(text)
        pi.start()
        assert until(lambda: says(pi.ports["piprompter"]) == __version__)

    def test_a_missing_current_still_starts_something(self, pi):
        pi.link("piprompter").unlink()
        pi.start()
        assert until(lambda: says(pi.ports["piprompter"]) == __version__)

    @pytest.mark.parametrize("how", ["", "crash"])
    @pytest.mark.parametrize("nth", range(1, 9))
    def test_power_lost_at_each_thing_it_writes(self, pi, how, nth):
        """Stopped dead before the nth write, then started again: both new, or both old, and never a mix."""
        for app, ver in NEW.items():
            pi.put(app, ver, how if app == "piprompter" else "")
        pi.multicam_up()
        pi.ready()
        die = pi.home / "die.py"
        die.write_text(f"""
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("launcher", {str(LAUNCHER)!r}); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
real, count = m.write, 0
def write(path, data):
    global count
    count += 1
    if count == {nth}: os._exit(9)
    real(path, data)
m.write = write
sys.exit(m.main())
""")
        p = pi.start([str(die)])
        until(lambda: p.poll() is not None or pi.state()["phase"] in ("done", "undone"), 40)
        if p.poll() is None:
            p.kill()
        # Everything goes when the power does, one that is only just starting too
        quiet = 0
        for _ in range(100):
            pi.kill_programs()
            quiet = 0 if any(pi.running().values()) else quiet + 1
            if quiet == 3:
                break
            time.sleep(0.3)
        assert quiet == 3
        subprocess.run(json.loads(pi.env["PIPROMPTER_RESTART"]), env=pi.env, check=True)       # systemd starts multicam too
        pi.start()
        want = OLD if how else NEW
        assert until(lambda: pi.state()["phase"] == ("undone" if how else "done"), 40), pi.state()
        assert until(lambda: pi.running() == want), pi.running()
        assert pi.pointed() == want


# ------------------------------------------------------------------------------ the updater


class GitHub:
    """Releases, on this computer."""

    def __init__(self):
        self.files, self.cut, self.asked, self.port, self.elsewhere = {}, {}, [], 0, ""

    async def answer(self, request):
        path = request.path
        self.asked.append(path)
        if self.elsewhere:
            raise web.HTTPFound(self.elsewhere)
        if path not in self.files:
            raise web.HTTPNotFound
        data = self.files[path]
        if path in self.cut:
            r = web.StreamResponse(headers={"Content-Length": str(len(data))})
            await r.prepare(request)
            await r.write(data[:self.cut[path]])
            request.transport.abort()
            return r
        return web.Response(body=data)

    async def start(self):
        app = web.Application()
        app.router.add_get("/{p:.*}", self.answer)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        self.port = self.runner.addresses[0][1]


class Rig:
    def __init__(self, pi, folder):
        self.pi, self.folder, self.github = pi, folder, GitHub()
        self.key, line = new_key(folder)
        self.keys = folder / "keys"
        self.keys.write_text(line)
        self.told, self.work, self.level, self.free = [], "", (80, True), None
        self.multicam = {"version": OLD["multicam"], "installed": OLD["multicam"], "helper": {}}
        self.restarted = folder / "restarted"
        self.up = self.make()

    def make(self):
        rig = self

        class Local(updates.Fetcher):
            def address(self, url):
                return url.replace("https://github.com", f"http://127.0.0.1:{rig.github.port}")

        async def tell(message):
            rig.told.append(message)

        async def multicam():
            return dict(rig.multicam)

        class U(Updates):
            def _packages(self, python, folder):        # the lock is for a Pi: its own test is in test_releases.py
                assert (folder / "pi" / "requirements.lock").exists()

            def _try(self, python, ver):
                self.tried = True
                return super()._try(python, ver)

        up = U(tell, lambda: self.work, home=self.pi.home, settings=self.pi.settings, multicam=multicam, battery=lambda: self.level,
                 port=self.pi.ports["piprompter"], multicam_port=lambda: self.pi.ports["multicam"], keys=self.keys, fetcher=Local(),
                 launched=True, restart=[sys.executable, "-c", f"open({str(self.restarted)!r}, 'w').close()"])
        up.here = ("3.13", "aarch64")
        return up

    def publish(self, pair=NEW, number=10, how=None, key=None, change=None):
        apps = {}
        for app, ver in pair.items():
            file = f"piprompter-v{ver}.tar.gz" if app == "piprompter" else f"multicam-viewer-v{ver}.zip"
            data, url = archive(app, ver, (how or {}).get(app, "")), releases.download_url(app, ver, file)
            apps[app] = {"version": ver, "file": file, "url": url, "size": len(data), "sha256": __import__("hashlib").sha256(data).hexdigest()}
            self.github.files[url.replace("https://github.com", "")] = data
        manifest = {"format": 1, "number": number, "notes": "Better", "apps": apps,
                    "needs": {"python": "3.13", "machine": "aarch64"}}
        if change:
            change(manifest)
        data = json.dumps(manifest).encode()
        at = releases.FEED.replace("https://github.com", "")
        self.github.files[at + releases.MANIFEST] = data
        self.github.files[at + releases.SIGNATURE] = signed(key or self.key, data, self.folder)

    async def done(self):
        await asyncio.wait_for(self.up.task, 90)

    def untouched(self):
        """Nothing changed over, and nothing left lying about."""
        assert not (self.pi.home / "apps/update.json").exists() and not self.restarted.exists() and self.pi.pointed() == OLD
        assert sorted(p.name for p in self.pi.root("piprompter").iterdir() if p.is_dir() and not p.is_symlink()) == [__version__]
        assert not (self.up.cache / "files").exists()


@pytest.fixture
async def rig(pi, tmp_path):
    folder = tmp_path / "signing"
    folder.mkdir()
    r = Rig(pi, folder)
    await r.github.start()
    yield r
    await r.github.runner.cleanup()


class TestChecking:
    async def test_a_newer_pair_is_offered(self, rig):
        rig.publish()
        assert await rig.up.check()
        s = rig.up.state()
        assert s["offer"]["versions"] == NEW and s["offer"]["notes"] == "Better" and s["why_not"] == "" and s["problem"] == ""
        assert not any(".tar.gz" in a or ".zip" in a for a in rig.github.asked)       # nothing is fetched until it is asked for

    async def test_the_same_pair_is_not(self, rig):
        rig.publish(OLD)
        assert await rig.up.check() and rig.up.state()["offer"] is None and rig.up.state()["problem"] == ""

    async def test_only_what_changed(self, rig):
        rig.publish({"piprompter": __version__, "multicam": "0.16.0"})
        await rig.up.check()
        assert rig.up.state()["offer"]["versions"] == {"multicam": "0.16.0"}

    async def test_a_bad_signature(self, rig):
        other, _ = new_key(rig.folder, "other")
        rig.publish(key=other)
        assert not await rig.up.check()
        assert "isn't signed" in rig.up.state()["problem"] and rig.up.state()["offer"] is None

    async def test_changed_after_signing(self, rig):
        rig.publish()
        at = releases.FEED.replace("https://github.com", "") + releases.MANIFEST
        rig.github.files[at] = rig.github.files[at].replace(b"Better", b"Bettar")
        assert not await rig.up.check() and "isn't signed" in rig.up.problem

    @pytest.mark.parametrize("pair", [{"piprompter": "0.9.0", "multicam": "0.16.0"}, {"piprompter": "1.1.0", "multicam": "0.14.0"}])
    async def test_an_older_program_is_refused(self, rig, pair):
        """Even beside a newer one: the two are a pair."""
        rig.publish(pair)
        await rig.up.check()
        assert rig.up.state()["offer"] is None and "older than what is running" in rig.up.state()["problem"]
        with pytest.raises(ReleaseError):
            await rig.up.install(10)

    async def test_an_older_offer_sent_again_is_refused(self, rig):
        rig.publish(number=20)
        await rig.up.check()
        rig.publish(number=10)
        rig.up = rig.make()                     # after a restart too
        assert not await rig.up.check() and "older update" in rig.up.problem

    async def test_no_internet(self, rig):
        await rig.github.runner.cleanup()
        assert not await rig.up.check() and "internet" in rig.up.problem

    async def test_sent_somewhere_else(self, rig):
        rig.publish()
        for place in ("https://example.com/x", "http://github.com/x", "https://github.com.example.com/x", "https://evilgithubusercontent.com/x",
                      "file:///etc/passwd", "https://github.com:8443/x"):
            rig.github.elsewhere = place
            assert not await rig.up.check() and "somewhere it shouldn't" in rig.up.problem, place

    async def test_a_page_can_only_name_the_offer_it_was_shown(self, rig):
        rig.publish()
        await rig.up.check()
        for number in (9, 11, "10", None, True, 10.0, ["10"], {"url": "x"}):
            with pytest.raises(ReleaseError):
                await rig.up.install(number)
        rig.untouched()


class TestRefusing:
    async def test_why_not(self, rig, monkeypatch):
        rig.publish()
        await rig.up.check()
        rig.work = "A script is being read"
        with pytest.raises(ReleaseError, match="being read"):
            await rig.up.install(10)
        rig.work, rig.level = "", (29, False)
        with pytest.raises(ReleaseError, match="29%"):
            await rig.up.install(10)
        rig.level = (29, True)
        assert rig.up.why_not() == ""           # on the charger
        rig.level = (None, False)
        assert rig.up.why_not() == ""           # no battery board: a mains Pi
        monkeypatch.setattr(updates, "ROOM", 1 << 60)
        with pytest.raises(ReleaseError, match="free space"):
            await rig.up.install(10)
        monkeypatch.undo()
        rig.multicam["recording"] = True        # started in multicam itself
        with pytest.raises(ReleaseError, match="camera is recording"):
            await rig.up.install(10)
        rig.multicam = {**rig.multicam, "recording": False, "installed": "0.15.1"}
        with pytest.raises(ReleaseError, match="waiting for a restart"):
            await rig.up.install(10)
        rig.multicam = {}
        with pytest.raises(ReleaseError, match="isn't answering"):
            await rig.up.install(10)
        rig.untouched()

    async def test_not_where_the_launcher_did_not_start_it(self, rig):
        rig.publish()
        await rig.up.check()
        rig.up.launched = False
        with pytest.raises(ReleaseError, match="isn't set up"):
            await rig.up.install(10)

    async def test_another_python(self, rig):
        """The packages are listed for one Python: on another Raspberry Pi OS it says so, before fetching anything."""
        rig.publish()
        await rig.up.check()
        for here in (("3.11", "aarch64"), ("3.13", "armv7l")):
            rig.up.here = here
            with pytest.raises(ReleaseError, match="Raspberry Pi OS"):
                await rig.up.install(10)
        rig.untouched()

    async def test_something_begun_while_it_installs(self, rig):
        """The new version stays ready, and the prompter isn't restarted under somebody."""
        rig.publish()
        await rig.up.check()
        await rig.up.install(10)
        rig.work = "A freestyle is being recorded"
        await rig.done()
        assert "press Update again" in rig.up.problem and not rig.restarted.exists() and rig.pi.pointed() == OLD
        rig.work = ""
        await rig.up.install(10)
        await rig.done()
        assert rig.restarted.exists()

    def test_only_from_home(self):
        for ok in ("127.0.0.1", "192.168.1.20", "10.42.0.7", "172.20.10.2"):
            assert at_home(ok, {})
        for no in ("100." + "101.102.103", "8.8.8.8", "", "unknown"):
            assert not at_home(no, {})
        for passed_on in ("X-Forwarded-For", "Tailscale-User-Login", "Forwarded"):
            assert not at_home("127.0.0.1", {passed_on: "1.2.3.4"})


class TestInstalling:
    async def test_from_start_to_finish(self, rig):
        """Checked, fetched, installed beside the old one, changed over by the launcher, and seen."""
        rig.publish()
        rig.pi.multicam_up()
        await rig.up.check()
        await rig.up.install(10)
        with pytest.raises(ReleaseError, match="being put in"):
            await rig.up.install(10)
        await rig.done()
        assert rig.up.tried and rig.restarted.exists() and rig.up.state()["phase"] == "restarting"
        assert {"downloading", "installing", "restarting"} <= {m["phase"] for m in rig.told}
        assert rig.pi.pointed() == OLD          # the launcher's to change
        note = rig.pi.state()
        assert note["phase"] == "ready" and note["from"] == OLD and note["to"] == NEW
        assert Path(note["settings"][0][0]).read_text() == rig.pi.settings.read_text()
        note["ask"]["multicam"] = note["ask"]["multicam"].replace("/api/ping", "/version")
        await asyncio.to_thread(rig.pi.start)
        assert await asyncio.to_thread(until, lambda: rig.pi.state()["phase"] == "done", 40)
        assert await asyncio.to_thread(rig.pi.running) == NEW
        up = rig.make()
        assert up.last() == {"ok": True, "message": "The update is in"}
        await up.seen()
        assert up.last() is None

    @pytest.mark.parametrize("app", ["piprompter", "multicam"])
    async def test_a_download_cut_short(self, rig, app):
        rig.publish()
        await rig.up.check()
        path = next(p for p in rig.github.files if p.endswith(".tar.gz" if app == "piprompter" else ".zip"))
        rig.github.cut[path] = 100
        await rig.up.install(10)
        await rig.done()
        assert rig.up.problem and rig.up.phase == ""
        rig.untouched()

    @pytest.mark.parametrize("spoil", [lambda d: d[:-1] + bytes([d[-1] ^ 1]), lambda d: d + b"x", lambda d: d[:-1]])
    async def test_a_changed_download(self, rig, spoil):
        rig.publish()
        await rig.up.check()
        for p in list(rig.github.files):
            if p.endswith(".tar.gz"):
                rig.github.files[p] = spoil(rig.github.files[p])
        await rig.up.install(10)
        await rig.done()
        assert "refused" in rig.up.problem
        rig.untouched()

    @pytest.mark.parametrize("how,words", [("untried", "Trying the new version failed"), ("liar", "different one")])
    async def test_one_that_does_not_work_here(self, rig, how, words):
        rig.publish(how={"piprompter": how})
        await rig.up.check()
        await rig.up.install(10)
        await rig.done()
        assert words in rig.up.problem and "nothing was changed" in rig.up.problem
        rig.untouched()

    async def test_a_multicam_that_does_not_install(self, rig):
        """The prompter that did install waits beside it, unused, and is cleared away at the next start."""
        rig.publish(how={"multicam": "untried"})
        await rig.up.check()
        await rig.up.install(10)
        await rig.done()
        assert "new multicam doesn't start" in rig.up.problem and rig.pi.pointed() == OLD and not rig.restarted.exists()
        rig.up.tidy()
        rig.untouched()

    @pytest.mark.parametrize("where", ["fetch", "unpack", "mark", "change"])
    async def test_a_full_card(self, rig, monkeypatch, where):
        rig.publish()
        await rig.up.check()

        def full(*_, **__):
            raise OSError(28, "No space left on device")
        if where == "fetch":
            monkeypatch.setattr(releases, "check_download", full)
        elif where == "unpack":
            monkeypatch.setattr(releases, "unpack", full)
        elif where == "mark":
            monkeypatch.setattr(updates, "write_safely", full)
        else:
            monkeypatch.setattr(rig.up, "_write_change", full)
        await rig.up.install(10)
        await rig.done()
        assert rig.up.problem == "The card is full, so nothing was changed" and rig.up.phase == ""
        monkeypatch.undo()
        rig.up.tidy()
        rig.untouched()

    async def test_not_allowed_to_restart(self, rig):
        rig.publish()
        await rig.up.check()
        rig.up.restart = [sys.executable, "-c", "import sys; sys.exit(1)"]
        await rig.up.install(10)
        await rig.done()
        assert "isn't allowed to restart" in rig.up.problem and not (rig.pi.home / "apps/update.json").exists()

    async def test_power_lost_while_installing(self, rig):
        """A folder with no marker is nobody's: not run, not switched to, and cleared at the next start."""
        half = rig.pi.root("piprompter") / "1.1.0"
        (half / "src").mkdir(parents=True)
        (rig.pi.root("piprompter") / ".unpacking").mkdir()
        assert not rig.up.whole("piprompter", "1.1.0")
        rig.up.tidy()
        rig.untouched()


class TestGoingBack:
    async def after(self, rig):
        """As it is once an update has gone in: the "new" is what runs here, so the versions are named that way round."""
        rig.pi.put("piprompter", "0.9.0")
        rig.pi.put("multicam", "0.14.9")
        (rig.pi.home / "apps/update.json").write_text(json.dumps({
            "phase": "done", "at": 5, "from": {"piprompter": "0.9.0", "multicam": "0.14.9"}, "to": OLD}))
        await rig.up.look()

    async def test_switch_back(self, rig):
        assert rig.up.before() == {}
        await self.after(rig)
        assert rig.up.state()["back"] == {"piprompter": "0.9.0", "multicam": "0.14.9"}
        rig.pi.multicam_up()
        await rig.up.switch_back()
        await rig.done()
        assert rig.pi.state()["to"] == {"piprompter": "0.9.0", "multicam": "0.14.9"} and rig.pi.state()["back"] is True
        await asyncio.to_thread(rig.pi.start)
        assert await asyncio.to_thread(until, lambda: rig.pi.state()["phase"] == "done", 40)
        assert await asyncio.to_thread(rig.pi.running) == {"piprompter": "0.9.0", "multicam": "0.14.9"}
        assert rig.make().last() == {"ok": True, "message": "Switched back to the version before"}

    async def test_not_while_busy_nor_to_what_is_gone(self, rig):
        await self.after(rig)
        rig.work = "A script is being read"
        with pytest.raises(ReleaseError, match="being read"):
            await rig.up.switch_back()
        rig.work = ""
        (rig.pi.root("multicam") / "0.14.9" / "release.json").unlink()
        with pytest.raises(ReleaseError, match="no version before"):
            await rig.up.switch_back()

    async def test_the_one_before_is_kept_and_older_ones_go(self, rig):
        rig.pi.put("piprompter", "0.8.0")
        await self.after(rig)
        rig.up.tidy()
        assert {p.name for p in rig.pi.root("piprompter").iterdir() if p.is_dir() and not p.is_symlink()} == {"0.9.0", __version__}

    def test_a_failed_update_is_said(self, pi):
        (pi.home / "apps/update.json").write_text(json.dumps({"phase": "undone", "at": 5, "why": "the new version kept stopping"}))
        up = Updates(None, lambda: "", home=pi.home, settings=pi.settings, launched=True)
        assert not up.last()["ok"] and "kept stopping" in up.last()["message"]


# ------------------------------------------------------------------------------- the web


class TestFromAPage:
    @pytest.fixture
    async def site(self, tmp_path, monkeypatch):
        from aiohttp.test_utils import TestClient, TestServer

        from autocue.server import WebServer
        monkeypatch.chdir(tmp_path)
        server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"))
        asked = []

        async def install(number):
            asked.append(number)

        async def nothing(*_):
            asked.append("other")
        server.updates.install, server.updates.switch_back, server.updates.check, server.updates.seen = install, nothing, nothing, nothing
        client = TestClient(TestServer(server.app))
        await client.start_server()
        yield server, client, asked
        await client.close()

    async def test_it_says_how_things_stand(self, site):
        _, client, _ = site
        d = await (await client.get("/updates")).json()
        assert d["here"] is True and d["ready"] is False and d["running"] == {"piprompter": __version__} and d["offer"] is None

    async def test_only_a_number_goes_through(self, site):
        _, client, asked = site
        assert (await client.post("/updates/install", json={"number": 10, "url": "https://example.com", "command": "x"})).status == 200
        assert asked == [10]
        for body in ("", "x", "[]", "{}", "5", "null"):
            assert (await client.post("/updates/install", data=body)).status == 400
        assert (await client.post("/updates/anything")).status in (404, 405) and asked == [10]

    @pytest.mark.parametrize("what", ["check", "install", "back", "seen"])
    async def test_not_from_the_internet(self, site, what):
        """Nor by way of something that passes it on, nor from another site's page, nor through the PIN door."""
        server, client, asked = site
        for headers in ({"X-Forwarded-For": "8.8.8.8"}, {"Tailscale-User-Login": "x"}, {"Origin": "https://example.com"}):
            assert (await client.post(f"/updates/{what}", json={"number": 10}, headers=headers)).status == 403

        class Gate:
            def is_public(self, request):
                return True
        server.gate = Gate()
        assert not server._from_home(type("R", (), {"remote": "127.0.0.1", "headers": {}})())
        assert asked == []

    async def test_what_it_waits_for(self, site, monkeypatch):
        server, _, _ = site
        assert server._at_work() == ""
        server.is_prompting = True
        assert "being read" in server._at_work()
        server.is_prompting = False
        monkeypatch.setattr(server.recorder, "state", lambda: {"rolling": 1})
        assert "camera is recording" in server._at_work()
        monkeypatch.undo()
        monkeypatch.setattr(server.sound_check, "busy", lambda: True)
        assert "sound check" in server._at_work()
        monkeypatch.undo()
        server.footage.cards["x"] = {"state": "copying"}
        assert "copied from a camera" in server._at_work()
        server.footage.cards.clear()
        server.pipeline.jobs["s"] = {}
        monkeypatch.setattr(server.pipeline, "at_work", lambda stamp: True)
        assert "worked on or uploaded" in server._at_work()
        server.pipeline.jobs.clear()
        server.copying_out["s"] = 1
        assert "copying a recording" in server._at_work()
