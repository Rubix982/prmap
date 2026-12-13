"""The review commands: prmap checks, prmap coverage, prmap referee. Each loads the change, works out its part,
records it for the head commit (review.py), prints it, and with -o writes the map with it drawn in."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import checks as checks_mod
from . import coverage as cov_mod
from . import gitio, referee, review
from .graph import Graph
from .render import render


def _common(ap: argparse.ArgumentParser):
    ap.add_argument("--repo", type=Path, help="local clone to read from (default: current directory)")
    ap.add_argument("--base", help="base ref (default: the repo's default branch)")
    ap.add_argument("--head", help="head ref (default: HEAD)")
    ap.add_argument("-o", "--out", type=Path, help="also write the map, with what was found drawn in, to this file")


def _load(args) -> tuple[dict, Graph]:
    from .cli import build
    model, raw = build(args.target, args.repo, args.base, args.head)
    return model, Graph(model, raw)


def _finish(model: dict, data: dict, out: Path | None) -> None:
    where = review.save(model["meta"], data)
    print(f"prmap: kept in {where}; the next map of this commit shows it", file=sys.stderr)
    if out:
        out.write_text(render(review.attach(model, data)), encoding="utf-8")
        print(f"prmap: wrote {out}", file=sys.stderr)


def main(cmd: str, argv: list[str]) -> int:
    try:
        return {"checks": checks, "coverage": coverage, "referee": referee_cmd}[cmd](argv)
    except gitio.GitError as e:
        print(f"prmap: {e}", file=sys.stderr)
        return 1


def checks(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="prmap checks",
        description="One small question per caller outside the PR of each changed method that now raises, returns "
                    "or stops setting something new. Without --ask, print the questions; with --ask, put each to "
                    "a model and record the answers.")
    ap.add_argument("target", nargs="?", help="PR number or GitHub PR URL (optional)")
    _common(ap)
    ap.add_argument("--ask", nargs="?", const=checks_mod.DEFAULT_ASK, metavar="COMMAND",
                    help=f"run COMMAND once per question, the question on its standard input, and read VERDICT and "
                         f"REASON from its answer (default: {checks_mod.DEFAULT_ASK}). This uses your model "
                         "account and costs money.")
    ap.add_argument("--jobs", type=int, default=4, help="questions asked at once (default 4)")
    ap.add_argument("--yes", action="store_true", help="don't ask before running COMMAND")
    args = ap.parse_args(argv)
    model, g = _load(args)
    packs = checks_mod.packets(g)
    data = review.load(model["meta"])
    if not args.ask:
        sys.stdout.write(checks_mod.packets_text(packs).replace(
            "then record the answer with record_check(id, verdict, reason)",
            "or run prmap checks --ask to put each to a model"))
        return 0
    todo = [p for p in packs if p["key"] not in data["checks"]]
    if not todo:
        print("prmap: every question has an answer recorded for this commit already" if packs
              else "prmap: no questions to ask", file=sys.stderr)
    elif not args.yes:
        if not sys.stdin.isatty():
            print(f"prmap: this would run `{args.ask}` {len(todo)} times, which costs money. "
                  "Pass --yes to go ahead.", file=sys.stderr)
            return 2
        reply = input(f"Run `{args.ask}` {len(todo)} times? This uses your model account. [y/N] ")
        if reply.strip().lower() not in ("y", "yes"):
            return 1
    if todo:
        print(f"prmap: asking {len(todo)} questions, {args.jobs} at a time", file=sys.stderr)
        for p, verdict, reason in checks_mod.ask_all(todo, args.ask, args.jobs):
            checks_mod.record(data, p, verdict, reason, by=args.ask.split()[0])
    rows = [c for c in data["checks"].values() if c["key"] in {p["key"] for p in packs}]
    order = {"problem": 0, "unclear": 1, "ok": 2}
    for c in sorted(rows, key=lambda c: (order[c["verdict"]], c["method"], c["path"], c["line"])):
        print(f"{c['verdict']:8} {c['caller']} {c['path']}:{c['line']} -> {c['method']}: {c['reason']}")
    _finish(model, data, args.out)
    return 0


def coverage(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="prmap coverage",
        description="What a review session looked at, set against what the change reaches: which changed methods, "
                    "callers outside the PR and entry points it opened, and which it never saw.")
    ap.add_argument("session", help="a session log: a Claude Code transcript (.jsonl) or stream-json output, a "
                                    "Codex session file, or 'claude' / 'codex' for the newest session run in this repo")
    ap.add_argument("target", nargs="?", help="the PR the session reviewed: number or URL (default: this branch)")
    _common(ap)
    args = ap.parse_args(argv)
    log = Path(args.session)
    if args.session in ("claude", "codex") and not log.exists():
        repo = gitio.repo_root(args.repo or Path.cwd()) or Path.cwd()
        found = cov_mod.newest_session(args.session, repo)
        if found is None:
            print(f"prmap: no {args.session.title()} session found for {repo}", file=sys.stderr)
            return 1
        log = found
        print(f"prmap: reading {log}", file=sys.stderr)
    try:
        calls, kind = cov_mod.tool_calls(log)
    except (OSError, ValueError) as e:
        print(f"prmap: could not read {log}: {e}", file=sys.stderr)
        return 1
    from .cli import build
    model, raw = build(args.target, args.repo, args.base, args.head)
    g = Graph(model, raw)
    seen = cov_mod.seen_in(g, calls, f"{kind} ({log.name})")
    cov_mod.fill_diffs(g, seen, raw["repo"], model["meta"]["base_sha"], model["meta"]["head_sha"])
    found = cov_mod.against(g, seen)
    sys.stdout.write(cov_mod.report_text(g, found))
    data = review.load(model["meta"])
    data["coverage"] = found
    _finish(model, data, args.out)
    return 0


def referee_cmd(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="prmap referee",
        description="Read the AI reviewers' comments on a PR (Claude, Codex, CodeRabbit, Copilot, Gemini, …) and "
                    "check what they claim about the code against the call graph.")
    ap.add_argument("target", help="PR number or GitHub PR URL")
    _common(ap)
    ap.add_argument("--everyone", action="store_true", help="read every reviewer's comments, not only AI reviewers'")
    args = ap.parse_args(argv)
    model, g = _load(args)
    meta = model["meta"]
    if not (meta.get("slug") and meta.get("pr")):
        print("prmap: the referee reads a GitHub PR's comments; give a PR number or URL", file=sys.stderr)
        return 2
    items = referee.comments(meta["slug"], meta["pr"], everyone=args.everyone)
    judged = referee.referee(g, items)
    data = review.load(meta)
    data["claims"] = [c for c in data.get("claims", []) if c.get("by") != "prmap referee"]
    for c in judged:
        for cl in c["claims"]:
            referee.keep(data, {**cl, "source": c.get("url") or "", "by": "prmap referee",
                                "comment": {"author": c["author"], "path": c.get("path"), "line": c.get("line"),
                                            "url": c.get("url"), "excerpt": _excerpt(c["body"])}})
    sys.stdout.write(referee_text(judged))
    _finish(model, data, args.out)
    return 0


def _excerpt(body: str, n: int = 280) -> str:
    text = " ".join(referee.NOISE.sub(" ", referee.FENCE.sub(" ", body)).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def referee_text(judged: list[dict]) -> str:
    if not judged:
        return "No review comments by AI reviewers on this PR.\n"
    with_claims = [c for c in judged if c["claims"]]
    n = sum(len(c["claims"]) for c in judged)
    out = [f"{len(judged)} review comments; {len(with_claims)} make a claim the call graph can check ({n} claims)."]
    for c in with_claims:
        where = f"{c['path']}:{c['line']}" if c.get("path") else "review summary"
        out += ["", f"{c['author']} on {where}  {c.get('url') or ''}".rstrip()]
        for cl in c["claims"]:
            out.append(f"  {cl['verdict']}: \"{cl['quote']}\"")
            out.append(f"    {cl['evidence']}")
    unknown = [(c, n) for c in judged for n in c["unknown_names"]]
    if unknown:
        out += ["", "Methods comments call by name that are not in this repository at the head commit (from a "
                    "library, renamed, or not real):"]
        out += [f"  {n}  ({c['author']} on {c.get('path') or 'the review'})" for c, n in unknown[:20]]
    return "\n".join(out) + "\n"
