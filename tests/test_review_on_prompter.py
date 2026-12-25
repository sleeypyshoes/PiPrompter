"""
The review on the prompter's own screen (2026-12-21, the user: working alone
at the prompter, hear the takes on a Bluetooth headset, play from any line,
a bar to move along the read, and mark retakes or delete lines there).

The prompter plays the read itself (review_player.py): a Bluetooth output
takes one player at a time, and the page's browser may refuse sound started
from a controller.
"""

import sys
import time
from pathlib import Path

import numpy as np

from autocue.review_player import ReviewPlayer, pieces_from
from autocue.script_diff import remove_line

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
SRC = Path(__file__).parents[1] / "src" / "autocue"


def until(test, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.02)
    return False


class TestPieces:
    def test_each_piece_knows_where_it_starts_in_the_read(self, tmp_path):
        """The bar runs over the whole read: piece two starts where piece one ends."""
        (tmp_path / "a.wav").write_bytes(b"x")
        timeline = {"segments": [{"id": 1, "sentence": 0, "from": 0.2, "length": 2.5},
                                 {"id": 2, "sentence": 1, "from": 0.1, "length": 1.5}]}
        pieces = pieces_from(timeline, lambda i: tmp_path / "a.wav")
        assert [p["at"] for p in pieces] == [0.0, 2.5] and pieces[1]["sentence"] == 1

    def test_a_take_without_its_sound_is_left_out(self, tmp_path):
        timeline = {"segments": [{"id": 1, "sentence": 0, "from": 0, "length": 2.0},
                                 {"id": 2, "sentence": 1, "from": 0, "length": 1.0}]}
        pieces = pieces_from(timeline, lambda i: tmp_path / "a.wav" if i == 2 else None)
        assert [p["id"] for p in pieces] == [2] and pieces[0]["at"] == 0.0


class TestThePlayer:
    """A stand-in for aplay (a Python that reads and counts what it is sent) and for reading the takes."""

    def player(self, tmp_path, seconds=0.6, rate=8000):
        out = tmp_path / "heard.bin"
        command = lambda pcm, r: [sys.executable, "-c",                                     # noqa: E731
                                  f"import sys; open(r'{out}', 'ab').write(sys.stdin.buffer.read())"]
        read = lambda path, start, length: (rate, np.zeros(int(rate * max(0.0, length)), dtype=np.float32))  # noqa: E731
        pieces = [{"path": tmp_path / "1.wav", "id": 1, "sentence": 0, "from": 0.0, "length": seconds, "at": 0.0},
                  {"path": tmp_path / "2.wav", "id": 2, "sentence": 3, "from": 0.0, "length": seconds, "at": seconds}]
        return ReviewPlayer(command=command, read=read), pieces, out

    def test_it_plays_the_pieces_end_to_end_then_stops(self, tmp_path):
        player, pieces, out = self.player(tmp_path)
        events = []
        player.started, player.finished = lambda: events.append("start"), lambda: events.append("end")
        assert player.play(pieces, 0)
        assert until(lambda: player.playing)
        assert until(lambda: not player.playing, 5)
        assert events == ["start", "end"]
        assert until(lambda: out.exists() and out.stat().st_size == 2 * int(8000 * 0.6) * 2)    # both pieces, 16-bit

    def test_it_says_which_line_and_how_far_in(self, tmp_path):
        player, pieces, _ = self.player(tmp_path, seconds=1.0)
        player.play(pieces, 1.2)
        assert until(lambda: player.state()["at"] >= 1.3)
        state = player.state()
        assert state["playing"] and state["total"] == 2.0 and state["sentence"] == 3
        player.stop()
        assert not player.state()["playing"]

    def test_stopping_keeps_the_place(self, tmp_path):
        """Pause is stop: Play then carries on from where it was."""
        player, pieces, _ = self.player(tmp_path, seconds=2.0)
        player.play(pieces, 0.5)
        assert until(lambda: player.state()["at"] > 0.7)
        player.stop()
        assert 0.6 < player.state()["at"] < 2.0

    def test_it_is_fed_no_faster_than_it_is_heard(self, tmp_path):
        """No more than AHEAD in front of the clock, so a stop is heard at once."""
        player, pieces, _ = self.player(tmp_path, seconds=1.0)
        began = time.monotonic()
        player.play(pieces, 0)
        assert until(lambda: not player.playing, 6)
        assert time.monotonic() - began >= 1.6

    def test_nothing_to_play(self):
        assert not ReviewPlayer().play([], 0)


class TestRemovingALine:
    MD = "# Hosts\n\nGorillaBox is a **smart locker** for camera kit. Filmmakers book online.\n\n- No staff needed.\n- One more.\n"

    def test_a_sentence_in_a_paragraph(self):
        assert remove_line(self.MD, "Filmmakers book online.", 0.5) == (
            "# Hosts\n\nGorillaBox is a **smart locker** for camera kit.\n\n- No staff needed.\n- One more.\n")

    def test_bold_inside_it_is_no_obstacle(self):
        assert remove_line(self.MD, "GorillaBox is a smart locker for camera kit.", 0.3) == (
            "# Hosts\n\nFilmmakers book online.\n\n- No staff needed.\n- One more.\n")

    def test_a_list_item_left_empty_goes(self):
        assert remove_line(self.MD, "No staff needed.", 0.8) == (
            "# Hosts\n\nGorillaBox is a **smart locker** for camera kit. Filmmakers book online.\n\n- One more.\n")

    def test_the_one_nearest_its_place_when_it_is_there_twice(self):
        md = "Again.\n\nMiddle.\n\nAgain.\n"
        assert remove_line(md, "Again.", 1.0) == "Again.\n\nMiddle.\n"
        assert remove_line(md, "Again.", 0.0) == "Middle.\n\nAgain.\n"

    def test_not_there(self):
        assert remove_line(self.MD, "Not in the script at all.") is None


class TestTheServer:
    def code(self):
        return (SRC / "server.py").read_text(encoding="utf-8")

    def test_the_messages(self):
        code = self.code()
        for msg in ('"review_play": self._on_review_play_message', '"review_stop": self._on_review_stop_message',
                    '"delete_line": self._on_delete_line_message'):
            assert msg in code, msg

    def test_the_live_mic_gives_way_and_comes_back(self):
        code = self.code()
        assert "self.review_player.started = self._review_started" in code
        assert "self.review_player.finished = self._review_finished" in code
        assert "if self.monitor.on:\n            self.monitor.stop()" in code

    def test_a_read_starting_stops_the_playback(self):
        assert "await self._review_stop_for_read()" in self.code()

    def test_each_review_line_says_what_can_be_done_with_it(self):
        code = self.code()
        for key in ('"line": sentence.index', '"id": best["id"] if best else None', '"redo":', '"rating":', '"takes": len(takes)', '"ids":'):
            assert key in code, key


class TestThePage:
    def page(self):
        return (STATIC / "index.html").read_text(encoding="utf-8")

    def test_play_and_the_bar_are_at_the_top(self):
        page = self.page()
        pane = page[page.index('<div id="sb-review" hidden>'):page.index('<div id="sb-check" hidden>')]
        assert pane.index('id="sb-review-play"') < pane.index('id="sb-scrub"') < pane.index('id="sb-lines"')

    def test_the_page_asks_the_prompter_to_play(self):
        page = self.page()
        assert "new Audio();\n        let heard" not in page and "reviewDeck" not in page
        assert "sendWs({ type: 'review_play', line });" in page and "sendWs({ type: 'review_stop' });" in page
        assert "case 'review_player':" in page

    def test_start_plays_or_pauses_and_lb_rb_move_a_line(self):
        page = self.page()
        assert "else if (!document.getElementById('sb-review').hidden) reviewToggle();" in page
        assert "reviewStep(i === 5 ? 1 : -1);" in page

    def test_a_line_opens_its_actions(self):
        page = self.page()
        for act in ("'play'", "'redo'", "'good'", "'ng'", "'takes'", "'del'", "'close'"):
            assert f", {act}" in page, act
        assert "sendWs({ type: 'flag_take', id: l.id, redo: !l.redo });" in page
        assert "sendWs({ type: 'delete_line', line: key });" in page
        assert "Press again to delete" in page and "Press again: out of the script" in page

    def test_the_bar_seeks(self):
        page = self.page()
        assert "addEventListener('change', e => sendWs({ type: 'review_play', at: Number(e.target.value) }))" in page


class TestTheControllerInTheReview:
    def test_b_closes_an_opened_line_before_it_leaves(self):
        """B on a line's actions closes them, the highlight back on the line; only then does B leave the review."""
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        back = page[page.index("function padBack() {"):page.index("const takes = document.getElementById('takes-panel');", page.index("function padBack() {"))]
        assert "if (reviewOpenLine !== null) reviewAct('close', reviewOpenLine);\n                    else standbyReview(false);" in back

    def test_a_card_comes_into_view_whole(self):
        """Moving up through This recording shows each card's top, and the first in a list takes it to its top."""
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "const row = el.closest('.ft-step, .sb-line, .setting-row, .ft-switch');" in page
        assert "const its = list ? padItems(list) : [];" in page and "if (its[0] === el) list.scrollTop = 0;" in page
        # And the last takes it to its end, so that what is under it is seen too
        assert "its[its.length - 1] === el && list.id === 'sb-ft-steps') list.scrollTop = list.scrollHeight;" in page


class TestAllTakes:
    """Every take of a line listed, each heard on its own, one chosen: on the prompter and the remote (2026-12-21)."""

    def test_the_player_says_when_it_plays_one_take(self, tmp_path):
        """The page keeps the read's own place on the bar while a single take plays."""
        player, pieces, _ = TestThePlayer().player(tmp_path)
        assert player.state()["take"] is None
        one = [{**pieces[1], "at": 0.0, "take": True}]
        assert player.play(one, 0)
        assert until(lambda: player.playing)
        assert player.state()["take"] == 2
        player.stop()

    def test_the_server_lists_the_takes_and_plays_one(self):
        code = (SRC / "server.py").read_text(encoding="utf-8")
        assert '"takeList": [{"id": t["id"], "n": n, "rating": t.get("rating") or "",' in code
        assert 'take_id = self._int_or_none(data.get("id"))' in code
        assert "pieces = await asyncio.to_thread(self._take_piece, take_id)" in code
        assert '"problem": "That read\'s sound was not kept"' in code

    def test_the_prompter_has_all_takes_not_before_and_after(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "b('takes', reviewTakesOpen === key ? 'Hide the reads' : `All reads (${l.takes})`, 'takes')" in page
        assert "'Take before'" not in page and "'Take after'" not in page
        rows = page[page.index("function reviewTakeList(l, key) {"):page.index("function reviewAct(")]
        assert 'data-act="hear"' in rows and 'data-act="use"' in rows and "using ? '' :" in rows
        assert "sendWs(rp.playing && rp.take === id ? { type: 'review_stop' } : { type: 'review_play', id })" in page
        assert "else { sendWs({ type: 'use_take', id }); toast('Using that read', 'ok'); }" in page

    def test_b_closes_the_takes_then_the_line(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "if (reviewTakesOpen !== null) reviewAct('takes', reviewTakesOpen);\n                    else if (reviewOpenLine !== null)" in page

    def test_the_bar_keeps_the_reads_place_while_a_take_plays(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "if (!data.take) { readAt = data.at || 0; readTotal = data.total || readTotal; }" in page
        assert "? 'Read: ' + mmss(rp.at) + ' / ' + mmss(rp.total) : mmss(readAt) + ' / ' + mmss(total)" in page

    def test_the_remote_lists_them_too(self):
        page = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert 'tags += `<span class="tag pick" data-line="${line.takes[0].id}"' in page
        assert "if (line.best && every.length > 1 && takesOpen === line.takes[0].id) {" in page
        assert '`<button type="button" class="play" data-id="${t.id}" title="Hear this read">▶</button>`' in page
        assert "const choose = e.target.closest('.take-use[data-id]');" in page
        assert "if (send({ type: 'use_take', id: parseInt(choose.dataset.id, 10) })) flash('Using that read');" in page
