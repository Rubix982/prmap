"""Rerun prmap on a fixed set of real PRs and compare every caller link with a saved list.

    python scripts/check_links.py save  [--set tuned|fresh]   # write tests/links/<set>.json
    python scripts/check_links.py check [--set tuned|fresh]   # rerun and diff against it; exit 1 if anything changed
    python scripts/check_links.py sample [--set ...] [-n 30]  # print random links with their calling line, to read

The "tuned" set is the nine PRs every rule so far was found and fixed on. The "fresh" set was
picked afterwards and never used for tuning, so its numbers are the honest ones.

Needs the GitHub CLI for PRs not yet cached: clones go to ~/.cache/prmap, as for `prmap <url>`.
Not part of `pytest`, since it needs network access the first time and a few minutes each run.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import io
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from prmap import gitio  # noqa: E402
from prmap.analyze import analyze  # noqa: E402
from prmap.cli import CACHE  # noqa: E402

SETS = {
    "tuned": [("honojs/hono", 5693), ("spf13/cobra", 2356), ("pallets/flask", 5928), ("encode/httpx", 3673),
              ("google/gson", 3185), ("apache/commons-lang", 1927), ("tokio-rs/axum", 3981),
              ("App-vNext/Polly", 3313), ("jbogard/MediatR", 1192)],
    # Picked on 2026-12-09 by a fixed rule, before looking at any result: per repo, the most recently
    # merged PR changing 2-15 files of its language and 40-800 lines.
    "fresh": [("gin-gonic/gin", 4878), ("go-chi/chi", 1269), ("FasterXML/jackson-databind", 6555),
              ("apache/commons-io", 952), ("clap-rs/clap", 6569), ("BurntSushi/ripgrep", 3630),
              ("encode/starlette", 3736), ("trpc/trpc", 8274), ("serilog/serilog", 2343)],
}


def refs(slug: str, number: int) -> tuple[Path, str, str]:
    """The cached clone and the PR's base and head refs, fetching what is missing."""
    repo = CACHE / slug
    base, head = f"refs/prmap/pr-{number}/base", f"refs/prmap/pr-{number}/head"
    if repo.exists() and gitio.ref_exists(repo, base) and gitio.ref_exists(repo, head):
        return repo, base, head
    pr = gitio.pr_info(number, slug, None)
    repo = gitio.ensure_clone(slug, CACHE)
    base, head = gitio.fetch_pr_refs(repo, pr)
    gitio.prefetch(repo, head)
    return repo, base, head


def links(name: str, with_code: bool = False) -> list[dict]:
    out = []
    for slug, number in SETS[name]:
        repo, base, head = refs(slug, number)
        with contextlib.redirect_stderr(io.StringIO()):
            m = analyze(repo, base, head, {"title": "", "pr": number, "slug": slug})
        for b in m["boxes"]:
            for c in b["callers"]:
                row = {"pr": f"{slug}#{number}", "method": b["qual"], "method_path": b["path"], "lang": b["lang"],
                       "caller": c["name"], "caller_path": c["path"], "line": c["line"],
                       "confidence": c["confidence"], "via": c.get("via"), "fit": c.get("fit"),
                       "fit_reason": c.get("fit_reason", "")}
                if with_code:
                    row["code"] = c.get("code", "")
                out.append(row)
        print(f"  {slug}#{number}: {sum(1 for r in out if r['pr'] == f'{slug}#{number}')} links", file=sys.stderr)
    return out


def key(r: dict) -> tuple:
    return r["pr"], r["method"], r["method_path"], r["caller"], r["caller_path"]


def summary(rows: list[dict]) -> str:
    conf = collections.Counter(r["confidence"] for r in rows)
    fits = collections.Counter(r["fit"] for r in rows if r["fit"])
    return (f"{len(rows)} links: {conf['sure']} solid, {conf['likely']} dashed "
            f"({sum(1 for r in rows if r['via'])} through an interface); "
            f"signature checks: {dict(fits) or 'none'}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=["save", "check", "sample"])
    ap.add_argument("--set", default="tuned", choices=sorted(SETS))
    ap.add_argument("-n", type=int, default=30, help="how many links `sample` prints per kind")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    saved = ROOT / "tests" / "links" / f"{args.set}.json"

    if args.action == "sample":
        rows = links(args.set, with_code=True)
        print(summary(rows))
        rnd = random.Random(args.seed)
        for kind in ("sure", "likely"):
            pool = [r for r in rows if r["confidence"] == kind]
            per, pick = collections.Counter(), []
            rnd.shuffle(pool)
            for r in pool:  # at most two per method, so one busy method does not fill the sample
                if per[(r["pr"], r["method"], r["method_path"])] < 2:
                    per[(r["pr"], r["method"], r["method_path"])] += 1
                    pick.append(r)
                if len(pick) == args.n:
                    break
            print(f"\n--- {len(pick)} {'solid' if kind == 'sure' else 'dashed'} links")
            for i, r in enumerate(pick, 1):
                via = f"  (through {r['via']})" if r["via"] else ""
                print(f"{i}. {r['pr']}  {r['method']} [{r['method_path']}]  <-  {r['caller']} "
                      f"[{r['caller_path']}:{r['line']}]{via}\n     {r['code']}")
        return 0

    rows = links(args.set)
    if args.action == "save":
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(sorted(rows, key=key), indent=0) + "\n")
        print(f"saved {saved.relative_to(ROOT)}: {summary(rows)}")
        return 0

    before = {key(r): r for r in json.loads(saved.read_text())}
    after = {key(r): r for r in rows}
    gone = [before[k] for k in before if k not in after]
    new = [after[k] for k in after if k not in before]
    changed = [(before[k], after[k]) for k in before if k in after
               and (before[k]["confidence"], before[k]["fit"], before[k]["via"]) != (after[k]["confidence"], after[k]["fit"], after[k]["via"])]
    show = lambda r: f"{r['pr']}  {r['method']}  <-  {r['caller']} [{r['caller_path']}:{r['line']}]  {r['confidence']}"
    for title, items in (("gone", gone), ("new", new)):
        for r in items:
            print(f"{title:8} {show(r)}")
    for a, b in changed:
        print(f"changed  {show(b)}  (was {a['confidence']}, fit {a['fit']} -> {b['fit']})")
    print(f"before: {summary(list(before.values()))}\nnow:    {summary(rows)}")
    lost = [a for a, b in changed if a["confidence"] == "sure" and b["confidence"] != "sure"]
    lost += [r for r in gone if r["confidence"] == "sure"]
    print(f"{len(gone)} gone, {len(new)} new, {len(changed)} changed; {len(lost)} solid links lost")
    return 1 if gone or new or changed else 0


if __name__ == "__main__":
    sys.exit(main())
