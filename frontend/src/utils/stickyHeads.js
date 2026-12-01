// Table headings that stay in view while the PAGE scrolls, also for tables in
// a box that scrolls sideways (1 Dec 2026: "header na chupe ... dikhta nhi
// column ka naam" - then "scroll double lga diye thik nhi lag rhe").
//
// CSS `position: sticky` cannot do it there: a box with overflow-x auto is a
// scroll box to the browser, so a heading inside it sticks to that box, which
// never scrolls up or down, and goes off the top with the rows. Capping the
// box's height made it work but gave every list a second scrollbar.
//
// So the page keeps its one scrollbar and, while a table's top has gone above
// the top bar (or above the top of the box the page scrolls in, e.g. a
// dialog), its heading cells are moved down by that much with a transform -
// never below the table's last row. Tables whose own box scrolls up and down
// are left to CSS sticky, which already works there.

const MOVED = new Set();            // heading cells moved last time
let queued = false;

function scrollsY(el) {
  if (el.scrollHeight <= el.clientHeight + 1) return false;
  const oy = getComputedStyle(el).overflowY;
  return oy === "auto" || oy === "scroll";
}

function sideBox(table) {
  let el = table.parentElement;
  for (let i = 0; el && i < 5; i += 1, el = el.parentElement) {
    const cs = getComputedStyle(el);
    if (cs.overflowX === "auto" || cs.overflowX === "scroll") return el;
  }
  return null;
}

// The line a heading must not go above, in viewport (rect) units.
function topLine(box) {
  let line = 0;
  for (let el = box.parentElement; el && el !== document.body; el = el.parentElement) {
    if (scrollsY(el)) { line = el.getBoundingClientRect().top; break; }
  }
  if (!box.closest('[role="dialog"]')) {
    const bar = document.querySelector("[data-dx-topbar]");
    if (bar) line = Math.max(line, bar.getBoundingClientRect().bottom);
  }
  return line;
}

function place() {
  queued = false;
  const now = new Set();
  for (const table of document.querySelectorAll("table")) {
    const head = table.tHead;
    if (!head || !head.rows.length) continue;
    const box = sideBox(table);
    if (!box || scrollsY(box)) continue;            // CSS sticky handles these
    const cells = head.querySelectorAll("th");
    if (!cells.length) continue;
    const t = table.getBoundingClientRect();
    const h = head.getBoundingClientRect();
    if (!t.height || !head.offsetHeight) continue;
    // rect units -> the cells' own CSS px (the page may be zoomed, see displayScale)
    const scale = h.height / head.offsetHeight || 1;
    const over = topLine(box) - t.top;              // how far the top has gone under the line
    const room = t.height - h.height;               // never past the last row
    const shift = Math.max(0, Math.min(over, room)) / scale;
    if (shift <= 0.5) continue;
    for (const th of cells) {
      th.style.transform = `translateY(${shift}px)`;
      th.style.zIndex = "6";
      now.add(th);
    }
  }
  for (const th of MOVED) {
    if (!now.has(th)) { th.style.transform = ""; th.style.zIndex = ""; }
  }
  MOVED.clear();
  now.forEach((th) => MOVED.add(th));
}

function queue() {
  if (queued) return;
  queued = true;
  requestAnimationFrame(place);
}

export function installStickyHeads() {
  if (typeof window === "undefined" || window.__dxStickyHeads) return;
  window.__dxStickyHeads = true;
  // Capture: a scroll of any box (page, dialog, main) reaches this.
  document.addEventListener("scroll", queue, { capture: true, passive: true });
  window.addEventListener("resize", queue, { passive: true });
  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(queue).observe(document.body, { childList: true, subtree: true });
  }
  queue();
}
