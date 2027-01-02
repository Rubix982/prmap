from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Callable

from . import gitio, review
from .analyze import analyze
from .render import model_of, render
from .text import as_text

CACHE = Path.home() / ".cache" / "prmap"

USAGE = """\
prmap                                   map the current branch against the default branch
prmap 123                               map PR #123 of the current repo (uses gh)
prmap https://github.com/o/r/pull/123   map any GitHub PR (clones into ~/.cache/prmap if needed)
prmap --base main --head my-branch      map any two refs in a local repo
prmap serve                             a page on this computer: paste a PR link, get its map
prmap redraw prmap-*.html               draw map files written earlier with the current look
prmap 123 --text                        print the map as plain text (for a terminal or an AI agent)
prmap text prmap-*.html                 print maps written earlier as plain text
prmap mcp                               answer an agent's questions about a PR over MCP (Claude Code, Codex)
prmap checks 123 [--ask]                one question per caller of a method whose behaviour changed
prmap coverage claude|codex|LOG [123]   what a review session looked at, against what the change reaches
prmap referee 123                       check what AI review comments on a PR claim against the call graph
prmap findings 123 [--from claude]      place each AI reviewer's comments on the map; where reviewers differ
prmap description 123 [--file D.md]     what a PR's description names, against what the change does
prmap self-check                        before opening a PR: what your change breaks or may change outside itself
prmap comment MAP.html [--post]         a map as a short comment for its PR (the GitHub Action runs this)
prmap split [123]                       propose a stack of smaller PRs for a large change, cut along the call graph
"""


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["serve"]:
        from .serve import main as serve
        return serve(argv[1:])
    if argv[:1] == ["redraw"]:
        return redraw(argv[1:])
    if argv[:1] == ["text"]:
        return text(argv[1:])
    if argv[:1] == ["mcp"]:
        from .mcp import main as mcp
        return mcp(argv[1:])
    if argv[:1] == ["split"]:
        from .split import main as split
        return split(argv[1:])
    if argv[:1] == ["comment"]:
        from .comment import main as comment
        return comment(argv[1:])
    if argv[:1] == ["self-check"]:
        from .selfcheck import main as self_check
        return self_check(argv[1:])
    if argv[:1] in (["checks"], ["coverage"], ["referee"], ["description"], ["findings"]):
        from .reviewcli import main as review_main
        return review_main(argv[0], argv[1:])
    ap = argparse.ArgumentParser(
        prog="prmap",
        description="Draw an interactive map of the methods a pull request adds, changes or removes, "
                    "grouped by component, with who calls them.",
        usage=USAGE,
    )
    ap.add_argument("target", nargs="?", help="PR number or GitHub PR URL (optional)")
    ap.add_argument("--repo", type=Path, help="local clone to read from (default: current directory)")
    ap.add_argument("--base", help="base ref (default: the repo's default branch)")
    ap.add_argument("--head", help="head ref (default: HEAD)")
    ap.add_argument("-o", "--out", type=Path, help="output HTML file")
    ap.add_argument("--depth", type=int, help="folder depth that defines a component (default: automatic)")
    ap.add_argument("--time-limit", type=float, default=600, metavar="SECONDS",
                    help="stop reading and linking after this long and draw what is done (default 600)")
    ap.add_argument("--max-callers", type=int, default=12,
                    help="outside callers drawn per method; the rest are listed in the side panel (default 12)")
    ap.add_argument("--json", action="store_true", help="also write the analysis as JSON next to the HTML")
    ap.add_argument("--text", action="store_true",
                    help="print the map as plain text, for a terminal or an AI agent, instead of writing a page "
                         "(with -o, the page is written too)")
    ap.add_argument("--no-open", action="store_true", help="don't open the result in a browser")
    ap.add_argument("--clear-cache", action="store_true",
                    help=f"delete the clones prmap keeps in {CACHE} and exit")
    args = ap.parse_args(argv)

    if args.clear_cache:
        return clear_cache()
    cleanup = None
    try:
        repo, base, head, meta, cleanup = resolve_target(args)
        print(f"prmap: {meta['title']}", file=sys.stderr)
        model = analyze(repo, base, head, meta, depth=args.depth, max_callers=args.max_callers,
                        time_limit=args.time_limit)
    except gitio.GitError as e:
        print(f"prmap: {e}", file=sys.stderr)
        return 1
    finally:
        if cleanup:
            cleanup()

    model = review.attach(model)
    if review.summary(model):
        print(f"prmap: {review.summary(model)} recorded for this commit ({review.path_for(model['meta'])})",
              file=sys.stderr)
    if args.text:
        sys.stdout.write(as_text(model))
        if not args.out:
            return 0
    out = args.out or Path.cwd() / default_name(meta)
    out.write_text(render(model), encoding="utf-8")
    if args.json:
        out.with_suffix(".json").write_text(json.dumps(model, indent=1), encoding="utf-8")
    print(f"prmap: wrote {out}", file=sys.stderr)
    if not args.no_open and not args.text:
        webbrowser.open(out.resolve().as_uri())
    return 0


def redraw(paths: list[str]) -> int:
    """Rewrite map files with the current look, from the analysis each one carries."""
    if not paths:
        print("prmap: give the map files to redraw, e.g. prmap redraw prmap-*.html", file=sys.stderr)
        return 2
    failed = 0
    for name in paths:
        path = Path(name)
        try:
            model = model_of(path.read_text(encoding="utf-8"))
        except OSError as e:
            model, why = None, str(e)
        else:
            why = "not a prmap map file"
        if model is None:
            print(f"prmap: skipped {path}: {why}", file=sys.stderr)
            failed += 1
            continue
        path.write_text(render(model), encoding="utf-8")
        print(f"prmap: redrew {path}", file=sys.stderr)
    return 1 if failed else 0


def text(paths: list[str]) -> int:
    """Print saved maps (a map page, or its --json file) as plain text."""
    if not paths:
        print("usage: prmap text MAP.html|MAP.json ...", file=sys.stderr)
        return 2
    status = 0
    for path in paths:
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError as e:
            print(f"prmap: {path}: {e.strerror}", file=sys.stderr)
            status = 1
            continue
        try:
            model = json.loads(raw) if path.endswith(".json") else model_of(raw)
        except ValueError:
            model = None
        if not model or "boxes" not in model:
            print(f"prmap: {path} is not a prmap map", file=sys.stderr)
            status = 1
            continue
        sys.stdout.write(as_text(model))
    return status


def clear_cache() -> int:
    if not CACHE.exists():
        print(f"prmap: nothing to clear ({CACHE} does not exist)", file=sys.stderr)
        return 0
    size = sum(f.stat().st_size for f in CACHE.rglob("*") if f.is_file() and not f.is_symlink())
    shutil.rmtree(CACHE)
    print(f"prmap: deleted {CACHE} ({size / 1e6:.0f} MB)", file=sys.stderr)
    return 0


def default_name(meta: dict) -> str:
    if meta.get("pr"):
        slug = meta.get("slug", "").replace("/", "-")
        return f"prmap-{slug}-{meta['pr']}.html"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", meta["head_label"]).strip("-")
    return f"prmap-{safe or 'head'}.html"


def resolve_target(args) -> tuple[Path, str, str, dict, "Callable[[], None] | None"]:
    """Repo, base ref, head ref, page metadata, and what to clean up afterwards."""
    cwd_repo = gitio.repo_root(args.repo or Path.cwd())
    if args.repo and cwd_repo is None:
        raise gitio.GitError(f"{args.repo} is not a git repository")

    target = args.target
    if target and (m := gitio.PR_URL.search(target)):
        slug, number = f"{m.group(1)}/{m.group(2)}", int(m.group(3))
        if not gitio.SLUG.match(slug):
            raise gitio.GitError(f"{slug!r} does not look like a GitHub owner/repo.")
        repo = cwd_repo if cwd_repo and (gitio.remote_slug(cwd_repo) or "").lower() == slug.lower() else None
        print(f"prmap: asking GitHub about {slug} #{number}", file=sys.stderr)
        pr = gitio.pr_info(number, slug, repo)
        if repo is None:
            fresh = not (CACHE / slug).exists()
            print(f"prmap: {'cloning' if fresh else 'updating the cached clone of'} {slug} in {CACHE}", file=sys.stderr)
            repo = gitio.ensure_clone(slug, CACHE)
            base, head = gitio.fetch_pr_refs(repo, pr)
            gitio.prefetch(repo, head)
            return repo, base, head, pr_meta(pr), None
        print(f"prmap: fetching #{number} into {repo}", file=sys.stderr)
        base, head = gitio.fetch_pr_refs(repo, pr)
        return repo, base, head, pr_meta(pr), lambda: gitio.drop_pr_refs(repo, pr)

    if target and target.lstrip("#").isdigit():
        if cwd_repo is None:
            raise gitio.GitError("Run this inside a clone of the repo, or pass the full PR URL.")
        print(f"prmap: asking GitHub about #{target.lstrip('#')}", file=sys.stderr)
        pr = gitio.pr_info(int(target.lstrip("#")), gitio.remote_slug(cwd_repo), cwd_repo)
        base, head = gitio.fetch_pr_refs(cwd_repo, pr)
        return cwd_repo, base, head, pr_meta(pr), lambda: gitio.drop_pr_refs(cwd_repo, pr)

    if target:
        raise gitio.GitError(f"Don't know how to read {target!r}. Give a PR number, a PR URL, or --base/--head.")
    if cwd_repo is None:
        raise gitio.GitError("Not inside a git repository. Pass --repo, or a PR URL.")
    base = args.base or gitio.default_base(cwd_repo)
    head = args.head or "HEAD"
    head_label = head
    if head == "HEAD":
        branch = subprocess.run(["git", "-C", str(cwd_repo), "branch", "--show-current"],
                                capture_output=True, text=True).stdout.strip()
        head_label = branch or "HEAD"
    n_commits = int(gitio.git(cwd_repo, "rev-list", "--count", "--end-of-options", f"{base}..{head}").strip() or 0)
    subject = gitio.git(cwd_repo, "log", "-1", "--format=%s", "--end-of-options", head).strip()
    meta = {
        "title": subject if n_commits == 1 else f"{head_label} ({n_commits} commits)",
        "pr": None, "url": None, "author": None, "slug": gitio.remote_slug(cwd_repo),
        "base_label": base, "head_label": head_label, "repo_name": cwd_repo.name,
    }
    return cwd_repo, base, head, meta, None


def build(target: str | None = None, repo: Path | None = None, base: str | None = None, head: str | None = None,
          depth: int | None = None, max_callers: int = 12, time_limit: float = 600) -> tuple[dict, dict]:
    """The map of a PR or branch and the repo-wide call graph behind it (graph.py). Raises gitio.GitError."""
    from types import SimpleNamespace
    if target and ".." in target and not gitio.PR_URL.search(target):
        base, _, head = target.partition("..")
        target = None
    args = SimpleNamespace(target=target or None, repo=repo, base=base or None, head=head or None)
    raw: dict = {}
    cleanup = None
    try:
        repo_, base_, head_, meta, cleanup = resolve_target(args)
        print(f"prmap: {meta['title']}", file=sys.stderr)
        model = analyze(repo_, base_, head_, meta, depth=depth, max_callers=max_callers, time_limit=time_limit,
                        graph=raw)
        raw["repo"] = repo_
    finally:
        if cleanup:
            cleanup()
    return model, raw


def pr_meta(pr: gitio.PullRequest) -> dict:
    return {
        "title": pr.title, "pr": pr.number, "url": pr.url, "author": pr.author, "slug": pr.slug,
        "base_label": pr.base_ref, "head_label": pr.head_ref, "repo_name": pr.slug,
    }


if __name__ == "__main__":
    raise SystemExit(main())
