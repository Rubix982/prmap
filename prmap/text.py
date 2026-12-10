"""The map as plain text, for reading in a terminal or handing to an AI agent: each changed method, who calls
it, and the chains back to where outside code comes in. Every place is a path:line, so a reader can open it."""

from __future__ import annotations

MAX_CALLERS = 40  # non-test callers listed per method; the rest are counted
MAX_TESTS = 4     # test callers named per method


def as_text(model: dict) -> str:
    meta, boxes = model["meta"], model["boxes"]
    # Callers and chains name a file by its last part when no other file here shares it; the full paths
    # are listed once at the end. Java paths run to 120 characters, and a chain can name five of them.
    used = {c["path"] for b in boxes for c in b["callers"]} | {
        st["path"] for b in boxes for e in ((b.get("reach") or {}).get("ends") or []) for st in e["steps"]}
    names: dict[str, list[str]] = {}
    for path in used:
        names.setdefault(path.rsplit("/", 1)[-1], []).append(path)
    short = {p: (n if len(ps) == 1 else p) for n, ps in names.items() for p in ps}

    def at(path: str, line: int) -> str:
        return f"{short.get(path, path)}:{line}"

    def step(st: dict) -> str:
        return f"{st['name']} {at(st['path'], st['call_line'])}" + ("" if st["sure"] else " (probably)")

    by_id = {b["id"]: b for b in boxes}
    title = f"{meta.get('slug') or meta.get('repo_name', '')}#{meta['pr']}" if meta.get("pr") else meta.get("repo_name", "")
    out = [f"PR {title}: {meta.get('title', '')}".rstrip(": "),
           f"base {meta['base_sha'][:10]}, head {meta['head_sha'][:10]}",
           "Lines starting <- call the method above them, at that path:line. (probably) marks a link prmap",
           "guessed. BREAKS marks a call that no longer fits the new signature. Reached from: the routes, jobs",
           "and other entry points whose calls lead to the method, each chain read from the entry point down.",
           ""]
    for h in model.get("hints", []):
        if h["level"] in ("danger", "warn"):
            out.append(f"! {h['text']}")
    if any(h["level"] in ("danger", "warn") for h in model.get("hints", [])):
        out.append("")

    changed = [b for b in boxes if b["status"] != "context"]
    changed.sort(key=lambda b: (b["test"], b["status"] == "deleted", b["path"], b["line"]))
    tests_changed = [b for b in changed if b["test"]]
    for b in (b for b in changed if not b["test"]):
        word = {"added": "NEW", "modified": "CHANGED", "deleted": "REMOVED"}[b["status"]]
        out.append(f"{word} {b['qual']}  {b['sig']}  {b['path']}:{b['line']}-{b['end']}"
                   + (f"  (+{b['plus']} -{b['minus']})" if b["status"] != "deleted" else ""))
        if b.get("old_sig"):
            out.append(f"  was {b['old_sig']}")
        if b.get("note"):
            out.append(f"  {b['note']}")
        live = [c for c in b["callers"] if not c["test"]]
        tests = [c for c in b["callers"] if c["test"]]
        for c in live[:MAX_CALLERS]:
            via = f" through {c['via']}" if c.get("via") else ""
            mark = "" if c["confidence"] == "sure" else " (probably)"
            fit = f"  BREAKS: {c['fit_reason']}" if c.get("fit") == "breaks" else ""
            inside = "  [changed in this PR]" if c["touched"] else ""
            out.append(f"  <- {c['name']} {at(c['path'], c['line'])}{mark}{via}{fit}{inside}")
        hidden = b.get("caller_total", len(b["callers"])) - len(b["callers"])
        if len(live) > MAX_CALLERS or hidden > 0:
            out.append(f"  <- and {len(live) - MAX_CALLERS + hidden if len(live) > MAX_CALLERS else hidden} more")
        if tests:
            names = ", ".join(f"{c['name']} {at(c['path'], c['line'])}" for c in tests[:MAX_TESTS])
            out.append(f"  tests calling it: {len(tests)} ({names}{', …' if len(tests) > MAX_TESTS else ''})")
        r = b.get("reach")
        if r and r.get("entry"):
            out.append(f"  is itself an entry point: {r['entry']}")
        elif not b["callers"] and b["status"] != "deleted":
            out.append("  nothing in the repo calls it")
        if r and r["ends"]:
            routes = [e for e in r["ends"] if e["label"]]
            head = (f"  reached from ({r['entries']} entry point{'s' if r['entries'] != 1 else ''}, "
                    f"{r['methods']} method{'s' if r['methods'] != 1 else ''} on the way" + (f"; {r['tests']} test{'s' if r['tests'] != 1 else ''} not followed" if r["tests"] else "")
                    + ("; stopped deeper than 8 steps" if r["deeper"] else "") + "):")
            out.append(head)
            for e in r["ends"]:
                top = e["steps"][0]
                if not e["label"] and top["name"] == "(top level)":  # code that runs when its file loads
                    rest = e["steps"][1:]
                    out.append(f"    top-level code at {at(top['path'], top['call_line'])}"
                               + (" (probably)" if not top["sure"] else "")
                               + (": " + " > ".join(step(st) for st in rest) if rest else ""))
                    continue
                where = e["label"] or "nothing in the repo calls"
                out.append(f"    {where}: " + " > ".join(step(st) for st in e["steps"]))
            more = [f"{r['more_entries']} more entry points"] if r["more_entries"] else []
            more += [f"{r['more_roots']} more methods nothing calls"] if r["more_roots"] else []
            if more:
                out.append("    and " + ", ".join(more))
            if not routes and r["entries"] == 0:
                out.append("    (no route, job or main found on the way)")
        callees = [c for c in b.get("callees", []) if c.get("new") or c.get("removed_target")]
        for c in callees:
            out.append(f"  -> now calls {c['name']} {c['path']}:{c['line']}" if c.get("new")
                       else f"  -> calls {c['name']}, which this PR removes")
        if b.get("lost_calls"):
            out.append(f"  no longer calls: {', '.join(b['lost_calls'])}")
        out.append("")
    if tests_changed:
        out.append(f"TESTS touched: {len(tests_changed)}")
        for b in tests_changed:
            word = {"added": "new", "modified": "changed", "deleted": "removed"}[b["status"]]
            out.append(f"  {word} {b['qual']} {b['path']}:{b['line']}")
        out.append("")
    off = model.get("off_map") or []
    if off:
        out.append(f"Files changed but not mapped: {len(off)}")
        out.append("")
    shortened = sorted((n, p) for p, n in short.items() if n != p)
    if shortened:
        out.append("Files named above:")
        out.extend(f"  {n} = {p}" for n, p in shortened)
    return "\n".join(out).rstrip() + "\n"
