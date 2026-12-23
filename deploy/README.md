# Folio on the homelab

Folio is a static app, so the server only hands out files: the app at `/`, and at `/library/` the folders it reads
books from, listed as JSON (nginx `autoindex_format json`). Here those are two folders mounted read-only where they
already are:

- `library/Zotero/` — Zotero's `storage` folder (one folder per attachment; Folio passes over those key folders), so
  every PDF attached in Zotero lands on a **Zotero** shelf.
- `library/GoodNotes/` — the folder GoodNotes backs up its notebooks to as PDFs; a **GoodNotes** shelf, with
  GoodNotes' own folders as sections.

When Folio opens it lists the library, brings in what is new, and renews any file that changed there (a notebook
written in since), keeping its place, bookmarks and marks. Nothing is copied or written on the server.

Reach it over Tailscale only: the container listens on 127.0.0.1, and `tailscale serve` puts HTTPS in front (the
service worker and home-screen app need a secure origin on iPhone and iPad).

## Set up

1. Clone this repo where the homelab keeps app checkouts.
2. Next to `compose.yaml`, write `.env`:

   ```
   FOLIO_APP=/path/to/folio              # this checkout
   ZOTERO_STORAGE=/path/to/Zotero/storage
   GOODNOTES_DIR=/path/to/GoodNotes backup folder
   FOLIO_PORT=8095                       # any free port; bound to 127.0.0.1
   ```

   (or copy `compose.yaml` and `nginx.conf` into the homelab repo's own layout).
3. `docker compose up -d`, then check: `curl -sI http://127.0.0.1:8095/vendor/pdfjs/pdf.worker.min.mjs` says
   `application/javascript`, and `curl -s http://127.0.0.1:8095/library/` lists `Zotero` and `GoodNotes`.
4. HTTPS on the tailnet only, on a port of its own so other `tailscale serve` entries stay as they are:

   ```
   tailscale serve --bg --https=8443 http://127.0.0.1:8095
   ```

   Open `https://<machine>.<tailnet>.ts.net:8443/` on the phone, then Share → Add to Home Screen. Never `funnel`.
5. Updating the app later: `git pull` in the checkout.

Any other folder of PDFs can join the same way: mount it read-only at `/srv/library/<Shelf name>`.
