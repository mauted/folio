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
// Where the numbers change sides further in (a scan with a page missing, or one there twice), a blank page is put before
// the page they do so at (meta.gaps), and `from` says that too: "0 276 401" is 0, with blanks before pages 276 and 401.
//
// Places in a book (meta.spread, bookmarks, flagNames) say how many leaves lie on the left; when the pages move to other
// leaves, those are counted anew (relay).

export const fromOf = (meta) => meta.from ?? 1;

/** `from` taken apart: the page the leaves begin with, and the pages with a blank one before them. */
const parts = new Map();
function lie(from) {
  let p = parts.get(from);
  if (!p) {
    const [first, ...gaps] = String(from).split(' ').map(Number);
    parts.set(from, (p = { first, gaps }));
  }
  return p;
}
/** Pages and blanks counted together: the place page n has among them … */
function placeOf(from, n) {
  let at = n;
  for (const g of lie(from).gaps) if (g <= n) at++;
  return at;
}
/** … and the page at a place, null where that is a blank. */
function pageIn(from, at) {
  let n = at;
  for (const g of lie(from).gaps) {
    if (g === n) return null;
    if (g > n) break;
    n--;
  }
  return n;
}

/** The page the leaves begin with. */
export const firstOf = (from) => lie(from).first;

/** The first page there is inside. */
export const firstInside = (from) => (firstOf(from) > 1 ? 2 : 1);

export const leavesOf = (pages, from = 1) => Math.max(1, Math.ceil((placeOf(from, pages) - firstOf(from) + 1) / 2));

/** Does page n lie on the right-hand side? */
export const onRight = (from, n) => (placeOf(from, n) - firstOf(from)) % 2 === 0;

/** How many leaves lie on the left where page n is open. */
export const spreadOf = (from, n) => Math.max(0, Math.floor((placeOf(from, n) - firstOf(from) + 1) / 2));

/** The leaf page n is on. */
export const leafOf = (from, n) => Math.floor((placeOf(from, n) - firstOf(from)) / 2);

/** The place a book begins at: past the blank front of its first leaf, if it has one. */
export const startOf = (from) => (firstOf(from) < 1 ? 1 : 0);

const inside = (from, pages, at) => {
  const n = pageIn(from, at);
  return n != null && n >= firstInside(from) && n <= pages ? n : null;
};

/** The pages open there: { left, right }, null where there is none. */
export function pagesAt(from, pages, s) {
  const l = 2 * s + firstOf(from) - 1;
  return { left: inside(from, pages, l), right: inside(from, pages, l + 1) };
}

/** The two sides of leaf k, front and back: null for a side with nothing on it. */
export function sidesOf(from, pages, k) {
  const f = 2 * k + firstOf(from);
  return [inside(from, pages, f), inside(from, pages, f + 1)];
}

/** The page a place is called by: the left-hand one, or the only one; at the very front the first there is. */
export function pageOf(from, pages, s) {
  const { left, right } = pagesAt(from, pages, s);
  return left ?? right ?? (s > 0 ? pages : firstInside(from));
}

/** How far a book has been read: the last page seen (0: not begun). */
export const readTo = (meta) => (meta.spread ? pageOf(fromOf(meta), meta.pages || 1, meta.spread) : 0);

/** What `from` should be, by the cover it has and the numbers printed in it. */
export function fromFor(meta) {
  if (!(meta.pages > 1)) return 1;
  const covered = meta.look && meta.look.coverMode === 'image' && meta.cut !== 1;
  const first = covered ? (meta.flip ? 2 : Math.min(meta.pages, 3)) : meta.flip ? 0 : 1;
  const gaps = (meta.gaps || []).filter((g) => g > Math.max(first, 1) && g <= meta.pages);
  return gaps.length ? [first, ...gaps].join(' ') : first;
}

/** The place s, counted for pages that lie as `to` says instead of `from`: where the same even page is open. */
export function moved(s, from, to) {
  const l = 2 * s + firstOf(from) - 1;
  const both = [pageIn(from, l), pageIn(from, l + 1)].filter((n) => n != null);
  return spreadOf(to, both.find((n) => n % 2 === 0) ?? both[0]);
}

/** The same place, and the side of it you look at, with one page at a time: exactly that page. */
export function movedOne(s, side, from, to, pages) {
  const at = pagesAt(from, pages, s);
  const n = Math.max(firstInside(to), (side ? at.right : at.left) ?? pageOf(from, pages, s));
  return { s: spreadOf(to, n), side: onRight(to, n) ? 1 : 0 };
}

/** Does any page lie on the other side then? (What was measured at the spine has to be measured again.) */
export const turned = (from, to) => (firstOf(to) - firstOf(from)) % 2 !== 0 || String(lie(from).gaps) !== String(lie(to).gaps);

/** Lay a book's pages on the leaves anew: its places go with the pages. */
export function relay(meta, to) {
  const from = fromOf(meta);
  if (to === from) return false;
  if (meta.spread && meta.side != null) {
    const at = movedOne(meta.spread, meta.side, from, to, meta.pages);
    meta.spread = at.s;
    meta.side = at.side;
  } else if (meta.spread) meta.spread = moved(meta.spread, from, to);
  if (meta.bookmarks) meta.bookmarks = [...new Set(meta.bookmarks.map((s) => moved(s, from, to)))].sort((a, b) => a - b);
  if (meta.flagNames) meta.flagNames = Object.fromEntries(Object.entries(meta.flagNames).map(([s, name]) => [moved(+s, from, to), name]));
  if (turned(from, to)) delete meta.inner;
  if (to === 1) delete meta.from;
  else meta.from = to;
  return true;
}
