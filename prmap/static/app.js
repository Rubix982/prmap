// prmap's page. Paste a pull request and its map builds in place, seen from straight above: each folder
// is a plate on a table, each method a row on it with a stone at its start. Lines run the way the 2D map
// runs them: out of a caller's row, down a trunk beside the target's column, and into the target with
// an arrow, straight, with rounded bends. Changed methods drop in and the ripple each sends out wakes the
// methods that call it. Everything shown comes from the analysis prmap writes as JSON; text from the
// pull request is drawn as text and never parsed as HTML.

import {
  BufferAttribute, BufferGeometry, CanvasTexture, Color, CurvePath, DirectionalLight, Fog, Group,
  HemisphereLight, InstancedMesh, LatheGeometry, LineCurve3, MOUSE, Mesh, MeshBasicMaterial,
  MeshStandardMaterial, Object3D, PCFShadowMap, PerspectiveCamera, PlaneGeometry, QuadraticBezierCurve3,
  Raycaster, SRGBColorSpace, Scene, ShaderMaterial, ShadowMaterial, SphereGeometry, TOUCH, TubeGeometry,
  Vector2, Vector3, Vector4, WebGLRenderer, OrbitControls, RoundedBoxGeometry,
} from "./three.js";

const $ = (id) => document.getElementById(id);
const still = matchMedia("(prefers-reduced-motion: reduce)");
const darkMode = matchMedia("(prefers-color-scheme: dark)");

function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "text") node.textContent = v;
    else if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid);
  return node;
}

const ease = {
  out: (t) => 1 - (1 - t) ** 3,
  in: (t) => t * t * t,
  inOut: (t) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2),
  back: (t) => 1 + 2.2 * (t - 1) ** 3 + 1.2 * (t - 1) ** 2,
  linear: (t) => t,
};

function colors() {
  const css = getComputedStyle(document.documentElement);
  const c = (name) => new Color(css.getPropertyValue(name).trim() || "#888888");
  return {
    table: c("--table"), plate: c("--plate"), plateTest: c("--plate-test"), stone: c("--stone"),
    stoneTest: c("--stone-test"), thread: c("--thread"), ripple: c("--ripple"), mod: c("--mod"),
    add: c("--add"), del: c("--del"), focus: c("--focus"), ink: c("--ink"), ink2: c("--ink2"), ink3: c("--ink3"),
  };
}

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

// ---------------------------------------------------------------------------------------- sizes
// World units. Seen from above, x runs right and z runs down the screen.

const PLATE_H = 0.3;      // plate thickness
const ROW = 0.92;         // one method per row
const HEAD = 0.95;        // room for the folder's name at the top of a plate
const PAD = 0.32;         // inside a plate, left and right
const STONE_X = PAD + 0.3;
const TEXT_X = STONE_X + 0.42;
const TEXT_H = 0.3;       // height of a method name
const GAP_X = 3.6;        // between columns: room for the trunks
const GAP_Z = 0.85;       // between plates in a column
const LINE_Y = PLATE_H + 0.02;
const ARROW = 0.24;
const RIPPLES = 24;
const MONO = '500 64px "SF Mono", SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace';
const MONO_BOLD = MONO.replace("500", "700");
const SANS_BOLD = '650 64px -apple-system, "Segoe UI", system-ui, sans-serif';

// ---------------------------------------------------------------------------------------- the world

const RIPPLE_VERTEX = `
varying vec2 vP;
void main() {
  vec4 w = modelMatrix * vec4(position, 1.0);
  vP = w.xz;
  gl_Position = projectionMatrix * viewMatrix * w;
}`;
// Ripples are drawn in the table itself: thin rings of constant width, passing under the plates.
const RIPPLE_FRAGMENT = `
uniform float uTime;
uniform vec3 uColor;
uniform vec4 uR[${RIPPLES}];
uniform vec2 uS[${RIPPLES}];
varying vec2 vP;
void main() {
  float a = 0.0;
  for (int i = 0; i < ${RIPPLES}; i++) {
    vec4 r = uR[i];
    float age = uTime - r.z;
    if (age < 0.0 || r.w <= 0.0) continue;
    float rad = age * uS[i].x;
    float life = rad / uS[i].y;
    if (life > 1.0) continue;
    float dist = distance(vP, r.xy);
    float w = 0.05 + 0.012 * rad;
    a += r.w * (1.0 - smoothstep(0.0, w, abs(dist - rad))) * pow(1.0 - life, 1.5);
    a += r.w * 0.4 * (1.0 - smoothstep(0.0, w, abs(dist - rad * 0.7))) * pow(1.0 - life, 2.2);
  }
  gl_FragColor = vec4(uColor, clamp(a, 0.0, 0.9));
  #include <colorspace_fragment>
}`;

const TOP = 0.0001; // looking straight down; a hair off vertical keeps "up" on the screen pointing at -z

class World {
  constructor(stage) {
    this.renderer = new WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = PCFShadowMap;
    stage.append(this.renderer.domElement);

    this.scene = new Scene();
    this.camera = new PerspectiveCamera(28, 1, 0.1, 800);
    this.camera.position.set(0, 34, TOP);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    Object.assign(this.controls, {
      enableRotate: false, enableDamping: true, dampingFactor: 0.1, minDistance: 3, maxDistance: 300,
      screenSpacePanning: true, zoomToCursor: true,
    });
    this.controls.mouseButtons = { LEFT: MOUSE.PAN, MIDDLE: MOUSE.DOLLY, RIGHT: MOUSE.PAN };
    this.controls.touches = { ONE: TOUCH.PAN, TWO: TOUCH.DOLLY_PAN };
    this.controls.addEventListener("start", () => { this.cameraTween = null; });

    this.hemi = new HemisphereLight(0xffffff, 0xffffff, 1.5);
    this.sun = new DirectionalLight(0xffffff, 1.7);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(2048, 2048);
    this.sun.shadow.radius = 4;
    this.sun.shadow.bias = -0.0005;
    this.scene.add(this.hemi, this.sun, this.sun.target);
    this.placeSun(0, 0, 20);

    this.floor = new Mesh(new PlaneGeometry(1200, 1200), new ShadowMaterial({ opacity: 0.14 }));
    this.floor.rotation.x = -Math.PI / 2;
    this.floor.receiveShadow = true;
    this.scene.add(this.floor);

    this.ripples = Array.from({ length: RIPPLES }, () => new Vector4(0, 0, -1e6, 0));
    this.rippleShape = Array.from({ length: RIPPLES }, () => new Vector2(1, 1));
    this.water = new Mesh(new PlaneGeometry(1200, 1200), new ShaderMaterial({
      transparent: true, depthWrite: false,
      uniforms: { uTime: { value: 0 }, uColor: { value: new Color() }, uR: { value: this.ripples }, uS: { value: this.rippleShape } },
      vertexShader: RIPPLE_VERTEX, fragmentShader: RIPPLE_FRAGMENT,
    }));
    this.water.rotation.x = -Math.PI / 2;
    this.water.position.y = 0.004;
    this.scene.add(this.water);
    this.rippleNext = 0;

    this.tweens = new Set();
    this.frameHooks = new Set();
    this.now = performance.now();
    this.applyColors();
    this.resize();
    addEventListener("resize", () => this.resize());
    this.renderer.setAnimationLoop((t) => this.frame(t));
  }

  // The light comes from the upper left, so every plate and stone casts a short shadow down and right.
  placeSun(x, z, size) {
    this.sun.position.set(x - 7, 30, z - 9);
    this.sun.target.position.set(x, 0, z);
    Object.assign(this.sun.shadow.camera, { left: -size, right: size, top: size, bottom: -size, near: 1, far: 100 });
    this.sun.shadow.camera.updateProjectionMatrix();
  }

  applyColors() {
    this.c = colors();
    this.scene.background = this.c.table;
    this.scene.fog = new Fog(this.c.table, 120, 400);
    this.hemi.groundColor = this.c.table;
    const dark = darkMode.matches;
    this.hemi.intensity = dark ? 0.9 : 1.5;
    this.sun.intensity = dark ? 1.0 : 1.7;
    this.floor.material.opacity = dark ? 0.35 : 0.13;
    this.water.material.uniforms.uColor.value.copy(this.c.ripple);
  }

  resize() {
    const w = innerWidth, h = innerHeight;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h);
  }

  tween({ delay = 0, dur, ease: fn = ease.out, step, done }) {
    const t = { start: this.now + delay * 1000, dur: Math.max(1, dur * 1000), fn, step, done };
    this.tweens.add(t);
    return t;
  }

  ripple(x, z, { reach = 14, speed = 7, strength = 0.5 } = {}) {
    const i = this.rippleNext++ % RIPPLES;
    this.ripples[i].set(x, z, this.now / 1000, strength);
    this.rippleShape[i].set(speed, reach);
  }

  flyTo(target, position, dur = 1.1) {
    if (still.matches) dur = 0.01;
    const fromT = this.controls.target.clone(), fromP = this.camera.position.clone();
    const tw = this.tween({
      dur, ease: ease.inOut,
      step: (k) => {
        if (this.cameraTween !== tw) return;
        this.controls.target.lerpVectors(fromT, target, k);
        this.camera.position.lerpVectors(fromP, position, k);
      },
    });
    this.cameraTween = tw;
  }

  frame(time) {
    const dt = Math.min(0.05, (time - this.now) / 1000);
    this.now = time;
    for (const t of this.tweens) {
      if (time < t.start) continue;
      const k = Math.min(1, (time - t.start) / t.dur);
      t.step(t.fn(k));
      if (k >= 1) { this.tweens.delete(t); t.done?.(); }
    }
    this.water.material.uniforms.uTime.value = time / 1000;
    for (const hook of this.frameHooks) hook(time / 1000, dt);
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }
}

// From straight above: the camera that shows every point inside the part of the screen the page's
// own controls leave free (insets in pixels: the name in the top corner, the legend at the bottom,
// the drawer on the right when it is open).
function fitView(cam, points, { top = 104, bottom = 52, left = 24, right = 24, margin = 0.97 } = {}) {
  let x0 = Infinity, x1 = -Infinity, z0 = Infinity, z1 = -Infinity;
  for (const p of points) { x0 = Math.min(x0, p.x); x1 = Math.max(x1, p.x); z0 = Math.min(z0, p.z); z1 = Math.max(z1, p.z); }
  const W = innerWidth, H = innerHeight;
  const fw = Math.max(0.3, (W - left - right) / W), fh = Math.max(0.3, (H - top - bottom) / H);
  const tan = Math.tan((cam.fov * Math.PI) / 360);
  const height = Math.max((x1 - x0) / (2 * tan * cam.aspect * fw * margin), (z1 - z0) / (2 * tan * fh * margin), 5);
  const halfW = tan * height * cam.aspect, halfH = tan * height;
  const cx = (x0 + x1) / 2 - ((left - right) / W) * halfW;
  const cz = (z0 + z1) / 2 - ((top - bottom) / H) * halfH;
  return { target: new Vector3(cx, 0, cz), position: new Vector3(cx, height + PLATE_H, cz + TOP) };
}

function drawerWidth() {
  return innerWidth > 900 ? Math.min(560, innerWidth - 24) + 36 : 24;
}

// ---------------------------------------------------------------------------------------- shapes

const pebbles = new Map();
function pebble(r, h) {
  const key = `${r}:${h}`;
  if (!pebbles.has(key)) {
    const rim = h / 2, pts = [new Vector2(0, 0)];
    for (let i = 0; i <= 12; i++) {
      const a = -Math.PI / 2 + (i / 12) * Math.PI;
      pts.push(new Vector2(r - rim + Math.cos(a) * rim, rim + Math.sin(a) * rim));
    }
    pts.push(new Vector2(r * 0.55, h * 1.06), new Vector2(0, h * 1.09));
    pebbles.set(key, new LatheGeometry(pts, 48));
  }
  return pebbles.get(key);
}

// Text drawn into the table: white on a canvas, tinted by its material, so it dims and recolours like
// everything else and scales with the zoom.
const measurer = document.createElement("canvas").getContext("2d");
function textWidth(text, font, height) {
  measurer.font = font;
  return (measurer.measureText(text).width / 64) * height;
}
function fitText(text, font, height, max) {
  if (textWidth(text, font, height) <= max) return text;
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2);
    if (textWidth(text.slice(0, mid) + "…", font, height) <= max) lo = mid; else hi = mid - 1;
  }
  return text.slice(0, lo) + "…";
}
function textMesh(text, font, height, color) {
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  ctx.font = font;
  const w = Math.ceil(ctx.measureText(text).width) + 8, h = 84;
  canvas.width = w;
  canvas.height = h;
  ctx.font = font;
  ctx.fillStyle = "#fff";
  ctx.textBaseline = "middle";
  ctx.fillText(text, 4, h / 2);
  const map = new CanvasTexture(canvas);
  map.colorSpace = SRGBColorSpace;
  map.anisotropy = 4;
  const worldH = (height * h) / 64;
  const mesh = new Mesh(new PlaneGeometry((w / h) * worldH, worldH),
    new MeshBasicMaterial({ map, color, transparent: true, depthWrite: false }));
  mesh.rotation.x = -Math.PI / 2;
  mesh.userData.width = (w / h) * worldH;
  mesh.renderOrder = 3;
  return mesh;
}

function arrowGeometry() {
  const g = new BufferGeometry();
  g.setAttribute("position", new BufferAttribute(new Float32Array([0, 0, 0, -ARROW, 0, -0.1, -ARROW, 0, 0.1]), 3));
  g.setIndex([0, 1, 2]);
  return g;
}

function sizeOf(box) {
  if (box.status === "context") return box.test ? { r: 0.22, h: 0.16 } : { r: 0.25, h: 0.18 };
  return { r: 0.31, h: 0.26 };
}

// ---------------------------------------------------------------------------------------- layout
// Columns by the analysis's rank (callers to the left of what they call), plates stacked in each
// column, one row per method in the order of the files, as the 2D map lays them out.

function layout(model) {
  const boxes = new Map(model.boxes.map((b) => [b.id, b]));
  const plates = model.components.map((comp) => {
    const ids = comp.files.flatMap((f) => f.boxes).filter((id) => boxes.has(id));
    let need = 0;
    for (const id of ids) {
      const b = boxes.get(id);
      need = Math.max(need, textWidth(b.qual || b.name, b.status === "context" ? MONO : MONO_BOLD, TEXT_H) + 1.4);
    }
    return { comp, ids, need, d: HEAD + ids.length * ROW + 0.25, x: 0, z: 0, w: 0 };
  });
  const ranks = [...new Set(plates.map((p) => p.comp.rank))].sort((a, b) => a - b);
  const cols = [];
  let x = 0;
  for (const rank of ranks) {
    const column = plates.filter((p) => p.comp.rank === rank).sort((a, b) => a.comp.order - b.comp.order);
    const width = Math.min(11, Math.max(4.6, TEXT_X + Math.max(...column.map((p) => p.need)) + PAD));
    let z = 0;
    for (const p of column) { p.w = width; p.x = x + width / 2; p.z = z + p.d / 2; z += p.d + GAP_Z; }
    cols[rank] = { l: x, r: x + width, plates: column };
    x += width + GAP_X;
  }
  // Centre the map on the origin.
  const all = plates.length ? plates : [];
  const minZ = Math.min(...all.map((p) => p.z - p.d / 2), 0), maxZ = Math.max(...all.map((p) => p.z + p.d / 2), 1);
  const dx = -(x - GAP_X) / 2, dz = -(minZ + maxZ) / 2;
  for (const p of plates) { p.x += dx; p.z += dz; }
  for (const c of cols) if (c) { c.l += dx; c.r += dx; }
  const rows = new Map();
  for (const p of plates) {
    const left = p.x - p.w / 2, top = p.z - p.d / 2;
    p.ids.forEach((id, i) => {
      const box = boxes.get(id);
      const size = sizeOf(box);
      const sx = left + STONE_X;
      rows.set(id, {
        box, plate: p, ...size, i, col: p.comp.rank,
        x: sx, z: top + HEAD + (i + 0.5) * ROW,
        start: sx - size.r - 0.03, end: left + p.w, textX: left + TEXT_X,
      });
    });
  }
  return { plates, cols, rows, width: Math.max(x - GAP_X, 4), depth: maxZ - minZ };
}

// The 2D map's routing: every target gets its own trunk beside its column, and lines that skip a
// column travel along a free band between the plates of the columns in between.
function routes(L, edges) {
  const lanes = new Map();
  const lane = (side, col, key) => {
    const k = side + col;
    if (!lanes.has(k)) lanes.set(k, new Map());
    const m = lanes.get(k);
    if (!m.has(key)) m.set(key, m.size);
    return m.get(key);
  };
  const step = 0.16, maxLanes = Math.max(1, Math.floor((GAP_X / 2 - 0.4) / step));
  const Lx = (col, key) => L.cols[col].l - 0.4 - (lane("L", col, key) % maxLanes) * step;
  const Rx = (col, key) => L.cols[col].r + 0.4 + (lane("R", col, key) % maxLanes) * step;
  const used = new Map();
  const corridor = (c1, c2, want) => {
    let free = [[-Infinity, Infinity]];
    for (let k = Math.min(c1, c2) + 1; k < Math.max(c1, c2); k++) {
      if (!L.cols[k]) continue;
      const gaps = [];
      let z = -Infinity;
      for (const p of L.cols[k].plates) {
        const t = p.z - p.d / 2, b = p.z + p.d / 2;
        if (t - 0.2 > z) gaps.push([z, t - 0.2]);
        z = Math.max(z, b + 0.2);
      }
      gaps.push([z, Infinity]);
      const next = [];
      for (const [a, b] of free) for (const [c, d] of gaps) {
        const lo = Math.max(a, c), hi = Math.min(b, d);
        if (hi - lo >= 0.3) next.push([lo, hi]);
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
    if (best[1] === Infinity) return best[0] + 0.3 + n * 0.16;
    if (best[0] === -Infinity) return best[1] - 0.3 - n * 0.16;
    const room = Math.max(1, Math.floor((best[1] - best[0] - 0.2) / 0.16));
    return (best[0] + best[1]) / 2 + ((n % room) - (room - 1) / 2) * 0.16;
  };
  const out = [];
  const list = edges.filter((e) => L.rows.has(e.from) && L.rows.has(e.to) && e.from !== e.to);
  list.sort((a, b) => L.rows.get(a.to).z - L.rows.get(b.to).z);
  for (const e of list) {
    const A = L.rows.get(e.from), B = L.rows.get(e.to);
    const between = [];
    for (let k = Math.min(A.col, B.col) + 1; k < Math.max(A.col, B.col); k++) if (L.cols[k]) between.push(k);
    let pts;
    if (B.col === A.col) {
      const x = Rx(B.col, e.to);
      pts = [[A.end, A.z], [x, A.z], [x, B.z], [B.end, B.z]];
    } else if (B.col > A.col && !between.length) {
      const x = Lx(B.col, e.to);
      pts = [[A.end, A.z], [x, A.z], [x, B.z], [B.start, B.z]];
    } else if (B.col < A.col && !between.length) {
      const x = Rx(B.col, e.to);
      pts = [[A.start, A.z], [x, A.z], [x, B.z], [B.end, B.z]];
    } else {
      const z = corridor(A.col, B.col, (A.z + B.z) / 2);
      if (B.col > A.col) {
        const x1 = Rx(A.col, "from:" + e.from), x2 = Lx(B.col, e.to);
        pts = [[A.end, A.z], [x1, A.z], [x1, z], [x2, z], [x2, B.z], [B.start, B.z]];
      } else {
        const x1 = Lx(A.col, "from:" + e.from), x2 = Rx(B.col, e.to);
        pts = [[A.start, A.z], [x1, A.z], [x1, z], [x2, z], [x2, B.z], [B.end, B.z]];
      }
    }
    out.push({ e, pts: pts.filter((p, i) => i === 0 || Math.hypot(p[0] - pts[i - 1][0], p[1] - pts[i - 1][1]) > 1e-6) });
  }
  return out;
}

// Straight runs joined by rounded bends, ending short of the arrow's tip.
function elbowPath(pts, radius = 0.24) {
  const v = (p) => new Vector3(p[0], LINE_Y, p[1]);
  const path = new CurvePath();
  const end = pts.at(-1), prev = pts.at(-2);
  const len = Math.hypot(end[0] - prev[0], end[1] - prev[1]);
  const cut = Math.min(ARROW * 0.8, len * 0.6);
  const last = [end[0] - ((end[0] - prev[0]) / len) * cut, end[1] - ((end[1] - prev[1]) / len) * cut];
  const p = [...pts.slice(0, -1), last];
  let from = v(p[0]);
  for (let i = 1; i < p.length - 1; i++) {
    const [x0, z0] = p[i - 1], [x1, z1] = p[i], [x2, z2] = p[i + 1];
    const d1 = Math.hypot(x1 - x0, z1 - z0), d2 = Math.hypot(x2 - x1, z2 - z1);
    const r = Math.min(radius, d1 / 2, d2 / 2);
    const a = v([x1 - ((x1 - x0) / d1) * r, z1 - ((z1 - z0) / d1) * r]);
    const b = v([x1 + ((x2 - x1) / d2) * r, z1 + ((z2 - z1) / d2) * r]);
    if (from.distanceTo(a) > 1e-4) path.add(new LineCurve3(from, a));
    path.add(new QuadraticBezierCurve3(a, v([x1, z1]), b));
    from = b;
  }
  path.add(new LineCurve3(from, v(p.at(-1))));
  return { path, tip: v(end), angle: Math.atan2(-(end[1] - prev[1]), end[0] - prev[0]) };
}

// ---------------------------------------------------------------------------------------- one map

class MapView {
  constructor(world, model, name, { entrance = true } = {}) {
    this.world = world;
    this.model = model;
    this.name = name;
    this.c = world.c;
    this.group = new Group();
    world.scene.add(this.group);
    this.L = layout(model);
    this.edges = [];
    this.grains = null;
    this.grainList = [];
    this.hovered = null;
    this.focused = null;
    this.findBreaks();
    this.buildPlates();
    this.buildRows();
    this.buildEdges();
    this.buildGrains();
    const f = this.framing(), height = f.position.y;
    Object.assign(world.scene.fog, { near: height * 2, far: height * 5 + 100 });
    world.placeSun(0, 0, Math.max(this.L.width, this.L.depth) / 2 + 8);
    this.hook = (t, dt) => this.tick(t, dt);
    world.frameHooks.add(this.hook);
    if (entrance && !still.matches) this.enter(); else this.settle();
  }

  findBreaks() {
    this.breakEdges = new Set();
    this.breakRows = new Set();
    this.hiddenBreaks = new Map();
    for (const b of this.model.boxes) {
      if (b.status === "context") continue;
      for (const c of b.callers || []) {
        if (c.fit !== "breaks") continue;
        if (c.id && this.L.rows.has(c.id)) { this.breakEdges.add(`${c.id}>${b.id}`); this.breakRows.add(c.id); }
        else this.hiddenBreaks.set(b.id, (this.hiddenBreaks.get(b.id) || 0) + 1);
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

  statusColor(box) {
    if (box.status === "added") return this.c.add;
    if (box.status === "deleted") return this.c.del;
    if (box.status === "modified") return this.c.mod;
    return box.test ? this.c.stoneTest : this.c.stone;
  }

  buildPlates() {
    this.plateMeshes = [];
    for (const p of this.L.plates) {
      const mat = new MeshStandardMaterial({ color: p.comp.test ? this.c.plateTest : this.c.plate, roughness: 0.92, transparent: true });
      const mesh = new Mesh(new RoundedBoxGeometry(p.w, PLATE_H, p.d, 4, 0.12), mat);
      mesh.position.set(p.x, PLATE_H / 2, p.z);
      mesh.castShadow = mesh.receiveShadow = true;
      mesh.userData.plate = p;
      this.group.add(mesh);
      p.mesh = mesh;
      const parts = (p.comp.name || "").split("/").filter(Boolean);
      const name = fitText(parts.length ? parts.slice(-2).join("/") : "repository root", SANS_BOLD, 0.3, p.w - 2 * PAD);
      p.title = textMesh(name, SANS_BOLD, 0.3, p.comp.test ? this.c.ink3 : this.c.ink2);
      p.title.position.set(p.x - p.w / 2 + PAD + p.title.userData.width / 2, PLATE_H + 0.006, p.z - p.d / 2 + HEAD / 2 + 0.05);
      this.group.add(p.title);
      this.plateMeshes.push(mesh);
    }
  }

  buildRows() {
    this.hitMeshes = [];
    for (const [id, s] of this.L.rows) {
      const box = s.box, changed = box.status !== "context";
      const color = this.breakRows.has(id) ? this.c.del : this.statusColor(box);
      const mat = new MeshStandardMaterial({
        color, roughness: changed ? 0.35 : 0.55, transparent: true,
        emissive: changed ? color : new Color(0), emissiveIntensity: changed ? 0.12 : 0,
      });
      if (box.status === "deleted") { mat.opacity = 0.4; mat.emissiveIntensity = 0.3; }
      s.mesh = new Mesh(pebble(s.r, s.h), mat);
      s.mesh.position.set(s.x, PLATE_H, s.z);
      s.mesh.castShadow = true;
      s.restY = PLATE_H;
      s.edges = [];
      this.group.add(s.mesh);

      // The row: a quiet band you can hover, the method's name, and for a changed method its callers.
      const row = new Mesh(new PlaneGeometry(s.plate.w - 0.16, ROW - 0.08),
        new MeshBasicMaterial({ color: this.c.focus, transparent: true, opacity: 0, depthWrite: false }));
      row.rotation.x = -Math.PI / 2;
      row.position.set(s.plate.x, PLATE_H + 0.003, s.z);
      row.userData.id = id;
      row.renderOrder = 1;
      s.row = row;
      this.group.add(row);
      this.hitMeshes.push(row);

      let room = s.end - s.textX - PAD;
      const parts = [];
      const total = box.caller_total || 0;
      const breaks = (box.callers || []).filter((c) => c.fit === "breaks").length;
      if (changed && (breaks || total)) {
        const count = breaks ? `${breaks} break` : String(total);
        const m = textMesh(count, MONO, 0.24, breaks ? this.c.del : this.c.ink3);
        m.position.set(s.end - PAD - m.userData.width / 2, PLATE_H + 0.006, s.z);
        parts.push(m);
        room -= m.userData.width + 0.3;
      }
      const font = changed ? MONO_BOLD : MONO;
      const label = fitText(box.qual || box.name, font, TEXT_H, room);
      const tint = changed ? this.c.ink : box.test ? this.c.ink3 : this.c.ink2;
      const text = textMesh(label, font, TEXT_H, tint);
      text.position.set(s.textX + text.userData.width / 2, PLATE_H + 0.006, s.z);
      parts.push(text);
      for (const m of parts) this.group.add(m);
      s.texts = parts;
    }
  }

  buildEdges() {
    const dotGeo = new SphereGeometry(0.032, 8, 6);
    const arrowGeo = arrowGeometry();
    const dots = [];
    for (const { e, pts } of routes(this.L, this.model.edges)) {
      const a = this.L.rows.get(e.from), b = this.L.rows.get(e.to);
      const { path, tip, angle } = elbowPath(pts);
      const length = path.getLength();
      const broken = this.breakEdges.has(`${e.from}>${e.to}`);
      const edge = { from: a, to: b, path, corners: pts, length, broken, sure: e.confidence === "sure" && !e.ref, drawn: 0, t: Math.random() };
      const color = broken ? this.c.del : this.c.thread;
      if (edge.sure) {
        const segments = Math.min(400, Math.max(30, Math.ceil(length * 12)));
        const geo = new TubeGeometry(path, segments, 0.022, 6, false);
        edge.indexCount = geo.index.count;
        geo.setDrawRange(0, 0);
        edge.mesh = new Mesh(geo, new MeshBasicMaterial({ color, transparent: true, opacity: broken ? 0.95 : 0.6, depthWrite: false }));
        edge.mesh.renderOrder = 2;
        this.group.add(edge.mesh);
      } else {
        const n = Math.max(4, Math.round(length / 0.17));
        edge.dots = [];
        for (let i = 1; i <= n; i++) { edge.dots.push(dots.length); dots.push({ edge, p: path.getPointAt(i / n) }); }
      }
      edge.arrow = new Mesh(arrowGeo, new MeshBasicMaterial({ color, transparent: true, opacity: 0, depthWrite: false }));
      edge.arrow.position.copy(tip);
      edge.arrow.rotation.y = angle;
      edge.arrow.renderOrder = 2;
      this.group.add(edge.arrow);
      a.edges.push(edge);
      b.edges.push(edge);
      this.edges.push(edge);
    }
    this.dotList = dots;
    if (dots.length) {
      this.dots = new InstancedMesh(dotGeo, new MeshBasicMaterial({ transparent: true, depthWrite: false }), dots.length);
      dots.forEach((d, i) => this.dots.setColorAt(i, d.edge.broken ? this.c.del : this.c.thread));
      this.dots.renderOrder = 2;
      this.group.add(this.dots);
    }
    const beadCount = this.edges.reduce((n, e) => n + (e.length > 9 ? 2 : 1), 0);
    if (beadCount) {
      this.beads = new InstancedMesh(new SphereGeometry(0.055, 12, 8), new MeshBasicMaterial(), beadCount);
      let i = 0;
      for (const e of this.edges) {
        e.beads = [];
        for (let k = 0; k < (e.length > 9 ? 2 : 1); k++, i++) {
          e.beads.push({ index: i, offset: k / 2 });
          this.beads.setColorAt(i, e.broken ? this.c.del : this.c.focus);
        }
      }
      this.beads.renderOrder = 4;
      this.group.add(this.beads);
    }
    this.dummy = new Object3D();
  }

  buildGrains() {
    // Callers too many to draw circle the method they call: weight you can see.
    const geo = new SphereGeometry(0.04, 8, 6);
    const list = [];
    for (const [id, s] of this.L.rows) {
      if (s.box.status === "context") continue;
      const drawn = new Set((s.box.callers || []).map((c) => c.id).filter((cid) => cid && this.L.rows.has(cid)));
      const n = Math.min(240, Math.max(0, (s.box.caller_total || 0) - drawn.size));
      const red = this.hiddenBreaks.get(id) || 0;
      for (let i = 0; i < n; i++) {
        list.push({
          stone: s, red: i < red, angle: (i / n) * Math.PI * 2 + Math.random() * 0.3, speed: 0.25 + Math.random() * 0.3,
          radius: s.r + 0.07 + Math.random() * 0.06, y: s.h + 0.02 + Math.random() * 0.06, grow: 1,
        });
      }
    }
    this.grainList = list;
    if (!list.length) return;
    this.grains = new InstancedMesh(geo, new MeshStandardMaterial({ roughness: 0.6 }), list.length);
    list.forEach((g, i) => this.grains.setColorAt(i, g.red ? this.c.del : this.c.thread));
    this.grains.castShadow = true;
    this.group.add(this.grains);
  }

  framing() {
    const pts = [];
    for (const p of this.L.plates) {
      pts.push(new Vector3(p.x - p.w / 2 - 0.4, 0, p.z - p.d / 2 - 0.3), new Vector3(p.x + p.w / 2 + 0.4, 0, p.z + p.d / 2 + 0.3));
    }
    // Lines that go round the plates stay in view too.
    for (const e of this.edges) for (const [x, z] of e.corners) pts.push(new Vector3(x, 0, z));
    if (!pts.length) pts.push(new Vector3(-4, 0, -4), new Vector3(4, 0, 4));
    return fitView(this.world.camera, pts);
  }

  fit(dur) { const f = this.framing(); this.world.flyTo(f.target, f.position, dur); }

  settle() {
    for (const e of this.edges) this.draw(e, 1);
    const f = this.framing();
    this.world.controls.target.copy(f.target);
    this.world.camera.position.copy(f.position);
  }

  draw(edge, k) {
    edge.drawn = k;
    if (edge.mesh) {
      const count = Math.floor((edge.indexCount / 36) * k) * 36;
      edge.mesh.geometry.setDrawRange(0, k >= 1 ? edge.indexCount : count);
    }
    edge.arrow.material.opacity = k >= 1 ? edge.mesh?.material.opacity ?? 0.8 : 0;
  }

  // The orchestrated moment: plates come up, rows settle, then each changed method drops in, heaviest
  // first, and its ripple wakes the methods that call it as it reaches them; each woken caller's line
  // runs along its route into what it calls.
  enter() {
    const w = this.world;
    const fade = (meshes, delay, dur = 0.5) => {
      for (const m of meshes) m.material.opacity = 0;
      w.tween({ delay, dur, step: (k) => { for (const m of meshes) m.material.opacity = k * (m.userData.opacity ?? 1); } });
    };
    const plates = [...this.L.plates].sort((a, b) => a.x - b.x || a.z - b.z);
    plates.forEach((p, i) => {
      p.mesh.scale.set(0.94, 1, 0.94);
      w.tween({ delay: 0.05 * i, dur: 0.6, ease: ease.back, step: (k) => p.mesh.scale.set(0.94 + 0.06 * k, 1, 0.94 + 0.06 * k) });
      fade([p.mesh, p.title], 0.05 * i, 0.45);
    });
    const rows = [...this.L.rows.values()];
    const context = rows.filter((s) => s.box.status === "context").sort((a, b) => a.x - b.x || a.z - b.z);
    context.forEach((s, j) => {
      const delay = 0.3 + 0.5 * (j / Math.max(1, context.length - 1));
      s.mesh.visible = false;
      w.tween({ delay, dur: 0.5, ease: ease.back, step: (k) => { s.mesh.visible = true; s.mesh.position.y = s.restY + 3 * (1 - k); } });
      for (const m of s.texts) m.userData.opacity = 1;
      fade(s.texts, delay + 0.2, 0.4);
    });
    const changed = rows.filter((s) => s.box.status !== "context")
      .sort((a, b) => (b.box.caller_total || 0) - (a.box.caller_total || 0));
    const speed = 8;
    const landed = new Map();
    changed.forEach((s, i) => {
      s.mesh.visible = false;
      const start = 0.9 + Math.min(0.28, 1.5 / changed.length) * i;
      landed.set(s, start + 0.45);
      for (const m of s.texts) m.userData.opacity = 1;
      fade(s.texts, start + 0.4, 0.35);
      w.tween({ delay: start, dur: 0.45, ease: ease.in,
                step: (k) => { s.mesh.visible = true; s.mesh.position.y = s.restY + 6 * (1 - k); },
                done: () => {
                  this.bob(s, 0.1);
                  w.ripple(s.x, s.z, { reach: 20, speed, strength: 0.55 });
                  for (const g of this.grainList) if (g.stone === s) g.grow = 0.001;
                } });
    });
    for (const g of this.grainList) g.grow = 0;
    for (const e of this.edges) {
      const fromLand = landed.get(e.from), toLand = landed.get(e.to);
      const dist = Math.hypot(e.from.x - e.to.x, e.from.z - e.to.z);
      let at = 1.6;
      if (toLand) at = Math.max(toLand + dist / speed, fromLand || 0);
      else if (fromLand) at = fromLand + dist / speed;
      w.tween({ delay: at, dur: Math.min(0.9, 0.25 + e.length / 30), ease: ease.out, step: (k) => this.draw(e, k),
                done: () => { if (e.to.box.status !== "context") this.bob(e.from, e.broken ? 0.16 : 0.07); } });
    }
    const f = this.framing();
    const from = f.position.clone();
    from.y = f.position.y * 1.3;
    w.controls.target.copy(f.target);
    w.camera.position.copy(from);
    w.flyTo(f.target, f.position, 2.4);
  }

  bob(s, amp) { s.bobAt = this.world.now / 1000; s.bobAmp = amp; }

  tick(t, dt) {
    for (const s of this.L.rows.values()) {
      if (s.bobAt == null) continue;
      const age = t - s.bobAt;
      if (age > 1.6) { s.mesh.position.y = s.restY; s.bobAt = null; continue; }
      s.mesh.position.y = s.restY + s.bobAmp * Math.exp(-4 * age) * Math.sin(age * 15);
    }
    const d = this.dummy;
    if (this.beads) {
      for (const e of this.edges) {
        const on = e.drawn >= 1 && this.edgeVisible(e);
        if (!still.matches) e.t = (e.t + (dt * 2.4) / e.length) % 1;
        for (const b of e.beads) {
          if (on) {
            d.position.copy(e.path.getPointAt(still.matches ? 0.5 : (e.t + b.offset) % 1));
            d.position.y += 0.03;
            d.scale.setScalar(1);
          } else d.scale.setScalar(0);
          d.updateMatrix();
          this.beads.setMatrixAt(b.index, d.matrix);
        }
      }
      this.beads.instanceMatrix.needsUpdate = true;
    }
    if (this.dots) {
      this.dotList.forEach((dot, i) => {
        const e = dot.edge;
        const shown = (i - e.dots[0]) / e.dots.length < e.drawn;
        d.position.copy(dot.p);
        d.scale.setScalar(shown ? 1 : 0);
        d.updateMatrix();
        this.dots.setMatrixAt(i, d.matrix);
      });
      this.dots.instanceMatrix.needsUpdate = true;
    }
    if (this.grains) {
      const centre = this.focused || this.hovered;
      this.grainList.forEach((g, i) => {
        if (g.grow > 0 && g.grow < 1) g.grow = Math.min(1, g.grow + dt * 1.2);
        if (!still.matches) g.angle += dt * g.speed;
        const spread = 1 + 4 * (1 - ease.out(g.grow));
        const s = g.stone;
        d.position.set(s.x + Math.cos(g.angle) * g.radius * spread, s.mesh.position.y + g.y, s.z + Math.sin(g.angle) * g.radius * spread);
        d.scale.setScalar(g.grow > 0 ? (!centre || centre === s ? 1 : 0.4) : 0);
        d.updateMatrix();
        this.grains.setMatrixAt(i, d.matrix);
      });
      this.grains.instanceMatrix.needsUpdate = true;
    }
  }

  // -- attention

  around(s) {
    const set = new Set([s]);
    for (const e of s.edges) { set.add(e.from); set.add(e.to); }
    return set;
  }

  edgeVisible(e) {
    const s = this.focused || this.hovered;
    return !s || e.from === s || e.to === s;
  }

  attend() {
    const s = this.focused || this.hovered;
    const near = s ? this.around(s) : null;
    for (const row of this.L.rows.values()) {
      const on = !near || near.has(row);
      row.mesh.material.opacity = (on ? 1 : 0.2) * (row.box.status === "deleted" ? 0.4 : 1);
      row.mesh.material.depthWrite = on;
      for (const m of row.texts) m.material.opacity = on ? 1 : 0.22;
      row.row.material.opacity = row === this.focused ? 0.16 : row === this.hovered ? 0.1 : 0;
    }
    for (const e of this.edges) {
      const on = this.edgeVisible(e);
      const col = e.broken ? this.c.del : s && on ? this.c.focus : this.c.thread;
      const opacity = on ? (s ? 0.95 : e.broken ? 0.95 : 0.6) : 0.07;
      if (e.mesh) { e.mesh.material.opacity = opacity; e.mesh.material.color.copy(col); }
      if (e.drawn >= 1) { e.arrow.material.opacity = e.mesh ? opacity : on ? 0.9 : 0.07; e.arrow.material.color.copy(col); }
      if (e.dots) {
        const faded = col.clone().lerp(this.c.table, on ? 0 : 0.85);
        for (const i of e.dots) this.dots.setColorAt(i, faded);
      }
    }
    if (this.dots?.instanceColor) this.dots.instanceColor.needsUpdate = true;
    for (const p of this.L.plates) p.title.material.opacity = s ? 0.35 : 1;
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
    // Frame the method with everything it is connected to, beside the drawer.
    const pts = [];
    for (const n of this.around(s)) {
      pts.push(new Vector3(n.plate.x - n.plate.w / 2 - 0.6, 0, n.z - 1.2), new Vector3(n.plate.x + n.plate.w / 2 + 0.6, 0, n.z + 1.2));
    }
    const f = fitView(this.world.camera, pts, { right: drawerWidth(), margin: 0.9 });
    this.world.flyTo(f.target, f.position, 0.9);
  }

  flyToPlate(p) {
    const pts = [new Vector3(p.x - p.w / 2 - 1.5, 0, p.z - p.d / 2 - 1), new Vector3(p.x + p.w / 2 + 1.5, 0, p.z + p.d / 2 + 1)];
    const f = fitView(this.world.camera, pts, { margin: 0.85 });
    this.world.flyTo(f.target, f.position, 0.9);
  }

  pick(raycaster) {
    const hit = raycaster.intersectObjects(this.hitMeshes, false)[0];
    return hit ? this.L.rows.get(hit.object.userData.id) : null;
  }

  pickPlate(raycaster) {
    const hit = raycaster.intersectObjects(this.plateMeshes, false)[0];
    return hit ? hit.object.userData.plate : null;
  }

  dispose() {
    this.world.frameHooks.delete(this.hook);
    this.world.scene.remove(this.group);
    const shared = new Set(pebbles.values());
    this.group.traverse((o) => {
      if (o.geometry && !shared.has(o.geometry)) o.geometry.dispose();
      if (o.material) { o.material.map?.dispose(); o.material.dispose(); }
    });
  }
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
  const dot = el("span", { class: "dot" });
  dot.style.background = `#${view.statusColor(box).getHexString()}`;
  const header = el("header", null, dot, el("h2", { text: box.qual || box.name }),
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
        box.diff.map(([t, o, n, text, spans]) => el("div", { class: "row " + t },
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
  world: null,
  view: null,
  name: null,
  waitingStone: null,
  polling: null,

  async start() {
    try {
      this.world = new World($("stage"));
    } catch {
      document.body.dataset.nogl = "1";
    }
    this.bindInput();
    this.bindPointer();
    this.ambient();
    darkMode.addEventListener("change", () => this.recolour());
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

  ambient() {
    if (!this.world) return;
    const drop = () => {
      if (document.body.dataset.state !== "map" && !still.matches && !document.hidden) {
        const a = Math.random() * Math.PI * 2, r = 3 + Math.random() * 12;
        this.world.ripple(Math.cos(a) * r, Math.sin(a) * r, { reach: 9, speed: 2.4, strength: 0.28 });
      }
      setTimeout(drop, 1400 + Math.random() * 1800);
    };
    drop();
    this.world.controls.target.set(0, 0, 0);
    this.world.camera.position.set(0, 34, TOP);
  },

  bindInput() {
    const input = $("pr");
    $("ask").addEventListener("submit", (ev) => {
      ev.preventDefault();
      this.make(input.value);
    });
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
      else if (ev.key === "0" || ev.key === "f") this.view?.fit(0.9);
    });
    $("fit").addEventListener("click", () => { this.unfocus(); this.view?.fit(0.9); });
    $("logbar").addEventListener("submit", (ev) => { ev.preventDefault(); this.log(); });
  },

  bindPointer() {
    if (!this.world) return;
    const canvas = this.world.renderer.domElement;
    const ray = new Raycaster(), pointer = new Vector2();
    let down = null, pending = null;
    const aim = (ev) => {
      pointer.set((ev.clientX / innerWidth) * 2 - 1, -(ev.clientY / innerHeight) * 2 + 1);
      ray.setFromCamera(pointer, this.world.camera);
    };
    canvas.addEventListener("pointermove", (ev) => {
      if (pending) return;
      pending = requestAnimationFrame(() => {
        pending = null;
        if (!this.view || down) return;
        aim(ev);
        const s = this.view.pick(ray);
        this.view.hover(s);
        $("stage").classList.toggle("hover", Boolean(s));
      });
    });
    canvas.addEventListener("pointerleave", () => this.view?.hover(null));
    canvas.addEventListener("pointerdown", (ev) => { down = { x: ev.clientX, y: ev.clientY }; });
    canvas.addEventListener("pointerup", (ev) => {
      const moved = down && Math.hypot(ev.clientX - down.x, ev.clientY - down.y) > 5;
      down = null;
      if (moved || !this.view) return;
      aim(ev);
      const s = this.view.pick(ray);
      if (s) { this.focusRow(s); return; }
      const plate = this.view.pickPlate(ray);
      this.unfocus();
      if (plate) this.view.flyToPlate(plate);
    });
    canvas.addEventListener("dblclick", () => { this.unfocus(); this.view?.fit(0.9); });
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
    this.hang();
    clearInterval(this.polling);
    let seen = job.lines.length;
    this.polling = setInterval(async () => {
      let now;
      try { now = await api(`/api/job/${encodeURIComponent(job.name)}`); } catch { return; }
      if (this.name !== job.name) { clearInterval(this.polling); return; }
      if (now.lines.length !== seen || now.done) {
        seen = now.lines.length;
        if (now.lines.length) this.say(now.lines.at(-1));
        this.pulse();
      }
      if (now.done) {
        clearInterval(this.polling);
        if (now.error) { this.dropStone(false); this.setState("idle"); this.complain(now.error); this.shelf(); }
        else this.open(job.name, { splash: true });
      }
    }, 450);
  },

  hang() {
    // While prmap reads the repository, a stone hangs over the table, waiting to drop.
    if (!this.world || this.waitingStone) return;
    const mat = new MeshStandardMaterial({ color: this.world.c.mod, roughness: 0.35, emissive: this.world.c.mod, emissiveIntensity: 0.12 });
    const stone = new Mesh(pebble(0.7, 0.42), mat);
    stone.castShadow = true;
    stone.position.set(0, 12, 0);
    this.world.scene.add(stone);
    this.waitingStone = stone;
    this.world.placeSun(0, 0, 12);
    const born = this.world.now / 1000;
    this.world.tween({ dur: 0.9, ease: ease.out, step: (k) => { stone.position.y = 12 - 8.5 * k; } });
    this.stoneHook = (t) => {
      if (t - born < 0.9) return;
      stone.rotation.y += 0.01;
      stone.position.y = 3.5 + Math.sin((t - born) * 1.6) * 0.3;
    };
    this.world.frameHooks.add(this.stoneHook);
    this.world.flyTo(new Vector3(0, 0, 0), new Vector3(0, 22, TOP), 1.2);
  },

  pulse() {
    if (!this.world || !this.waitingStone) return;
    this.world.ripple(0, 0, { reach: 7, speed: 3.5, strength: 0.45 });
  },

  dropStone(splash) {
    const stone = this.waitingStone;
    if (!stone) return Promise.resolve();
    this.waitingStone = null;
    this.world.frameHooks.delete(this.stoneHook);
    return new Promise((resolve) => {
      const from = stone.position.y;
      this.world.tween({
        dur: splash ? 0.35 : 0.5, ease: ease.in,
        step: (k) => { stone.position.y = from - (from - (splash ? 0 : -1)) * k; stone.material.opacity = 1 - k; stone.material.transparent = !splash; },
        done: () => {
          if (splash) this.world.ripple(0, 0, { reach: 30, speed: 12, strength: 0.7 });
          this.world.scene.remove(stone);
          stone.material.dispose();
          resolve();
        },
      });
    });
  },

  // -- showing a map

  async open(name, { splash = false, fromHash = false } = {}) {
    let model;
    try { model = await api(`/api/model/${encodeURIComponent(name)}`); }
    catch (err) {
      if (fromHash && err.status === 404) {
        try { const job = await api(`/api/job/${encodeURIComponent(name)}`); if (!job.done) return this.watch(job); } catch { /* not running */ }
      }
      this.dropStone(false);
      this.setState("idle");
      this.complain(err.status === 404 ? "That map has no 3D data; open it in 2D." : err.message);
      return;
    }
    clearInterval(this.polling);
    this.name = name;
    if (!this.world) { location.href = `/map/${encodeURIComponent(name)}`; return; }
    await this.dropStone(splash);
    this.clearView();
    const meta = model.meta;
    $("pr").value = shortRef(meta.slug, meta.pr);
    $("title").textContent = meta.title || "";
    $("flat").href = `/map/${encodeURIComponent(name)}`;
    history.replaceState(null, "", "#" + name);
    this.setState("map");
    this.say("");
    this.legend(model);
    this.view = new MapView(this.world, model, name, { entrance: true });
    this.logbar(name);
  },

  clearView() {
    closeDrawer();
    if (this.view) { this.view.dispose(); this.view = null; }
  },

  recolour() {
    if (!this.world) return;
    this.world.applyColors();
    if (this.view) {
      const { model, name } = this.view;
      this.view.dispose();
      this.view = new MapView(this.world, model, name, { entrance: false });
    }
  },

  legend(model) {
    const s = model.summary;
    const breaks = model.boxes.reduce((n, b) => n + (b.callers || []).filter((c) => c.fit === "breaks").length, 0);
    const item = (color, n, word) => {
      const dot = el("i");
      dot.style.background = `var(${color})`;
      return el("span", null, dot, el("b", { text: String(n) }), word);
    };
    const items = [];
    if (s.added) items.push(item("--add", s.added, "new"));
    if (s.modified) items.push(item("--mod", s.modified, "changed"));
    if (s.deleted) items.push(item("--del", s.deleted, "removed"));
    items.push(item("--stone", s.outside_callers, "callers"));
    if (breaks) items.push(item("--del", breaks, "breaking"));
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
    const bar = $("logbar");
    const data = new FormData(bar);
    try {
      const r = await api("/api/log", { name: this.name, helped: data.has("helped"), wrong: data.has("wrong"), note: data.get("note") || "" });
      if (r.row) this.logged(r.row);
    } catch (err) { this.complain(err.message); }
  },
};

globalThis.__prmap = app; // for the browser tests
app.start();
