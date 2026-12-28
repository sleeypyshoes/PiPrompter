"""
Scripts for the suite's other apps, over HTTP: listing them, adding one and putting one on screen. An app that adds a
script must never write over one, or change what somebody is reading.
"""

import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src.autocue.server import WebServer


@pytest.fixture
async def prompter(tmp_path):
    (tmp_path / "samples").mkdir()
    (tmp_path / "samples" / "welcome.md").write_text("# Welcome\n\nHello there.\n", encoding="utf-8")
    server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"))
    client = TestClient(TestServer(server.app))
    client.web = server
    await client.start_server()
    yield client
    await client.close()


class TestScriptsApi:
    async def test_lists_scripts_with_their_project(self, prompter):
        """Every script is listed with its project, and what is on screen is named."""
        project = prompter.web.projects.make("Bike review")
        added = await prompter.post("/scripts", json={"name": "Intro", "text": "# Intro\n\nHi.", "project": project})
        assert added.status == 200
        assert await added.json() == {"filename": "Intro.md", "source": "saved", "title": "Intro"}
        told = await (await prompter.get("/scripts")).json()
        assert told["projects"] == [{"id": project, "name": "Bike review", "studio": "", "archived": False}]
        assert {s["title"]: s["project"] for s in told["scripts"]} == {"Intro": project, "Welcome": ""}
        assert told["loaded"] is None and told["prompting"] is False

    async def test_adding_leaves_the_screen_alone(self, prompter):
        """A new script isn't put on screen, not even while somebody reads."""
        prompter.web.script_text, prompter.web.is_prompting = "Being read", True
        assert (await prompter.post("/scripts", json={"name": "New", "text": "Words"})).status == 200
        assert prompter.web.script_text == "Being read"

    async def test_never_writes_over_a_script(self, prompter):
        """The same name twice makes two scripts."""
        for text in ("First", "Second"):
            await prompter.post("/scripts", json={"name": "Intro", "text": text})
        saved = prompter.web.saved_dir
        assert (saved / "Intro.md").read_text(encoding="utf-8") == "First"
        assert (saved / "Intro 2.md").read_text(encoding="utf-8") == "Second"

    async def test_how_many_words(self, prompter):
        """Each script says how many words it has, not counting the marks of a heading or a list, and again once it is edited."""
        done = await (await prompter.post("/scripts", json={"name": "Count", "text": "# A title\n\n- one two\n- three", "edited": 1_700_000_000})).json()

        async def words():
            told = await (await prompter.get("/scripts")).json()
            return next(s["words"] for s in told["scripts"] if s["filename"] == done["filename"])
        assert await words() == 5
        await prompter.post("/assist/do", json={"do": "edit_script", "filename": done["filename"], "text": "Only three words"})
        assert await words() == 3

    async def test_a_copy_keeps_the_date_its_words_were_changed(self, prompter):
        """A script copied from another machine says when it was last edited there, in the file and in the list."""
        await prompter.post("/scripts", json={"name": "Copied", "text": "Words", "edited": 1_700_000_000})
        assert round((prompter.web.saved_dir / "Copied.md").stat().st_mtime) == 1_700_000_000
        told = await (await prompter.get("/scripts")).json()
        assert {s["title"]: s["edited"] for s in told["scripts"]}["Copied"] == 1_700_000_000

    @pytest.mark.parametrize("edited", [None, "yesterday", True, -5, 0, 9e12, [1]])
    async def test_a_date_that_is_no_past_time_is_left_out(self, prompter, edited):
        """Without a real time that has been, a new script is dated now and still saved."""
        before = time.time() - 5
        assert (await prompter.post("/scripts", json={"name": "Now", "text": "Words", "edited": edited})).status == 200
        assert (prompter.web.saved_dir / "Now.md").stat().st_mtime >= before

    async def test_a_name_cannot_leave_the_folder(self, prompter):
        """A name with a path in it stays in the saved scripts."""
        done = await (await prompter.post("/scripts", json={"name": "../../oops", "text": "Words"})).json()
        assert (prompter.web.saved_dir / done["filename"]).is_file() and "/" not in done["filename"]

    @pytest.mark.parametrize(("sent", "status"), [
        ({"name": "", "text": "Words"}, 400), ({"name": "Empty", "text": " "}, 400), ([], 400),
        ({"name": "Long", "text": "a" * 200_001}, 413), ({"name": "Lost", "text": "Words", "project": "nope"}, 404)])
    async def test_refuses_what_it_cannot_save(self, prompter, sent, status):
        """Nothing is saved from a request that is missing something."""
        assert (await prompter.post("/scripts", json=sent)).status == status
        assert not list(prompter.web.saved_dir.glob("*.md"))

    async def test_into_a_folder_it_has(self, prompter):
        """A folder of the saved scripts can be named, and one that isn't there is refused."""
        (prompter.web.saved_dir / "Bikes").mkdir(parents=True)
        done = await prompter.post("/scripts", json={"name": "Intro", "text": "Hi", "folder": "Bikes"})
        assert (await done.json())["filename"] == "Bikes/Intro.md" and (prompter.web.saved_dir / "Bikes" / "Intro.md").is_file()
        for folder in ("Boats", "../takes", 7):
            assert (await prompter.post("/scripts", json={"name": "Lost", "text": "Hi", "folder": folder})).status == 404

    async def test_opens_a_script(self, prompter):
        """The script named goes on screen."""
        assert (await prompter.post("/scripts/open", json={"filename": "welcome.md", "source": "samples"})).status == 200
        assert "Hello there." in prompter.web.script_text
        assert (await (await prompter.get("/scripts")).json())["loaded"] == {"filename": "welcome.md", "source": "samples"}

    async def test_does_not_open_one_while_somebody_reads(self, prompter):
        """The words of whoever is reading aren't taken away."""
        prompter.web.script_text, prompter.web.is_prompting = "Being read", True
        assert (await prompter.post("/scripts/open", json={"filename": "welcome.md", "source": "samples"})).status == 409
        assert prompter.web.script_text == "Being read"

    @pytest.mark.parametrize("asked", [{"filename": "gone.md", "source": "saved"}, {"filename": "../takes/x.md", "source": "samples"},
                                       {"filename": "welcome.md", "source": "elsewhere"}, {}])
    async def test_only_opens_a_script_it_has(self, prompter, asked):
        """A name that isn't one of its scripts is refused."""
        assert (await prompter.post("/scripts/open", json=asked)).status == 404

    async def test_another_website_cannot_add_one(self, prompter):
        """A page from somewhere else, open in a browser here, is refused."""
        sent = await prompter.post("/scripts", json={"name": "Bad", "text": "Words"}, headers={"Origin": "https://example.com"})
        assert sent.status == 403


class TestFindingWords:
    """Looking for a script by something said in it, for the search on the remote and the prompter."""

    async def find(self, prompter, q):
        told = await (await prompter.get("/scripts/find", params={"q": q})).json()
        return {f["filename"]: f["line"] for f in told["found"]}

    async def test_the_line_that_has_every_word(self, prompter):
        """In any order and any case, without its Markdown. Words on two different lines are not a find."""
        await prompter.post("/scripts", json={"name": "Intro", "text": "# Spuds\n\nThe **potato** came from\nthe Andes, long ago."})
        assert await self.find(prompter, "CAME potato") == {"Intro.md": "The potato came from"}
        assert await self.find(prompter, "potato andes") == {}
        assert await self.find(prompter, "hello") == {"welcome.md": "Hello there."}

    async def test_a_long_line_is_cut_near_the_word(self, prompter):
        await prompter.post("/scripts", json={"name": "Long", "text": "first " * 60 + "the marmalade is here " + "last " * 60})
        line = (await self.find(prompter, "marmalade"))["Long.md"]
        assert "the marmalade is here" in line and line.startswith("…") and line.endswith("…") and len(line) <= 92

    @pytest.mark.parametrize("q", ["", " ", "a", "nowhere to be found"])
    async def test_nothing_to_find(self, prompter, q):
        assert await self.find(prompter, q) == {}

    async def test_a_file_that_is_no_text_is_passed_over(self, prompter):
        prompter.web.saved_dir.mkdir(parents=True, exist_ok=True)
        (prompter.web.saved_dir / "Broken.md").write_bytes(b"\xff\xfe\x00hello")
        assert await self.find(prompter, "hello") == {"welcome.md": "Hello there."}
