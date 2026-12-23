#!/usr/bin/env python3
"""Folio's server: the app, and a library read straight from folders that stay as they are.

    GET /                         the app (FOLIO_APP); sw.js comes stamped with the app's version, so that installed
                                  copies take a new one as soon as the checkout changes
    GET /library/index.json       every book: {"books": [{id, shelf, section, title, author, pages, w, h, size, rev, cut}]}
                                  (cut: with page 1 as the cover, the page the leaves begin with, 2 or 3)
                                  (a Zotero paper in a collection: id <paper>.<collection>)
    GET /library/books/<id>.pdf   one book's PDF, when it is opened
    GET /library/covers/<id>.jpg  its first page as a small picture, the book's cover on the shelf (drawn once, kept)
    GET /library/state.json       where you are in every book: {id: {spread, bookmarks, t}}
    PUT /library/state/<id>       {spread, bookmarks, t}: kept if newer than what is there (t: ms since 1970)
    GET /library/marks/<id>       a book's ink: {page: {strokes, t}}
    PUT /library/marks/<id>/<n>   {strokes, t}: one page's ink, kept if newer

Shelves are read-only folders, given as environment variables:
    FOLIO_ZOTERO     Zotero's WebDAV store: <KEY>.zip (+ <KEY>.prop); the PDF inside each zip is the book
    FOLIO_GOODNOTES  GoodNotes' backup folder: its PDFs, its folders as sections

With ZOTERO_USER_ID and ZOTERO_API_KEY (a read-only key), Zotero's collections are sections too, read from the Zotero
Web API: a paper stands in each of its collections (one book per collection, ids <paper>.<collection>, sharing the
paper's PDF, page and ink) and papers in none under Unfiled; titles and authors come from the items themselves.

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
import urllib.request
import zipfile
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from pypdf import PdfReader

try:  # (without it, books are bound in stamped cloth)
    import pypdfium2 as pdfium
except ImportError:  # pragma: no cover
    pdfium = None

APP = os.environ.get('FOLIO_APP', '/srv/folio')
ZOTERO = os.environ.get('FOLIO_ZOTERO', '')
GOODNOTES = os.environ.get('FOLIO_GOODNOTES', '')
CACHE = os.environ.get('FOLIO_CACHE', '/cache')
STATE = os.environ.get('FOLIO_STATE', '/state')
PORT = int(os.environ.get('FOLIO_PORT', '8080'))
RESCAN = int(os.environ.get('FOLIO_RESCAN', '120'))  # seconds between looks at the folders (and at Zotero)
ZOTERO_USER = os.environ.get('ZOTERO_USER_ID', '').strip()
ZOTERO_KEY = os.environ.get('ZOTERO_API_KEY', '').strip()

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


def safe_cut(data):
    try:
        return cover_cut(data)
    except Exception as err:
        log.info('no cover cut: %s', err)
        return None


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


SOME = 14  # pages in a row, in two places: enough to tell
_NUM_LINE = re.compile(r'^[\[(\u2014\u2013\-\s]*(\d{1,4})[\])\u2014\u2013\-\s.]*$')


def _printed(text):
    """The numbers printed at the top or bottom of a page (its first and last two lines)."""
    lines = [x.strip() for x in (text or '').replace('\r', '\n').split('\n') if x.strip()]
    out = set()
    for i, x in enumerate(lines):
        if 1 < i < len(lines) - 2:
            continue
        m = _NUM_LINE.match(x)
        found = [m.group(1)] if m else [g for g in (re.match(r'^(\d{1,4})(?=\s|$)', x), re.search(r'(?:^|\s)(\d{1,4})$', x)) if g]
        for v in found:
            v = int(v if isinstance(v, str) else v.group(1))
            if 0 < v < 5000:
                out.add(v)
    return out


def cover_cut(data):
    """Page 1 is the cover: does the inside begin with page 3 (odd numbers in print on the PDF's odd pages, or a scan,
    whose page 2 is the cover's back) or with page 2 (a cover put before a typeset book)? js/text.js coverCut, on the
    server, so a book is laid right before it is ever opened."""
    if pdfium is None:
        return None
    pdf = pdfium.PdfDocument(data)
    try:
        n = len(pdf)
        if n < 3:
            return n
        votes = [0, 0]  # odd numbers on the PDF's odd pages, on its even ones
        try:
            labels = [pdf.get_page_label(i) for i in range(n)]
            if not all(x == str(i + 1) for i, x in enumerate(labels)) and sum(1 for x in labels if x) >= n / 2:
                for i, x in enumerate(labels):
                    if x.isdigit():
                        votes[(i + 1 - int(x)) & 1] += 1
        except Exception:
            pass
        chars = 0
        if votes[0] == votes[1]:
            for place in (0.35, 0.65):
                a = max(0, min(n - SOME, round(place * n)))
                offsets = {}
                spoken = 0
                for k in range(a, min(n, a + SOME)):
                    page = pdf[k]
                    tp = page.get_textpage()
                    text = tp.get_text_bounded()
                    tp.close()
                    page.close()
                    chars += len(text.strip())
                    nums = _printed(text)
                    spoken += bool(nums)
                    for v in nums:
                        offsets[k + 1 - v] = offsets.get(k + 1 - v, 0) + 1
                best = max(offsets.items(), key=lambda o: o[1], default=None)
                if best and best[1] >= 4 and spoken >= 5:
                    votes[best[0] & 1] += 1
        if votes[0] != votes[1]:
            return 3 if votes[0] > votes[1] else 2
        return 3 if chars < 200 else 2  # (a scan: pictures of pages, hardly any text)
    finally:
        pdf.close()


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


# ------------------------------------------------------------------ Zotero's collections
class Collections:
    """attachment key → {'in': [(collection key, path)], 'title', 'author'}, from the Zotero Web API (read only)."""

    API = 'https://api.zotero.org'

    def __init__(self):
        self.file = os.path.join(CACHE, 'zotero.json')
        self.version = None
        self.of = {}
        try:
            with open(self.file) as f:
                saved = json.load(f)
            self.version, self.of = saved['version'], saved['of']
        except (OSError, ValueError, KeyError):
            pass

    def _get(self, path):
        req = urllib.request.Request(f'{self.API}/users/{ZOTERO_USER}/{path}', headers={
            'Zotero-API-Key': ZOTERO_KEY, 'Zotero-API-Version': '3', 'User-Agent': 'folio-library'})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read()), r.headers

    def _all(self, path):
        out, start = [], 0
        while True:
            page, headers = self._get(f'{path}?limit=100&start={start}&format=json')
            out += page
            start += len(page)
            if not page or start >= int(headers.get('Total-Results', start)):
                return out

    def refresh(self):
        if not (ZOTERO_USER and ZOTERO_KEY):
            return
        _, headers = self._get('items?limit=1&format=versions')
        version = headers.get('Last-Modified-Version')
        if version and version == self.version:
            return
        cols = {c['key']: c['data'] for c in self._all('collections')}

        def path(key, seen=()):
            c = cols.get(key)
            if not c or key in seen:
                return []
            up = c.get('parentCollection')
            return (path(up, seen + (key,)) if up else []) + [c['name']]

        items = {i['key']: i['data'] for i in self._all('items')}
        of = {}
        for key, d in items.items():
            if d.get('itemType') != 'attachment':
                continue
            parent = items.get(d.get('parentItem')) or d  # (a file of its own, outside any item)
            creators = [c.get('lastName') or c.get('name') or '' for c in parent.get('creators', [])]
            creators = [c for c in creators if c]
            of[key] = {
                'in': sorted(((k, ' / '.join(path(k))) for k in parent.get('collections', []) if k in cols),
                             key=lambda kp: kp[1].lower()),
                'title': parent.get('title') or '',
                'author': (creators[0] + (' et al.' if len(creators) > 2 else f' and {creators[1]}' if len(creators) == 2 else ''))
                if creators else '',
            }
        self.version, self.of = version, of
        os.makedirs(CACHE, exist_ok=True)
        with open(self.file + '.part', 'w') as f:
            json.dump({'version': version, 'of': of}, f)
        os.replace(self.file + '.part', self.file)
        log.info('zotero: %d collections, %d attachments', len(cols), len(of))


ZOTERO_COLLECTIONS = Collections()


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
        of = ZOTERO_COLLECTIONS.of if (ZOTERO_USER and ZOTERO_KEY) else None
        out = []
        for b in books:
            if b['shelf'] != 'Zotero' or of is None:
                out.append(b)
                continue
            z = of.get(b['id'][2:], {})
            named = {'title': z.get('title') or b['title'], 'author': z.get('author') or b['author']}
            for col, where in z.get('in') or [('unfiled', 'Unfiled')]:
                out.append({**b, **named, 'id': f"{b['id']}.{col}", 'section': where})
        return {'books': sorted(out, key=lambda b: (b['shelf'], b['section'] or '', b['title'].lower()))}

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
            cut = safe_cut(data)
            title, author = zotero_names(os.path.basename(info.filename))
            return {'id': 'z-' + key, 'cut': cut, 'shelf': 'Zotero', 'section': None, 'title': title, 'author': author,
                    'file': os.path.basename(info.filename), 'pages': pages, 'w': w, 'h': h,
                    'size': info.file_size, 'rev': rev, 'src': [path, info.filename]}
        rel = os.path.relpath(path, GOODNOTES)
        folders = os.path.dirname(rel).split(os.sep) if os.path.dirname(rel) else []
        pages, w, h = pdf_facts(path)
        with open(path, 'rb') as f:
            cut = safe_cut(f.read())
        return {'id': 'g-' + hashlib.sha1(rel.encode()).hexdigest()[:16], 'shelf': 'GoodNotes', 'cut': cut,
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
            if old and old[0] == st.st_size and old[1] == int(st.st_mtime) and (not old[2] or 'cut' in old[2]):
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
            try:
                ZOTERO_COLLECTIONS.refresh()
            except Exception as err:  # (offline, or the key: the collections as last read stay)
                log.warning('zotero: %s', err)
            time.sleep(RESCAN)


# ------------------------------------------------------------------ reading state
ID = r'[a-z]-[A-Za-z0-9]+'  # a paper (where you are, ink)
COPY = r'[a-z]-[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)?'  # a book on a shelf: a paper, or a paper in one collection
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


# ------------------------------------------------------------------ the app's version
_stamp = {'at': 0, 'v': ''}


def app_version():
    """A short hash of every app file's name, size and time (looked at again at most every 10 s)."""
    if time.time() - _stamp['at'] > 10:
        h = hashlib.sha1()
        for root, dirs, files in os.walk(APP):
            dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d != 'deploy')
            for name in sorted(files):
                if name.startswith('.'):
                    continue
                st = os.stat(os.path.join(root, name))
                h.update(f'{os.path.relpath(os.path.join(root, name), APP)}|{st.st_size}|{st.st_mtime_ns}\n'.encode())
        _stamp.update(at=time.time(), v=h.hexdigest()[:12])
    return _stamp['v']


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
        if path == '/sw.js':
            return self.send_sw()
        if path == '/library/index.json':
            return self.send_json(LIB.listing())
        if path == '/library/state.json':
            return self.send_json(STATES.all_reading())
        m = re.fullmatch(r'/library/marks/(%s)' % ID, path)
        if m:
            return self.send_json(STATES.marks(m.group(1)))
        m = re.fullmatch(r'/library/books/(%s)\.pdf' % COPY, path)
        if m:
            return self.send_book(m.group(1))
        m = re.fullmatch(r'/library/covers/(%s)\.jpg' % COPY, path)
        if m:
            return self.send_cover(m.group(1))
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

    def send_sw(self):
        with open(os.path.join(APP, 'sw.js'), encoding='utf-8') as f:
            body = re.sub(r"const VERSION = '[^']*';", f"const VERSION = '{app_version()}';", f.read(), count=1).encode()
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', 'text/javascript; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()  # (no-cache: see end_headers)
        self.wfile.write(body)

    def send_json(self, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def send_cover(self, bid):
        book = LIB.book(bid.split('.')[0])
        if not book:
            return self.send_error(HTTPStatus.NOT_FOUND)
        try:
            out = cover_of(book)
        except Exception as err:  # a PDF its renderer can't draw: the shelf stamps a cover instead
            log.warning('no cover for %s: %s', book['id'], err)
            out = None
        if not out:
            return self.send_error(HTTPStatus.NOT_FOUND)
        with open(out, 'rb') as f:
            body = f.read()
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', 'image/jpeg')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def send_book(self, bid):
        book = LIB.book(bid.split('.')[0])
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


COVER_W = 600  # pixels across: enough for a shelf, a few tens of KB
_cover_locks = {}
_cover_guard = threading.Lock()


def cover_of(book):
    """The path of a book's first page as a JPEG, drawn now if it hasn't been for this revision of the file."""
    if pdfium is None:
        return None
    folder = os.path.join(CACHE, 'covers')
    out = os.path.join(folder, f"{book['id']}-{book['rev']}.jpg")
    if os.path.exists(out):
        return out
    with _cover_guard:
        lock = _cover_locks.setdefault(book['id'], threading.Lock())
    with lock:
        if os.path.exists(out):
            return out
        path, entry = book['src']
        if entry:
            with zipfile.ZipFile(path) as z:
                data = z.read(entry)
        else:
            with open(path, 'rb') as f:
                data = f.read()
        pdf = pdfium.PdfDocument(data)
        try:
            page = pdf[0]
            w = page.get_width() or 1
            img = page.render(scale=COVER_W / w).to_pil().convert('RGB')
            page.close()
        finally:
            pdf.close()
        os.makedirs(folder, exist_ok=True)
        for old in os.listdir(folder):  # (an older drawing of the same book goes)
            if old.startswith(book['id'] + '-'):
                try:
                    os.remove(os.path.join(folder, old))
                except OSError:
                    pass
        img.save(out + '.part', 'JPEG', quality=84, optimize=True)
        os.replace(out + '.part', out)
        return out


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    threading.Thread(target=LIB.keep_up, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
