// The library on the server Folio comes from (deploy/library.py): Zotero's and GoodNotes' books, listed at once and
// fetched only when opened, and where you are in each and your ink, kept there so that every device picks up where
// another left off. Such a book's id is the server's (z-…, g-…); books you add yourself stay on the device alone.
// When Folio is opened from anywhere else there is no library, and all of this keeps quiet.

const BASE = new URL('library/', location.href);
export const isRemote = (id) => /^[a-z]-/.test(id || '');
/** A Zotero paper stands once in each of its collections (<paper>.<collection>); its PDF, page and ink are the paper's. */
export const paperOf = (id) => String(id).split('.')[0];

async function json(path, init) {
  const res = await fetch(new URL(path, BASE), { cache: 'no-store', ...init });
  if (!res.ok || !/json/i.test(res.headers.get('content-type') || '')) throw new Error(`${res.status} for ${path}`);
  return res.json();
}

/** { books: [{ id, shelf, section, title, author, file, pages, w, h, size, rev }] }, or null without a library. */
export async function listing() {
  try {
    const l = await json('index.json');
    return Array.isArray(l.books) ? l : null;
  } catch {
    return null;
  }
}

/** Where you are in every book: { id: { spread, bookmarks, t } }. */
export async function readings() {
  try {
    return await json('state.json');
  } catch {
    return null;
  }
}

/** A book's first page as a JPEG, the cover it shows on the shelf (null if the server can't draw it). */
export async function fetchCover(id) {
  const res = await fetch(new URL(`covers/${encodeURIComponent(paperOf(id))}.jpg`, BASE), { cache: 'no-store' });
  if (!res.ok || !/image/i.test(res.headers.get('content-type') || '')) return null;
  return res.blob();
}

/** One book's PDF. `onProgress(fraction)` as it comes. */
export async function fetchBook(id, onProgress) {
  const res = await fetch(new URL(`books/${encodeURIComponent(paperOf(id))}.pdf`, BASE), { cache: 'no-store' });
  if (!res.ok) throw new Error(`The library has no such book (${res.status})`);
  const total = +res.headers.get('content-length') || 0;
  if (!onProgress || !total || !res.body) return new Blob([await res.blob()], { type: 'application/pdf' });
  const parts = [];
  let got = 0;
  for (const reader = res.body.getReader(); ; ) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    got += value.length;
    onProgress(got / total);
  }
  return new Blob(parts, { type: 'application/pdf' });
}

/** A book's ink as the server has it: Map(page → { strokes, t }). */
export async function marks(id) {
  const m = await json(`marks/${encodeURIComponent(paperOf(id))}`);
  return new Map(Object.entries(m).map(([p, v]) => [+p, v]));
}

// ------------------------------------------------------------------ sending
// The latest of each thing waits a moment (pages turn quickly), then goes; one that fails is tried again later.
const waiting = new Map(); // path → body
let timer = 0;

function send(path, body, ms = 1500) {
  waiting.set(path, body);
  clearTimeout(timer);
  timer = setTimeout(flush, ms);
}

export async function flush() {
  clearTimeout(timer);
  const all = [...waiting];
  waiting.clear();
  for (const [path, body] of all) {
    try {
      const res = await fetch(new URL(path, BASE), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        keepalive: JSON.stringify(body).length < 60000,
      });
      if (!res.ok && res.status >= 500) throw new Error(res.status);
    } catch {
      if (!waiting.has(path)) waiting.set(path, body);
      timer = setTimeout(flush, 30000);
    }
  }
}

export function sendReading(id, { spread, bookmarks, t }) {
  send(`state/${encodeURIComponent(paperOf(id))}`, { spread: spread || 0, bookmarks: bookmarks || [], t });
}

export function sendMarks(id, page, strokes, t) {
  send(`marks/${encodeURIComponent(paperOf(id))}/${page}`, { strokes, t }, 800);
}

// ------------------------------------------------------------------ books you put away
const AWAY = 'folio-library-away';
export function putAway(ids) {
  const s = awayIds();
  for (const id of ids) s.add(id);
  try {
    localStorage.setItem(AWAY, JSON.stringify([...s]));
  } catch {}
}
export function awayIds() {
  try {
    return new Set(JSON.parse(localStorage.getItem(AWAY) || '[]'));
  } catch {
    return new Set();
  }
}
