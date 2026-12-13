"""What a change touches beyond its calls, which agents otherwise go and search for.

- Names a removal may leave behind: for each removed method, constant, class or route path, whether any file
  at the head still mentions it. On removal PRs every agent grepped the whole repo for these (DolphinScheduler
  #18557, all six runs with prmap's map), at the cost of a turn each.
- Routes whose responses carry a class whose fields changed. #18560 added @JsonIgnore to User.userPassword, so
  every route that returns User sends different JSON; no call links them, so the map did not list them, and the
  agents given the map missed most of them."""

from __future__ import annotations

import re
from pathlib import Path

from . import gitio
from .entry import entry_of
from .model import Def
from .resolve import is_test_path, pretty

MIN_NAME = 6          # shorter names (get, run, list) match too much to say anything
MAX_NAMES = 40        # names searched for in one PR
MAX_HITS = 5          # places listed per name
MAX_ROUTES = 20       # routes listed per changed class
ROUTE = re.compile(r"^[A-Z]+(?:\|[A-Z]+)* /")
CONSTANT = re.compile(r"\b(?:static\s+final|const|final|readonly)\b[^=;(]*?\b([A-Z][A-Z0-9_]{3,})\s*=")
FIELD_LINE = re.compile(r"^[+-]\s*(?!import\b|package\b|using\b|//|/\*|\*|[{}]\s*$)\S")


def removed_names(boxes: list[dict], others: list[dict]) -> dict[str, str]:
    """name -> what it was: the removed methods, the routes they served, the constants and the classes of
    removed files. Only names long enough to search for."""
    out: dict[str, str] = {}
    for b in boxes:
        if b["status"] != "deleted" or b["test"]:
            continue
        out.setdefault(b["name"], "method")
        if b.get("was_entry"):
            seg = [x for x in b["was_entry"].split()[-1].split("/") if x and "{" not in x]
            if seg:
                out.setdefault(seg[-1], "route path")
    for o in others:
        if o["status"] == "deleted" and o["parsed"]:
            out.setdefault(Path(o["path"]).stem, "class")
        for h in o["hunks"]:
            for line in h["lines"]:
                if line.startswith("-"):
                    m = CONSTANT.search(line)
                    if m:
                        out.setdefault(m.group(1), "constant")
    return {n: k for n, k in list(out.items())[:MAX_NAMES] if len(n) >= MIN_NAME}


def mentions(repo: Path, head: str, names: list[str]) -> dict[str, list[dict]]:
    """For each name, the places at the head that mention it as a whole word, in any file git tracks."""
    if not names:
        return {}
    args = ["grep", "-n", "-I", "-w", "-F"]
    for n in names:
        args += ["-e", n]
    try:
        raw = gitio.git(repo, *args, head, "--", check=False)
    except gitio.GitError:
        return {}
    found: dict[str, list[dict]] = {n: [] for n in names}
    words = {n: re.compile(rf"(?<![\w]){re.escape(n)}(?![\w])") for n in names}
    for line in raw.splitlines():
        parts = line.split(":", 3)
        if len(parts) < 4 or not parts[2].isdigit():
            continue
        _, path, num, text = parts
        for n, w in words.items():
            if len(found[n]) < MAX_HITS and w.search(text):
                found[n].append({"path": path, "line": int(num), "code": text.strip()[:160]})
    return found


def routes_returning(defs: list[Def], others: list[dict]) -> dict[str, dict]:
    """path of a changed file -> {class, routes}: for a file whose lines outside any method changed (a field,
    an annotation on one), the routes whose declared return type names its class."""
    classes = {}
    for o in others:
        if o["status"] != "modified" or not o["parsed"]:
            continue
        if any(FIELD_LINE.match(line) for h in o["hunks"] for line in h["lines"]):
            classes[o["path"]] = Path(o["path"]).stem
    if not classes:
        return {}
    routes = []
    for d in defs:
        if d.marks and not is_test_path(d.path):
            label = entry_of(d)
            if label and ROUTE.match(label):
                routes.append((d, label))
    out = {}
    for path, cls in classes.items():
        word = re.compile(rf"(?<![\w.]){re.escape(cls)}(?![\w])")
        hits = [{"label": label, "name": pretty(d.qual), "path": d.path, "line": d.start}
                for d, label in routes if word.search(d.ret_text or d.returns or "")]
        if hits:
            out[path] = {"class": cls, "routes": sorted(hits, key=lambda r: r["label"])[:MAX_ROUTES],
                         "more": max(0, len(hits) - MAX_ROUTES)}
    return out
