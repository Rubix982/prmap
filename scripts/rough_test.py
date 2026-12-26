"""Read many merged PRs' maps the way their maintainers would, and list the claims that look wrong.

    python scripts/rough_test.py [--per-repo 4] [--repos tokio-rs/axum,google/gson] [--jobs 5] [--out FILE.json]

Whole-repository percentages hide a wrong claim about one changed method. This asks, per PR:
  callers   a changed method the map says nothing calls, though a line elsewhere looks like a call of it
  files     a changed method whose name only it has, and a file that seems to call it but is not on the map
  fit       a caller the map says no longer fits: a merged PR compiled, or passed its tests, so most are wrong
  removed   a removed method the map says is still called: wrong for the same reason
  crash     no map at all
Every row is a suspicion to read, not a verdict. PRs are the latest merged ones of 2 to 20 files and 20 to
1,500 added lines, in the clones prmap keeps in ~/.cache/prmap, so nothing is chosen for how it looks.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import contextlib
import io
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from check_links import refs  # noqa: E402
from prmap.analyze import analyze  # noqa: E402
from prmap.cli import CACHE  # noqa: E402

DEFINES = r"(?:\b(?:def|func|fn|function|class|void|async|public|private|protected|internal|static|override|abstract)\b)"
COMMENT = re.compile(r"^\s*(?://|#(?!\[)|\*|/\*|--|\"\"\")")
GLOBS = {"python": ["*.py"], "go": ["*.go"], "rust": ["*.rs"], "java": ["*.java"], "csharp": ["*.cs"]}
JS = ["*.ts", "*.tsx", "*.js", "*.jsx", "*.mts", "*.mjs"]


def pick(slug: str, n: int, skip: int = 0) -> list[int]:
    r = subprocess.run(["gh", "pr", "list", "-R", slug, "--state", "merged", "--limit", "60", "--json",
                        "number,changedFiles,additions"], capture_output=True, text=True, timeout=120)
    rows = json.loads(r.stdout or "[]")
    return [x["number"] for x in rows if 2 <= x["changedFiles"] <= 20 and 20 <= x["additions"] <= 1500][skip:skip + n]


def looks_called(repo: Path, head: str, box: dict) -> list[str]:
    """Lines outside the method that seem to call it."""
    name = re.sub(r"<.*|\s#\d+$", "", box["qual"]).split(".")[-1] if box["kind"] != "constructor" else box["container"] or ""
    if not re.fullmatch(r"\w{3,}", name):
        return []
    r = subprocess.run(["git", "-C", str(repo), "grep", "-nwE", rf"{name}(::)?(<[^()]*>)?\(", head, "--",
                        *GLOBS.get(box["lang"], JS)], capture_output=True, text=True, errors="replace", timeout=60)
    out = []
    for row in r.stdout.splitlines():
        _, path, line, code = row.split(":", 3)
        if (path == box["path"] and box["line"] <= int(line) <= box["end"]) or COMMENT.match(code):
            continue
        if re.search(DEFINES + rf"[^=(]*\b{name}(<[^()]*>)?\(", code) or re.match(rf"\s*(async )?{name}\([^)]*\)[^;]*\{{\s*$", code):
            continue
        out.append(f"{path}:{line}: {code.strip()[:130]}")
    return out


def defined_once(repo: Path, head: str, box: dict) -> bool:
    name = re.sub(r"<.*|\s#\d+$", "", box["qual"]).split(".")[-1]
    if not re.fullmatch(r"\w{3,}", name) or box["kind"] == "constructor":
        return False
    typed = rf"|[\w>\]?] {name}(<[^()]*>)?\([^)]*(\)[^;.]*\{{|,)?\s*$" if box["lang"] in ("java", "csharp") else ""
    r = subprocess.run(["git", "-C", str(repo), "grep", "-hwE",
                        rf"(def|func|fn|function)( \([^)]*\))? {name}\b|^\s*(async )?{name}\([^;]*\{{\s*$|\b{name}\s*[:=] *(async )?(\(|function){typed}",
                        head, "--", *GLOBS.get(box["lang"], JS)], capture_output=True, text=True, errors="replace", timeout=60)
    return len(r.stdout.splitlines()) == 1


def one(slug: str, number: int) -> dict:
    out = {"pr": f"{slug}#{number}", "rows": [], "methods": 0, "links": 0}
    t = time.time()
    try:
        repo, base, head = refs(slug, number)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            m = analyze(repo, base, head, {"title": "", "pr": number, "slug": slug})
        if "ran out of time" in err.getvalue() or "stopped linking" in err.getvalue():
            out["rows"].append(["crash", "", "ran out of time"])
        for b in m["boxes"]:
            if b["status"] not in ("added", "modified", "deleted"):
                continue
            out["methods"] += 1
            out["links"] += len(b["callers"])
            for c in b["callers"]:
                if b["status"] == "deleted":
                    out["rows"].append(["removed", b["qual"], f"{c['path']}:{c['line']} {c['confidence']} {c['code'][:120]}"])
                elif c["fit"] in (False, "no", "breaks", "bad"):
                    out["rows"].append(["fit", b["qual"], f"{c['path']}:{c['line']} {c['confidence']} {c['fit_reason']} | {c['code'][:120]}"])
            if b["status"] != "deleted" and not b["callers"] and not b["test"]:
                seen = looks_called(repo, head, b)
                if seen:
                    out["rows"].append(["callers", b["qual"], f"{b['path']}:{b['line']} ({len(seen)}) e.g. {seen[0]}"])
            elif b["status"] != "deleted" and not b["test"] and defined_once(repo, head, b):
                have = {c["path"] for c in b["callers"]} | {b["path"]}
                seen = {s.split(":", 1)[0]: s for s in looks_called(repo, head, b)}
                for path in sorted(set(seen) - have)[:3]:
                    out["rows"].append(["files", b["qual"], seen[path]])
    except Exception as e:  # noqa: BLE001 - the point is to find these
        out["rows"].append(["crash", "", f"{type(e).__name__}: {str(e)[:200]}"])
    out["seconds"] = round(time.time() - t, 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--per-repo", type=int, default=4)
    ap.add_argument("--repos", default="")
    ap.add_argument("--skip", type=int, default=0, help="leave out the latest N, for PRs no earlier run has seen")
    ap.add_argument("--jobs", type=int, default=5)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    slugs = args.repos.split(",") if args.repos else sorted(
        str(p.parent.relative_to(CACHE)) for p in [*CACHE.glob("*/*/HEAD"), *CACHE.glob("*/*/.git")] if not p.parts[-3].startswith("_"))
    with cf.ThreadPoolExecutor(8) as pool:
        todo = dict(zip(slugs, pool.map(lambda s: pick(s, args.per_repo, args.skip), slugs)))
    done = []
    with cf.ProcessPoolExecutor(args.jobs) as pool:
        for job in cf.as_completed([pool.submit(lots, s, ns) for s, ns in todo.items()]):
            done += job.result()
            for r in job.result():
                print(f"## {r['pr']}  {r['methods']} methods, {r['links']} links, {r['seconds']}s", flush=True)
                for row in r["rows"]:
                    print("   ", " | ".join(row)[:330], flush=True)
            if args.out:
                Path(args.out).write_text(json.dumps(done, indent=1))
    kinds = [row[0] for r in done for row in r["rows"]]
    print(f"{len(done)} PRs, {sum(r['methods'] for r in done)} changed methods, {sum(r['links'] for r in done)} links;",
          ", ".join(f"{k}: {kinds.count(k)}" for k in ("callers", "files", "fit", "removed", "crash")))
    return 0


def lots(slug: str, numbers: list[int]) -> list[dict]:
    return [one(slug, n) for n in numbers]  # one clone at a time: two fetches into it would collide


if __name__ == "__main__":
    sys.exit(main())
