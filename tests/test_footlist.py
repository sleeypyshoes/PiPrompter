"""The Footage panel's one list: every clip, its state, and whether the card can come out (footlist.py)."""
from __future__ import annotations

import asyncio

from autocue import footlist
from autocue.ingest import Footage
from autocue.pipeline import Pipeline
from tests import test_clip_by_hand as t

NOW = 1797957000.0
A, B = "2026-12-22_16-22-25", "2026-12-22_16-12-54"
BLANK = {"state": "waiting", "asked": False}


def job(name, state=BLANK, footage=None):
    return {"name": name, "stages": {"ingest": dict(state)}, "facts": {"footage": footage or {}}}


def clip(size=100, at=NOW - 60, proxy=False):
    return {"size": size, "in": "ILCE-7M4", "from": "Card", "proxy": proxy, "at": at}


def build(jobs, copying=None, waiting=(), unmatched=(), receiving=(), cut_off=(), card=True, paused=False, left=()):
    return footlist.build(jobs, copying, list(waiting), list(unmatched), list(receiving), list(cut_off), card, paused, NOW, left=list(left))


class TestTheLine:
    def test_the_card_stays_in_until_all_is_copied(self):
        copying = {"stamp": A, "since": NOW - 10, "clips": [
            {"name": "C0001.MP4", "camera": "ILCE-7M3", "size": 100, "did": 200, "speed": 9.0, "kept": True},
            {"name": "C0002.MP4", "camera": "ILCE-7M3", "size": 100, "did": 50, "speed": 9.0},
            {"name": "C0003.MP4", "camera": "ILCE-7M3", "size": 100, "did": 0, "speed": 0.0}]}
        got = build({A: job("TEST FTP", {"state": "running", "asked": True}, {"ILCE-7M3/C0001.MP4": clip()})}, copying)
        assert (got["line"], got["look"], got["count"]) == ("Still copying, leave the card in", "busy", "1 of 3 clips in")
        assert [(r["name"], r["state"], r["to"]) for r in got["rows"]] == [
            ("C0002.MP4", "arriving", "TEST FTP"), ("C0003.MP4", "waiting", "TEST FTP"), ("C0001.MP4", "safe", "TEST FTP")]
        assert got["rows"][0]["done"] == 0.25 and got["rows"][0]["left"] == 6 and got["rows"][1]["left"] == 14     # 250 done in 10 s
        copying["clips"][1]["did"] = 150
        assert build({A: job("TEST FTP")}, copying)["rows"][0]["state"] == "checking"

    def test_a_clip_whose_proxy_is_still_coming_is_one_line(self):
        copying = {"stamp": A, "since": NOW - 10, "clips": [
            {"name": "C0004.MP4", "camera": "ILCE-7M4", "size": 100, "did": 150, "speed": 9.0, "key": "ILCE-7M4/C0004.MP4"}]}
        got = build({A: job("TEST FTP", {"state": "running", "asked": True}, {"ILCE-7M4/C0004.MP4": clip()})}, copying)
        assert [r["state"] for r in got["rows"]] == ["checking"] and got["count"] == "0 of 1 clip in"

    def test_then_it_may_come_out(self):
        jobs = {A: job("TEST FTP", {"state": "done"}, {"ILCE-7M4/C0004.MP4": clip(), "ILCE-7M4/C0004S03.MP4": clip(proxy=True), "ILCE-7M4/C0004M01.XML": clip()})}
        got = build(jobs)
        assert (got["line"], got["look"], got["count"]) == ("All copied, safe to take the card out", "ok", "1 of 1 clip in")
        assert build(jobs, card=False)["line"] == "All copied and safe" and build({}, card=False)["line"] == "Nothing coming in"

    def test_a_clip_nobody_knows_the_place_of_keeps_it_in(self):
        stray = {"dev": "d", "id": "x", "name": "C0001.MP4", "camera": "ILCE-7M4", "size": 5}
        got = build({A: job("TEST FTP", footage={"ILCE-7M4/C0004.MP4": clip()})}, unmatched=[stray])
        assert got["line"] == "Say where 1 clip belongs, leave the card in until then" and got["look"] == "ask"
        assert "leave the card" not in build({}, unmatched=[{**stray, "wifi": True}])["line"]

    def test_a_failure_says_why_and_is_not_called_copied(self):
        due = {"name": "C0002.MP4", "camera": "ILCE-7M3", "size": 5, "stamp": A}
        got = build({A: job("TEST FTP", {"state": "failed", "asked": True, "message": "C0002.MP4 did not copy faithfully: try again"})}, waiting=[due])
        assert got["line"] == "1 clip didn't copy, leave the card in" and got["rows"][0]["why"].startswith("C0002.MP4 did not copy")
        got = build({}, cut_off=["C0009.MP4"], card=False)
        assert got["rows"][0]["state"] == "failed" and "send it again" in got["rows"][0]["why"]
        assert build({}, cut_off=["C0009.MP4"], card=True)["line"] == "1 clip didn't copy"      # the card has nothing to do with it

    def test_a_stopped_clip_is_never_called_safe(self):
        """With the rest copied, the line says what isn't here, and each such clip has its row."""
        jobs = {A: job("TEST FTP", footage={"ILCE-7M4/C0004.MP4": clip()})}
        got = build(jobs, left=[{"id": "start:1:a", "name": "C0006.MP4", "wifi": True}], card=False)
        assert got["line"] == "The rest is copied. 1 clip you stopped is not here" and got["look"] == "ask" and got["count"] == "1 of 2 clips in"
        got = build(jobs, left=[{"id": "1:a", "name": "C0006.MP4", "say": "On Card"}], card=True)
        assert got["line"] == "The rest is copied. 1 clip you didn't copy is only on the card" and got["rows"][-1]["word"] == "Not kept"

    def test_over_wifi_the_size_is_not_known_until_it_is_here(self):
        got = build({}, receiving=[{"name": "C0001.MP4", "camera": "A7 IV", "size": None, "got": 5_000_000, "speed": 12_000_000}], card=False)
        assert got["line"] == "Still coming in over Wi-Fi, leave the camera on" and got["rows"][0]["got"] == 5_000_000

    def test_not_asked_for_yet_and_while_recording(self):
        due = {"name": "C0002.MP4", "camera": "ILCE-7M3", "size": 5, "stamp": A}
        assert build({A: job("TEST FTP")}, waiting=[due])["line"] == "1 clip not copied yet, leave the card in"
        asked = {A: job("TEST FTP", {"state": "waiting", "asked": True})}
        assert build(asked, waiting=[due], paused=True)["line"] == "Copying waits while you record. Leave the card in"

    def test_yesterday_is_not_counted_with_today(self):
        old = {"ILCE-7M4/C0001.MP4": clip(at=NOW - 3 * 86400)}
        assert build({A: job("Today", footage={"ILCE-7M4/C0004.MP4": clip()}), B: job("Before", footage=old)})["count"] == "1 of 1 clip in"
        assert build({B: job("Before", footage=old)})["rows"][0]["name"] == "C0001.MP4"      # nothing newer: the latest


class TestAlreadyHere:
    """28 Dec 2026: a clip put in its session on the Pi was called "Arriving", with a speed, and taken for a new one from the camera."""
    HERE = {"name": "C20261223_0006.MP4", "camera": "ILCE-7M4", "size": 100, "did": 50, "speed": 27e6, "ours": True}

    def test_it_is_filed_and_not_arriving(self):
        got = build({A: job("Clip C20261223_0006")}, {"stamp": A, "since": NOW - 10, "clips": [self.HERE]}, card=False)
        assert (got["line"], got["look"]) == ("Filing clips that are here already", "busy")
        row = got["rows"][0]
        assert row["word"] == "Filing" and "MB/s" not in row["about"] and row["about"].startswith("ILCE-7M4 · 1 MB · already on this machine")

    def test_a_card_beside_it_is_still_to_be_left_in(self):
        """Only what is here already may be said to be filed: never of a card that is being read."""
        from_card = {"name": "C0001.MP4", "camera": "ILCE-7M3", "size": 100, "did": 50, "speed": 9.0}
        got = build({A: job("TEST FTP")}, {"stamp": A, "since": NOW - 10, "clips": [self.HERE, from_card]})
        assert got["line"] == "Still copying, leave the card in" and [r["word"] for r in got["rows"]] == ["Filing", "Arriving"]

    def test_the_camera_stays_on_while_one_comes_over_wifi(self):
        coming = {"name": "C0002.MP4", "camera": "Over Wi-Fi", "size": None, "got": 10, "speed": 5}
        got = build({A: job("TEST FTP")}, {"stamp": A, "since": NOW - 10, "clips": [self.HERE]}, receiving=[coming], card=False)
        assert got["line"] == "Still copying" and [r["word"] for r in got["rows"]] == ["Filing", "Arriving"]


class TestAsItCopies:
    async def test_a_card_from_plugged_in_to_safe(self, tmp_path, monkeypatch):
        from autocue import ingest
        monkeypatch.setattr(ingest, "clip_seconds", lambda p: 93.1)
        monkeypatch.setattr(ingest, "has_sound", lambda p: True)
        t.recording(tmp_path / "takes", t.TEST)
        stop = t.ROLLS[t.TEST][0][1]
        t.card(tmp_path / "a74", {"C0004": (stop + t.BEHIND, 93.1)}, "ILCE-7M4")
        q = Pipeline(tmp_path / "takes")
        q.poll = 0.01
        q.sync([{"stamp": t.TEST, "name": "TEST FTP"}])
        foot = Footage(q, tmp_path / "takes", volumes=t.Volumes(a74=tmp_path / "a74"))
        foot.configure({"card": True, "auto": False})
        await foot.scan()
        assert foot.coming()["line"] == "1 clip not copied yet, leave the card in"
        said = []

        async def moved_on():
            foot._said = 0.0
            said.append(foot.coming())
        foot.moved_on = moved_on
        q.ask(t.TEST, "ingest")
        q.start()
        for _ in range(500):
            await asyncio.sleep(0.01)
            if q.jobs[t.TEST]["stages"]["ingest"]["state"] == "done":
                break
        await foot.scan()
        await q.stop()
        assert {s["line"] for s in said} == {"Still copying, leave the card in"} and said[0]["rows"][0]["to"] == "TEST FTP"
        end = foot.coming()
        assert end["line"] == "All copied, safe to take the card out" and end["count"] == "1 of 1 clip in"
        assert end["rows"][0]["state"] == "safe" and end["rows"][0]["at"] and foot.copying is None

    async def test_a_clip_that_fits_nothing_can_be_a_recording_of_its_own(self, tmp_path, monkeypatch):
        """C20261222_0001: of the read whose sound was thrown away."""
        from autocue import ingest
        from autocue.linecheck import LineCheck
        monkeypatch.setattr(ingest, "clip_seconds", lambda p: 26.0)
        monkeypatch.setattr(ingest, "has_sound", lambda p: True)
        takes = tmp_path / "takes"
        takes.mkdir()
        t.card(tmp_path / "a74", {"C0003": t.STRAY}, "ILCE-7M4")
        check, q = LineCheck(takes, None), Pipeline(takes)
        q.poll = 0.01
        foot = Footage(q, takes, volumes=t.Volumes(a74=tmp_path / "a74"), refresh=lambda: q.sync(check.recordings()))
        await foot.scan()
        stray = foot.unmatched[0]
        assert foot.pick(stray["dev"], stray["id"], "new") == ""
        q.start()
        for _ in range(500):
            await asyncio.sleep(0.01)
            if any(j["facts"].get("footage") for j in q.jobs.values()) and not any(q.at_work(s) for s in q.jobs):
                break
        await foot.scan()
        await q.stop()
        assert [r["name"] for r in check.recordings()] == ["Clip C0003"] and foot.unmatched == []
        assert foot.coming()["line"] == "All copied, safe to take the card out"


class TestFromOtherDevices:
    """A camera of another device filmed it, and Multicam brings it over the Wi-Fi (borrowed)."""
    CLIP = {"camera": "iPad front", "machine": "iPad", "name": "a.mov", "size": 3_400_000_000, "got": 2_100_000_000, "speed": 10_000_000, "state": "coming", "why": None}

    def made(self, at=NOW - 5, **about):
        return footlist.build({A: job("TEST")}, None, [], [], [], [], False, False, NOW, borrowing=footlist.borrowed({"at": at, "clips": [{**self.CLIP, **about}]}, NOW))

    def test_one_on_its_way_says_where_from_and_how_far(self):
        """The row has a bar and the words of the drawing, and the top line says what must stay open."""
        got = self.made()
        [row] = got["rows"]
        assert (row["state"], row["done"], row["left"]) == ("arriving", 0.618, 130)
        assert row["about"].startswith("iPad front, on the iPad · Over your Wi-Fi, 2.1 of 3.4 GB") and row["about"].endswith("Keep Studio open on the iPad")
        assert (got["line"], got["look"]) == ("Still coming in over Wi-Fi, keep Studio open on the iPad", "busy")

    def test_a_machine_with_a_name_is_called_by_it(self):
        """Not "the Desktop"."""
        assert self.made(machine="Desktop")["line"].endswith("open on Desktop")

    def test_one_that_cannot_come_says_why(self):
        """It is not called copied, and nothing is said to be moving."""
        got = self.made(state="away", why="This machine's disk is too full for it")
        assert (got["line"], got["look"]) == ("1 clip still on the iPad", "ask")
        assert got["rows"][0]["state"] == "away" and got["rows"][0]["why"] == "This machine's disk is too full for it"

    def test_an_old_note_moves_nothing(self):
        """Multicam was closed half way."""
        [row] = self.made(at=NOW - 600)["rows"]
        assert row["state"] == "away" and row["why"] == "It goes on when Cameras is open on this machine" and row["left"] is None

    def test_a_damaged_note_is_no_matter(self):
        """Whatever is in the file, the list is drawn."""
        for said in (None, [], {}, {"at": "x", "clips": []}, {"at": NOW, "clips": 3}, {"at": NOW, "clips": [1, {}, {"name": "a"}]}):
            assert footlist.borrowed(said, NOW) == []
