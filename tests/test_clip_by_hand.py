"""A clip goes with a recording only on good evidence; otherwise it waits to be told, and a wrong one can be moved."""

import asyncio
import json
import os

import pytest

from autocue import ingest
from autocue.conform import cameras
from autocue.ingest import Footage
from autocue.pipeline import Pipeline

NIGHT, TEST = "2026-12-22_01-20-14", "2026-12-22_16-22-25"
T0 = 1_797_902_414.0                # 22 December 2026, 01:20:14
BEHIND = -3559                      # how far out the A7 IV's clock was
ROLLS = {NIGHT: [(T0 + 4, T0 + 31), (T0 + 200, T0 + 238)], TEST: [(T0 + 54_132, T0 + 54_225)]}


def recording(folder, stamp, cams=("A7IV", "A7III", "Nano")):
    folder.mkdir(parents=True, exist_ok=True)
    events, lines = [], []
    for on, off in ROLLS[stamp]:
        for n, cam in enumerate(cams):
            events += [{"t": on + n / 5, "camera": cam, "event": "recording"}, {"t": off + n / 5, "camera": cam, "event": "stopped"}]
        lines += [{"id": len(lines) + n, "at": on + (off - on) * n / 4} for n in range(1, 4)]
    (folder / f"session_{stamp}.json").write_text(json.dumps({"events": events}), encoding="utf-8")
    (folder / f"lines_{stamp}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def card(root, clips, model):
    """A Sony card: {name: (when it was written, by its own clock, and how long it runs)}."""
    folder, sub = root / "PRIVATE" / "M4ROOT" / "CLIP", root / "PRIVATE" / "M4ROOT" / "SUB"
    folder.mkdir(parents=True, exist_ok=True)
    sub.mkdir(exist_ok=True)
    says = f'<Device manufacturer="Sony" modelName="{model}" serialNo="1"/>'.encode()
    for name, (written, _length) in clips.items():
        for path, body in ((folder / f"{name}.MP4", os.urandom(60_000) + says), (folder / f"{name}M01.XML", says + os.urandom(20)),
                           (sub / f"{name}S03.MP4", os.urandom(9_000) + says)):
            path.write_bytes(body)
            os.utime(path, (written, written))


class Volumes:
    def __init__(self, **cards):
        self.cards = cards

    async def list(self):
        return [{"dev": dev, "kind": "exfat", "label": dev, "mount": str(where), "size": 64e9, "model": "Reader"} for dev, where in self.cards.items()]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    lengths = {}
    monkeypatch.setattr(ingest, "clip_seconds", lambda path: lengths.get(cameras.root(path.name) + path.parts[-5][:3]))
    monkeypatch.setattr(ingest, "has_sound", lambda path: True)

    def build(names=(NIGHT, TEST), **clips):
        volumes = {}
        for dev, (model, its) in clips.items():
            card(tmp_path / dev, its, model)
            volumes[dev] = tmp_path / dev
            lengths.update({name + dev[:3]: length for name, (_at, length) in its.items()})
        takes = tmp_path / "takes"
        for stamp in names:
            recording(takes, stamp)
        queue = Pipeline(takes)
        queue.sync([{"stamp": s, "name": s} for s in names])
        return queue, Footage(queue, takes, volumes=Volumes(**volumes))
    return build


async def copied(queue, footage):
    """Everything asked for, done."""
    queue.start()
    for _ in range(500):
        await asyncio.sleep(0.01)
        if not any(queue.at_work(s) for s in queue.jobs):
            break
    await queue.stop()


def held(queue, stamp):
    return sorted(k for k in queue.jobs[stamp]["facts"].get("footage", {}) if k.endswith(".MP4"))


STRAY = (T0 + 50_000, 26.0)         # shot in the afternoon, about as long as the first freestyle's first run


class TestOnlyOnGoodEvidence:
    async def test_the_afternoons_clip_is_left_alone_and_said_to_be(self, rig):
        """What happened on 22 December 2026: 0003 went to the freestyle of 01:20."""
        queue, footage = rig(a74=("ILCE-7M4", {"C0003": STRAY}))
        await footage.scan()
        assert not queue.unfinished()
        assert [(c["name"], c["camera"], c["dev"]) for c in footage.state()["unmatched"]] == [("C0003.MP4", "ILCE-7M4", "a74")]

    async def test_with_its_neighbours_each_goes_where_it_belongs(self, rig):
        stop = ROLLS[TEST][0][1]
        queue, footage = rig(a74=("ILCE-7M4", {"C0003": STRAY, "C0004": (stop + BEHIND, 93.1)}),
                             a73=("ILCE-7M3", {"C0003": (stop - 900, 33.0), "C0004": (stop + 0.5, 93.6)}))
        await footage.scan()
        await copied(queue, footage)
        assert held(queue, NIGHT) == []
        assert held(queue, TEST) == ["ILCE-7M3/C0004.MP4", "ILCE-7M3/C0004S03.MP4", "ILCE-7M4/C0004.MP4", "ILCE-7M4/C0004S03.MP4"]
        assert sorted((c["name"], c["dev"]) for c in footage.unmatched) == [("C0003.MP4", "a73"), ("C0003.MP4", "a74")]

    async def test_the_last_one_left_is_not_put_with_a_read_two_minutes_later(self, rig, tmp_path, monkeypatch):
        """0001's own read was not in the list, and it went to the one of 16:14, being about as long (22 December 2026)."""
        early, late = "2026-12-22_16-12-54", "2026-12-22_16-14-19"
        monkeypatch.setitem(ROLLS, early, [(T0 + 53_561, T0 + 53_598)])
        monkeypatch.setitem(ROLLS, late, [(T0 + 53_646, T0 + 53_672)])
        queue, footage = rig((NIGHT, early, late, TEST), a74=("ILCE-7M4", {
            "C0002": (T0 + 53_598 + BEHIND, 37.0), "C0004": (T0 + 54_225 + BEHIND, 93.0)}))
        await footage.scan()
        await copied(queue, footage)
        assert held(queue, early) == ["ILCE-7M4/C0002.MP4", "ILCE-7M4/C0002S03.MP4"] and "ILCE-7M4/C0004.MP4" in held(queue, TEST)
        # Those two are off the card now, and 0001 is alone on it
        clips = tmp_path / "a74" / "PRIVATE" / "M4ROOT"
        for old in [p for p in clips.rglob("*") if p.is_file()]:
            old.unlink()
        card(tmp_path / "a74", {"C0001": (T0 + 53_672 + BEHIND - 118, 26.0)}, "ILCE-7M4")
        known = ingest.clip_seconds
        monkeypatch.setattr(ingest, "clip_seconds", lambda path: 26.0 if path.name.startswith("C0001") else known(path))
        footage.cards.clear()
        await footage.scan()
        await copied(queue, footage)
        assert held(queue, late) == [] and [c["name"] for c in footage.unmatched] == ["C0001.MP4"]

    async def test_between_two_recordings_with_no_way_to_tell_it_waits(self, rig, tmp_path, monkeypatch):
        """No camera was rolled by the prompter, and two recordings lie within the hour."""
        close = {NIGHT: [(T0, T0 + 60)], TEST: [(T0 + 1500, T0 + 1560)]}
        monkeypatch.setitem(ROLLS, NIGHT, close[NIGHT])
        monkeypatch.setitem(ROLLS, TEST, close[TEST])
        queue, footage = rig(a74=("ILCE-7M4", {"C0001": (T0 + 800, 40.0), "C0002": (T0 + 1558, 60.0)}))
        for stamp in (NIGHT, TEST):
            (footage.folder / f"session_{stamp}.json").write_text("{}", encoding="utf-8")
        await footage.scan()
        await copied(queue, footage)
        assert held(queue, NIGHT) == [] and held(queue, TEST) == ["ILCE-7M4/C0002.MP4", "ILCE-7M4/C0002S03.MP4"]
        assert [c["name"] for c in footage.unmatched] == ["C0001.MP4"]


class TestSaidByHand:
    async def test_a_clip_is_put_with_the_recording_picked(self, rig):
        queue, footage = rig(a74=("ILCE-7M4", {"C0003": STRAY}))
        await footage.scan()
        stray = footage.unmatched[0]
        assert footage.pick("a74", stray["id"], "2020-01-01_00-00-00") == "That session is gone"
        assert footage.pick("a74", "nothing", TEST) == "That clip is not there any more"
        assert footage.pick("a74", stray["id"], TEST) == "" and footage.unmatched == []
        await copied(queue, footage)
        assert held(queue, TEST) == ["ILCE-7M4/C0003.MP4", "ILCE-7M4/C0003S03.MP4"]
        assert (footage.target(TEST) / "ILCE-7M4" / "C0003M01.XML").is_file()

    async def wrongly_filed(self, rig):
        """0003 with the freestyle of 01:20, and a different 0003 of another A7 IV's where it should go."""
        queue, footage = rig(a74=("ILCE-7M4", {"C0003": STRAY}))
        await footage.scan()
        footage.pick("a74", footage.unmatched[0]["id"], NIGHT)
        await copied(queue, footage)
        return queue, footage

    async def test_a_wrong_one_is_moved_and_not_copied_again(self, rig, monkeypatch):
        queue, footage = await self.wrongly_filed(rig)
        for stamp in (NIGHT, TEST):
            queue.jobs[stamp]["stages"]["conform"].update(state="done", message="Made")
        old = footage.target(NIGHT) / "ILCE-7M4" / "C0003.MP4"
        body, inode = old.read_bytes(), old.stat().st_ino

        async def no_copying(*args):
            raise AssertionError("copied")
        monkeypatch.setattr(ingest, "copy_checked", no_copying)
        assert footage.move(NIGHT, "ILCE-7M4/C0003.MP4", TEST) == ""
        new = footage.target(TEST) / "ILCE-7M4" / "C0003.MP4"
        assert new.read_bytes() == body and new.stat().st_ino == inode and not old.exists()
        assert (new.parent / "Proxy" / "C0003S03.MP4").is_file() and (new.parent / "C0003M01.XML").is_file()
        assert held(queue, NIGHT) == [] and held(queue, TEST) == ["ILCE-7M4/C0003.MP4", "ILCE-7M4/C0003S03.MP4"]
        assert cameras.notes(footage.target(TEST))["ILCE-7M4"]["model"] == "ILCE-7M4"
        assert [f.label for f in cameras.layout(footage.target(TEST))][:1] == ["ILCE-7M4"]
        # The card still has it: neither recording asks for it, and nobody is asked whose it is
        await footage.scan()
        assert not queue.unfinished() and footage.unmatched == []
        # An edit of either was made from other clips
        for stamp in (NIGHT, TEST):
            assert queue.jobs[stamp]["stages"]["conform"] == {"state": "waiting", "asked": False, "progress": None,
                                                              "message": "Its clips have changed: press Make edit again"}
        # It is remembered after a restart
        again = Pipeline(footage.folder)
        assert held(again, TEST) and not held(again, NIGHT) and again.jobs[NIGHT]["facts"]["not_here"]

    async def test_one_that_belongs_to_none_gets_a_recording_of_its_own(self, rig):
        queue, footage = await self.wrongly_filed(rig)

        def refresh():
            queue.sync([{"stamp": p.stem[8:], "name": p.stem[8:]} for p in footage.folder.glob("session_*.json")])
        footage.refresh = refresh
        assert footage.move(NIGHT, "ILCE-7M4/C0003.MP4", "new") == ""
        made = [s for s in queue.jobs if s not in (NIGHT, TEST)]
        assert len(made) == 1 and held(queue, made[0]) == ["ILCE-7M4/C0003.MP4", "ILCE-7M4/C0003S03.MP4"] and not held(queue, NIGHT)
        assert footage.move(NIGHT, "ILCE-7M4/C0009.MP4", "new") and len(queue.jobs) == 3       # nothing made for a clip not there

    async def test_one_alone_in_a_session_made_for_clips_stays_there(self, rig):
        """It would only leave an empty session behind, as "Shoot 28 Dec 2026 01.59" was left (28 Dec 2026)."""
        queue, footage = await self.wrongly_filed(rig)

        def refresh():
            queue.sync([{"stamp": p.stem[8:], "name": p.stem[8:]} for p in footage.folder.glob("session_*.json")])
        footage.refresh = refresh
        assert footage.move(NIGHT, "ILCE-7M4/C0003.MP4", "new") == ""
        made = next(s for s in queue.jobs if s not in (NIGHT, TEST))
        assert footage.move(made, "ILCE-7M4/C0003.MP4", "new") == "It is on its own already" and len(queue.jobs) == 3 and held(queue, made)
        # With another beside it there is something to take it out of, and it can always go to a session there is
        queue.jobs[made]["facts"]["footage"]["ILCE-7M4/C0008.MP4"] = {**queue.jobs[made]["facts"]["footage"]["ILCE-7M4/C0003.MP4"]}
        assert not footage.alone(made, key="ILCE-7M4/C0003.MP4")
        del queue.jobs[made]["facts"]["footage"]["ILCE-7M4/C0008.MP4"]
        assert footage.move(made, "ILCE-7M4/C0003.MP4", TEST) == ""

    async def test_another_clip_of_the_name_is_never_written_over(self, rig):
        queue, footage = await self.wrongly_filed(rig)
        there = footage.target(TEST) / "ILCE-7M4" / "C0003.MP4"
        there.parent.mkdir(parents=True)
        there.write_bytes(b"another camera's")
        assert footage.move(NIGHT, "ILCE-7M4/C0003.MP4", TEST) == ""
        assert there.read_bytes() == b"another camera's" and (footage.target(TEST) / "ILCE-7M4 2" / "C0003.MP4").is_file()

    async def test_it_can_be_moved_back(self, rig):
        queue, footage = await self.wrongly_filed(rig)
        assert footage.move(NIGHT, "ILCE-7M4/C0003.MP4", TEST) == "" and footage.move(TEST, "ILCE-7M4/C0003.MP4", NIGHT) == ""
        assert held(queue, NIGHT) and not held(queue, TEST)
        await footage.scan()
        assert not queue.unfinished()

    async def test_not_while_it_is_being_worked_on_and_all_of_it_or_none(self, rig, monkeypatch):
        queue, footage = await self.wrongly_filed(rig)
        queue.jobs[NIGHT]["stages"]["conform"]["state"] = "running"
        assert "try again when it is finished" in footage.move(NIGHT, "ILCE-7M4/C0003.MP4", TEST)
        queue.jobs[NIGHT]["stages"]["conform"]["state"] = "done"
        real, did = os.replace, []

        def full(a, b):
            if str(b).endswith("S03.MP4") and not did:
                did.append(b)
                raise OSError(28, "No space left on device")
            real(a, b)
        monkeypatch.setattr(ingest.os, "replace", full)
        assert "No space left" in footage.move(NIGHT, "ILCE-7M4/C0003.MP4", TEST)
        home = footage.target(NIGHT) / "ILCE-7M4"
        assert (home / "C0003.MP4").is_file() and (home / "Proxy" / "C0003S03.MP4").is_file() and len(held(queue, NIGHT)) == 2


class TestTheRoute:
    async def test_it_asks_for_both_and_says_why_not(self, tmp_path, monkeypatch):
        import autocue.server as srv
        monkeypatch.setattr(srv, "load_config", lambda: {})
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "ssd"))

        class Asked:
            def __init__(self, body):
                self.body = body

            async def json(self):
                return self.body
        assert (await server._handle_footage_clip(Asked({"do": "eat"}))).status == 400
        said = await server._handle_footage_clip(Asked({"do": "move", "stamp": NIGHT, "key": "C0003.MP4", "to": TEST}))
        assert said.status == 409 and json.loads(said.body)["error"] == "That session is gone"
