"""prmap as an MCP server, so an agent such as Claude Code or Codex can ask the call graph instead of searching
files: `prmap mcp`, over standard input and output.

An agent loads a pull request once (pr_map) and then asks about any method in the repository at the PR's head:
who calls it, what it calls, how outside code reaches it, what it does differently. It can also take the
per-caller questions (caller_checks) to answer or hand to subagents, record the answers, check what review
comments claim (check_claim), and write the map with all of it drawn in (write_map).

Written without the MCP SDK: the protocol is JSON-RPC 2.0, one message per line. Nothing here opens a network
port; GitHub is asked only through `gh`, as `prmap 123` does."""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

from . import __version__, gitio
from . import checks as checks_mod
from . import referee, review, selfcheck, split
from .graph import (Graph, behaviour_text, callees_text, callers_text, candidates_text, entry_points_text,
                    reach_text)
from .render import render
from .text import as_text

PROTOCOLS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
VERSION = __version__

METHOD = {"type": "object", "properties": {
    "method": {"type": "string", "description": "Class.method, a bare method name, or file:line"},
    "path": {"type": "string", "description": "Optional: the method's file, to choose between methods with one name"},
}, "required": ["method"]}

TOOLS = [
    {"name": "pr_map", "title": "Map a pull request",
     "description": "Load a pull request (or the current branch) and return prmap's map of it as text: every method "
                    "it adds, changes or removes; who calls each one (file:line); whether those calls still fit a "
                    "changed signature; what each method now raises, returns or writes differently; and the entry "
                    "points (routes, jobs, mains) that reach the change. Call this first: the other tools answer "
                    "about the change loaded last. Takes seconds to a few minutes on a large repository.",
     "inputSchema": {"type": "object", "properties": {
         "target": {"type": "string", "description": "A PR number (123), a GitHub PR URL, or base..head. Empty: "
                                                     "the current branch against the default branch."},
         "repo": {"type": "string", "description": "The local clone to read (default: the folder the server "
                                                   "runs in). A PR URL of another repository is cloned into "
                                                   "~/.cache/prmap."}}}},
    {"name": "callers", "title": "Who calls a method",
     "description": "Who calls a method, anywhere in the repository at the PR's head (not only the methods the PR "
                    "changed): each call's file:line and line of code, whether the link is sure or inferred and why, "
                    "and for a changed signature whether each call still fits.",
     "inputSchema": METHOD},
    {"name": "callees", "title": "What a method calls",
     "description": "What a method calls, with the line of each call and whether the PR changed the method called.",
     "inputSchema": METHOD},
    {"name": "reach", "title": "How outside code reaches a method",
     "description": "The chains of calls from where outside code comes in (routes, scheduled jobs, mains, or public "
                    "methods nothing in the repository calls) down to a method, each step with its file:line.",
     "inputSchema": METHOD},
    {"name": "behaviour", "title": "What a changed method does differently",
     "description": "What a method the PR changed does differently, read from its old and new code (nothing is "
                    "run): what it now raises, returns or writes that it did not before, the calls it gained and "
                    "lost, and its changed lines.",
     "inputSchema": METHOD},
    {"name": "entry_points", "title": "Entry points that reach the change",
     "description": "Each entry point (route, job, main, public API) that reaches the changed code, once, with the "
                    "changed methods it reaches.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "caller_checks", "title": "One question per caller",
     "description": "One small, self-contained question per caller outside the PR of each changed method that now "
                    "raises, returns or stops setting something new: the change, the caller's code with the call "
                    "marked, and how to judge it. Answer each from its code, or hand each to a subagent on a small "
                    "model, then record every answer with record_check.",
     "inputSchema": {"type": "object", "properties": {
         "method": {"type": "string", "description": "Optional: only the callers of this changed method"}}}},
    {"name": "record_check", "title": "Record a caller check's answer",
     "description": "Record the answer to one question from caller_checks. It is kept for this commit and drawn on "
                    "the map, on the line from that caller.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string", "description": "The question's id, such as C3"},
         "verdict": {"type": "string", "enum": list(checks_mod.VERDICTS)},
         "reason": {"type": "string", "description": "One sentence naming the line that decides it"},
     }, "required": ["id", "verdict", "reason"]}},
    {"name": "check_claim", "title": "Check a review comment's claim",
     "description": "Check one claim a review comment makes (yours, Claude's, Codex's, a person's) against the call "
                    "graph, and record it for the map. The verdict comes from the graph, not from you: supported, "
                    "contradicted (the graph has evidence against it), not_found (the graph has no such link), or "
                    "not_checkable. Kinds: calls (a calls b), called (something calls a), never_called (nothing "
                    "calls a), exists (a method a exists), breaks (a's call to b no longer fits b's signature), "
                    "fits (it still fits), raises (a raises b), reaches (a, an entry point or method, leads to b).",
     "inputSchema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": list(referee.KINDS)},
         "a": {"type": "string", "description": "The first method (Class.method, name, or file:line)"},
         "b": {"type": "string", "description": "The second method or the exception, where the kind has one"},
         "source": {"type": "string", "description": "Where the claim came from: a comment URL, or reviewer and "
                                                     "file:line"},
         "quote": {"type": "string", "description": "The claim in the comment's words (a sentence at most)"},
     }, "required": ["kind", "a"]}},
    {"name": "self_check", "title": "Check your own change before opening a PR",
     "description": "Map the branch you are working on against its base, uncommitted and new files included, and "
                    "list the calls outside your change that it breaks (calls that no longer fit a changed "
                    "signature, calls to a removed method) and the callers it did not touch that may behave "
                    "differently (a changed method now raises or returns something else). Run it after writing a "
                    "change and before opening the PR; fix what it lists under BREAKS. It also loads the change, "
                    "so callers, reach and behaviour then answer about it.",
     "inputSchema": {"type": "object", "properties": {
         "repo": {"type": "string", "description": "The repository (default: the folder the server runs in)"},
         "base": {"type": "string", "description": "The branch the PR will go into (default: the default branch)"},
         "committed": {"type": "boolean", "description": "Only what is committed (default: false)"}}}},
    {"name": "split_plan", "title": "Split the change into smaller PRs",
     "description": "Propose a stack of smaller PRs for the loaded change, cut along the call graph: each part is "
                    "whole files with their tests, needs only the parts before it, and the cuts cross as few calls "
                    "as they can. Returns the plan and the git commands that would build it; changes nothing.",
     "inputSchema": {"type": "object", "properties": {
         "size": {"type": "integer", "description": "Changed lines of code per part (default 400)"}}}},
    {"name": "write_map", "title": "Write the map page",
     "description": "Write the map of the loaded change as an HTML page, with the recorded caller checks and checked "
                    "claims drawn in. Returns the file's path.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "Where to write it (default: prmap-<repo>-<pr>.html in the "
                                                   "folder the server runs in)"}}}},
]

INSTRUCTIONS = ("prmap answers questions about a pull request from a call graph of the whole repository, built from "
                "its code (nothing is run). Call pr_map first to load the change; then callers, callees, reach and "
                "behaviour answer about any method, with file:line for every claim, which is cheaper than searching "
                "files. Links marked inferred are guesses by name. Calls from files prmap does not read (XML, SQL, "
                "YAML, templates, reflection) are not seen.")


class Server:
    def __init__(self, cwd: Path | None = None, builder=None):
        self.cwd = cwd or Path.cwd()
        self.builder = builder  # tests pass their own; the default reads git and GitHub
        self.model: dict | None = None
        self.graph: Graph | None = None
        self.review: dict | None = None
        self.packets: dict[str, dict] = {}
        self.repo: Path | None = None

    # ---- loading

    def load(self, target: str = "", repo: str | None = None) -> str:
        from .cli import build
        where = Path(repo).expanduser() if repo else self.cwd
        model, raw = (self.builder or build)(target=target or None, repo=where)
        self.model, self.graph, self.repo = model, Graph(model, raw), raw.get("repo")
        self.review = review.load(model["meta"])
        self.packets = {}
        return as_text(review.attach(model, self.review))

    def need(self) -> str | None:
        """Load the current branch if nothing is loaded; a note saying so, or None."""
        if self.graph is not None:
            return None
        self.load()
        return "(No PR was loaded, so prmap loaded the current branch against the default branch.)"

    def hit(self, args: dict):
        name = (args.get("method") or "").strip()
        if not name:
            raise ToolError("Give the method: Class.method, a bare name, or file:line.")
        hits = self.graph.find(name, args.get("path") or None)
        msg = candidates_text(name, hits, self.graph)
        if msg:
            raise ToolError(msg)
        return hits[0]

    # ---- tools

    def call(self, name: str, args: dict) -> str:
        if name == "pr_map":
            return self.load(args.get("target") or "", args.get("repo"))
        if name == "self_check":
            root, base, head, what = selfcheck.target(Path(args["repo"]).expanduser() if args.get("repo") else self.cwd,
                                                      args.get("base") or None, bool(args.get("committed")))
            self.load(f"{base}..{head}", str(root))
            self.model["meta"]["title"] = what
            return selfcheck.report_text(self.model, selfcheck.findings(self.model), what)
        if name not in {t["name"] for t in TOOLS}:
            raise ToolError(f"No tool called {name!r}.")
        note = self.need()
        text = self._call(name, args)
        return f"{note}\n{text}" if note else text

    def _call(self, name: str, args: dict) -> str:
        g = self.graph
        if name == "callers":
            return callers_text(g, self.hit(args))
        if name == "callees":
            return callees_text(g, self.hit(args))
        if name == "reach":
            return reach_text(g, self.hit(args))
        if name == "behaviour":
            return behaviour_text(g, self.hit(args))
        if name == "entry_points":
            return entry_points_text(g)
        if name == "caller_checks":
            only = None
            if args.get("method"):
                h = self.hit(args)
                if not h.box or h.box["status"] != "modified":
                    raise ToolError(f"{h.qual} is not a method this PR changed.")
                only = h.box["id"]
            packs = checks_mod.packets(g, only)
            self.packets.update({p["id"]: p for p in packs})
            done = self.review.get("checks", {})
            answered = [p for p in packs if p["key"] in done]
            text = checks_mod.packets_text([p for p in packs if p["key"] not in done])
            if answered:
                text = f"({len(answered)} of {len(packs)} were answered earlier for this commit and are left out.)\n" + text
            return text
        if name == "record_check":
            p = self.packets.get((args.get("id") or "").strip().upper())
            if p is None:
                raise ToolError("No such question. Call caller_checks first, and use its ids (C1, C2, …).")
            verdict = (args.get("verdict") or "").strip().lower()
            if verdict not in checks_mod.VERDICTS:
                raise ToolError(f"verdict must be one of {', '.join(checks_mod.VERDICTS)}.")
            checks_mod.record(self.review, p, verdict, args.get("reason") or "", by="agent (MCP)")
            review.save(self.model["meta"], self.review)
            left = sum(1 for q in self.packets.values() if q["key"] not in self.review["checks"])
            return f"Recorded {p['id']}: {verdict}. {left} questions left unanswered."
        if name == "check_claim":
            kind = (args.get("kind") or "").strip()
            if kind not in referee.KINDS:
                raise ToolError(f"kind must be one of {', '.join(referee.KINDS)}.")
            got = referee.check(g, kind, args.get("a") or "", args.get("b") or None)
            referee.keep(self.review, {**got, "source": args.get("source") or "", "quote": args.get("quote") or "",
                                       "by": "agent (MCP)"})
            review.save(self.model["meta"], self.review)
            return f"{got['verdict']}: {got['evidence']}"
        if name == "split_plan":
            meta = self.model["meta"]
            changes = (split.changes_of(self.repo, meta["base_sha"], meta["head_sha"]) if self.repo
                       else split.changes_from_model(self.model))
            size = int(args.get("size") or split.DEFAULT_SIZE)
            return split.plan_text(self.model, split.plan(self.model, changes, size), meta["base_sha"][:12],
                                   meta["head_sha"])
        if name == "write_map":
            from .cli import default_name
            out = Path(args["path"]).expanduser() if args.get("path") else self.cwd / default_name(self.model["meta"])
            if not out.is_absolute():
                out = self.cwd / out
            out.write_text(render(review.attach(self.model, self.review)), encoding="utf-8")
            return f"Wrote {out}"
        raise ToolError(f"No tool called {name!r}.")


class ToolError(Exception):
    pass


def handle(server: Server, msg: dict) -> dict | None:
    """The reply to one JSON-RPC message, or None for a notification."""
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        return None  # notifications/initialized, notifications/cancelled, …

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion")
        return ok({"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "prmap", "version": VERSION},
                   "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [{**t, "annotations": {"readOnlyHint": t["name"] not in ("record_check", "check_claim",
                                                                                     "write_map"),
                                                   "openWorldHint": t["name"] == "pr_map"}} for t in TOOLS]})
    if method == "tools/call":
        params = msg.get("params") or {}
        try:
            text, err = server.call(params.get("name", ""), params.get("arguments") or {}), False
        except ToolError as e:
            text, err = str(e), True
        except gitio.GitError as e:
            text, err = f"prmap: {e}", True
        except Exception as e:  # a bug in one answer should not end the session
            traceback.print_exc(file=sys.stderr)
            text, err = f"prmap failed: {type(e).__name__}: {e}", True
        return ok({"content": [{"type": "text", "text": text}], "isError": err})
    if method in ("resources/list", "prompts/list"):
        return ok({method.split("/")[0]: []})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main(argv: list[str] | None = None, stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    out = stdout or sys.stdout
    real_stdout = sys.stdout
    sys.stdout = sys.stderr  # only JSON-RPC may go to the client; anything printed on the way goes to the log
    server = Server()
    try:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            else:
                reply = handle(server, msg) if isinstance(msg, dict) else {
                    "jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
            if reply is not None:
                out.write(json.dumps(reply) + "\n")
                out.flush()
    finally:
        sys.stdout = real_stdout
    return 0
