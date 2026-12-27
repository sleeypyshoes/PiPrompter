"""Whether somebody is speaking (pauses.py), and telling multicam's Auto so (recorder.py)."""

import asyncio

import numpy as np

from autocue.pauses import Pauses
from tests.test_multicam_events import make

RATE = 16000
STEP = 0.05


def sound(db, seconds=STEP, seed=[0]):  # noqa: B006 - the noise goes on from chunk to chunk
    """Noise that loud (dB below full scale)."""
    seed[0] += 1
    noise = np.random.default_rng(seed[0]).normal(0, 10 ** (db / 20), int(RATE * seconds))
    return (np.clip(noise, -1, 1) * 32767).astype("<i2").tobytes()


def hear(pauses, talk, start, seconds):
    """talk(t): dB at that moment. Returns what it said after each chunk."""
    out = []
    for i in range(round(seconds / STEP)):
        t = start + i * STEP
        pauses.note(sound(talk(t)), t)
        out.append((t, pauses.says(t)))
    return out


class TestPauses:
    def test_speech_and_the_pauses_in_it(self):
        """Sentences of four seconds with a second between: speaking in the one, quiet in the other."""
        said = hear(Pauses(), lambda t: -28 if t % 5 < 4 else -62, 100, 30)[200:]
        for t, s in said:
            if 0.1 < t % 5 < 3.9:
                assert s == (True, 0.0), t
            if 4.35 < t % 5 < 4.95:
                assert s[0] is False and abs(s[1] - (t % 5 - 4)) < 0.12, t

    def test_a_short_gap_between_words_is_no_pause(self):
        """A tenth of a second of silence is within a sentence."""
        said = hear(Pauses(), lambda t: -28 if t % 1 < 0.9 else -62, 100, 20)[200:]
        assert all(s == (True, 0.0) for _, s in said)

    def test_a_hum_says_nothing(self):
        """A steady sound is not speech, and not a pause either."""
        assert all(s is None for _, s in hear(Pauses(), lambda t: -40, 100, 10))

    def test_a_microphone_that_stops_says_nothing(self):
        """What was heard is forgotten once no more sound comes, and it starts afresh after."""
        p = Pauses()
        hear(p, lambda t: -28 if t % 5 < 4 else -62, 100, 12)
        assert p.says(112) is not None and p.says(114) is None
        p.note(sound(-28), 200)
        assert p.says(200) is None

    def test_an_empty_or_odd_chunk(self):
        """Nothing in it, or half a sample at the end."""
        p = Pauses()
        p.note(b"", 1)
        p.note(b"\x00", 1)
        p.note(b"\x00\x01\x02", 1)
        assert p.says(1) is None


class TestTellingMulticam:
    def tell(self, switcher, speech, seconds, takes=True):
        m, _, _ = make([])
        sent = []

        async def say(url, speaking, quiet_for):
            sent.append((speaking, quiet_for))
            return takes
        m._say_speech, m.speech, m.live = say, speech, True

        async def run():
            await m.event({"type": "switcher", "switcher": switcher})
            m._teller = asyncio.ensure_future(m._tell_speech())
            await asyncio.sleep(seconds)
            await m.close()
            assert m._teller is None
        asyncio.run(run())
        return sent

    def test_each_change_is_told_once(self):
        """Not ten times a second."""
        now = [(True, 0.0)] * 3 + [(False, 0.3), (False, 0.4), (False, 0.5)] + [(True, 0.0)] * 50
        assert self.tell({"on": True, "auto": True}, lambda: now.pop(0), 0.95) == [(True, 0.0), (False, 0.3), (True, 0.0)]

    def test_only_while_auto_is_on(self):
        """Off, an older multicam without it, or nothing known: nothing is sent."""
        for switcher in ({"on": True, "auto": False}, {"on": False, "auto": True}, {"on": True}):
            assert self.tell(switcher, lambda: (True, 0.0), 0.35) == []
        assert self.tell({"on": True, "auto": True}, lambda: None, 0.35) == []

    def test_a_multicam_that_does_not_answer_is_left_a_while(self):
        """It isn't asked ten times a second."""
        assert len(self.tell({"on": True, "auto": True}, lambda: (True, 0.0), 0.6, takes=False)) == 1
