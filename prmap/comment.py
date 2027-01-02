"""The comment prmap leaves on a pull request: `prmap comment MAP.html` turns a map written earlier into a short
report in GitHub's Markdown, and with --post puts it on the PR. action.yml runs it on every PR.

One comment per PR: a later push rewrites it, so it never describes an old commit and nobody is notified twice.
What it says is what `prmap self-check` says (selfcheck.findings); this file only words it for GitHub.

The code, names and paths in it are the PR author's, so they are shown as code or escaped: they cannot add
links, mention people or hide the rest of the comment."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

from . import gitio
from .render import model_of
from .selfcheck import _n, findings

MARKER = "<!-- prmap: review -->"
MAX_BODY = 60_000  # characters; GitHub refuses a comment over 65,536
LIMITS = [(10, 20, 6), (10, 10, 3), (5, 5, 1)]  # breaks, things to look at, callers each: the first that fits
MAX_DRAWN = 8      # boxes in the diagram; with more it is taller than a screen
WORTH_DRAWING = 3  # fewer calls than this, with none broken, say nothing the list does not
HOME = "https://github.com/Rubix982/prmap"


# ---- wording it

def code(s: str, limit: int = 160) -> str:
    """Text as inline code, whatever it holds: no Markdown, HTML or @mention in it takes effect."""
    s = " ".join(_valid(s).split())
    if len(s) > limit:
        s = s[:limit - 1] + "…"
    if not s:
        return ""
    fence = "`" * (max((len(r) for r in re.findall(r"`+", s)), default=0) + 1)
    pad = " " if s[0] == "`" or s[-1] == "`" else ""
    return f"{fence}{pad}{s}{pad}{fence}"


def _valid(s: str) -> str:
    """Bytes that were not UTF-8 are kept as lone surrogates (gitio._decode), which JSON for GitHub cannot hold."""
    return s.encode("utf-8", "replace").decode("utf-8")


def plain(s: str) -> str:
    """Text as text: Markdown and HTML escaped, and a zero-width space where GitHub would make a link of it
    (@name, #12, a URL)."""
    s = " ".join(_valid(s).split())
    s = re.sub(r"([\\`*_{}\[\]<>|~&])", r"\\\1", s)
    return re.sub(r"(@|#(?=\d)|:(?=//)|www(?=\.))", "\\1\u200b", s)


def place(meta: dict, path: str, line: int | None, side: str = "head") -> str:
    """path:line, linked to that line at the commit the map was made from."""
    where = f"{path}:{line}" if line else path
    sha = meta.get(f"{side}_sha")
    if not meta.get("slug") or not sha:
        return code(where)
    url = f"https://github.com/{meta['slug']}/blob/{sha}/{quote(_valid(path))}" + (f"#L{line}" if line else "")
    return f"[{code(where)}]({url})"


def item(meta: dict, f: dict, callers: int) -> list[str]:
    text = f["text"]
    if f["kind"] == "signature" and f.get("sigs"):  # two signatures in a sentence are hard to tell apart
        text = text.replace(" ({} -> {})".format(*f["sigs"]), "")
    said = (f"**{code(f['method'])}** {plain(text[len(f['method']):])}" if text.startswith(f["method"])
            else plain(text))
    out = [f"- {said}"]
    if f["kind"] == "signature" and f.get("sigs"):
        out += [f"  - {when}: {code(sig, 240)}" for when, sig in zip(("before", "now"), f["sigs"])]
    for c in f["callers"][:callers]:
        line = f"  - {place(meta, c['path'], c['line'])} in {code(c['name'])}"
        if (c.get("code") or "").strip():
            line += f": {code(c['code'])}"
        if c.get("fit") == "breaks" and c.get("fit_reason"):
            line += f" ({plain(c['fit_reason'])})"
        out.append(line)
    places = f.get("places") or []
    out += [f"  - {place(meta, p['path'], p['line'])}" + (f": {code(p['code'])}" if p.get("code") else "")
            for p in places[:callers]]
    more = max(len(f["callers"]) - callers, 0) + max(len(places) - callers, 0)
    if more:
        out.append(f"  - and {more} more, on the map")
    return out


def listed(meta: dict, items: list[dict], most: int, callers: int) -> list[str]:
    out = [line for f in items[:most] for line in item(meta, f, callers)]
    if len(items) > most:
        out.append(f"- and {len(items) - most} more, on the map")
    return out


# ---- the diagram: GitHub draws Mermaid in a comment, and runs no HTML of ours there

def label(s: str, limit: int = 30) -> str:
    """Text for a Mermaid label. Everything but letters, digits and a few marks becomes a character code, so a name
    cannot end the label, the diagram or the code block."""
    s = " ".join(_valid(s).split())
    if len(s) > limit and "/" in s:
        s = s[1 - limit:]
        s = "…" + (s[s.index("/"):] if "/" in s else s)  # a path keeps its end, cut between folders
    elif len(s) > limit:
        s = s[:limit - 1] + "…"
    return re.sub(r"[^\w ./:,()…-]|_", lambda m: f"#{ord(m.group())};", s)


def diagram(model: dict, found: dict) -> list[str]:
    """The calls behind the findings, callers on the left: broken ones first and in red. Empty when a drawing would
    add nothing."""
    boxes = {b["id"]: b for b in model["boxes"]}
    calls: list[tuple[dict, dict, str]] = []  # caller, changed method's box, what breaks ("" if nothing)
    for group, broken in ((found["breaks"], True), (found["look"], False)):
        rows = [(f, sorted(f["callers"], key=lambda c: bool(c["test"]))) for f in group if f.get("box") in boxes]
        for i in range(max((len(cs) for _, cs in rows), default=0)):  # one caller of each finding, then a second
            for f, cs in rows:
                if i < len(cs):
                    why = ("calls a removed method" if f["kind"] == "removed" else
                           "doesn't fit" + (f": {cs[i]['fit_reason']}" if cs[i].get("fit_reason") else ""))
                    calls.append((cs[i], boxes[f["box"]], why if broken else ""))
    if not calls or (len(calls) < WORTH_DRAWING and not found["breaks"]):
        return []

    names: dict[tuple, str] = {}  # what a box stands for -> its name in the diagram
    inside, outside, arrows, red, seen, left = [], [], [], [], set(), 0
    for c, b, why in calls:
        to, by = ("box", b["id"]), (("box", c["id"]) if c["touched"] else ("code", c["path"], c["name"]))
        if (by, to) in seen:
            continue
        seen.add((by, to))
        if len(names) + len({to, by} - set(names)) > MAX_DRAWN:
            left += 1
            continue
        for key in (to, by):
            if key in names:
                continue
            names[key] = f"n{len(names)}"
            if key[0] == "box":
                m = boxes[key[1]]
                sign = {"added": "+", "deleted": "−"}.get(m["status"], "~")
                inside.append(f'    {names[key]}["#{ord(sign)};#160;{label(m["qual"])}"]')
            else:
                outside.append(f'    {names[key]}["{label(c["name"])}<br/>{label(c["path"] + ":" + str(c["line"]))}"]')
        if why:
            red.append(len(arrows))
        line = "-->" if c["confidence"] == "sure" else "-.->"
        arrows.append(f"  {names[by]} {line}" + (f'|"{label(why, 60)}"|' if why else "") + f" {names[to]}")
    out = ["```mermaid", "flowchart LR"]
    if outside:
        out += ['  subgraph outside["Outside this PR"]', *outside, "  end"]
    out += ['  subgraph inside["Changed in this PR"]', *inside, "  end", *arrows]
    if red:
        out.append(f"  linkStyle {','.join(map(str, red))} stroke:#d1242f,stroke-width:3px")
    out.append("```")
    if left:
        out += ["", f"and {_n(left, 'more call')}, on the map."]
    return out


def changed(model: dict) -> list[dict]:
    return [b for b in model["boxes"] if b["status"] in ("added", "modified", "deleted")]


def body(model: dict, map_url: str | None = None) -> str:
    """The whole comment."""
    found = findings(model)
    # A removed method still called is listed with its callers; that those files still name it
    # (the import, say) is the same news.
    told = {(f["method"], c["path"]) for f in found["breaks"] + found["look"] if f["kind"] == "removed"
            for c in f["callers"]}
    found["look"] = [f for f in found["look"] if f["kind"] != "mentioned" or not f["places"]
                     or any((f["method"], p["path"]) not in told for p in f["places"])]
    for most_breaks, most_look, callers in LIMITS:
        out = _body(model, found, map_url, most_breaks, most_look, callers)
        if not map_url:  # nothing to open, so don't send the reader there
            out = re.sub(r"^((?:  )?- and \d+ more|and \d+ more calls?), on the map\b", r"\1", out, flags=re.M)
        if len(out) <= MAX_BODY:
            return out
    return _body(model, found, map_url, 0, 0, 0)


def _body(model: dict, found: dict, map_url: str | None, most_breaks: int, most_look: int, callers: int) -> str:
    meta, boxes = model["meta"], changed(model)
    breaks, look = found["breaks"], found["look"]
    partly = model.get("partly_read") or {}
    incomplete = bool(partly.get("changed") or model.get("stopped_early"))
    if breaks:
        head = f"{_n(len(breaks), 'change')} in this PR {'breaks' if len(breaks) == 1 else 'break'} code outside it"
    elif not boxes:
        head = "no method changed in this PR"
    else:
        head = "no broken caller found outside this PR" + (", but the map is incomplete" if incomplete else "")
    outside = {(c["path"], c["name"]) for b in boxes for c in b["callers"] if not c["touched"]}
    out = [MARKER, f"### prmap: {head}", ""]
    if boxes:
        files = len({b["path"] for b in boxes})
        size = (f"{_n(len(boxes), 'method')} changed in {_n(files, 'file')}, called from "
                f"{_n(len(outside), 'place')} outside this PR.")
        out.append(size + (f" **[Open the map]({map_url})**" if map_url else ""))
    drawing = diagram(model, found) if callers else []
    if drawing:
        out += ["", *drawing]
    if breaks:
        out += ["", "**Breaks**", "", *listed(meta, breaks, most_breaks, callers)]
    if look:
        out += ["", f"<details{'' if breaks else ' open'}><summary><b>Worth a look</b> ({len(look)})</summary>", "",
                *listed(meta, look, most_look, callers), "", "</details>"]
    if model.get("stopped_early"):
        out += ["", "prmap ran out of time on this PR, so some callers may be missing."]
    if partly.get("total"):
        mine = len(partly.get("changed") or [])
        out += ["", f"prmap could not read {_n(partly['total'], 'file')} fully"
                    + (f", {mine} of them changed here" if mine else "") + ", so callers there may be missing."]
    sha = (meta.get("head_sha") or "")[:8]
    out += ["", f"<sub>Read from the code at {sha} by [prmap]({HOME}), without a language model. It can miss callers: "
                f"[known limits]({HOME}/blob/main/docs/known-limits.md).</sub>"]
    return "\n".join(out) + "\n"


# ---- putting it on the PR

def gh(args: list[str], data: dict | None = None) -> str:
    """gh, with `data` as the JSON body of an API request."""
    try:
        proc = subprocess.run(["gh", *args], input=json.dumps(data).encode() if data is not None else None,
                              capture_output=True, timeout=gitio.GH_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise gitio.GitError(f"gh {' '.join(args[:2])} failed: {e}") from None
    if proc.returncode != 0:
        raise gitio.GitError(f"gh {' '.join(args[:2])} failed:\n{proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout.decode("utf-8", "replace")


def ours(slug: str, number: int) -> int | None:
    """The id of the comment prmap left on this PR before. Only one written by the same login counts: anyone can
    paste the marker into a comment of their own, which must not be overwritten."""
    data = json.loads(gh(["pr", "view", str(number), "-R", slug, "--json", "comments"]))
    for c in data.get("comments") or []:
        m = re.search(r"#issuecomment-(\d+)$", c.get("url") or "")
        if m and c.get("viewerDidAuthor") and (c.get("body") or "").startswith(MARKER):
            return int(m.group(1))
    return None


def post(model: dict, text: str, pr: str) -> str:
    """Write the comment on `pr` (its link), or rewrite the one already there. The map must be of that PR: a map file
    from someone else must not choose where your login comments. A PR that changes no method gets no comment, unless
    an earlier push left one to correct. Returns a line saying what happened."""
    meta = model["meta"]
    slug, number = meta.get("slug"), meta.get("pr")
    if not (slug and number and gitio.SLUG.match(slug)):
        raise gitio.GitError("This map was not made from a GitHub pull request, so there is nowhere to post it.")
    m = gitio.PR_URL.search(pr)
    if not m:
        raise gitio.GitError(f"{pr!r} is not a pull request's link.")
    if (f"{m.group(1)}/{m.group(2)}".lower(), int(m.group(3))) != (slug.lower(), int(number)):
        raise gitio.GitError(f"This map is of {slug}#{number}, not of {pr}, so nothing was posted.")
    old = ours(slug, int(number))
    if old is None and not changed(model):
        return "no method changed, so no comment was left"
    path = f"repos/{slug}/issues/comments/{old}" if old else f"repos/{slug}/issues/{int(number)}/comments"
    answer = json.loads(gh(["api", "-X", "PATCH" if old else "POST", path, "--input", "-"], {"body": text}))
    return f"{'updated' if old else 'left'} {answer.get('html_url', 'the comment')}"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="prmap comment",
        description="Turn a map of a pull request into a short comment for GitHub: what the PR breaks outside itself, "
                    "and what is worth a look. Prints it; --post PR_LINK puts it on the PR.")
    ap.add_argument("map", type=Path, help="a map written earlier, e.g. by `prmap 123 -o map.html`")
    ap.add_argument("--map-url", help="where the map can be opened, for the comment to link to")
    ap.add_argument("--post", metavar="PR_LINK",
                    help="leave the comment on this PR, which the map must be of, as your gh login; or update the one "
                         "it left before")
    ap.add_argument("--lines", action="store_true",
                    help="with --post: also comment on the changed lines that break or change something, at most 5 at a time")
    args = ap.parse_args(argv)
    try:
        model = model_of(args.map.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        print(f"prmap: {args.map}: {e}", file=sys.stderr)
        return 1
    if model is None or "boxes" not in model:
        print(f"prmap: {args.map} is not a prmap map", file=sys.stderr)
        return 1
    text = body(model, args.map_url)
    sys.stdout.write(text)
    if (page := os.environ.get("GITHUB_STEP_SUMMARY")):  # in a workflow: the run's own page shows it too
        with open(page, "a", encoding="utf-8") as f:
            f.write(text)
    if args.post is None:
        return 0
    try:
        print(f"prmap: {post(model, text, args.post)}", file=sys.stderr)
        if args.lines:
            from . import lines  # which words its comments with this file
            try:
                print(f"prmap: {lines.post(model, args.map_url)}", file=sys.stderr)
            except gitio.GitError as e:  # the report is out; a run that only missed these does not fail the PR
                print(f"{'::warning::' if os.environ.get('GITHUB_ACTIONS') else ''}prmap: no line comments: "
                      f"{' '.join(str(e).split())}", file=sys.stderr)
    except gitio.GitError as e:
        if os.environ.get("GITHUB_ACTIONS") and "Resource not accessible by integration" in str(e):
            # A PR from a fork: GitHub gives its workflow a token that can only read. The run's page has the report.
            print("prmap: this run may not comment (a PR from a fork, or no `pull-requests: write`); "
                  "the report is on the run's summary page", file=sys.stderr)
            return 0
        print(f"prmap: {e}", file=sys.stderr)
        return 1
    return 0
