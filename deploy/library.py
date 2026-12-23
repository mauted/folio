#!/usr/bin/env python3
"""Folio's server: the app, and a library read straight from folders that stay as they are.

    GET /                         the app (FOLIO_APP)
    GET /library/index.json       every book: {"books": [{id, shelf, section, title, author, pages, w, h, size, rev}]}
    GET /library/books/<id>.pdf   one book's PDF, when it is opened
    GET /library/state.json       where you are in every book: {id: {spread, bookmarks, t}}
    PUT /library/state/<id>       {spread, bookmarks, t}: kept if newer than what is there (t: ms since 1970)
    GET /library/marks/<id>       a book's ink: {page: {strokes, t}}
    PUT /library/marks/<id>/<n>   {strokes, t}: one page's ink, kept if newer

Shelves are read-only folders, given as environment variables:
    FOLIO_ZOTERO     Zotero's WebDAV store: <KEY>.zip (+ <KEY>.prop); the PDF inside each zip is the book
    FOLIO_GOODNOTES  GoodNotes' backup folder: its PDFs, its folders as sections

The index is kept in memory and in FOLIO_CACHE (a writable folder) and brought up to date in the background, so a
listing never waits for a scan. A file is only read again when its size or time changes. Reading state lives in
FOLIO_STATE (writable, apart from the shelves), one small JSON file per book; the latest write wins.
"""
import hashlib
import io
import json
import logging
import mimetypes
import os
import posixpath
import re
import shutil
import statistics
import threading
import time
import zipfile
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from pypdf import PdfReader

APP = os.environ.get('FOLIO_APP', '/srv/folio')
ZOTERO = os.environ.get('FOLIO_ZOTERO', '')
GOODNOTES = os.environ.get('FOLIO_GOODNOTES', '')
CACHE = os.environ.get('FOLIO_CACHE', '/cache')
STATE = os.environ.get('FOLIO_STATE', '/state')
PORT = int(os.environ.get('FOLIO_PORT', '8080'))
RESCAN = int(os.environ.get('FOLIO_RESCAN', '120'))  # seconds between looks at the folders

log = logging.getLogger('folio')
mimetypes.add_type('application/javascript', '.mjs')
mimetypes.add_type('application/manifest+json', '.webmanifest')


# ------------------------------------------------------------------ reading a PDF
def pdf_facts(data_or_path):
    """pages, and the width and height most of its pages have (points)."""
    r = PdfReader(data_or_path if isinstance(data_or_path, str) else io.BytesIO(data_or_path))
    try:
        return page_shapes(r)
    except Exception as err:  # a page tree pypdf won't walk (too deep, say): its own count and the size it states
        log.info('pages from the catalogue only: %s', err)
        pages = node = r.trailer['/Root']['/Pages']
        box = [0, 0, 612, 792]
        for _ in range(10000):  # down to the first page, however deep, keeping the size it inherits
            box = node.get('/MediaBox') or box
            if node.get('/Type') == '/Page' or not node.get('/Kids'):
                break
            node = node['/Kids'][0].get_object()
        x0, y0, x1, y1 = (float(v) for v in box)
        return int(pages['/Count']), round(abs(x1 - x0), 2), round(abs(y1 - y0), 2)


def page_shapes(r):
    n = len(r.pages)
    at = [0] if n < 4 else sorted({round(k * (n - 1)) for k in (0.12, 0.25, 0.38, 0.5, 0.62, 0.75, 0.88)})
    shapes = []
    for i in at:
        p = r.pages[i]
        w, h = float(p.mediabox.width), float(p.mediabox.height)
        if (p.get('/Rotate') or 0) % 180:
            w, h = h, w
        shapes.append((w, h))
    w, h = sorted(shapes, key=lambda s: s[0] / s[1])[len(shapes) // 2]
    return n, round(w, 2), round(h, 2)


YEAR = re.compile(r'^(1[5-9]|20)\d\d[a-z]?$')


def zotero_names(filename):
    """Zotero names attachments "Author - Year - Title.pdf": the title and author from that, else the name itself."""
    stem = re.sub(r'\.pdf$', '', filename, flags=re.I).replace('_', ' ').strip()
    parts = [p.strip() for p in stem.split(' - ')]
    if len(parts) >= 3 and YEAR.match(parts[1]):
        return ' - '.join(parts[2:]), parts[0]
    if len(parts) == 2:
        return parts[1], parts[0]
    return stem, ''


def zip_pdf(path):
    """The PDF in one of Zotero's zips (the largest, if more than one), or None."""
    with zipfile.ZipFile(path) as z:
        pdfs = [i for i in z.infolist() if i.filename.lower().endswith('.pdf') and not i.is_dir()]
        return max(pdfs, key=lambda i: i.file_size) if pdfs else None


# ------------------------------------------------------------------ the index
class Library:
    def __init__(self):
        self.books = {}  # id → book (with its private 'src')
        self.seen = {}  # source path → [size, mtime, book or None]
        self.lock = threading.Lock()
        self.cache_file = os.path.join(CACHE, 'index.json')
        try:
            with open(self.cache_file) as f:
                self.seen = json.load(f)
            self.books = {b['id']: b for _, _, b in self.seen.values() if b}
        except (OSError, ValueError):
            pass

    def listing(self):
        with self.lock:
            books = [{k: v for k, v in b.items() if k != 'src'} for b in self.books.values()]
        return {'books': sorted(books, key=lambda b: (b['shelf'], b['section'] or '', b['title'].lower()))}

    def book(self, bid):
        with self.lock:
            return self.books.get(bid)

    def sources(self):
        """(source path, how to read it) for every candidate file in the shelves."""
        if ZOTERO and os.path.isdir(ZOTERO):
            for name in os.listdir(ZOTERO):
                if name.lower().endswith('.zip') and not name.startswith('.'):
                    yield os.path.join(ZOTERO, name), 'zotero'
        if GOODNOTES and os.path.isdir(GOODNOTES):
            for root, dirs, files in os.walk(GOODNOTES):
                dirs[:] = [d for d in dirs if not d.startswith('.')]
                for name in files:
                    if name.lower().endswith('.pdf') and not name.startswith('.'):
                        yield os.path.join(root, name), 'goodnotes'

    def read(self, path, kind, st):
        rev = f'{st.st_size}-{int(st.st_mtime)}'
        if kind == 'zotero':
            key = os.path.basename(path)[:-4]
            info = zip_pdf(path)
            if not info:
                return None
            with zipfile.ZipFile(path) as z:
                data = z.read(info)
            pages, w, h = pdf_facts(data)
            title, author = zotero_names(os.path.basename(info.filename))
            return {'id': 'z-' + key, 'shelf': 'Zotero', 'section': None, 'title': title, 'author': author,
                    'file': os.path.basename(info.filename), 'pages': pages, 'w': w, 'h': h,
                    'size': info.file_size, 'rev': rev, 'src': [path, info.filename]}
        rel = os.path.relpath(path, GOODNOTES)
        folders = os.path.dirname(rel).split(os.sep) if os.path.dirname(rel) else []
        pages, w, h = pdf_facts(path)
        return {'id': 'g-' + hashlib.sha1(rel.encode()).hexdigest()[:16], 'shelf': 'GoodNotes',
                'section': ' / '.join(folders) or None, 'title': os.path.basename(rel)[:-4], 'author': '',
                'file': os.path.basename(rel), 'pages': pages, 'w': w, 'h': h, 'size': st.st_size, 'rev': rev,
                'src': [path, None]}

    def scan(self):
        found = {}
        changed = False
        for path, kind in self.sources():
            try:
                st = os.stat(path)
            except OSError:
                continue
            old = self.seen.get(path)
            if old and old[0] == st.st_size and old[1] == int(st.st_mtime):
                found[path] = old
                continue
            try:
                book = self.read(path, kind, st)
            except Exception as err:  # a broken or half-written file: tried again when it changes
                log.warning('cannot read %s: %s', path, err)
                book = None
            found[path] = [st.st_size, int(st.st_mtime), book]
            changed = True
            with self.lock:  # (books show up as they are read, on the very first scan too)
                if book:
                    self.books[book['id']] = book
        if changed or found.keys() != self.seen.keys():
            with self.lock:
                self.seen = found
                self.books = {b['id']: b for _, _, b in found.values() if b}
            try:
                os.makedirs(CACHE, exist_ok=True)
                with open(self.cache_file + '.part', 'w') as f:
                    json.dump(found, f)
                os.replace(self.cache_file + '.part', self.cache_file)
            except OSError as err:
                log.warning('cannot keep the index: %s', err)
            log.info('%d books', len(self.books))

    def keep_up(self):
        while True:
            try:
                self.scan()
            except Exception:
                log.exception('scan')
            time.sleep(RESCAN)


# ------------------------------------------------------------------ reading state
ID = r'[a-z]-[A-Za-z0-9]+'
MAX_BODY = 8 << 20


class States:
    """Per book: {"reading": {spread, bookmarks, t}, "marks": {page: {strokes, t}}}, in STATE/<id>.json."""

    def __init__(self):
        self.lock = threading.Lock()
        os.makedirs(STATE, exist_ok=True)

    def _path(self, bid):
        return os.path.join(STATE, bid + '.json')

    def _load(self, bid):
        try:
            with open(self._path(bid)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self, bid, doc):
        tmp = self._path(bid) + '.part'
        with open(tmp, 'w') as f:
            json.dump(doc, f, separators=(',', ':'))
        os.replace(tmp, self._path(bid))

    def all_reading(self):
        out = {}
        with self.lock:
            for name in os.listdir(STATE):
                if name.endswith('.json'):
                    r = self._load(name[:-5]).get('reading')
                    if r:
                        out[name[:-5]] = r
        return out

    def marks(self, bid):
        with self.lock:
            return self._load(bid).get('marks', {})

    def put_reading(self, bid, r):
        rec = {'spread': int(r.get('spread') or 0), 'bookmarks': [int(x) for x in (r.get('bookmarks') or [])][:2000],
               't': float(r['t'])}
        with self.lock:
            doc = self._load(bid)
            if rec['t'] >= (doc.get('reading') or {}).get('t', 0):
                doc['reading'] = rec
                self._save(bid, doc)
            return doc['reading']

    def put_marks(self, bid, page, m):
        rec = {'strokes': m.get('strokes') or [], 't': float(m['t'])}
        with self.lock:
            doc = self._load(bid)
            marks = doc.setdefault('marks', {})
            if rec['t'] >= marks.get(str(page), {}).get('t', 0):
                marks[str(page)] = rec
                self._save(bid, doc)
            return marks[str(page)]


LIB = Library()
STATES = States()


# ------------------------------------------------------------------ HTTP
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=APP, **kw)

    def log_message(self, fmt, *args):
        log.debug(fmt, *args)

    def end_headers(self):
        path = self.path.split('?', 1)[0]
        if path in ('/', '/index.html', '/sw.js'):
            self.send_header('Cache-Control', 'no-cache')
        super().end_headers()

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if path == '/library/index.json':
            return self.send_json(LIB.listing())
        if path == '/library/state.json':
            return self.send_json(STATES.all_reading())
        m = re.fullmatch(r'/library/marks/(%s)' % ID, path)
        if m:
            return self.send_json(STATES.marks(m.group(1)))
        m = re.fullmatch(r'/library/books/(%s)\.pdf' % ID, path)
        if m:
            return self.send_book(m.group(1))
        if path.startswith('/library/') or path.startswith('/deploy/') or '/.' in posixpath.normpath(path):
            return self.send_error(HTTPStatus.NOT_FOUND)
        return super().do_GET()

    def do_PUT(self):
        path = self.path.split('?', 1)[0]
        n = int(self.headers.get('Content-Length') or 0)
        if not 0 < n <= MAX_BODY:
            return self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE if n else HTTPStatus.LENGTH_REQUIRED)
        try:
            body = json.loads(self.rfile.read(n))
            float(body['t'])
        except (ValueError, KeyError, TypeError):
            return self.send_error(HTTPStatus.BAD_REQUEST)
        m = re.fullmatch(r'/library/state/(%s)' % ID, path)
        if m:
            return self.send_json(STATES.put_reading(m.group(1), body))
        m = re.fullmatch(r'/library/marks/(%s)/(\d{1,6})' % ID, path)
        if m:
            return self.send_json(STATES.put_marks(m.group(1), int(m.group(2)), body))
        return self.send_error(HTTPStatus.NOT_FOUND)

    def do_HEAD(self):
        self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)

    def send_json(self, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def send_book(self, bid):
        book = LIB.book(bid)
        if not book:
            return self.send_error(HTTPStatus.NOT_FOUND)
        path, entry = book['src']
        try:
            if entry:
                z = zipfile.ZipFile(path)
                info = z.getinfo(entry)
                src, size = z.open(info), info.file_size
            else:
                z, src, size = None, open(path, 'rb'), os.path.getsize(path)
        except (OSError, KeyError, zipfile.BadZipFile):
            return self.send_error(HTTPStatus.NOT_FOUND)
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header('Content-Type', 'application/pdf')
            self.send_header('Content-Length', str(size))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            shutil.copyfileobj(src, self.wfile, 1 << 20)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            src.close()
            if z:
                z.close()


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    threading.Thread(target=LIB.keep_up, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
