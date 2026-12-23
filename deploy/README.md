# Folio on the homelab

One small service, `library.py`, serves the app and its library:

- **Shelves, read in place:** Zotero's WebDAV store (`<KEY>.zip`, the PDF inside each zip is the book) and GoodNotes'
  backup folder. Both are mounted read-only; nothing is copied.
- **One tree of topics:** Zotero's collections and GoodNotes' folders are merged by name, so *Learning / Physics* holds
  the papers and the notebooks together. A top folder both have only holds the topics: each folder in it is a shelf
  (*Physics*, *Mathematics*). Any other top folder is a shelf itself. Books in no folder stand under Unfiled.
- **Zotero's collections:** with a read-only Zotero API key, the service reads your collections and items
  from Zotero's Web API (checked every couple of minutes, fetched again only when the library changed). A paper stands
  in each of its collections, sharing one PDF, page and ink; papers in none stand under Unfiled; titles and authors
  are Zotero's. Without a key, Zotero's books are all under Unfiled, named from the files (`Author - Year - Title.pdf`).
- **An index that loads at once:** `/library/index.json` lists every book with its pages and page shape, kept in
  memory and in a cache, and brought up to date in the background (a file is read again only when it changes).
- **A book's PDF only when it's opened:** `/library/books/<id>.pdf`. The browser keeps the books you have opened,
  nothing else; a book that changed on the server (a notebook written in) is fetched again next time.
- **Where you are, on every device:** your page and bookmarks in each book, and your ink, are kept by the service
  (one small JSON file per book in the state folder). Folio sends them as you read and picks them up when it opens or
  comes back to the front; the latest wins.

Books you add from the device itself (PDFs, folders) stay on that device only.

## Run it

From `deploy/` in a checkout (the app is served from that same checkout), with `.env` next to `compose.yaml`:

```
ZOTERO_DIR=/path/to/zotero-webdav/zotero
GOODNOTES_DIR=/path/to/GoodNotes backup folder
FOLIO_STATE_DIR=/path/to/folio-state   # writable; keep it (reading positions and ink)
FOLIO_PORT=8100                         # bound to 127.0.0.1 only
FOLIO_UID=1000                          # a user that can read both folders and write the state folder
FOLIO_GID=1000
ZOTERO_USER_ID=1234567                  # optional: zotero.org → Settings → Security, "Your user ID"
ZOTERO_API_KEY=…                        # optional: a key there with "Allow library access" only (read-only)
```

```
docker compose up -d --build
curl -s http://127.0.0.1:8100/library/index.json | head -c 300
tailscale serve --bg --https=8443 http://127.0.0.1:8100
```

Open `https://<machine>.<tailnet>.ts.net:8443/`, and on a phone Share → Add to Home Screen. HTTPS comes only from
`tailscale serve`, so it is reachable over the tailnet alone. Never `funnel`.

Deploying: a push to `main` deploys by itself (`.github/workflows/deploy.yml`, on a self-hosted runner on the host:
`scripts/install-folio-runner.sh` sets it up once). By hand: `git pull`, then `docker compose up -d --build` if `deploy/` changed (the app itself is read from the
checkout, so a pull is enough for it). The service stamps `sw.js` with a hash of the app's files, so every device
picks up the new version by itself the next time Folio comes to the front (at once on the shelf, or when the open
book is closed).
