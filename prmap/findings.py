"""Review findings on the map: `prmap findings`. Each comment an AI reviewer left (Claude, Codex, CodeRabbit,
Copilot, …), on GitHub or in a local review session, is placed on the method it is about, so it sits next to that
method's callers and its change. When more than one reviewer looked, the map shows the methods they both
commented on and the ones only one of them did: the second kind is where a person should look first, and so are
the risky methods no reviewer commented on.

A finding is placed by its file and line: on a changed method, on a caller drawn on the map, or, for a line
elsewhere, on the method that holds it. Two reviewers commenting on one method may be making different points;
"both" means both looked there, not that they agree. Nothing is sent anywhere; GitHub comments are read with gh."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import referee
from .graph import Graph

NAMES = {"claude[bot]": "Claude", "chatgpt-codex-connector[bot]": "Codex", "coderabbitai[bot]": "CodeRabbit",
         "Copilot": "Copilot", "copilot-pull-request-reviewer[bot]": "Copilot", "gemini-code-assist[bot]": "Gemini",
         "greptile-apps[bot]": "Greptile", "cursor[bot]": "Cursor", "sourcery-ai[bot]": "Sourcery",
         "qodo-merge-pro[bot]": "Qodo"}
PLACE = re.compile(r"([\w./-]*[\w-]\.(?:py|java|go|rs|cs|ts|tsx|js|jsx|mjs|kt|scala|rb|php|swift|cpp|c|h))"
                   r"(?::|#L| line |, line )(\d+)(?:-L?(\d+))?")
MORE_LINES = re.compile(r"`?\s*(?:,|and|&)\s*`?L?(\d+)(?![\w./]|:\w)")  # "and 8:" yes, "and 8.5" no
MAX_TEXT = 300


def reviewer_name(login: str) -> str:
    return NAMES.get(login, login)


# ---- reading findings

def from_github(slug: str, number: int, everyone: bool = False) -> list[dict]:
    out = []
    for c in referee.comments(slug, number, everyone=everyone):
        text = _clean(c["body"])
        out.append({"reviewer": reviewer_name(c["author"]), "path": c.get("path"), "line": c.get("line"),
                    "outdated": bool(c.get("outdated")), "url": c.get("url"), "text": text,
                    "source": "GitHub"})
    return out


def final_text(path: Path) -> tuple[str, str]:
    """The final answer a review session gave, and the kind of log it came from: a Claude Code transcript or
    stream-json output, a Codex session, an agent-tokens run (experiments/), or plain text."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    s = raw.lstrip()
    if s.startswith("{"):
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            for k in ("answer", "result"):
                if isinstance(data.get(k), str):
                    return data[k], "an agent-tokens run" if k == "answer" else "a Claude Code result"
    records = []
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    records = [r for r in records if isinstance(r, dict)]
    if not records:
        return raw, "text"
    if any(r.get("type") in ("response_item", "session_meta") for r in records):
        last = ""
        for r in records:
            p = r.get("payload") or {}
            if r.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "assistant":
                text = "".join(c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict))
                last = text or last
        return last, "a Codex session"
    result = [r.get("result") for r in records if r.get("type") == "result" and isinstance(r.get("result"), str)]
    if result:
        return result[-1], "a Claude Code session"
    last = ""
    for r in records:
        msg = r.get("message")
        if r.get("type") == "assistant" and isinstance(msg, dict) and isinstance(msg.get("content"), list):
            text = "".join(c.get("text", "") for c in msg["content"] if isinstance(c, dict) and c.get("type") == "text")
            last = text or last
    return last, "a Claude Code session"


def from_text(text: str, reviewer: str, source: str) -> list[dict]:
    """One finding per place (file:line) a review's text names, with the line of text around it."""
    out, seen = [], set()
    for raw_line in text.splitlines():
        for m in PLACE.finditer(raw_line):
            lines = [int(m.group(2))]
            at = m.end()
            while True:  # "Foo.java:89, 138 and 284": one finding per line named
                more = MORE_LINES.match(raw_line, at)
                if not more:
                    break
                lines.append(int(more.group(1)))
                at = more.end()
            for n in lines:
                key = (m.group(1), n)
                if key in seen:
                    continue
                seen.add(key)
                out.append({"reviewer": reviewer, "path": m.group(1), "line": n, "outdated": False,
                            "url": None, "text": _clean(raw_line), "source": source})
    return out


def _clean(text: str) -> str:
    t = referee.NOISE.sub(" ", referee.FENCE.sub(" ", text))
    t = re.sub(r"<[^>\n]{1,400}>", " ", t)  # CodeRabbit's badges (<picture><img …>), <sub>, <br>
    t = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", t.strip(), flags=re.M)
    # A severity line first ("_⚠️ Potential issue_ | _🟠 Major_"): keep it short, the point follows.
    t = re.sub(r"_([^_\n]{1,40})_\s*\|\s*_([^_\n]{1,40})_", r"\1, \2:", t)
    t = " ".join(t.replace("**", "").split())
    return t if len(t) <= MAX_TEXT else t[:MAX_TEXT - 1] + "…"


# ---- placing them on the map

def place(model: dict, g: Graph, items: list[dict]) -> list[dict]:
    """Each finding with where it lands: a changed method (change), a caller on the map (caller), the method
    holding the line elsewhere in the repository (elsewhere), or nowhere (a summary, or a file prmap does not
    read)."""
    boxes = [b for b in model["boxes"] if b["status"] != "deleted"]
    out = []
    for f in items:
        f = {**f, "box": None, "method": None, "where": "summary"}
        file = g.path_of(f["path"]) if f.get("path") else None
        if file and f.get("line") and not f.get("outdated"):
            line = int(f["line"])
            holding = [b for b in boxes if b["path"] == file and b["line"] <= line <= b["end"]]
            if holding:
                b = min(holding, key=lambda b: b["end"] - b["line"])
                f.update(box=b["id"], method=b["qual"], where="caller" if b["status"] == "context" else "change")
            else:
                d = g.def_at(file, line)
                f.update(method=g._hit(d).qual if d is not None else None, where="elsewhere")
            f["path"] = file
        elif file:
            f.update(path=file, where="file")
        out.append(f)
    return out


def summarize(model: dict, items: list[dict]) -> dict:
    """Who commented where: the methods every reviewer commented on, those only one did, and the changed methods
    with something at stake (callers break, behaviour changed for callers outside the change) none did."""
    reviewers = sorted({f["reviewer"] for f in items})
    by_box: dict[str, set] = {}
    for f in items:
        if f["box"]:
            by_box.setdefault(f["box"], set()).add(f["reviewer"])
    names = {b["id"]: b["qual"] for b in model["boxes"]}
    both = sorted((k for k, v in by_box.items() if len(v) > 1), key=lambda k: names.get(k, ""))
    only: dict[str, list[str]] = {}
    for k, v in by_box.items():
        if len(v) == 1 and len(reviewers) > 1:
            only.setdefault(next(iter(v)), []).append(k)
    for v in only.values():
        v.sort(key=lambda k: names.get(k, ""))
    flagged = set(by_box)
    danger = {h["box"] for h in model.get("hints") or [] if h["level"] == "danger"}
    unflagged = []
    for b in model["boxes"]:
        if b["status"] == "context" or b["test"] or b["id"] in flagged:
            continue
        callers_on = {c["id"] for c in b["callers"] if c.get("id")}
        if callers_on & flagged:
            continue
        outside = [c for c in b["callers"] if not c["touched"] and not c["test"]]
        why = ("callers break" if b["id"] in danger else
               "behaves differently for callers outside the change" if b.get("behaviour") and outside else
               "new signature, callers outside the change" if b.get("sig_changed") and outside else None)
        if why:
            unflagged.append({"box": b["id"], "method": b["qual"], "why": why, "callers": len(outside)})
    # Breaking callers first, then the methods most code outside the change depends on.
    unflagged.sort(key=lambda u: (u["why"] != "callers break", -u["callers"], u["method"]))
    for u in unflagged:
        if u["callers"] and u["why"] != "callers break":
            u["why"] += f" ({u['callers']} {'caller' if u['callers'] == 1 else 'callers'})"
    return {"reviewers": reviewers, "both": both, "only": only, "unflagged": unflagged}


def report_text(model: dict, data: dict) -> str:
    items, s = data["items"], data["summary"]
    names = {b["id"]: b["qual"] for b in model["boxes"]}
    if not items:
        return "No review findings to place.\n"
    placed = [f for f in items if f["box"]]
    out = [f"{len(items)} findings from {', '.join(s['reviewers'])}; {len(placed)} placed on methods of the map, "
           f"{sum(1 for f in items if f['where'] == 'elsewhere')} on methods elsewhere, "
           f"{sum(1 for f in items if f['where'] in ('summary', 'file'))} not tied to a line."]
    if len(s["reviewers"]) > 1:
        out += ["", f"Methods more than one reviewer commented on ({len(s['both'])}):"]
        out += [f"  {names.get(k, k)}" for k in s["both"]] or ["  none"]
        for r, ks in sorted(s["only"].items()):
            out += ["", f"Only {r} commented on ({len(ks)}):"]
            for k in ks:
                first = next(f for f in items if f["box"] == k and f["reviewer"] == r)
                out.append(f"  {names.get(k, k)}: {first['text'][:160]}")
    else:
        out += ["", "Methods with findings:"]
        for k in sorted({f["box"] for f in placed}, key=lambda k: names.get(k, "")):
            out.append(f"  {names.get(k, k)}: {sum(1 for f in placed if f['box'] == k)} findings")
    if s["unflagged"]:
        out += ["", f"Changed methods with something at stake that no reviewer commented on ({len(s['unflagged'])}):"]
        out += [f"  {u['method']}: {u['why']}" for u in s["unflagged"][:15]]
    away = [f for f in items if f["where"] == "elsewhere"]
    if away:
        out += ["", "Findings on code the change does not touch or reach on the map:"]
        out += [f"  {f['reviewer']} on {f['path']}:{f['line']}"
                + (f" ({f['method']})" if f["method"] else "") + f": {f['text'][:140]}" for f in away[:10]]
    return "\n".join(out) + "\n"
