// prmap's page. Paste a pull request and its map appears in place, under the strip at the top: the same
// map file `prmap <link>` writes, so the page and the file you save or send look and work the same.
// Text from the pull request is only ever set as text, never parsed as HTML.

const $ = (id) => document.getElementById(id);
const still = matchMedia("(prefers-reduced-motion: reduce)");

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

const app = {
  name: null,
  polling: null,

  async start() {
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
    this.known = new Map(state.maps.map((m) => [m.name, m]));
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
      if (ev.target instanceof HTMLInputElement) { if (ev.key === "Escape") ev.target.blur(); return; }
      if (ev.key === "/" && document.body.dataset.state !== "map") { ev.preventDefault(); input.focus(); }
    });
    $("logbar").addEventListener("submit", (ev) => { ev.preventDefault(); this.log(); });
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

  hideMap() {
    const frame = $("map");
    frame.onload = null;  // emptying the frame fires "load"; it must not show the old map again
    frame.classList.remove("shown");
    frame.hidden = true;
    frame.removeAttribute("src");
  },

  watch(job) {
    this.hideMap();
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
        else { await this.shelf(); this.open(job.name); }
      }
    }, 450);
  },

  // -- showing a map: the map file, in place

  async open(name, { fromHash = false } = {}) {
    if (fromHash && name !== "example") {
      try { const job = await api(`/api/job/${encodeURIComponent(name)}`); if (!job.done) return this.watch(job); }
      catch { this.setState("idle"); return; }
    }
    clearInterval(this.polling);
    this.name = name;
    const m = this.known?.get(name);
    $("pr").value = m ? shortRef(m.slug, m.number) : name === "example" ? "example" : name;
    $("title").textContent = m?.title || "";
    const file = `/map/${encodeURIComponent(name)}`;
    $("save").href = file;
    $("save").setAttribute("download", `prmap-${name}.html`);
    history.replaceState(null, "", "#" + name);
    this.setState("map");
    this.say("");
    const frame = $("map");
    frame.classList.remove("shown");
    frame.hidden = false;
    frame.onload = () => {
      // The map's own title, for a map this page did not make.
      if (!$("title").textContent) $("title").textContent = (frame.contentDocument?.title || "").replace(/^#\d+\s+/, "");
      frame.classList.add("shown");
    };
    frame.src = `${file}#embed`;
    this.logbar(name);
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
