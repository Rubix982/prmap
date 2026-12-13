"""Split a large change into a stack of smaller PRs along the call graph: `prmap split`.

Each part is a set of whole files. A file goes after every file whose changed code it needs: a call to a method
the change adds or whose signature it changes, and, for a removed method, the files that stop calling it. Files
that need each other stay in one part. The cuts are placed where the fewest calls between changed methods cross
them, with as few parts as the size limit allows, so each part can be reviewed, and merged, on top of the ones
before it. A file prmap does not read (configuration, SQL, documentation) goes with the code file of the same
name, else with the first part that changes its folder.

Nothing is changed: the plan is printed, with the git commands that would build the stack."""

from __future__ import annotations

import argparse
import posixpath
import sys
from collections import defaultdict
from pathlib import Path

from . import gitio

DEFAULT_SIZE = 400  # changed lines per part


def changes_of(repo: Path, base: str, head: str) -> list[gitio.FileChange]:
    return gitio.changed_files(repo, base, head)


def changes_from_model(model: dict) -> list[gitio.FileChange]:
    """The changed files as the map knows them, for a map without its repository: only files with methods,
    their lines counted from the methods' changed lines."""
    out: dict[str, gitio.FileChange] = {}
    for b in model["boxes"]:
        if b["status"] in ("added", "modified", "deleted"):
            c = out.setdefault(b["path"], gitio.FileChange(b["path"], b["path"]))
            c.added += b.get("plus") or 0
            c.deleted += b.get("minus") or 0
    return list(out.values())


def plan(model: dict, changes: list[gitio.FileChange], size: int = DEFAULT_SIZE) -> dict:
    """{parts: [{files, lines, needs}], groups_kept: [...], total, size}."""
    key_of: dict[str, str] = {}  # any path a box may carry -> the file's key (its path at the head, else base)
    lines: dict[str, int] = {}
    change_of: dict[str, gitio.FileChange] = {}
    for c in changes:
        k = c.path
        change_of[k] = c
        lines[k] = c.added + c.deleted
        for p in (c.old_path, c.new_path):
            if p:
                key_of[p] = k
    boxes = [b for b in model["boxes"] if b["status"] in ("added", "modified", "deleted")]
    by_id = {b["id"]: b for b in model["boxes"]}

    def file_of(b: dict) -> str | None:
        return key_of.get(b["path"])

    # needs[a][b] = the calls by which file a needs file b; hard when a cannot work without b's change.
    needs: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for b in boxes:
        fb = file_of(b)
        if fb is None or b["status"] == "deleted":
            continue
        hard = b["status"] == "added" or b.get("sig_changed")
        for c in b["callers"]:
            cb = by_id.get(c["id"]) if c.get("id") else None
            if cb is None or cb["status"] not in ("added", "modified"):
                continue
            fc = file_of(cb)
            if fc and fc != fb:
                needs[fc][fb].append({"caller": cb["qual"], "method": b["qual"], "place": f"{c['path']}:{c['line']}",
                                      "hard": bool(hard), "why": "new" if b["status"] == "added" else
                                      "new signature" if b.get("sig_changed") else "changed"})
    lost_by: dict[str, list[dict]] = defaultdict(list)  # a method's name -> the changed boxes that stop calling it
    for b in boxes:
        for name in b.get("lost_calls") or []:
            lost_by[name.rsplit(".", 1)[-1]].append(b)
    for b in boxes:
        if b["status"] != "deleted":
            continue
        fb = file_of(b)
        for cb in lost_by.get(b["name"], []):
            fc = file_of(cb)
            if fb and fc and fc != fb:
                # The removal has to wait for the code that stops calling it.
                needs[fb][fc].append({"caller": b["qual"], "method": cb["qual"], "place": f"{cb['path']}:{cb['line']}",
                                      "hard": True, "why": "stops calling the removed method"})

    test_files = {f for f in {file_of(b) for b in boxes} if f and all(b["test"] for b in boxes if file_of(b) == f)}
    code_files = sorted({file_of(b) for b in boxes if file_of(b)} - test_files)
    groups = _cycles(code_files, needs)
    order = _order(groups, needs)
    seq = [groups[i] for i in order]
    pos = {f: i for i, g in enumerate(seq) for f in g}
    g_lines = [sum(lines.get(f, 0) for f in g) for g in seq]

    # cross[k]: calls between changed methods that a cut before group k would leave between two parts.
    cross = [0] * (len(seq) + 1)
    for a, deps in needs.items():
        for b, calls in deps.items():
            if a in pos and b in pos and pos[b] < pos[a]:
                for k in range(pos[b] + 1, pos[a] + 1):
                    cross[k] += len(calls)
    cuts = _cuts(g_lines, cross, size)

    part_of_group = {}
    for p, (i, j) in enumerate(cuts):
        for gi in range(i, j):
            part_of_group[gi] = p
    part_files: list[list[str]] = [[f for gi in range(i, j) for f in sorted(seq[gi])] for i, j in cuts] or [[]]
    part_of = {f: part_of_group[pos[f]] for f in code_files}
    stems = {_stem(f): part_of[f] for f in code_files}
    placed_by: dict[str, str] = {}
    # A test goes with the last part whose code it calls, so no part lands without its tests.
    for f in sorted(test_files):
        used = [part_of[d] for d in needs.get(f, {}) if d in part_of]
        if used:
            p, how = max(used), "with the code it tests"
        else:
            p, how = _near(f, code_files, part_of, stems, len(part_files) - 1)
        part_files[p].append(f)
        placed_by[f] = how
    # Files prmap does not read go with the code file of the same name, else the first part that changes
    # their folder, else the first part.
    for f in sorted(set(change_of) - set(code_files) - test_files):
        p, how = _near(f, code_files, part_of, stems, 0)
        part_files[p].append(f)
        placed_by[f] = how

    parts = []
    where = {f: p for p, fs in enumerate(part_files) for f in fs}
    for p, fs in enumerate(part_files):
        need = []
        for f in fs:
            for dep, calls in needs.get(f, {}).items():
                if where.get(dep, p) < p:
                    need += [{**c, "part": where[dep] + 1} for c in calls]
        parts.append({"files": [{"path": f, "lines": lines.get(f, 0), "change": _what(f, change_of[f], boxes, key_of),
                                 "placed_by": placed_by.get(f)} for f in fs],
                      "lines": sum(lines.get(f, 0) for f in fs), "needs": need})
    kept = [sorted(g) for g in groups if len(g) > 1]
    return {"parts": parts, "kept_together": kept, "total": sum(lines.values()), "size": size,
            "code_lines": sum(g_lines), "files": len(change_of)}


def _stem(path: str) -> str:
    """A file's name without its extension or test marks: FooTest.java, test_foo.py, foo.spec.ts -> foo."""
    name = posixpath.basename(path).split(".", 1)[0]
    for mark in ("Tests", "Test", "_test", "_spec", "Spec", "IT"):
        if name.endswith(mark) and len(name) > len(mark):
            name = name[: -len(mark)]
            break
    if name.startswith("test_"):
        name = name[5:]
    return name.lower()


def _near(f: str, code_files: list[str], part_of: dict, stems: dict, default: int) -> tuple[int, str]:
    """The part a file prmap draws no calls for goes in: with a code file of the same name (FooTest with Foo or
    FooImpl), else with the first part that changes its folder, else `default`."""
    stem = _stem(f)
    same = [p for s, p in stems.items() if s == stem or s == stem + "impl"]
    if same:
        return min(same), "same name as a code file"
    folder = posixpath.dirname(f).replace("/test/", "/main/")
    near = [part_of[c] for c in code_files if posixpath.dirname(c) == folder]
    if near:
        return min(near), "same folder"
    return default, "no code file near it"


def _what(path: str, c: gitio.FileChange, boxes: list[dict], key_of: dict) -> str:
    verbs = {"added": "adds", "modified": "changes", "deleted": "removes"}
    mine = [b for b in boxes if key_of.get(b["path"]) == path]
    said = []
    for st, verb in verbs.items():
        names = [b["qual"] for b in mine if b["status"] == st]
        if names:
            said.append(f"{verb} {', '.join(names[:3])}" + (f" and {len(names) - 3} more" if len(names) > 3 else ""))
    head = ("new file; " if c.old_path is None else "removed; " if c.new_path is None else
            f"renamed from {c.old_path}; " if c.old_path != c.new_path else "")
    return head + ("; ".join(said) if said else "no method changes")


def _cycles(nodes: list[str], needs: dict) -> list[frozenset]:
    """Files that need each other, directly or round a loop, as one group (Tarjan's strongly connected
    components, iteratively)."""
    index, low, on, stack, out = {}, {}, set(), [], []
    counter = [0]
    for root in nodes:
        if root in index:
            continue
        work = [(root, iter(sorted(n for n in needs.get(root, {}) if n in set(nodes))))]
        index[root] = low[root] = counter[0]
        counter[0] += 1
        stack.append(root)
        on.add(root)
        while work:
            v, it = work[-1]
            nxt = next(it, None)
            if nxt is not None:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter[0]
                    counter[0] += 1
                    stack.append(nxt)
                    on.add(nxt)
                    work.append((nxt, iter(sorted(n for n in needs.get(nxt, {}) if n in set(nodes)))))
                elif nxt in on:
                    low[v] = min(low[v], index[nxt])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                comp = set()
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.add(w)
                    if w == v:
                        break
                out.append(frozenset(comp))
    return out


def _order(groups: list[frozenset], needs: dict) -> list[int]:
    """Groups with what they need first; among those ready, the one sharing a folder with the last placed, then
    by path, so a folder's files stay together."""
    gi = {f: i for i, g in enumerate(groups) for f in g}
    deps = {i: {gi[d] for f in g for d in needs.get(f, {}) if d in gi and gi[d] != i} for i, g in enumerate(groups)}
    done, out, last = set(), [], ""
    while len(out) < len(groups):
        ready = [i for i in range(len(groups)) if i not in done and deps[i] <= done]
        if not ready:  # cannot happen after _cycles; keep going rather than loop
            ready = [i for i in range(len(groups)) if i not in done]
        name = {i: min(groups[i]) for i in ready}
        pick = min(ready, key=lambda i: (posixpath.dirname(name[i]) != posixpath.dirname(last), name[i]))
        out.append(pick)
        done.add(pick)
        last = name[pick]
    return out


def _cuts(g_lines: list[int], cross: list[int], size: int) -> list[tuple[int, int]]:
    """Parts as (first group, after last group): as few parts as fit `size` lines each (a group larger than that
    is a part alone), and among those, the cuts that leave the fewest calls between parts."""
    n = len(g_lines)
    if n == 0:
        return []
    best: list[tuple[int, int] | None] = [None] * (n + 1)
    back = [0] * (n + 1)
    best[0] = (0, 0)
    pre = [0]
    for x in g_lines:
        pre.append(pre[-1] + x)
    for j in range(1, n + 1):
        for i in range(j - 1, -1, -1):
            if pre[j] - pre[i] > size and j - i > 1:
                break
            if best[i] is None:
                continue
            cand = (best[i][0] + 1, best[i][1] + (cross[i] if i > 0 else 0))
            if best[j] is None or cand < best[j]:
                best[j], back[j] = cand, i
    out, j = [], n
    while j > 0:
        out.append((back[j], j))
        j = back[j]
    return out[::-1]


def plan_text(model: dict, p: dict, base: str, head: str) -> str:
    parts = p["parts"]
    out = [f"prmap split: {p['total']:,} changed lines in {p['files']} files; parts of up to {p['size']} lines of "
           "code, each with its tests and needing only the parts before it."]
    paths = [f["path"] for part in parts for f in part["files"]]
    dirs = [posixpath.dirname(x) for x in paths]
    common = posixpath.commonpath(dirs) if dirs and all(dirs) else ""
    cut = len(common) + 1 if common else 0
    if common:
        out.append(f"Paths below are under {common}/.")
    if len(parts) <= 1:
        out.append(f"Its {p['code_lines']:,} changed lines of code fit in one part: no split needed at this size."
                   if p["code_lines"] <= p["size"] else
                   "It cannot be cut: its files all need each other's changes.")
    for i, part in enumerate(parts, 1):
        if len(parts) <= 1:
            break
        hard = sum(1 for c in part["needs"] if c["hard"])
        out += ["", f"Part {i} ({part['lines']:,} lines, {len(part['files'])} files)"
                + (": needs nothing from the other parts" if not part["needs"] else
                   f": needs {', '.join('part ' + str(k) for k in sorted({c['part'] for c in part['needs']}))} "
                   f"for {len(part['needs'])} calls ({hard} to new or re-signed methods)")]
        for f in part["files"]:
            note = f"  [{f['placed_by']}]" if f["placed_by"] else ""
            out.append(f"  {f['path'][cut:]} ({f['lines']} lines): {f['change']}{note}")
        shown = sorted(part["needs"], key=lambda c: not c["hard"])[:6]
        for c in shown:
            out.append(f"    calls into part {c['part']}: {c['caller']} -> {c['method']} ({c['why']}) at {c['place'][cut:]}")
        if len(part["needs"]) > 6:
            out.append(f"    and {len(part['needs']) - 6} more calls into earlier parts")
    if p["kept_together"]:
        out += ["", "Kept in one part because they need each other's changes:"]
        out += [f"  {', '.join(g)}" for g in p["kept_together"][:10]]
    if len(parts) > 1:
        alone = [i for i, part in enumerate(parts, 1) if not part["needs"]]
        if len(alone) == len(parts):
            out += ["", "No part needs another, so they can be opened side by side, each against the base, "
                        "instead of as a stack."]
        out += ["", "To build the parts (prmap runs none of this):"]
        for i, part in enumerate(parts, 1):
            prev = base if i == 1 or len(alone) == len(parts) else f"split-{i - 1}"
            keep = [f["path"] for f in part["files"] if not f["change"].startswith("removed")]
            gone = [f["path"] for f in part["files"] if f["change"].startswith("removed")]
            gone += [f["change"].split("renamed from ", 1)[1].split(";", 1)[0] for f in part["files"]
                     if f["change"].startswith("renamed from ")]
            cmd = [f"git switch -c split-{i} {prev}"]
            if keep:
                cmd.append(f"git checkout {head[:12]} -- " + " ".join(keep))
            if gone:
                cmd.append("git rm -q -- " + " ".join(gone))
            cmd.append(f'git commit -m "Part {i} of {len(parts)}"')
            out.append("  " + " && ".join(cmd))
    out += ["", "Calls by reflection, through a stored function value or from configuration are not seen, so build "
                "and test each part before opening it."]
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="prmap split",
        description="Propose a stack of smaller PRs for a large change, cut along the call graph: each part needs "
                    "only the parts before it, and the cuts cross as few calls as they can. Prints the plan and "
                    "the git commands to build it; changes nothing.")
    ap.add_argument("target", nargs="?", help="PR number or GitHub PR URL (optional)")
    ap.add_argument("--repo", type=Path, help="local clone to read from (default: current directory)")
    ap.add_argument("--base", help="base ref (default: the repo's default branch)")
    ap.add_argument("--head", help="head ref (default: HEAD)")
    ap.add_argument("--size", type=int, default=DEFAULT_SIZE, help=f"changed lines per part (default {DEFAULT_SIZE})")
    args = ap.parse_args(argv)
    from .cli import build
    try:
        model, raw = build(args.target, args.repo, args.base, args.head)
        meta = model["meta"]
        changes = changes_of(raw["repo"], meta["base_sha"], meta["head_sha"])
    except gitio.GitError as e:
        print(f"prmap: {e}", file=sys.stderr)
        return 1
    p = plan(model, changes, args.size)
    sys.stdout.write(plan_text(model, p, meta["base_sha"][:12], meta["head_sha"]))
    return 0
