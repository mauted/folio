// IndexedDB persistence. Everything stays on the device: PDF bytes, covers, reading position, annotations.
//
// stores
//   books  { id, title, author, pages, aspect, size, fileName, addedAt, openedAt, spread (leaves on the left), from, cut (leaves.js), bookmarks[], look{}, outline?,
//            shelf?, shelfName? (one of your shelves), order? (your own order) }
//   files  { id, blob }                 — the original PDF
//   covers { id, blob }                 — JPEG of page 1, rendered once at import
//   marks  { key:"<id>|<page>", bookId, page, strokes[], t (when written, ms) }
//
// A book from the library on the server (remote.js) has no file here until it is first opened, and where you are in
// it and its ink go to the server as well, so that another device picks up there.

import { drop } from './pagestore.js';
import { drop as dropText } from './textstore.js';
import * as remote from './remote.js';

const DB_NAME = 'folio-library';
const DB_VERSION = 1;
let dbp = null;

function open() {
  if (dbp) return dbp;
  dbp = new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains('books')) db.createObjectStore('books', { keyPath: 'id' });
      if (!db.objectStoreNames.contains('files')) db.createObjectStore('files', { keyPath: 'id' });
      if (!db.objectStoreNames.contains('covers')) db.createObjectStore('covers', { keyPath: 'id' });
      if (!db.objectStoreNames.contains('marks')) {
        const s = db.createObjectStore('marks', { keyPath: 'key' });
        s.createIndex('bookId', 'bookId', { unique: false });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => {
      // a newer version of the database (from a newer Folio) still opens, at its own version
      if (req.error && req.error.name === 'VersionError') {
        const again = indexedDB.open(DB_NAME);
        again.onsuccess = () => resolve(again.result);
        again.onerror = () => reject(again.error);
      } else reject(req.error);
    };
  });
  return dbp;
}

function tx(storeNames, mode, fn) {
  return open().then(
    (db) =>
      new Promise((resolve, reject) => {
        const t = db.transaction(storeNames, mode);
        let result;
        Promise.resolve(fn(t)).then((r) => (result = r));
        t.oncomplete = () => resolve(result);
        t.onerror = () => reject(t.error);
        t.onabort = () => reject(t.error || new Error('transaction aborted'));
      }),
  );
}

const reqP = (req) =>
  new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });

export async function persist() {
  try {
    if (navigator.storage && navigator.storage.persist) return await navigator.storage.persist();
  } catch {}
  return false;
}

export function listBooks() {
  return tx(['books'], 'readonly', (t) => reqP(t.objectStore('books').getAll()));
}

// (`commit`: written even if the app is closed the next moment)
const commit = (t) => t.commit && t.commit();

// what the server last heard of where you are in each of its books (so that only a change is sent, as of now)
// A library book's file and ink are kept under its paper (remote.paperOf), shared by the copies of a Zotero paper that
// stand in several collections.
const keyOf = (id) => (remote.isRemote(id) ? remote.paperOf(id) : id);

// A library book's `readOf` is where you were at `readAt` (ms): a change moves both, and goes to the server once main.js
// has met the server's view of the book (heard), so that nothing stale overwrites what another device sent meanwhile.
const told = new Map();
export const readingOf = (b) => `${b.spread || 0}|${(b.bookmarks || []).join(',')}`;
export function heard(id, reading) {
  told.set(keyOf(id), readingOf(reading));
}

export function putBook(book) {
  if (remote.isRemote(book.id)) {
    const now = readingOf(book);
    if (book.readOf !== now) {
      if (book.readOf != null) book.readAt = Date.now();
      book.readOf = now;
    }
    const key = keyOf(book.id);
    if (told.has(key) && told.get(key) !== now) {
      told.set(key, now);
      remote.sendReading(book.id, { spread: book.spread, bookmarks: book.bookmarks, t: book.readAt });
    }
  }
  return tx(['books'], 'readwrite', (t) => {
    t.objectStore('books').put(book);
    commit(t);
  });
}

/** Save several books in one transaction. */
export function putBooks(books) {
  if (!books.length) return Promise.resolve();
  return tx(['books'], 'readwrite', (t) => {
    const s = t.objectStore('books');
    for (const b of books) s.put(b);
  });
}

export async function addBook(book, fileBlob, coverBlob) {
  return tx(['books', 'files', 'covers'], 'readwrite', (t) => {
    t.objectStore('books').put(book);
    t.objectStore('files').put({ id: book.id, blob: fileBlob });
    if (coverBlob) t.objectStore('covers').put({ id: book.id, blob: coverBlob });
  });
}

/** The book's PDF if it is on this device. */
export function getFile(id) {
  return tx(['files'], 'readonly', (t) => reqP(t.objectStore('files').get(keyOf(id)))).then((r) => r && r.blob);
}

export function hasFile(id) {
  return tx(['files'], 'readonly', (t) => reqP(t.objectStore('files').count(keyOf(id)))).then((n) => n > 0);
}

/** The book's PDF, fetched from the library (and kept) the first time it is wanted. */
export async function fetchFile(meta, onProgress) {
  const kept = await getFile(meta.id);
  if (kept || !remote.isRemote(meta.id)) return kept;
  const blob = await remote.fetchBook(meta.id, onProgress);
  await tx(['files'], 'readwrite', (t) => {
    t.objectStore('files').put({ id: keyOf(meta.id), blob });
    commit(t);
  });
  return blob;
}

/** A library book changed on the server: its old file and the pages drawn from it go (your marks stay). */
export async function dropFile(id) {
  drop(id);
  dropText(id);
  await tx(['files', 'covers'], 'readwrite', (t) => {
    t.objectStore('files').delete(keyOf(id));
    t.objectStore('covers').delete(id);
  });
}

export async function getCover(id) {
  const kept = await tx(['covers'], 'readonly', (t) => reqP(t.objectStore('covers').get(id))).then((r) => r && r.blob);
  if (kept || !remote.isRemote(id)) return kept;
  // a library book: its first page, drawn by the server, kept here from then on
  const blob = await remote.fetchCover(id).catch(() => null);
  if (blob)
    await tx(['covers'], 'readwrite', (t) => {
      t.objectStore('covers').put({ id, blob });
      commit(t);
    }).catch(() => {});
  return blob;
}

export async function deleteBook(id) {
  drop(id);
  dropText(id);
  const key = keyOf(id);
  // (another copy of the same paper still stands: its file and ink stay for it)
  const others = key !== id || remote.isRemote(id)
    ? (await tx(['books'], 'readonly', (t) => reqP(t.objectStore('books').getAllKeys()))).some((k) => k !== id && keyOf(k) === key)
    : false;
  const keys = others
    ? []
    : await tx(['marks'], 'readonly', (t) => reqP(t.objectStore('marks').index('bookId').getAllKeys(IDBKeyRange.only(key))));
  return tx(['books', 'files', 'covers', 'marks'], 'readwrite', (t) => {
    t.objectStore('books').delete(id);
    if (!others) t.objectStore('files').delete(key);
    t.objectStore('covers').delete(id);
    const m = t.objectStore('marks');
    for (const k of keys) m.delete(k);
  });
}

export async function getMarks(bookId) {
  bookId = keyOf(bookId);
  let rows = await tx(['marks'], 'readonly', (t) =>
    reqP(t.objectStore('marks').index('bookId').getAll(IDBKeyRange.only(bookId))),
  );
  if (remote.isRemote(bookId)) rows = await meetMarks(bookId, rows);
  const map = new Map();
  for (const r of rows) if (r.strokes && r.strokes.length) map.set(r.page, r.strokes);
  return map;
}

export function putMarks(bookId, page, strokes, when = Date.now()) {
  bookId = keyOf(bookId);
  const key = `${bookId}|${page}`;
  if (remote.isRemote(bookId)) remote.sendMarks(bookId, page, strokes || [], when);
  return tx(['marks'], 'readwrite', (t) => {
    const s = t.objectStore('marks');
    if (!strokes || !strokes.length) s.delete(key); // (the server keeps the wiping, with its time)
    else s.put({ key, bookId, page, strokes, t: when });
    commit(t);
  });
}

/** A library book's ink here and on the server: the later of each page wins, on both sides. */
async function meetMarks(bookId, rows) {
  let theirs;
  try {
    theirs = await Promise.race([remote.marks(bookId), new Promise((_, no) => setTimeout(() => no(new Error('slow')), 3000))]);
  } catch {
    return rows; // (offline: what is here)
  }
  const mine = new Map(rows.map((r) => [r.page, r]));
  const take = [];
  for (const [page, m] of theirs) {
    const r = mine.get(page);
    const empty = !(m.strokes && m.strokes.length);
    if (r ? (r.t || 0) < m.t : !empty) take.push({ key: `${bookId}|${page}`, bookId, page, strokes: m.strokes || [], t: m.t });
  }
  for (const r of rows) {
    const m = theirs.get(r.page);
    if (!m || m.t < (r.t || 0)) remote.sendMarks(bookId, r.page, r.strokes || [], r.t || Date.now());
  }
  if (!take.length) return rows;
  await tx(['marks'], 'readwrite', (t) => {
    const s = t.objectStore('marks');
    for (const r of take) r.strokes.length ? s.put(r) : s.delete(r.key);
  });
  for (const r of take) r.strokes.length ? mine.set(r.page, r) : mine.delete(r.page);
  return [...mine.values()];
}

/** How many pages of each book carry marks: Map(bookId → count). Keys only, so it stays cheap. */
export async function countMarks() {
  const keys = await tx(['marks'], 'readonly', (t) => reqP(t.objectStore('marks').getAllKeys()));
  const out = new Map();
  for (const k of keys) {
    const id = String(k).split('|')[0];
    out.set(id, (out.get(id) || 0) + 1);
  }
  return out;
}

