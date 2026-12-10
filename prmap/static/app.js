// prmap's page. Paste a pull request and its map appears in place: each folder a panel, each method a
// row, and lines routed the way the 2D map routes them, out of the caller's row, down a trunk beside the
// target's column and into the target with an arrow. Everything shown comes from the analysis prmap
// writes as JSON; text from the pull request is set as text and never parsed as HTML.

const SVG = "http://www.w3.org/2000/svg";
const $ = (id) => document.getElementById(id);
const still = matchMedia("(prefers-reduced-motion: reduce)");

function fill(node, props, kids) {
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "text") node.textContent = v;
    else if (k === "class") node.setAttribute("class", v);
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid);
  return node;
}
const el = (tag, props, ...kids) => fill(document.createElement(tag), props, kids);
const sv = (tag, props, ...kids) => fill(document.createElementNS(SVG, tag), props, kids);

const ease = { inOut: (t) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2) };

async function api(path, body) {
  const init = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const r = await fetch(path, { ...init, credentials: "same-origin" });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.error || `The server answered ${r.status}.`), { status: r.status });
  return data;
}

const PR_LINK = /^\s*(?:(?:https?:\/\/)?(?:www\.)?github\.com\/([\w.-]+)\/([\w.-]+)\/pull\/(\d+)\S*|([\w.-]+)\/([\w.-]+)#(\d+))\s*$/;
function looksLikePr(text) { return PR_LINK.test(text || ""); }
function shortRef(slug, number) { return slug ? `${slug}#${number}` : "example"; }

// ---------------------------------------------------------------------------------------- layout
// Pixels at zoom 1. Columns by the analysis's rank (callers to the left of what they call), panels
// stacked in each column, one row per method in the order of the files, as the 2D map lays them out.

const ROW = 30, HEAD = 38, PADX = 14, DOT_X = PADX + 5, TEXT_X = PADX + 20, GAP_X = 120, GAP_Z = 28;
const MONO = '"SF Mono", SFMono-Regular, ui-monospace, Menlo, Consolas, monospace';
const FONT = `12.5px ${MONO}`;
const FONT_BOLD = `600 12.5px ${MONO}`;
const FONT_SMALL = `11px ${MONO}`;

const measurer = document.createElement("canvas").getContext("2d");
function textWidth(text, font) { measurer.font = font; return measurer.measureText(text).width + 2; }
function fitText(text, font, max) {
  if (textWidth(text, font) <= max) return text;
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2);
    if (textWidth(text.slice(0, mid) + "…", font) <= max) lo = mid; else hi = mid - 1;
  }
  return text.slice(0, lo) + "…";
}

function countText(box) {
  if (box.status === "context") return null;
  const breaks = (box.callers || []).filter((c) => c.fit === "breaks").length;
  if (breaks) return { text: `${breaks} breaking`, bad: true };
  if (box.caller_total) return { text: String(box.caller_total), bad: false };
  return null;
}

function layout(model) {
  const boxes = new Map(model.boxes.map((b) => [b.id, b]));
  const panels = model.components.map((comp) => {
    const ids = comp.files.flatMap((f) => f.boxes).filter((id) => boxes.has(id));
    let need = 0;
    for (const id of ids) {
      const b = boxes.get(id), count = countText(b);
      need = Math.max(need, textWidth(b.qual || b.name, b.status === "context" ? FONT : FONT_BOLD)
        + (count ? textWidth(count.text, FONT_SMALL) + 16 : 0));
    }
    return { comp, ids, need, h: HEAD + ids.length * ROW + 8, x: 0, y: 0, w: 0 };
  });
  const ranks = [...new Set(panels.map((p) => p.comp.rank))].sort((a, b) => a - b);
  const cols = [];
  let x = 0;
  for (const rank of ranks) {
    const column = panels.filter((p) => p.comp.rank === rank).sort((a, b) => a.comp.order - b.comp.order);
    const width = Math.ceil(Math.min(440, Math.max(220, TEXT_X + Math.max(...column.map((p) => p.need)) + PADX)));
    let y = 0;
    for (const p of column) { p.w = width; p.x = x; p.y = y; y += p.h + GAP_Z; }
    cols[rank] = { l: x, r: x + width, panels: column };
    x += width + GAP_X;
  }
  const rows = new Map();
  for (const p of panels) {
    p.ids.forEach((id, i) => {
      rows.set(id, { id, box: boxes.get(id), panel: p, i, col: p.comp.rank, y: p.y + HEAD + (i + 0.5) * ROW, l: p.x, r: p.x + p.w });
    });
  }
  return { panels, cols, rows };
}

// The 2D map's routing: every target gets its own trunk beside its column, and lines that skip a
// column travel along a free band between the panels of the columns in between.
function routes(L, edges) {
  const lanes = new Map();
  const lane = (side, col, key) => {
    const k = side + col;
    if (!lanes.has(k)) lanes.set(k, new Map());
    const m = lanes.get(k);
    if (!m.has(key)) m.set(key, m.size);
    return m.get(key);
  };
  const step = 6, maxLanes = Math.max(1, Math.floor((GAP_X / 2 - 16) / step));
  const Lx = (col, key) => L.cols[col].l - 16 - (lane("L", col, key) % maxLanes) * step;
  const Rx = (col, key) => L.cols[col].r + 16 + (lane("R", col, key) % maxLanes) * step;
  const used = new Map();
  const corridor = (c1, c2, want) => {
    let free = [[-Infinity, Infinity]];
    for (let k = Math.min(c1, c2) + 1; k < Math.max(c1, c2); k++) {
      if (!L.cols[k]) continue;
      const gaps = [];
      let y = -Infinity;
      for (const p of L.cols[k].panels) {
        if (p.y - 8 > y) gaps.push([y, p.y - 8]);
        y = Math.max(y, p.y + p.h + 8);
      }
      gaps.push([y, Infinity]);
      const next = [];
      for (const [a, b] of free) for (const [c, d] of gaps) {
        const lo = Math.max(a, c), hi = Math.min(b, d);
        if (hi - lo >= 10) next.push([lo, hi]);
      }
      free = next;
    }
    if (!free.length) return want;
    let best = free[0], bestD = Infinity;
    for (const iv of free) {
      const d = Math.abs(Math.min(Math.max(want, iv[0]), iv[1]) - want);
      if (d < bestD) { bestD = d; best = iv; }
    }
    const key = `${best[0]}`;
    const n = used.get(key) || 0;
    used.set(key, n + 1);
    if (best[1] === Infinity) return best[0] + 12 + n * step;
    if (best[0] === -Infinity) return best[1] - 12 - n * step;
    const room = Math.max(1, Math.floor((best[1] - best[0] - 8) / step));
    return (best[0] + best[1]) / 2 + ((n % room) - (room - 1) / 2) * step;
  };
  const out = [];
  const list = edges.filter((e) => L.rows.has(e.from) && L.rows.has(e.to) && e.from !== e.to);
  list.sort((a, b) => L.rows.get(a.to).y - L.rows.get(b.to).y);
  for (const e of list) {
    const A = L.rows.get(e.from), B = L.rows.get(e.to);
    let between = false;
    for (let k = Math.min(A.col, B.col) + 1; k < Math.max(A.col, B.col); k++) if (L.cols[k]) between = true;
    let pts;
    if (B.col === A.col) {
      const x = Rx(B.col, e.to);
      pts = [[A.r, A.y], [x, A.y], [x, B.y], [B.r, B.y]];
    } else if (B.col > A.col && !between) {
      const x = Lx(B.col, e.to);
      pts = [[A.r, A.y], [x, A.y], [x, B.y], [B.l, B.y]];
    } else if (B.col < A.col && !between) {
      const x = Rx(B.col, e.to);
      pts = [[A.l, A.y], [x, A.y], [x, B.y], [B.r, B.y]];
    } else {
      const y = corridor(A.col, B.col, (A.y + B.y) / 2);
      if (B.col > A.col) {
        const x1 = Rx(A.col, "from:" + e.from), x2 = Lx(B.col, e.to);
        pts = [[A.r, A.y], [x1, A.y], [x1, y], [x2, y], [x2, B.y], [B.l, B.y]];
      } else {
        const x1 = Lx(A.col, "from:" + e.from), x2 = Rx(B.col, e.to);
        pts = [[A.l, A.y], [x1, A.y], [x1, y], [x2, y], [x2, B.y], [B.r, B.y]];
      }
    }
    out.push({ e, pts: pts.filter((p, i) => i === 0 || Math.hypot(p[0] - pts[i - 1][0], p[1] - pts[i - 1][1]) > 0.01) });
  }
  return out;
}

// Straight runs joined by rounded bends.
function elbow(p, radius = 9) {
  let d = `M${p[0][0].toFixed(1)},${p[0][1].toFixed(1)}`;
  for (let i = 1; i < p.length - 1; i++) {
    const [x0, y0] = p[i - 1], [x1, y1] = p[i], [x2, y2] = p[i + 1];
    const d1 = Math.hypot(x1 - x0, y1 - y0), d2 = Math.hypot(x2 - x1, y2 - y1);
    const r = Math.min(radius, d1 / 2, d2 / 2);
    if (r < 0.5) { d += ` L${x1.toFixed(1)},${y1.toFixed(1)}`; continue; }
    const ax = x1 - ((x1 - x0) / d1) * r, ay = y1 - ((y1 - y0) / d1) * r;
    const bx = x1 + ((x2 - x1) / d2) * r, by = y1 + ((y2 - y1) / d2) * r;
    d += ` L${ax.toFixed(1)},${ay.toFixed(1)} Q${x1.toFixed(1)},${y1.toFixed(1)} ${bx.toFixed(1)},${by.toFixed(1)}`;
  }
  const z = p.at(-1);
  return d + ` L${z[0].toFixed(1)},${z[1].toFixed(1)}`;
}

// ---------------------------------------------------------------------------------------- the board
// Pan and zoom over one SVG: drag to move, scroll or pinch to zoom where you point.

class Board {
  constructor(svg) {
    this.svg = svg;
    this.world = sv("g", { class: "world" });
    svg.append(this.world);
    this.view = { x: 0, y: 0, k: 1 };
    this.anim = null;
    this.dragged = false;
    let drag = null;
    svg.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0) return;
      drag = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, vx: this.view.x, vy: this.view.y, moved: false };
      this.dragged = false;
    });
    svg.addEventListener("pointermove", (ev) => {
      if (!drag || ev.pointerId !== drag.id) return;
      const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
      if (!drag.moved) {
        if (Math.hypot(dx, dy) < 4) return;
        // Only a real drag takes the pointer, so a plain click still reaches the row under it.
        drag.moved = true;
        svg.setPointerCapture(ev.pointerId);
        svg.classList.add("dragging");
      }
      this.anim = null;
      this.set({ x: drag.vx + dx, y: drag.vy + dy, k: this.view.k });
    });
    const end = () => { if (drag) this.dragged = drag.moved; drag = null; svg.classList.remove("dragging"); };
    svg.addEventListener("pointerup", end);
    svg.addEventListener("pointercancel", end);
    svg.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      this.anim = null;
      if (!ev.ctrlKey && Math.abs(ev.deltaX) > Math.abs(ev.deltaY)) {
        this.set({ ...this.view, x: this.view.x - ev.deltaX });
        return;
      }
      const r = svg.getBoundingClientRect(), px = ev.clientX - r.left, py = ev.clientY - r.top;
      const k = Math.min(3, Math.max(0.15, this.view.k * Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0016))));
      this.set({ k, x: px - ((px - this.view.x) / this.view.k) * k, y: py - ((py - this.view.y) / this.view.k) * k });
    }, { passive: false });
  }

  set(v) {
    this.view = v;
    this.world.setAttribute("transform", `translate(${v.x.toFixed(2)},${v.y.toFixed(2)}) scale(${v.k.toFixed(4)})`);
    // The dotted ground moves with the map, so a drag feels like moving the sheet itself.
    const s = 24 * v.k;
    document.body.style.setProperty("--grid", `${s.toFixed(2)}px`);
    document.body.style.setProperty("--grid-x", `${(v.x % s).toFixed(2)}px`);
    document.body.style.setProperty("--grid-y", `${(v.y % s).toFixed(2)}px`);
  }

  // Fit a box (map pixels) inside what the page's own controls leave free: the name at the top left,
  // the legend at the bottom, the drawer on the right when it is open.
  // On a narrow screen a whole map would be too small to read, so it opens at a readable size from its
  // top left corner, and you drag to see the rest.
  fit(box, { top = 100, bottom = 56, left = 32, right = 32, max = 1.25, dur = 0.55 } = {}) {
    if (innerWidth < 640) { left = right = 12; }
    const aw = Math.max(80, innerWidth - left - right), ah = Math.max(80, innerHeight - top - bottom);
    const fits = Math.min(max, aw / box.w, ah / box.h);
    const k = Math.max(innerWidth < 640 ? 0.6 : 0.15, fits);
    const x = k > fits ? left - box.x * k : left + (aw - box.w * k) / 2 - box.x * k;
    const y = k > fits ? top - box.y * k : top + (ah - box.h * k) / 2 - box.y * k;
    this.glide({ k, x, y }, dur);
  }

  glide(target, dur) {
    if (still.matches || dur <= 0) { this.anim = null; this.set(target); return; }
    const from = { ...this.view }, start = performance.now(), anim = {};
    this.anim = anim;
    const step = (now) => {
      if (this.anim !== anim) return;
      const t = Math.min(1, (now - start) / (dur * 1000)), k = ease.inOut(t);
      this.set({ x: from.x + (target.x - from.x) * k, y: from.y + (target.y - from.y) * k, k: from.k + (target.k - from.k) * k });
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
}

// ---------------------------------------------------------------------------------------- one map

class MapView {
  constructor(board, model, name, { entrance = true } = {}) {
    this.board = board;
    this.model = model;
    this.name = name;
    this.L = layout(model);
    this.hovered = null;
    this.focused = null;
    this.beads = [];
    this.findBreaks();
    this.root = sv("g", { class: "map" + (entrance && !still.matches ? " entering" : "") });
    this.linesLayer = sv("g", { class: "lines" });
    this.panelLayer = sv("g", { class: "panels" });
    this.hotLayer = sv("g", { class: "hot" });
    this.root.append(this.panelLayer, this.linesLayer, this.hotLayer);
    board.world.append(this.root);
    this.buildPanels();
    this.buildLines();
    if (entrance) setTimeout(() => this.root.classList.remove("entering"), 2400);
    this.tick = this.tick.bind(this);
    requestAnimationFrame(this.tick);
    this.fit(entrance ? 0.6 : 0);
  }

  findBreaks() {
    this.breakEdges = new Set();
    this.breakRows = new Set();
    for (const b of this.model.boxes) {
      if (b.status === "context") continue;
      for (const c of b.callers || []) {
        if (c.fit === "breaks" && c.id && this.L.rows.has(c.id)) { this.breakEdges.add(`${c.id}>${b.id}`); this.breakRows.add(c.id); }
      }
    }
    // Anything still calling a method the pull request removes will break.
    for (const e of this.model.edges) {
      if (this.L.rows.get(e.to)?.box.status === "deleted" && this.L.rows.has(e.from)) {
        this.breakEdges.add(`${e.from}>${e.to}`);
        this.breakRows.add(e.from);
      }
    }
  }

  statusOf(s) { return this.breakRows.has(s.id) ? "breaks" : s.box.status; }

  // Panels settle in column by column; then the lines draw from caller to callee and each changed
  // method's dot pings once. The timing lives in the stylesheet, set off by the "entering" class.
  buildPanels() {
    const cols = [...new Set(this.L.panels.map((p) => p.comp.rank))].sort((a, b) => a - b);
    for (const p of this.L.panels) {
      const g = sv("g", { class: "panel" + (p.comp.test ? " test" : ""), transform: `translate(${p.x},${p.y})` });
      const inner = sv("g", { class: "settle" });
      inner.style.setProperty("--delay", `${cols.indexOf(p.comp.rank) * 90 + p.comp.order * 35}ms`);
      g.append(inner);
      inner.append(sv("rect", { class: "card", width: p.w, height: p.h, rx: 10 }));
      const parts = (p.comp.name || "").split("/").filter(Boolean);
      const name = parts.length ? parts.slice(-2).join("/") : "repository root";
      inner.append(sv("text", { class: "folder", x: PADX, y: 23, text: fitText(name, "600 12px system-ui", p.w - 2 * PADX) },
        sv("title", { text: p.comp.name || "repository root" })));
      g.addEventListener("click", (ev) => {
        if (ev.target.closest(".row") || this.board.dragged) return;
        app.unfocus();
        this.fitPanel(p);
      });
      p.g = g;
      for (const id of p.ids) {
        const s = this.L.rows.get(id);
        const box = s.box, changed = box.status !== "context";
        const row = sv("g", { class: `row ${this.statusOf(s)}${box.test ? " is-test" : ""}`, transform: `translate(0,${HEAD + s.i * ROW})` });
        row.append(sv("rect", { class: "band", x: 4, y: 1, width: p.w - 8, height: ROW - 2, rx: 6 }));
        row.append(sv("circle", { class: "dot", cx: DOT_X, cy: ROW / 2, r: changed ? 4.5 : 3.5 }));
        if (changed) {
          const ping = sv("circle", { class: "ping", cx: DOT_X, cy: ROW / 2, r: 4.5 });
          ping.style.setProperty("--delay", `${700 + s.i * 40 + cols.indexOf(p.comp.rank) * 90}ms`);
          row.append(ping);
        }
        const count = countText(box);
        let room = p.w - TEXT_X - PADX;
        if (count) {
          row.append(sv("text", { class: "count" + (count.bad ? " bad" : ""), x: p.w - PADX, y: ROW / 2, text: count.text }));
          room -= textWidth(count.text, FONT_SMALL) + 16;
        }
        const label = box.qual || box.name;
        row.append(sv("text", { class: "name", x: TEXT_X, y: ROW / 2, text: fitText(label, changed ? FONT_BOLD : FONT, room) },
          sv("title", { text: `${label}\n${box.path}:${box.line}` })));
        row.addEventListener("pointerenter", () => this.hover(s));
        row.addEventListener("pointerleave", () => { if (this.hovered === s) this.hover(null); });
        row.addEventListener("click", (ev) => { if (this.board.dragged) return; ev.stopPropagation(); app.focusRow(s); });
        s.g = row;
        s.edges = [];
        inner.append(row);
      }
      this.panelLayer.append(g);
    }
  }

  buildLines() {
    this.edges = [];
    routes(this.L, this.model.edges).forEach(({ e, pts }, i) => {
      const from = this.L.rows.get(e.from), to = this.L.rows.get(e.to);
      const broken = this.breakEdges.has(`${e.from}>${e.to}`);
      const likely = e.confidence !== "sure" || e.ref;
      const path = sv("path", { class: "line" + (likely ? " likely" : "") + (broken ? " broken" : ""), d: elbow(pts) });
      path.style.setProperty("--delay", `${520 + Math.min(i * 16, 700)}ms`);
      // Each arrowhead appears as its line finishes drawing.
      path.addEventListener("animationend", () => path.classList.add("drawn"), { once: true });
      const edge = { from, to, path, pts, broken };
      from.edges.push(edge);
      to.edges.push(edge);
      this.edges.push(edge);
      this.linesLayer.append(path);
    });
    for (const edge of this.edges) {
      edge.length = edge.path.getTotalLength();
      edge.path.style.setProperty("--len", edge.length.toFixed(1));
    }
  }

  bounds(rows) {
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    const add = (x, y) => { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); };
    if (rows) {
      for (const s of rows) { add(s.l - 24, s.y - ROW); add(s.r + 24, s.y + ROW); }
    } else {
      for (const p of this.L.panels) { add(p.x, p.y); add(p.x + p.w, p.y + p.h); }
      for (const e of this.edges) for (const [x, y] of e.pts) add(x, y);
    }
    if (x0 === Infinity) return { x: 0, y: 0, w: 400, h: 300 };
    return { x: x0 - 12, y: y0 - 12, w: x1 - x0 + 24, h: y1 - y0 + 24 };
  }

  fit(dur = 0.55) { this.board.fit(this.bounds(), { dur }); }

  fitPanel(p) { this.board.fit({ x: p.x - 40, y: p.y - 30, w: p.w + 80, h: p.h + 60 }, { max: 1.6 }); }

  around(s) {
    const set = new Set([s]);
    for (const e of s.edges) { set.add(e.from); set.add(e.to); }
    return set;
  }

  // The method under the pointer, or the one opened, with its callers and what it calls; everything
  // else steps back.
  attend() {
    const s = this.focused || this.hovered;
    const near = s ? this.around(s) : null;
    this.root.classList.toggle("focusing", Boolean(s));
    for (const row of this.L.rows.values()) {
      row.g.classList.toggle("near", Boolean(near?.has(row)));
      row.g.classList.toggle("hovered", row === this.hovered);
      row.g.classList.toggle("open", row === this.focused);
    }
    for (const p of this.L.panels) p.g.classList.toggle("near", Boolean(near && p.ids.some((id) => near.has(this.L.rows.get(id)))));
    this.hotLayer.replaceChildren();
    this.beads = [];
    if (!s) return;
    for (const e of s.edges) {
      const hot = sv("path", { class: `${e.path.getAttribute("class")} hot ${e.to === s ? "in" : "out"}`, d: e.path.getAttribute("d") });
      this.hotLayer.append(hot);
      // Dots run along each line the way the call goes.
      const n = Math.max(1, Math.min(4, Math.round(e.length / 260)));
      for (let k = 0; k < n; k++) {
        const bead = sv("circle", { class: "bead" + (e.broken ? " broken" : ""), r: 3 });
        this.hotLayer.append(bead);
        this.beads.push({ bead, e, offset: k / n });
      }
    }
  }

  tick(now) {
    if (!this.root.isConnected) return;
    for (const b of this.beads) {
      const t = still.matches ? 0.5 : ((now / 1000) * (110 / Math.max(b.e.length, 80)) + b.offset) % 1;
      const p = b.e.path.getPointAtLength(t * b.e.length);
      b.bead.setAttribute("cx", p.x.toFixed(1));
      b.bead.setAttribute("cy", p.y.toFixed(1));
    }
    requestAnimationFrame(this.tick);
  }

  hover(s) {
    if (this.hovered === s) return;
    this.hovered = s;
    this.attend();
  }

  focus(s) {
    this.focused = s;
    this.attend();
    if (!s) return;
    const right = innerWidth > 900 ? Math.min(560, innerWidth - 24) + 40 : 32;
    this.board.fit(this.bounds(this.around(s)), { right, max: 1.4 });
  }

  dispose() { this.root.remove(); this.beads = []; }
}

// ---------------------------------------------------------------------------------------- the drawer

function coloured(text, spans) {
  if (!spans || !spans.length) return [text];
  const out = [];
  let at = 0;
  for (const [a, b, cls] of spans) {
    if (a < at || a >= text.length) continue;
    if (a > at) out.push(text.slice(at, a));
    out.push(el("span", { class: "hl-" + cls, text: text.slice(a, b) }));
    at = b;
  }
  if (at < text.length) out.push(text.slice(at));
  return out;
}

function blobLink(meta, path, line) {
  if (!meta.blob_base || !meta.head_sha) return null;
  return `${meta.blob_base}${meta.head_sha}/${path.split("/").map(encodeURIComponent).join("/")}#L${line}`;
}

function openDrawer(view, s, onPick) {
  const box = s.box, meta = view.model.meta;
  const drawer = $("drawer");
  const href = blobLink(meta, box.path, box.line);
  const where = `${box.path}:${box.line}`;
  const header = el("header", null, el("span", { class: `dot ${view.statusOf(s)}` }), el("h2", { text: box.qual || box.name }),
    el("button", { class: "close", type: "button", "aria-label": "Close", text: "×", onclick: () => app.unfocus() }),
    href ? el("a", { class: "where", href, target: "_blank", rel: "noopener noreferrer", text: where })
         : el("span", { class: "where", text: where }));
  const body = [header];
  if (box.note) body.push(el("p", { class: "note", text: box.note }));
  if (box.status !== "context") {
    body.push(el("div", { class: "sig" },
      box.sig_changed && box.old_sig ? el("span", { class: "old", text: box.old_sig }) : null,
      el("span", { class: "new", text: box.sig })));
    if (box.diff?.length) {
      body.push(el("div", { class: "diff", role: "region", "aria-label": "The change", tabindex: "0" },
        box.diff.map(([t, o, n, text, spans]) => el("div", { class: "drow " + t },
          el("span", { class: "ln", text: t === "d" ? o ?? "" : n ?? o ?? "" }),
          el("span", null, t === "h" ? text : coloured(text, spans))))));
    }
    const callers = box.callers || [];
    body.push(el("h3", null, "Callers", el("b", { text: String(box.caller_total || 0) })));
    if (callers.length) {
      body.push(el("ul", { class: "list" }, callers.map((c) => {
        const row = c.id ? view.L.rows.get(c.id) : null;
        return el("li", {
          class: (c.fit === "breaks" ? "breaks " : "") + (row ? "go" : ""),
          onclick: row ? () => onPick(row) : null,
          onmouseenter: row ? () => view.hover(row) : null,
        }, el("span", { class: "n", text: c.name }), el("span", { class: "p", text: `${c.path}:${c.line}` }),
           el("code", { text: c.code || "" }),
           c.fit === "breaks" ? el("span", { class: "why", text: c.fit_reason || "no longer fits" }) : null);
      })));
    }
  } else {
    const calls = (box.callees || []).filter((c) => c.touched || c.id);
    body.push(el("h3", null, "Calls", el("b", { text: String(calls.length) })));
    body.push(el("ul", { class: "list" }, calls.map((c) => {
      const row = c.id ? view.L.rows.get(c.id) : null;
      return el("li", { class: row ? "go" : "", onclick: row ? () => onPick(row) : null },
        el("span", { class: "n", text: c.name }), el("span", { class: "p", text: `line ${c.call_line}` }),
        el("code", { text: c.code || "" }));
    })));
  }
  drawer.replaceChildren(...body);
  drawer.scrollTop = 0;
  drawer.classList.add("open");
  document.body.classList.add("drawer-open");
}

function closeDrawer() {
  $("drawer").classList.remove("open");
  document.body.classList.remove("drawer-open");
}

// ---------------------------------------------------------------------------------------- the page

const app = {
  board: null,
  view: null,
  name: null,
  polling: null,

  async start() {
    this.board = new Board($("board"));
    this.board.set({ x: 0, y: 0, k: 1 });
    this.bindInput();
    this.ambient();
    const hash = decodeURIComponent(location.hash.slice(1));
    await this.shelf();
    if (hash) this.open(hash, { fromHash: true });
  },

  setState(state) { document.body.dataset.state = state; },

  // -- the start

  async shelf() {
    let state;
    try { state = await api("/api/state"); } catch { return; }
    const pills = [];
    for (const job of state.running) {
      pills.push(this.pill("running", shortRef(job.slug, job.number), job.lines.at(-1) || "", () => this.watch(job)));
    }
    for (const pr of state.waiting) {
      pills.push(this.pill("waiting", shortRef(pr.slug, pr.number), pr.title,
        () => (pr.made ? this.open(pr.name) : this.make(`${pr.slug}#${pr.number}`))));
    }
    for (const m of state.maps.slice(0, 8)) pills.push(this.pill("made", shortRef(m.slug, m.number), m.title, () => this.open(m.name)));
    if (!state.maps.length && state.example) pills.push(this.pill("made", "example", "a small shop app", () => this.open("example")));
    $("shelf").replaceChildren(...pills);
  },

  pill(kind, ref, title, go) {
    return el("button", { class: "pill " + kind, type: "button", title: title || ref, onclick: go },
      el("i"), el("b", { text: ref }), title ? el("span", { text: title }) : null);
  },

  // Rings on the empty sheet: the page's one ambient motion, and the waiting signal while prmap works.
  ring(x, y, { size = 220, dur = 1800, strong = false } = {}) {
    if (still.matches) return;
    const r = el("span", { class: "ring" + (strong ? " strong" : "") });
    r.style.left = `${x}px`;
    r.style.top = `${y}px`;
    r.style.setProperty("--size", `${size}px`);
    r.style.setProperty("--dur", `${dur}ms`);
    $("rings").append(r);
    setTimeout(() => r.remove(), dur + 50);
  },

  ambient() {
    const drop = () => {
      if (document.body.dataset.state === "idle" && !document.hidden) {
        this.ring(innerWidth * (0.15 + Math.random() * 0.7), innerHeight * (0.15 + Math.random() * 0.7), { size: 280, dur: 3400 });
      }
      setTimeout(drop, 1800 + Math.random() * 1800);
    };
    drop();
  },

  bindInput() {
    const input = $("pr");
    $("ask").addEventListener("submit", (ev) => { ev.preventDefault(); this.make(input.value); });
    input.addEventListener("paste", (ev) => {
      const text = ev.clipboardData?.getData("text") || "";
      if (looksLikePr(text)) { ev.preventDefault(); input.value = text.trim(); this.make(text); }
    });
    input.addEventListener("focus", () => input.select());
    // A pull request link pasted anywhere on the page starts its map.
    document.addEventListener("paste", (ev) => {
      if (ev.target instanceof HTMLInputElement) return;
      const text = ev.clipboardData?.getData("text") || "";
      if (looksLikePr(text)) { ev.preventDefault(); input.value = text.trim(); this.make(text); }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.target instanceof HTMLInputElement) {
        if (ev.key === "Escape") ev.target.blur();
        return;
      }
      if (ev.key === "Escape") this.unfocus();
      else if (ev.key === "/") { ev.preventDefault(); input.focus(); }
      else if (ev.key === "0" || ev.key === "f") { this.unfocus(); this.view?.fit(); }
    });
    $("board").addEventListener("click", (ev) => {
      if (this.board.dragged || ev.target.closest(".panel")) return;
      this.unfocus();
    });
    $("board").addEventListener("dblclick", (ev) => { if (!ev.target.closest(".row")) { this.unfocus(); this.view?.fit(); } });
    $("fit").addEventListener("click", () => { this.unfocus(); this.view?.fit(); });
    $("logbar").addEventListener("submit", (ev) => { ev.preventDefault(); this.log(); });
    addEventListener("resize", () => { if (this.view && !this.view.focused) this.view.fit(0); });
  },

  focusRow(s) {
    this.view.focus(s);
    openDrawer(this.view, s, (next) => this.focusRow(next));
  },

  unfocus() {
    closeDrawer();
    if (this.view?.focused) this.view.focus(null);
  },

  // -- making a map

  async make(text) {
    if (!looksLikePr(text)) { this.complain("That is not a pull request link."); return; }
    let job;
    try { job = await api("/api/make", { pr: text }); } catch (err) { this.complain(err.message); return; }
    this.watch(job);
  },

  complain(message) {
    const ask = $("ask");
    ask.classList.remove("shake");
    void ask.offsetWidth;
    ask.classList.add("shake");
    this.say(message, true);
    setTimeout(() => { if ($("status").classList.contains("bad")) this.say(""); }, 4000);
  },

  say(text, bad = false) {
    const status = $("status");
    status.textContent = text;
    status.classList.toggle("bad", bad);
  },

  watch(job) {
    this.clearView();
    this.name = job.name;
    $("pr").value = shortRef(job.slug, job.number);
    $("pr").blur();
    $("title").textContent = "";
    this.setState("making");
    this.say(job.lines.at(-1) || "starting");
    history.replaceState(null, "", "#" + job.name);
    const cx = innerWidth / 2, cy = innerHeight / 2;
    this.ring(cx, cy, { size: 160, dur: 1400, strong: true });
    clearInterval(this.polling);
    let seen = job.lines.length;
    this.polling = setInterval(async () => {
      let now;
      try { now = await api(`/api/job/${encodeURIComponent(job.name)}`); } catch { return; }
      if (this.name !== job.name) { clearInterval(this.polling); return; }
      if (now.lines.length !== seen) {
        seen = now.lines.length;
        this.say(now.lines.at(-1));
        this.ring(cx, cy, { size: 200, dur: 1600, strong: true });
      }
      if (now.done) {
        clearInterval(this.polling);
        if (now.error) { this.setState("idle"); this.complain(now.error); this.shelf(); }
        else this.open(job.name);
      }
    }, 450);
  },

  // -- showing a map

  async open(name, { fromHash = false } = {}) {
    let model;
    try { model = await api(`/api/model/${encodeURIComponent(name)}`); }
    catch (err) {
      if (fromHash && err.status === 404) {
        try { const job = await api(`/api/job/${encodeURIComponent(name)}`); if (!job.done) return this.watch(job); } catch { /* not running */ }
      }
      this.setState("idle");
      this.complain(err.status === 404 ? "That map has no data for this page; open it as a file." : err.message);
      return;
    }
    clearInterval(this.polling);
    this.clearView();
    this.name = name;
    const meta = model.meta;
    $("pr").value = shortRef(meta.slug, meta.pr);
    $("title").textContent = meta.title || "";
    $("flat").href = `/map/${encodeURIComponent(name)}`;
    history.replaceState(null, "", "#" + name);
    this.setState("map");
    this.say("");
    this.legend(model);
    this.view = new MapView(this.board, model, name, { entrance: true });
    this.logbar(name);
  },

  clearView() {
    closeDrawer();
    if (this.view) { this.view.dispose(); this.view = null; }
  },

  legend(model) {
    const s = model.summary;
    const breaks = model.boxes.reduce((n, b) => n + (b.callers || []).filter((c) => c.fit === "breaks").length, 0);
    const item = (kind, n, word) => el("span", null, el("i", { class: kind }), el("b", { text: String(n) }), word);
    const items = [];
    if (s.added) items.push(item("added", s.added, "new"));
    if (s.modified) items.push(item("modified", s.modified, "changed"));
    if (s.deleted) items.push(item("deleted", s.deleted, "removed"));
    items.push(item("context", s.outside_callers, "callers"));
    if (breaks) items.push(item("breaks", breaks, "breaking"));
    if (model.stopped_early) items.push(el("span", { text: "stopped early: some callers missing" }));
    $("legend").replaceChildren(...items);
  },

  async logbar(name) {
    const bar = $("logbar");
    bar.hidden = true;
    bar.classList.remove("done");
    if (name === "example") return;
    let r;
    try { r = await api(`/api/log/${encodeURIComponent(name)}`); } catch { return; }
    if (!r.enabled || this.name !== name) return;
    bar.hidden = false;
    bar.querySelector(".said")?.remove();
    if (r.row) this.logged(r.row);
    else {
      bar.reset();
      bar.querySelectorAll("label, input, button").forEach((n) => { n.hidden = false; });
    }
  },

  logged(row) {
    const bar = $("logbar");
    bar.querySelectorAll("label, input, button").forEach((n) => { n.hidden = true; });
    bar.querySelector(".said")?.remove();
    const words = [row[2] === "yes" ? "Helped" : "Did not help", row[3] === "yes" ? "got something wrong" : null].filter(Boolean);
    bar.append(el("span", { class: "said", text: `Logged: ${words.join(", ")}` }));
    bar.classList.add("done");
  },

  async log() {
    const data = new FormData($("logbar"));
    try {
      const r = await api("/api/log", { name: this.name, helped: data.has("helped"), wrong: data.has("wrong"), note: data.get("note") || "" });
      if (r.row) this.logged(r.row);
    } catch (err) { this.complain(err.message); }
  },
};

globalThis.__prmap = app; // for the browser tests
app.start();
