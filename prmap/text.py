"""The map as plain text, for reading in a terminal or handing to an AI agent: each changed method and who calls
it, then each entry point once, with the calls from it down to every changed method it reaches. Every place is
a file:line; files are named by their last part, with the full paths listed once at the end.

Written to be short as well as complete: an agent re-reads it on every turn. A route that reaches ten changed
methods is written once, not under each of them (DolphinScheduler #18845: 43 KB as chains per method)."""

from __future__ import annotations

from collections import Counter, defaultdict

MAX_CALLERS = 40  # non-test callers listed per method; the rest are counted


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
           "<- X file:N: X calls the method above on line N of file. (probably): prmap guessed that link.",
           "BREAKS: the call no longer fits the new signature. E1, E2…: the entry points listed after the methods.",
           "Files are named by their last part; the full path of each is under \"Files named above\" at the end.",
           ""]
    warnings = [h for h in model.get("hints", []) if h["level"] in ("danger", "warn")]
    out += [f"! {h['text']}" for h in warnings] + ([""] if warnings else [])

    changed = sorted((b for b in boxes if b["status"] != "context"),
                     key=lambda b: (b["test"], b["status"] == "deleted", b["path"], b["line"]))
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
            mark = "" if c["confidence"] == "sure" else " (probably" + (f", through {c['via']}" if c.get("via") else "") + ")"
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
            out.append(f"  is itself an entry point: {r['entry']}")
        elif not b["callers"] and b["status"] != "deleted":
            out.append("  nothing in the repo calls it")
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
        for c in b.get("callees", []):
            if c.get("new"):
                out.append(f"  -> now calls {c['name']} {where(c['path'])}:{c['line']}")
            elif c.get("removed_target"):
                out.append(f"  -> calls {c['name']}, which this PR removes")
        if b.get("lost_calls"):
            out.append(f"  no longer calls: {', '.join(b['lost_calls'])}")
        out.append("")

    if trees:
        out += ["ENTRY POINTS, each with the calls down to the changed methods it reaches.",
                "-> X file:N: the method above calls X on line N of file.", ""]
        for eid, tree in trees:
            top = tree["node"]
            if top["name"] == "(top level)":
                out.append(f"{eid} top-level code in {where(top['path'])}")
            else:
                out.append(f"{eid} {tree['label'] or 'nothing in the repo calls'}: {top['name']} "
                           f"{where(top['path'])}:{top['line']}{_mark(top, boxes)}")
            _walk(tree["kids"], 1, out, where, boxes)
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
    shortened = sorted((n, p) for p, n in short.items() if n != p)
    if shortened:
        out.append("Files named above:")
        out.extend(f"  {n} = {p}" for n, p in shortened)
    return "\n".join(out).rstrip() + "\n"


def _key(node: dict) -> tuple:
    return (node["path"], node.get("name") or node["qual"], node["line"])


def _trees(boxes: list[dict]) -> tuple[list[tuple[str, dict]], dict]:
    """Every chain from every changed method, merged into one tree per entry point: routes first, then
    methods nothing calls. Returns the trees with their ids (E1, E2, …) and a map from entry point to id."""
    roots: dict = {}
    for b in boxes:
        for e in (b.get("reach") or {}).get("ends") or []:
            steps = e["steps"]
            kids = roots.setdefault(_key(steps[0]), {"label": e["label"], "node": steps[0], "kids": {}})["kids"]
            for i, st in enumerate(steps):
                nxt = steps[i + 1] if i + 1 < len(steps) else {"name": b["qual"], "path": b["path"], "line": b["line"]}
                kids = kids.setdefault((_key(nxt), st["call_line"]), {"node": nxt, "from": st, "kids": {}})["kids"]
    order = sorted(roots.items(), key=lambda kv: (kv[1]["label"] is None, kv[1]["label"] or "", kv[0]))
    trees = [(f"E{i}", tree) for i, (_, tree) in enumerate(order, 1)]
    return trees, {k: f"E{i}" for i, (k, _) in enumerate(order, 1)}


def _mark(node: dict, boxes: list[dict]) -> str:
    for b in boxes:
        if b["status"] in ("added", "modified") and b["path"] == node["path"] and b["line"] == node["line"]:
            return "  [NEW]" if b["status"] == "added" else "  [CHANGED]"
    return ""


def _walk(kids: dict, depth: int, out: list[str], where, boxes: list[dict]):
    for (_, line), child in sorted(kids.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        st, n = child["from"], child["node"]
        guess = "" if st["sure"] else " (probably" + (f", through {st['via']}" if st.get("via") else "") + ")"
        out.append(f"{'  ' * depth}-> {n['name']} {where(st['path'])}:{line}{guess}{_mark(n, boxes)}")
        _walk(child["kids"], depth + 1, out, where, boxes)
