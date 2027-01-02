"""The author checks their own change before opening a PR: `prmap self-check` maps the current branch against
its base, uncommitted and new files included, and lists what the change breaks outside itself (calls that no
longer fit a changed signature, calls to a removed method) and what it may change for code it did not touch
(callers of a method that now raises or returns something else). Written for Claude Code or Codex to run on a
change they just wrote, by hand or from a hook; a person can run it too.

Uncommitted changes are read from a commit object made for the occasion: the working tree's files written to a
temporary index, then `git write-tree` and `git commit-tree`. No branch, index or file of the repository
changes; the objects stay unreferenced until git's own clean-up removes them."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from . import gitio

MAX_NEW_FILE = 2_000_000  # untracked files larger than this are left out (logs, data, builds)
MAX_LISTED = 8            # callers listed per method; the rest are counted
MAX_UNUSED = 3            # new methods nothing calls named per folder; more become one line
CACHE = Path.home() / ".cache" / "prmap" / "self-check"


def _git(repo: Path, *args: str, env: dict | None = None, stdin: bytes | None = None) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True,
                          env=env or gitio.git_env(), timeout=300)
    if proc.returncode != 0:
        raise gitio.GitError(f"git {' '.join(args[:2])} failed:\n{proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout.decode("utf-8", "replace")


def worktree_commit(repo: Path) -> str | None:
    """A commit whose files are the working tree's, uncommitted edits and new files that git does not ignore
    included, on top of HEAD; None when the working tree has nothing HEAD lacks."""
    if not _git(repo, "status", "--porcelain", "--untracked-files=all").strip():
        return None
    with tempfile.TemporaryDirectory(prefix="prmap-") as tmp:
        env = {**gitio.git_env(), "GIT_INDEX_FILE": str(Path(tmp) / "index"),
               # The commit is never shared or referenced; it needs some author, not the person's.
               "GIT_AUTHOR_NAME": "prmap", "GIT_AUTHOR_EMAIL": "prmap@localhost",
               "GIT_COMMITTER_NAME": "prmap", "GIT_COMMITTER_EMAIL": "prmap@localhost"}
        _git(repo, "read-tree", "HEAD", env=env)
        _git(repo, "add", "-u", "--", ".", env=env)
        new = [p for p in _git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if p]
        new = [p for p in new if (repo / p).is_file() and not (repo / p).is_symlink()
               and (repo / p).stat().st_size <= MAX_NEW_FILE]
        if new:
            _git(repo, "add", "--pathspec-from-file=-", "--pathspec-file-nul", env=env,
                 stdin="\0".join(new).encode())
        tree = _git(repo, "write-tree", env=env).strip()
        if tree == _git(repo, "rev-parse", "HEAD^{tree}").strip():
            return None
        return _git(repo, "commit-tree", tree, "-p", "HEAD", "-m", "prmap self-check: the working tree",
                    env=env).strip()


# ---- what the change breaks, and what it may change

def findings(model: dict) -> dict:
    """breaks: calls outside the change that no longer work with it. look: callers the change did not touch
    that may behave differently, and other things worth a look before opening the PR."""
    breaks, look = [], []
    for b in model["boxes"]:
        if b["status"] == "context":
            continue
        if b["status"] == "deleted":
            sure = [c for c in b["callers"] if c["confidence"] == "sure"]
            maybe = [c for c in b["callers"] if c["confidence"] != "sure"]
            if sure:
                breaks.append({"kind": "removed", "method": b["qual"], "box": b["id"], "callers": sure,
                               "text": f"{b['qual']} is removed, but {_n(len(sure), 'place')} still "
                                       f"{'calls' if len(sure) == 1 else 'call'} it"})
            elif maybe:
                look.append({"kind": "removed", "method": b["qual"], "box": b["id"], "callers": maybe,
                             "text": f"{b['qual']} is removed, and {_n(len(maybe), 'call')} found by name only "
                                     f"may still point to it"})
            continue
        outside = [c for c in b["callers"] if not c["touched"]]
        if b.get("sig_changed"):
            broken = [c for c in outside if c.get("fit") == "breaks"]
            unknown = [c for c in outside if c.get("fit") is None]
            if broken:
                breaks.append({"kind": "signature", "method": b["qual"], "box": b["id"],
                               "sigs": [b.get("old_sig"), b["sig"]], "callers": broken,
                               "text": f"{b['qual']} changed its signature ({b.get('old_sig')} -> {b['sig']}), "
                                       f"and {_n(len(broken), 'call')} outside the change no longer "
                                       f"{'fits' if len(broken) == 1 else 'fit'} it"})
            if unknown:
                look.append({"kind": "signature", "method": b["qual"], "box": b["id"],
                               "sigs": [b.get("old_sig"), b["sig"]], "callers": unknown,
                             "text": f"{b['qual']} changed its signature, and prmap could not tell whether "
                                     f"{_n(len(unknown), 'call')} outside the change still "
                                     f"{'fits' if len(unknown) == 1 else 'fit'} it"})
        bh = b.get("behaviour") or {}
        said = []
        for key, word in (("raises", "now raises"), ("returns", "now returns"), ("writes", "no longer writes")):
            g = bh.get(key) or {}
            items = g.get("before" if key == "writes" else "now") or []
            if items:
                first = re.sub(r"^(raise|throw) ", "", items[0])  # "now raises KeyError", not "raises raise"
                said.append(f"{word} {first}" + (f" (and {len(items) - 1} more)" if len(items) > 1 else ""))
        users = [c for c in outside if not c["test"]]
        if said and users and not b["test"]:
            look.append({"kind": "behaviour", "method": b["qual"], "box": b["id"], "callers": users,
                         "text": f"{b['qual']} {'; '.join(said)}; {_n(len(users), 'caller')} outside the change"})
    look += _unused([b for b in model["boxes"] if b.get("unused")])
    for name, m in (model.get("removed_mentions") or {}).items():
        places = m.get("places") or []
        look.append({"kind": "mentioned", "method": name, "box": None, "callers": [],
                     "places": places,
                     "text": f"{name} ({m.get('kind')}) is removed, but the head still mentions it in "
                             f"{_n(len(places), 'place')}"})
    return {"breaks": breaks, "look": look}


def _unused(boxes: list[dict]) -> list[dict]:
    """New methods nothing calls (unused.py). Several in one folder are one line: a component library added whole
    brings parts the change does not use, and a line for each buries the rest."""
    folders: dict[str, list[dict]] = {}
    for b in boxes:
        folders.setdefault(str(Path(b["path"]).parent), []).append(b)
    out = []
    for folder, bs in folders.items():
        folder = "The top folder" if folder == "." else folder
        if len(bs) > MAX_UNUSED:
            names = ", ".join(b["qual"] for b in bs[:MAX_UNUSED])
            out.append({"kind": "unused", "method": folder, "box": None, "callers": [],
                        "text": f"{folder} has {len(bs)} new methods that nothing in this repository calls yet: "
                                f"{names} and {len(bs) - MAX_UNUSED} more"})
        else:
            out += [{"kind": "unused", "method": b["qual"], "box": b["id"], "callers": [],
                     "text": f"{b['qual']} is new and nothing in this repository calls it yet ({b['path']}:{b['line']})"}
                    for b in bs]
    return out


def _n(k: int, word: str) -> str:
    return f"{k} {word}{'' if k == 1 else 's'}"


def report_text(model: dict, found: dict, what: str) -> str:
    changed = [b for b in model["boxes"] if b["status"] in ("added", "modified", "deleted")]
    files = len({b["path"] for b in changed})
    out = [f"prmap self-check: {what} ({_n(len(changed), 'method')} changed in {_n(files, 'file')})."]
    if not changed:
        out.append("No method changed, so there is nothing to check against its callers.")
        return "\n".join(out) + "\n"
    if found["breaks"]:
        out += ["", f"BREAKS ({len(found['breaks'])}): code outside the change that no longer works with it."]
        for f in found["breaks"]:
            out += _item(f)
    if found["look"]:
        out += ["", f"TO LOOK AT ({len(found['look'])}): code the change did not touch that may behave "
                    "differently, and loose ends."]
        for f in found["look"]:
            out += _item(f)
    if not (found["breaks"] or found["look"]):
        out.append("Nothing found: every caller outside the change still fits, and no changed method raises or "
                   "returns anything new to code the change did not touch.")
    langs = ", ".join(sorted((model.get("coverage") or {}).get("by_family") or {})) or "none"
    out += ["", f"prmap read calls in {langs} files; calls by reflection, through a stored function value or "
                "from other services are not seen."]
    return "\n".join(out) + "\n"


def _item(f: dict) -> list[str]:
    out = [f"  {f['text']}"]
    for c in f["callers"][:MAX_LISTED]:
        why = f"  ({c['fit_reason']})" if c.get("fit") == "breaks" and c.get("fit_reason") else ""
        code = f": {c['code'].strip()}" if c.get("code") else ""
        out.append(f"    {c['path']}:{c['line']} in {c['name']}{code}{why}")
    if len(f["callers"]) > MAX_LISTED:
        out.append(f"    and {len(f['callers']) - MAX_LISTED} more")
    for p in (f.get("places") or [])[:MAX_LISTED]:
        out.append(f"    {p['path']}:{p['line']}: {p.get('code', '')}".rstrip(": "))
    return out


# ---- running it

def target(repo: Path | None, base: str | None, committed: bool) -> tuple[Path, str, str, str]:
    """The repository's root, the base, the head to compare (a commit of the working tree unless `committed`),
    and a line saying what is compared."""
    root = gitio.repo_root(repo or Path.cwd())
    if root is None:
        raise gitio.GitError("Not inside a git repository. Run this in the repository you changed, or pass --repo.")
    base = base or gitio.default_base(root)
    head = None if committed else worktree_commit(root)
    branch = subprocess.run(["git", "-C", str(root), "branch", "--show-current"],
                            capture_output=True, text=True).stdout.strip() or "HEAD"
    what = f"{branch} against {base}" + ("" if head is None else ", uncommitted changes included")
    return root, base, head or "HEAD", what


def check(repo: Path | None = None, base: str | None = None, committed: bool = False) -> tuple[dict, dict, str]:
    """The map of the branch (with the working tree unless `committed`), what it breaks and may change, and a
    line saying what was compared."""
    from .cli import build
    root, base, head, what = target(repo, base, committed)
    # The same files against the same base, read by the same prmap, give the same answer: a hook that runs at
    # every stop of an agent then waits only when something changed.
    code = max(f.stat().st_mtime_ns for f in Path(__file__).parent.glob("*.py"))
    key = hashlib.sha256(f"{root}\0{gitio.rev_parse(root, base)}\0{code}\0"
                         f"{_git(root, 'rev-parse', head + '^{tree}').strip()}".encode()).hexdigest()[:24]
    cached = CACHE / f"{key}.json"
    try:
        model = json.loads(cached.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        model, _ = build(None, root, base, head)
        model["meta"]["title"] = what
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            cached.write_text(json.dumps(model), encoding="utf-8")
        except OSError:
            pass
    return model, findings(model), what


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="prmap self-check",
        description="Before opening a PR: map your branch against its base, uncommitted changes included, and list "
                    "the calls outside your change that it breaks and the callers it may change. Exits 1 when "
                    "something breaks.")
    ap.add_argument("--repo", type=Path, help="the repository (default: the current directory)")
    ap.add_argument("--base", help="the branch you will open the PR against (default: the repo's default branch)")
    ap.add_argument("--committed", action="store_true", help="only what is committed; leave uncommitted changes out")
    ap.add_argument("--json", action="store_true", help="print what was found as JSON")
    ap.add_argument("--hook", action="store_true",
                    help="for a Claude Code Stop hook or a git pre-push hook: print nothing when nothing breaks; "
                         "when something does, print the report to standard error and exit 2")
    ap.add_argument("-o", "--out", type=Path, help="also write the map to this file")
    args = ap.parse_args(argv)
    if args.hook and _stop_hook_active():
        return 0  # Claude is already going on because of this hook: don't hold it a second time
    try:
        if args.hook:  # a hook speaks only when something breaks: no progress lines
            with contextlib.redirect_stderr(io.StringIO()):
                model, found, what = check(args.repo, args.base, args.committed)
        else:
            model, found, what = check(args.repo, args.base, args.committed)
    except gitio.GitError as e:
        print(f"prmap: {e}", file=sys.stderr)
        return 0 if args.hook else 1  # a hook that cannot run should not stop the work
    if args.out:
        from .render import render
        args.out.write_text(render(model), encoding="utf-8")
        print(f"prmap: wrote {args.out}", file=sys.stderr)
    if args.json:
        print(json.dumps({"what": what, **found}, indent=1, default=str))
    elif args.hook:
        if found["breaks"]:
            sys.stderr.write(report_text(model, found, what)
                             + "\nFix the calls under BREAKS, or say why they are fine, before finishing.\n")
            return 2
        return 0
    else:
        sys.stdout.write(report_text(model, found, what))
    return 1 if found["breaks"] else 0


def _stop_hook_active() -> bool:
    """Claude Code passes its hooks a JSON object on standard input; stop_hook_active is true when Claude is
    already continuing because a Stop hook held it. A git hook passes ref lines, which are ignored."""
    if sys.stdin is None or sys.stdin.isatty() or os.environ.get("PRMAP_NO_STDIN"):
        return False
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return False
    return isinstance(data, dict) and bool(data.get("stop_hook_active"))
