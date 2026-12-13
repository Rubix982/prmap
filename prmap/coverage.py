"""What a review looked at, set against what the change can reach. Reads the log of an agent's review session
(a Claude Code transcript or stream-json output, a Codex session file, or the agent-tokens experiment's records)
and works out which lines of which files it read: the Read tool's ranges, cat, nl, sed -n, head and tail, the hunks
of a diff, and the lines that search results showed. Each method on the map then counts as opened (some of its
lines were read), seen in the diff, seen in a search result (only matching lines showed), or not seen.

Only what the log records is counted: a file the agent read through a tool prmap does not know, or a page it
already had in its prompt, does not count as looked at."""

from __future__ import annotations

import fnmatch
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .graph import Graph

WHOLE = 10 ** 9
LEVELS = ("opened", "diff", "search")  # strongest first
READ_DEFAULT = 2000  # lines Claude Code's Read returns without a limit
NEAR_CALL = 3  # a call site counts as opened when a read covers its line or one this close


@dataclass
class Seen:
    source: str
    read: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # path -> line ranges read
    glimpsed: dict[str, set[int]] = field(default_factory=dict)  # path -> lines shown in search results
    in_diffs: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # path -> lines a diff showed
    diffs: list[tuple[list[str], list[str]]] = field(default_factory=list)  # the change shown as a diff:
    # (pathspecs included, excluded) for each `git diff` without its output; ["*"] is the whole change
    searches: list[str] = field(default_factory=list)
    calls: int = 0
    unknown: list[str] = field(default_factory=list)  # paths read that are not in this repository

    def add_read(self, path: str, lo: int, hi: int):
        self.read.setdefault(path, []).append((max(1, lo), hi))

    def add_line(self, path: str, line: int):
        self.glimpsed.setdefault(path, set()).add(line)

    def add_hunk(self, path: str, lo: int, hi: int):
        self.in_diffs.setdefault(path, []).append((lo, hi))

    def in_diff(self, path: str) -> bool:
        return any(any(_spec(path, x) for x in inc) and not any(_spec(path, x) for x in exc) for inc, exc in self.diffs)


def _spec(path: str, spec: str) -> bool:
    """git's pathspec, as agents write it: a file, a folder, or a glob (whose * also matches /)."""
    spec = spec.removeprefix("./")
    if spec in ("*", ".", "", ":/"):
        return True
    if any(ch in spec for ch in "*?["):
        return fnmatch.fnmatchcase(path, spec) or fnmatch.fnmatchcase(path, "*/" + spec)
    return path == spec.rstrip("/") or path.startswith(spec.rstrip("/") + "/")


# ---- reading the logs

def tool_calls(path: Path) -> tuple[list[tuple[str, dict, str | None]], str]:
    """(tool name, input, output or None) for each tool call the log records, and what the log is."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    stripped = raw.lstrip()
    if stripped.startswith("{") and not _is_jsonl(stripped):
        data = json.loads(raw)
        if isinstance(data, dict) and isinstance(data.get("tools"), list):  # experiments/agent-tokens
            return [(t.get("name", ""), t.get("input") or {}, None) for t in data["tools"]], "an agent-tokens run"
    records = []
    for line in raw.splitlines():
        line = line.strip()
        if line:
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    if any(r.get("type") in ("response_item", "session_meta") for r in records if isinstance(r, dict)):
        return _codex(records), "a Codex session"
    return _claude(records), "a Claude Code session"


def _is_jsonl(text: str) -> bool:
    first = text.split("\n", 1)[0].strip()
    try:
        json.loads(first)
        return "\n" in text.strip()
    except ValueError:
        return False


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


def _claude(records: list) -> list:
    calls, outputs = [], {}
    for r in records:
        msg = r.get("message") if isinstance(r, dict) else None
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), list):
            continue
        for item in msg["content"]:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "tool_use":
                calls.append((item.get("id"), item.get("name", ""), item.get("input") or {}))
            elif item.get("type") == "tool_result":
                outputs[item.get("tool_use_id")] = _text_of(item.get("content"))
    return [(name, inp, outputs.get(cid)) for cid, name, inp in calls]


_JS_CMD = re.compile(r"\bcmd\s*:\s*(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')")


def _codex(records: list) -> list:
    calls, outputs = [], {}
    for r in records:
        p = r.get("payload") if isinstance(r, dict) else None
        if not isinstance(p, dict) or r.get("type") != "response_item":
            continue
        t = p.get("type")
        if t == "function_call":
            try:
                args = json.loads(p.get("arguments") or "{}")
            except ValueError:
                args = {}
            cmd = args.get("cmd") or args.get("command")
            if isinstance(cmd, list):
                cmd = cmd[-1] if cmd[:2] in (["bash", "-lc"], ["bash", "-c"], ["sh", "-c"], ["zsh", "-lc"]) else shlex.join(cmd)
            calls.append((p.get("call_id"), "Bash" if cmd else p.get("name", ""), {"command": cmd} if cmd else args))
        elif t == "custom_tool_call":
            text = p.get("input") or ""
            cmds = []
            for lit in _JS_CMD.findall(text):
                try:
                    cmds.append(json.loads(lit) if lit.startswith('"') else lit[1:-1])
                except ValueError:
                    continue
            if cmds:
                for cmd in cmds:
                    calls.append((p.get("call_id"), "Bash", {"command": cmd}))
            else:
                calls.append((p.get("call_id"), p.get("name", ""), {"input": text[:2000]}))
        elif t == "local_shell_call":
            cmd = ((p.get("action") or {}).get("command")) or []
            cmd = cmd[-1] if cmd[:2] in (["bash", "-lc"], ["bash", "-c"]) else shlex.join(cmd)
            calls.append((p.get("call_id"), "Bash", {"command": cmd}))
        elif t in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
            out = p.get("output")
            if isinstance(out, str):
                try:
                    j = json.loads(out)
                    out = j.get("output", out) if isinstance(j, dict) else out
                except ValueError:
                    pass
            outputs[p.get("call_id")] = out if isinstance(out, str) else _text_of(out)
    return [(name, inp, outputs.get(cid)) for cid, name, inp in calls]


# ---- what each call read

def seen_in(g: Graph, calls: list, source: str) -> Seen:
    s = Seen(source=source, calls=len(calls))
    for name, inp, out in calls:
        try:
            if name == "Read":
                _read_tool(g, s, inp)
            elif name == "Grep":
                _grep_tool(g, s, inp, out)
            elif name in ("Bash", "shell", "exec_command"):
                _shell(g, s, inp.get("command") or "", out)
        except (ValueError, TypeError):  # an odd call costs only itself
            continue
    return s


def _resolve(g: Graph, s: Seen, written: str, cwd: str = "") -> str | None:
    w = written if written.startswith("/") or not cwd else f"{cwd.rstrip('/')}/{written}"
    p = g.path_of(w) or (g.path_of(written) if w != written else None)
    if p is None and re.search(r"\.\w{1,6}$", written) and len(s.unknown) < 50:
        s.unknown.append(written)
    return p


def _read_tool(g: Graph, s: Seen, inp: dict):
    p = _resolve(g, s, inp.get("file_path") or inp.get("path") or "")
    if p:
        lo = int(inp.get("offset") or 1)
        s.add_read(p, lo, lo + int(inp.get("limit") or READ_DEFAULT) - 1)


_HIT = re.compile(r"^(.+?)[:-](\d+)[:-]")


def _grep_tool(g: Graph, s: Seen, inp: dict, out: str | None):
    if inp.get("pattern"):
        s.searches.append(str(inp["pattern"]))
    if out:
        single = _resolve(g, s, inp.get("path") or "") if inp.get("path") else None
        _search_output(g, s, out, single)


def _search_output(g: Graph, s: Seen, out: str, single: str | None):
    for line in out.splitlines()[:5000]:
        m = _HIT.match(line)
        if m and not m.group(1).isdigit():
            p = g.path_of(m.group(1))
            if p:
                s.add_line(p, int(m.group(2)))
                continue
        m = re.match(r"^\s*(\d+)[:-]", line)
        if m and single:
            s.add_line(single, int(m.group(1)))


_OPS = {"&&", "||", ";", "|", "&", "\n", ";;", "|&"}


def _pipelines(command: str) -> list[list[list[str]]]:
    """A command line as pipelines of argv lists. Heredoc bodies and anything unparseable are dropped."""
    command = re.sub(r"<<-?\s*'?(\w+)'?.*?\n\1\b", " ", command, flags=re.S)
    lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars="|&;")
    lex.whitespace_split = True
    try:
        toks = list(lex)
    except ValueError:
        return []
    out, pipe, cur = [], [], []
    for t in toks:
        if t in _OPS:
            if cur:
                pipe.append(cur)
            cur = []
            if t not in ("|", "|&"):
                if pipe:
                    out.append(pipe)
                pipe = []
        else:
            cur.append(t)
    if cur:
        pipe.append(cur)
    if pipe:
        out.append(pipe)
    return out


def _files(args: list[str], flags_with_value: set[str] = frozenset()) -> list[str]:
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
            continue
        if a in flags_with_value:
            skip = True
            continue
        if a.startswith("-") or a in (">", ">>", "<", "2>&1") or a.startswith(("2>", ">")):
            continue
        out.append(a)
    return out


def _sed_ranges(args: list[str]) -> list[tuple[int, int]] | None:
    """The line ranges `sed -n '10,40p'` prints; None if it is not a printing sed prmap can place."""
    if "-n" not in args and not any(a.startswith("-n") for a in args):
        return None
    scripts = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "-e"] or \
              [a for a in args if not a.startswith("-")][:1]
    got = []
    for sc in scripts:
        for part in sc.split(";"):
            m = re.fullmatch(r"\s*(\d+)\s*(?:,\s*(\d+|\$)\s*)?p\s*", part)
            if m:
                lo = int(m.group(1))
                hi = WHOLE if m.group(2) == "$" else int(m.group(2) or lo)
                got.append((lo, hi))
    return got or None


def _sed_files(args: list[str]) -> list[str]:
    out, skip, script_taken = [], False, "-e" in args
    for a in args:
        if skip:
            skip = False
        elif a == "-e":
            skip = True
        elif a.startswith("-"):
            continue
        elif not script_taken:
            script_taken = True
        else:
            out.append(a)
    return out


def _count(args: list[str], default: int) -> tuple[int, bool]:
    """head/tail's line count, and whether it is tail's +K (from line K)."""
    for i, a in enumerate(args):
        if a in ("-n", "--lines") and i + 1 < len(args):
            v = args[i + 1]
            return (int(v.lstrip("+")), v.startswith("+")) if v.lstrip("+").isdigit() else (default, False)
        m = re.fullmatch(r"-n?(\+?)(\d+)", a)
        if m:
            return int(m.group(2)), bool(m.group(1))
    return default, False


def _shell(g: Graph, s: Seen, command: str, out: str | None):
    cwd = ""
    for pipe in _pipelines(command):
        first = pipe[0]
        if first and first[0] == "cd" and len(first) > 1:
            cwd = first[1] if first[1].startswith("/") else f"{cwd}/{first[1]}".lstrip("/")
            continue
        src: list[str] = []  # files the pipeline's first command prints
        ranges: list[tuple[int, int]] | None = None
        prog = first[0] if first else ""
        args = first[1:]
        if prog in ("cat", "nl", "bat", "less", "more"):
            src = _files(args, {"-b", "-s", "-w", "-v", "-i", "-n"} if prog == "nl" else set())
            ranges = [(1, WHOLE)]
        elif prog == "sed":
            ranges = _sed_ranges(args)
            src = _sed_files(args) if ranges else []
        elif prog == "head":
            n, _ = _count(args, 10)
            src, ranges = _files(args, {"-n", "-c", "--lines"}), [(1, n)]
        elif prog == "tail":
            n, plus = _count(args, 10)
            src = _files(args, {"-n", "-c", "--lines"})
            ranges = [(n, WHOLE)] if plus else [(-n, WHOLE)]
        elif prog in ("grep", "egrep", "rg", "ag", "ack") or (prog == "git" and args[:1] == ["grep"]):
            pattern_args = args[1:] if prog == "git" else args
            pats = _files(pattern_args, {"-e", "-f", "-m", "-A", "-B", "-C", "--include", "--exclude", "-g",
                                         "--glob", "-t", "--type", "--max-count", "--context"})
            if pats:
                s.searches.append(pats[0])
            if out and len(pipe) == 1:
                files = pats[1:]
                single = _resolve(g, s, files[0], cwd) if len(files) == 1 and "-r" not in args else None
                _search_output(g, s, out, single)
            continue
        elif prog == "git" and args[:1] in (["diff"], ["show"], ["log"]):
            _git(g, s, args, out, cwd)
            continue
        else:
            continue
        # later commands in the pipe narrow what is shown: | sed -n 'a,bp', | head -n N, | tail -n N
        for seg in pipe[1:]:
            if seg and seg[0] == "sed" and _sed_ranges(seg[1:]):
                ranges = _sed_ranges(seg[1:])
            elif seg and seg[0] == "head":
                n, _ = _count(seg[1:], 10)
                lo = ranges[0][0] if ranges else 1
                ranges = [(lo, lo + n - 1)]
            elif seg and seg[0] == "tail":
                n, plus = _count(seg[1:], 10)
                ranges = [(n, WHOLE)] if plus else [(-n, WHOLE)]
            elif seg and seg[0] in ("grep", "rg", "wc", "sort", "uniq", "cut", "awk", "jq", "python", "python3"):
                ranges = None  # filtered or counted: lines prmap cannot place
                break
        if not ranges:
            continue
        for f in src:
            p = _resolve(g, s, f, cwd)
            if not p:
                continue
            total = g.line_counts.get(p) or WHOLE
            for lo, hi in ranges:
                if lo < 0:
                    lo, hi = max(1, total + lo + 1), total
                s.add_read(p, lo, min(hi, total))


def _git(g: Graph, s: Seen, args: list[str], out: str | None, cwd: str):
    words = set(args)
    if words & {"--stat", "--name-only", "--name-status", "--numstat", "--shortstat", "--oneline", "--summary"} \
            and "-p" not in words and "--patch" not in words:
        return
    if args[0] == "log" and not words & {"-p", "--patch"}:
        return
    if args[0] == "show":
        for a in args[1:]:
            if ":" in a and not a.startswith("-"):  # git show REV:path prints the file
                p = _resolve(g, s, a.split(":", 1)[1], cwd)
                if p:
                    s.add_read(p, 1, WHOLE)
                return
    if out:
        hunks(g, s, out)
        return
    inc, exc = [], []
    for sp in (args[args.index("--") + 1:] if "--" in args else []):
        for prefix in (":!", ":^", ":(exclude)"):
            if sp.startswith(prefix):
                exc.append(sp[len(prefix):])
                break
        else:
            inc.append(sp)
    s.diffs.append((inc or ["*"], exc))


def hunks(g: Graph, s: Seen, diff: str, keep=lambda path: True):
    """The new-side lines each hunk of a unified diff shows, changed and context alike."""
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = g.path_of(line[4:].removeprefix("b/").strip())
            path = path if path and keep(path) else None
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if m and path:
            lo = int(m.group(1))
            s.add_hunk(path, lo, lo + max(int(m.group(2) if m.group(2) is not None else 1), 1) - 1)


def fill_diffs(g: Graph, s: Seen, repo, base: str, head: str):
    """A logged `git diff` whose output the log did not keep showed what git shows now: the hunks of the change,
    in the files its pathspecs name."""
    if not s.diffs:
        return
    from . import gitio
    try:
        diff = gitio.git(repo, "diff", "-U3", "--no-color", "--no-ext-diff", "--end-of-options", base, head)
    except gitio.GitError:
        return
    hunks(g, s, diff, keep=s.in_diff)


# ---- set against the map

def _level(s: Seen, path: str, lo: int, hi: int, changed: bool) -> str | None:
    if any(a <= hi and lo <= b for a, b in s.read.get(path, [])):
        return "opened"
    if any(a <= hi and lo <= b for a, b in s.in_diffs.get(path, [])):
        return "diff"
    if changed and s.in_diff(path) and path not in s.in_diffs:
        return "diff"
    if any(lo <= n <= hi for n in s.glimpsed.get(path, ())):
        return "search"
    return None


def place(b: dict) -> str:
    """A method on the map by where it is, which outlasts its id between two maps of one commit."""
    return ("-" if b["status"] == "deleted" else "") + f"{b['path']}:{b['line']}"


def against(g: Graph, s: Seen) -> dict:
    """Each method on the map, each caller outside the PR of a changed method, and each entry point that reaches
    the change, with how far the review looked at it."""
    boxes = {}
    for b in g.boxes:
        changed = b["status"] in ("added", "modified", "deleted")
        if b["status"] == "deleted":
            boxes[place(b)] = "diff" if s.in_diff(b["path"]) else None
            continue
        boxes[place(b)] = _level(s, b["path"], b["line"], b["end"], changed)
    callers = []
    for b in g.boxes:
        if b["status"] not in ("added", "modified") or b["test"]:
            continue
        for c in b["callers"]:
            if c["test"] or c["touched"]:
                continue
            lvl = _level(s, c["path"], c["line"] - NEAR_CALL, c["line"] + NEAR_CALL, False)
            callers.append({"method": b["qual"], "method_path": b["path"], "method_line": b["line"],
                            "caller": c["name"], "caller_id": c.get("id"),
                            "path": c["path"], "line": c["line"], "seen": lvl})
    entries = []
    for e in g.entry_points():
        d = g.def_at(e["path"], e["line"])
        hi = d.end if d is not None else e["line"]
        entries.append({**{k: e[k] for k in ("id", "label", "name", "path", "line")},
                        "seen": _level(s, e["path"], e["line"], hi, False)})
    return {"source": s.source, "calls": s.calls, "searches": s.searches[:30], "boxes": boxes,
            "callers": callers, "entries": entries,
            "files": {p: sorted(set(r))[:50] for p, r in sorted(s.read.items())},
            "unknown": s.unknown[:20]}


def _count_levels(items) -> dict:
    out = {lvl: 0 for lvl in (*LEVELS, None)}
    for lvl in items:
        out[lvl] += 1
    return out


def report_text(g: Graph, cov: dict) -> str:
    out = [f"What {cov['source']} looked at ({cov['calls']} tool calls):"]
    changed = [b for b in g.boxes if b["status"] in ("added", "modified", "deleted") and not b["test"]]
    n = _count_levels(cov["boxes"].get(place(b)) for b in changed)
    seen = len(changed) - n[None]
    parts = [f"{n['opened']} opened"] + ([f"{n['diff']} only in the diff"] if n["diff"] else []) + \
            ([f"{n['search']} only in search results"] if n["search"] else [])
    out.append(f"  changed methods (outside the tests): {seen} of {len(changed)} seen ({', '.join(parts)})")
    cs = cov["callers"]
    if cs:
        k = _count_levels(c["seen"] for c in cs)
        out.append(f"  calls from outside the PR to them: {k['opened']} of {len(cs)} opened"
                   + (f", {k['diff']} more seen in the diff" if k["diff"] else "")
                   + (f", {k['search']} more seen in search results" if k["search"] else "")
                   + f", {k[None]} never seen")
    es = cov["entries"]
    if es:
        k = _count_levels(e["seen"] for e in es)
        out.append(f"  entry points that reach the change: {k['opened']} of {len(es)} opened"
                   + (f", {k['search']} more seen in search results" if k["search"] else ""))
    missed = [b for b in changed if cov["boxes"].get(place(b)) is None]
    if missed:
        out += ["", "Changed methods never seen:"]
        out += [f"  {b['qual']} {b['path']}:{b['line']}" for b in missed[:20]]
    unseen: dict[str, list[dict]] = {}
    for c in cs:
        if c["seen"] is None:
            unseen.setdefault(c["method"], []).append(c)
    if unseen:
        out += ["", "Calls from outside the PR never seen, by the changed method they call:"]
        for m, group in sorted(unseen.items(), key=lambda kv: -len(kv[1])):
            total = sum(1 for c in cs if c["method"] == m)
            out.append(f"  {m}: {len(group)} of its {total} outside callers never seen")
            out += [f"    {c['caller']} {c['path']}:{c['line']}" for c in group[:8]]
            if len(group) > 8:
                out.append(f"    and {len(group) - 8} more")
    if cov.get("unknown"):
        out += ["", f"Files read that are not in this repository at the head commit: {', '.join(cov['unknown'][:8])}"]
    return "\n".join(out) + "\n"


def newest_session(kind: str, repo: Path) -> Path | None:
    """The newest Claude Code or Codex session that ran in `repo`."""
    repo = repo.resolve()
    if kind == "claude":
        folder = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo))
        files = sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        return files[0] if files else None
    if kind == "codex":
        files = sorted((Path.home() / ".codex" / "sessions").rglob("rollout-*.jsonl"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for f in files[:200]:
            try:
                with f.open(encoding="utf-8") as fh:
                    first = json.loads(fh.readline())
            except (OSError, ValueError):
                continue
            cwd = ((first.get("payload") or {}).get("cwd")) if isinstance(first, dict) else None
            if cwd and Path(cwd).resolve() == repo:
                return f
    return None
