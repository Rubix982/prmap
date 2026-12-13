"""What a PR's description says, set against what the change does: `prmap description`.

Agent-written PRs come with agent-written descriptions, and a reviewer tends to read the description first. This
lists the changed methods and files the description names, and what the change does that it never names, the
widest-reaching first: a removed route, a method that now raises or returns something else to callers outside
the change, a changed signature, changed SQL or configuration. It also lists code the description names that the
change does not touch, or that is not in the repository at all, and checks what it claims about calls.

A name counts as named when the description writes it as code: in backticks, as a call (foo()), as a CamelCase
or snake_case word, or as a file name. A plain English word that happens to be a method's name does not count.
Nothing is sent anywhere; the PR's description is read with gh."""

from __future__ import annotations

import json
import posixpath
import re
from pathlib import Path

from . import gitio, referee
from .graph import Graph

IDENT = re.compile(r"(?<![\w./-])([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*)(?![\w/-])")
FILE = re.compile(r"(?<![\w-])([\w./-]+\.(?:py|java|go|rs|cs|ts|tsx|js|jsx|xml|yaml|yml|sql|json|toml|properties|kt))\b")
ROUTE = re.compile(r"(?:(GET|POST|PUT|DELETE|PATCH)\s+)?(/[\w{}.:-]+(?:/[\w{}.:-]+)+)")
# A description that says the change keeps behaviour as it was: checkable against what prmap reads.
SAME = re.compile(r"no (?:functional|behaviou?ral|behaviou?r|logic) changes?|(?:pure|just a|only a) refactor"
                  r"|refactor(?:ing)? only|does(?:n't| not) change (?:any |the )*behaviou?r"
                  r"|(?:keeps?|preserves?|retains?) (?:the |their |its )?(?:existing|current|same) behaviou?r"
                  r"|behaviou?r (?:is|stays|remains) (?:the same|unchanged)", re.I)


def _codelike(word: str) -> bool:
    """CamelCase with a capital inside, snake_case, or dotted: written as code even without backticks."""
    return bool(re.search(r"[a-z][A-Z]|[A-Z]{2,}[a-z]|_[a-z0-9]|\w\.\w", word)) and not word.isupper()


def named(text: str) -> tuple[set[str], set[str], set[str]]:
    """(code names, file names, route paths) the text writes as code."""
    body = referee.FENCE.sub(" ", referee.NOISE.sub(" ", text))
    names = set(referee.names_in(text))
    for m in IDENT.finditer(body):
        if _codelike(m.group(1)):
            names.add(m.group(1))
    files = {m.group(1).rsplit("/", 1)[-1] for m in FILE.finditer(body)}
    names = {n for n in names if n not in files and not any(n == f.rsplit(".", 1)[0] + "." + f.rsplit(".", 1)[1]
                                                               for f in files)}
    routes = {m.group(2).rstrip(".:") for m in ROUTE.finditer(body)}
    return names, files, routes


def compare(model: dict, g: Graph, text: str) -> dict:
    names, files, routes = named(text)
    lower = {n.lower() for n in names}
    last = {n.rsplit(".", 1)[-1].lower() for n in names}
    stems = {f.rsplit(".", 1)[0].lower() for f in files}
    changed = [b for b in model["boxes"] if b["status"] in ("added", "modified", "deleted")]

    def says(b: dict) -> str | None:
        """How the description names this method: by its name, its class, or its file; None if it does not."""
        cls = (b.get("container") or "").rsplit(".", 1)[-1]
        if b["qual"].lower() in lower or (b["name"].lower() in last and len(b["name"]) > 3):
            return "by name"
        if cls and (cls.lower() in last or cls.lower() in stems):
            return f"by its class {cls}"
        base = posixpath.basename(b["path"])
        if base in files or base.rsplit(".", 1)[0].lower() in stems:
            return f"by its file {base}"
        return None

    mentioned, missing = [], []
    for b in changed:
        how = says(b)
        (mentioned if how else missing).append((b, how))
    # What each change does, to rank what the description leaves out.
    rows = []
    for b, _ in missing:
        if b["test"]:
            continue
        what, weight = [], 0
        if b["status"] == "deleted":
            was = b.get("was_entry")
            what.append(f"removed{' (it was ' + was + ')' if was else ''}")
            weight += 50 if was else 5
            live = [c for c in b["callers"] if c["confidence"] == "sure"]
            if live:
                what.append(f"still called from {len(live)} place{'s' if len(live) > 1 else ''}")
                weight += 30
        else:
            what.append("new" if b["status"] == "added" else "changed")
        bh = b.get("behaviour") or {}
        for key, word in (("raises", "now raises"), ("returns", "now returns"), ("writes", "no longer writes")):
            items = (bh.get(key) or {}).get("before" if key == "writes" else "now") or []
            if items:
                what.append(f"{word} {items[0]}")
                weight += 10
        outside = [c for c in b["callers"] if not c["touched"] and not c["test"]]
        if b.get("sig_changed"):
            what.append(f"signature now {b['sig']}")
            weight += 10 + len(outside)
        ends = [e for e in (b.get("reach") or {}).get("ends", []) if e.get("label")]
        if ends:
            labels = [e["label"] for e in ends]
            what.append(f"reached from {len(labels)} entry point{'s' if len(labels) > 1 else ''} "
                        f"({', '.join(labels[:3])}{', …' if len(labels) > 3 else ''})")
            weight += 2 * len(labels)
        if outside:
            what.append(f"{len(outside)} caller{'s' if len(outside) > 1 else ''} outside the change")
            weight += len(outside)
        rows.append({"method": b["qual"], "box": b["id"], "path": b["path"], "line": b["line"], "what": what,
                     "weight": weight})
    rows.sort(key=lambda r: (-r["weight"], r["path"], r["line"]))
    # Changed files with no method on the map: SQL, configuration, build files.
    box_paths = {b["path"] for b in changed}
    loose = [o["path"] for o in model.get("other_changes") or [] if o["path"] not in box_paths]
    loose += [o["path"] if isinstance(o, dict) else o for o in model.get("off_map") or []]
    returned = {o["path"]: o["returned_by"] for o in model.get("other_changes") or [] if o.get("returned_by")}
    loose_missing = []
    for p in sorted(set(loose)):
        if posixpath.basename(p) in files or posixpath.basename(p).rsplit(".", 1)[0].lower() in stems:
            continue
        ret = returned.get(p)
        n = len(ret["routes"]) + ret.get("more", 0) if ret else 0
        loose_missing.append({"path": p, "note": f"{ret['class']}'s fields changed; {n} route{'s' if n != 1 else ''} "
                                                 f"return it" if ret else ""})
    # Entry points that reach the change, and whether the description names their paths.
    reached = sorted({e["label"] for b in changed for e in (b.get("reach") or {}).get("ends", []) if e.get("label")})
    route_named = [r for r in reached if any(p in r or r.split(" ", 1)[-1].endswith(p) for p in routes)]
    # Code the description names that the change does not touch, or that the repository does not have.
    on_map = {b["qual"].lower() for b in changed} | {b["name"].lower() for b in changed}
    on_map |= {(b.get("container") or "").rsplit(".", 1)[-1].lower() for b in changed}
    elsewhere, unknown = [], []
    for n in sorted(names):
        low = n.lower()
        if low in on_map or low.rsplit(".", 1)[-1] in on_map:
            continue
        hits = g.find(n, strict=True) if g.full else []
        if hits:
            if hits[0].status == "context" or not hits[0].box:
                elsewhere.append({"name": n, "where": hits[0].place(), "callers": len(g.callers(hits[0]))})
    unknown = referee.unknown_methods(g, text)
    # "No behaviour change", "read APIs keep their existing behaviour": set against the behaviour prmap read.
    same_claims = []
    body = referee.FENCE.sub(" ", referee.NOISE.sub(" ", text))
    for m in SAME.finditer(body):
        quote = referee._sentence(body, m.start())
        reads = bool(re.search(r"\bread\b|\bGET\b|query|queries|list", quote, re.I))
        against = []
        for b in changed:
            if b["test"] or b["status"] != "modified":
                continue
            bh = b.get("behaviour") or {}
            said = [f"{w} {(bh.get(k) or {}).get('before' if k == 'writes' else 'now')[0]}"
                    for k, w in (("raises", "now raises"), ("returns", "now returns"), ("writes", "no longer writes"))
                    if (bh.get(k) or {}).get("before" if k == "writes" else "now")]
            if not said:
                continue
            labels = [e["label"] for e in (b.get("reach") or {}).get("ends", []) if e.get("label")]
            if reads:  # only what read requests reach counts against a claim about reads
                labels = [lab for lab in labels if lab.startswith("GET ")]
                if not labels:
                    continue
            against.append({"method": b["qual"], "path": b["path"], "line": b["line"], "what": said,
                            "routes": labels})
        gets = sorted({(e["label"], b["qual"]) for b in changed if not b["test"] and b["status"] != "deleted"
                       for e in (b.get("reach") or {}).get("ends", []) if (e.get("label") or "").startswith("GET ")})
        same_claims.append({"quote": quote, "about_reads": reads, "against": against,
                            "gets": [{"route": r, "method": q} for r, q in gets] if reads else []})
    claims = []
    for kind, a, b, quote in referee.claims_in(g, text, None):
        got = referee.check(g, kind, a, b)
        claims.append({**got, "quote": quote})
    return {"mentioned": [{"method": b["qual"], "box": b["id"], "how": how, "test": b["test"]} for b, how in mentioned],
            "changed": len(changed), "changed_code": sum(1 for b in changed if not b["test"]),
            "missing": rows, "missing_files": loose_missing, "reached": reached, "routes_named": route_named,
            "elsewhere": elsewhere[:15], "unknown": unknown[:15], "claims": claims, "same_claims": same_claims,
            "tests_named": sum(1 for b, _ in mentioned if b["test"]), "tests": sum(1 for b in changed if b["test"]),
            "words": len(text.split())}


def compare_text(r: dict, source: str) -> str:
    paths = [row["path"] for row in r["missing"]] + [a["path"] for c in r["same_claims"] for a in c["against"]]
    base = {}
    for p in paths:
        base.setdefault(posixpath.basename(p), set()).add(p)

    def short(p: str) -> str:
        return posixpath.basename(p) if len(base.get(posixpath.basename(p), ())) == 1 else p

    out = [f"The description ({source}, {r['words']} words) against what the change does."]
    if not r["words"]:
        out.append("The description is empty, so everything below is unsaid.")
    code = [m for m in r["mentioned"] if not m.get("test")]
    out.append(f"It names {len(code)} of the {r['changed_code']} changed methods outside tests"
               + (f" (and {r['tests_named']} of {r['tests']} tests, through their class or file)" if r["tests"] else "")
               + (":" if code else "."))
    for m in code[:12]:
        out.append(f"  {m['method']} ({m['how']})")
    if len(code) > 12:
        out.append(f"  and {len(code) - 12} more")
    for c in r["same_claims"]:
        out += ["", f"It says: \"{c['quote']}\""]
        if not c["against"]:
            if c["about_reads"] and c["gets"]:
                out.append("  No method a GET request reaches raises, returns or writes anything new by prmap's "
                           "reading, but these GET routes do reach changed code; check it does what the claim says:")
                out += [f"    {x['route']} reaches {x['method']}" for x in c["gets"][:8]]
            elif c["about_reads"]:
                out.append("  No GET route reaches the changed code.")
            else:
                out.append("  prmap read no change in what the changed methods raise, return early or write; "
                           "their other changed lines are on the map.")
            continue
        out.append(f"  prmap read these changes in behaviour{' on routes GET requests reach' if c['about_reads'] else ''}:")
        for a in c["against"][:8]:
            routes = f" (from {', '.join(a['routes'][:3])}{', …' if len(a['routes']) > 3 else ''})" if a["routes"] else ""
            out.append(f"    {a['method']} {short(a['path'])}:{a['line']}: {'; '.join(a['what'])}{routes}")
        if len(c["against"]) > 8:
            out.append(f"    and {len(c['against']) - 8} more")
    if r["missing"]:
        out += ["", f"What the change does that the description does not name in code ({len(r['missing'])} methods "
                    "outside tests), the widest-reaching first:"]
        for row in r["missing"][:12]:
            out.append(f"  {row['method']} {short(row['path'])}:{row['line']}: {'; '.join(row['what'])}")
        if len(r["missing"]) > 12:
            out.append(f"  and {len(r['missing']) - 12} more")
    if r["missing_files"]:
        out += ["", "Changed files without methods that it does not name (SQL, configuration, build files):"]
        out += [f"  {f['path']}" + (f": {f['note']}" if f["note"] else "") for f in r["missing_files"][:15]]
    if r["reached"]:
        gets = sum(1 for lab in r["reached"] if lab.startswith("GET "))
        n = len(r["reached"])
        out += ["", f"{n} entry point{'s' if n != 1 else ''} reach{'' if n != 1 else 'es'} the change "
                    f"({gets} of them GET route{'s' if gets != 1 else ''}); the description "
                    f"names the path of {len(r['routes_named'])}"
                    + (f": {', '.join(r['routes_named'][:5])}." if r["routes_named"] else ".")]
    if r["elsewhere"]:
        out += ["", "Code it names that the change does not touch (context, or a sign it describes more than was done):"]
        out += [f"  {e['name']} {e['where']} ({e['callers']} callers)" for e in r["elsewhere"]]
    if r["unknown"]:
        out += ["", "Methods it names that this repository does not have at the head (renamed, or not real):"]
        out += [f"  {n}" for n in r["unknown"]]
    if r["claims"]:
        out += ["", "What it claims about calls, checked against the call graph:"]
        for c in r["claims"]:
            out += [f"  {c['verdict']}: \"{c['quote']}\"", f"    {c['evidence']}"]
    out += ["", "A name counts as named when it is written as code (backticks, foo(), CamelCase, snake_case, a file "
                "name); a description in plain words names little, which is not a fault in itself."]
    return "\n".join(out) + "\n"


def pr_description(slug: str, number: int) -> str:
    raw = gitio.run(["gh", "pr", "view", str(number), "-R", slug, "--json", "title,body"], timeout=60)
    data = json.loads(raw)
    return f"{data.get('title') or ''}\n\n{data.get('body') or ''}".strip()


def branch_description(repo: Path, base: str, head: str) -> str:
    return gitio.git(repo, "log", "--format=%B", "--end-of-options", f"{base}..{head}").strip()
