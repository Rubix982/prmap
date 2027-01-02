"""Take out each piece of code a change added, one at a time, and see whether a test notices.

    python trial.py REPO BASE HEAD OUT.jsonl --paths prmap [--workers 6]      (README.md says what is tried)

Needs coverage and the repository's own test requirements in the Python that runs it. Works on copies in a temporary
folder; REPO itself is only read. It runs the repository's code, so use it on code you trust."""
import argparse
import ast
import concurrent.futures as cf
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}  # an edit in the same second with the same size would run the old code


def env(tree: Path) -> dict:
    """Tests that start the program in another folder must find this copy of it, not an installed one."""
    return {**ENV, "PYTHONPATH": str(tree)}


PYTEST = ["-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"]


def git(repo, *a) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, check=True).stdout


def added_lines(repo, base, head, paths) -> dict[str, set[int]]:
    out, path = {}, None
    for row in git(repo, "diff", "-U0", base, head, "--", *paths).decode().splitlines():
        if row.startswith("+++ "):
            path = row[6:] if row.endswith(".py") else None
        elif path and (m := re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", row)):
            n, k = int(m[1]), int(m[2] or 1)
            out.setdefault(path, set()).update(range(n, n + k))
    return {p: ls for p, ls in out.items() if ls}


class Piece:
    """One removal: bytes [a, b) of a file become `new`. `inside` are the smaller removals within it."""
    def __init__(self, path, what, a, b, new, lines, stmts):
        self.path, self.what, self.a, self.b, self.new = path, what, a, b, new
        self.lines, self.stmts, self.inside = lines, stmts, []


def pieces(path: str, src: bytes, added: set[int]) -> list[Piece]:
    starts = [0]
    for row in src.split(b"\n"):
        starts.append(starts[-1] + len(row) + 1)
    at = lambda line, col: starts[line - 1] + col  # noqa: E731  (ast counts columns in bytes)
    first = lambda n: min([n.lineno, *(d.lineno for d in getattr(n, "decorator_list", []))])  # noqa: E731
    span = lambda n: (at(n.lineno, n.col_offset), at(n.end_lineno, n.end_col_offset))  # noqa: E731
    text = lambda n: src[slice(*span(n))]  # noqa: E731

    def blank(n):
        return all(k in added or not src[starts[k - 1]:starts[k] - 1].strip() for k in range(first(n), n.end_lineno + 1))

    def stmts(n):
        """Lines where a statement starts, which coverage reports as run or not."""
        return {x.lineno for x in ast.walk(n) if isinstance(x, ast.stmt) and not _doc(x)}

    def walk(node, out, stmt):
        for n in ast.iter_child_nodes(node):
            here = out
            if isinstance(n, ast.stmt):
                stmt = n
                if blank(n) and not _doc(n) and not isinstance(n, ast.Pass) and getattr(n, "module", "") != "__future__":
                    a, b = at(first(n), n.col_offset), span(n)[1]
                    if getattr(n, "decorator_list", None):
                        a = starts[first(n) - 1] + n.col_offset
                    p = Piece(path, "remove", a, b, b"pass", (first(n), n.end_lineno), stmts(n))
                    out.append(p)
                    here = p.inside
            if n.__class__.__module__ == "ast" and hasattr(n, "lineno") and blank(n):
                line, own = (n.lineno, n.end_lineno), {stmt.lineno} if stmt else set()
                add = lambda what, a, b, new, lines=line: here.append(Piece(path, what, a, b, new, lines, own))  # noqa: E731,B023
                if isinstance(n, ast.If):
                    t = (n.test.lineno, n.test.end_lineno)
                    here.append(Piece(path, "condition always true", *span(n.test), b"True", t, own | {x for s in n.body for x in stmts(s)}))
                    if n.orelse:
                        here.append(Piece(path, "condition always false", *span(n.test), b"False", t, own | {x for s in n.orelse for x in stmts(s)}))
                elif isinstance(n, ast.Try) and not n.orelse and not n.finalbody:
                    a, b = span(n)
                    body_end = span(n.body[-1])[1]
                    new = src[a:body_end].replace(b"try:", b"if True:", 1)
                    here.append(Piece(path, "remove the try, keep its body", a, b, new, line, {n.body[0].lineno} | {x for h in n.handlers for s in h.body for x in stmts(s)}))
                elif isinstance(n, ast.BoolOp):
                    word = b" and " if isinstance(n.op, ast.And) else b" or "
                    for v in n.values:
                        rest = word.join(b"(" + text(x) + b")" for x in n.values if x is not v)
                        add("drop " + text(v).decode()[:90], *span(n), b"(" + rest + b")", (v.lineno, v.end_lineno))
                elif isinstance(n, ast.IfExp):
                    add("always " + text(n.body).decode()[:60], *span(n), b"(" + text(n.body) + b")")
                    add("always " + text(n.orelse).decode()[:60], *span(n), b"(" + text(n.orelse) + b")")
                elif isinstance(n, ast.Call):
                    for k in (k for k in n.keywords if k.arg):
                        a, b = span(k)
                        m = re.search(rb",\s*$", src[:a])
                        a = m.start() if m else a
                        if not m and (m2 := re.match(rb"\s*,\s*", src[b:])):
                            b += m2.end()
                        add("drop argument " + text(k).decode()[:60], a, b, b"", (k.lineno, k.end_lineno))
            if isinstance(n, ast.comprehension):
                for c in n.ifs:
                    if blank(c):
                        here.append(Piece(path, "drop filter " + text(c).decode()[:80], *span(c), b"True", (c.lineno, c.end_lineno), {stmt.lineno}))
            walk(n, here, stmt)
    out: list[Piece] = []
    walk(ast.parse(src), out, None)
    return out


def _doc(n) -> bool:
    return isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)


def coverage(tree: Path, tests: list[str], workers: int) -> dict[str, dict[int, set[str]]]:
    """path -> line -> the tests that run it ("" for what runs on import)."""
    (tree / ".cov").write_text(f"[run]\nparallel = True\ndata_file = {tree}/.covdata\ndynamic_context = test_function\nsource = {tree}\n")
    jobs = [subprocess.Popen([sys.executable, "-m", "coverage", "run", f"--rcfile={tree}/.cov", *PYTEST, *tests[i::workers]], cwd=tree, env=env(tree),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for i in range(workers)]
    for j in jobs:
        said = j.communicate()[0].decode("utf-8", "replace")
        if j.returncode:
            sys.exit("the tests fail before anything is removed:\n" + said[-2000:])
    subprocess.run([sys.executable, "-m", "coverage", "combine", f"--rcfile={tree}/.cov"], cwd=tree, env=env(tree), check=True, capture_output=True)
    subprocess.run([sys.executable, "-m", "coverage", "json", f"--rcfile={tree}/.cov", "--show-contexts", "-q", "-o", "cov.json"], cwd=tree, env=env(tree), check=True)
    data = json.loads((tree / "cov.json").read_text())
    return {p: {int(n): set(c) for n, c in f["contexts"].items()} for p, f in data["files"].items()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo", type=Path)
    ap.add_argument("base")
    ap.add_argument("head")
    ap.add_argument("out", type=Path)
    ap.add_argument("--paths", nargs="+", default=["."])
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--list", action="store_true", help="only say what would be tried")
    ap.add_argument("--again", type=Path, metavar="EARLIER.jsonl", help="try only the pieces that were flagged or unknown in an earlier run")
    args = ap.parse_args()
    top = Path(tempfile.mkdtemp(prefix="removal-")).resolve()
    first = top / "0"
    first.mkdir()
    subprocess.run(["tar", "-x", "-C", str(first)], input=git(args.repo, "archive", args.head), check=True)
    added = added_lines(args.repo, args.base, args.head, args.paths)
    srcs = {p: (first / p).read_bytes() for p in added}
    front = [x for p in added for x in pieces(p, srcs[p], added[p])]
    everything = list(front)
    for x in everything:
        everything += x.inside
    for x in everything:
        ast.parse(srcs[x.path][:x.a] + x.new + srcs[x.path][x.b:])  # a removal that is not Python would count as caught
    if args.again:
        rows = [json.loads(r) for r in args.again.read_text().splitlines()]
        # A part is found by its own words, since the rest of its condition may have changed; a whole by all its code.
        whole = lambda what, code: code if what in ("remove", "condition always true") else ""  # noqa: E731
        missed = {(r["path"], r["what"], whole(r["what"], r["code"])) for r in rows if r["verdict"] != "caught"}
        front = [x for x in everything if (x.path, x.what, whole(x.what, srcs[x.path][x.a:x.b].decode())) in missed]
        for x in front:
            x.inside = []
        everything = front
    print(f"{sum(map(len, added.values()))} added lines in {len(added)} files, up to {len(everything)} pieces", flush=True)
    if args.list:
        return
    files = sorted((str(p.relative_to(first)) for p in first.glob("tests/**/test_*.py")), key=lambda p: -(first / p).stat().st_size)
    t = time.time()
    ran = coverage(first, files, args.workers)
    print(f"tests pass; {time.time() - t:.0f}s with coverage", flush=True)
    for i in range(1, args.workers):
        shutil.copytree(first, top / str(i))
    free: queue.Queue = queue.Queue()
    for i in range(args.workers):
        free.put(top / str(i))

    def ids(x: Piece) -> list[str] | None:
        """The tests to run for a piece; None when a statement in it is never run by one."""
        cov, names = ran.get(x.path, {}), set()
        for n in x.stmts:
            if n not in cov:
                return None
            names |= cov[n]
        names.discard("")
        out = set()
        for name in names:  # tests.test_lines.test_x or test_lines.test_x
            mod, _, fn = name.rpartition(".")
            file = next((f for f in files if f[:-3].replace("/", ".").endswith(mod)), None)
            out.add(f"{file}::{fn}" if file else "")
        return sorted(out) if out and "" not in out else files  # run on import: any test may notice

    def passes(x: Piece, tests: list[str], limit: float) -> bool:
        tree = free.get()
        try:
            src = srcs[x.path]
            (tree / x.path).write_bytes(src[:x.a] + x.new + src[x.b:])
            try:
                return subprocess.run([sys.executable, *PYTEST, *tests], cwd=tree, env=env(tree), capture_output=True, timeout=limit).returncode == 0
            except subprocess.TimeoutExpired:
                return False
        finally:
            (tree / x.path).write_bytes(srcs[x.path])
            free.put(tree)

    def one(x: Piece) -> tuple[Piece, str]:
        tests = ids(x)
        if tests is None:
            return x, "unknown"
        return x, "flagged" if passes(x, tests, 300) and (tests is files or passes(x, files, 600)) else "caught"

    done, t = [], time.time()
    with cf.ThreadPoolExecutor(args.workers) as ex, open(args.out, "w") as f:
        while front:
            nxt = []
            for x, verdict in ex.map(one, front):
                done.append(verdict)
                src = srcs[x.path]
                f.write(json.dumps({"verdict": verdict, "path": x.path, "lines": x.lines, "what": x.what, "code": src[x.a:x.b].decode(),
                                    "new": x.new.decode()}) + "\n")
                f.flush()
                nxt += x.inside if verdict != "flagged" else []
            front = nxt
            print(f"{time.time() - t:.0f}s: " + ", ".join(f"{done.count(v)} {v}" for v in ("caught", "flagged", "unknown")) + f"; next {len(front)}", flush=True)
    shutil.rmtree(top)


if __name__ == "__main__":
    main()
