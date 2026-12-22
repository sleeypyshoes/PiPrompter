"""
A release and how one is known to be genuine (releases.py, tools/release): the signature, the signed file,
the download, and unpacking it. Keys here are made for the test and thrown away.
"""

import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from autocue import __version__, releases
from autocue.releases import ReleaseError

ROOT = Path(__file__).resolve().parent.parent
needs_ssh = pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="no ssh-keygen here")


def tool(name):
    sys.path.insert(0, str(ROOT / "tools" / "release"))
    spec = importlib.util.spec_from_file_location(f"release_{name}", ROOT / "tools" / "release" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def new_key(folder, name="key"):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(folder / name)], check=True)
    public = " ".join((folder / f"{name}.pub").read_text().split()[:2])
    return folder / name, f'{releases.SIGNER} namespaces="{releases.NAMESPACE}" {public}\n'


def signed(key, data, folder, space=releases.NAMESPACE):
    file = folder / "to-sign"
    file.write_bytes(data)
    (folder / "to-sign.sig").unlink(missing_ok=True)
    subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", space, str(file)], check=True, capture_output=True)
    return (folder / "to-sign.sig").read_bytes()


def manifest(**change):
    def part(app, ver, file):
        return {"version": ver, "file": file, "url": releases.download_url(app, ver, file), "size": 10, "sha256": "a" * 64}
    d = {"format": 1, "number": 5, "notes": "Better", "needs": {"python": "3.13", "machine": "aarch64"}, "apps": {
        "piprompter": part("piprompter", "1.1.0", "piprompter-v1.1.0.tar.gz"),
        "multicam": part("multicam", "0.15.0", "multicam-viewer-v0.15.0.zip")}}
    d.update(change)
    return d


@needs_ssh
class TestSignature:
    @pytest.fixture
    def rig(self, tmp_path):
        key, line = new_key(tmp_path)
        keys = tmp_path / "keys"
        keys.write_text("# a note\n" + line)
        return tmp_path, key, keys

    def test_ours_passes(self, rig):
        folder, key, keys = rig
        releases.check_signature(b"hello", signed(key, b"hello", folder), keys)

    @pytest.mark.parametrize("data", [b"hellO", b"hello\n", b""])
    def test_one_changed_byte_is_refused(self, rig, data):
        folder, key, keys = rig
        with pytest.raises(ReleaseError, match="isn't signed"):
            releases.check_signature(data, signed(key, b"hello", folder), keys)

    def test_another_key_is_refused(self, rig):
        folder, _, keys = rig
        other, _ = new_key(folder, "other")
        with pytest.raises(ReleaseError, match="isn't signed"):
            releases.check_signature(b"hello", signed(other, b"hello", folder), keys)

    def test_a_signature_for_something_else_is_refused(self, rig):
        """Our own key, but signing a file of another kind."""
        folder, key, keys = rig
        with pytest.raises(ReleaseError, match="isn't signed"):
            releases.check_signature(b"hello", signed(key, b"hello", folder, "file"), keys)

    @pytest.mark.parametrize("sig", [b"", b"nonsense", b"-----BEGIN SSH SIGNATURE-----\nAAAA\n-----END SSH SIGNATURE-----\n"])
    def test_no_signature_is_refused(self, rig, sig):
        with pytest.raises(ReleaseError):
            releases.check_signature(b"hello", sig, rig[2])

    def test_changing_the_key(self, rig):
        """Both lines while the new key comes in, then the new one alone: the old key no longer counts."""
        folder, old, keys = rig
        new, line = new_key(folder, "new")
        keys.write_text(keys.read_text() + line)
        for key in (old, new):
            releases.check_signature(b"x", signed(key, b"x", folder), keys)
        keys.write_text(line)
        releases.check_signature(b"x", signed(new, b"x", folder), keys)
        with pytest.raises(ReleaseError):
            releases.check_signature(b"x", signed(old, b"x", folder), keys)

    def test_with_no_key_nothing_passes(self, rig):
        folder, key, keys = rig
        keys.write_text("# none yet\n")
        with pytest.raises(ReleaseError, match="no update key"):
            releases.check_signature(b"x", signed(key, b"x", folder), keys)
        with pytest.raises(ReleaseError, match="no update key"):
            releases.check_signature(b"x", b"", folder / "missing")


class TestManifest:
    def test_a_good_one(self):
        r = releases.read(json.dumps(manifest()).encode())
        assert r.pair() == {"piprompter": "1.1.0", "multicam": "0.15.0"} and r.notes == "Better" and r.number == 5

    @pytest.mark.parametrize("change", [
        {"number": 0}, {"needs": None}, {"needs": {"python": "3", "machine": "x"}}, {"number": "5"}, {"number": True}, {"notes": None}, {"apps": {}}, {"apps": []},
        {"apps": {"piprompter": manifest()["apps"]["piprompter"]}}, {"apps": {**manifest()["apps"], "other": {}}}])
    def test_anything_out_of_place_is_refused(self, change):
        with pytest.raises(ReleaseError):
            releases.read(json.dumps(manifest(**change)).encode())

    @pytest.mark.parametrize("key,value", [
        ("version", "1.1"), ("version", "1.1.0; reboot"), ("version", "../1.1.0"), ("size", 0), ("size", releases.BIGGEST + 1), ("size", "10"),
        ("sha256", "A" * 64), ("sha256", "a" * 63), ("file", "../x.tar.gz"), ("file", ""), ("url", "http://github.com/x"),
        ("url", "https://github.com/someone/PiPrompter/releases/download/v1.1.0/piprompter-v1.1.0.tar.gz")])
    def test_a_program_out_of_place_is_refused(self, key, value):
        d = manifest()
        d["apps"]["piprompter"][key] = value
        with pytest.raises(ReleaseError):
            releases.read(json.dumps(d).encode())

    @pytest.mark.parametrize("data", [b"", b"{", b"[]", b"null", b"\xff\xfe", b"[" * 100_000])
    def test_rubbish_is_refused(self, data):
        with pytest.raises(ReleaseError):
            releases.read(data)

    def test_a_later_format_says_so(self):
        with pytest.raises(ReleaseError, match="newer PiPrompter"):
            releases.read(json.dumps(manifest(format=2)).encode())


class TestUnpack:
    def tar(self, path, *members):
        with tarfile.open(path, "w:gz") as t:
            for name, kind in members:
                m = tarfile.TarInfo(name)
                m.type = kind
                m.linkname = "/etc/passwd"
                m.size = 2 if kind == tarfile.REGTYPE else 0
                t.addfile(m, io.BytesIO(b"hi") if m.size else None)
        return path

    def test_a_good_one_starts_in_its_one_folder(self, tmp_path):
        at = releases.unpack(self.tar(tmp_path / "a.tar.gz", ("p-1/", tarfile.DIRTYPE), ("p-1/src/x.py", tarfile.REGTYPE)), tmp_path / "out")
        assert at == tmp_path / "out" / "p-1" and (at / "src" / "x.py").read_bytes() == b"hi"

    @pytest.mark.parametrize("name,kind", [
        ("../x", tarfile.REGTYPE), ("/tmp/x", tarfile.REGTYPE), ("a/../../x", tarfile.REGTYPE), ("C:x", tarfile.REGTYPE),
        ("a\\..\\x", tarfile.REGTYPE), ("x", tarfile.SYMTYPE), ("x", tarfile.LNKTYPE), ("x", tarfile.FIFOTYPE), ("x", tarfile.CHRTYPE)])
    def test_tar_tricks_are_refused(self, tmp_path, name, kind):
        with pytest.raises(ReleaseError):
            releases.unpack(self.tar(tmp_path / "a.tar.gz", (name, kind)), tmp_path / "out")
        assert not (tmp_path / "x").exists()

    def test_zip_tricks_are_refused(self, tmp_path):
        for i, name in enumerate(["../x", "/x", "a/../../x"]):
            with zipfile.ZipFile(tmp_path / f"{i}.zip", "w") as z:
                z.writestr(name, "hi")
            with pytest.raises(ReleaseError):
                releases.unpack(tmp_path / f"{i}.zip", tmp_path / f"out{i}")
        with zipfile.ZipFile(tmp_path / "link.zip", "w") as z:
            info = zipfile.ZipInfo("x")
            info.external_attr = 0o120777 << 16
            z.writestr(info, "/etc/passwd")
        with pytest.raises(ReleaseError):
            releases.unpack(tmp_path / "link.zip", tmp_path / "out-link")

    def test_one_that_unpacks_too_big_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setattr(releases, "UNPACKED", 3)
        with pytest.raises(ReleaseError, match="bigger"):
            releases.unpack(self.tar(tmp_path / "a.tar.gz", ("a", tarfile.REGTYPE), ("b", tarfile.REGTYPE)), tmp_path / "out")

    def test_cut_short(self, tmp_path):
        whole = self.tar(tmp_path / "a.tar.gz", *[(f"f{i}", tarfile.REGTYPE) for i in range(50)])
        for i, keep in enumerate((0, 10, whole.stat().st_size // 2)):
            (tmp_path / f"cut{i}.tar.gz").write_bytes(whole.read_bytes()[:keep])
            with pytest.raises(ReleaseError):
                releases.unpack(tmp_path / f"cut{i}.tar.gz", tmp_path / f"out{i}")

    def test_the_download_must_match(self, tmp_path):
        f = tmp_path / "f"
        f.write_bytes(b"0123456789")
        part = releases.Part("piprompter", "1.0.0", "f", "", 10, releases.sha256(f))
        releases.check_download(f, part)
        for wrong in (b"012345678", b"0123456780"):
            f.write_bytes(wrong)
            with pytest.raises(ReleaseError, match="damaged"):
                releases.check_download(f, part)


class TestReady:
    def test_one_version_everywhere(self):
        releases.version(__version__)
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        assert 'dynamic = ["version"]' in text and "\nversion = \"" not in text

    def test_every_package_is_pinned_to_its_files(self):
        """What the prompter needs is in the lock, each with a checksum."""
        lock = (ROOT / "pi" / "requirements.lock").read_text(encoding="utf-8")
        entries = [e for e in lock.replace("\\\n", " ").splitlines() if e.strip() and not e.startswith("#")]
        assert len(entries) > 30 and all("==" in e and "--hash=sha256:" in e for e in entries)
        have = {e.split("==")[0].lower() for e in entries}
        assert {"vosk", "sounddevice", "websockets", "rapidfuzz", "markdown", "aiohttp", "pyyaml", "num2words", "numpy",
                "anthropic", "bleak", "pyftpdlib"} <= have
        for wheel in (ROOT / "pi" / "wheels").glob("*.whl"):
            assert releases.sha256(wheel) in lock

    def test_no_key_of_ours_in_the_repository(self):
        listed = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True)
        if listed.returncode:
            pytest.skip("not a git folder")
        assert not [f for f in listed.stdout.splitlines() if "signing-key" in f or f.endswith((".pem", ".pfx"))]

    def test_the_check_finds_private_things_and_leaves_made_up_ones(self):
        check = tool("check")
        key = b"-----BEGIN OPENSSH " + b"PRIVATE KEY-----"
        assert check.look(key, []) == ["a private key"]
        assert check.look(b"write to jo.bloggs@gm" + b"ail.com", []) == ["an email address"]
        assert check.look(b"C:\\Users" + b"\\jobloggs\\x", []) == ["a home folder"]
        assert check.look(b"at 100.101" + b".102.103", []) == ["a Tailscale address"]
        assert check.look(b"The Bloggs-Wifi one", [b"bloggs-wifi"]) == ["a word on your private list"]
        assert check.look(b"me@gmail.com 00:00:00:00:00:00 192.168.1.50 unbloggs-wifis", [b"bloggs-wifi"]) == []
        assert check.FILES.search("pi/hotspot.conf") and check.FILES.search("a/CRSDK/x.h") and not check.FILES.search("src/autocue/config.py")
