"""One small question per caller. When a changed method now raises something new, can return something new, or
stops setting a field, each caller outside the PR may or may not cope. Each caller becomes a packet: the change, the
caller's code with the call marked, and one question, small enough for a cheap model or a subagent to answer
from the code alone. The answers are recorded per caller (review.py) and drawn on the map's line from that caller.

prmap builds the packets and records the answers; it does not judge them. Signature changes are not asked about:
prmap checks those itself (syntax.fit)."""

from __future__ import annotations

import re
import shlex
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from .behaviour import exception_name
from .entry import entry_of
from .graph import Graph
from .text import _diff_lines

MAX_PER_METHOD = 20
MAX_PACKETS = 60
WHOLE_CALLER = 60      # a caller this many lines or shorter is shown whole
NEW_CALLEE_LINES = 25  # each method the change newly calls is shown up to this many lines, two at most
ABOVE, BELOW = 25, 12  # otherwise, lines around the call
VERDICTS = ("ok", "problem", "unclear")
DEFAULT_ASK = 'claude -p --model haiku --tools "" --strict-mcp-config --no-session-persistence'


def changes_of(b: dict) -> list[tuple[str, str]]:
    """(kind, sentence) for each change a caller might not cope with."""
    bh = b.get("behaviour") or {}
    out = []
    raised = (bh.get("raises") or {}).get("now") or []
    for r in raised:
        out.append(("raises", f"it can now raise or throw: {r}"))
    returned = (bh.get("returns") or {}).get("now") or []
    for r in returned:
        out.append(("returns", f"it can now return: {r}"))
    gone = (bh.get("writes") or {}).get("before") or []
    for w in gone:
        out.append(("writes", f"it no longer sets {w}"))
    return out


GUIDE = {
    "raises": "ok if it catches the new exception (or a parent type of it), or if passing it up to its own callers "
              "is plainly intended; problem if it would escape where nothing was built to fail this way",
    "returns": "ok if the caller works with every value it can now get back; problem if a new value would be "
               "misused (a None or a different type used as before, a result it ignores that it should not)",
    "writes": "ok if the caller does not rely on that field being set by this call; problem if it reads it "
              "afterwards or depends on it",
}


def _window(d, line: int) -> list[tuple[int, str]]:
    lines = d.text.split("\n")
    rows = list(enumerate(lines, d.start))
    if len(rows) <= WHOLE_CALLER:
        return rows
    lo, hi = max(d.start, line - ABOVE), min(d.end, line + BELOW)
    keep = [r for r in rows if lo <= r[0] <= hi]
    return ([rows[0]] if rows[0][0] < lo else []) + keep


def key_of(method: dict, caller: dict) -> str:
    return f"{method['path']}::{method['qual']}<-{caller['path']}:{caller['line']}"


def packets(g: Graph, only: str | None = None) -> list[dict]:
    """A packet per caller outside the PR of each changed method whose behaviour changed (or of `only`, a
    box id). Each carries the prompt to answer and where the answer belongs."""
    out = []
    for b in g.boxes:
        if b["status"] != "modified" or b["test"] or (only and b["id"] != only):
            continue
        changes = changes_of(b)
        if not changes:
            continue
        d = g.def_at(b["path"], b["line"]) if g.full else None
        hit = g._hit(d, b) if d is not None else g._hit(box=b)
        callers = [c for c in g.callers(hit) if not c["test"] and not c.get("touched")][:MAX_PER_METHOD]
        diff = _diff_lines(b.get("diff") or [])
        # What a person would also look at: the methods the change now calls ("returns validate(raw)" says
        # little without validate), and what the PR says it is for.
        helpers = []
        for callee in [x for x in b.get("callees", []) if x.get("new")][:2]:
            hd = g.def_at(callee["path"], callee["line"]) if g.full else None
            if hd is not None:
                body = hd.text.split("\n")
                helpers += [f"{callee['name']} ({hd.path}:{hd.start}), which it now calls:",
                            *[f"   {n:>5}  {t}" for n, t in enumerate(body[:NEW_CALLEE_LINES], hd.start)]]
                if len(body) > NEW_CALLEE_LINES:
                    helpers.append(f"   … {len(body) - NEW_CALLEE_LINES} more lines")
                helpers.append("")
        title = (g.model.get("meta") or {}).get("title") or ""
        for c in callers:
            d = c.get("def")
            if d is None:
                continue
            entry = entry_of(d)
            code = "\n".join(f"{'>>' if n == c['line'] else '  '} {n:>5}  {text}" for n, text in _window(d, c["line"]))
            kinds = sorted({k for k, _ in changes}, key=list(GUIDE).index)
            names = sorted({n for k, s in changes if k == "raises" for n in [exception_name(s.split(": ", 1)[1])] if n})
            ask = {
                "raises": f"Does {c['name']} cope when {b['qual']} raises {', '.join(names) or 'the new error'}?",
                "returns": f"Does {c['name']} cope with every value {b['qual']} can now return?",
                "writes": f"Does {c['name']} rely on what {b['qual']} no longer sets?",
            }
            prompt = "\n".join([
                *([f"The pull request is titled \"{title}\"."] if title else []),
                f"{'It' if title else 'A pull request'} changed {b['qual']} ({b['path']}:{b['line']}). What it does differently, read from its"
                " old and new code:",
                *[f"- {s}" for _, s in changes],
                "",
                "Its changed lines:",
                *diff,
                "",
                *helpers,
                f"{c['name']} ({d.path}:{d.start}) calls it on the line marked >>. The pull request does not change"
                f" {c['name']}." + (f" {c['name']} is itself an entry point: {entry}." if entry else ""),
                "",
                code,
                "",
                "Question: " + " ".join(ask[k] for k in kinds),
                "How to judge: " + "; ".join(GUIDE[k] for k in kinds) + "; unclear if this code alone cannot tell.",
                "Answer from the code above only. Reply with exactly two lines:",
                "VERDICT: ok, problem or unclear",
                "REASON: one sentence that names the line deciding it",
            ])
            out.append({"key": key_of(b, c), "box": b["id"], "method": b["qual"], "method_path": b["path"],
                        "method_line": b["line"],
                        "caller": c["name"], "path": c["path"], "line": c["line"], "caller_id": c.get("id"),
                        "kinds": kinds, "entry": entry, "prompt": prompt})
            if len(out) >= MAX_PACKETS:
                break
        if len(out) >= MAX_PACKETS:
            break
    for i, p in enumerate(out, 1):
        p["id"] = f"C{i}"
    return out


def parse_answer(text: str) -> tuple[str, str] | None:
    """(verdict, reason) from a reply; None when it has no verdict prmap can read."""
    m = re.search(r"VERDICT:\s*\**\s*(ok|problem|unclear)\b", text, re.I)
    if not m:
        return None
    r = re.search(r"REASON:\s*(.+)", text, re.I)
    reason = r.group(1).strip().strip("*").strip() if r else ""
    return m.group(1).lower(), reason[:400]


def record(review: dict, packet: dict, verdict: str, reason: str, by: str) -> dict:
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {', '.join(VERDICTS)}")
    entry = {k: packet.get(k) for k in ("key", "box", "method", "method_path", "method_line", "caller", "path", "line",
                                        "caller_id", "kinds", "entry")}
    entry.update(verdict=verdict, reason=reason.strip()[:400], by=by, at=time.strftime("%Y-%m-%d %H:%M"))
    review.setdefault("checks", {})[packet["key"]] = entry
    return entry


def ask_all(packs: list[dict], command: str, jobs: int = 4, timeout: float = 180) -> list[tuple[dict, str, str]]:
    """Run `command` once per packet, the prompt on its standard input; (packet, verdict, reason) for each
    answer that could be read. An answer that could not be read comes back as unclear, saying why."""
    argv = shlex.split(command)

    def one(p):
        try:
            done = subprocess.run(argv, input=p["prompt"], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return p, "unclear", f"no answer: {e}"
        got = parse_answer(done.stdout)
        if got is None:
            why = (done.stderr.strip() or done.stdout.strip() or f"exit status {done.returncode}").splitlines()
            return p, "unclear", f"no readable answer ({why[0][:160] if why else 'empty'})"
        return p, *got

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        return list(pool.map(one, packs))


def packets_text(packs: list[dict]) -> str:
    if not packs:
        return ("No caller checks: no changed method outside the tests raises, returns or stops setting something "
                "new, or none of those has callers outside this PR.")
    out = [f"{len(packs)} caller checks. Each one stands alone: answer it, or hand it to a subagent, then record the "
           "answer with record_check(id, verdict, reason).", ""]
    for p in packs:
        out += [f"=== {p['id']}: {p['caller']} ({p['path']}:{p['line']}) calling {p['method']}", p["prompt"], ""]
    return "\n".join(out).rstrip() + "\n"
