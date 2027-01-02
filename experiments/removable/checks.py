"""Run the four checks on every labelled method of each fetched PR.

    python checks.py PRE_FEATURES.csv REPOS_DIR OUT.csv      (README.md says what each check is)"""
import ast
import concurrent.futures as cf
import contextlib
import csv
import io
import json
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from prmap import unused  # noqa: E402
from prmap.analyze import analyze  # noqa: E402
from prmap.resolve import is_test_path  # noqa: E402


def passes_along(text: str) -> bool:
    try:
        f = ast.parse(textwrap.dedent(text)).body[0]
    except (SyntaxError, IndexError, ValueError):
        return False
    if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) or f.decorator_list or f.name.startswith("__"):
        return False
    body = f.body[1:] if isinstance(f.body[0], ast.Expr) and isinstance(f.body[0].value, ast.Constant) else f.body
    if len(body) != 1 or not isinstance(body[0], (ast.Return, ast.Expr)):
        return False
    call = body[0].value
    call = call.value if isinstance(call, ast.Await) else call
    if not isinstance(call, ast.Call):
        return False
    a = f.args
    own = {x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs, *filter(None, (a.vararg, a.kwarg))]}

    def given(x) -> bool:
        x = x.value if isinstance(x, ast.Starred) else x
        return isinstance(x, ast.Constant) or isinstance(x, ast.Name) and x.id in own or \
            isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id in ("self", "cls")
    return all(map(given, call.args)) and all(given(k.value) for k in call.keywords)


def unused_option(d, callers: list) -> bool | None:
    """None when it cannot be told: no optional parameter, no caller outside tests, or a caller passing *args."""
    ps = [p for p in d.params or [] if p.name not in ("self", "cls")]
    opts = [(i, p) for i, p in enumerate(ps) if p.kind in ("opt", "kwopt")]
    calls = [c for x in callers for c in x.calls if c.name == d.name]
    if not opts or not calls or all(is_test_path(x.path) for x in callers) or any(c.args is None or c.kind == "ref" for c in calls):
        return None
    return any(not any(p.name in c.kwargs or p.kind == "opt" and c.args > i for c in calls) for i, p in opts)


def one(repo: Path, rows: list[dict]) -> list[dict]:
    info, raw = json.loads((repo / "ready.json").read_text()), {}
    meta = {"title": "", "pr": None, "url": None, "author": None, "slug": None, "base_label": "base",
            "head_label": "opened", "repo_name": repo.name}
    with contextlib.redirect_stderr(io.StringIO()):
        m = analyze(repo, "base", "opened", meta, time_limit=400, graph=raw)
    boxes = {}
    for b in m["boxes"]:
        if b["status"] in ("added", "modified"):
            boxes.setdefault((b["path"], b["container"] or "", b["name"]), b)
    defs = {(d.path, d.start, d.name): d for d in raw["defs"]}
    found, lone = [], []
    for r in rows:
        b = boxes.get((r["filepath"], r["class_name"], r["method_name"])) or next(
            (v for (p, c, n), v in boxes.items() if p == r["filepath"] and n == r["method_name"]), None)
        d = defs.get((b["path"], b["line"], b["name"])) if b else None
        found.append((r, b, d))
        if d is not None and b["callers"] and all(c["test"] for c in b["callers"]):
            lone.append(d)
    # "Only tests": the name must appear nowhere outside tests either.
    texts = unused.mentioned(repo, "opened", lone, tests=False) if lone else set()
    out = []
    for r, b, d in found:
        row = {"pr": info["url"], "repo": info["slug"], "path": r["filepath"], "cls": r["class_name"], "name": r["method_name"],
               "deleted": int(r["status"] == "deleted"), "refactor": int(r["survival_status"].startswith("ref_")),
               "test": r["is_in_test_code"], "loc": r["code_loc"], "found": int(d is not None), "status": b["status"] if b else "",
               "stopped": int(bool(m["stopped_early"]))}
        if d is not None:
            callers = [x[0] for x in raw["up"].get(id(d), {}).values()]
            opt = unused_option(d, callers)
            row |= {"unused": int(bool(b.get("unused"))), "no_caller": int(not b["callers"]),
                    "only_tests": int(any(d is x for x in lone) and id(d) not in texts),
                    "passes_along": int(passes_along(d.text)), "unused_option": "" if opt is None else int(opt)}
        out.append(row)
    return out


if __name__ == "__main__":
    labels: dict[str, list] = {}
    for r in csv.DictReader(open(sys.argv[1])):
        labels.setdefault(r["pr_url"], []).append(r)
    repos = [p.parent for p in sorted(Path(sys.argv[2]).glob("*/ready.json"))]
    rows = []
    with cf.ProcessPoolExecutor(5) as ex:
        jobs = {ex.submit(one, p, labels[json.loads((p / "ready.json").read_text())["url"]]): p for p in repos}
        for j in cf.as_completed(jobs):
            try:
                rows += j.result()
                print(jobs[j].name, len(j.result()), flush=True)
            except Exception as e:
                print(jobs[j].name, "FAILED", repr(e)[:300], flush=True)
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(sys.argv[3], "w", newline="") as f:
        w = csv.DictWriter(f, keys)
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["pr"], r["path"], r["name"])))
