// Which page lies on which leaf.
//
// A PDF's pages go onto the leaves one after another, page 1 on the front of the first. But where page 1 is the book's
// cover it is printed on the outside of the front board (look.coverMode 'image'), and doesn't come again inside. What
// follows then lies as it does in a real book, which meta.from says, the page on the front of the first leaf:
//   1  every page is inside, the first too (a stamped cover; or you have written on page 1: that stays within reach)
//   0  the same behind a blank leaf's front: page 1 lies on its back, on the left
//   3  page 2 is the cover's own back, pasted down inside the front board, and the leaves begin with page 3: so it is in
//      scanned books, and wherever the odd numbers in print stand on the PDF's odd pages
//   2  the leaves begin with page 2
// The odd numbers printed on the pages lie on the right, as in any book. Where they stand on the PDF's even pages (front
// matter of an odd number of pages, say) meta.flip is 1, and the leaves begin with 0 or 2; 0, or with no numbers to go
// by: the PDF's own odd pages lie on the right. meta.cut 1: you wrote on page 1, so it stays inside.
//
// Places in a book (meta.spread, bookmarks, flagNames) say how many leaves lie on the left; when the pages move to other
// leaves, those are counted anew (relay).

export const fromOf = (meta) => meta.from ?? 1;

/** The first page there is inside. */
export const firstInside = (from) => (from > 1 ? 2 : 1);

export const leavesOf = (pages, from = 1) => Math.max(1, Math.ceil((pages - from + 1) / 2));

/** Does page n lie on the right-hand side? */
export const onRight = (from, n) => (n - from) % 2 === 0;

/** How many leaves lie on the left where page n is open. */
export const spreadOf = (from, n) => Math.max(0, Math.floor((n - from + 1) / 2));

/** The place a book begins at: past the blank front of its first leaf, if it has one. */
export const startOf = (from) => (from < 1 ? 1 : 0);

/** The pages open there: { left, right }, null where there is none. */
export function pagesAt(from, pages, s) {
  const l = 2 * s + from - 1;
  return { left: l >= firstInside(from) && l <= pages ? l : null, right: l + 1 >= firstInside(from) && l + 1 <= pages ? l + 1 : null };
}

/** The page a place is called by: the left-hand one; at the very front the first there is. */
export const pageOf = (from, pages, s) => Math.min(pages, Math.max(firstInside(from), 2 * s + from - 1));

/** How far a book has been read: the last page seen (0: not begun). */
export const readTo = (meta) => (meta.spread ? pageOf(fromOf(meta), meta.pages || 1, meta.spread) : 0);

/** What `from` should be, by the cover it has. */
export function fromFor(meta) {
  if (!(meta.pages > 1)) return 1;
  if (!meta.look || meta.look.coverMode !== 'image' || meta.cut === 1) return meta.flip ? 0 : 1;
  return meta.flip ? 2 : Math.min(meta.pages, 3);
}

/** The place s, counted for leaves that begin with page `to` instead of `from`: where the same even page is open. */
export function moved(s, from, to) {
  const l = 2 * s + from - 1;
  return spreadOf(to, l % 2 ? l + 1 : l);
}

/** Lay a book's pages on the leaves anew: its places go with the pages. */
export function relay(meta, to) {
  const from = fromOf(meta);
  if (to === from) return false;
  if (meta.spread && meta.side != null) {
    // (one page at a time: exactly that page)
    const n = Math.max(firstInside(to), 2 * meta.spread + from - 1 + meta.side);
    meta.spread = spreadOf(to, n);
    meta.side = onRight(to, n) ? 1 : 0;
  } else if (meta.spread) meta.spread = moved(meta.spread, from, to);
  if (meta.bookmarks) meta.bookmarks = [...new Set(meta.bookmarks.map((s) => moved(s, from, to)))].sort((a, b) => a - b);
  if (meta.flagNames) meta.flagNames = Object.fromEntries(Object.entries(meta.flagNames).map(([s, name]) => [moved(+s, from, to), name]));
  if ((to - from) % 2) delete meta.inner; // (the other side of every page is at the spine now: to be measured again)
  if (to === 1) delete meta.from;
  else meta.from = to;
  return true;
}
