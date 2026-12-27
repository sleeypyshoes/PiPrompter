"""
A power cut must not lose a recording's log or the settings: the files are
replaced in one step, never emptied and rewritten.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

import autocue.config as config_mod
import autocue.safefile as safefile
from autocue.config import load_config, save_config
from autocue.safefile import clear_parts, write_safely
from tests.test_judge import LINE_1, LINE_2, Rig


def power_cut(monkeypatch):
    """The power goes as the new text is being pushed to the drive."""
    def cut(fd):
        raise OSError("the power went")
    monkeypatch.setattr(safefile.os, "fsync", cut)


class TestWriteSafely:
    def test_the_new_text_takes_the_old_files_place(self, tmp_path):
        path = tmp_path / "a.json"
        path.write_text("old", encoding="utf-8")
        write_safely(path, "new")
        assert path.read_text(encoding="utf-8") == "new" and os.listdir(tmp_path) == ["a.json"]

    def test_it_is_pushed_to_the_drive_before_it_takes_the_place(self, tmp_path, monkeypatch):
        order = []
        real_sync, real_replace = os.fsync, os.replace
        monkeypatch.setattr(safefile.os, "fsync", lambda fd: (order.append("sync"), real_sync(fd))[1])
        monkeypatch.setattr(safefile.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1])
        write_safely(tmp_path / "a.json", "new")
        assert order == ["sync", "replace"]

    def test_a_power_cut_while_writing_leaves_the_old_file_whole(self, tmp_path, monkeypatch):
        """Opened with "w" the file was empty from the first moment of the write."""
        path = tmp_path / "a.json"
        path.write_text("the whole of the old file", encoding="utf-8")
        power_cut(monkeypatch)
        with pytest.raises(OSError):
            write_safely(path, "half of the n")
        assert path.read_text(encoding="utf-8") == "the whole of the old file"

    def test_line_endings_and_the_byte_order_mark_are_kept_as_asked(self, tmp_path):
        write_safely(tmp_path / "a.csv", "a,b\r\n", "utf-8-sig", "")
        write_safely(tmp_path / "a.jsonl", "{}\n", "utf-8", "\n")
        assert (tmp_path / "a.csv").read_bytes() == b"\xef\xbb\xbfa,b\r\n"
        assert (tmp_path / "a.jsonl").read_bytes() == b"{}\n"

    def test_what_a_cut_off_write_left_is_cleared_and_nothing_else(self, tmp_path):
        for name in ("lines_x.jsonl.part", "session_x.json.part", "C0001.MP4.part", "lines_x.jsonl"):
            (tmp_path / name).write_text("x", encoding="utf-8")
        assert clear_parts(tmp_path, ("session_*.json", "lines_*.jsonl", "cutlist_*.csv")) == 2
        assert sorted(os.listdir(tmp_path)) == ["C0001.MP4.part", "lines_x.jsonl"]     # a clip being copied is not ours


class TestTheRecordingsLog:
    async def one_take(self, tmp_path):
        rig = Rig(tmp_path)
        await rig.read(1, LINE_1)
        await rig.settle()
        return rig

    async def test_a_power_cut_during_the_next_save_keeps_the_log_as_it_was(self, tmp_path, monkeypatch, capsys):
        rig = await self.one_take(tmp_path)
        stamp = rig.check.stamp
        before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file() and stamp in p.name}
        assert set(before) == {f"lines_{stamp}.jsonl", f"cutlist_{stamp}.csv", f"session_{stamp}.json"}
        power_cut(monkeypatch)
        await rig.read(2, LINE_2)
        await rig.settle()
        assert len(rig.check.results) == 2                                   # the take is still in hand
        for name, data in before.items():
            assert (tmp_path / name).read_bytes() == data, name              # and the files are whole, as they were
        assert "couldn't write the log" in capsys.readouterr().out

    async def test_the_files_are_what_they_always_were(self, tmp_path):
        """Same bytes as before the change: one take a line, the cut list with its mark and CRLF."""
        rig = await self.one_take(tmp_path)
        stamp = rig.check.stamp
        lines = (tmp_path / f"lines_{stamp}.jsonl").read_bytes()
        assert lines.endswith(b"\n") and b"\r" not in lines and json.loads(lines.splitlines()[0])["id"] == 1
        cut = (tmp_path / f"cutlist_{stamp}.csv").read_bytes()
        assert cut.startswith(b"\xef\xbb\xbf") and cut.count(b"\r\n") == len(rig.cutlist())
        assert json.loads((tmp_path / f"session_{stamp}.json").read_text(encoding="utf-8"))["takes"] == 1

    async def test_leftovers_are_removed_when_the_recordings_are_listed(self, tmp_path):
        rig = await self.one_take(tmp_path)
        stamp = rig.check.stamp
        (tmp_path / f"lines_{stamp}.jsonl.part").write_text("half a li", encoding="utf-8")
        (tmp_path / f"session_{stamp}.json.part").write_text('{"vers', encoding="utf-8")
        assert [r["stamp"] for r in rig.check.recordings()] == [stamp]
        assert not list(tmp_path.glob("*.part"))

    async def test_a_log_with_a_damaged_last_line_still_opens(self, tmp_path, capsys):
        """A file half written before this fix: the take cut short is left out and the rest is kept."""
        rig = await self.one_take(tmp_path)
        await rig.read(2, LINE_2)
        await rig.settle()
        stamp = rig.check.stamp
        path = tmp_path / f"lines_{stamp}.jsonl"
        whole = path.read_bytes()
        path.write_bytes(whole[:-40])                                        # the second line is cut short
        again = Rig(tmp_path)
        assert again.check.adopt(stamp)
        assert [r["id"] for r in again.check.results] == [1]
        assert "damaged line was left out" in capsys.readouterr().out

    async def test_on_the_running_prompter_the_drive_is_waited_on_off_the_main_loop(self, tmp_path, monkeypatch):
        """Written by one thread, in order; settle() waits for what is still to be written."""
        rig = Rig(tmp_path)
        rig.check.write_in_thread = True
        threads, real = [], safefile.os.fsync

        def sync(fd):
            threads.append(threading.current_thread().name)
            real(fd)
        monkeypatch.setattr(safefile.os, "fsync", sync)
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.read(2, LINE_2)
        await rig.settle()
        rig.check.settle()
        assert threads and all(name.startswith("takes-log") for name in threads)
        lines = (tmp_path / f"lines_{rig.check.stamp}.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(line)["id"] for line in lines] == [1, 2]            # the last write is the latest state

    async def test_stopping_waits_for_the_log(self, tmp_path):
        """What follows a stop (the copy, the edit) reads the log from the drive."""
        rig = Rig(tmp_path)
        rig.check.write_in_thread = True
        await rig.read(1, LINE_1)
        await rig.check.end_session(rig.words)
        assert rig.check._written is None
        lines = (tmp_path / f"lines_{rig.check.stamp}.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1


class TestTheSettingsFile:
    def test_a_power_cut_while_saving_leaves_the_settings_whole(self, tmp_path, monkeypatch, capsys):
        path = tmp_path / ".autocue.yaml"
        config = load_config(path)
        assert save_config(config, path)
        before = path.read_bytes()
        power_cut(monkeypatch)
        config["host"] = "0.0.0.0"
        assert save_config(config, path) is False
        assert path.read_bytes() == before and yaml.safe_load(before)

    def test_a_leftover_is_removed_the_first_time_the_file_is_read(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config_mod, "_PARTS_CLEARED", set())
        path = tmp_path / ".autocue.yaml"
        assert save_config(load_config(path), path)
        part = tmp_path / ".autocue.yaml.part"
        monkeypatch.setattr(config_mod, "_PARTS_CLEARED", set())
        part.write_text("host: 0.0", encoding="utf-8")
        load_config(path)
        assert not part.exists()
        part.write_text("a save in hand", encoding="utf-8")       # later reads leave a save that is being made alone
        load_config(path)
        assert part.exists()


WRITER = """
import json, sys, time
from pathlib import Path
from autocue import shoot, suite
what, folder, me, go = sys.argv[1], Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
Path(str(go) + me).touch()
while not go.exists():
    time.sleep(0.001)
for n in range(25):
    if what == "shoot":
        said = shoot.write(folder, "Intro", 1.7e9, 25, [], [{"id": f"{me}-{n}"}], [])
        assert said == "", said
    else:
        def add(old):
            time.sleep(0.002)
            return {**old, f"{me}-{n}": 1}
        suite._write(folder / "apps" / "piprompter.json", add)
"""

HOLDER = """
import os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)
if sys.platform == "win32":
    import msvcrt
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
else:
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(60)
"""


def another(code, *args, **more):
    env = {**os.environ, "PYTHONPATH": str(Path(safefile.__file__).parent.parent)}
    return subprocess.Popen([sys.executable, "-c", code, *map(str, args)], env=env, text=True, **more)


class TestLocked:
    """Files that the suite's other apps write too."""

    @pytest.mark.parametrize("what", ["shoot", "suite"])
    def test_two_programs_writing_at_once_lose_nothing_of_each_others(self, what, tmp_path):
        folder, go = tmp_path / "shared", tmp_path / "go"
        folder.mkdir()
        both = [another(WRITER, what, folder, me, go, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for me in "ab"]
        until = time.monotonic() + 30
        while not all(Path(str(go) + me).exists() for me in "ab") and time.monotonic() < until:
            time.sleep(0.01)
        go.touch()
        said = [p.communicate(timeout=60)[0] for p in both]
        assert [p.returncode for p in both] == [0, 0] and said == ["", ""], said
        wanted = {f"{me}-{n}" for me in "ab" for n in range(25)}
        if what == "shoot":
            path = folder / "shoot.json"
            assert {t["id"] for t in json.loads(path.read_text(encoding="utf-8"))["takes"]} == wanted
        else:
            path = folder / "apps" / "piprompter.json"
            assert set(json.loads(path.read_text(encoding="utf-8"))) == wanted
        assert sorted(p.name for p in path.parent.iterdir()) == [path.name, path.name + ".lock"]      # the lock stays, and no parts

    def test_another_apps_lock_is_kept_to_and_ends_with_that_app(self, tmp_path):
        """HOLDER is written out as the suite's rule says, without our code."""
        path = tmp_path / "shoot.json"
        holder = another(HOLDER, str(path) + ".lock", stdout=subprocess.PIPE)
        try:
            assert holder.stdout.readline().strip() == "held"
            with pytest.raises(TimeoutError, match="another program is using shoot.json"), safefile.locked(path, 0.2):
                pass
        finally:
            holder.kill()
            holder.communicate()
        with safefile.locked(path, 5):
            pass

    def test_one_that_saves_again_and_again_lets_the_others_have_a_turn(self, tmp_path):
        """On a slow disk it took the lock straight back, and the other gave up and lost its change (Windows, 27 Dec 2026)."""
        path, done, started = tmp_path / "a.json", threading.Event(), threading.Event()

        def busy():
            while not done.is_set():
                with safefile.locked(path):
                    started.set()
                    time.sleep(0.1)
        other = threading.Thread(target=busy)
        other.start()
        try:
            assert started.wait(5)
            for _ in range(3):
                with safefile.locked(path, 1.5):
                    pass
        finally:
            done.set()
            other.join()

    def test_a_write_that_fails_lets_go(self, tmp_path):
        with pytest.raises(ValueError), safefile.locked(tmp_path / "a.json"):
            raise ValueError
        with safefile.locked(tmp_path / "a.json", 0):
            pass


class TestForItsOwnerOnly:
    @pytest.mark.skipif(os.name == "nt", reason="Windows keeps who may read a file another way")
    def test_the_settings_file_is_private(self, tmp_path):
        """The internet entrance's PIN is in the settings: nobody else on the computer reads them."""
        from autocue.config import load_config, save_config
        path = tmp_path / ".autocue.yaml"
        assert save_config(load_config(path), path) and path.stat().st_mode & 0o777 == 0o600
        os.chmod(path, 0o644)                      # one from before this, or edited by hand
        assert save_config(load_config(path), path) and path.stat().st_mode & 0o777 == 0o600
        other = tmp_path / "other.txt"
        write_safely(other, "x")
        assert other.stat().st_mode & 0o077            # and nothing else is changed by it
