"""Comments on the changed lines themselves: `prmap comment MAP.html --post PR_LINK --lines`.

The comment under the PR (comment.py) is easy to miss. These sit in the diff, where the reviewer is reading, so they
must earn it: only what prmap knows (a caller that breaks, a method that can now fail or come back empty for callers the
PR leaves alone, new code nothing calls), never what it could not tell, and at most MAX_LINES at a time. That a method
returns another expression than before stays under the PR: on 38 real PRs most such comments repeated the line they were on.

They go out as one review, so one notification. A later push edits the comment a finding already has; when the finding
is gone, the comment says so. Nothing is approved, requested or resolved."""

from __future__ import annotations

import hashlib
import json
import re

from . import comment
from .selfcheck import findings

MAX_LINES = 5
CALLERS = 5
KINDS = ("removed", "signature", "behaviour", "unused")
ASK = {"removed": "Change or remove these calls.",
       "signature": "Change these calls, or keep the old way of calling it working.",
       "behaviour": "Check that these callers expect it.",
       "unused": "If a later change will use it, ignore this."}
MARK = re.compile(r"<!-- prmap: line ([0-9a-f]{12}) -->")
GONE = "**No longer found**"
THREADS = """query($owner:String!,$name:String!,$number:Int!,$endCursor:String){ repository(owner:$owner,name:$name){
 pullRequest(number:$number){ headRefOid reviewThreads(first:100,after:$endCursor){ pageInfo{hasNextPage endCursor}
 nodes{ comments(first:1){nodes{databaseId body viewerDidAuthor}}}}}}}"""


def worth_a_line(model: dict) -> list[dict]:
    """The findings that go on a line, the most certain and harmful first."""
    found = findings(model)
    sure = found["breaks"] + [f for f in found["look"] if f["kind"] == "unused" or
                              f["kind"] == "behaviour" and _box(model, f).get("can_now")]
    return sorted((f for f in sure if f.get("box") and f["kind"] in KINDS),
                  key=lambda f: f not in found["breaks"] and 1 + KINDS.index(f["kind"]))


def key_of(model: dict, f: dict) -> str:
    """The same for the same finding after another push, whatever its line, callers or wording became."""
    b = _box(model, f)
    return hashlib.sha256("\0".join((f["kind"], b["path"], b["qual"])).encode("utf-8", "replace")).hexdigest()[:12]


def _box(model: dict, f: dict) -> dict:
    return next(b for b in model["boxes"] if b["id"] == f["box"])


def shown(patch: str) -> dict[str, dict[int, tuple[str, str]]]:
    """The lines of a file GitHub shows in the diff, the only ones it takes a comment on: side -> line -> (sign, text)."""
    out: dict[str, dict] = {"LEFT": {}, "RIGHT": {}}
    old = new = 0
    for row in patch.split("\n"):
        if (m := re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", row)):
            old, new = int(m.group(1)), int(m.group(2))
        elif row[:1] == "-":
            out["LEFT"][old] = ("-", row[1:])
            old += 1
        elif row[:1] == "+":
            out["RIGHT"][new] = ("+", row[1:])
            new += 1
        elif row[:1] == " ":
            out["RIGHT"][new] = (" ", row[1:])
            old, new = old + 1, new + 1
    return out


def anchor(b: dict, kind: str, files: list[dict]) -> dict | None:
    """Where in the diff a finding goes, or None when GitHub shows no line of its method (a diff too large, say)."""
    side = "LEFT" if b["status"] == "deleted" else "RIGHT"
    file = next((f for f in files if f["filename"] == b["path"]), None) or (
        next((f for f in files if f.get("previous_filename") == b["path"]), None) if side == "LEFT" else None)
    if file is None or not file.get("patch"):
        return None
    rows = {n: r for n, r in shown(file["patch"])[side].items() if b["line"] <= n <= (b["end"] or b["line"])}
    changed = [n for n, (sign, text) in rows.items() if sign != " " and not re.match(r"\s*(?:#|//|/?\*|$)", text)]
    at = None
    if kind == "behaviour":  # the line that raises or returns it, when it is one of the changed ones
        verb, what, _ = b["can_now"][0]
        start = re.match(r"[\w.]*", what).group() or what[:20]  # the rest may be on the lines below
        said = [rf"\breturn\b\s*\(?{re.escape(what[:40])}" if verb == "return" else rf"\b(?:raise|throw|panic!?)\b.*{re.escape(start)}",
                re.escape(start) if len(start) > 3 else None]
        at = next((n for w in said if w for n in changed if re.search(w, rows[n][1])), None)
    elif b["line"] in changed:
        at = b["line"]
    at = at or next(iter(changed), None) or next(iter(rows), None)
    return {"path": file["filename"], "line": at, "side": side} if at else None


def text_of(model: dict, f: dict, map_url: str | None) -> str:
    meta = model["meta"]
    first, *rest = comment.item(meta, f, CALLERS)
    if f["kind"] == "behaviour":
        news = _box(model, f)["can_now"]
        verb, what, when = news[0]
        first = (f"- **{comment.code(f['method'])}** can now {verb} {comment.code(what)}" + (f" when {comment.code(when)}" if when else "")
                 + (f" (and {len(news) - 1} more)" if len(news) > 1 else "")
                 + f". {comment._n(len(f['callers']), 'caller')} outside this PR:")
    if not map_url and rest:
        rest[-1] = re.sub(r"^(  - and \d+ more), on the map$", r"\1", rest[-1])
    out = [f"<!-- prmap: line {key_of(model, f)} -->", first[2:], "", *(x[2:] for x in rest), *([""] if rest else []), ASK[f["kind"]], "",
           f"<sub>[prmap]({comment.HOME}), from the call graph, without a language model."
           + (f" [Open the map]({map_url})" if map_url else "") + "</sub>"]
    return "\n".join(out)


def post(model: dict, map_url: str | None = None) -> str:
    """Bring the PR's line comments up to date with the map, which comment.post has checked is of this PR. Returns a
    line saying what happened."""
    meta = model["meta"]
    slug, number = meta["slug"], int(meta["pr"])
    owner, name = slug.split("/")
    pages = json.loads(comment.gh(["api", "graphql", "--paginate", "--slurp", "-f", f"query={THREADS}", "-f", f"owner={owner}",
                                   "-f", f"name={name}", "-F", f"number={number}"]))
    prs = [p["data"]["repository"]["pullRequest"] for p in pages]
    if prs[0]["headRefOid"] != meta.get("head_sha"):
        return "no line comments: the PR has a newer commit than this map"
    old = {}
    for c in (c for p in prs for t in p["reviewThreads"]["nodes"] for c in t["comments"]["nodes"]):
        if c["viewerDidAuthor"] and (m := MARK.match(c["body"])):
            old[m.group(1)] = c
    found = {key_of(model, f): f for f in reversed(worth_a_line(model))}
    found = dict(reversed(found.items()))  # two with one key: the first stays
    edited = gone = 0
    for key, c in old.items():
        if key in found:
            new = text_of(model, found[key], map_url)
            # The map's link differs on every run, which alone is no news.
            if _bare(new) == _bare(c["body"]):
                continue
            edited += 1
        elif GONE in c["body"] or model.get("stopped_early"):
            continue
        else:
            was = MARK.sub("", c["body"]).strip()
            new = (f"<!-- prmap: line {key} -->\n{GONE} at {meta['head_sha'][:8]}.\n\n"
                   f"<details><summary>What it said</summary>\n\n{was}\n\n</details>")
            gone += 1
        comment.gh(["api", "-X", "PATCH", f"repos/{slug}/pulls/comments/{c['databaseId']}", "--input", "-"], {"body": new})
        c["body"] = new
    room = MAX_LINES - sum(GONE not in c["body"] for c in old.values())
    fresh = [(k, f) for k, f in found.items() if k not in old]
    new = []
    if fresh and room > 0:
        pages = json.loads(comment.gh(["api", "--paginate", "--slurp", f"repos/{slug}/pulls/{number}/files?per_page=100"]))
        files = [f for p in pages for f in p]
        for _, f in fresh:
            at = anchor(_box(model, f), f["kind"], files)
            if at and len(new) < room:
                new.append({**at, "body": text_of(model, f, map_url)})
    if new:
        comment.gh(["api", "-X", "POST", f"repos/{slug}/pulls/{number}/reviews", "--input", "-"],
                   {"commit_id": meta["head_sha"], "event": "COMMENT", "comments": new,
                    "body": f"prmap left {comment._n(len(new), 'comment')} on the lines below. The report under this PR has the rest."})
    return f"line comments: {len(new)} new, {edited} updated, {gone} no longer found"


def _bare(body: str) -> str:
    """Without what changes on every push: the map's link and the commit in links to code."""
    return re.sub(r" \[Open the map\]\([^)]*\)|/blob/[0-9a-f]{40}/", "", body.replace("\r\n", "\n")).strip()
