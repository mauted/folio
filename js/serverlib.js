// The library on the server Folio is served from: a folder of PDFs at ./library/, listed by the web server as JSON
// (nginx `autoindex_format json`), such as a Zotero storage folder and a GoodNotes backup folder side by side. Its
// first-level folders become shelves and deeper folders sections, as when a folder is added by hand; Zotero's
// per-attachment folders (eight-character keys like 3ZK7QW2A) are passed over. An optional ./library/folio-meta.json gives a title and author for a path:
//   { "Physics/Optics/paper.pdf": { "title": "…", "author": "…" }, … }
// Nothing here runs when Folio is opened from somewhere without such a folder: the list is just empty.

const BASE = new URL('library/', location.href);
const TAKEN_KEY = 'folio-server-taken'; // paths already brought in once (a book you put away does not come back)

const ZOTERO_KEY = /^[A-Z0-9]{8}$/;
const isPdf = (name) => /\.pdf$/i.test(name);
const hidden = (name) => name.startsWith('.') || name === '__MACOSX';

async function listDir(rel, depth) {
  const res = await fetch(new URL(rel.split('/').map(encodeURIComponent).join('/'), BASE), {
    cache: 'no-store',
    headers: { Accept: 'application/json' },
  });
  if (!res.ok || !/json/i.test(res.headers.get('content-type') || '')) throw new Error('no library listing');
  const entries = await res.json();
  if (!Array.isArray(entries)) throw new Error('no library listing');
  const out = [];
  const dirs = [];
  for (const e of entries) {
    if (!e || typeof e.name !== 'string' || hidden(e.name)) continue;
    if (e.type === 'directory' && depth < 6) dirs.push(rel + e.name + '/');
    else if (e.type === 'file' && isPdf(e.name)) out.push({ path: rel + e.name, size: e.size || 0, mtime: e.mtime || '' });
  }
  // (a Zotero storage folder holds one folder per attachment: look into them side by side)
  for (const list of await Promise.all(dirs.map((d) => listDir(d, depth + 1).catch(() => [])))) out.push(...list);
  return out;
}

/** Every PDF in the server's library, or null when there is no library to be had (offline, or none there). */
export async function listServerLibrary() {
  let files;
  try {
    files = await listDir('', 0);
  } catch {
    return null;
  }
  let info = {};
  try {
    const res = await fetch(new URL('folio-meta.json', BASE), { cache: 'no-store' });
    if (res.ok) info = (await res.json()) || {};
  } catch {}
  for (const f of files) {
    const i = info[f.path];
    if (i && typeof i === 'object') {
      if (typeof i.title === 'string' && i.title.trim()) f.title = i.title.trim().slice(0, 300);
      if (typeof i.author === 'string' && i.author.trim()) f.author = i.author.trim().slice(0, 200);
    }
  }
  return files;
}

/** One of them, as a File (the path's folders are kept for the shelf and section). */
export async function fetchServerFile(entry) {
  const res = await fetch(new URL(entry.path.split('/').map(encodeURIComponent).join('/'), BASE), { cache: 'no-store' });
  if (!res.ok) throw new Error(`${res.status} for ${entry.path}`);
  const blob = await res.blob();
  return new File([blob], entry.path.split('/').pop(), { type: 'application/pdf' });
}

/** Where a path stands: its first folder is the shelf (or none), the folders below it the section. */
export function placeOf(path) {
  const parts = path.split('/').filter(Boolean);
  const shelf = parts.length > 1 ? parts[0] : null;
  const mid = parts.slice(1, -1).filter((p) => !ZOTERO_KEY.test(p));
  const section = mid.length ? mid.join(' / ') : null;
  return { shelf, section };
}

export function takenPaths() {
  try {
    return new Set(JSON.parse(localStorage.getItem(TAKEN_KEY) || '[]'));
  } catch {
    return new Set();
  }
}

export function markTaken(paths) {
  const all = takenPaths();
  for (const p of paths) all.add(p);
  try {
    localStorage.setItem(TAKEN_KEY, JSON.stringify([...all]));
  } catch {}
}
