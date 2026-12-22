"""
Signing on GitHub (.github/workflows/release.yml) and the tool that puts the key there (tools/release/key.ps1): the
workflow's own steps, run here with a throwaway key, and the tool with a pretend gh and a pretend clipboard.
"""

import base64
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
from pathlib import Path

import pytest
import yaml

from autocue import releases

from .test_releases import new_key

ROOT = Path(__file__).resolve().parent.parent
FLOW = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
JOBS = FLOW["jobs"]
pytestmark = pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="no ssh-keygen here")


class TestTheWorkflow:
    def test_only_a_version_tag_starts_it(self):
        assert FLOW[True] == {"push": {"tags": ["v[0-9]+.[0-9]+.[0-9]+"]}}      # "on" is True to YAML

    def test_only_the_signing_job_has_the_key_and_it_waits(self):
        assert [n for n, j in JOBS.items() if "secrets." in json.dumps(j)] == ["sign"]
        assert [n for n, j in JOBS.items() if "environment" in j] == ["sign"] and JOBS["sign"]["environment"] == "release"
        holds = [s for s in JOBS["sign"]["steps"] if "secrets." in json.dumps(s)]
        assert len(holds) == 1 and "run" in holds[0]        # one step, and not somebody else's action

    def test_the_signing_job_runs_none_of_our_code(self):
        text = json.dumps(JOBS["sign"])
        assert "checkout" not in text and "tools/" not in text and "pip " not in text and JOBS["sign"]["permissions"] == {}

    def test_permissions_and_pins(self):
        assert FLOW["permissions"] == {} and JOBS["make"]["permissions"] == {"contents": "read"}
        assert JOBS["publish"]["permissions"] == {"contents": "write"}
        used = [s["uses"] for j in JOBS.values() for s in j["steps"] if "uses" in s]
        assert used and all(re.fullmatch(r"actions/[a-z-]+@[0-9a-f]{40}", u) for u in used)

    def test_the_key_is_never_shown_or_kept(self):
        run = next(s["run"] for s in JOBS["sign"]["steps"] if "secrets." in json.dumps(s))
        assert "set -x" not in run and "/dev/shm" in run and "trap" in run
        assert not re.search(r"(echo|cat)\b.*(SIGNING_KEY\"?$|\$key)", run, re.M)
        assert all(s["with"]["path"] in ("made/", "signed/") for j in JOBS.values() for s in j["steps"] if "upload" in s.get("uses", ""))

    def test_nothing_published_is_replaced(self):
        for job in ("make", "publish"):
            assert any("already published" in s.get("run", "") and "exit 1" in s["run"] for s in JOBS[job]["steps"])
        assert "--clobber" not in json.dumps(FLOW) and "gh release upload" not in json.dumps(FLOW)


class TestSigning:
    """The two steps of the signing job, as they are written, against a GitHub of our own."""

    @pytest.fixture
    def rig(self, tmp_path):
        key, line = new_key(tmp_path)
        files = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                data = files.get(self.path)
                self.send_response(200 if data is not None else 404)
                self.end_headers()
                self.wfile.write(data or b"")

            def log_message(self, *_):
                pass
        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        r = type("Rig", (), {})()
        r.dir, r.key, r.line, r.files, r.port = tmp_path / "job", key, line, files, web.server_port
        (r.dir / "made").mkdir(parents=True)
        zipped = b"multicam"
        at = "/sleeypyshoes/multicam/releases/download/v0.15.0/multicam-viewer-v0.15.0.zip"
        files[at], files[at + ".sha256"] = zipped, hashlib.sha256(zipped).hexdigest().encode() + b"  multicam-viewer-v0.15.0.zip\n"
        r.at = at
        r.plan = {"piprompter": "1.1.0", "multicam": "0.15.0", "python": "3.13", "notes": "Better"}
        r.pack = lambda keys: self.pack(r.dir / "made", keys)
        r.pack(line)
        yield r
        web.shutdown()

    @staticmethod
    def pack(folder, keys):
        source = folder.parent.parent / "update_keys"
        source.write_text(keys, newline="\n")
        with tarfile.open(folder / "piprompter-v1.1.0.tar.gz", "w:gz") as t:
            t.add(source, "piprompter-1.1.0/src/autocue/update_keys")

    def write(self, rig, tag="v1.1.0"):
        (rig.dir / "made/plan.json").write_text(json.dumps(rig.plan))
        step = next(s for s in JOBS["sign"]["steps"] if "python3" in s.get("shell", ""))
        script = rig.dir.parent / "step.py"
        code = step["run"].replace("urlopen(url,", f"urlopen(url.replace('https://github.com', 'http://127.0.0.1:{rig.port}'),")
        assert code != step["run"]
        script.write_text(code, encoding="utf-8")
        return subprocess.run([sys.executable, "-I", str(script)], cwd=rig.dir, env={**os.environ, "TAG": tag}, capture_output=True, text=True)

    def sign(self, rig, key=None):
        step = next(s for s in JOBS["sign"]["steps"] if "secrets." in json.dumps(s))
        bash = shutil.which("bash") if os.name == "posix" else r"C:\Program Files\Git\bin\bash.exe"
        if not bash or not Path(bash).exists():
            pytest.skip("no bash here")
        (rig.dir / "shm").mkdir(exist_ok=True)
        code = step["run"] if os.name == "posix" else step["run"].replace("/dev/shm", "shm")
        secret = rig.key.read_text().rstrip("\n") if key is None else key         # gh takes the last newline off
        done = subprocess.run([bash, "-c", code], cwd=rig.dir, env={**os.environ, "SIGNING_KEY": secret}, capture_output=True, text=True)
        assert list((rig.dir / "shm").iterdir()) == []          # nothing left behind, whatever happened
        if secret:
            assert secret.splitlines()[1] not in done.stdout + done.stderr
        return done

    def test_what_it_signs_is_what_a_prompter_takes(self, rig):
        assert self.write(rig).returncode == 0
        done = self.sign(rig)
        assert done.returncode == 0, done.stderr
        data = (rig.dir / "signed/pi-release.json").read_bytes()
        keys = rig.dir.parent / "keys"
        keys.write_text(rig.line)
        releases.check_signature(data, (rig.dir / "signed/pi-release.json.sig").read_bytes(), keys)
        r = releases.read(data)
        assert r.pair() == {"piprompter": "1.1.0", "multicam": "0.15.0"} and r.notes == "Better" and r.python == "3.13"
        releases.check_download(rig.dir / "made/piprompter-v1.1.0.tar.gz", r.parts["piprompter"])
        assert sorted(p.name for p in (rig.dir / "signed").iterdir()) == ["pi-release.json", "pi-release.json.sig"]

    def test_what_it_refuses(self, rig):
        good = dict(rig.plan)
        assert "tag and the version" in self.write(rig, "v1.2.0").stderr
        for change, why in (({"piprompter": "1.1.0/../x"}, "version"), ({"multicam": "0.15"}, "multicam"), ({"notes": ""}, "notes"),
                            ({"python": "3.13; x"}, "Python"), ({"notes": 5}, "plan")):
            rig.plan = {**good, **change}
            done = self.write(rig)
            assert done.returncode and "Not signed" in done.stderr and why in done.stderr
        rig.plan = good
        rig.files[rig.at] = b"changed"
        assert "doesn't match its published" in self.write(rig).stderr
        rig.files[rig.at] = b"multicam"
        (rig.dir / "made/extra").write_text("x")
        assert "other files" in self.write(rig).stderr
        assert not (rig.dir / "signed").exists()

    def test_a_key_the_new_version_does_not_know(self, rig):
        """It would be the last update anybody could install."""
        _, other = new_key(rig.dir.parent, "other")
        rig.pack(other)
        assert self.write(rig).returncode == 0
        assert self.sign(rig).returncode != 0

    def test_no_key_or_half_a_key(self, rig):
        assert self.write(rig).returncode == 0
        assert "no SIGNING_KEY" in self.sign(rig, "").stderr
        assert self.sign(rig, rig.key.read_text()[:150]).returncode != 0


# ------------------------------------------------------------------------------ the tool

FAKE_GH = '''
import json, sys
from pathlib import Path
here = Path(__file__).parent
state = json.loads((here / "state.json").read_text())
args, sent = sys.argv[1:], sys.stdin.buffer.read()
with (here / "calls").open("a") as f: f.write(json.dumps(args) + "\\n")
def save(): (here / "state.json").write_text(json.dumps(state))
def out(x): print(json.dumps(x)); sys.exit(0)
def no(why): print(why, file=sys.stderr); sys.exit(1)
if args[0] == "auth": sys.exit(0 if state["signed_in"] else 1)
if args[0] == "secret":
    assert args == ["secret", "set", "SIGNING_KEY", "--env", "release", "--repo", "sleeypyshoes/PiPrompter"], args
    if state.get("refuse_secret"): no("HTTP 403")
    (here / "secret").write_bytes(sent); state["secret"] = True; save(); sys.exit(0)
method = args[args.index("--method") + 1] if "--method" in args else "GET"
path = next(a for a in args[1:] if a == "user" or a.startswith("repos/"))
e = "repos/sleeypyshoes/PiPrompter/environments/release"
if path == "user": out({"login": "someone", "id": 42, **state["user"]})
if path == "repos/sleeypyshoes/PiPrompter": out({"private": state["private"], "permissions": {"admin": state["admin"]}})
if path == e + "/secrets": out({"secrets": [{"name": "SIGNING_KEY"}] if state["secret"] else []}) if state["env"] else no("HTTP 404")
if path == e and method == "PUT":
    state["env"] = json.loads(sent); save(); out({})
if path == e:
    rev = [] if state.get("no_wait") else [{"type": "required_reviewers", "reviewers": [{"type": "User", "reviewer": {"id": r["id"]}} for r in state["env"]["reviewers"]]}]
    out({"protection_rules": rev + [{"type": "branch_policy"}]})
if path == e + "/deployment-branch-policies":
    if method == "POST": state["rules"].append(json.loads(sent)); save(); out({})
    out({"branch_policies": state["rules"]})
no("unexpected " + repr(args))
'''


@pytest.mark.skipif(os.name != "nt", reason="the tool is for Windows")
class TestTheKeyTool:
    @pytest.fixture
    def rig(self, tmp_path):
        folder = tmp_path / "tool"
        folder.mkdir()
        (folder / "gh.py").write_text(FAKE_GH)
        (folder / "gh.cmd").write_text(f'@"{sys.executable}" "%~dp0gh.py" %*\n')
        text = (ROOT / "tools/release/key.ps1").read_text(encoding="ascii")
        # A file for the clipboard (this is somebody's computer), and a password manager that copies what it was given
        board = "$PSScriptRoot\\clip.txt"
        text, n = re.subn(r"function Set-PrivateClipboard.*?\n}\n", lambda _: f'function Set-PrivateClipboard($Text) {{ [IO.File]::WriteAllText("{board}", $Text); [IO.File]::WriteAllText("$PSScriptRoot\\saved.txt", $Text) }}\n', text, flags=re.S)
        text, m = re.subn(r"function Get-ClipboardText .*?\n", lambda _: 'function Get-ClipboardText { if (Test-Path "$PSScriptRoot\\wrong") { Remove-Item "$PSScriptRoot\\wrong"; return "something else" }; [IO.File]::ReadAllText("$PSScriptRoot\\saved.txt") }\n', text)
        text, k = re.subn(r"function Clear-OurClipboard .*?\n", lambda _: f'function Clear-OurClipboard {{ if (Test-Path "{board}") {{ Remove-Item "{board}" }} }}\n', text)
        assert (n, m, k) == (1, 1, 1) and "Windows.Forms" not in text
        (folder / "key.ps1").write_text(text, encoding="ascii")
        (tmp_path / "temp").mkdir()
        r = type("Rig", (), {})()
        r.dir, r.temp = folder, tmp_path / "temp"
        r.state = {"signed_in": True, "user": {"two_factor_authentication": True}, "private": False, "admin": True, "secret": False, "env": None, "rules": []}
        return r

    def run(self, rig, *answers):
        (rig.dir / "state.json").write_text(json.dumps(rig.state))
        (rig.dir / "calls").write_text("")
        done = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(rig.dir / "key.ps1"), "-Gh", str(rig.dir / "gh.cmd")],
                              input="\n".join(answers) + "\n", capture_output=True, text=True, timeout=120, env={**os.environ, "TEMP": str(rig.temp), "TMP": str(rig.temp)})
        rig.state = json.loads((rig.dir / "state.json").read_text())
        assert list(rig.temp.glob("pp-*")) == [], done.stdout           # no key left on the PC, however it ended
        assert not (rig.dir / "clip.txt").exists()
        saved = (rig.dir / "saved.txt").read_text() if (rig.dir / "saved.txt").exists() else "PIPROMPTER-UPDATE-KEY:none"
        assert saved.split(":")[1] not in done.stdout + done.stderr + (rig.dir / "calls").read_text()
        assert "PRIVATE KEY" not in done.stdout + done.stderr
        return done

    def sent(self, rig):
        return (rig.dir / "secret").read_bytes() if (rig.dir / "secret").exists() else None

    def test_a_first_key(self, rig, tmp_path):
        done = self.run(rig, "1", "", "", "", "yes")
        assert done.returncode == 0, done.stdout + done.stderr
        assert rig.state["env"] == {"wait_timer": 0, "prevent_self_review": False, "reviewers": [{"type": "User", "id": 42}],
                                    "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}}
        assert rig.state["rules"] == [{"name": "v*", "type": "tag"}]
        saved = base64.b64decode((rig.dir / "saved.txt").read_text().split(":")[1])
        assert self.sent(rig) == saved and saved.startswith(b"-----BEGIN OPENSSH " + b"PRIVATE KEY-----")
        # What GitHub was given signs what the line for the prompter lets in
        key = tmp_path / "k"
        key.write_bytes(saved.rstrip(b"\n") + b"\n")
        os.chmod(key, 0o600)
        subprocess.run(["icacls", str(key), "/inheritance:r", "/grant:r", f"{os.environ['USERNAME']}:F"], capture_output=True, check=True)
        (tmp_path / "data").write_bytes(b"x")
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", releases.NAMESPACE, str(tmp_path / "data")], check=True, capture_output=True)
        releases.check_signature(b"x", (tmp_path / "data.sig").read_bytes(), rig.dir / "public key (safe to share).txt")

    def test_saying_no_sends_nothing(self, rig):
        assert self.run(rig, "1", "", "", "", "no").returncode == 1
        assert self.sent(rig) is None and rig.state["env"] is None
        assert self.run(rig, "9").returncode == 1 and self.run(rig, "1", "", "", "stop").returncode == 1

    def test_a_copy_that_was_not_saved_right(self, rig):
        (rig.dir / "wrong").write_text("")
        done = self.run(rig, "1", "", "", "", "", "yes")
        assert "not the same" in done.stdout and done.returncode == 0

    @pytest.mark.parametrize("change,words", [
        ({"signed_in": False}, "not signed in"), ({"admin": False}, "does not own"), ({"private": True}, "is private"),
        ({"user": {"two_factor_authentication": False}}, "two-factor sign-in is off")])
    def test_what_it_needs_first(self, rig, change, words):
        rig.state.update(change)
        done = self.run(rig, "1", "", "", "", "yes")
        assert done.returncode == 1 and words in done.stdout and self.sent(rig) is None and not (rig.dir / "saved.txt").exists()

    @pytest.mark.parametrize("change,words", [
        ({"no_wait": True}, "does not wait"), ({"rules": [{"name": "*", "type": "branch"}]}, "more than version tags"), ({"refuse_secret": True}, "refused the key")])
    def test_no_key_where_it_is_not_safe(self, rig, change, words):
        rig.state.update(change)
        done = self.run(rig, "1", "", "", "", "yes")
        assert done.returncode == 1 and words in done.stdout and self.sent(rig) is None

    def test_the_next_key_leaves_the_old_one_be_until_it_is_put_there(self, rig):
        self.run(rig, "1", "", "", "", "yes")
        first = self.sent(rig)
        done = self.run(rig, "1", "yes", "", "", "")
        assert done.returncode == 0 and "OLD key" in done.stdout and self.sent(rig) == first
        done = self.run(rig, "2", "", "yes")
        assert done.returncode == 0 and "REPLACE" in done.stdout
        assert self.sent(rig) == base64.b64decode((rig.dir / "saved.txt").read_text().split(":")[1]) != first

    @pytest.mark.parametrize("copied", ["hello", "PIPROMPTER-UPDATE-KEY:!!!", "PIPROMPTER-UPDATE-KEY:aGVsbG8=", ""])
    def test_putting_back_something_else(self, rig, copied):
        (rig.dir / "saved.txt").write_text(copied)
        (rig.dir / "state.json").write_text(json.dumps(rig.state))
        out = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(rig.dir / "key.ps1"), "-Gh", str(rig.dir / "gh.cmd")],
                             input="2\n\nyes\n", capture_output=True, text=True, timeout=120, env={**os.environ, "TEMP": str(rig.temp), "TMP": str(rig.temp)})
        assert out.returncode == 1 and "Nothing was changed" in out.stdout and self.sent(rig) is None and list(rig.temp.glob("pp-*")) == []
