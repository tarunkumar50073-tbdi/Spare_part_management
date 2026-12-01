// Table headings that stay in view while the PAGE scrolls, also for tables in
// a box that scrolls sideways (1 Dec 2026: "header na chupe ... dikhta nhi
// column ka naam" - "scroll double lga diye thik nhi lag rhe" - "heading
// dheere dheere uper nhi jaani chahiye, tiki rhni chahiye").
//
// CSS `position: sticky` cannot do it there: a box with overflow-x auto is a
// scroll box to the browser, so a heading inside it sticks to that box, which
// never scrolls up or down. Capping the box's height gave a second scrollbar;
// moving the heading with a transform lagged a frame behind the page's own
// (compositor) scrolling, so it crept up and jumped back.
//
// So: while such a table's top has gone above the top bar and its rows are
// still under it, a copy of its heading row is shown in a position:fixed strip
// right under the top bar - fixed, so the page's scrolling never moves it. It
// has the same column widths, follows the box's sideways scroll, and a click
// on it is passed to the same element of the real heading (sorting, select-all
// boxes keep working). Tables whose own box scrolls up / down, and tables in
// dialogs, keep CSS sticky, which already works there.

const floats = new Map();            // table -> { wrap, table, html, widths }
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

// The line the heading sits under, in viewport (rect) units: the top bar's
// bottom, or the top of a box the page scrolls in.
function topLine(box) {
  let line = 0;
  for (let el = box.parentElement; el && el !== document.body; el = el.parentElement) {
    if (scrollsY(el)) { line = el.getBoundingClientRect().top; break; }
  }
  const bar = document.querySelector("[data-dx-topbar]");
  if (bar) line = Math.max(line, bar.getBoundingClientRect().bottom);
  return line;
}

// The same element in the real heading as `el` is in the copy.
function twin(copyHead, realHead, el) {
  const path = [];
  for (let n = el; n && n !== copyHead; n = n.parentElement) {
    path.unshift(Array.prototype.indexOf.call(n.parentElement.children, n));
  }
  let t = realHead;
  for (const i of path) { t = t && t.children[i]; }
  return t || null;
}

function make(real) {
  const wrap = document.createElement("div");
  wrap.setAttribute("data-dx-float-head", "");
  wrap.setAttribute("aria-hidden", "true");
  Object.assign(wrap.style, {
    position: "fixed", zIndex: "15", overflow: "hidden", display: "none",
    boxShadow: "0 4px 10px rgba(15,31,56,0.08)", pointerEvents: "auto",
  });
  const table = document.createElement("table");
  table.style.tableLayout = "fixed";
  wrap.appendChild(table);
  wrap.addEventListener("click", (e) => {
    const f = floats.get(real);
    if (!f || !real.tHead) return;
    const target = twin(f.table.tHead, real.tHead, e.target);
    if (target && typeof target.click === "function") target.click();
  });
  document.body.appendChild(wrap);
  return { wrap, table, html: null, widths: "" };
}

function fill(f, real) {
  const head = real.tHead;
  const html = head.outerHTML;
  const ths = Array.from(head.querySelectorAll("th"));
  const widths = `${real.offsetWidth}|${ths.map((th) => th.offsetWidth).join(",")}`;
  if (f.html === html && f.widths === widths) return;
  f.html = html;
  f.widths = widths;
  f.table.className = real.className;
  const rs = getComputedStyle(real);
  Object.assign(f.table.style, { width: `${real.offsetWidth}px`, borderCollapse: rs.borderCollapse,
                                 borderSpacing: rs.borderSpacing });
  const cs = getComputedStyle(real);
  const thBg = ths[0] ? getComputedStyle(ths[0]).backgroundColor : "";
  Object.assign(f.wrap.style, { fontFamily: cs.fontFamily, fontSize: cs.fontSize, color: cs.color,
                                background: thBg && thBg !== "rgba(0, 0, 0, 0)" ? thBg : "" });
  f.table.innerHTML = "";
  const copy = head.cloneNode(true);
  copy.querySelectorAll("[id]").forEach((n) => n.removeAttribute("id"));
  const copyThs = copy.querySelectorAll("th");
  ths.forEach((th, i) => {
    const c = copyThs[i];
    if (!c) return;
    const w = `${th.offsetWidth}px`;
    Object.assign(c.style, { width: w, minWidth: w, maxWidth: w, boxSizing: "border-box", position: "static", transform: "" });
  });
  f.table.appendChild(copy);
}

function place() {
  queued = false;
  const seen = new Set();
  for (const real of document.querySelectorAll("table")) {
    if (real.closest("[data-dx-float-head]") || real.closest('[role="dialog"]')) continue;
    const head = real.tHead;
    if (!head || !head.rows.length) continue;
    const box = sideBox(real);
    if (!box || scrollsY(box)) continue;             // CSS sticky handles these
    if (!head.offsetHeight) continue;
    const t = real.getBoundingClientRect();
    const h = head.getBoundingClientRect();
    const line = topLine(box);
    const show = t.top < line && t.bottom - h.height > line;
    let f = floats.get(real);
    if (!show) { if (f) f.wrap.style.display = "none"; seen.add(real); continue; }
    if (!f) { f = make(real); floats.set(real, f); }
    seen.add(real);
    fill(f, real);
    // rect units -> CSS px (the page may be zoomed, see lib/displayScale.js)
    const scale = h.height / head.offsetHeight || 1;
    const b = box.getBoundingClientRect();
    Object.assign(f.wrap.style, {
      display: "block", top: `${line / scale}px`, left: `${b.left / scale}px`,
      width: `${box.clientWidth}px`, height: `${head.offsetHeight}px`,
    });
    f.table.style.transform = `translateX(${-box.scrollLeft}px)`;
  }
  for (const [real, f] of floats) {
    if (!seen.has(real) || !real.isConnected) {
      if (!real.isConnected) { f.wrap.remove(); floats.delete(real); } else f.wrap.style.display = "none";
    }
  }
}

function queue() {
  if (queued) return;
  queued = true;
  requestAnimationFrame(place);
}

export function installStickyHeads() {
  if (typeof window === "undefined" || window.__dxStickyHeads) return;
  window.__dxStickyHeads = true;
  // Capture: a scroll of any box (page, main, a table's sideways box) reaches this.
  document.addEventListener("scroll", queue, { capture: true, passive: true });
  window.addEventListener("resize", queue, { passive: true });
  if (typeof MutationObserver !== "undefined") {
    // Only page changes - never the copies' own updates (that would loop).
    new MutationObserver((list) => {
      if (list.some((m) => !(m.target instanceof Element) || !m.target.closest("[data-dx-float-head]"))) queue();
    }).observe(document.body, { childList: true, subtree: true });
  }
  queue();
}
