#!/usr/bin/env python3
"""Folio's server: the app, and a library read straight from folders that stay as they are.

    GET /                         the app (FOLIO_APP); sw.js comes stamped with the app's version, so that installed
                                  copies take a new one as soon as the checkout changes
    GET /library/index.json       every book: {"books": [{id, shelf, section, title, author, pages, w, h, size, rev, flip, gaps}]}
                                  (flip 1: the odd numbers printed on its pages stand on the PDF's even pages;
                                  gaps: the pages at which that changes)
                                  (a Zotero paper in a collection: id <paper>.<collection>)
    GET /library/books/<id>.pdf   one book's PDF, when it is opened
    GET /library/state.json       where you are in every book: {id: {spread, bookmarks, t}}
    PUT /library/state/<id>       {spread, bookmarks, t}: kept if newer than what is there (t: ms since 1970)
    GET /library/marks/<id>       a book's ink: {page: {strokes, t}}
    PUT /library/marks/<id>/<n>   {strokes, t}: one page's ink, kept if newer

Shelves are read-only folders, given as environment variables:
    FOLIO_ZOTERO     Zotero's WebDAV store: <KEY>.zip (+ <KEY>.prop); the PDF inside each zip is the book
    FOLIO_GOODNOTES  GoodNotes' backup folder: its PDFs, in their folders

With ZOTERO_USER_ID and ZOTERO_API_KEY (a read-only key), Zotero's collections are sections too, read from the Zotero
Web API: a paper stands in each of its collections (one book per collection, ids <paper>.<collection>, sharing the
paper's PDF, page and ink) and papers in none under Unfiled; titles and authors come from the items themselves.

The index is kept in memory and in FOLIO_CACHE (a writable folder) and brought up to date in the background, so a
listing never waits for a scan. A file is only read again when its size or time changes. Reading state lives in
FOLIO_STATE (writable, apart from the shelves), one small JSON file per book; the latest write wins.
"""
import collections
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
import subprocess
import threading
import time
import urllib.request
import zipfile
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pypdfium2 as pdfium
from pypdf import PdfReader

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


SOME = 14  # pages in a row, in each of a few places: enough to tell
BAND = 0.15  # how far from its head and foot a page's number may stand
ALONE = re.compile(r'^\D{0,3}?(\d{1,4})\D{0,3}$')
AT_AN_END = re.compile(r'^(\d{1,4})(?=\s|$)|(?<=\s)(\d{1,4})$')


def printed_numbers(page):
    """The numbers at the ends of the lines at a page's head and foot: its own number is among them, if it has one."""
    x0, y0, x1, y1 = page.get_bbox()
    band = BAND * (y1 - y0)
    tp = page.get_textpage()
    try:
        bands = [tp.get_text_bounded(x0, y1 - band, x1, y1), tp.get_text_bounded(x0, y0, x1, y0 + band)]
    finally:
        tp.close()
    return numbers_in(bands)


def numbers_in(bands):
    out = set()
    for text in bands:
        for line in re.split(r'[\r\n]+', text):
            line = line.strip()
            alone = ALONE.match(line)
            for v in [alone.group(1)] if alone else [a or b for a, b in AT_AN_END.findall(line)]:
                if 0 < int(v) < 5000:
                    out.add(int(v))
    return out


def is_scan(page):
    """A picture of a page: one image over most of it."""
    w, h = page.get_size()
    for image in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE], max_depth=3):
        x0, y0, x1, y1 = image.get_pos()
        if abs((x1 - x0) * (y1 - y0)) > 0.6 * w * h:
            return True
    return False


def seen_numbers(page):
    """The same for a scan: its head and foot are drawn and their text recognised."""
    w, h = page.get_size()
    scale = min(3.0, 1300 / w)  # (about 150 dpi for a book's page)
    cut = (1 - BAND) * h
    wide, rows = 0, b''  # (one above the other, white between them: one picture to recognise)
    for crop in ((0, cut, 0, 0), (0, 0, 0, cut)):  # (what to leave out: left, bottom, right, top)
        pic = page.render(scale=scale, crop=crop, grayscale=True)
        raw = bytes(pic.buffer)
        wide = pic.width
        rows += b''.join(raw[y * pic.stride:y * pic.stride + wide] for y in range(pic.height)) + b'\xff' * (40 * wide)
        pic.close()
    # black on white: the paper's grain, its stains and what shines through from behind would be read as letters
    ink = int(0.6 * statistics.median(rows[::997]))
    rows = rows.translate(bytes(0 if v < ink else 255 for v in range(256)))
    got = subprocess.run(['tesseract', 'stdin', 'stdout', '--dpi', '150', '--psm', '6'],
                         input=b'P5 %d %d 255\n' % (wide, len(rows) // wide) + rows, timeout=60,
                         capture_output=True, check=True, env={**os.environ, 'OMP_THREAD_LIMIT': '1'})
    return numbers_in([got.stdout.decode('utf-8', 'replace')])


def at_places(pdf, read, places=(0.2, 0.35, 0.5, 0.65, 0.8), some=8):
    """In how many of these places the odd numbers stand on the PDF's odd pages, and in how many on its even ones."""
    n = len(pdf)
    votes = [0, 0]
    for a in sorted({max(0, min(n - some, round(k * n))) for k in places}):
        ahead = collections.Counter()  # how many pages the PDF's number is ahead of the printed one → on how many pages
        for k in range(a, min(n, a + some)):
            ahead.update(k + 1 - v for v in read(k))
        most = [max((c for o, c in ahead.items() if o & 1 == side), default=0) for side in (0, 1)]
        if max(most) >= 4 and abs(most[0] - most[1]) >= 2:
            votes[most[1] > most[0]] += 1
    return votes


CHANGE = 6  # what a new numbering must be better by: a chapter's or a line's number that happens to fit is not one
STRETCH = 8  # pages with their number, for a stretch of the book to count


def sides(seen):
    """seen: the numbers at each page's ends. → [(page, side)]: from that page on the odd numbers stand on the PDF's odd
    pages (0) or on its even ones (1); [] when no numbering runs through them. The numbering that fits the pages best,
    changing seldom, as js/text.js printedNumbers finds it."""
    ahead = collections.Counter(i + 1 - v for i, nums in enumerate(seen) for v in nums)
    offsets = [None] + [o for o, c in ahead.most_common(16) if c >= 4]
    score = [0.0] * len(offsets)
    back = []
    for i, nums in enumerate(seen):
        best = max(range(len(offsets)), key=score.__getitem__)
        came, new = [], []
        for k, o in enumerate(offsets):
            change = score[best] - CHANGE > score[k]
            came.append(best if change else k)
            base = score[best] - CHANGE if change else score[k]
            v = 0 if o is None else i + 1 - o
            new.append(base if o is None else -1e9 if v < 1 else base + (1 if v in nums else -0.35 if nums else 0.001))
        score = new
        back.append(came)
    k = max(range(len(offsets)), key=score.__getitem__)
    way = [None] * len(seen)
    for i in range(len(seen) - 1, -1, -1):
        way[i] = offsets[k]
        k = back[i][k]
    runs = []  # [first page, side, pages that bear it out]
    for i, o in enumerate(way):
        if o is None:
            continue
        if not runs or runs[-1][1] != o & 1:
            runs.append([i + 1, o & 1, 0])
        runs[-1][2] += (i + 1 - o) in seen[i]
    out = []
    for page, side, fits in runs:
        if fits >= STRETCH and (not out or out[-1][1] != side):
            out.append((page, side))
    return out


def printed_sides(data):
    """How the pages have to lie for the odd numbers printed on them to come on the right (js/leaves.js): flip 1 where
    they stand on the PDF's even pages, 0 where on its odd ones or where there are none; and gaps, the pages further in
    at which that changes. What is printed says it (in a scan whose text has none, what can be recognised of its
    pictures), else the PDF's own names for its pages."""
    pdf = pdfium.PdfDocument(data)

    def reader(how):
        kept = {}

        def read(k):
            if k not in kept:
                page = pdf[k]
                try:
                    kept[k] = how(page)
                finally:
                    page.close()
            return kept[k]
        return read

    try:
        n = len(pdf)
        read = reader(printed_numbers)
        votes = at_places(pdf, read, some=SOME)
        found = sides([read(k) for k in range(n)])
        if not found and votes[0] == votes[1] and is_scan(pdf[n // 2]):
            read = reader(seen_numbers)
            votes = at_places(pdf, read)
            if min(votes):  # (not the same all through: worth recognising every page)
                found = sides([read(k) for k in range(n)])
        if found:
            return {'flip': found[0][1], 'gaps': [page for page, _ in found[1:]]}
        if votes[0] == votes[1]:
            for i in range(n):
                name = pdf.get_page_label(i) or ''
                if re.fullmatch(r'[0-9]{1,5}', name):
                    votes[(i + 1 - int(name)) & 1] += 1
        return {'flip': int(votes[1] > votes[0]), 'gaps': []}
    finally:
        pdf.close()


def safe_sides(data):
    try:
        return printed_sides(data)
    except Exception as err:  # (a PDF this reader can't take: its own odd pages lie on the right)
        log.warning('no page numbers read: %s', err)
        return {'flip': 0, 'gaps': []}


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


# ------------------------------------------------------------------ one tree of topics
def by_topic(books):
    """Zotero's collections and GoodNotes' folders are one tree: folders of the same name in the same place are the same
    topic, whichever of the two a book comes from. A folder at the top that both have ("Learning") only holds the topics,
    so each folder in it is a shelf; any other folder at the top is a shelf itself. What is left of a book's path is its
    section on the shelf."""
    def path(b):
        return [x.strip() for x in (b['section'] or '').split(' / ') if x.strip()]

    tops = {}
    for b in books:
        if path(b):
            tops.setdefault(path(b)[0].casefold(), set()).add(b['shelf'])
    names = {}  # (a topic written "Real analysis" here and "Real Analysis" there: as it was met first)
    out = []
    for b in sorted(books, key=lambda b: (b['shelf'], b['section'] or '')):
        p = path(b)
        p = [names.setdefault(tuple(x.casefold() for x in p[:i + 1]), x) for i, x in enumerate(p)]
        if len(p) > 1 and len(tops[p[0].casefold()]) > 1:
            p = p[1:]
        out.append({**b, 'shelf': p[0] if p else 'Unfiled', 'section': ' / '.join(p[1:]) or None})
    return sorted(out, key=lambda b: (b['shelf'] == 'Unfiled', b['shelf'].casefold(), (b['section'] or '').casefold(), b['title'].casefold()))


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
            for col, where in z.get('in') or [('unfiled', None)]:
                out.append({**b, **named, 'id': f"{b['id']}.{col}", 'section': where})
        return {'books': by_topic(out)}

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
            lie = safe_sides(data)
            title, author = zotero_names(os.path.basename(info.filename))
            return {'id': 'z-' + key, 'shelf': 'Zotero', 'section': None, 'title': title, 'author': author,
                    'file': os.path.basename(info.filename), 'pages': pages, 'w': w, 'h': h,
                    'size': info.file_size, 'rev': rev, **lie, 'src': [path, info.filename]}
        rel = os.path.relpath(path, GOODNOTES)
        folders = os.path.dirname(rel).split(os.sep) if os.path.dirname(rel) else []
        pages, w, h = pdf_facts(path)
        with open(path, 'rb') as f:
            lie = safe_sides(f.read())
        return {'id': 'g-' + hashlib.sha1(rel.encode()).hexdigest()[:16], 'shelf': 'GoodNotes',
                'section': ' / '.join(folders) or None, 'title': os.path.basename(rel)[:-4], 'author': '',
                'file': os.path.basename(rel), 'pages': pages, 'w': w, 'h': h, 'size': st.st_size, 'rev': rev, **lie,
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
            if old and old[0] == st.st_size and old[1] == int(st.st_mtime) and (not old[2] or 'gaps' in old[2]):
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


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    threading.Thread(target=LIB.keep_up, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
