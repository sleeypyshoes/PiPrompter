/**
 * Autocue: Google Drive scripts for the prompter.
 *
 * Serves the Google Docs (and plain text or Markdown files) in your
 * "Autocue Scripts" Drive folder, and its subfolders, to the prompter as
 * Markdown. It only reads: it never changes or deletes anything in Drive,
 * and it only answers requests that carry the KEY below.
 *
 * Set up (once):
 *   1. script.google.com > New project. Name it "Autocue". Replace
 *      everything in Code.gs with this file.
 *   2. Project Settings (gear, left) > tick "Show appsscript.json manifest
 *      file in editor". Back in the Editor, open appsscript.json and
 *      replace it with drive-apps-script-manifest.json. This limits the
 *      script to read-only Drive access. Save.
 *   3. Deploy > New deployment > gear icon > Web app.
 *      Execute as: Me.   Who has access: Anyone.   Deploy.
 *   4. Authorise access. Google warns the app is unverified because you
 *      wrote it yourself: Advanced > Go to Autocue (unsafe) > Allow.
 *   5. Copy the Web app URL into drive_sync.url in the Pi's .autocue.yaml,
 *      and KEY into drive_sync.key.
 *
 * After editing this script later: Deploy > Manage deployments > edit >
 * Version: New version, so the same URL keeps working.
 */

const KEY = 'PASTE-A-LONG-RANDOM-KEY-HERE';
const FOLDER_NAME = 'Autocue Scripts';
const MAX_DEPTH = 3;  // subfolder levels to include

const TEXT_TYPES = ['text/plain', 'text/markdown', 'text/x-markdown'];

function doGet(e) {
  const p = (e && e.parameter) || {};
  if (p.key !== KEY) return reply({ error: 'forbidden' });
  try {
    if (p.action === 'list') return reply({ files: listFiles() });
    if (p.action === 'get') return reply(getFile(p.id));
    return reply({ error: 'unknown action' });
  } catch (err) {
    return reply({ error: String(err && err.message || err) });
  }
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function scriptsFolder() {
  const folders = DriveApp.getFoldersByName(FOLDER_NAME);
  while (folders.hasNext()) {
    const f = folders.next();
    if (!f.isTrashed()) return f;
  }
  throw new Error('No folder called "' + FOLDER_NAME + '" in your Drive');
}

/** Every script in the folder: id, name (with subfolder path), modified time. */
function listFiles() {
  const out = [];
  walk(scriptsFolder(), '', 0, out);
  return out;
}

function walk(folder, prefix, depth, out) {
  const files = folder.getFiles();
  while (files.hasNext()) {
    const f = files.next();
    if (f.isTrashed()) continue;
    const type = f.getMimeType();
    if (type !== MimeType.GOOGLE_DOCS && TEXT_TYPES.indexOf(type) < 0) continue;
    out.push({
      id: f.getId(),
      name: prefix + f.getName(),
      type: type,
      modified: f.getLastUpdated().getTime(),
    });
  }
  if (depth >= MAX_DEPTH) return;
  const subs = folder.getFolders();
  while (subs.hasNext()) {
    const s = subs.next();
    if (!s.isTrashed()) walk(s, prefix + s.getName() + '/', depth + 1, out);
  }
}

/** One script's text as Markdown. Only files inside the folder are served. */
function getFile(id) {
  const entry = listFiles().filter(function (f) { return f.id === id; })[0];
  if (!entry) throw new Error('not in the ' + FOLDER_NAME + ' folder');
  const text = entry.type === MimeType.GOOGLE_DOCS
    ? docToMarkdown(id)
    : DriveApp.getFileById(id).getBlob().getDataAsString('UTF-8');
  return { id: id, modified: entry.modified, text: text };
}

// ------------------------------------------------------- Doc to Markdown
// Headings, paragraphs, bullet and numbered lists, bold and italic: what
// a prompter script uses. Tables are read row by row as plain text.

const HEADINGS = {};
HEADINGS[DocumentApp.ParagraphHeading.TITLE] = '#';
HEADINGS[DocumentApp.ParagraphHeading.SUBTITLE] = '##';
HEADINGS[DocumentApp.ParagraphHeading.HEADING1] = '#';
HEADINGS[DocumentApp.ParagraphHeading.HEADING2] = '##';
HEADINGS[DocumentApp.ParagraphHeading.HEADING3] = '###';
HEADINGS[DocumentApp.ParagraphHeading.HEADING4] = '####';
HEADINGS[DocumentApp.ParagraphHeading.HEADING5] = '#####';
HEADINGS[DocumentApp.ParagraphHeading.HEADING6] = '######';

function docToMarkdown(id) {
  const body = DocumentApp.openById(id).getBody();
  const lines = [];
  let inList = false;
  for (let i = 0; i < body.getNumChildren(); i++) {
    const el = body.getChild(i);
    const type = el.getType();
    if (type === DocumentApp.ElementType.LIST_ITEM) {
      const li = el.asListItem();
      const glyph = li.getGlyphType();
      const numbered = glyph === DocumentApp.GlyphType.NUMBER ||
        glyph === DocumentApp.GlyphType.LATIN_LOWER || glyph === DocumentApp.GlyphType.LATIN_UPPER ||
        glyph === DocumentApp.GlyphType.ROMAN_LOWER || glyph === DocumentApp.GlyphType.ROMAN_UPPER;
      const text = inline(li);
      if (!text.trim()) continue;
      lines.push('  '.repeat(li.getNestingLevel()) + (numbered ? '1. ' : '- ') + text);
      inList = true;
      continue;
    }
    if (inList) { lines.push(''); inList = false; }
    if (type === DocumentApp.ElementType.PARAGRAPH) {
      const p = el.asParagraph();
      const text = inline(p);
      if (!text.trim()) continue;
      const hashes = HEADINGS[p.getHeading()];
      lines.push(hashes ? hashes + ' ' + text.replace(/\*+/g, '') : text);
      lines.push('');
    } else if (type === DocumentApp.ElementType.TABLE) {
      const table = el.asTable();
      for (let r = 0; r < table.getNumRows(); r++) {
        const row = table.getRow(r);
        const cells = [];
        for (let c = 0; c < row.getNumCells(); c++) cells.push(row.getCell(c).getText().trim());
        const joined = cells.filter(String).join(' ');
        if (joined) { lines.push(joined); lines.push(''); }
      }
    }
  }
  return lines.join('\n').replace(/\n{3,}/g, '\n\n').trim() + '\n';
}

/** A paragraph's text with bold and italic runs marked up. */
function inline(el) {
  const text = el.editAsText();
  const s = text.getText();
  if (!s) return '';
  const starts = text.getTextAttributeIndices();
  let out = '';
  for (let k = 0; k < starts.length; k++) {
    const from = starts[k];
    const to = k + 1 < starts.length ? starts[k + 1] : s.length;
    let run = s.substring(from, to);
    const trimmed = run.trim();
    if (!trimmed) { out += run; continue; }
    const lead = run.substring(0, run.indexOf(trimmed));
    const trail = run.substring(lead.length + trimmed.length);
    let mark = '';
    if (text.isBold(from)) mark += '**';
    if (text.isItalic(from)) mark += '*';
    out += lead + mark + trimmed + mark.split('').reverse().join('') + trail;
  }
  return out;
}
