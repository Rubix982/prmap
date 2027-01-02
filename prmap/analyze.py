"""Turn a git range into the map model: touched methods, their callers, components, hints."""

from __future__ import annotations

import posixpath
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from . import gitio
from .highlight import highlight
from .imports import Imported, RepoLayout, parse_imports
from .java import JavaNames, plain, unmarked
from .langs import FAMILY, extract, extract_full, lang_for
from .model import Def
from .resolve import (_drop_receiver, build_index, evidence_for_removed, implementations, is_test_path, may_be_inherited,
                      pretty, sole_implementation)
from .syntax import fit
from . import side_effects, unused
from .behaviour import can_now, diff as behaviour_diff, exception_name
from .entry import entry_of, evidence
from .trace import reach
from .typer import Typer

SKIP_DIRS = {
    "node_modules", "vendor", "third_party", "third-party", "dist", "build", ".venv", "venv",
    "site-packages", "__pycache__", ".git", "target", "out", "coverage", ".next", ".nuxt",
    "bower_components", ".tox", ".mypy_cache", "generated", "__generated__",
}
MAX_FILE_BYTES = 1_000_000
MAX_DIFF_ROWS = 400
CONTEXT_LINES = 30  # around a method whose file is not carried whole (see FULL_FILES_BUDGET)
FULL_FILES_BUDGET = 1_500_000  # bytes of code: changed files carried whole, smallest first, up to this
MAX_CONTEXT_BOXES = 300  # outside callers drawn in total; the rest are listed in the side panel
OTHER_LINES_PER_FILE = 40  # changed lines kept per file outside methods (see other_changes)
OTHER_LINES_TOTAL = 400
OTHER_FILE_BYTES = 200_000  # a file prmap does not parse is diffed only below this size
NOT_DIFFED = (".md", ".rst", ".txt", ".adoc", ".lock", ".svg", ".min.js", ".map", ".snap")


def skip_path(path: str) -> bool:
    parts = path.split("/")
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    return name.endswith((".min.js", ".bundle.js")) or name.endswith(".d.ts")


# ---------------------------------------------------------------- model pieces


@dataclass
class Box:
    id: str
    d: Def  # head def, or base def when removed
    status: str  # added | modified | deleted | context
    old: Def | None = None
    note: str = ""
    callers: dict[str, dict] = field(default_factory=dict)  # caller key -> info
    callees: dict[str, dict] = field(default_factory=dict)
    component: str = ""
    gained: set = field(default_factory=set)  # names this change starts calling
    lost: list = field(default_factory=list)  # names it no longer calls


# ---------------------------------------------------------------- diffs


def file_lines(src: bytes) -> list[str]:
    lines = src.decode("utf-8", "replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def context_rows(d: Def, lines: list[str] | None, hl: dict | None, other: Def | None,
                 other_lines: list[str] | None, new_side: bool) -> tuple[list, list]:
    """Up to CONTEXT_LINES lines of the file above and below a method, as rows like the diff's.

    They are numbered on the method's side. The other side's number is given while the two versions
    still match line for line, counting out from the method's own first and last lines; past the first
    difference it is left out rather than guessed."""
    if not lines:
        return [], []
    spans = hl or {}

    def walk(start: int, other_start: int | None, step: int) -> list:
        rows, matching = [], other_start is not None and bool(other_lines)
        for k in range(1, CONTEXT_LINES + 1):
            n = start + step * k
            if n < 1 or n > len(lines):
                break
            text = lines[n - 1]
            o = None
            if matching:
                on = other_start + step * k
                if 1 <= on <= len(other_lines) and other_lines[on - 1] == text:
                    o = on
                else:
                    matching = False
            here, there = (n, o) if new_side else (o, n)
            rows.append(["x", there, here, text, spans.get(n) or []])
        return rows

    before = walk(d.start, other.start if other else None, -1)
    before.reverse()
    after = walk(d.end, other.end if other else None, 1)
    return before, after


def matching_run(lines: list[str], other: list[str], start: int, other_start: int, step: int) -> int:
    """How many lines, going out from a method's first (step -1) or last (step 1) line, read the same in
    both versions of the file: within that run the other version's line numbers are known."""
    k = 0
    while True:
        n, o = start + step * (k + 1), other_start + step * (k + 1)
        if not (1 <= n <= len(lines) and 1 <= o <= len(other)) or lines[n - 1] != other[o - 1]:
            return k
        k += 1


def diff_rows(old: Def | None, new: Def | None, hl_old: dict | None = None,
              hl_new: dict | None = None) -> tuple[list, int, int]:
    a = old.text.split("\n") if old else []
    b = new.text.split("\n") if new else []
    a0 = old.start if old else 0
    b0 = new.start if new else 0
    rows: list = []
    plus = minus = 0
    sm = SequenceMatcher(None, a, b, autojunk=False)
    groups = list(sm.get_grouped_opcodes(3)) if (a and b) else [sm.get_opcodes()]
    for gi, group in enumerate(groups):
        if gi > 0:
            rows.append(["h", None, None, "…"])
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for k in range(i2 - i1):
                    rows.append(["c", a0 + i1 + k, b0 + j1 + k, a[i1 + k]])
            if tag in ("replace", "delete"):
                for k in range(i1, i2):
                    rows.append(["d", a0 + k, None, a[k]])
                    minus += 1
            if tag in ("replace", "insert"):
                for k in range(j1, j2):
                    rows.append(["a", None, b0 + k, b[k]])
                    plus += 1
    if len(rows) > MAX_DIFF_ROWS:
        extra = len(rows) - MAX_DIFF_ROWS
        rows = rows[:MAX_DIFF_ROWS] + [["h", None, None, f"… {extra} more lines"]]
    if hl_old is not None or hl_new is not None:
        for r in rows:
            kind, o, n = r[0], r[1], r[2]
            spans = (hl_new or {}).get(n) if kind in ("a", "c") else (hl_old or {}).get(o) if kind == "d" else None
            r.append(spans or [])
    return rows, plus, minus


def _body_without_name(d: Def) -> str:
    return d.text.replace(d.name, "\0", 1)


def pair_moves(added: list[Def], deleted: list[Def]) -> list[tuple[Def, Def]]:
    """Match removed and added defs whose bodies are near-identical: moves and renames."""
    if not added or not deleted:
        return []
    cross_file = len(added) * len(deleted) <= 6000
    scored = []
    for n in added:
        nb = _body_without_name(n)
        for o in deleted:
            if o.family != n.family or (not cross_file and o.path != n.path):
                continue
            if abs(len(o.text) - len(n.text)) > 0.3 * max(len(o.text), len(n.text), 1):
                continue
            sm = SequenceMatcher(None, _body_without_name(o), nb, autojunk=False)
            if sm.real_quick_ratio() < 0.8 or sm.quick_ratio() < 0.8:
                continue
            r = sm.ratio()
            if r >= 0.8:
                scored.append((r, n, o))
    scored.sort(key=lambda t: -t[0])
    used_n, used_o, pairs = set(), set(), []
    for _r, n, o in scored:
        if id(n) in used_n or id(o) in used_o:
            continue
        used_n.add(id(n))
        used_o.add(id(o))
        pairs.append((n, o))
    return pairs


def _params(d: Def) -> str:
    s = d.signature
    return s[len(d.name):] if s.startswith(d.name) else s


# ---------------------------------------------------------------- components


def _auto_depth(dirs: list[list[str]], limit: int) -> int:
    """Skip a prefix every path shares (src/, packages/app/src/, ...), then take the deepest
    grouping that still gives at most `limit` components."""
    common = 0
    while dirs and all(len(d) > common for d in dirs) and len({d[common] for d in dirs}) == 1:
        common += 1
    best = 1
    for dd in range(1, 9):  # Java packages sit deep: src/main/java/org/apache/x/api/service/impl
        if len({"/".join(d[: common + dd]) for d in dirs}) <= limit:
            best = dd
    return max(1, common + best)


MAX_COMPONENT_BOXES = 40
# A component that still holds this many changed methods across this many files, after splitting into
# subfolders, splits into its files: httpx is one flat folder, and #3927 changed 67 methods in 10 of its files.
SPLIT_BY_FILE_BOXES = 25
SPLIT_BY_FILE_FILES = 4


def assign_components(touched: dict[str, int], others: list[str], depth: int | None) -> dict[str, str]:
    """Map each file to a component (a folder). `touched` maps the files the PR changed to how
    many boxes each holds; `others` are files of outside callers."""

    def parts(p: str) -> list[str]:
        return p.split("/")[:-1]

    def key(p: str, k: int) -> str:
        return "/".join(parts(p)[:k]) or "(root)"

    auto = depth is None
    if auto:
        # The depth comes from the changed code, not its tests: src/main/java and src/test/java share only
        # `src`, and measuring from there stopped jackson at src/main/java/tools/jackson, one card for every
        # package. Test files are grouped at the same depth.
        code = [parts(p) for p in touched if not is_test_path(p)]
        depth = _auto_depth(code or [parts(p) for p in touched] or [parts(p) for p in others], 8)
    level = {p: depth for p in touched}
    # A crowded component splits into its subfolders (hono v5 put 855 boxes in `src`).
    for _ in range(8 if auto else 0):
        sizes: dict[str, int] = defaultdict(int)
        for p, n in touched.items():
            sizes[key(p, level[p])] += n
        deeper = [p for p in touched if sizes[key(p, level[p])] > MAX_COMPONENT_BOXES and len(parts(p)) > level[p]]
        if not deeper:
            break
        for p in deeper:
            level[p] += 1
    out = {p: key(p, level[p]) for p in touched}
    if auto:
        held: dict[str, list[str]] = defaultdict(list)
        for p in touched:
            held[out[p]].append(p)
        for c, ps in held.items():
            if sum(touched[p] for p in ps) > SPLIT_BY_FILE_BOXES and len(ps) >= SPLIT_BY_FILE_FILES:
                for p in ps:
                    out[p] = p  # the file is its own component; its folder keeps only outside callers

    homes = sorted({c for c in out.values() if c != "(root)" and c not in touched}, key=len, reverse=True)

    def home(p: str) -> str | None:
        d = "/".join(parts(p))
        if not d:
            return "(root)" if "(root)" in out.values() else None
        return next((h for h in homes if d == h or d.startswith(h + "/")), None)

    rest = [p for p in others if p not in out]
    # Outside callers join the touched component they live in; the rest are grouped coarser
    # and coarser until they fit in a handful of extra components.
    for k in range(depth, 0, -1):
        strays = {key(p, k) for p in rest if home(p) is None}
        if len(strays) <= 4 or k == 1:
            for p in rest:
                out[p] = home(p) or key(p, k)
            break
    return out


def rank_components(comps: list[str], edges: set[tuple[str, str]]) -> dict[str, int]:
    """Columns, left to right, so most calls point rightwards: callers left of callees."""
    out = defaultdict(set)
    for a, b in edges:
        if a != b:
            out[a].add(b)
    # Break cycles with a DFS; drop back edges.
    state: dict[str, int] = {}
    keep: dict[str, set] = defaultdict(set)

    def dfs(u: str):
        state[u] = 1
        for v in sorted(out[u]):
            if state.get(v) == 1:
                continue  # back edge
            keep[u].add(v)
            if v not in state:
                dfs(v)
        state[u] = 2

    sys.setrecursionlimit(max(1000, len(comps) * 4))
    for c in sorted(comps, key=lambda c: -len(out[c])):
        if c not in state:
            dfs(c)
    rank = {c: 0 for c in comps}
    changed = True
    guard = 0
    while changed and guard < len(comps) + 2:
        changed = False
        guard += 1
        for u in comps:
            for v in keep[u]:
                if rank[v] < rank[u] + 1:
                    rank[v] = rank[u] + 1
                    changed = True
    # Components with no calls at all go to the emptiest column.
    linked = {a for a, b in edges if a != b} | {b for a, b in edges if a != b}
    loners = [c for c in comps if c not in linked]
    for c in loners:
        rank.pop(c)
    ncols = max(rank.values(), default=-1) + 1
    for c in loners:
        counts = [sum(1 for v in rank.values() if v == k) for k in range(max(ncols, 1))]
        k = counts.index(min(counts)) if counts else 0
        rank[c] = k
    return rank


# ---------------------------------------------------------------- main entry


def other_changes(repo: Path, base: str, head: str, changes: list, boxes: list,
                  lines_base: dict, lines_head: dict) -> list[dict]:
    """Every changed line that no method's diff shows: fields, imports and constants in the files prmap
    parses, and the changes in files it does not parse (a MyBatis mapper's SQL, a YAML setting). With these
    and the methods' diffs, a reader has the whole change outside the tests without running git diff.
    Tests, docs and lock files are left out; each file keeps OTHER_LINES_PER_FILE lines at most."""
    head_ranges: dict[str, list] = defaultdict(list)
    base_ranges: dict[str, list] = defaultdict(list)
    for b in boxes:
        if b.status in ("added", "modified"):
            head_ranges[b.d.path].append((b.d.start, b.d.end))
        if b.status == "modified" and b.old is not None:
            base_ranges[b.old.path].append((b.old.start, b.old.end))
        if b.status == "deleted":
            base_ranges[b.d.path].append((b.d.start, b.d.end))

    def inside(ranges, line):
        return any(a <= line <= z for a, z in ranges)

    out, budget = [], OTHER_LINES_TOTAL
    with gitio.BlobReader(repo) as blobs:
        for c in changes:
            path = c.path
            if (c.binary or gitio.unusual(path) or is_test_path(path) or path.lower().endswith(NOT_DIFFED)
                    or skip_path(path) or budget <= 0):
                continue
            parsed = lang_for(path) is not None
            old_lines = lines_base.get(c.old_path) if parsed and c.old_path else None
            new_lines = lines_head.get(c.new_path) if parsed and c.new_path else None
            if old_lines is None and c.old_path:
                raw = blobs.read(base, c.old_path)
                old_lines = file_lines(raw) if raw is not None and len(raw) <= OTHER_FILE_BYTES else None
            if new_lines is None and c.new_path:
                raw = blobs.read(head, c.new_path)
                new_lines = file_lines(raw) if raw is not None and len(raw) <= OTHER_FILE_BYTES else None
            if (c.old_path and old_lines is None) or (c.new_path and new_lines is None):
                continue  # too large, or unreadable
            hunks, kept, total = [], 0, 0
            sm = SequenceMatcher(None, old_lines or [], new_lines or [], autojunk=False)
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag == "equal":
                    continue
                rows = [("-", i + 1, (old_lines or [])[i]) for i in range(i1, i2)
                        if not inside(base_ranges.get(c.old_path or "", []), i + 1)]
                rows += [("+", j + 1, (new_lines or [])[j]) for j in range(j1, j2)
                         if not inside(head_ranges.get(c.new_path or "", []), j + 1)]
                rows = [r for r in rows if r[2].strip()]  # a blank line added or dropped says nothing
                total += len(rows)
                room = min(OTHER_LINES_PER_FILE - kept, budget)
                if rows and room > 0:
                    hunks.append({"old": i1 + 1, "new": j1 + 1, "lines": [f"{s}{t}" for s, _, t in rows[:room]]})
                    kept += min(len(rows), room)
                    budget -= min(len(rows), room)
            if total:
                out.append({"path": path, "parsed": parsed, "status": "added" if not c.old_path else
                            "deleted" if not c.new_path else "modified", "hunks": hunks, "more": total - kept})
    return out


# Python decorators after which a function is called with other arguments than it is written with: @click.command()
# def main(host, port) is run as main().
REWRITES_SIGNATURE = {"command", "group", "option", "argument", "pass_context", "pass_obj", "task", "shared_task", "inject",
                      "patch", "object", "given", "callback", "flow"}


def untold(call, caller: Def, idx) -> bool:
    """A method call prmap could not link for want of the receiver's type, rather than one it knows goes elsewhere."""
    if call.kind != "other" or call.value or call.typed_receiver or getattr(call, "_foreign", False) \
            or getattr(call, "_path", None) or getattr(call, "_super", False) or getattr(call, "_written", None):
        return False
    first = (call.receiver or "").split(".")[0]
    return not (first and (first in idx.imports.get(caller.path, {}) or first[:1].isupper() and caller.family != "go"))


def unclear_calls(m: Def, calls: list) -> dict | None:
    """For a method no call was linked to: the calls by its name whose target prmap could not tell."""
    at = [(d.path, c.line) for c, d in calls if d.key != m.key and not (c.args is not None and m.params is not None and
                                                                        fit(m.params, c, _drop_receiver(c, m))[0] is False)]
    at = sorted(set(at), key=lambda x: (is_test_path(x[0]), x))
    return {"count": len(at), "at": [{"path": p, "line": n} for p, n in at[:3]]} if at else None


def log(msg: str):
    print(f"  {msg}", file=sys.stderr)


def analyze(repo: Path, base: str, head: str, meta: dict, depth: int | None = None,
            max_callers: int = 12, time_limit: float = 600, graph: dict | None = None) -> dict:
    """The map of what changed between base and head. `graph`, if given, is filled with the repo-wide call
    graph behind it (graph.py), so callers of any method can be asked for afterwards, not only the changed ones."""
    t0 = time.time()
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 8000))  # long call chains are typed link by link
    base_sha = gitio.rev_parse(repo, base)
    head_sha = gitio.rev_parse(repo, head)
    mb = gitio.git(repo, "merge-base", "--end-of-options", base_sha, head_sha).strip() or base_sha
    changes = gitio.changed_files(repo, mb, head_sha)
    log(f"{len(changes)} files changed between {mb[:8]} and {head_sha[:8]}")

    tree_paths = gitio.list_tree(repo, head_sha)
    head_paths = [p for p in tree_paths if lang_for(p) and not skip_path(p)]
    layout = RepoLayout(set(tree_paths),
                        crate_roots=sorted({posixpath.dirname(p) for p in tree_paths if p.endswith("Cargo.toml")},
                                           key=len, reverse=True))
    imports_by_path: dict[str, dict[str, Imported]] = {}
    head_defs: dict[str, list[Def]] = {}
    file_types: dict = {}
    old_defs: dict[str, list[Def]] = {}
    partly_read: list[str] = []  # files where some code could not be parsed, so methods may be missing
    unread: dict[str, str] = {}  # files not read at all, and why
    hl_head: dict[str, dict] = {}
    hl_base: dict[str, dict] = {}
    lines_head: dict[str, list[str]] = {}  # changed files, so the code around a change can be shown
    lines_base: dict[str, list[str]] = {}
    line_counts: dict[str, int] = {}  # every file read, so a "last N lines" read can be placed (coverage.py)
    changed_new = {c.new_path for c in changes if c.new_path}
    with gitio.BlobReader(repo) as blobs:
        gomod = blobs.read(head_sha, "go.mod") if "go.mod" in layout.paths else None
        if gomod:
            m = re.search(r"^module\s+(\S+)", gomod.decode("utf-8", "replace"), re.M)
            layout.go_module = m.group(1) if m else None
        # Packages that live in this repo: imports of them are not "outside the repo".
        for manifest in [p for p in sorted(layout.paths) if posixpath.basename(p) in (
                "package.json", "Cargo.toml", "go.mod", "pyproject.toml", "setup.cfg", "jsconfig.json")
                or re.fullmatch(r"tsconfig[\w.-]*\.json", posixpath.basename(p))]:
            if skip_path(manifest):
                continue
            raw = blobs.read(head_sha, manifest)
            text = raw.decode("utf-8", "replace") if raw and len(raw) <= MAX_FILE_BYTES else ""
            layout.add_manifest(manifest, text)
            if posixpath.basename(manifest).startswith(("tsconfig", "jsconfig")):
                continue
            if manifest.endswith("package.json"):
                m = re.search(r'"name"\s*:\s*"([^"]+)"', text)
            elif manifest.endswith("go.mod"):
                m = re.search(r"^module\s+(\S+)", text, re.M)
            else:
                m = re.search(r'^name\s*=\s*["\']([^"\']+)["\']', text, re.M)
            if m:
                layout.local_packages.add(m.group(1).replace("-", "_") if not manifest.endswith(("package.json", "go.mod")) else m.group(1))
        java_names = JavaNames()
        for p in [p for p in head_paths if p.endswith(".java")]:
            src = blobs.read(head_sha, p)
            if src is not None and len(src) <= MAX_FILE_BYTES:
                java_names.add(p, src)
        for p in head_paths:
            if time.time() - t0 > time_limit:
                unread.setdefault(p, "not read: prmap ran out of time")
                continue
            src = blobs.read(head_sha, p)
            if src is None:
                continue
            if len(src) > MAX_FILE_BYTES:
                unread[p] = f"too large to read (over {MAX_FILE_BYTES // 1000} KB), so its methods are not on the map"
                continue
            line_counts[p] = src.count(b"\n") + (0 if src.endswith(b"\n") or not src else 1)
            if p in changed_new:
                lines_head[p] = file_lines(src)
                try:
                    hl_head[p] = highlight(p, src)
                except Exception as e:  # colouring is a nicety; the map does without it
                    log(f"could not colour {p}: {e}")
            try:
                imports_by_path[p] = parse_imports(p, src.decode("utf-8", "replace"), FAMILY[lang_for(p)], layout)
            except Exception as e:  # a strange import line costs that file its imports, nothing more
                log(f"could not read imports of {p}: {e}")
            try:
                head_defs[p], health, file_types[p] = extract_full(p, src, java_names if p.endswith(".java") else None)
                if health == "partial":
                    partly_read.append(p)
            except Exception as e:  # a grammar hiccup should not sink the whole map
                log(f"skipped {p}: {e}")
                partly_read.append(p)
        for c in changes:
            if c.old_path and lang_for(c.old_path) and not skip_path(c.old_path):
                src = blobs.read(mb, c.old_path)
                if src is not None and len(src) > MAX_FILE_BYTES:
                    unread.setdefault(c.path, f"too large to read (over {MAX_FILE_BYTES // 1000} KB), so its methods are not on the map")
                elif src is not None:
                    try:
                        old_names = java_names.but(c.new_path or c.old_path, src) if c.old_path.endswith(".java") else None
                        old_defs[c.old_path] = extract(c.old_path, src, old_names, c.new_path)
                        lines_base[c.old_path] = file_lines(src)
                        hl_base[c.old_path] = highlight(c.old_path, src)
                    except Exception as e:
                        log(f"skipped the old {c.old_path}: {e}")
                        partly_read.append(c.path)
    log(f"parsed {len(head_defs)} source files in {time.time() - t0:.1f}s"
        + (f"; {len(partly_read)} only partly (methods there may be missing)" if partly_read else ""))

    # ---- what the PR touched
    added: list[Def] = []
    deleted: list[Def] = []
    modified: list[tuple[Def, Def]] = []
    off_map = []
    for c in changes:
        lang_ok = lang_for(c.path) is not None and not skip_path(c.path)
        if gitio.unusual(c.path) or c.path in unread or (c.old_path and c.old_path in unread):
            # Not read, so its changes are unknown: say so rather than "changes outside any method".
            why = unread.get(c.path) or unread.get(c.old_path or "") or "file name with control characters or bytes that are not UTF-8; not read"
            off_map.append({"path": c.path, "added": c.added, "deleted": c.deleted, "reason": why})
            if lang_ok:
                partly_read.append(c.path)
            continue
        if c.binary or not lang_ok:
            off_map.append({"path": c.path, "added": c.added, "deleted": c.deleted,
                            "reason": "binary file" if c.binary else "not a supported source file"})
            continue
        old = {d.qual: d for d in old_defs.get(c.old_path or "", []) if d.kind != "module"}
        new = {d.qual: d for d in head_defs.get(c.new_path or "", []) if d.kind != "module"}
        touched_here = 0
        for q, d in new.items():
            # An alias is only worth a box when a real function became one.
            if d.kind == "alias" and (q not in old or old[q].kind == "alias"):
                continue
            if q not in old:
                added.append(d)
                touched_here += 1
            elif old[q].text != d.text:
                modified.append((old[q], d))
                touched_here += 1
        for q, d in old.items():
            if q not in new and d.kind != "alias":
                deleted.append(d)
                touched_here += 1
        if touched_here == 0:
            off_map.append({"path": c.path, "added": c.added, "deleted": c.deleted,
                            "reason": "changes outside any method"})

    moves = pair_moves(added, deleted)
    moved_new = {id(n) for n, _ in moves}
    moved_old = {id(o) for _, o in moves}
    added = [d for d in added if id(d) not in moved_new]
    deleted = [d for d in deleted if id(d) not in moved_old]

    boxes: dict[str, Box] = {}

    def add_box(d: Def, status: str, old: Def | None = None, note: str = "") -> Box:
        bid = f"b{len(boxes)}"
        b = Box(bid, d, status, old, note)
        boxes[bid] = b
        return b

    for o, n in modified:
        add_box(n, "modified", o)
    for n, o in moves:
        if o.path != n.path and o.name == n.name:
            note = f"Moved from {o.path}"
        elif o.path != n.path:
            note = f"Moved from {o.path} and renamed from {o.qual}"
        elif o.qual != n.qual and plain(o.container or "") != plain(n.container or ""):
            note = f"Moved from {o.qual}"
        else:
            note = f"Renamed from {o.qual}"
        add_box(n, "modified", o, note)
    for d in added:
        add_box(d, "added")
    for d in deleted:
        add_box(d, "deleted", d)

    touched_by_key: dict[str, Box] = {}
    for b in boxes.values():
        touched_by_key[("old:" if b.status == "deleted" else "") + b.d.key] = b

    # ---- call graph (only edges that start or end at a touched method)
    all_head = [d for ds in head_defs.values() for d in ds]
    idx = build_index(all_head, deleted, file_types)
    idx.changed = {id(b.d) for b in boxes.values() if b.status != "deleted"}
    idx.crate_roots = layout.crate_roots
    idx.imports = imports_by_path
    idx.java_imports = java_names.imports
    idx.java_packages = {p for p in java_names.package.values() if p} if java_names.imports else set()
    idx.layout = layout
    head_box = {b.d.key: b for b in boxes.values() if b.status != "deleted"}
    del_box = {id(b.d): b for b in boxes.values() if b.status == "deleted"}

    def box_for(d: Def) -> Box | None:
        if id(d) in del_box:
            return del_box[id(d)]
        b = head_box.get(d.key)
        return b if b is not None and b.d is d else None

    callers_of: dict[str, dict[str, dict]] = defaultdict(dict)  # target box id -> caller key -> info
    up: dict[int, dict[int, tuple]] = defaultdict(dict)  # id(method) -> id(caller) -> link, repo-wide (trace.py)
    caller_defs: dict[str, Def] = {}
    typer = Typer(idx)

    def why_inferred(target: Def, call, via: str | None) -> str:
        """Why a link is inferred rather than proven, in a few words a reviewer can check."""
        if call is not None and getattr(call, "_outside_base", None):
            return f"or the version it inherits from {call._outside_base}, outside this repository"
        if call is not None and getattr(call, "_either", None):
            return f"1 of {len(call._either)} types the value may have"
        if call is not None and getattr(call, "_written", None):
            return "called in code a macro writes, matched by name"
        if call is not None and getattr(call, "_by_field", False):
            return f"through {call.recv_expr[2]}, a field only one type in this file has"
        via = via or getattr(call, "_below", None)
        if via:
            iface, _, name = via.rpartition(".") if "." in via else (via, "", target.name)
            kids = idx.descendants(target.family, iface) if iface else set()
            impls = {d.container for d in idx.by_name.get((target.family, name or target.name), [])
                     if d.container in kids}
            return f"1 of {len(impls)} implementations of {via}" if len(impls) > 1 else f"through {via}"
        if call is not None and call.kind == "ctor":
            n = len(idx.ctors.get((target.family, call.name), []))
            if n > 1:
                return f"{n} classes are named {call.name}"
        same = [d for d in idx.by_name.get((target.family, target.name), [])
                if d.container == target.container and d.path == target.path]
        if len(same) > 1:
            return f"1 of {len(same)} overloads; the arguments fit more than one"
        receiver = getattr(call, "receiver", None) if call is not None else None
        if receiver and len(receiver) <= 40:
            return f"matched by name only ({receiver}.{target.name})"
        return "matched by name only"
    out_of_time = False
    ours = {(b.d.family, b.d.name) for b in boxes.values() if b.status != "deleted" and b.d.container}
    if graph is not None:  # the graph is asked about any method, not only the changed ones
        ours |= {(d.family, d.name) for d in all_head if d.container}
    unclear: dict[tuple[str, str], list] = defaultdict(list)  # calls by a changed method's name, on who knows what
    for d in all_head:
        src_box = box_for(d)
        if time.time() - t0 > time_limit:
            log(f"stopped linking calls after {time_limit:.0f}s; some callers may be missing")
            out_of_time = True
            break
        for call in d.calls:
            try:
                found = typer.targets(call, d)
            except RecursionError:  # a crafted chain thousands of calls long: leave that call unlinked
                found = []
            if call.value and found and (call.value == "applied" or found[0][0].accessor):
                call.kind = "other"  # a decorator, or a property read or written: that code runs here
            if not found and (d.family, call.name) in ours and untold(call, d, idx):
                unclear[(d.family, call.name)].append((call, d))
            links = [(t, c, None) for t, c in found]
            direct = {id(t) for t, _ in found}
            # A call to an interface or base method may land in any override: link those too, dashed,
            # so a changed implementation does not look as if nothing calls it.
            for t, tconf in found if not getattr(call, "_super", False) else []:  # super.f() never dispatches
                impls = implementations(t, call, idx)
                # An interface method with one implementation outside the tests can only run that one.
                sole = sole_implementation(t, impls, idx) if tconf == "sure" else None
                for impl in impls:
                    if id(impl) not in direct:
                        direct.add(id(impl))
                        links.append((impl, "sure" if impl is sole else "likely", pretty(t.qual)))
            if call.typed_receiver and call.hint:  # through an interface the repo has no body for (TS, Rust traits)
                links = [(t, c, v or (pretty(call.hint) if t.container != call.hint
                                       and t.container in idx.descendants(t.family, call.hint) else None))
                         for t, c, v in links]
            for target, conf, via in links:
                if target is d:
                    continue
                seen = up[id(target)].get(id(d))
                if seen is None or (conf == "sure" and seen[1] != "sure"):
                    up[id(target)][id(d)] = (d, conf, call.line, via,
                                             None if conf == "sure" else why_inferred(target, call, via))
                tbox = box_for(target)
                if tbox is None and src_box is None:
                    continue
                if src_box is not None:
                    e = src_box.callees.setdefault(target.key if tbox is None or tbox.status != "deleted" else "old:" + target.key, {
                        "def": target, "box": tbox, "confidence": conf, "line": call.line, "kind": call.kind,
                        "call": call, "via": via})
                    if conf == "sure" and e["confidence"] != "sure":
                        e.update(confidence="sure", line=call.line, kind=call.kind, call=call, via=via)
                if tbox is not None:
                    info = callers_of[tbox.id].setdefault(d.key, {
                        "def": d, "box": src_box, "confidence": conf, "line": call.line, "kind": call.kind,
                        "hint": call.hint, "call": call, "via": via})
                    if conf == "sure" and info["confidence"] != "sure":
                        # Show the call that earned "sure", not the first one that was only a guess.
                        info.update(confidence="sure", line=call.line, kind=call.kind, hint=call.hint, call=call,
                                    via=via)
                    elif via is None and info.get("via"):
                        info.update(confidence=conf, line=call.line, kind=call.kind, hint=call.hint, call=call,
                                    via=None)  # a direct call beats one through an interface
                    caller_defs[d.key] = d

    # A call only reaches a removed definition with evidence (same file, an import, a qualifier):
    # otherwise "removed but still called" fires on every local that happens to share the name.
    removed_ids = {b.id: b for b in boxes.values() if b.status == "deleted"}
    need = {c["def"].path for tid in removed_ids for c in callers_of.get(tid, {}).values()}
    texts: dict[str, str] = {}
    if need:
        with gitio.BlobReader(repo) as blobs:
            for path in need:
                raw = blobs.read(head_sha, path)
                texts[path] = raw.decode("utf-8", "replace") if raw else ""
    for tid, rb in removed_ids.items():
        callers = callers_of.get(tid, {})
        for key in [k for k, c in callers.items()
                    if not evidence_for_removed(c["def"], c.get("hint"), rb.d, texts.get(c["def"].path, ""))]:
            dropped = callers.pop(key)
            src = dropped["box"]
            if src is not None:
                src.callees.pop("old:" + rb.d.key, None)
        base = may_be_inherited(rb.d, idx) if callers else None
        for c in callers.values() if base else ():
            c["confidence"], c["call"]._outside_base = "likely", base

    # A link found only by name, whose call fits neither the method's old signature nor its new
    # one, is not a call to that method (Python's ContextVar.reset(token) is not HTTPParser.reset()).
    for tid, callers in callers_of.items():
        tb = boxes[tid]
        if tb.status == "deleted" or tb.d.params is None:
            continue
        for key in [k for k, c in callers.items() if c["confidence"] == "likely" and c["kind"] != "ref"]:
            c = callers[key]
            now_ok = fit(tb.d.params, c["call"], _drop_receiver(c["call"], tb.d), idx.compat(tb.d, c["call"]))[0]
            if now_ok is not False:
                continue
            old_ok = (fit(tb.old.params, c["call"], _drop_receiver(c["call"], tb.old), idx.compat(tb.old, c["call"]))[0]
                      if tb.old is not None and tb.old.params is not None else False)
            if old_ok is False:
                dropped = callers.pop(key)
                if dropped["box"] is not None:
                    dropped["box"].callees.pop(tb.d.key, None)

    # Calls a changed method gained or lost, by name.
    for b in boxes.values():
        if b.status == "modified" and b.old is not None:
            old_names = {c.name for c in b.old.calls if c.kind != "ref"}
            new_names = {c.name for c in b.d.calls if c.kind != "ref"}
            b.gained = new_names - old_names
            b.lost = sorted(old_names - new_names)

    # ---- outside callers become context boxes (capped per target)
    context: dict[str, Box] = {}
    caller_total: dict[str, int] = {}
    for tid, callers in callers_of.items():
        outside = [c for c in callers.values() if c["box"] is None]
        caller_total[tid] = len(callers)
        outside.sort(key=lambda c: (is_test_path(c["def"].path), c["confidence"] != "sure", c["def"].path, c["def"].start))
        for c in outside[:max_callers]:
            k = c["def"].key
            if k not in context:
                if len(context) >= MAX_CONTEXT_BOXES:
                    c["box"] = None
                    continue
                context[k] = add_box(c["def"], "context")
            c["box"] = context[k]
        for c in outside[max_callers:]:
            c["box"] = None

    # ---- components
    per_file: dict[str, int] = defaultdict(int)
    for b in boxes.values():
        if b.status != "context":
            per_file[b.d.path] += 1
    comp_of_path = assign_components(dict(per_file), sorted({b.d.path for b in boxes.values()}), depth)
    for b in boxes.values():
        b.component = comp_of_path[b.d.path]

    edges = []
    for tid, callers in callers_of.items():
        for c in callers.values():
            if c["box"] is not None:
                edges.append({"from": c["box"].id, "to": tid, "confidence": c["confidence"],
                              "ref": c["kind"] == "ref",
                              "why": None if c["confidence"] == "sure" else
                              why_inferred(boxes[tid].d, c.get("call"), c.get("via"))})
    comp_edges = {(boxes[e["from"]].component, boxes[e["to"]].component) for e in edges}
    comps = sorted({b.component for b in boxes.values()})
    rank = rank_components(comps, comp_edges)

    # Order components inside each column by where their callers sit (fewer crossings).
    cols: dict[int, list[str]] = defaultdict(list)
    for c in comps:
        cols[rank[c]].append(c)
    pos: dict[str, float] = {}
    for k in sorted(cols):
        def bary(c):
            src = [pos[a] for a, b2 in comp_edges if b2 == c and a in pos and a != c]
            return (sum(src) / len(src)) if src else 1e9
        cols[k].sort(key=lambda c: (bary(c), c))
        for i, c in enumerate(cols[k]):
            pos[c] = i

    # ---- serialise
    def loc(d: Def) -> dict:
        return {"path": d.path, "line": d.start}

    # Changed files carried whole, so the page can show all the code around a change: smallest first,
    # within a budget. A method in a file left out gets CONTEXT_LINES above and below instead.
    wanted = {}
    for b in boxes.values():
        if b.status == "deleted" and b.old is not None:
            wanted[f"base:{b.old.path}"] = (lines_base.get(b.old.path), hl_base.get(b.old.path))
        elif b.status in ("added", "modified"):
            wanted[f"head:{b.d.path}"] = (lines_head.get(b.d.path), hl_head.get(b.d.path))
    sources: dict[str, dict] = {}
    budget = FULL_FILES_BUDGET
    for key, (lines, hl) in sorted(wanted.items(), key=lambda kv: sum(len(x) + 1 for x in kv[1][0] or [])):
        size = sum(len(x) + 1 for x in lines or [])
        if not lines or size > budget:
            continue
        budget -= size
        sources[key] = {"lines": lines, "spans": [(hl or {}).get(i + 1) or [] for i in range(len(lines))]}

    labels: dict[int, str | None] = {}  # how a framework reaches each method, kept between the walks
    out_boxes = []
    for b in boxes.values():
        d = b.d
        rows, plus, minus = ([], 0, 0)
        if b.status in ("added", "modified", "deleted"):
            old_d = b.old if b.status != "added" else None
            new_d = d if b.status != "deleted" else None
            rows, plus, minus = diff_rows(old_d, new_d,
                                          hl_base.get(old_d.path) if old_d else None,
                                          hl_head.get(new_d.path) if new_d else None)
            key = f"head:{new_d.path}" if new_d is not None else f"base:{old_d.path}"
            if key in sources:
                d0 = new_d or old_d
                where = {"src": key, "start": d0.start, "end": d0.end, "new_side": new_d is not None}
                old_lines = lines_base.get(old_d.path) if old_d is not None else None
                if new_d is not None and old_lines:
                    head_lines = lines_head[new_d.path]
                    where.update(other_start=old_d.start, other_end=old_d.end,
                                 match_above=matching_run(head_lines, old_lines, new_d.start, old_d.start, -1),
                                 match_below=matching_run(head_lines, old_lines, new_d.end, old_d.end, 1))
                around = ([], [], where)
            elif new_d is not None:
                around = (*context_rows(new_d, lines_head.get(new_d.path), hl_head.get(new_d.path),
                                        old_d, lines_base.get(old_d.path) if old_d else None, new_side=True), None)
            else:
                around = (*context_rows(old_d, lines_base.get(old_d.path), hl_base.get(old_d.path),
                                        None, None, new_side=False), None)
        else:
            around = ([], [], None)
        sig_changed = bool(b.status == "modified" and b.old is not None and
                           re.sub(r"\s+", "", _params(b.old)) != re.sub(r"\s+", "", _params(d)))
        callers = []
        check_fit = sig_changed and d.typed and d.params is not None and not d.modifiers & REWRITES_SIGNATURE
        for c in sorted(callers_of.get(b.id, {}).values(), key=lambda c: (c["box"] is None, c["def"].path, c["line"])):
            cb = c["box"]
            verdict, why = (None, "")
            if check_fit and c["kind"] != "ref":
                verdict, why = fit(d.params, c["call"], _drop_receiver(c["call"], d), idx.compat(d, c["call"]))
                if verdict is False and b.old.params is not None and fit(b.old.params, c["call"], _drop_receiver(c["call"], b.old),
                                                                         idx.compat(b.old, c["call"])) == (False, why):
                    verdict, why = None, ""  # it did not fit before either (a test's stand-in, say): not this PR's doing
            callers.append({
                "id": cb.id if cb else None, "name": pretty(c["def"].qual), "path": c["def"].path,
                "line": c["line"], "confidence": c["confidence"], "ref": c["kind"] == "ref",
                "via": c.get("via"),
                "why": None if c["confidence"] == "sure" else why_inferred(d, c.get("call"), c.get("via")),
                "touched": bool(cb and cb.status != "context"), "test": is_test_path(c["def"].path),
                "code": c["def"].code_at(c["line"]),
                "fit": None if verdict is None else ("ok" if verdict else "breaks"), "fit_reason": why,
            })
        callees = []
        if b.status != "context":
            for c in sorted(b.callees.values(), key=lambda c: c["line"]):
                cb = c["box"]
                callees.append({
                    "id": cb.id if cb else None, "name": pretty(c["def"].qual), "path": c["def"].path,
                    "line": c["def"].start, "confidence": c["confidence"], "ref": c["kind"] == "ref",
                    "touched": bool(cb and cb.status != "context"),
                    "new": c["def"].name in b.gained,
                    "removed_target": bool(cb and cb.status == "deleted"),
                    "call_line": c["line"], "code": d.code_at(c["line"]),
                    "why": None if c["confidence"] == "sure" else why_inferred(c["def"], c.get("call"), c.get("via")),
                })
        out_boxes.append({
            "id": b.id, "name": d.name, "qual": pretty(d.qual), "container": pretty(d.container or "") or None, "kind": d.kind,
            "status": b.status, "path": d.path, "line": d.start, "end": d.end, "lang": d.lang,
            "sig": d.signature, "old_sig": b.old.signature if sig_changed and b.old else None,
            "sig_changed": sig_changed, "note": b.note, "plus": plus, "minus": minus,
            "test": is_test_path(d.path), "component": b.component, "diff": rows,
            "before": around[0], "after": around[1], "around": around[2],
            "unclear": (unclear_calls(b.d, unclear.get((d.family, d.name), []))
                        if b.status in ("added", "modified") and not callers_of.get(b.id) else None),
            "callers": callers, "caller_total": caller_total.get(b.id, 0), "callees": callees,
            "lost_calls": b.lost,
            "base_side": b.status == "deleted",
            "reach": (reach(d, [(c["def"], c["confidence"], c["line"], c.get("via"),
                                 None if c["confidence"] == "sure" else why_inferred(d, c.get("call"), c.get("via")))
                                for c in callers_of.get(b.id, {}).values()], up, labels)
                      if b.status in ("added", "modified") and not is_test_path(d.path) and d.kind != "test" else None),
            # What it does differently: returns, raises, early exits and fields written, old code against new.
            "behaviour": (behaviour_diff(b.old, d) if b.status == "modified" and b.old is not None
                          and not is_test_path(d.path) else None),
            # The ways it can now fail or come back empty and could not before (lines.py).
            "can_now": (can_now(b.old, d) if b.status == "modified" and b.old is not None
                        and not is_test_path(d.path) else []),
            # A removed method a framework called: the route or job goes away with it.
            "was_entry": (entry_of(d) if b.status == "deleted" and not is_test_path(d.path) else None),
            "was_entry_evidence": (evidence(d) if b.status == "deleted" and not is_test_path(d.path)
                                   and entry_of(d) else []),
        })

    by_id = {b["id"]: b for b in out_boxes}
    components = []
    for c in comps:
        members = [b for b in out_boxes if b["component"] == c]
        files: dict[str, list[str]] = defaultdict(list)
        for b in sorted(members, key=lambda b: (b["path"], b["line"])):
            files[b["path"]].append(b["id"])
        components.append({
            "id": c, "name": c, "rank": rank[c], "order": pos[c],
            "test": all(b["test"] for b in members),
            "files": [{"path": p, "short": p[len(c) + 1:] if c != "(root)" and p.startswith(c + "/") else p,
                       "boxes": ids} for p, ids in files.items()],
            "counts": {s: sum(1 for b in members if b["status"] == s)
                       for s in ("added", "modified", "deleted", "context")},
        })

    # ---- hints for the reviewer
    hints = []
    for b in out_boxes:
        if b["status"] == "deleted":
            live = b["callers"]
            if live:
                sure = [c for c in live if c["confidence"] == "sure"]
                n = len(sure) or len(live)
                hints.append({"level": "danger" if sure else "warn", "box": b["id"],
                              "text": f"{b['qual']} is removed, but {n} {'place' if n == 1 else 'places'} "
                                      f"still {'calls' if n == 1 else 'call'} it" if sure else
                                      f"{b['qual']} is removed, and {n} inferred "
                                      f"{'call' if n == 1 else 'calls'} still {'points' if n == 1 else 'point'} to it"})
    for b in out_boxes:
        if b["sig_changed"]:
            outside = [c for c in b["callers"] if not c["touched"]]
            broken = [c for c in b["callers"] if c["fit"] == "breaks"]
            if broken:
                left = sum(1 for c in broken if not c["touched"])
                n = len(broken)
                hints.append({"level": "danger", "box": b["id"],
                              "text": f"{b['qual']} changed its signature, and {n} {'call' if n == 1 else 'calls'} "
                                      f"no longer {'fits' if n == 1 else 'fit'} it"
                                      + (f" ({left} outside this PR)" if left else "")})
            elif outside and all(c["fit"] == "ok" for c in outside):
                hints.append({"level": "info", "box": b["id"],
                              "text": f"{b['qual']} changed its signature; its {len(outside)} "
                                      f"{'caller' if len(outside) == 1 else 'callers'} outside this PR still "
                                      f"{'fits' if len(outside) == 1 else 'fit'} it"})
            elif outside:
                tests = sum(1 for c in outside if c["test"])
                note = "" if not tests else (" (it is a test)" if len(outside) == 1 else
                                             f" ({'all' if tests == len(outside) else tests} of them tests)")
                hints.append({"level": "warn", "box": b["id"],
                              "text": f"{b['qual']} changed its signature, and {len(outside)} of its callers "
                                      f"{'is' if len(outside) == 1 else 'are'} not part of this PR{note}"})
    busy = sorted((b for b in out_boxes if b["status"] == "modified" and not b["sig_changed"]),
                  key=lambda b: -sum(1 for c in b["callers"] if not c["touched"]))
    for b in busy[:3]:
        n = sum(1 for c in b["callers"] if not c["touched"])
        if n >= 2:
            hints.append({"level": "info", "box": b["id"],
                          "text": f"{b['qual']} changed, and {n} callers outside this PR depend on it"})
    defs_of = {b.id: b.d for b in boxes.values()}
    alone = [b for b in out_boxes
             if unused.candidate(b, defs_of[b["id"]], may_be_inherited(defs_of[b["id"]], idx) if b["status"] == "added" else None)]
    named = unused.mentioned(repo, head_sha, [defs_of[b["id"]] for b in alone], until=t0 + time_limit) if not out_of_time else None
    for b in alone:
        if named is not None and id(defs_of[b["id"]]) not in named:
            b["unused"] = True
            hints.append({"level": "info", "box": b["id"],
                          "text": f"{b['qual']} is new and nothing in this repository calls it yet"})
    # A changed method that now raises: its callers meet a new way for it to fail. A few of these, by name.
    raising = []
    for b in out_boxes:
        new_raises = ((b.get("behaviour") or {}).get("raises") or {}).get("now") or []
        names = sorted({n for n in (exception_name(r) for r in new_raises) if n})
        if names and not b["test"]:
            callers = sum(1 for c in b["callers"] if not c["touched"] and not c["test"])
            raising.append((callers, b, names))
    for callers, b, names in sorted(raising, key=lambda x: -x[0])[:3]:
        hints.append({"level": "warn", "box": b["id"], "kind": "behaviour",
                      "text": f"{b['qual']} now raises {', '.join(names[:3])}"
                              + (f", and {callers} {'caller' if callers == 1 else 'callers'} outside this PR may meet it"
                                 if callers else "")})
    order = {"danger": 0, "warn": 1, "info": 2}
    hints = sorted(hints, key=lambda h: order[h["level"]])[:14]

    def count(status, tests):
        return sum(1 for b in out_boxes if b["status"] == status and b["test"] == tests)

    n_add, n_mod, n_del = count("added", False), count("modified", False), count("deleted", False)
    t_add, t_mod, t_del = count("added", True), count("modified", True), count("deleted", True)
    n_ctx = len({c["path"] + c["name"] for b in out_boxes if b["status"] != "context"
                 for c in b["callers"] if not c["touched"]})
    log(f"{n_add} new, {n_mod} changed, {n_del} removed, {t_add + t_mod + t_del} tests touched, {n_ctx} outside callers, "
        f"{len(components)} components ({time.time() - t0:.1f}s)")

    others = other_changes(repo, mb, head_sha, changes, list(boxes.values()), lines_base, lines_head)
    # What agents otherwise search for: whether a removed name is still mentioned anywhere, and which routes
    # return a class whose fields changed (side_effects.py).
    gone = side_effects.removed_names(out_boxes, others)
    found = side_effects.mentions(repo, head_sha, list(gone))
    removed_mentions = {n: {"kind": k, "places": found.get(n, [])} for n, k in gone.items() if n in found}
    for path, ret in side_effects.routes_returning(all_head, others).items():
        for o in others:
            if o["path"] == path:
                o["returned_by"] = ret
    # Where the interceptors a change is reached through are registered, and for which paths: Spring's
    # addInterceptors, whose body names the path patterns. Without it a reader has to search for them.
    labels = [e["label"] or "" for b in out_boxes for e in (b.get("reach") or {}).get("ends", [])]
    labels += [(b.get("reach") or {}).get("entry") or "" for b in out_boxes]
    registrations = []
    if any(lab.startswith("interceptor:") for lab in labels):
        for d in all_head:
            if d.name == "addInterceptors" and d.kind == "method" and not is_test_path(d.path):
                code = [ln.strip() for ln in d.text.split("\n")[1:] if ln.strip() and ln.strip() != "}"][:15]
                registrations.append({"name": pretty(d.qual), "path": d.path, "line": d.start, "code": code})
    by_lang = Counter(FAMILY[lang_for(p)] for p in head_defs)

    if graph is not None:
        graph.update(defs=all_head, deleted=deleted, up=up, unclear=dict(unclear), line_counts=line_counts, paths=set(tree_paths))
    blob_base = None
    if meta.get("slug") and meta.get("pr"):
        blob_base = f"https://github.com/{meta['slug']}/blob/"

    out = {
        "meta": {**meta, "base_sha": mb, "head_sha": head_sha, "blob_base": blob_base,
                 "generated": time.strftime("%Y-%m-%d %H:%M")},
        "summary": {"added": n_add, "modified": n_mod, "deleted": n_del, "outside_callers": n_ctx,
                    "tests": {"added": t_add, "modified": t_mod, "deleted": t_del},
                    "components": len([c for c in components if c["counts"]["context"] < sum(c["counts"].values())]),
                    "files": len(changes), "off_map": len(off_map)},
        "components": components,
        "boxes": out_boxes,
        "edges": edges,
        "hints": hints,
        "sources": sources,
        "off_map": off_map,
        "other_changes": others,
        "removed_mentions": removed_mentions,
        "registrations": registrations,
        "coverage": {"files": len(head_defs), "by_family": dict(by_lang.most_common())},
        "partly_read": {"changed": sorted(set(partly_read) & {c.path for c in changes}),
                        "total": len(partly_read)},
        "stopped_early": int(time_limit) if out_of_time or any(v.startswith("not read: prmap ran out")
                                                               for v in unread.values()) else 0,
    }
    marked = java_names.mixed or any("ǂ" in (d.container or "") for d in [*all_head, *deleted])
    return unmarked(out) if marked else out
