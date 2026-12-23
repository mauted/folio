# Folio on the homelab

Folio is a static app, so the server only has to hand out files: the app at `/` and a folder of PDFs at `/library/`,
listed as JSON (nginx `autoindex_format json`). When Folio opens it lists the library, brings in what is new (first
folder = shelf, deeper folders = sections), and renews any file that changed there, such as a notebook written in
since. `library/folio-meta.json` can give titles and authors: `{"Physics/QM/paper.pdf": {"title": "…", "author": "…"}}`.

Reach it over Tailscale only: the container listens on 127.0.0.1, and `tailscale serve` puts HTTPS in front (the
service worker and home-screen app need a secure origin on iPhone and iPad).

## Set up

1. Clone this repo where the homelab keeps app checkouts, and make a library folder on a disk with room (the PDFs are
   read-only to the container; keep them off the system disk if it is nearly full).
2. Next to `compose.yaml`, write `.env`:

   ```
   FOLIO_APP=/path/to/folio          # this checkout
   FOLIO_LIBRARY=/path/to/folio-library
   FOLIO_PORT=8095                   # any free port; bound to 127.0.0.1
   ```

   (or copy `compose.yaml` and `nginx.conf` into the homelab repo's own layout).
3. `docker compose up -d`, then check: `curl -sI http://127.0.0.1:8095/vendor/pdfjs/pdf.worker.min.mjs` says
   `application/javascript`, and `curl -s http://127.0.0.1:8095/library/` is a JSON list.
4. HTTPS on the tailnet only, on a port of its own so other `tailscale serve` entries stay as they are:

   ```
   tailscale serve --bg --https=8443 http://127.0.0.1:8095
   ```

   Open `https://<machine>.<tailnet>.ts.net:8443/` on the phone, then Share → Add to Home Screen. Never `funnel`.
5. Updating the app later: `git pull` in the checkout. The library needs nothing: Folio looks each time it opens.

## Filling the library

`fetch_papers.py` (standard library only) saves legal open copies — arXiv, and the open-access locations OpenAlex
lists — of the papers in a tab-separated manifest with the columns
`zotero_key type folder file title author date doi arxiv isbn url`:

```
python3 -I fetch_papers.py manifest.tsv /path/to/folio-library report.tsv
```

It never overwrites a file that is there, checks every download is a real PDF, keeps a polite pace, and writes
`folio-meta.json` and a report of what it could not find. Keep the manifest and the PDFs out of this repo.

GoodNotes notebooks can join as their own shelf: mount (read-only) or mirror the folder their PDFs are exported to as
`<library>/GoodNotes/`, keeping GoodNotes' own folders, which become sections. Never write into GoodNotes' folder.
