"""A referee for review comments: what a comment claims about the code that a call graph can check, and what the
graph says. "Y calls this", "nothing calls this any more", "this breaks the call in Z", "X now throws E".

The verdict comes from prmap's graph, never from the comment's author or a model: supported (the graph has it),
contradicted (the graph has evidence against it, such as a call to a method said to be unused), not_found (the
graph has no such link; prmap may have missed it, so this is weaker than contradicted), or not_checkable.

Claims come either from an agent (the MCP tool check_claim, where the agent reads the comment and names the
claim) or from the comments themselves (claims_in), read by a few patterns: code names in backticks or written
as calls, and the phrases around them."""

from __future__ import annotations

import builtins
import json
import re
import time

from . import gitio
from .behaviour import exception_name, facts
from .entry import entry_of
from .graph import Graph, Hit, norm
from .trace import is_public

KINDS = ("calls", "called", "never_called", "exists", "breaks", "fits", "raises", "reaches")
VERDICTS = ("supported", "contradicted", "not_found", "not_checkable")


def _one(g: Graph, name: str) -> tuple[list[Hit], str | None]:
    hits = g.find(name) if name else []
    if not hits:
        if not g.full:
            return [], f"{name!r} is not on this map, and a map read from a file knows only the changed methods"
        return [], f"no method named {name!r} in this repository at the head commit"
    return hits, None


def _where(c: dict) -> str:
    return f"{c['path']}:{c['line']}"


def check(g: Graph, kind: str, a: str, b: str | None = None) -> dict:
    """The graph's verdict on one claim, with the evidence for it."""
    a, b = (a or "").strip(), (b or "").strip() or None
    out = {"kind": kind, "a": a, "b": b}

    def done(verdict: str, evidence: str, box: str | None = None) -> dict:
        b = g.box_by_id.get(box) if box else None
        return {**out, "verdict": verdict, "evidence": evidence, "box": box,
                "at": {"path": b["path"], "line": b["line"]} if b else None}

    if kind not in KINDS:
        return done("not_checkable", f"prmap cannot check a claim of kind {kind!r}")
    if kind in ("calls", "breaks", "fits", "raises", "reaches") and not b:
        return done("not_checkable", f"a claim of kind {kind} needs two names")
    ha, why = _one(g, a)
    if kind == "exists":
        if ha:
            return done("supported", f"{ha[0].qual} is at {ha[0].place()}", _box(ha[0]))
        return done("not_found" if g.full else "not_checkable", why)
    if not ha:
        return done("not_found" if g.full else "not_checkable", why)

    if kind in ("called", "never_called"):
        if not g.full and not any(h.box and h.box["status"] != "context" for h in ha):
            return done("not_checkable", "a map read from a file knows callers only for the changed methods")
        calls = [(h, c) for h in ha for c in g.callers(h)]
        box = _box(ha[0])
        if calls:
            h, c = calls[0]
            ev = f"{len(calls)} call{'s' if len(calls) != 1 else ''} to {h.qual}, such as {c['name']} at {_where(c)}"
            return done("supported" if kind == "called" else "contradicted", ev, box)
        entry = next((e for h in ha if h.d is not None for e in [entry_of(h.d)] if e), None)
        if entry:
            ev = f"nothing in the repository calls {ha[0].qual}, but it is an entry point: {entry}"
            return done("supported" if kind == "called" else "contradicted", ev, box)
        h, u = next(((h, u) for h in ha for u in [g.unclear(h)] if u), (None, None))
        if u:
            at = ", ".join(f"{x['path']}:{x['line']}" for x in u["at"]) + (", ..." if u["count"] > len(u["at"]) else "")
            return done("not_checkable", f"prmap found no call to {h.qual}, but could not tell where {u['count']} call(s) "
                                         f"to a method of this name go: {at}", box)
        ev = (f"prmap found no call to {ha[0].qual} in the files it reads (it cannot see calls from XML, SQL, "
              "templates or reflection)")
        if any(h.d is not None and is_public(h.d) for h in ha):
            ev += "; it is public, so code outside this repository may call it"
        return done("not_found" if kind == "called" else "supported", ev, box)

    if kind == "raises":
        name = norm(b).rsplit(".", 1)[-1]
        # The exception's class, or a word in the raise: "throws `hold`" for throw new TeamOwnerError('hold').
        word = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")

        def names(r: str) -> bool:
            return exception_name(r) == name or bool(word.search(r.split(" when ", 1)[0]))
        for h in ha:
            bh = (h.box or {}).get("behaviour") or {}
            now = [r for r in (bh.get("raises") or {}).get("now", []) if names(r)]
            if now:
                return done("supported", f"{h.qual} now has: {now[0]}", _box(h))
            gone = [r for r in (bh.get("raises") or {}).get("before", []) if names(r)]
            if gone:
                return done("contradicted", f"{h.qual} no longer raises it: {gone[0]} was taken out", _box(h))
            if h.d is not None:
                try:
                    have = [r for r in facts(h.d)["raises"] if names(r)]
                except Exception:
                    have = []
                if have:
                    return done("supported", f"{h.qual} has: {have[0]} (it did before this PR too)"
                                if h.status == "modified" else f"{h.qual} has: {have[0]}", _box(h))
        # Exceptions travel up from library calls and from what it calls, which prmap does not follow: no
        # raise of its own is not evidence that it cannot raise (open() raising OSError).
        return done("not_checkable", f"{ha[0].qual}'s own code has no raise or throw of {name}; one from a library "
                                     "call or a method it calls cannot be seen", _box(ha[0]))

    if kind == "calls":
        # Among what a calls: `close` in "catalog() calls close()" is the close catalog reaches, whichever
        # class it is on.
        want = norm(b)
        last = want.rsplit(".", 1)[-1]
        for h in ha:
            for c in g.callees(h):
                q = c["name"]
                if q == want or q.endswith("." + want) or q.rsplit(".", 1)[-1] == last:
                    sure = "" if c["confidence"] == "sure" else f" (inferred: {c.get('why') or 'by name only'})"
                    box = g.box_at.get((c["path"], c["line"]))
                    return done("supported", f"{h.qual} calls {q} at {h.path}:{c.get('call_line') or c['line']}{sure}",
                                box["id"] if box else _box(h))

    if kind == "calls" and _builtin(norm(b), ha[0]):
        return done("not_checkable", f"{norm(b)} is the language's own, not code in this repository", _box(ha[0]))

    hb, why_b = _one(g, b)
    if not hb:
        return done("not_found" if g.full else "not_checkable", why_b)

    if kind == "calls":
        for h2 in hb:
            for c in g.callers(h2):
                d = c.get("def")
                if any((d is not None and h.d is d) or (h.path == c["path"] and h.line <= c["line"] <= h.end)
                       for h in ha):
                    sure = "" if c["confidence"] == "sure" else f" (inferred: {c.get('why') or 'by name only'})"
                    return done("supported", f"{c['name']} calls {h2.qual} at {_where(c)}{sure}", _box(h2))
        for h, h2, line in ((h, h2, g.unclear_in(h, h2)) for h in ha for h2 in hb):
            if line:
                return done("not_checkable", f"{h.qual} calls a method named {h2.qual.rsplit('.', 1)[-1]} at {h.path}:{line}, "
                                             f"but prmap could not tell whether it is {h2.qual}", _box(h2))
        n = sum(len(g.callees(h)) for h in ha)
        return done("not_found", f"prmap found no call from {ha[0].qual} to {norm(b)} ({ha[0].qual} makes {n} "
                                 "calls prmap resolved; a call made through a value, such as a callback or "
                                 "Reflect.apply, is not seen)", _box(ha[0]))

    if kind in ("breaks", "fits"):
        for h2 in hb:
            if not (h2.box and h2.box.get("sig_changed")):
                continue
            for c in g.callers(h2):
                d = c.get("def")
                if any((d is not None and h.d is d) or (h.path == c["path"] and h.line <= c["line"] <= h.end)
                       for h in ha):
                    if c.get("fit") is None:
                        return done("not_checkable", f"prmap could not tell whether {_where(c)} fits", _box(h2))
                    breaks = c["fit"] == "breaks"
                    ev = (f"{c['name']} at {_where(c)}: {c['fit_reason']}" if breaks
                          else f"{c['name']} at {_where(c)} still fits {h2.box['sig']}")
                    return done("supported" if breaks == (kind == "breaks") else "contradicted", ev, _box(h2))
            return done("not_found", f"prmap found no call from {ha[0].qual} to {h2.qual}", _box(h2))
        return done("contradicted" if kind == "breaks" else "supported",
                    f"{hb[0].qual}'s signature did not change in this PR", _box(hb[0]))

    if kind == "reaches":
        for h2 in hb:
            r = g.reach(h2) or {}
            for e in r.get("ends") or []:
                names = [st["name"] for st in e["steps"]]
                label = e.get("label") or ""
                if any(norm(a) in (n, n.rsplit(".", 1)[-1]) for n in names) or (label and norm(a) in label):
                    path = " -> ".join([*names, h2.qual])
                    return done("supported", f"{label + ': ' if label else ''}{path}", _box(h2))
        return done("not_found", f"prmap traced no chain from {ha[0].qual} to {hb[0].qual}", _box(hb[0]))
    return done("not_checkable", "")


_PY_BUILTINS = set(dir(builtins))
_JS_GLOBALS = {"setTimeout", "setInterval", "clearTimeout", "clearInterval", "fetch", "parseInt", "parseFloat",
               "JSON.parse", "JSON.stringify", "Promise.all", "Promise.race", "Object.keys", "Array.from",
               "structuredClone", "queueMicrotask", "require"}


def _builtin(name: str, h: Hit) -> bool:
    lang = h.d.lang if h.d is not None else (h.box or {}).get("lang", "")
    if lang == "python":
        return name in _PY_BUILTINS
    if lang in ("javascript", "typescript", "tsx"):
        return name in _JS_GLOBALS
    return False


def _box(h: Hit) -> str | None:
    return h.box["id"] if h.box else None


def keep(review: dict, claim: dict) -> dict:
    claim = {k: claim.get(k) for k in ("kind", "a", "b", "verdict", "evidence", "box", "at", "source", "quote", "by",
                                       "comment")}
    claim["at"] = time.strftime("%Y-%m-%d %H:%M")
    claims = [c for c in review.setdefault("claims", [])
              if (c.get("kind"), c.get("a"), c.get("b"), c.get("source")) !=
              (claim["kind"], claim["a"], claim["b"], claim["source"])]
    review["claims"] = [*claims, claim]
    return claim


# ---- reading claims out of review comments

AI_REVIEWERS = ("chatgpt-codex-connector[bot]", "claude[bot]", "coderabbitai[bot]", "Copilot",
                "copilot-pull-request-reviewer[bot]", "gemini-code-assist[bot]", "greptile-apps[bot]",
                "cursor[bot]", "sourcery-ai[bot]", "qodo-merge-pro[bot]")

CODE = re.compile(r"`([^`\n]{1,120})`")
CALLED = re.compile(r"(?<![\w.`])((?:[A-Za-z_][\w]*\.)*[A-Za-z_]\w*)\(\)")
FENCE = re.compile(r"```.*?```", re.S)
NOISE = re.compile(r"<!--.*?-->|<details>.*?</details>|<sub>.*?</sub>|!\[[^\]]*\]\([^)]*\)", re.S)


def planted_for_a_trial(text: str) -> int:
    return len(text)


def called_names(text: str) -> list[str]:
    """Names a comment writes as calls (`foo()`, `Foo.bar(x)`, foo()): methods, not fields, types or values."""
    body = FENCE.sub(" ", NOISE.sub(" ", text))
    raw = [c for c in CODE.findall(body) if re.match(r"[\w.:#>-]+\(", c)] + CALLED.findall(body)
    return list(dict.fromkeys(n for n in map(norm, raw) if n and re.fullmatch(r"[A-Za-z_][\w.]*", n) and len(n) > 2))


def unknown_methods(g: Graph, body: str) -> list[str]:
    """Class.method names a comment writes as calls, where the class is in this repository and has no such
    method: a renamed method, or one the reviewer made up. A name from a library is not counted: its class is
    not in the repository."""
    if not g.full:
        return []
    owners: dict[str, set[str]] = {}
    for d in g.defs:
        if d.container:
            owners.setdefault(d.container.rsplit(".", 1)[-1], set()).add(d.name)
    out = []
    for n in called_names(body):
        if "." not in n:
            continue
        cls, meth = n.rsplit(".", 1)
        cls = cls.rsplit(".", 1)[-1]
        if cls in owners and meth not in owners[cls] and not g.find(n, strict=True):
            out.append(n)
    return out


def names_in(text: str, most: int) -> list[str]:
    """Code names a comment mentions: `foo`, `Foo.bar()`, `self.x.save(a)`, and bare calls written foo()."""
    body = FENCE.sub(" ", NOISE.sub(" ", text))
    found = []
    for raw in CODE.findall(body) + CALLED.findall(body):
        n = norm(raw)
        if (n and re.fullmatch(r"[A-Za-z_][\w.]*", n) and len(n) > 2 and not n.isupper()
                and not re.fullmatch(r"(true|false|null|None|nil|self|this|return|await|async)", n)):
            found.append(n)
    return list(dict.fromkeys(found))


# Phrases that put a claim between two names, or on one. {A} and {B} are names found in the comment; "this" is
# the method the comment sits in.
_N = r"`?([A-Za-z_][\w.]*)(?:\([^)]*\))?`?"
PATTERNS = [
    ("calls", re.compile(_N + r"\s+(?:still\s+|also\s+|now\s+)?(?:calls|invokes)\s+" + _N, re.I), (0, 1)),
    ("calls", re.compile(_N + r"\s+(?:is|are)\s+(?:still\s+)?(?:called|invoked|used)\s+(?:by|from|in)\s+" + _N, re.I), (1, 0)),
    ("never_called", re.compile(_N + r"\s+(?:is|are)\s+(?:now\s+)?(?:never|no longer|not)\s+(?:called|used|invoked|referenced)", re.I), (0,)),
    ("never_called", re.compile(_N + r"\s+(?:is|are|becomes?)\s+(?:now\s+)?(?:unused|dead code|unreachable)", re.I), (0,)),
    ("raises", re.compile(_N + r"\s+(?:can\s+|may\s+|will\s+|now\s+|could\s+)?(?:raises?|throws?)\s+(?:an?\s+)?" + _N, re.I), (0, 1)),
]
PATTERNS += [
    ("never_called", re.compile(_N + r"\s+has\s+no\s+(?:other\s+|remaining\s+)?(?:callers|call sites|usages)", re.I), (0,)),
    ("never_called", re.compile(r"\bnothing\s+(?:else\s+)?(?:in\s+(?:the|this)\s+(?:repo|repository|codebase)\s+)?(?:calls|uses)\s+" + _N, re.I), (0,)),
    ("calls", re.compile(r"\bthe\s+only\s+callers?\s+of\s+" + _N + r"\s+(?:is|are)\s+" + _N, re.I), (1, 0)),
]
# The method the comment sits on, named "this method" or "it".
_ANCHOR_CALLS = re.compile(r"\b(?:this|the)\s+(?:method|function|helper|handler|wrapper|constructor)\s+(?:still\s+|now\s+|also\s+|only\s+)?"
                           r"(?:calls|invokes)\s+" + _N, re.I)
_ANCHOR_CALLED = re.compile(r"\b(?:it|this\s+(?:method|function|helper))\s+is\s+(?:only\s+)?(?:called|invoked)\s+(?:only\s+)?(?:from|by)\s+" + _N, re.I)
_THIS_UNUSED = re.compile(r"\b(?:this|the)\s+(?:method|function|helper)\s+is\s+(?:now\s+)?(?:never called|unused|dead code|not called anywhere)", re.I)
_BREAKS = re.compile(r"\b(?:break|breaks|breaking|will fail|would fail|no longer (?:compiles|fits|matches))\b", re.I)
_CALLERS_WORD = re.compile(r"\b(?:callers?|call sites?|invocations?|usages?)\b", re.I)


def claims_in(g: Graph, body: str, anchor: Hit | None) -> list[tuple[str, str, str | None, str]]:
    """(kind, a, b, quote) for each claim the comment makes that the graph can check."""
    text = FENCE.sub(" ", NOISE.sub(" ", body))
    out = []
    for kind, pat, order in PATTERNS:
        for m in pat.finditer(text):
            names = [norm(m.group(i + 1)) for i in order]
            # Only names written as code (`foo`, foo()) that mean a method of this repo: "It then calls" names no
            # method `then`, and part.get(...) is a dict's get. An exception's name need not be in the repo.
            code = [_codey(text, m, i + 1) for i in order]
            if not all(code) or not all(g.find(n, strict=True) for n in (names[:1] if kind == "raises" else names)):
                continue
            quote = _sentence(text, m.start())
            out.append((kind, names[0], names[1] if len(names) > 1 else None, quote))
    if anchor is not None:
        here = f"{anchor.path}:{anchor.line}"
        for pat, kind_of in ((_ANCHOR_CALLS, lambda n: ("calls", here, n)), (_ANCHOR_CALLED, lambda n: ("calls", n, here))):
            for m in pat.finditer(text):
                n = norm(m.group(1))
                if _codey(text, m, 1) and g.find(n, strict=True):
                    out.append((*kind_of(n), _sentence(text, m.start())))
    if anchor is not None and _THIS_UNUSED.search(text):
        out.append(("never_called", f"{anchor.path}:{anchor.line}", None, _sentence(text, _THIS_UNUSED.search(text).start())))
    if anchor is not None and anchor.box and anchor.box.get("sig_changed"):
        m = _BREAKS.search(text)
        if m and _CALLERS_WORD.search(text):
            for n in names_in(text):
                hits = g.find(n, strict=True)
                if hits and hits[0].qual != anchor.qual:
                    out.append(("breaks", n, f"{anchor.path}:{anchor.line}", _sentence(text, m.start())))
    seen, uniq = set(), []
    for c in out:
        if c[:3] not in seen:
            seen.add(c[:3])
            uniq.append(c)
    return uniq


def _codey(text: str, m: re.Match, group: int) -> bool:
    a, b = m.span(group)
    return (a > 0 and text[a - 1] == "`") or text[b:b + 1] == "(" or text[b:b + 2] == "`("


def _sentence(text: str, at: int) -> str:
    start = max(text.rfind(". ", 0, at), text.rfind("\n", 0, at)) + 1
    ends = [i for i in (text.find(". ", at), text.find("\n", at)) if i != -1]
    end = min(ends) + 1 if ends else len(text)
    s = " ".join(text[start:end].split())
    return s if len(s) <= 240 else s[:239] + "…"


def comments(slug: str, number: int, everyone: bool = False) -> list[dict]:
    """The PR's inline review comments and review bodies, by AI reviewers (or by everyone), via gh."""
    if number < 1:
        raise ValueError(f"no pull request {number}")
    out = []
    raw = gitio.run(["gh", "api", f"repos/{slug}/pulls/{number}/comments", "--paginate"], timeout=60)
    for c in _pages(raw):
        login = (c.get("user") or {}).get("login", "")
        if c.get("in_reply_to_id") or not (everyone or login in AI_REVIEWERS):
            continue
        out.append({"author": login, "path": c.get("path"), "line": c.get("line") or c.get("original_line"),
                    "outdated": c.get("line") is None, "url": c.get("html_url"), "body": c.get("body") or ""})
    raw = gitio.run(["gh", "api", f"repos/{slug}/pulls/{number}/reviews", "--paginate"], timeout=60)
    for r in _pages(raw):
        login = (r.get("user") or {}).get("login", "")
        if (r.get("body") or "").strip() and (everyone or login in AI_REVIEWERS):
            out.append({"author": login, "path": None, "line": None, "outdated": False, "url": r.get("html_url"),
                        "body": r["body"]})
    return out


def _pages(raw: str) -> list[dict]:
    """gh --paginate prints one JSON array per page, back to back."""
    out, dec, i = [], json.JSONDecoder(), 0
    raw = raw.strip()
    while i < len(raw):
        part, i = dec.raw_decode(raw, i)
        out += part if isinstance(part, list) else [part]
        while i < len(raw) and raw[i].isspace():
            i += 1
    return out


def referee(g: Graph, items: list[dict]) -> list[dict]:
    """Each comment with the claims read from it and the graph's verdict on each."""
    out = []
    for c in items:
        anchor = None
        if c.get("path"):
            file = g.path_of(c["path"])
            if file and c.get("line") and not c.get("outdated"):
                d = g.def_at(file, int(c["line"]))
                anchor = g._hit(d) if d is not None else None
        found = claims_in(g, c["body"], anchor)
        checked = []
        for kind, a, b, quote in found:
            got = check(g, kind, a, b)
            if got["verdict"] == "not_found" and kind in ("calls", "raises", "reaches", "breaks", "fits") \
                    and not (g.find(a) and (b is None or g.find(b) or kind == "raises")):
                got = {**got, "verdict": "not_checkable"}  # a name prmap does not know: likely not code here
            if c.get("outdated") and got["verdict"] in ("not_found", "contradicted"):
                # Written about an earlier commit: the head may have changed what it describes.
                got = {**got, "verdict": "not_checkable",
                       "evidence": got["evidence"] + " (at the head commit; the comment is on an earlier one)"}
            checked.append({**got, "quote": quote})
        names = names_in(c["body"])
        missing = unknown_methods(g, c["body"])
        out.append({**c, "anchor": anchor.qual if anchor else None, "box": _box(anchor) if anchor else None,
                    "names": names, "unknown_names": missing, "claims": checked})
    return out
