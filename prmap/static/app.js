// prmap's page. Paste a pull request and its map builds in place: each folder is a plate on a table,
// each method a stone, and every changed method drops in and sends a ripple out to the methods that
// call it. Everything shown comes from the analysis prmap writes as JSON; text from the pull request
// is only ever set as text, never parsed as HTML.

import {
  Color, CubicBezierCurve3, DirectionalLight, Fog, Group, HemisphereLight, InstancedMesh,
  LatheGeometry, Mesh, MeshBasicMaterial, MeshStandardMaterial, Object3D, PCFShadowMap, PerspectiveCamera,
  PlaneGeometry, Raycaster, Scene, ShaderMaterial, ShadowMaterial, SphereGeometry, TubeGeometry, Vector2,
  Vector3, Vector4, WebGLRenderer, OrbitControls, CSS2DObject, CSS2DRenderer, RoundedBoxGeometry,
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
    add: c("--add"), del: c("--del"), focus: c("--focus"),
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

// ---------------------------------------------------------------------------------------- the world

class World {
  constructor(stage) {
    this.renderer = new WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = PCFShadowMap;
    stage.append(this.renderer.domElement);
    this.labels = new CSS2DRenderer();
    this.labels.domElement.className = "labels";
    stage.append(this.labels.domElement);

    this.scene = new Scene();
    this.camera = new PerspectiveCamera(34, 1, 0.1, 600);
    this.camera.position.set(0, 30, 20);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    Object.assign(this.controls, {
      enableDamping: true, dampingFactor: 0.08, minDistance: 4, maxDistance: 160,
      minPolarAngle: 0.08, maxPolarAngle: 1.25, screenSpacePanning: false, zoomToCursor: true,
    });
    this.controls.addEventListener("start", () => { this.cameraTween = null; });

    this.hemi = new HemisphereLight(0xffffff, 0xffffff, 1.5);
    this.sun = new DirectionalLight(0xffffff, 1.7);
    this.sun.position.set(-14, 26, 16);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(2048, 2048);
    this.sun.shadow.radius = 5;
    this.sun.shadow.bias = -0.0004;
    this.scene.add(this.hemi, this.sun, this.sun.target);

    this.floor = new Mesh(new PlaneGeometry(800, 800), new ShadowMaterial({ opacity: 0.14 }));
    this.floor.rotation.x = -Math.PI / 2;
    this.floor.receiveShadow = true;
    this.scene.add(this.floor);

    this.ripples = Array.from({ length: RIPPLES }, () => new Vector4(0, 0, -1e6, 0));
    this.rippleShape = Array.from({ length: RIPPLES }, () => new Vector2(1, 1));
    this.water = new Mesh(new PlaneGeometry(600, 600), new ShaderMaterial({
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

  applyColors() {
    this.c = colors();
    this.scene.background = this.c.table;
    this.scene.fog = new Fog(this.c.table, 70, 190);
    this.hemi.groundColor = this.c.table;
    const dark = darkMode.matches;
    this.hemi.intensity = dark ? 0.9 : 1.5;
    this.sun.intensity = dark ? 1.0 : 1.7;
    this.floor.material.opacity = dark ? 0.35 : 0.14;
    this.water.material.uniforms.uColor.value.copy(this.c.ripple);
  }

  resize() {
    const w = innerWidth, h = innerHeight;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h);
    this.labels.setSize(w, h);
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
    this.labels.render(this.scene, this.camera);
  }
}

// ---------------------------------------------------------------------------------------- shapes

// Find the camera that shows every point, at a fixed angle, inside the free part of the screen (the
// left part when the drawer is open), by projecting the points rather than assuming a symmetric map.
function fitView(cam, points, { polar = 0.92, free = 1, margin = 0.86 } = {}) {
  const probe = cam.clone();
  // On a tall screen the map turns a quarter, so its long side runs down the screen.
  const turn = cam.aspect < 0.85 ? Math.PI / 2 : 0;
  const dir = new Vector3(Math.sin(polar) * Math.sin(turn), Math.cos(polar), Math.sin(polar) * Math.cos(turn));
  const target = points.reduce((a, p) => a.add(p), new Vector3()).multiplyScalar(1 / points.length);
  target.y = 0;
  const v = new Vector3();
  const place = (d) => { probe.position.copy(target).addScaledVector(dir, d); probe.lookAt(target); probe.updateMatrixWorld(); };
  const extent = () => {
    const e = { x0: Infinity, x1: -Infinity, y0: Infinity, y1: -Infinity };
    for (const p of points) {
      v.copy(p).project(probe);
      if (v.z > 1) return null;
      e.x0 = Math.min(e.x0, v.x); e.x1 = Math.max(e.x1, v.x); e.y0 = Math.min(e.y0, v.y); e.y1 = Math.max(e.y1, v.y);
    }
    return e;
  };
  let dist = 20;
  for (let pass = 0; pass < 4; pass++) {
    let lo = 3, hi = 600;
    for (let i = 0; i < 26; i++) {
      const mid = (lo + hi) / 2;
      place(mid);
      const e = extent();
      if (e && (e.x1 - e.x0) / 2 <= margin * free && (e.y1 - e.y0) / 2 <= margin) hi = mid; else lo = mid;
    }
    dist = hi;
    place(dist);
    const e = extent();
    if (!e) break;
    const halfH = Math.tan((probe.fov * Math.PI) / 360) * dist, halfW = halfH * probe.aspect;
    const right = new Vector3().setFromMatrixColumn(probe.matrixWorld, 0);
    const up = new Vector3().setFromMatrixColumn(probe.matrixWorld, 1);
    target.addScaledVector(right, ((e.x0 + e.x1) / 2 - (free - 1)) * halfW);
    target.addScaledVector(up, ((e.y0 + e.y1) / 2) * halfH);
  }
  place(dist);
  return { target: target.clone(), position: probe.position.clone() };
}

function drawerShare() {
  return innerWidth > 900 ? (Math.min(560, innerWidth - 24) + 24) / innerWidth : 0;
}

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

const PLATE_H = 0.42, CELL = 1.4, PAD = 0.55, FRONT = 0.62, GAP_X = 4.4, GAP_Z = 1.3, RIPPLES = 24;

function sizeOf(box) {
  if (box.status === "context") return box.test ? { r: 0.34, h: 0.24 } : { r: 0.4, h: 0.28 };
  const callers = box.caller_total || 0;
  return { r: Math.min(0.62, 0.5 + 0.025 * Math.log2(1 + callers)), h: 0.42 };
}

// Ripples are drawn in the table itself: thin rings of constant width, passing under the plates.
const RIPPLE_VERTEX = `
varying vec2 vP;
void main() {
  vec4 w = modelMatrix * vec4(position, 1.0);
  vP = w.xz;
  gl_Position = projectionMatrix * viewMatrix * w;
}`;
const RIPPLE_FRAGMENT = `
uniform float uTime;
uniform vec3 uColor;
uniform vec4 uR[${24}];
uniform vec2 uS[${24}];
varying vec2 vP;
void main() {
  float a = 0.0;
  for (int i = 0; i < ${24}; i++) {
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

function layout(model) {
  const boxes = new Map(model.boxes.map((b) => [b.id, b]));
  const plates = model.components.map((comp) => {
    const ids = comp.files.flatMap((f) => f.boxes).filter((id) => boxes.has(id));
    ids.sort((a, b) => (boxes.get(a).status === "context") - (boxes.get(b).status === "context"));
    const n = Math.max(ids.length, 1);
    const cols = Math.min(6, Math.max(1, Math.ceil(Math.sqrt(n * 1.6))));
    const rows = Math.ceil(n / cols);
    return { comp, ids, cols, w: cols * CELL + PAD, d: rows * CELL + PAD + FRONT, x: 0, z: 0 };
  });
  const ranks = [...new Set(plates.map((p) => p.comp.rank))].sort((a, b) => a - b);
  let x = 0;
  for (const rank of ranks) {
    const column = plates.filter((p) => p.comp.rank === rank).sort((a, b) => a.comp.order - b.comp.order);
    const width = Math.max(...column.map((p) => p.w));
    let z = 0;
    for (const p of column) { p.x = x + width / 2; p.z = z + p.d / 2; z += p.d + GAP_Z; }
    const depth = z - GAP_Z;
    for (const p of column) p.z -= depth / 2;
    x += width + GAP_X;
  }
  const shift = (x - GAP_X) / 2;
  const stones = new Map();
  let minZ = Infinity, maxZ = -Infinity;
  for (const p of plates) {
    p.x -= shift;
    minZ = Math.min(minZ, p.z - p.d / 2);
    maxZ = Math.max(maxZ, p.z + p.d / 2);
    p.ids.forEach((id, i) => {
      const col = i % p.cols, row = Math.floor(i / p.cols);
      const box = boxes.get(id);
      stones.set(id, {
        box, plate: p, ...sizeOf(box),
        x: p.x - p.w / 2 + PAD / 2 + CELL / 2 + col * CELL,
        z: p.z - p.d / 2 + PAD / 2 + CELL / 2 + row * CELL,
      });
    });
  }
  const width = Math.max(x - GAP_X, 4);
  return { plates, stones, width, depth: Math.max(maxZ - minZ, 4), centreZ: (minZ + maxZ) / 2 };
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
    this.buildStones();
    this.buildEdges();
    this.buildGrains();
    this.fitShadows();
    const f = this.framing(), dist = f.position.distanceTo(f.target);
    Object.assign(world.scene.fog, { near: dist + 25, far: dist * 2.6 + 70 });
    this.hook = (t, dt) => this.tick(t, dt);
    world.frameHooks.add(this.hook);
    if (entrance && !still.matches) this.enter(); else this.settle();
  }

  findBreaks() {
    this.breakEdges = new Set();
    this.breakStones = new Set();
    this.hiddenBreaks = new Map();
    for (const b of this.model.boxes) {
      if (b.status === "context") continue;
      for (const c of b.callers || []) {
        if (c.fit !== "breaks") continue;
        if (c.id && this.L.stones.has(c.id)) { this.breakEdges.add(`${c.id}>${b.id}`); this.breakStones.add(c.id); }
        else this.hiddenBreaks.set(b.id, (this.hiddenBreaks.get(b.id) || 0) + 1);
      }
    }
    // Anything still calling a method the pull request removes will break.
    for (const e of this.model.edges) {
      const to = this.L.stones.get(e.to);
      if (to?.box.status === "deleted" && this.L.stones.has(e.from)) {
        this.breakEdges.add(`${e.from}>${e.to}`);
        this.breakStones.add(e.from);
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
      const mat = new MeshStandardMaterial({ color: p.comp.test ? this.c.plateTest : this.c.plate, roughness: 0.92 });
      const mesh = new Mesh(new RoundedBoxGeometry(p.w, PLATE_H, p.d, 4, 0.14), mat);
      mesh.position.set(p.x, PLATE_H / 2, p.z);
      mesh.castShadow = mesh.receiveShadow = true;
      mesh.userData.plate = p;
      this.group.add(mesh);
      p.mesh = mesh;
      const parts = (p.comp.name || "").split("/").filter(Boolean);
      const text = parts.length ? parts.slice(-2).join("/") : "repository root";
      const label = new CSS2DObject(el("div", { class: "lbl plate" + (p.comp.test ? " test" : ""), text, title: p.comp.name }));
      label.center.set(0, 0.5);
      label.position.set(-p.w / 2 + 0.4, PLATE_H / 2 + 0.01, p.d / 2 - FRONT / 2);
      mesh.add(label);
      p.label = label;
      this.plateMeshes.push(mesh);
    }
  }

  buildStones() {
    this.stoneMeshes = [];
    for (const [id, s] of this.L.stones) {
      const changed = s.box.status !== "context";
      const color = this.breakStones.has(id) ? this.c.del : this.statusColor(s.box);
      const mat = new MeshStandardMaterial({
        color, roughness: changed ? 0.35 : 0.55, transparent: true,
        emissive: changed ? color : new Color(0), emissiveIntensity: changed ? 0.12 : 0,
      });
      if (s.box.status === "deleted") { mat.opacity = 0.38; mat.emissiveIntensity = 0.3; }
      const mesh = new Mesh(pebble(s.r, s.h), mat);
      mesh.position.set(s.x, PLATE_H, s.z);
      mesh.castShadow = true;
      mesh.userData.id = id;
      this.group.add(mesh);
      s.mesh = mesh;
      s.restY = PLATE_H;
      s.top = new Vector3(s.x, PLATE_H + s.h * 1.09, s.z);
      s.edges = [];
      this.stoneMeshes.push(mesh);

      const lines = [el("span", { text: s.box.qual || s.box.name })];
      if (changed) {
        const total = s.box.caller_total || 0;
        const breaks = (s.box.callers || []).filter((c) => c.fit === "breaks").length;
        if (breaks) lines.push(el("small", { class: "bad", text: `${breaks} ${breaks === 1 ? "caller breaks" : "callers break"}` }));
        else if (total) lines.push(el("small", { text: `${total} ${total === 1 ? "caller" : "callers"}` }));
        else if (s.box.status === "added" && !s.box.test) lines.push(el("small", { text: "nothing calls it yet" }));
      }
      const label = new CSS2DObject(el("div", { class: "lbl off" + (changed ? " changed" : "") }, lines));
      label.center.set(0.5, 1);
      label.position.set(0, s.h * 1.1, 0);
      mesh.add(label);
      s.label = label;
      s.alwaysLabelled = changed;
      const breaks = (s.box.callers || []).filter((c) => c.fit === "breaks").length;
      s.priority = breaks * 1000 + (s.box.status === "deleted" ? 500 : 0) + (s.box.caller_total || 0) + (changed ? 1 : 0);
    }
  }

  buildEdges() {
    const dotGeo = new SphereGeometry(0.034, 8, 6);
    const dots = [];
    for (const e of this.model.edges) {
      const a = this.L.stones.get(e.from), b = this.L.stones.get(e.to);
      if (!a || !b || a === b) continue;
      const start = a.top, end = b.top;
      const dist = start.distanceTo(end);
      const lift = 0.6 + dist * 0.16;
      const dir = end.clone().sub(start).setY(0).normalize();
      const curve = new CubicBezierCurve3(
        start, start.clone().add(new Vector3(0, lift, 0)).addScaledVector(dir, dist * 0.12),
        end.clone().add(new Vector3(0, lift, 0)).addScaledVector(dir, -dist * 0.12), end);
      const length = curve.getLength();
      const broken = this.breakEdges.has(`${e.from}>${e.to}`);
      const edge = { from: a, to: b, curve, length, broken, sure: e.confidence === "sure", drawn: 0, t: Math.random() };
      if (edge.sure) {
        const segments = Math.min(140, Math.max(24, Math.ceil(length * 7)));
        const geo = new TubeGeometry(curve, segments, e.ref ? 0.014 : 0.022, 6, false);
        edge.indexCount = geo.index.count;
        geo.setDrawRange(0, 0);
        edge.mesh = new Mesh(geo, new MeshBasicMaterial({
          color: broken ? this.c.del : this.c.thread, transparent: true, opacity: broken ? 0.9 : 0.5, depthWrite: false,
        }));
        edge.mesh.renderOrder = 1;
        this.group.add(edge.mesh);
      } else {
        const n = Math.max(4, Math.round(length / 0.2));
        edge.dots = [];
        for (let i = 1; i < n; i++) { edge.dots.push(dots.length); dots.push({ edge, p: curve.getPointAt(i / n) }); }
      }
      a.edges.push(edge);
      b.edges.push(edge);
      this.edges.push(edge);
    }
    this.dotList = dots;
    if (dots.length) {
      this.dots = new InstancedMesh(dotGeo, new MeshBasicMaterial({ transparent: true, depthWrite: false }), dots.length);
      dots.forEach((d, i) => this.dots.setColorAt(i, d.edge.broken ? this.c.del : this.c.thread));
      this.dots.renderOrder = 1;
      this.group.add(this.dots);
    }
    const beadCount = this.edges.reduce((n, e) => n + (e.length > 7 ? 2 : 1), 0);
    if (beadCount) {
      this.beads = new InstancedMesh(new SphereGeometry(0.06, 12, 8), new MeshBasicMaterial(), beadCount);
      let i = 0;
      for (const e of this.edges) {
        e.beads = [];
        for (let k = 0; k < (e.length > 7 ? 2 : 1); k++, i++) {
          e.beads.push({ index: i, offset: k / 2 });
          this.beads.setColorAt(i, e.broken ? this.c.del : this.c.focus);
        }
      }
      this.group.add(this.beads);
    }
    this.dummy = new Object3D();
  }

  buildGrains() {
    // Callers too many to draw become grains circling the method they call: weight you can see.
    const geo = new SphereGeometry(0.06, 8, 6);
    const list = [];
    for (const [id, s] of this.L.stones) {
      if (s.box.status === "context") continue;
      const drawn = new Set((s.box.callers || []).map((c) => c.id).filter((cid) => cid && this.L.stones.has(cid)));
      const n = Math.min(320, Math.max(0, (s.box.caller_total || 0) - drawn.size));
      const red = this.hiddenBreaks.get(id) || 0;
      for (let i = 0; i < n; i++) {
        list.push({
          stone: s, red: i < red, angle: Math.random() * Math.PI * 2, speed: 0.15 + Math.random() * 0.35,
          radius: s.r + 0.12 + Math.random() * 0.42, y: s.h + 0.1 + Math.random() * Math.min(1.6, 0.3 + n * 0.012),
          grow: 1,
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

  fitShadows() {
    const size = Math.max(this.L.width, this.L.depth) / 2 + 6;
    const cam = this.world.sun.shadow.camera;
    Object.assign(cam, { left: -size, right: size, top: size, bottom: -size, near: 1, far: 120 });
    cam.updateProjectionMatrix();
    this.world.sun.target.position.set(0, 0, this.L.centreZ);
    this.world.sun.position.set(-14, 26, this.L.centreZ + 16);
  }

  framing() {
    const pts = [];
    for (const p of this.L.plates) {
      for (const dx of [-0.5, 0.5]) for (const dz of [-0.5, 0.5]) for (const y of [0, PLATE_H + 1.4]) {
        pts.push(new Vector3(p.x + dx * p.w, y, p.z + dz * p.d));
      }
    }
    return fitView(this.world.camera, pts);
  }

  fit(dur) { const f = this.framing(); this.world.flyTo(f.target, f.position, dur); }

  settle() {
    for (const e of this.edges) this.draw(e, 1);
    for (const g of this.grainList) g.grow = 1;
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
  }

  // The orchestrated moment: plates rise, callers settle, then each changed method drops in, heaviest
  // first, and its ripple wakes the methods that call it as it reaches them.
  enter() {
    const w = this.world;
    const plates = [...this.L.plates].sort((a, b) => a.x - b.x);
    plates.forEach((p, i) => {
      p.mesh.position.y = -0.8;
      p.label.element.classList.add("off");
      w.tween({ delay: 0.06 * i, dur: 0.7, ease: ease.back,
                step: (k) => { p.mesh.position.y = -0.8 + (PLATE_H / 2 + 0.8) * k; },
                done: () => p.label.element.classList.remove("off") });
    });
    const context = [...this.L.stones.values()].filter((s) => s.box.status === "context").sort((a, b) => a.x - b.x);
    context.forEach((s, j) => {
      s.mesh.visible = false;
      const delay = 0.35 + 0.6 * (j / Math.max(1, context.length - 1));
      w.tween({ delay, dur: 0.55, ease: ease.back,
                step: (k) => { s.mesh.visible = true; s.mesh.position.y = s.restY + 4 * (1 - k); } });
    });
    const changed = [...this.L.stones.values()].filter((s) => s.box.status !== "context")
      .sort((a, b) => (b.box.caller_total || 0) - (a.box.caller_total || 0));
    const speed = 7;
    const landed = new Map();
    changed.forEach((s, i) => {
      s.mesh.visible = false;
      s.landed = false;
      const start = 1.0 + Math.min(0.3, 1.6 / changed.length) * i;
      landed.set(s, start + 0.5);
      w.tween({ delay: start, dur: 0.5, ease: ease.in,
                step: (k) => { s.mesh.visible = true; s.mesh.position.y = s.restY + 7 * (1 - k); },
                done: () => {
                  this.bob(s, 0.12);
                  w.ripple(s.x, s.z, { reach: 18, speed, strength: 0.55 });
                  s.landed = true;
                  for (const g of this.grainList) if (g.stone === s) g.grow = 0.001;
                } });
    });
    for (const g of this.grainList) g.grow = 0;
    // Each line draws when the later of its two ends has been reached by the other's ripple.
    for (const e of this.edges) {
      const fromLand = landed.get(e.from), toLand = landed.get(e.to);
      const dist = Math.hypot(e.from.x - e.to.x, e.from.z - e.to.z);
      let at = 1.8;
      if (toLand) at = Math.max(toLand + dist / speed, fromLand || 0);
      else if (fromLand) at = fromLand + dist / speed;
      w.tween({ delay: at, dur: 0.5, ease: ease.out, step: (k) => this.draw(e, k),
                done: () => { if (e.to.box.status !== "context") this.bob(e.from, e.broken ? 0.2 : 0.09); } });
    }
    const f = this.framing();
    w.flyTo(f.target, f.position, 2.6);
  }

  bob(s, amp) { s.bobAt = this.world.now / 1000; s.bobAmp = amp; }

  tick(t, dt) {
    if (t - (this.placedAt || 0) > 0.12) { this.placedAt = t; this.placeLabels(); }
    for (const s of this.L.stones.values()) {
      if (s.bobAt == null) continue;
      const age = t - s.bobAt;
      if (age > 1.6) { s.mesh.position.y = s.restY; s.bobAt = null; continue; }
      s.mesh.position.y = s.restY + s.bobAmp * Math.exp(-4 * age) * Math.sin(age * 15);
    }
    const d = this.dummy;
    if (this.beads) {
      for (const e of this.edges) {
        const on = e.drawn >= 1 && this.edgeVisible(e);
        if (!still.matches) e.t = (e.t + (dt * 2.6) / e.length) % 1;
        for (const b of e.beads) {
          if (on) {
            d.position.copy(e.curve.getPointAt(still.matches ? 0.7 : (e.t + b.offset) % 1));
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
      this.grainList.forEach((g, i) => {
        if (g.grow > 0 && g.grow < 1) g.grow = Math.min(1, g.grow + dt * 1.2);
        if (!still.matches) g.angle += dt * g.speed;
        const spread = 1 + 3 * (1 - ease.out(g.grow));
        const s = g.stone;
        d.position.set(s.x + Math.cos(g.angle) * g.radius * spread, s.mesh.position.y + g.y, s.z + Math.sin(g.angle) * g.radius * spread);
        d.scale.setScalar(g.grow > 0 ? this.grainScale(g) : 0);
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

  grainScale(g) {
    const s = this.focused || this.hovered;
    return !s || g.stone === s ? 1 : 0.35;
  }

  attend() {
    const s = this.focused || this.hovered;
    const near = s ? this.around(s) : null;
    for (const stone of this.L.stones.values()) {
      const on = !near || near.has(stone);
      stone.mesh.material.opacity = (on ? 1 : 0.18) * (stone.box.status === "deleted" ? 0.38 : 1);
      stone.mesh.material.depthWrite = on;
    }
    this.placeLabels();
    for (const e of this.edges) {
      const on = this.edgeVisible(e);
      if (e.mesh) {
        e.mesh.material.opacity = on ? (s ? 0.95 : e.broken ? 0.9 : 0.5) : 0.06;
        e.mesh.material.color.copy(e.broken ? this.c.del : s && on ? this.c.focus : this.c.thread);
      }
      if (e.dots) {
        const col = e.broken ? this.c.del : s && on ? this.c.focus : this.c.thread;
        const faded = col.clone().lerp(this.c.table, on ? 0 : 0.85);
        for (const i of e.dots) this.dots.setColorAt(i, faded);
      }
    }
    if (this.dots?.instanceColor) this.dots.instanceColor.needsUpdate = true;
    for (const p of this.L.plates) p.label.element.classList.toggle("dim", Boolean(s));

  }

  // Names appear by importance and never overlap: breaking methods first, then the most called. A
  // hovered or opened method shows its own name and its neighbours' before anything else.
  placeLabels() {
    const cam = this.world.camera, W = innerWidth, H = innerHeight;
    const centre = this.focused || this.hovered;
    const near = centre ? this.around(centre) : null;
    const candidates = [];
    for (const s of this.L.stones.values()) {
      const wanted = near ? near.has(s) : s.alwaysLabelled && s.landed !== false;
      if (!wanted) { s.label.element.classList.add("off"); continue; }
      candidates.push({ s, rank: (s === centre ? 1e9 : 0) + s.priority });
    }
    candidates.sort((a, b) => b.rank - a.rank);
    const placed = [], v = new Vector3();
    for (const { s } of candidates) {
      const node = s.label.element;
      v.set(s.x, s.mesh.position.y + s.h * 1.1, s.z).project(cam);
      const x = ((v.x + 1) / 2) * W, y = ((1 - v.y) / 2) * H;
      const w = s.labelW || (s.labelW = node.offsetWidth) || 120;
      const h = s.labelH || (s.labelH = node.offsetHeight) || 28;
      const r = { l: x - w / 2 - 6, r: x + w / 2 + 6, t: y - h - 10, b: y + 2 };
      const clash = v.z > 1 || r.l < 4 || r.r > W - 4 || r.t < 64 || r.b > H - 8
        || placed.some((q) => r.l < q.r && r.r > q.l && r.t < q.b && r.b > q.t);
      node.classList.toggle("off", clash);
      if (!clash) placed.push(r);
    }
  }

  flyToPlate(p) {
    const pts = [];
    for (const dx of [-0.5, 0.5]) for (const dz of [-0.5, 0.5]) for (const y of [0, PLATE_H + 1.2]) {
      pts.push(new Vector3(p.x + dx * (p.w + 1.5), y, p.z + dz * (p.d + 1.5)));
    }
    const f = fitView(this.world.camera, pts, { margin: 0.7 });
    this.world.flyTo(f.target, f.position, 0.9);
  }

  hover(s) {
    if (this.hovered === s) return;
    this.hovered = s;
    if (!this.focused) this.attend();
  }

  focus(s) {
    this.focused = s;
    this.attend();
    if (!s) return;
    // Frame the method with everything it is connected to, beside the drawer.
    const pts = [];
    for (const n of this.around(s)) {
      for (const dx of [-1.2, 1.2]) for (const dz of [-1.2, 1.2]) pts.push(new Vector3(n.x + dx, PLATE_H, n.z + dz));
      pts.push(new Vector3(n.x, PLATE_H + 2.2, n.z));
    }
    const f = fitView(this.world.camera, pts, { free: 1 - drawerShare(), margin: 0.8 });
    this.world.flyTo(f.target, f.position, 0.9);
  }

  pick(raycaster) {
    const hit = raycaster.intersectObjects(this.stoneMeshes, false)[0];
    return hit ? this.L.stones.get(hit.object.userData.id) : null;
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
      if (o.isCSS2DObject) o.element.remove();
      if (o.geometry && !shared.has(o.geometry)) o.geometry.dispose();
      if (o.material) o.material.dispose();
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
        const stone = c.id ? view.L.stones.get(c.id) : null;
        return el("li", {
          class: (c.fit === "breaks" ? "breaks " : "") + (stone ? "go" : ""),
          onclick: stone ? () => onPick(stone) : null,
          onmouseenter: stone ? () => view.hover(stone) : null,
        }, el("span", { class: "n", text: c.name }), el("span", { class: "p", text: `${c.path}:${c.line}` }),
           el("code", { text: c.code || "" }),
           c.fit === "breaks" ? el("span", { class: "why", text: c.fit_reason || "no longer fits" }) : null);
      })));
    }
  } else {
    const calls = (box.callees || []).filter((c) => c.touched || c.id);
    body.push(el("h3", null, "Calls", el("b", { text: String(calls.length) })));
    body.push(el("ul", { class: "list" }, calls.map((c) => {
      const stone = c.id ? view.L.stones.get(c.id) : null;
      return el("li", { class: stone ? "go" : "", onclick: stone ? () => onPick(stone) : null },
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
    this.logText = state.log;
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
        this.world.ripple(Math.cos(a) * r, Math.sin(a) * r - 2, { reach: 9, speed: 2.4, strength: 0.28 });
      }
      setTimeout(drop, 1400 + Math.random() * 1800);
    };
    drop();
    this.world.controls.target.set(0, 0, -2);
    this.world.camera.position.set(0, 30, 18);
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
    const at = (ev) => {
      pointer.set((ev.clientX / innerWidth) * 2 - 1, -(ev.clientY / innerHeight) * 2 + 1);
      ray.setFromCamera(pointer, this.world.camera);
      return this.view ? this.view.pick(ray) : null;
    };
    canvas.addEventListener("pointermove", (ev) => {
      if (pending) return;
      pending = requestAnimationFrame(() => {
        pending = null;
        if (!this.view || down) return;
        const s = at(ev);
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
      const s = at(ev);
      if (s) { this.focusStone(s); return; }
      const plate = this.view.pickPlate(ray);
      this.unfocus();
      if (plate) this.view.flyToPlate(plate);
    });
    canvas.addEventListener("dblclick", () => { this.unfocus(); this.view?.fit(0.9); });
  },

  focusStone(s) {
    this.view.focus(s);
    openDrawer(this.view, s, (next) => this.focusStone(next));
  },

  unfocus() {
    closeDrawer();
    if (this.view?.focused) { this.view.focus(null); }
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
    stone.position.set(0, 9, -2);
    this.world.scene.add(stone);
    this.waitingStone = stone;
    const born = this.world.now / 1000;
    this.world.tween({ dur: 0.9, ease: ease.out, step: (k) => { stone.position.y = 9 - 6.4 * k; } });
    this.stoneHook = (t) => {
      if (t - born < 0.9) return;
      stone.rotation.y += 0.01;
      stone.position.y = 2.6 + Math.sin((t - born) * 1.6) * 0.18;
    };
    this.world.frameHooks.add(this.stoneHook);
    this.world.flyTo(new Vector3(0, 0, -2), new Vector3(0, 16, 10), 1.2);
  },

  pulse() {
    if (!this.world || !this.waitingStone) return;
    this.world.ripple(0, -2, { reach: 7, speed: 3.5, strength: 0.45 });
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
          if (splash) this.world.ripple(0, -2, { reach: 30, speed: 12, strength: 0.7 });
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
