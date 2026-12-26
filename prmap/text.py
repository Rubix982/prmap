"""The map as plain text, for reading in a terminal or handing to an AI agent: each changed method and who calls
it, then each entry point once, with the calls from it down to every changed method it reaches. Every place is
a file:line; files are named by their last part, with the full paths listed once at the end.

Written to be short as well as complete: an agent re-reads it on every turn. A route that reaches ten changed
methods is written once, not under each of them (DolphinScheduler #18845: 43 KB as chains per method)."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

MAX_CALLERS = 40  # non-test callers listed per method; the rest are counted
MAX_DIFF_LINES = 40  # changed lines shown per method; a new method longer than this is cut
FAMILY_NAMES = {"java": "Java", "js": "JavaScript/TypeScript", "python": "Python", "go": "Go", "rust": "Rust",
                "csharp": "C#"}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def as_text(model: dict) -> str:
    meta, boxes = model["meta"], model["boxes"]
    # The files this text names, and only those: changed methods, their callers, their new calls, the chains.
    changed_boxes = [b for b in boxes if b["status"] != "context"]
    paths = {b["path"] for b in changed_boxes}
    for b in changed_boxes:
        if not b["test"]:
            live = [c for c in b["callers"] if not c["test"]][:MAX_CALLERS]
            paths |= {c["path"] for c in live} | {c["path"] for c in b["callers"] if c["test"]}
            paths |= {c["path"] for c in b.get("callees", []) if c.get("new")}
            paths |= {st["path"] for e in ((b.get("reach") or {}).get("ends") or []) for st in e["steps"]}
    paths |= {r["path"] for r in model.get("registrations") or []}
    paths |= {r["path"] for o in model.get("other_changes") or [] for r in (o.get("returned_by") or {}).get("routes", [])}
    paths |= {p["path"] for m in (model.get("removed_mentions") or {}).values() for p in m["places"]}
    same: dict[str, list[str]] = defaultdict(list)
    for p in paths:
        same[p.rsplit("/", 1)[-1]].append(p)
    short = {p: (n if len(ps) == 1 else p) for n, ps in same.items() for p in ps}

    def where(path: str) -> str:
        return short.get(path, path)

    trees, entry_id = _trees(boxes)
    title = f"{meta.get('slug') or meta.get('repo_name', '')}#{meta['pr']}" if meta.get("pr") else meta.get("repo_name", "")
    out = [f"PR {title}: {meta.get('title', '')}".rstrip(": "),
           f"base {meta['base_sha'][:10]}, head {meta['head_sha'][:10]}",
           "<- X file:N: X calls the method above on line N of file. (inferred: …): no proof of the link, and why.",
           "BREAKS: the call no longer fits the new signature. E1, E2…: the entry points listed after the methods.",
           "Files are named by their last part; the full path of each is under \"Files named above\" at the end.",
           "Each method's changed lines are under it, and every other changed line outside the tests is under",
           "OTHER CHANGES, so together they are the whole change apart from test files."]
    cov = model.get("coverage")
    if cov:
        langs = ", ".join(f"{n:,} {FAMILY_NAMES.get(f, f)}" for f, n in cov["by_family"].items())
        out.append(f"To find callers prmap read {cov['files']:,} files at the head commit ({langs}). It does not read"
                   " other files (XML, SQL, YAML, templates), so it cannot see calls made from them.")
        out.append("Each caller list is every call to that method prmap found in those files, through interfaces and"
                   " base classes included; calls by reflection or through a stored function value are not seen.")
    out.append("")
    warnings = [h for h in model.get("hints", []) if h["level"] in ("danger", "warn")]
    out += [f"! {h['text']}" for h in warnings] + ([""] if warnings else [])

    changed = sorted((b for b in boxes if b["status"] != "context"),
                     key=lambda b: (b["test"], b["status"] == "deleted", b["path"], b["line"]))
    seen_diffs: dict[tuple, str] = {}
    said: set[str] = set()  # lines already written in full, and removed names already looked up
    for b in (b for b in changed if not b["test"]):
        word = {"added": "NEW", "modified": "CHANGED", "deleted": "REMOVED"}[b["status"]]
        out.append(f"{word} {b['qual']}  {b['sig']}  {where(b['path'])}:{b['line']}-{b['end']}"
                   + (f"  (+{b['plus']} -{b['minus']})" if b["status"] != "deleted" else ""))
        if b.get("old_sig"):
            out.append(f"  was {b['old_sig']}")
        if b.get("note"):
            out.append(f"  {b['note']}")
        live = [c for c in b["callers"] if not c["test"]]
        for c in live[:MAX_CALLERS]:
            mark = "" if c["confidence"] == "sure" else f" (inferred: {c.get('why') or 'matched by name only'})"
            fit = f"  BREAKS: {c['fit_reason']}" if c.get("fit") == "breaks" else ""
            inside = "  [in this PR]" if c["touched"] else ""
            out.append(f"  <- {c['name']} {where(c['path'])}:{c['line']}{mark}{fit}{inside}")
        hidden = b.get("caller_total", len(b["callers"])) - len(b["callers"]) + max(0, len(live) - MAX_CALLERS)
        if hidden > 0:
            out.append(f"  <- and {hidden} more")
        tests = Counter(where(c["path"]) for c in b["callers"] if c["test"])
        if tests:
            out.append(f"  tests calling it: {sum(tests.values())}, in "
                       + ", ".join(f"{f} ({n})" if n > 1 else f for f, n in tests.most_common()))
        r = b.get("reach")
        if r and r.get("entry"):
            ev = r.get("entry_evidence") or []
            out.append(f"  is itself an entry point: {r['entry']}" + (f"  ({' '.join(ev)})" if ev else ""))
        elif not b["callers"] and b["status"] != "deleted":
            u = b.get("unclear")
            out.append("  no callers in this repository" if not u else
                       f"  no callers found, but {_plural(u['count'], 'call')} to a method of this name could not be told apart: "
                       + ", ".join(f"{where(a['path'])}:{a['line']}" for a in u["at"]) + (", ..." if u["count"] > len(u["at"]) else ""))
        if b.get("was_entry"):
            ev = b.get("was_entry_evidence") or []
            out.append(f"  was an entry point, gone with it: {b['was_entry']}" + (f"  ({' '.join(ev)})" if ev else ""))
        if b["status"] == "deleted":
            out += _mention_lines(model, [b["name"]] + ([n for n, m in (model.get("removed_mentions") or {}).items()
                                                         if m["kind"] == "route path" and b.get("was_entry")
                                                         and n in b["was_entry"]]), where, said)
        if r and r["ends"]:
            ids = sorted({entry_id[_key(e["steps"][0])] for e in r["ends"]}, key=lambda s: int(s[1:]))
            notes = [_plural(r["methods"], "method") + " on the way"]
            if r["tests"]:
                notes.append(_plural(r["tests"], "test") + " not followed")
            if r["more_entries"] + r["more_roots"]:
                notes.append(f"{r['more_entries'] + r['more_roots']} more not listed")
            if r["deeper"]:
                notes.append("some chains deeper than 8 steps")
            out.append(f"  reached from {', '.join(ids)} ({', '.join(notes)})")
        # A new call to an interface method lands on it and on its implementation, and on each overload the
        # arguments fit: one line per method name, with every place (#18561 wrote each new call four times).
        fresh: dict[str, list[dict]] = {}
        for c in b.get("callees", []):
            if c.get("new"):
                fresh.setdefault(_method_name(c["name"]), []).append(c)
            elif c.get("removed_target"):
                out.append(f"  -> calls {c['name']}, which this PR removes")
        for name, group in fresh.items():
            line = (f"  -> now calls {group[0]['name']} {where(group[0]['path'])}:{group[0]['line']}" if len(group) == 1
                    else f"  -> now calls {name}: {_places(group, where)}")
            # A sweeping change (one check swapped for another in 19 methods) says it once in full.
            out.append(line if line not in said else f"  -> now calls {name} (as above)")
            said.add(line)
        if b.get("lost_calls"):
            line = f"  no longer calls: {', '.join(b['lost_calls'])}"
            out.append(line if line not in said else line + " (as above)")
            said.add(line)
        out += _behaviour_lines(b.get("behaviour"))
        lines = _diff_lines(b.get("diff") or [])
        same = tuple(re.sub(r"@@ \d+", "@@", x) for x in lines)
        if lines and same in seen_diffs:
            at = next((x.strip()[3:] for x in lines if x.strip().startswith("@@ ")), "")
            out.append(f"    the same changed lines as {seen_diffs[same]} (here at line {at})")
        else:
            out += lines
            if lines:
                seen_diffs[same] = b["qual"]
        out.append("")

    if trees:
        out += ["ENTRY POINTS, each with the calls down to the changed methods it reaches.",
                "-> X file:N: the method above calls X on line N of file.", ""]
        for eid, tree in trees:
            top = tree["node"]
            if top["name"] == "(top level)":
                out.append(f"{eid} top-level code in {where(top['path'])}")
            else:
                start = tree["label"] or ("public API" if tree.get("public") else "not called in this repository")
                out.append(f"{eid} {start}: {top['name']} "
                           f"{where(top['path'])}:{top['line']}{_mark(top, boxes)}")
            if tree.get("evidence"):
                out.append(f"  ({' '.join(tree['evidence'])})")
            if (tree["label"] or "").startswith("interceptor:"):
                for reg in model.get("registrations") or []:
                    out.append(f"  registered in {reg['name']} {where(reg['path'])}:{reg['line']}:")
                    out += [f"    {line}" for line in reg["code"]]
            _walk(tree["kids"], 1, out, where, boxes)
            out.append("")

    others = model.get("other_changes") or []
    if others:
        out += ["OTHER CHANGES: changed lines outside the methods above, and in files prmap does not read.", ""]
        for o in others:
            what = {"added": "new file", "deleted": "removed file", "modified": "changed"}[o["status"]]
            out.append(f"{o['path']} ({what}{'' if o['parsed'] else ', not read by prmap'})")
            for h in o["hunks"]:
                out.append(f"  @@ -{h['old']} +{h['new']}")
                out += [f"  {line}" for line in h["lines"]]
            out += _mention_lines(model, [n for n, m in (model.get("removed_mentions") or {}).items()
                                          if m["kind"] in ("constant", "class") and _from_file(n, m, o)], where, said)
            ret = o.get("returned_by")
            if ret:
                out.append(f"  {ret['class']}'s fields changed, so routes that return it may send something different"
                           " (found by their declared return type; one returning it inside an untyped result is not):")
                out += [f"    {r['label']}: {r['name']} {where(r['path'])}:{r['line']}" for r in ret["routes"]]
                if ret["more"]:
                    out.append(f"    and {ret['more']} more")
            if o["more"]:
                out.append(f"  … {o['more']} more changed lines")
        out.append("")

    tests_changed = [b for b in changed if b["test"]]
    if tests_changed:
        out.append(f"TESTS touched: {len(tests_changed)}")
        by_file: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for b in tests_changed:
            by_file[where(b["path"])][{"added": "new", "modified": "changed", "deleted": "removed"}[b["status"]]].append(
                b["name"] if b["name"] != "(top level)" else b["qual"])
        for f, kinds in by_file.items():
            out.append(f"  {f}: " + "; ".join(f"{k} {', '.join(v)}" for k, v in kinds.items()))
        out.append("")
    off = model.get("off_map") or []
    if off:
        out.append(f"Files changed but not mapped: {', '.join(o['path'] for o in off[:20])}"
                   + (f" and {len(off) - 20} more" if len(off) > 20 else ""))
        out.append("")
    out += _review_lines(model.get("review"), boxes)
    shortened = sorted((n, p) for p, n in short.items() if n != p)
    if shortened:
        out.append("Files named above, by folder:")
        folders: dict[str, list[str]] = defaultdict(list)
        for n, p in shortened:
            folders[p[:len(p) - len(n)]].append(n)
        out.extend(f"  {d}: {', '.join(ns)}" for d, ns in sorted(folders.items()))
    return "\n".join(out).rstrip() + "\n"


def _mention_lines(model: dict, names: list[str], where, said: set) -> list[str]:
    """Whether anything at the head still mentions a removed name (side_effects.py searched every file), once
    per name: an interface, its implementation and its controller all lose the same one."""
    out = []
    for n in dict.fromkeys(names):
        m = (model.get("removed_mentions") or {}).get(n)
        if m is None or ("mention:" + n) in said:
            continue
        said.add("mention:" + n)
        if not m["places"]:
            out.append(f"  no file at the head mentions {n} (searched with git grep, every file)")
        else:
            out.append(f"  {n} is still mentioned at: "
                       + ", ".join(f"{where(p['path'])}:{p['line']}" for p in m["places"])
                       + (" and more" if len(m["places"]) >= 5 else ""))
    return out


def _from_file(name: str, m: dict, o: dict) -> bool:
    """A removed constant comes from a line this file lost; a removed class is the file itself."""
    if m["kind"] == "class":
        return o["status"] == "deleted" and o["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0] == name
    return any(line.startswith("-") and name in line for h in o["hunks"] for line in h["lines"])


def _method_name(qual: str) -> str:
    """OrderService.place #2 -> place"""
    return re.sub(r"\s*#\d+$", "", qual).rsplit(".", 1)[-1]


def _places(group: list[dict], where) -> str:
    """Foo.java:60, :62, FooImpl.java:202: each file once, its lines after it."""
    by_file: dict[str, list[int]] = {}
    for c in group:
        by_file.setdefault(where(c["path"]), []).append(c["line"])
    return ", ".join(f"{f}:{lines[0]}" + "".join(f", :{n}" for n in lines[1:]) for f, lines in by_file.items())


def _key(node: dict) -> tuple:
    return (node["path"], node.get("name") or node["qual"], node["line"])


def _trees(boxes: list[dict]) -> tuple[list[tuple[str, dict]], dict]:
    """Every chain from every changed method, merged into one tree per entry point: routes first, then
    methods nothing calls. Returns the trees with their ids (E1, E2, …) and a map from entry point to id."""
    roots: dict = {}
    for b in boxes:
        for e in (b.get("reach") or {}).get("ends") or []:
            steps = e["steps"]
            kids = roots.setdefault(_key(steps[0]), {"label": e["label"], "node": steps[0], "kids": {},
                                                     "evidence": e.get("evidence") or [],
                                                     "public": e.get("public")})["kids"]
            for i, st in enumerate(steps):
                nxt = steps[i + 1] if i + 1 < len(steps) else {"name": b["qual"], "path": b["path"], "line": b["line"]}
                # A step a literal flag rules out toward one changed method may be sure toward another: keep the two
                # apart, so the doubt stays on the chain it belongs to.
                kids = kids.setdefault((_key(nxt), st["call_line"], bool(st.get("branch"))),
                                       {"node": nxt, "from": st, "kids": {}})["kids"]
    order = sorted(roots.items(), key=lambda kv: (kv[1]["label"] is None, kv[1]["label"] or "", kv[0]))
    trees = [(f"E{i}", tree) for i, (_, tree) in enumerate(order, 1)]
    return trees, {k: f"E{i}" for i, (k, _) in enumerate(order, 1)}


def _mark(node: dict, boxes: list[dict]) -> str:
    for b in boxes:
        if b["status"] in ("added", "modified") and b["path"] == node["path"] and b["line"] == node["line"]:
            return "  [NEW]" if b["status"] == "added" else "  [CHANGED]"
    return ""


def _walk(kids: dict, depth: int, out: list[str], where, boxes: list[dict]):
    for (_, line, _), child in sorted(kids.items(), key=lambda kv: (kv[0][1], kv[0][2], kv[0][0])):
        st, n = child["from"], child["node"]
        guess = ("" if st["sure"] else f" (likely not taken: {st['why']})" if st.get("branch")
                 else f" (inferred: {st.get('why') or 'matched by name only'})")
        out.append(f"{'  ' * depth}-> {n['name']} {where(st['path'])}:{line}{guess}{_mark(n, boxes)}")
        _walk(child["kids"], depth + 1, out, where, boxes)


def _diff_lines(rows: list) -> list[str]:
    """A method's diff as + and - lines with one line of context each side, its common indent removed:
    `@@ 120` gives the line number where each run of changes starts."""
    changed = [i for i, r in enumerate(rows) if r[0] in ("a", "d")]
    if not changed:
        return []
    near = {j for i in changed for j in (i - 1, i, i + 1)}
    keep = [r for i, r in enumerate(rows) if i in near and r[0] in ("a", "d", "c")]
    texts = [r[3] for r in keep if r[3].strip()]
    indent = min((len(t) - len(t.lstrip(" \t")) for t in texts), default=0)
    out, last, shown = [], None, 0
    for i, r in enumerate(rows):
        if i not in near or r[0] not in ("a", "d", "c"):
            continue
        if shown >= MAX_DIFF_LINES:
            out.append(f"    … {sum(1 for j in changed if j >= i)} more changed lines")
            break
        if last is None or i != last + 1:
            out.append(f"    @@ {r[2] or r[1]}")
        out.append(f"    {'+' if r[0] == 'a' else '-' if r[0] == 'd' else ' '} {r[3][indent:]}".rstrip())
        last, shown = i, shown + 1
    return out


BEHAVIOUR_WORDS = {"raises": ("now raises", "no longer raises"), "returns": ("now returns", "returned before"),
                   "writes": ("now writes", "no longer writes")}


def _behaviour_lines(bh: dict | None) -> list[str]:
    """What the method does differently, read from its old and new code."""
    out = []
    for key, (now, before) in BEHAVIOUR_WORDS.items():
        g = (bh or {}).get(key)
        if not g:
            continue
        out += [f"  {before}: {x}" for x in g["before"]] + [f"  {now}: {x}" for x in g["now"]]
    return out


def _review_lines(r: dict | None, boxes: list[dict]) -> list[str]:
    """What reviews recorded for this commit: answers to caller checks, claims checked, what a session read."""
    if not r:
        return []
    out = []
    order = {"problem": 0, "unclear": 1, "ok": 2}
    if r.get("checks"):
        out.append("CALLER CHECKS: one question per caller of a method whose behaviour changed, answered by "
                   + ", ".join(sorted({c.get("by") or "?" for c in r["checks"]})) + ".")
        for c in sorted(r["checks"], key=lambda c: (order.get(c["verdict"], 3), c["method"], c["path"], c["line"])):
            out.append(f"  {c['verdict']}: {c['caller']} {c['path']}:{c['line']} -> {c['method']}: {c['reason']}")
        out.append("")
    if r.get("claims"):
        out.append("REVIEW CLAIMS, checked against the call graph:")
        for c in r["claims"]:
            src = (c.get("comment") or {}).get("author") or c.get("by") or ""
            out.append(f"  {c['verdict']}: {c.get('quote') or c['kind'] + ' ' + c['a'] + (' ' + c['b'] if c.get('b') else '')}"
                       + (f" ({src})" if src else ""))
            out.append(f"    {c['evidence']}")
        out.append("")
    fs = r.get("findings")
    if fs and fs.get("items"):
        names = {b["id"]: b["qual"] for b in boxes}
        sm = fs.get("summary") or {}
        who = sm.get("reviewers") or sorted({f["reviewer"] for f in fs["items"]})
        out.append(f"REVIEW FINDINGS from {', '.join(who)}: {len(fs['items'])} comments, placed by file and line.")
        if len(who) > 1:
            out.append("  more than one commented on: " + (", ".join(names.get(k, k) for k in sm.get("both", [])) or "none"))
            for rv, ks in sorted((sm.get("only") or {}).items()):
                out.append(f"  only {rv} commented on: " + ", ".join(names.get(k, k) for k in ks))
        for u in sm.get("unflagged") or []:
            out.append(f"  no reviewer commented on {u['method']} ({u['why']})")
        out.append("")
    d = r.get("description")
    if d:
        code = [m["method"] for m in d.get("mentioned", []) if not m.get("test")]
        out.append(f"THE DESCRIPTION ({d.get('source', '')}) names {len(code)} of the {d.get('changed_code', 0)} changed "
                   "methods outside tests" + (": " + ", ".join(code[:10]) if code else "") + ".")
        for c in d.get("same_claims") or []:
            out.append(f"  it says: \"{c['quote']}\"")
            for a in c["against"][:6]:
                out.append(f"    against it: {a['method']} {'; '.join(a['what'])}")
            for x in (c.get("gets") or [])[:6] if not c["against"] else []:
                out.append(f"    a GET route reaches changed code: {x['route']} -> {x['method']}")
        out.append("")
    cov = r.get("coverage")
    if cov:
        changed = [b for b in boxes if b["status"] in ("added", "modified", "deleted") and not b["test"]]
        seen = sum(1 for b in changed if cov["boxes"].get(("-" if b["status"] == "deleted" else "")
                                                         + f"{b['path']}:{b['line']}"))
        opened = sum(1 for c in cov["callers"] if c["seen"] == "opened")
        out.append(f"WHAT THE REVIEW LOOKED AT, from {cov['source']}: {seen} of {len(changed)} changed methods seen; "
                   f"{opened} of {len(cov['callers'])} calls from outside the PR opened.")
        never = [c for c in cov["callers"] if c["seen"] is None]
        for c in never[:20]:
            out.append(f"  never seen: {c['caller']} {c['path']}:{c['line']} -> {c['method']}")
        if len(never) > 20:
            out.append(f"  and {len(never) - 20} more never seen")
        out.append("")
    return out
