"""Walk back from a changed method, through the calls prmap resolved across the whole repo, to where outside
code comes in: a route, a scheduled job, a main, or the top of a chain: a public method nothing in the repo
calls (in a library, its API) or a private one.

Each chain is the one with the fewest guessed links, then the fewest steps, so a chain of sure links is
preferred to a shorter one through a guess. Tests are counted but not walked through: a test is not how a
change reaches users, and following them is where the walk would spread (hono#5693: 948 of the 951 methods
three steps back were tests)."""

from __future__ import annotations

import heapq
import itertools
import re

from .branch import blocked
from .entry import entry_of, evidence
from .model import Def
from .resolve import is_test_path, pretty

MAX_HOPS = 8        # steps back from the changed method
MAX_NODES = 4000    # methods visited per changed method, so one hub cannot stall a run
MAX_ENDS = 12       # chains kept per changed method; the rest are counted
ROUTE = re.compile(r"^[A-Z]+(?:\|[A-Z]+)* /")  # GET /x, POST|PUT /y: an HTTP route, as entry.py labels them

Link = tuple  # (caller Def, confidence, line of the call in the caller, interface it went through or None)


def is_public(d: Def) -> bool:
    """Callable from outside its code: in a library, a public method nothing in the repo calls is its API."""
    if d.kind == "module" or d.private or d.crate_only:
        return False
    if d.lang in ("java", "csharp"):
        return "public" in d.modifiers
    if d.lang == "go":
        return d.name[:1].isupper()
    name = d.name
    if name.startswith("__") and name.endswith("__"):  # Python's dunder methods: called by the language
        return not (d.container or "").startswith("_")
    return not name.startswith(("_", "#")) and not (d.container or "").startswith("_")


def is_test(d: Def) -> bool:
    return d.kind == "test" or is_test_path(d.path)


def reach(start: Def, first: list[Link], up: dict[int, dict[int, Link]], labels: dict[int, str | None] | None = None) -> dict:
    """`first`: the changed method's callers as the map keeps them. `up`: id(method) -> id(caller) -> link,
    for every call resolved in the repo. `labels`: id(method) -> how a framework reaches it, kept between walks."""
    labels = {} if labels is None else labels
    best = {id(start): (0, 0)}  # (guessed links, steps)
    toward: dict[int, tuple] = {}  # id(method) -> (id of the next method toward the change, link)
    defs = {id(start): start}
    tests: set[int] = set()
    entries: dict[int, str] = {}
    roots: list[int] = []
    deeper = False
    order = itertools.count()
    heap = [(0, 0, next(order), id(start))]
    while heap:
        weak, hops, _, nid = heapq.heappop(heap)
        if best[nid] != (weak, hops):
            continue  # reached again more cheaply
        d = defs[nid]
        if nid != id(start):
            if nid not in labels:
                labels[nid] = entry_of(d)
            label = labels[nid]
            if label:
                entries[nid] = label  # the framework calls it
                # A route's handler can also be called by another route's (DolphinScheduler #18561: batch-start
                # calls start-workflow-instance's handler), so the walk goes on from a route. From a main, a job
                # or an interceptor it stops: what calls those is the framework, or top-level code.
                if not ROUTE.match(label):
                    continue
        links = first if nid == id(start) else list(up.get(nid, {}).values())
        live = []
        for ln in links:
            if is_test(ln[0]):
                tests.add(id(ln[0]))
            elif ln[0] is not d:
                live.append(ln)
        if not live:
            if nid != id(start) and nid not in entries:
                roots.append(nid)
            continue
        if hops >= MAX_HOPS:
            deeper = True
            continue
        for link in live:
            c, conf = link[0], link[1]
            if nid != id(start):
                # The caller passes a literal flag that rules out the branch holding the next call: keep the step,
                # with the reason, as a doubtful one (branch.py).
                nxt, out_link = toward[nid]
                why = blocked(c, link[2], d, out_link[2], defs[nxt].name)
                if why:
                    link, conf = (c, "branch", link[2], link[3] if len(link) > 3 else None, why), "branch"
            cost = (weak + (conf != "sure"), hops + 1)
            cid = id(c)
            if cid in best and best[cid] <= cost:
                continue
            if cid not in best and len(best) >= MAX_NODES:
                deeper = True
                continue
            best[cid], defs[cid], toward[cid] = cost, c, (nid, link)
            heapq.heappush(heap, (*cost, next(order), cid))

    def chain(nid: int) -> list[dict]:
        steps = []
        while nid != id(start):
            nxt, link = toward[nid]
            c, conf, line, via = link[:4]
            steps.append({"name": pretty(c.qual), "path": c.path, "line": c.start, "call_line": line,
                          "sure": conf == "sure", "via": via, "branch": conf == "branch",
                          "why": None if conf == "sure" else (link[4] if len(link) > 4 and link[4] else "inferred")})
            nid = nxt
        return steps  # from where it comes in, down to the changed method's direct caller

    ends = [{"label": entries.get(n), "sure": best[n][0] == 0, "steps": chain(n),
             "evidence": evidence(defs[n]) if n in entries else [],
             "public": is_public(defs[n])} for n in [*entries, *roots]]
    ends.sort(key=lambda e: (e["label"] is None, not e["sure"], len(e["steps"]), e["label"] or "",
                             e["steps"][0]["path"], e["steps"][0]["line"]))
    kept = ends[:MAX_ENDS]
    left = ends[MAX_ENDS:]
    own = entry_of(start)
    return {"ends": kept, "entry": own, "entry_evidence": evidence(start) if own else [],
            "more_entries": sum(1 for e in left if e["label"]), "more_roots": sum(1 for e in left if not e["label"]),
            "entries": len(entries), "methods": len(best) - 1, "tests": len(tests), "deeper": deeper}
