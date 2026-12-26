"""Questions about one analysed change, asked after the map is drawn: who calls a method (any method in the
repo, not only the changed ones), what it calls, how outside code reaches it, and what a changed method does
differently. The MCP server (mcp.py) and the review tools (checks.py, coverage.py, referee.py) ask through this.

A map read back from a file has no repo-wide graph, only the changed methods and their callers; questions about
other methods then say so instead of answering from half the data."""

from __future__ import annotations

import bisect
import re
from collections import defaultdict
from dataclasses import dataclass

from .analyze import unclear_calls
from .model import Def
from .resolve import is_test_path, pretty
from .text import _behaviour_lines, _diff_lines, _trees
from .trace import reach

MAX_LISTED = 60  # callers or callees written out per answer; the rest are counted


@dataclass
class Hit:
    """One method a name was resolved to: from the repo-wide graph (d), the map (box), or both."""
    qual: str
    path: str
    line: int
    end: int
    d: Def | None = None
    box: dict | None = None

    @property
    def status(self) -> str:
        return self.box["status"] if self.box else "unchanged"

    @property
    def test(self) -> bool:
        return is_test_path(self.path)

    def place(self) -> str:
        return f"{self.path}:{self.line}"


def norm(name: str) -> str:
    """What a person or an agent writes for a method, as prmap names it: `self.repo.save(x)` -> repo.save,
    Foo::bar and Foo#bar -> Foo.bar, List<T>.get -> List.get."""
    n = name.strip().strip("`'\"").strip()
    n = re.sub(r"\(.*$", "", n, flags=re.S)
    n = n.replace("::", ".").replace("#", ".").replace("->", ".")
    while re.search(r"<[^<>]*>", n):
        n = re.sub(r"<[^<>]*>", "", n)
    n = re.sub(r"^(self|this|cls|super|base|Self)\.", "", n)
    return n.strip(". ")


class Graph:
    def __init__(self, model: dict, raw: dict | None = None):
        raw = raw or {}
        self.model = model
        self.boxes = model["boxes"]
        self.full = "defs" in raw
        self.defs: list[Def] = raw.get("defs", [])
        self.deleted: list[Def] = raw.get("deleted", [])
        self.up: dict = raw.get("up", {})
        self.line_counts: dict[str, int] = raw.get("line_counts", {})
        self.paths: set[str] = set(raw.get("paths") or ()) | {b["path"] for b in self.boxes}
        self._unclear: dict = raw.get("unclear", {})  # (family, name) -> the calls prmap could not place
        self._down: dict | None = None
        self.by_path: dict[str, list[Def]] = defaultdict(list)
        for d in self.defs:
            if d.kind != "module":
                self.by_path[d.path].append(d)
        for ds in self.by_path.values():
            ds.sort(key=lambda d: (d.start, -d.end))
        self._starts = {p: [d.start for d in ds] for p, ds in self.by_path.items()}
        self.box_at = {(b["path"], b["line"]): b for b in self.boxes if b["status"] != "deleted"}
        self.box_by_id = {b["id"]: b for b in self.boxes}

    def unclear(self, h: Hit) -> dict | None:
        """For a method without callers: how many calls by its name prmap could not place, and the first few."""
        if h.box and h.box["status"] != "context":
            return h.box.get("unclear")
        return unclear_calls(h.d, self._unclear.get((h.d.family, h.d.name), [])) if h.d is not None and h.d.container else None

    def unclear_in(self, caller: Hit, target: Hit) -> int | None:
        """The line in `caller` of a call that may be to `target`, if prmap could not place it."""
        t = target.d
        if caller.d is None or t is None or not t.container:
            return None
        found = unclear_calls(t, [(c, d) for c, d in self._unclear.get((t.family, t.name), []) if d is caller.d])
        return found["at"][0]["line"] if found else None

    # ---- finding methods

    def def_at(self, path: str, line: int) -> Def | None:
        """The innermost method of `path` whose lines include `line`."""
        ds = self.by_path.get(path) or []
        i = bisect.bisect_right(self._starts.get(path, []), line)
        best = None
        for d in ds[:i]:
            if d.start <= line <= d.end and (best is None or d.end - d.start <= best.end - best.start):
                best = d
        return best

    def _hit(self, d: Def | None = None, box: dict | None = None) -> Hit:
        if d is not None:
            box = box or self.box_at.get((d.path, d.start))
            return Hit(pretty(d.qual), d.path, d.start, d.end, d, box)
        return Hit(box["qual"], box["path"], box["line"], box["end"], None, box)

    def path_of(self, written: str) -> str | None:
        """A file as an agent or a person wrote it (absolute, relative, or its last parts) as the repo names it."""
        p = written.strip().replace("\\", "/")
        if p in self.paths:
            return p
        parts = [x for x in p.split("/") if x not in ("", ".")]
        for i in range(len(parts)):
            tail = "/".join(parts[i:])
            if tail in self.paths:
                return tail
            hits = [q for q in self.paths if q.endswith("/" + tail)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                return None  # ambiguous: two files end the same way
        return None

    def find(self, name: str, path: str | None = None, strict: bool = False) -> list[Hit]:
        """Every method `name` could mean, the likeliest first: an exact name before a partial one, a method
        the PR changed before one it did not, code before tests. `name` may also be file:line. `strict` drops
        matches by the last part alone (orders.create_order, where orders is a variable): for names read out
        of prose, where part.get is dict's get, not the repo's."""
        m = re.fullmatch(r"\s*(.+?):(\d+)\s*", name)
        if m:
            file = self.path_of(m.group(1))
            if file:
                d = self.def_at(file, int(m.group(2)))
                if d is not None:
                    return [self._hit(d)]
                box = next((b for b in self.boxes if b["path"] == file
                            and b["line"] <= int(m.group(2)) <= b["end"]), None)
                return [self._hit(box=box)] if box else []
        n = norm(name)
        if not n:
            return []
        file = self.path_of(path) if path else None
        if path and file is None:
            return []
        last = n.rsplit(".", 1)[-1]

        def rank(qual: str, where: str) -> int | None:
            q = pretty(qual)
            if q == n or qual == n:
                # a bare name means any function or method of that name alike: `close` is not only def close()
                return 0 if "." in n else 1
            if q.endswith("." + n):
                return 1
            if n.endswith("." + q):
                # pkg.module.func or module.Class.method; before a bare function, the module must be its file's
                stem = where.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                if "." in q or n[:-len(q) - 1].rsplit(".", 1)[-1] in (stem, where.rsplit("/", 2)[-2] if "/" in where else ""):
                    return 1
            if q.rsplit(".", 1)[-1] == last:
                # bare: a method name alone; otherwise what comes before is a variable (orders.create_order)
                return 1 if "." not in n else 2
            return None

        found: dict[tuple, tuple] = {}
        pool = [d for d in self.defs if d.kind != "module"] if self.full else []
        for d in pool:
            r = rank(d.qual, d.path)
            if r is not None and (file is None or d.path == file):
                h = self._hit(d)
                found[(h.path, h.line, False)] = (r, h)
        for b in self.boxes:
            if b["status"] == "context" and self.full:
                continue
            gone = b["status"] == "deleted"
            if not gone and (b["path"], b["line"], False) in found:
                continue
            r = rank(b["qual"], b["path"])
            if r is not None and (file is None or b["path"] == file):
                found[(b["path"], b["line"], gone)] = (r, self._hit(box=b))
        if strict:
            found = {k: v for k, v in found.items() if v[0] < 2}
        order = sorted(found.values(), key=lambda rh: (rh[0], rh[1].status in ("unchanged", "context"), rh[1].test,
                                                       rh[1].path, rh[1].line))
        best = order[0][0] if order else None
        return [h for r, h in order if r == best]

    # ---- the questions

    def callers(self, h: Hit) -> list[dict]:
        """Who calls it: file and line of each call, the line of code, sure or inferred (and why), and for a
        changed signature whether the call still fits."""
        if h.box and h.box["status"] != "context":
            out = []
            for c in h.box["callers"]:
                out.append({**c, "def": self.def_at(c["path"], c["line"])})
            return out
        if not self.full or h.d is None:
            return []
        out = []
        for c, conf, line, via, why in (self.up.get(id(h.d)) or {}).values():
            if c is h.d:
                continue
            out.append({"name": pretty(c.qual), "path": c.path, "line": line, "confidence": conf, "via": via,
                        "why": why, "code": c.code_at(line), "test": is_test_path(c.path),
                        "touched": (c.path, c.start) in self.box_at
                                   and self.box_at[(c.path, c.start)]["status"] != "context",
                        "fit": None, "fit_reason": "", "def": c})
        out.sort(key=lambda c: (c["test"], c["confidence"] != "sure", c["path"], c["line"]))
        return out

    def down(self) -> dict:
        if self._down is None:
            self._down = defaultdict(dict)
            for tid, links in self.up.items():
                for cid, link in links.items():
                    self._down[cid][tid] = link
            self._targets = {id(d): d for d in [*self.defs, *self.deleted]}
        return self._down

    def callees(self, h: Hit) -> list[dict]:
        """What it calls, with the line of each call."""
        if self.full and h.d is not None:
            down = self.down()
            out = []
            for tid, (_c, conf, line, _via, why) in (down.get(id(h.d)) or {}).items():
                t = self._targets.get(tid)
                if t is None or t is h.d:
                    continue
                tb = self.box_at.get((t.path, t.start))
                out.append({"name": pretty(t.qual), "path": t.path, "line": t.start, "call_line": line,
                            "confidence": conf, "why": why, "code": h.d.code_at(line),
                            "status": tb["status"] if tb else "unchanged"})
            return sorted(out, key=lambda c: (c["call_line"], c["name"]))
        if h.box:
            return [{**c, "status": (self.box_by_id.get(c["id"]) or {}).get("status", "unchanged")}
                    for c in h.box.get("callees", [])]
        return []

    def reach(self, h: Hit) -> dict | None:
        """How outside code comes in to it: routes, jobs, mains, or methods nothing in the repo calls."""
        if h.box and h.box.get("reach"):
            return h.box["reach"]
        if not self.full or h.d is None:
            return None
        links = [link for link in (self.up.get(id(h.d)) or {}).values() if link[0] is not h.d]
        return reach(h.d, links, self.up)

    def entry_points(self) -> list[dict]:
        """Each entry point once, with the changed methods it reaches."""
        trees, _ = _trees(self.boxes)
        out = []

        def walk(kids, leaves):
            for child in kids.values():
                n = child["node"]
                b = self.box_at.get((n["path"], n["line"]))
                if b is not None and b["status"] in ("added", "modified") and b["qual"] not in leaves:
                    leaves.append(b["qual"])
                walk(child["kids"], leaves)

        for eid, tree in trees:
            leaves: list[str] = []
            walk(tree["kids"], leaves)
            top = tree["node"]
            out.append({"id": eid, "label": tree["label"], "public": tree.get("public"), "name": top["name"],
                        "path": top["path"], "line": top["line"], "evidence": tree.get("evidence") or [],
                        "reaches": leaves})
        return out


# ---- the answers as text, for an agent

def _conf(c: dict) -> str:
    return "" if c.get("confidence") == "sure" else f" (inferred: {c.get('why') or 'matched by name only'})"


def describe(h: Hit) -> str:
    word = {"added": "new in this PR", "modified": "changed in this PR", "deleted": "removed by this PR",
            "context": "not changed", "unchanged": "not changed"}[h.status]
    test = ", a test" if h.test else ""
    return f"{h.qual} ({h.path}:{h.line}-{h.end}, {word}{test})"


def candidates_text(name: str, hits: list[Hit], g: Graph) -> str | None:
    """None when the name means one method; otherwise what to say instead of answering."""
    if len(hits) == 1:
        return None
    if not hits:
        if not g.full:
            return (f"No changed method or caller on this map is called {name!r}. This map was read from a file, "
                    "so methods the PR did not touch are not known; load the PR from its repo to ask about them.")
        return f"No method called {name!r} in this repository at the head commit. Try Class.method, or file:line."
    lines = [f"{len(hits)} methods match {name!r}. Ask again with one of these (or pass path):"]
    lines += [f"  {describe(h)}" for h in hits[:20]]
    if len(hits) > 20:
        lines.append(f"  and {len(hits) - 20} more")
    return "\n".join(lines)


def callers_text(g: Graph, h: Hit) -> str:
    cs = g.callers(h)
    head = describe(h)
    if not g.full and (not h.box or h.box["status"] == "context"):
        return f"{head}\nThis map was read from a file: callers are known only for the methods the PR changed."
    if h.box and h.box.get("sig_changed"):
        head += f"\nSignature changed: was {h.box['old_sig']}, now {h.box['sig']}"
    if not cs:
        u = g.unclear(h)
        return head + ("\nNo callers in this repository." if not u else
                       f"\nNo callers found, but prmap could not tell where {u['count']} call(s) to a method of this name go: "
                       + ", ".join(f"{a['path']}:{a['line']}" for a in u["at"]) + (", ..." if u["count"] > len(u["at"]) else ""))
    live = [c for c in cs if not c["test"]]
    tests = [c for c in cs if c["test"]]
    out = [head, f"{len(cs)} callers" + (f" ({len(tests)} in tests)" if tests else "") + ":"]
    for c in live[:MAX_LISTED]:
        fit = f"  BREAKS: {c['fit_reason']}" if c.get("fit") == "breaks" else ("  fits" if c.get("fit") == "ok" else "")
        inside = "  [changed in this PR]" if c.get("touched") else ""
        out.append(f"  <- {c['name']} {c['path']}:{c['line']}{_conf(c)}{fit}{inside}")
        if c.get("code"):
            out.append(f"       {c['code']}")
    if len(live) > MAX_LISTED:
        out.append(f"  and {len(live) - MAX_LISTED} more outside the tests")
    if tests:
        by_file: dict[str, int] = defaultdict(int)
        for c in tests:
            by_file[c["path"]] += 1
        out.append("  tests: " + ", ".join(f"{p} ({n})" if n > 1 else p for p, n in sorted(by_file.items())))
        broken = [c for c in tests if c.get("fit") == "breaks"]
        out += [f"  test BREAKS: {c['name']} {c['path']}:{c['line']}: {c['fit_reason']}" for c in broken]
    return "\n".join(out)


def callees_text(g: Graph, h: Hit) -> str:
    cs = g.callees(h)
    head = describe(h)
    if not cs:
        return head + ("\nIt calls no method prmap could find in this repository." if g.full or h.box
                       else "\nThis map was read from a file: calls are known only for the methods the PR changed.")
    out = [head, f"calls {len(cs)}:"]
    for c in cs[:MAX_LISTED]:
        st = {"added": "  [new]", "modified": "  [changed]", "deleted": "  [removed by this PR]"}.get(c["status"], "")
        new = "  (new call)" if c.get("new") else ""
        out.append(f"  -> {c['name']} {c['path']}:{c['line']}, called on line {c.get('call_line')}{_conf(c)}{st}{new}")
    if len(cs) > MAX_LISTED:
        out.append(f"  and {len(cs) - MAX_LISTED} more")
    return "\n".join(out)


def reach_text(g: Graph, h: Hit) -> str:
    r = g.reach(h)
    head = describe(h)
    if r is None:
        return head + ("\nThis map was read from a file: reach is known only for the methods the PR changed."
                       if not g.full else "\nNot traced (tests and removed methods are not followed).")
    out = [head]
    if r.get("entry"):
        out.append(f"It is itself an entry point: {r['entry']}"
                   + (f"  ({' '.join(r['entry_evidence'])})" if r.get("entry_evidence") else ""))
    if not r["ends"]:
        out.append("Nothing outside the tests reaches it." if not r.get("entry") else "")
        return "\n".join(x for x in out if x)
    out.append(f"Reached from {len(r['ends'])} places ({r['methods']} methods on the way"
               + (f", {r['tests']} tests not followed" if r["tests"] else "")
               + (f", {r['more_entries'] + r['more_roots']} more not listed" if r["more_entries"] + r["more_roots"] else "")
               + (", some chains deeper than 8 steps" if r["deeper"] else "") + "):")
    for e in r["ends"]:
        top = e["steps"][0]
        start = e["label"] or ("public API, not called in this repository" if e.get("public")
                               else "not called in this repository")
        out.append(f"  {start}: {top['name']} {top['path']}:{top['line']}"
                   + (f"  ({' '.join(e['evidence'])})" if e.get("evidence") else ""))
        for i, st in enumerate(e["steps"]):
            nxt = e["steps"][i + 1]["name"] if i + 1 < len(e["steps"]) else h.qual
            guess = ("" if st["sure"] else f" (likely not taken: {st['why']})" if st.get("branch")
                     else f" (inferred: {st.get('why') or 'matched by name only'})")
            out.append(f"    {'  ' * i}-> {nxt}, called at {st['path']}:{st['call_line']}{guess}")
    return "\n".join(out)


def behaviour_text(g: Graph, h: Hit) -> str:
    head = describe(h)
    b = h.box
    if not b or b["status"] in ("context",):
        return head + "\nThe PR does not change it."
    out = [head]
    if b.get("note"):
        out.append(b["note"])
    if b.get("sig_changed"):
        out.append(f"Signature: was {b['old_sig']}, now {b['sig']}")
    lines = _behaviour_lines(b.get("behaviour"))
    if lines:
        out.append("What it does differently, read from its old and new code (nothing was run):")
        out += lines
    elif b["status"] == "modified":
        out.append("prmap found no change in what it raises, returns early or writes.")
    if b.get("lost_calls"):
        out.append(f"  no longer calls: {', '.join(b['lost_calls'])}")
    gained = [c["name"] for c in b.get("callees", []) if c.get("new")]
    if gained:
        out.append(f"  now calls: {', '.join(gained)}")
    diff = _diff_lines(b.get("diff") or [])
    if diff:
        out.append("Its changed lines:")
        out += diff
    return "\n".join(out)


def entry_points_text(g: Graph) -> str:
    es = g.entry_points()
    if not es:
        return "No entry point reaches the methods this PR changes (or none could be traced)."
    out = [f"{len(es)} entry points reach the changed code:"]
    for e in es:
        start = e["label"] or ("public API" if e["public"] else "not called in this repository")
        out.append(f"  {e['id']} {start}: {e['name']} {e['path']}:{e['line']}"
                   + (f"  ({' '.join(e['evidence'])})" if e["evidence"] else ""))
        if e["reaches"]:
            out.append(f"     reaches {', '.join(e['reaches'][:12])}" + (f" and {len(e['reaches']) - 12} more"
                                                                         if len(e["reaches"]) > 12 else ""))
    return "\n".join(out)
