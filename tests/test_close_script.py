"""
Closing the script on the remote, so that nothing is open (asked for on 27 Dec 2026: the only way out of a script was
another one). Its file, what was typed last and its recordings all stay.
"""

import pytest

from .test_remote_tabs import browser
from .test_scripts_api import prompter  # noqa: F401 - the fixture
from .test_text_fits import seen


class TestCloseMessage:
    async def open(self, web):
        web.saved_dir.mkdir(parents=True, exist_ok=True)
        (web.saved_dir / "Intro.md").write_text("# Intro\n\nHello.\n", encoding="utf-8")
        await web._on_load_sample_message(None, {"filename": "Intro.md", "source": "saved"})

    async def test_nothing_is_open_and_the_file_stays(self, prompter):  # noqa: F811
        """No words and no name are left on screen, and the script is still in the list."""
        web = prompter.web
        await self.open(web)
        await web._on_close_script_message(None, {})
        assert (web.script_text, web.script_html, web._loaded_script_info(), web.line_check.script_ref) == ("", "", None, None)
        assert (web.saved_dir / "Intro.md").read_text(encoding="utf-8") == "# Intro\n\nHello.\n"
        await web._on_close_script_message(None, {})        # with nothing open it does no harm
        assert web.script_text == ""

    async def test_not_while_somebody_reads(self, prompter):  # noqa: F811
        """A stray press can't take the words from whoever is reading."""
        web = prompter.web
        await self.open(web)
        web.is_prompting = True
        await web._on_close_script_message(None, {})
        assert "Hello." in web.script_text

    async def test_words_typed_next_are_a_new_script(self, prompter):  # noqa: F811
        """What is typed into the empty pane never goes into the script that was closed."""
        web = prompter.web
        await self.open(web)
        await web._on_close_script_message(None, {})
        await web._on_script_message(None, {"text": "# Other\n\nWords"})
        assert (web.saved_dir / "Other.md").is_file()
        assert (web.saved_dir / "Intro.md").read_text(encoding="utf-8") == "# Intro\n\nHello.\n"


START = """(async () => { const out = [], wait = ms => new Promise(r => setTimeout(r, ms)), $$ = i => document.getElementById(i);
  const until = async f => { for (let i = 0; i < 60 && !f(); i++) await wait(100); return !!f(); };
  const text = async f => (await (await fetch('/scripts/download?source=saved&filename=' + encodeURIComponent(f))).text());
  const vis = e => !!e && e.checkVisibility({ checkVisibilityCSS: true }), empty = () => document.querySelector('[data-empty]');
  await wait(1200); send({ type: 'new_script', name: 'Mine' }); await until(() => state.loadedScript && state.loadedScript.filename === 'Mine.md' && wordEls.length); """
END = " return JSON.stringify(out); })()"


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestCloseOnTheRemote:
    async def look(self, tmp_path, monkeypatch, does, width, height):
        return await seen(tmp_path, monkeypatch, "/remote", width, height, START + does + END)

    @pytest.mark.parametrize("width, height", [(1400, 900), (390, 844), (820, 1180)])
    async def test_close_leaves_an_empty_pane(self, tmp_path, monkeypatch, width, height):
        """One press, on a computer, phone or tablet: no script, a way to choose or start one, and no buttons for a script that isn't there."""
        got = await self.look(tmp_path, monkeypatch, """$$('ph-more').click(); const b = document.querySelector('[data-more="close"]'); out.push(vis(b)); b.click(); out.push(await until(() => vis(empty()) && !vis(b)));
          out.push(wordEls.length, state.loadedScript, vis(b), vis($$('edit-btn')), libScripts().some(s => s.filename === 'Mine.md'));
          const r = empty().parentElement.getBoundingClientRect(); out.push(r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight);""", width, height)
        assert got == [True, True, 0, None, False, False, True, True]

    async def test_what_was_just_typed_is_saved_first(self, tmp_path, monkeypatch):
        """Closed in the middle of typing: the words are in the file, and don't come back into the empty box."""
        got = await self.look(tmp_path, monkeypatch, """setPlain(true); const t = $$('script'); t.value = '# Mine\\n\\nLast words'; t.dispatchEvent(new Event('input'));
          $$('plain-close').click(); await until(() => !state.loadedScript); await wait(2500); out.push(await text('Mine.md'), t.value, libScripts().filter(s => s.source === 'saved').length);""", 1400, 900)
        assert got == ["# Mine\n\nLast words", "", 1]

    async def test_new_script_from_the_empty_pane(self, tmp_path, monkeypatch):
        """New script there does what New does: an empty one, its row shut, and what is typed goes in it straight away."""
        got = await self.look(tmp_path, monkeypatch, """$$('close-btn').click(); await until(() => vis(empty())); document.querySelector('[data-empty="new"]').click();
          out.push(await until(() => state.loadedScript && editing), lib.open, !!$$('lib-ren')); document.execCommand('insertText', false, 'First words'); await wait(2500); out.push(await text('New script.md'));""", 1400, 900)
        assert got == [True, None, False, "# New script\n\nFirst words\n"]

    async def test_a_script_in_no_list_asks_first(self, tmp_path, monkeypatch):
        """Its file deleted, the words on screen are the only ones: they go on the second press."""
        got = await self.look(tmp_path, monkeypatch, """send({ type: 'delete_script', filename: 'Mine.md' }); await until(() => !state.loadedScript);
          $$('close-btn').click(); await wait(500); out.push(wordEls.length > 0); $$('close-btn').click(); out.push(await until(() => !wordEls.length));""", 1400, 900)
        assert got == [True, True]
