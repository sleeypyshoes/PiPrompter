/**
 * Autocue: Google Drive scripts for the prompter.
 *
 * Serves the Google Docs (and plain text or Markdown files) in your
 * "Autocue Scripts" Drive folder, and its subfolders, to the prompter as
 * Markdown. It only reads: it never changes or deletes anything in Drive,
 * and it only answers requests that carry the KEY below.
 *
 * Set up (once):
 *   1. script.google.com > New project. Replace everything in Code.gs
 *      with this file. Name the project "Autocue". Save.
 *   2. Deploy > New deployment > gear icon > Web app.
 *      Execute as: Me.   Who has access: Anyone.   Deploy.
 *   3. Authorise access. Google warns the app is unverified because you
 *      wrote it yourself: Advanced > Go to Autocue (unsafe) > Allow.
 *   4. Copy the Web app URL into drive_sync.url in the Pi's .autocue.yaml,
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
  let text;
  if (entry.type === MimeType.GOOGLE_DOCS) {
    text = exportMarkdown(id);
  } else {
    text = DriveApp.getFileById(id).getBlob().getDataAsString('UTF-8');
  }
  return { id: id, modified: entry.modified, text: text };
}

function exportMarkdown(id) {
  const url = 'https://www.googleapis.com/drive/v3/files/' + id +
    '/export?mimeType=text%2Fmarkdown';
  const r = UrlFetchApp.fetch(url, {
    headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() },
    muteHttpExceptions: true,
  });
  if (r.getResponseCode() === 200) return r.getContentText('UTF-8');
  // Markdown export unavailable: fall back to the Doc's plain text
  return DocumentApp.openById(id).getBody().getText();
}
