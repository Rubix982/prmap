"""The rendered page: untrusted text stays data, the script policy matches, and it runs in a browser."""

import base64
import copy
import glob
import hashlib
import json
import os
import re
import select
import subprocess
import time
from pathlib import Path

import pytest
from conftest import make_repo, run

from prmap.render import render

HOSTILE = '</script><script>alert(1)</script><!-- <img src=x onerror=alert(2)>'


def hostile_model(demo_model):
    m = copy.deepcopy(demo_model)
    m["meta"]["title"] = HOSTILE
    b = m["boxes"][0]
    b["name"] = b["qual"] = HOSTILE
    b["diff"] = [["a", None, 1, HOSTILE]]
    return m


def data_block(page: str) -> str:
    return re.search(r'<script id="prmap-data" type="application/json">(.*?)</script>', page, re.S).group(1)


def test_untrusted_text_cannot_end_the_data_block(demo_model):
    page = render(hostile_model(demo_model))
    plain = render(demo_model)
    assert page.count("</script") == plain.count("</script")
    assert "<!--" not in data_block(page)


def test_data_block_is_valid_json_and_round_trips(demo_model):
    m = hostile_model(demo_model)
    assert json.loads(data_block(render(m))) == m


def test_policy_names_the_hash_of_the_page_script(demo_model):
    page = render(demo_model)
    csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', page).group(1)
    script = re.search(r"<script>(.*?)</script>", page, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in csp
    assert "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]


# ---------------------------------------------------------------- in a real browser


def chrome() -> str | None:
    if os.environ.get("PRMAP_CHROME"):
        return os.environ["PRMAP_CHROME"]
    pats = [
        "~/Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
        "~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for pat in pats:
        hits = sorted(glob.glob(os.path.expanduser(pat)))
        if hits:
            return hits[-1]
    return None


SMOKE = """
setTimeout(() => {
  const qa = s => [...document.querySelectorAll(s)], out = {};
  try {
    out.boxes = qa(".box").length;
    out.wires = qa(".wires.base path.wire").length;
    const shown = () => qa(".box").filter(b => b.offsetParent !== null).length;
    out.shownBefore = shown();
    qa(".chip")[0].click();
    out.wiresAfterFilter = qa(".wires.base path.wire").length;
    out.shownAfterFilter = shown();
    out.hiddenButShown = qa(".box").filter(b => b.hidden && b.offsetParent !== null).length;
    qa(".chip")[0].click();
    qa(".box").find(b => b.querySelector(".n").textContent === "create_order").click();
    out.selected = document.querySelector(".pname").textContent;
    out.hotIn = qa(".wires.over .hot-in").length;
    out.hotOut = qa(".wires.over .hot-out").length;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "f" }));
    out.isolatedShown = shown();
    out.bannerShown = document.getElementById("isolated").offsetParent !== null;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    out.afterIsolateEsc = shown();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    out.backToOverview = !!document.querySelector(".howto");
    out.bannerHidden = document.getElementById("isolated").offsetParent === null;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "0" }));
    out.zoomLabel = document.querySelector(".zoombar .pct").textContent;
    const legacy = [...document.querySelectorAll(".box")].find(b => b.textContent.includes("legacy_lookup"));
    legacy.click();
    out.whatBreaks = [...document.querySelectorAll(".panel h2")].map(h => h.firstChild.textContent);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    document.querySelector('.viewtoggle button[data-view="list"]').click();
    out.listRows = qa(".list tbody tr").length;
    out.mapHidden = document.getElementById("map").offsetParent === null;
    [...document.querySelectorAll(".list th button")].find(b => b.textContent === "Callers").click();
    out.firstByCallers = document.querySelector(".list tbody tr .mname").textContent;
    document.querySelector(".list tbody tr .mname").click();
    out.listSelected = document.querySelector(".pname").textContent;
    document.querySelector('.viewtoggle button[data-view="map"]').click();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    out.minimapAtFull = document.getElementById("minimap").offsetParent !== null;
    Object.defineProperty(navigator, "clipboard", { value: { writeText: async (t) => { window.__copied = t; } } });
    [...document.querySelectorAll(".act")].find(b => b.textContent.startsWith("Copy")).click();
    out.injectedNodes = qa("img").length;
    document.querySelector('.viewtoggle button[data-view="components"]').click();
    out.cards = qa(".ccard").length;
    out.mapHiddenForComponents = document.getElementById("map").offsetParent === null;
    out.encPath = window.prmapText.encPath("x/%2e%2e/y (1).py");
    out.md = window.prmapText.md("[x](https://e) @org/team ![](t) # h");
  } catch (e) { out.error = String(e); }
  setTimeout(() => {
    out.componentLines = qa(".csvg > path").length;
    out.componentLabels = qa(".csvg text").map(t => t.textContent);
    const card = qa(".ccard")[0];
    if (card) card.click();
    out.mapBackAfterCard = document.getElementById("map").offsetParent !== null;
    out.copied = window.__copied || "";
    const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out);
    document.body.append(pre);
  }, 300);
}, 1200);
"""


TIPS = """
setTimeout(() => {
  const out = {}, tip = () => document.querySelector(".tip");
  try {
    const box = [...document.querySelectorAll(".box")].find(b => b.querySelector(".n").textContent === "create_order");
    out.row = box.innerText.replace(/\\s+/g, " ").trim();
    out.rowExtras = box.querySelectorAll(".sg, .s, .d").length;
    out.hits = document.querySelectorAll(".wires.base .hit").length;
    out.webFonts = [...document.querySelectorAll("link")].map(l => l.href);
    box.dispatchEvent(new MouseEvent("mouseenter", { clientX: 300, clientY: 300 }));
    box.click();
    const rows = () => document.querySelectorAll(".panel .diff .row").length;
    out.rowsBefore = rows();
    out.upLabel = document.querySelector(".panel .diff .more.up .step").textContent;
    document.querySelector(".panel .diff .more.up .step").click();
    out.rowsAfterUp = rows();
    out.firstLine = document.querySelector(".panel .diff .row .t").textContent;
    document.querySelector(".panel .diff .more.down .step").click();
    out.rowsAfterDown = rows();
    const allDown = document.querySelector(".panel .diff .more.down .all");
    if (!allDown.hidden) allDown.click();
    out.downBarHidden = document.querySelector(".panel .diff .more.down").hidden;
    out.lastLine = [...document.querySelectorAll(".panel .diff .row .t")].pop().textContent;
    out.reach = [...document.querySelectorAll(".panel .rel.reach li")].map(li => li.innerText.replace(/\\s+/g, " "));
    out.behaviour = [...document.querySelectorAll(".panel .beh .brow")].map(r => r.textContent);
    box.click();
  } catch (e) { out.error = String(e); }
  setTimeout(() => {
    out.boxTip = tip().hidden ? "" : tip().textContent;
    out.sigLine = tip().hidden ? "" : tip().querySelector(".sg").textContent;
    out.added = [...tip().querySelectorAll(".sg .pa.add")].map(n => n.textContent);
    const box = [...document.querySelectorAll(".box")].find(b => b.querySelector(".n").textContent === "create_order");
    box.dispatchEvent(new MouseEvent("mouseleave"));
    out.hiddenAfterLeave = tip().hidden;
    const hit = document.querySelector(".wires.base .hit");
    hit.dispatchEvent(new MouseEvent("mouseenter", { clientX: 300, clientY: 300 }));
    out.lit = document.querySelectorAll(".wires.base .wire.lit").length;
    setTimeout(() => {
      out.edgeTip = tip().hidden ? "" : tip().textContent;
      const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out);
      document.body.append(pre);
    }, 400);
  }, 400);
}, 1200);
"""


def run_in_browser(page: str, tmp_path: Path, script: str = SMOKE) -> dict:
    exe = chrome()
    if not exe:
        pytest.skip("no headless Chromium found (set PRMAP_CHROME)")
    # Allow the test's own script next to the page's, without loosening anything else.
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    page = page.replace("script-src '", f"script-src 'sha256-{digest}' '", 1)
    page = page.replace("</body>", f"<script>{script}</script></body>")
    f = tmp_path / "page.html"
    f.write_text(page)
    dom = subprocess.run([exe, "--headless", "--disable-gpu", "--window-size=1600,1000",
                          "--virtual-time-budget=5000", "--dump-dom", f.as_uri()],
                         capture_output=True, text=True, timeout=60).stdout
    m = re.search(r'<pre id="smoke">(.*?)</pre>', dom, re.S)
    assert m, "the page's script did not finish (blocked by the policy, or an error)"
    return json.loads(m.group(1).replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))


def run_live(page: str, tmp_path: Path, script: str, wait: float = 20.0) -> dict:
    """run_in_browser on the real clock, driven through the DevTools pipe, for a test that needs the browser to
    draw frames: resize observers and animation frames run only when it does, and the simulated clock of
    --dump-dom does not promise any after the page has loaded (a card that grew went unnoticed half the time)."""
    exe = chrome()
    if not exe:
        pytest.skip("no headless Chromium found (set PRMAP_CHROME)")
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    page = page.replace("script-src '", f"script-src 'sha256-{digest}' '", 1)
    page = page.replace("</body>", f"<script>{script}</script></body>")
    f = tmp_path / "page.html"
    f.write_text(page)
    # The browser reads commands from its fd 3 and writes replies to its fd 4, each message ending in a NUL.
    cmd_r, cmd_w = os.pipe()
    rep_r, rep_w = os.pipe()

    def wire_fds():
        os.dup2(cmd_r, 3)
        os.dup2(rep_w, 4)

    proc = subprocess.Popen([exe, "--headless", "--disable-gpu", "--window-size=1600,1000", "--remote-debugging-pipe",
                             f"--user-data-dir={tmp_path / 'profile'}", "about:blank"],
                            pass_fds=(3, 4), preexec_fn=wire_fds,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(cmd_r)
    os.close(rep_w)
    deadline = time.monotonic() + wait
    buf, sent = b"", 0

    def call(method, params=None, session=None):
        nonlocal buf, sent
        sent += 1
        msg = {"id": sent, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        os.write(cmd_w, json.dumps(msg).encode() + b"\0")
        while True:
            while b"\0" in buf:
                raw, buf = buf.split(b"\0", 1)
                reply = json.loads(raw)
                if reply.get("id") == sent:
                    assert "error" not in reply, reply
                    return reply["result"]
            ready, _, _ = select.select([rep_r], [], [], max(0.0, deadline - time.monotonic()))
            assert ready, f"the browser did not answer {method} in time"
            chunk = os.read(rep_r, 1 << 16)
            assert chunk, "the browser closed the pipe"
            buf += chunk

    try:
        target = call("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        call("Page.navigate", {"url": f.as_uri()}, session)
        while True:
            got = call("Runtime.evaluate", {"expression": "document.getElementById('smoke')?.textContent ?? null",
                                            "returnByValue": True}, session)["result"].get("value")
            if got:
                return json.loads(got)
            assert time.monotonic() < deadline, "the page's script did not finish (blocked by the policy, or an error)"
            time.sleep(0.2)
    finally:
        proc.kill()
        proc.wait()
        os.close(cmd_w)
        os.close(rep_r)


def test_page_draws_and_responds(demo_model, tmp_path):
    out = run_in_browser(render(demo_model), tmp_path)
    assert "error" not in out, out
    assert out["boxes"] == len(demo_model["boxes"])
    assert out["wires"] == len(demo_model["edges"])
    assert 0 < out["wiresAfterFilter"] < out["wires"]
    assert out["selected"] == "OrderService.create_order"
    assert (out["hotIn"], out["hotOut"]) == (4, 4)
    assert out["backToOverview"]
    # What is on screen, not just the hidden flag (a CSS display rule once overrode it).
    assert out["shownBefore"] == len(demo_model["boxes"])
    assert out["shownAfterFilter"] < out["shownBefore"]
    assert out["hiddenButShown"] == 0
    assert out["bannerShown"] and out["bannerHidden"]
    assert out["isolatedShown"] < out["shownBefore"] and out["afterIsolateEsc"] == out["shownBefore"]
    assert out["zoomLabel"].endswith("%")
    assert "Worth a look" in out["copied"] and "legacy_lookup" in out["copied"]
    assert out["whatBreaks"][:2] == ["What breaks", "Removed code"]
    assert out["listRows"] == out["shownBefore"] and out["mapHidden"]
    # The components view: one card per component, a labelled line per pair that calls, a card opens the map.
    assert out["cards"] == len(demo_model["components"]) and out["mapHiddenForComponents"]
    pairs = {(b1["component"], b2["component"]) for e in demo_model["edges"]
             for b1 in [next(b for b in demo_model["boxes"] if b["id"] == e["from"])]
             for b2 in [next(b for b in demo_model["boxes"] if b["id"] == e["to"])] if b1["component"] != b2["component"]}
    assert out["componentLines"] == len(pairs) and all(t.endswith(("call", "calls")) for t in out["componentLabels"])
    assert out["mapBackAfterCard"]
    # A file named "%2e%2e" stays a name in links; PR text pasted as Markdown is not live.
    assert out["encPath"] == "x/%252e%252e/y%20%281%29.py"
    assert out["md"] == "\\[x\\]\\(https://e\\) @\u200borg/team \\!\\[\\]\\(t\\) \\# h"
    most = max((b for b in demo_model["boxes"] if b["status"] != "context"), key=lambda b: b["caller_total"])
    assert out["firstByCallers"] == most["qual"] and out["listSelected"] == most["qual"]


def test_hostile_text_is_shown_not_run(demo_model, tmp_path):
    out = run_in_browser(render(hostile_model(demo_model)), tmp_path)
    assert "error" not in out, out
    assert out["boxes"] == len(demo_model["boxes"])
    assert out["injectedNodes"] == 0


def test_cards_say_what_methods_take_and_return_and_tooltips_explain(demo_model, tmp_path):
    out = run_in_browser(render(demo_model), tmp_path, TIPS)
    assert "error" not in out, out
    # The card is one line: the name, a tag saying the signature changed and one naming what behaves
    # differently. What create_order takes is in its hover note, with idempotency_key marked as new; self is not shown.
    assert out["row"] == "~ create_order new signature Δ returns" and out["rowExtras"] == 0
    assert out["sigLine"] == "cart, coupon, idempotency_key=None"
    assert out["added"] == ["idempotency_key=None"]
    assert "Takes" in out["boxTip"] and "idempotency_key=None" in out["boxTip"]
    assert "Returns" in out["boxTip"] and "create_order(self, cart, coupon)" in out["boxTip"]
    assert out["hiddenAfterLeave"]
    # Every line can be pointed at, and says who calls whom, from which line.
    assert out["hits"] == len(demo_model["edges"])
    assert out["lit"] == 1 and " calls " in out["edgeTip"]
    # Nothing is fetched from the network.
    assert out["webFonts"] == []
    # The code around the change, from the whole file: ten lines more each way, then all of it.
    cb = next(b for b in demo_model["boxes"] if b["qual"] == "OrderService.create_order")
    a, lines = cb["around"], demo_model["sources"][cb["around"]["src"]]["lines"]
    up, down = min(10, a["start"] - 1), min(10, len(lines) - a["end"])
    assert out["upLabel"] == f"{up} line{'s' if up != 1 else ''} above"
    assert out["rowsAfterUp"] == out["rowsBefore"] + up
    assert out["firstLine"].strip() == lines[a["start"] - 1 - up].strip()
    assert out["rowsAfterDown"] == out["rowsAfterUp"] + down
    assert out["downBarHidden"] and out["lastLine"].strip() == lines[-1].strip()
    # Where outside code reaches the change: one row per route, then the methods on the way down to it.
    # What it now does, read from the old and new code: returns the order it already made for a repeated key.
    assert out["behaviour"] == ["+now: existing when existing"]
    assert sorted(out["reach"]) == ["POST /admin/carts/import bulk_import›OrderService.create_order",
                                    "POST /checkout checkout›OrderService.create_order"]


FOLDS = """
setTimeout(() => {
  const out = {};
  try {
    const card = document.querySelector('.comp.long');
    out.long = !!card;
    out.folded = card ? card.querySelectorAll('.file.folded').length : 0;
    out.rows = card ? [...card.querySelectorAll('.file-name')].map(n => n.textContent) : [];
    out.wires = document.querySelectorAll('.wires.base path.wire').length;
    const shown = () => [...card.querySelectorAll('.box')].filter(b => b.offsetParent).length;
    out.shownFolded = shown();
    [...card.querySelectorAll('.file-name')].find(n => n.textContent.includes('core.py')).click();
    out.shownAfterOpen = shown();
    out.callersRow = [...card.querySelectorAll('.fold.callers')].map(r => r.textContent);
  } catch (e) { out.error = String(e); }
  const pre = document.createElement('pre'); pre.id = 'smoke'; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


def test_a_long_card_starts_as_an_index_of_its_files(tmp_path):
    # 18 changed functions in core.py, each called from its own function in use.py: one card of 36 boxes.
    core = "".join(f"def f{i}(x):\n    return x + {i}\n\n\n" for i in range(18))
    use = "from pkg.core import " + ", ".join(f"f{i}" for i in range(18)) + "\n\n\n" + "".join(
        f"def g{i}(x):\n    return f{i}(x)\n\n\n" for i in range(18))
    m = run(make_repo(tmp_path / "r", {"pkg/core.py": core, "pkg/use.py": use},
                      {"pkg/core.py": core.replace("return x + ", "return x * "), "pkg/use.py": use}))
    out = run_in_browser(render(m), tmp_path, FOLDS)
    assert "error" not in out, out
    assert out["long"] and out["folded"] == 2
    # Every f now multiplies, so each returns something else: the folded file says 18 of them behave differently.
    assert out["rows"] == ["▸core.py18 changedΔ 18", "▸use.py18 callers"]
    assert out["shownFolded"] == 0 and out["wires"] == len(m["edges"])  # every line drawn, from the file rows
    assert out["shownAfterOpen"] == 18


BACK = """
setTimeout(() => {
  const out = {}, view = () => document.querySelector('.viewtoggle [aria-pressed="true"]').textContent;
  try {
    document.querySelector('.viewtoggle button[data-view="components"]').click();
    const card = [...document.querySelectorAll('#components [style*="grid-column"]')][1];
    card.click();
    out.afterOpen = view();
    out.backShown = !document.getElementById('backbtn').hidden;
    const edge = (id, side) => document.getElementById(id).getBoundingClientRect()[side];
    out.backAboveMap = edge('backbtn', 'height') > 0 && edge('backbtn', 'bottom') <= edge('map', 'top');
    out.mapHeight = edge('map', 'height');
    document.getElementById('backbtn').click();
    setTimeout(() => {
      out.afterBack = view();
      out.backHidden = document.getElementById('backbtn').hidden;
      card.isConnected ? null : null;
      [...document.querySelectorAll('#components [style*="grid-column"]')][1].click();
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
      setTimeout(() => {
        out.afterEsc = view();
        const pre = document.createElement('pre'); pre.id = 'smoke'; pre.textContent = JSON.stringify(out); document.body.append(pre);
      }, 300);
    }, 300);
  } catch (e) {
    out.error = String(e);
    const pre = document.createElement('pre'); pre.id = 'smoke'; pre.textContent = JSON.stringify(out); document.body.append(pre);
  }
}, 1200);
"""


def test_a_component_opened_from_the_components_view_can_be_left_again(demo_model, tmp_path):
    out = run_in_browser(render(demo_model), tmp_path, BACK)
    assert "error" not in out, out
    assert out["afterOpen"] == "Map" and out["backShown"]
    assert out["backAboveMap"] and out["mapHeight"] > 400  # it does not lie over the cards, however they are scrolled
    assert out["afterBack"] == "Components" and out["backHidden"]
    assert out["afterEsc"] == "Components"


BUNDLES = """
setTimeout(() => {
  const out = {};
  try {
    document.querySelector('.viewtoggle button[data-view="map"]').click();
    out.bundles = document.querySelectorAll('.wires.base path.wire.bundle').length;
    out.exact = document.querySelectorAll('.wires.base path.wire:not(.bundle)').length;
    out.labels = [...document.querySelectorAll('.bundle-n')].map(t => t.textContent);
    const open = [...document.querySelectorAll('.file-name, .comp-name.file-fold')].find(n => n.getAttribute('aria-expanded') === 'false' && n.textContent.includes('core'));
    if (open) open.click();
    [...document.querySelectorAll('.box')].find(b => b.querySelector('.n')?.textContent === 'f3').click();
    out.focusLines = document.querySelectorAll('.wires.over path.wire').length;
  } catch (e) { out.error = String(e); }
  const pre = document.createElement('pre'); pre.id = 'smoke'; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


def test_a_busy_map_rests_with_one_line_per_pair_of_cards(tmp_path):
    # 35 changed functions in a/core.py, each called from its own function in b/use.py: 35 lines between two
    # cards. At rest they are one line carrying the count; a selected method draws its own lines.
    n = 35
    core = "".join(f"def f{i}(x):\n    return x + {i}\n\n\n" for i in range(n))
    use = "from a.core import " + ", ".join(f"f{i}" for i in range(n)) + "\n\n\n" + "".join(
        f"def g{i}(x):\n    return f{i}(x)\n\n\n" for i in range(n))
    m = run(make_repo(tmp_path / "r", {"a/core.py": core, "b/use.py": use},
                      {"a/core.py": core.replace("return x + ", "return x * "), "b/use.py": use}))
    assert len(m["edges"]) == n
    out = run_in_browser(render(m), tmp_path, BUNDLES)
    assert "error" not in out, out
    assert (out["bundles"], out["exact"], out["labels"]) == (1, 0, [str(n)])
    assert out["focusLines"] == 1  # g3 -> f3


REALIGN = """
setTimeout(() => {
  const out = {};
  try {
    const box = [...document.querySelectorAll(".box")].find(b => b.querySelector(".n").textContent === "create_order");
    box.click();
    const offsets = () => {
      const board = document.getElementById("board").getBoundingClientRect(), r = box.getBoundingClientRect();
      const cy = (r.top + r.bottom) / 2 - board.top;
      return [...document.querySelectorAll(".wires.over path.hot-in")].map(p => {
        const n = p.getAttribute("d").match(/-?[\\d.]+/g).map(Number);
        return Math.round(n[n.length - 1] - cy);
      });
    };
    out.before = offsets();
    // Something above the box in its own card grows, as a late font or a browser feature might make it.
    const card = box.closest(".comp");
    card.insertBefore(Object.assign(document.createElement("div"), { style: "height: 24px" }), card.children[1]);
    setTimeout(() => {
      out.after = offsets();
      const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
    }, 400);
  } catch (e) {
    out.error = String(e);
    const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
  }
}, 1200);
"""


def test_arrows_follow_a_card_that_changes_height(demo_model, tmp_path):
    out = run_live(render(demo_model), tmp_path, REALIGN)
    assert "error" not in out, out
    assert out["before"] and all(d == -6 for d in out["before"])  # create_order also calls: callers arrive above the middle
    assert out["after"] == out["before"]  # redrawn: still ending at the same place on the box


SHIFT_THEN_HOVER = """
setTimeout(() => {
  const out = {};
  try {
    const box = [...document.querySelectorAll(".box")].find(b => b.querySelector(".n").textContent === "create_order");
    // Move everything in its card down without the page noticing (no resize): as an unknown browser cause might.
    const card = box.closest(".comp");
    card.style.paddingTop = "40px";
    box.dispatchEvent(new MouseEvent("mouseenter", { bubbles: true }));
    const board = document.getElementById("board").getBoundingClientRect(), r = box.getBoundingClientRect();
    const cy = (r.top + r.bottom) / 2 - board.top;
    out.offsets = [...document.querySelectorAll(".wires.over path.hot-in")].map(p => {
      const n = p.getAttribute("d").match(/-?[\\d.]+/g).map(Number);
      return Math.round(n[n.length - 1] - cy);
    });
  } catch (e) { out.error = String(e); }
  const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


def test_a_hovered_method_draws_its_lines_where_its_boxes_are_now(demo_model, tmp_path):
    out = run_in_browser(render(demo_model), tmp_path, SHIFT_THEN_HOVER)
    assert "error" not in out, out
    assert out["offsets"] and all(d == -6 for d in out["offsets"])



ORIGIN = """
setTimeout(() => {
  const out = {};
  try {
    const box = [...document.querySelectorAll(".box")].find(b => b.querySelector(".n").textContent === "create_order");
    box.dispatchEvent(new MouseEvent("mouseenter", { bubbles: true }));
    const svg = document.querySelector("svg.wires.over"), board = document.getElementById("board").getBoundingClientRect();
    const dot = (x, y) => {
      const c = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      c.setAttribute("cx", x); c.setAttribute("cy", y); c.setAttribute("r", 1); svg.append(c);
      const q = c.getBoundingClientRect(); c.remove();
      return [Math.round((q.left + q.right) / 2 - board.left), Math.round((q.top + q.bottom) / 2 - board.top)];
    };
    out.origin = dot(0, 0);
    out.far = dot(300, 400);
    // Where each of the hovered method's arrows ends on screen, against the middle of its box.
    const r = box.getBoundingClientRect(), cy = (r.top + r.bottom) / 2;
    out.ends = [...svg.querySelectorAll("path.hot-in")].map(p => {
      const pt = p.getPointAtLength(p.getTotalLength());
      return dot(pt.x, pt.y)[1] - Math.round(cy - board.top);
    });
    out.display = getComputedStyle(svg).display;
  } catch (e) { out.error = String(e); }
  const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


def test_the_focus_layer_draws_one_to_one_from_the_boards_corner(demo_model, tmp_path):
    # The layer used to be classed "top", the page header's class, and took its padding: a hovered method's
    # arrows were drawn 2.5% smaller and centred, landing up to 20 px below their boxes.
    out = run_in_browser(render(demo_model), tmp_path, ORIGIN)
    assert "error" not in out, out
    assert out["origin"] == [0, 0] and out["far"] == [300, 400]
    assert out["ends"] and all(abs(d + 6) <= 1 for d in out["ends"])
    assert out["display"] != "none"


QUIET = """
setTimeout(() => {
  const qa = s => [...document.querySelectorAll(s)], shown = s => qa(s).filter(n => n.offsetParent !== null), out = {};
  try {
    out.extras = qa(".box .sg, .box .s, .box .d").length;
    out.owners = qa(".box .own").map(n => n.textContent + n.parentNode.querySelector(".n").textContent);
    out.loads = qa(".box .n").map(n => n.textContent).filter(t => t.startsWith("load"));
    out.hintsAtLoad = shown(".panel .hints > li").length;
    const more = document.querySelector(".showmore");
    out.moreLabel = more.textContent;
    more.click();
    out.hintsAfterMore = shown(".panel .hints > li").length;
    const group = document.querySelector(".hints .group > button");
    out.groupText = group.children[1].textContent;
    out.subBefore = shown(".hintsub button").length;
    group.click();
    out.subAfter = shown(".hintsub button").map(b => b.textContent);
    shown(".hintsub button")[1].click();
    out.selected = document.querySelector(".pname").textContent;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    out.aboutClosed = !document.getElementById("about").open;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "?" }));
    out.aboutOpen = document.getElementById("about").open;
    const home = document.querySelector("#about .foot a");
    out.home = home ? [home.textContent, home.getAttribute("href"), home.rel] : null;
    out.keyInPanel = !!document.querySelector(".panel .linekey");
    out.keyInBar = !!document.querySelector("#bar .linekey");
    const theme = document.querySelector(".act.icon");
    out.theme = [theme.textContent, theme.getAttribute("aria-label")];
    out.refs = !!document.querySelector(".refs");
    out.repo = document.querySelector(".repo").textContent;
  } catch (e) { out.error = String(e); }
  const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


def test_the_page_starts_quiet_and_opens_on_request(demo_model, tmp_path):
    m = copy.deepcopy(demo_model)
    # Four new methods named probe in four classes, two of them in one file; the same hint for each.
    plain = [b for b in m["boxes"] if b["status"] != "context" and not b["test"]]
    by_path = {}
    for b in plain:
        by_path.setdefault(b["path"], []).append(b)
    pairs = [bs[:2] for bs in by_path.values() if len(bs) >= 2]
    pair, overloads = pairs[0], pairs[1]
    probes = pair + [b for b in plain if b["path"] not in (pair[0]["path"], overloads[0]["path"])][:2]
    for i, b in enumerate(probes):
        b.update(name="probe", qual=f"K{i}.probe", container=f"K{i}")
    # Two overloads in one class: told apart by their mark, not by a class both share.
    for b, q in zip(overloads, ["Over.load", "Over.load #2"]):
        b.update(name="load", qual=q, container="Over")
    warn = [h for h in m["hints"] if h["level"] != "info"][:2] or m["hints"][:2]
    m["hints"] = warn + [{"level": "info", "box": b["id"], "text": f"{b['qual']} is new and not called anywhere yet"}
                         for b in probes] + [{"level": "info", "box": b["id"], "text": f"{b['qual']} changed, and 65 callers depend on it"}
                                             for b in probes[:2]]
    m["meta"].update(head_label=None, base_label=None, slug="acme/shop", pr=7, url=None)
    out = run_in_browser(render(m), tmp_path, QUIET)
    assert "error" not in out, out
    # Each method is one line; the class leads the name only where the file has two of that name.
    assert out["extras"] == 0
    assert sorted(out["owners"]) == ["K0.probe", "K1.probe"]
    assert sorted(out["loads"]) == ["load", "load #2"]
    # Three hints, then a button for the rest; the four probe hints are one line that opens to the classes.
    assert out["hintsAtLoad"] == 3 and out["moreLabel"] == "Show 2 more" and out["hintsAfterMore"] == 5
    assert out["groupText"] == "probe is new and not called anywhere yet, in 4 classes"
    assert out["subBefore"] == 0 and out["subAfter"] == ["K0", "K1", "K2", "K3"]
    assert out["selected"] == "K1.probe"
    # Shortcuts and sources wait behind one line that ? opens; the line key sits with the panel, not the bar.
    assert out["aboutClosed"] and out["aboutOpen"]
    # The note says which tool made the map, with a link, so a map passed on leads back to it.
    assert out["home"] == ["prmap", "https://github.com/Rubix982/prmap", "noopener"]
    assert out["keyInPanel"] and not out["keyInBar"]
    assert out["theme"] == ["◐", "Theme: match system"]
    # Without branch names there is no "Merging into" line; the PR is still named.
    assert not out["refs"] and out["repo"] == "acme/shop #7"


BEHAVIOUR_SPOT = """
setTimeout(() => {
  const qa = s => [...document.querySelectorAll(s)], out = {};
  try {
    const still = document.createElement("style"); still.textContent = "* { transition: none !important; }"; document.head.append(still);
    out.tags = qa(".box").filter(b => b.querySelector(".t.beh")).map(b => [b.querySelector(".n").textContent, b.querySelector(".t.beh").textContent]);
    out.marked = qa(".box.beh").length;
    const chip = document.getElementById("behchip");
    out.chip = [chip.textContent, chip.getAttribute("aria-pressed")];
    chip.click();
    const plain = qa(".box").find(b => !b.classList.contains("beh") && b.offsetParent);
    const marked = qa(".box.beh").find(b => b.offsetParent);
    out.dimmed = [getComputedStyle(plain).opacity, getComputedStyle(marked).opacity, chip.getAttribute("aria-pressed")];
    document.querySelector('.viewtoggle button[data-view="list"]').click();
    out.listRows = qa(".list tbody tr").length;
    out.listNotes = qa(".list tbody .beh").length;
    document.querySelector('.viewtoggle button[data-view="map"]').click();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "b" }));
    out.offAgain = [getComputedStyle(plain).opacity, chip.getAttribute("aria-pressed")];
    const box = qa(".box").find(b => b.querySelector(".n").textContent === "create_order");
    box.dispatchEvent(new MouseEvent("mouseenter", { clientX: 300, clientY: 300 }));
    box.click();
    out.heading = [...document.querySelectorAll(".panel h2")].map(h => h.textContent).find(t => t.includes("Behaviour"));
    box.click();
    Object.defineProperty(navigator, "clipboard", { value: { writeText: async (t) => { window.__copied = t; } } });
    [...document.querySelectorAll(".act")].find(b => b.textContent.startsWith("Copy")).click();
    document.querySelector('.viewtoggle button[data-view="components"]').click();
    out.cardLines = qa(".ccard .cb").map(n => n.textContent);
    out.hintMarks = qa(".hints .lv").map(n => n.textContent);
  } catch (e) { out.error = String(e); }
  setTimeout(() => {
    const tip = document.querySelector(".tip");
    out.tipLine = tip.hidden ? "" : (tip.querySelector(".behline") || {}).textContent || "";
    out.copied = window.__copied || "";
    const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
  }, 500);
}, 1200);
"""


def test_methods_that_behave_differently_are_marked_and_can_be_picked_out(demo_model, tmp_path):
    m = copy.deepcopy(demo_model)
    co = next(b for b in m["boxes"] if b["qual"] == "OrderService.create_order")
    # A "now raises" hint as prmap writes it now, and one from a map made before hints had a kind.
    m["hints"] = [{"level": "warn", "box": co["id"], "kind": "behaviour", "text": f"{co['qual']} now raises KeyError"},
                  {"level": "warn", "box": co["id"], "text": f"{co['qual']} now raises ValueError"}] + m["hints"]
    out = run_in_browser(render(m), tmp_path, BEHAVIOUR_SPOT)
    assert "error" not in out, out
    beh = [b for b in demo_model["boxes"] if b.get("behaviour")]
    order = ["raises", "returns", "writes"]
    # A row per method whose behaviour changed, its tag naming the kinds in a fixed order; no other row has one.
    assert out["marked"] == len(beh) and len(out["tags"]) == len(beh)
    want = {b["name"]: "Δ " + ", ".join(k for k in order if k in b["behaviour"]) for b in beh}
    assert all(want[name] == tag for name, tag in out["tags"])
    # The chip counts them outside tests and is off at first; on, it dims every other method; B turns it off.
    shown = sum(1 for b in beh if not b["test"])
    assert out["chip"] == [f"ΔBehaviour changed{shown}", "false"]
    assert float(out["dimmed"][0]) < 0.5 and out["dimmed"][1] == "1" and out["dimmed"][2] == "true"
    assert out["offAgain"] == ["1", "false"]
    # The list, while it is on, holds just them; each says what changed.
    assert out["listRows"] == out["listNotes"] > 0
    # create_order: what changed, in its hover note and as the side panel's section.
    assert out["tipLine"].startswith("Δ ") and "return" in out["tipLine"]
    assert out["heading"].startswith("ΔBehaviour changed")
    # The copied notes list them; a component card that holds some says how many.
    assert "**Behaviour changed**" in out["copied"] and "create_order" in out["copied"].split("**Behaviour changed**")[1]
    assert out["cardLines"] and all(t.startswith("Δ ") and t.endswith("differently") for t in out["cardLines"])
    # Both "now raises" hints wear the same mark; the others keep theirs.
    assert out["hintMarks"][:2] == ["Δ", "Δ"] and "Δ" not in out["hintMarks"][2:]


WIDTHS = """
setTimeout(() => {
  const qa = s => [...document.querySelectorAll(s)], out = {};
  try {
    const cols = () => qa(".col").map(c => c.offsetWidth);
    // A text cut short by a fraction of a pixel still shows "…": compare the laid-out text with its box.
    const over = (n) => { const r = document.createRange(); r.selectNodeContents(n);
                          return r.getBoundingClientRect().width > n.getBoundingClientRect().width + 0.01; };
    const cut = () => qa(".box:not(.context)").filter(b => b.offsetParent)
      .filter(b => [...b.querySelectorAll(".n, .own, .t")].some(over))
      .map(b => b.querySelector(".n").textContent);
    out.before = cols();
    out.folded = qa(".file-name[aria-expanded='false']").length;
    qa(".file-name[aria-expanded='false']").forEach(b => b.click());
    out.after = cols();
    out.cut = cut();
    out.long = qa(".box .n").map(n => n.textContent).find(t => t.startsWith("a_name"));
  } catch (e) { out.error = String(e); }
  const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


def test_a_column_is_as_wide_as_its_widest_row_and_opening_a_file_does_not_move_it(tmp_path):
    # 18 changed functions in core.py, a long card that starts folded; one of them has a long name and two tags.
    core = "".join(f"def f{i}(x):\n    return x + {i}\n\n\n" for i in range(18))
    use = "from pkg.core import " + ", ".join(f"f{i}" for i in range(18)) + "\n\n\n" + "".join(
        f"def g{i}(x):\n    return f{i}(x)\n\n\n" for i in range(18))
    m = run(make_repo(tmp_path / "r", {"pkg/core.py": core, "pkg/use.py": use},
                      {"pkg/core.py": core.replace("return x + ", "return x * "), "pkg/use.py": use}))
    b = next(b for b in m["boxes"] if b["qual"] == "f3")
    b.update(name="a_name_long_enough_to_need_a_wider_column_than_most", qual="a_name_long_enough_to_need_a_wider_column_than_most",
             sig_changed=True, old_sig="def f3(x)")
    out = run_in_browser(render(m), tmp_path, WIDTHS)
    assert "error" not in out, out
    assert out["folded"] >= 1
    # Every changed method whole, the long name and both its tags included, and no column moved when its files opened.
    assert out["long"] == b["name"] and out["cut"] == []
    assert out["after"] == out["before"] and max(out["before"]) > 288


TRUNKS = """
setTimeout(() => {
  const out = {}, qa = s => [...document.querySelectorAll(s)];
  try {
    const box = qa(".box").find(b => b.querySelector(".n").textContent === "create_order");
    box.dispatchEvent(new MouseEvent("mouseenter"));
    out.hitsWhenOnlyHovered = qa(".wires.over .hit").length;
    box.dispatchEvent(new MouseEvent("mouseleave"));
    box.click();
    const ends = (cls) => qa(".wires.over path." + cls).map(p => {
      const at = (l) => { const q = p.getPointAtLength(l); return [Math.round(q.x), Math.round(q.y)]; };
      return cls === "hot-in" ? at(p.getTotalLength()) : at(0);
    });
    out.arrive = [...new Set(ends("hot-in").map(q => q[1]))];
    out.leave = [...new Set(ends("hot-out").map(q => q[1]))];
    // Each long vertical stretch of the calls, by the side of the box it is on: one trunk a side.
    out.trunks = qa(".wires.over path.hot-out").map(p => +p.getAttribute("d").match(/Q(-?[\\d.]+),/)[1]);
    out.starts = ends("hot-out").map(q => q[0]);
    const lines = qa(".wires.over .hot-in, .wires.over .hot-out").length;
    out.oneHitEach = qa(".wires.over .hit").length === lines && lines > 2;
    const state = () => [document.getElementById("board").classList.contains("following"),
                         qa(".wires.over .wire.followed").length, qa(".box.followed").length];
    const hit = qa(".wires.over .hit")[0];
    hit.dispatchEvent(new MouseEvent("mouseenter"));
    out.onLine = state();
    hit.dispatchEvent(new MouseEvent("mouseleave"));
    out.offLine = state();
    const row = qa(".panel button.item")[0];
    row.dispatchEvent(new MouseEvent("mouseenter"));
    out.onRow = state();
    out.rowName = row.querySelector(".nm").textContent;
    out.followedRow = qa(".box.followed").map(b => b.querySelector(".n").textContent);
    row.dispatchEvent(new MouseEvent("mouseleave"));
    hit.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    out.selectedAfterClick = document.querySelector(".pname").textContent;
  } catch (e) { out.error = String(e); }
  const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


def test_a_methods_calls_share_a_trunk_and_one_line_can_be_followed(demo_model, tmp_path):
    out = run_in_browser(render(demo_model), tmp_path, TRUNKS)
    assert "error" not in out, out
    # Callers arrive at one height and calls leave from another, so the two never share a point.
    assert len(out["arrive"]) == len(out["leave"]) == 1 and out["leave"][0] - out["arrive"][0] == 12
    # Several calls, one trunk on each side they leave from.
    assert len(out["trunks"]) > 1 and len(set(out["trunks"])) == len(set(out["starts"]))
    assert out["hitsWhenOnlyHovered"] == 0 and out["oneHitEach"]
    assert out["onLine"] == [True, 1, 2] and out["offLine"] == [False, 0, 0]
    assert out["onRow"] == [True, 1, 2] and out["rowName"].rsplit(".", 1)[-1] in out["followedRow"]
    assert out["selectedAfterClick"] != "OrderService.create_order"
