# Working on Folio

## Commit and push

- Commit to `main` and push right away, as soon as a change is done and checked. Mauricio doesn't want to approve each
  push: don't wait for a go-ahead, and don't leave finished work uncommitted or in a patch.
- No branches and no pull requests. If `main` has moved, rebase onto it and push again; never force-push.
- A push to `main` is a deploy: `.github/workflows/deploy.yml` brings `~/code/folio` on mautedpc up to it and rebuilds
  the library service (`deploy/`). So check before pushing: `node --check` on the JavaScript you changed, and for
  `deploy/library.py` a run against a folder of PDFs.
- After pushing, see that the deploy passed. If it failed, fix it or revert, and push that.
- Still ask first before anything a revert can't undo: deleting reading positions or ink (the state folder), or
  changing anything on mautedpc outside this repo's own service.

This repo is public: no keys, addresses, book titles or other personal details in code, commits or workflow output.
Zotero's and GoodNotes' folders are only ever read.
