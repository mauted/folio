#!/usr/bin/env python3
"""Fill a Folio library with legal open copies of the papers in a manifest.

    python3 -I fetch_papers.py manifest.tsv /path/to/library [report.tsv]

The manifest is tab-separated with a header row holding at least: zotero_key, type, folder, file, title, author,
doi, arxiv. Each paper is saved as <library>/<folder>/<file>, and <library>/folio-meta.json gets its title and author.

Only open copies are taken: arXiv, and the open-access locations OpenAlex lists for a DOI or an exact title. A file
already in place is left alone. Nothing but the Python standard library is needed.
"""
import csv
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

UA = 'folio-library-fetch/1.0'
MIN_BYTES = 20_000
last = {}


def wait(host, gap):
    t = last.get(host, 0) + gap - time.time()
    if t > 0:
        time.sleep(t)
    last[host] = time.time()


def get(url, accept=None, gap=1.5):
    host = urllib.parse.urlsplit(url).hostname or ''
    wait(host, 3.5 if 'arxiv.org' in host else gap)
    req = urllib.request.Request(url, headers={'User-Agent': UA, **({'Accept': accept} if accept else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(), r.headers.get('content-type', '')


def norm(s):
    s = unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', ' ', s).strip()


def surnames(authors):
    out = set()
    for a in re.split(r',|\bet al\b', authors or ''):
        w = norm(a).split()
        if w:
            out.add(w[-1])
    return out


def arxiv_pdf(aid):
    return f'https://arxiv.org/pdf/{aid}'


def oa_urls(work):
    urls = []
    locs = [work.get('best_oa_location')] + (work.get('locations') or [])
    for loc in locs:
        if not loc or not loc.get('is_oa'):
            continue
        if loc.get('pdf_url'):
            urls.append(loc['pdf_url'])
        land = loc.get('landing_page_url') or ''
        m = re.search(r'arxiv\.org/abs/([^\s?#]+)', land)
        if m:
            urls.append(arxiv_pdf(m.group(1)))
    seen = set()
    return [u for u in urls if not (u in seen or seen.add(u))]


def openalex_doi(doi):
    body, _ = get('https://api.openalex.org/works/doi:' + urllib.parse.quote(doi, safe='/'))
    return json.loads(body)


def title_matches(want_title, want_authors, title, authors):
    if norm(title) != norm(want_title):
        return False
    want = surnames(want_authors)
    return not want or bool(want & surnames(', '.join(authors)))


def openalex_title(title, authors):
    q = urllib.parse.urlencode({'search': title, 'per-page': '5'})
    body, _ = get('https://api.openalex.org/works?' + q)
    for w in json.loads(body).get('results', []):
        names = [a.get('author', {}).get('display_name', '') for a in w.get('authorships', [])]
        if title_matches(title, authors, w.get('title') or '', names):
            return w
    return None


def arxiv_title(title, authors):
    q = urllib.parse.urlencode({'search_query': 'ti:"%s"' % re.sub(r'["]', '', title), 'max_results': '5'})
    body, _ = get('http://export.arxiv.org/api/query?' + q)
    ns = {'a': 'http://www.w3.org/2005/Atom'}
    for e in ET.fromstring(body).findall('a:entry', ns):
        t = ' '.join((e.findtext('a:title', '', ns) or '').split())
        names = [a.findtext('a:name', '', ns) for a in e.findall('a:author', ns)]
        if title_matches(title, authors, t, names):
            aid = (e.findtext('a:id', '', ns) or '').rsplit('/abs/', 1)[-1]
            return arxiv_pdf(re.sub(r'v\d+$', '', aid))
    return None


def candidates(row):
    out = []
    if row.get('arxiv'):
        out.append(('arxiv', arxiv_pdf(row['arxiv'])))
    if row.get('doi') and not row['doi'].lower().startswith('10.48550/'):
        try:
            out += [('openalex', u) for u in oa_urls(openalex_doi(row['doi']))]
        except Exception as err:
            print('  openalex doi:', err, file=sys.stderr)
    if not out:
        try:
            w = openalex_title(row['title'], row.get('author', ''))
            if w:
                out += [('openalex-title', u) for u in oa_urls(w)]
        except Exception as err:
            print('  openalex title:', err, file=sys.stderr)
    if not out and row.get('type') != 'Book':
        try:
            u = arxiv_title(row['title'], row.get('author', ''))
            if u:
                out.append(('arxiv-title', u))
        except Exception as err:
            print('  arxiv title:', err, file=sys.stderr)
    return out


def main():
    manifest, library = sys.argv[1], sys.argv[2]
    report_path = sys.argv[3] if len(sys.argv) > 3 else 'fetch-report.tsv'
    meta_path = os.path.join(library, 'folio-meta.json')
    meta = json.load(open(meta_path)) if os.path.exists(meta_path) else {}
    rows = list(csv.DictReader(open(manifest, newline=''), delimiter='\t'))
    report = []
    for row in rows:
        rel = f"{row['folder']}/{row['file']}".strip('/')
        dest = os.path.join(library, rel)
        print(row['title'][:80], file=sys.stderr)
        if os.path.exists(dest):
            report.append((row['zotero_key'], row['type'], 'already there', '', row['title']))
            meta.setdefault(rel, {'title': row['title'], 'author': row.get('author', '')})
            continue
        got = None
        for source, url in candidates(row):
            try:
                body, ctype = get(url, accept='application/pdf')
            except Exception as err:
                print('  ', url, err, file=sys.stderr)
                continue
            if body[:5] == b'%PDF-' and len(body) >= MIN_BYTES:
                got = (source, url, body)
                break
            print('  not a PDF:', url, ctype, len(body), file=sys.stderr)
        if not got:
            report.append((row['zotero_key'], row['type'], 'not found', '', row['title']))
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + '.part'
        with open(tmp, 'wb') as f:
            f.write(got[2])
        os.replace(tmp, dest)
        os.chmod(dest, 0o644)
        meta[rel] = {'title': row['title'], 'author': row.get('author', '')}
        report.append((row['zotero_key'], row['type'], 'saved', got[0] + ' ' + got[1], row['title']))
        with open(meta_path + '.part', 'w') as f:
            json.dump(meta, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(meta_path + '.part', meta_path)
    with open(meta_path + '.part', 'w') as f:
        json.dump(meta, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(meta_path + '.part', meta_path)
    os.chmod(meta_path, 0o644)
    with open(report_path, 'w', newline='') as f:
        w = csv.writer(f, delimiter='\t')
        w.writerow(['zotero_key', 'type', 'status', 'source', 'title'])
        w.writerows(report)
    saved = sum(1 for r in report if r[2] in ('saved', 'already there'))
    print(f'{saved} of {len(rows)} in the library; report in {report_path}', file=sys.stderr)


if __name__ == '__main__':
    main()
