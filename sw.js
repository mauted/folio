// The app's offline copy. The library service (deploy/library.py) stamps VERSION with the app's version as it serves this file.
const VERSION = '0a5cfdb6448a';
const CACHE = 'folio-' + VERSION;
const FILES = ["./","index.html","manifest.webmanifest","css/app.css","js/airleaf.js","js/anim.js","js/arrange.js","js/backup.js","js/beams.js","js/bend.js","js/binding.js","js/block.js","js/book3d.js","js/booklight.js","js/bookmats.js","js/gestures.js","js/icons.js","js/ink.js","js/jump.js","js/lampshow.js","js/leaf.js","js/leaves.js","js/library.js","js/lightfield.js","js/lighting.js","js/lights.js","js/loupe.js","js/main.js","js/markers.js","js/openbook.js","js/pages.js","js/pagestore.js","js/palette.js","js/paper.js","js/papermaps.js","js/pdfdoc.js","js/reader-common.js","js/reader-fit.js","js/reader-view.js","js/reader.js","js/remote.js","js/room.js","js/roomlight.js","js/shelf.js","js/shelfdeco.js","js/stage.js","js/stamping.js","js/store.js","js/text.js","js/textstore.js","js/textures.js","js/thumbs.js","js/titles.js","js/turning.js","js/ui-book.js","js/ui-common.js","js/ui-ink.js","js/ui-panel.js","js/ui-pictures.js","js/ui-room.js","js/ui-shelf.js","js/ui.js","js/words.js","js/years.js","js/zip.js","vendor/pdfjs/pdf.min.mjs","vendor/pdfjs/pdf.worker.min.mjs","vendor/pdfjs/standard_fonts/FoxitDingbats.pfb","vendor/pdfjs/standard_fonts/FoxitFixed.pfb","vendor/pdfjs/standard_fonts/FoxitFixedBold.pfb","vendor/pdfjs/standard_fonts/FoxitFixedBoldItalic.pfb","vendor/pdfjs/standard_fonts/FoxitFixedItalic.pfb","vendor/pdfjs/standard_fonts/FoxitSerif.pfb","vendor/pdfjs/standard_fonts/FoxitSerifBold.pfb","vendor/pdfjs/standard_fonts/FoxitSerifBoldItalic.pfb","vendor/pdfjs/standard_fonts/FoxitSerifItalic.pfb","vendor/pdfjs/standard_fonts/FoxitSymbol.pfb","vendor/pdfjs/standard_fonts/LiberationSans-Bold.ttf","vendor/pdfjs/standard_fonts/LiberationSans-BoldItalic.ttf","vendor/pdfjs/standard_fonts/LiberationSans-Italic.ttf","vendor/pdfjs/standard_fonts/LiberationSans-Regular.ttf","vendor/three/three.module.min.js","fonts/folio-caps.woff2","fonts/folio-display-italic.woff2","fonts/folio-display.woff2","fonts/folio-serif-italic.woff2","fonts/folio-serif.woff2","icons/icon-180.png","icons/icon-192.png","icons/icon-512.png","assets/bindings/cloth.webp","assets/bindings/leather.webp","assets/book/edges.webp","assets/light/candle-front.webp","assets/light/candle-table.webp","assets/light/desk-front.webp","assets/light/oil-front.webp","assets/light/oil-table.webp","assets/light/rain.webp","assets/light/sun.webp","assets/oak.webp","assets/paper/wove.webp","assets/ui/bindings.webp","assets/ui/boards.webp","assets/ui/lights.webp","assets/ui/papers.webp","assets/ui/tray.webp"];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(FILES)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('folio-') && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

// Cache first (the app is versioned as a whole), falling back to the network for anything new.
self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin) return;
  // the library on the server (remote.js): always asked afresh, and its PDFs live in the app's own store, not here
  if (url.pathname.startsWith(new URL('library/', self.registration.scope).pathname)) return;
  e.respondWith(
    caches.match(req, { ignoreSearch: true }).then((hit) => {
      if (hit) return hit;
      return fetch(req)
        .then((res) => {
          if (res.ok && res.type === 'basic') {
            const copy = res.clone();
            caches.open(CACHE).then((c) => c.put(req, copy));
          }
          return res;
        })
        .catch(() => (req.mode === 'navigate' ? caches.match('./') : Response.error()));
    }),
  );
});
