"""Check every caller link in whole Go and Python repositories against a type checker.

    python scripts/measure_refs.py [--set dev|fresh] [--only chi,flask] [--show missed|wrong] [-n 30]

find_references.py asks about a few changed methods per PR. This one treats every method in a repository as
changed, so it counts thousands of links, and splits them into calls and functions used as values (passed,
stored, returned, used as a decorator). Go: go/types, through scripts/go_refs. Python: Pyright.

"Found" is how many of the checker's links prmap has. "Agreed" is how many of prmap's own direct links the
checker has too; for Python a link Pyright cannot resolve counts against it, so read a sample (--show wrong).
Links through an interface are left out of both: the checker names the interface method, not what runs.

The rules were fixed while reading the "dev" repositories. The "fresh" ones were chosen beforehand and
measured once before their misses were read and fixed too; the misses of the "last" ones were never read.
The checkers' answers are kept in ~/.cache/prmap/_measure per commit; delete that folder to ask again.
Needs: go, and Pyright (npm i pyright, in ~/.cache/prmap/_measure/tools).
"""

from __future__ import annotations

import argparse
import ast
import collections
import concurrent.futures as cf
import contextlib
import io
import json
import os
import random
import subprocess
import sys
import threading
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from prmap.analyze import analyze  # noqa: E402
from prmap.cli import CACHE  # noqa: E402
from prmap.langs import extract  # noqa: E402

WORK = CACHE / "_measure"
SETS = {
    "dev": {"chi": ("go-chi/chi", 1269), "cobra": ("spf13/cobra", 2356), "gin": ("gin-gonic/gin", 4878),
            "flask": ("pallets/flask", 5928), "httpx": ("encode/httpx", 3673), "starlette": ("encode/starlette", 3736)},
    # Chosen on 2026-12-25 before any was run: two Go services, a Python library, a framework and a task queue.
    "fresh": {"memos": ("usememos/memos", "0146baf"), "caddy": ("caddyserver/caddy", "5d7ae8c"),
              "requests": ("psf/requests", "76dfda3"), "drf": ("encode/django-rest-framework", "48c6f99"),
              "celery": ("celery/celery", "e24fb61")},
    # Chosen the same day after those fixes; its misses were never read. docs/accuracy.md has the first run.
    "last": {"task": ("go-task/task", "4c18585"), "soft-serve": ("charmbracelet/soft-serve", "e87b6c0"),
             "mitmproxy": ("mitmproxy/mitmproxy", "484d8a5"), "uvicorn": ("encode/uvicorn", "2a9369d")},
}
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def tree(slug: str, at) -> Path:
    """The repository's files as a two-commit repo, nothing then everything, so every method is "added"."""
    name = slug.replace("/", "__")
    dest = WORK / "trees" / f"{name}-{at}"
    if (dest / ".git" / "refs" / "heads" / "full").exists():
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    if isinstance(at, int):
        from check_links import refs
        src, _, ref = refs(slug, at)
    else:
        src, ref = WORK / "fresh" / name, at
        if not src.exists():
            subprocess.run(["git", "clone", "-q", f"https://github.com/{slug}", str(src)], check=True)
    data = subprocess.run(["git", "-C", str(src), "archive", ref], capture_output=True, check=True).stdout
    subprocess.run(["git", "init", "-q", "-b", "empty"], cwd=dest, check=True)
    subprocess.run([*GIT, "commit", "-q", "--allow-empty", "-m", "empty"], cwd=dest, check=True)
    subprocess.run(["tar", "xf", "-"], input=data, cwd=dest, check=True)
    subprocess.run(["git", "checkout", "-q", "-b", "full"], cwd=dest, check=True)
    subprocess.run(["git", "add", "-A", "-f"], cwd=dest, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "full"], cwd=dest, check=True)
    return dest


def go_uses(root: Path) -> list[dict]:
    env = {k: v for k, v in os.environ.items() if k != "GOROOT"}
    exe = WORK / "tools" / "go_refs"
    exe.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["go", "build", "-o", str(exe), "."], cwd=ROOT / "scripts" / "go_refs", env=env, check=True)
    r = subprocess.run([str(exe), str(root)], env=env, capture_output=True, text=True, check=True)
    print(f"  {root.name}: {r.stderr.strip()}", file=sys.stderr)
    return [json.loads(line) for line in r.stdout.splitlines()]


def python_uses(root: Path) -> list[dict]:
    """Ask Pyright what each name that could be one of the repo's functions or classes refers to."""
    files = sorted(p for p in root.rglob("*.py") if ".git" not in p.parts)
    trees, names, spots = {}, set(), {}
    for p in files:
        with contextlib.suppress(SyntaxError, ValueError), warnings.catch_warnings():
            warnings.simplefilter("ignore")
            trees[p] = ast.parse(p.read_text())
    for p, t in trees.items():
        for n in ast.walk(t):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(n.name)
                line = n.lineno
                init = next((m for m in n.body if isinstance(m, ast.FunctionDef) and m.name == "__init__"), None) \
                    if isinstance(n, ast.ClassDef) else None
                prop = any("property" in ast.unparse(d) for d in n.decorator_list)
                spots[(p.relative_to(root).as_posix(), line)] = (
                    "class" if isinstance(n, ast.ClassDef) else "property" if prop else "setter" if any(ast.unparse(d).endswith(".setter") for d in n.decorator_list)
                    else "def",
                    init.lineno if init else None)
    for t in trees.values():  # from .types import is_prepared as _is_prepared
        names |= {a.asname for n in ast.walk(t) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names
                  if a.asname and a.name.split(".")[-1] in names}
    asks = []
    for p, t in trees.items():
        called = {id(n.func) for n in ast.walk(t) if isinstance(n, ast.Call)}
        src = p.read_text().split("\n")
        for n in ast.walk(t):
            store = isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)  # runs a property's setter
            if not isinstance(getattr(n, "ctx", None), ast.Load) and not store:
                continue
            if isinstance(n, ast.Name) and n.id in names:
                asks.append((p, n.lineno, len(src[n.lineno - 1].encode()[:n.col_offset].decode()), n.id, id(n) in called))
            elif isinstance(n, ast.Attribute) and n.attr in names:
                col = len(src[n.end_lineno - 1].encode()[:n.end_col_offset].decode()) - len(n.attr)
                asks.append((p, n.end_lineno, col, n.attr, "store" if store else id(n) in called))
    srv = subprocess.Popen([str(WORK / "tools/node_modules/.bin/pyright-langserver"), "--stdio"], cwd=root,
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    lock, replies, done = threading.Lock(), {}, threading.Event()

    def send(msg):
        body = json.dumps({"jsonrpc": "2.0", **msg}).encode()
        with lock:
            srv.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            srv.stdin.flush()

    def read():
        while True:
            size = 0
            while (line := srv.stdout.readline()) not in (b"\r\n", b""):
                if line.lower().startswith(b"content-length"):
                    size = int(line.split(b":")[1])
            if not size:
                done.set()
                return
            m = json.loads(srv.stdout.read(size))
            if "method" in m and "id" in m:
                analysis = {"diagnosticMode": "openFilesOnly", "typeCheckingMode": "off", "autoSearchPaths": True,
                            "extraPaths": ["src", "."]}
                conf = [analysis if "analysis" in (i.get("section") or "") else {"analysis": analysis}
                        for i in (m.get("params") or {}).get("items", [])]
                send({"id": m["id"], "result": conf if m["method"] == "workspace/configuration" else None})
            elif "id" in m:
                replies[m["id"]] = m.get("result")
                if len(replies) == len(asks) + 1:
                    done.set()

    threading.Thread(target=read, daemon=True).start()
    uri = root.as_uri()
    send({"id": -1, "method": "initialize", "params": {
        "processId": os.getpid(), "rootUri": uri, "workspaceFolders": [{"uri": uri, "name": root.name}],
        "capabilities": {"workspace": {"configuration": True, "workspaceFolders": True}}}})
    send({"method": "initialized", "params": {}})
    for p in trees:
        send({"method": "textDocument/didOpen", "params": {"textDocument": {
            "uri": p.as_uri(), "languageId": "python", "version": 1, "text": p.read_text()}}})
    for i, (p, line, col, _, _) in enumerate(asks):
        send({"id": i, "method": "textDocument/definition", "params": {
            "textDocument": {"uri": p.as_uri()}, "position": {"line": line - 1, "character": col}}})
    done.wait(900)
    srv.kill()
    if len(replies) < len(asks) + 1:
        raise RuntimeError(f"{root.name}: Pyright answered {len(replies) - 1} of {len(asks)}")
    out = [{"file": p.relative_to(root).as_posix(), "kind": "file"} for p in trees]
    from urllib.parse import unquote
    for i, (p, line, _, name, called) in enumerate(asks):
        for r in replies.get(i) or []:
            f = unquote(r["uri"]).removeprefix(uri + "/")
            at = (f, r["range"]["start"]["line"] + 1)
            what, init = spots.get(at, (None, None))
            if what == "class":  # Repo(...) runs Repo.__init__; the class named any other way runs nothing
                if called and init:
                    at = (f, init)
                else:
                    if not called:
                        out.append({"file": p.relative_to(root).as_posix(), "line": line, "target": f,
                                    "tline": init or at[1], "name": name, "kind": "class"})
                    continue
            if what and (what == "setter") == (called == "store"):
                called = called is True
                out.append({"file": p.relative_to(root).as_posix(), "line": line, "target": at[0], "tline": at[1],
                            "name": name, "kind": "call" if called else "property" if what in ("property", "setter") else "value"})
    return out


def measure(name: str, slug: str, at) -> dict:
    root = tree(slug, at).resolve()
    saved = WORK / "answers" / f"{root.name}.json"
    if not saved.exists():
        uses = go_uses(root) if next(root.rglob("*.go"), None) else python_uses(root)
        saved.parent.mkdir(exist_ok=True)
        saved.write_text(json.dumps(uses))
    uses = json.loads(saved.read_text())
    read = {u["file"] for u in uses if u["kind"] == "file"}
    noise = io.StringIO()
    with contextlib.redirect_stderr(noise):
        m = analyze(root, "empty", "full", {"title": "", "pr": None, "slug": slug}, max_callers=100_000)
    if "ran out of time" in noise.getvalue() or "stopped linking" in noise.getvalue():
        raise RuntimeError(f"{name}: prmap ran out of time")
    defs: dict = {}

    def around(path: str, line: int) -> str:
        if path not in defs:
            defs[path] = [d for d in extract(path, (root / path).read_bytes()) if d.kind != "module"]
        inner = [d for d in defs[path] if d.start <= line <= d.end]
        return min(inner, key=lambda d: d.end - d.start).qual if inner else "(top level)"

    boxes = {(b["path"], b["qual"]): b for b in m["boxes"] if b["path"] in read}
    truth, unscored = {}, set()
    # Python: Pyright names one of a function's @overload stubs, prmap the function itself.
    last = {(b["path"], b["qual"].split(" #")[0]): b["qual"] for b in m["boxes"]
            if not b["sig"].startswith("@") and b["lang"] == "python"}
    stub = {k: last[(k[0], k[1].split(" #")[0])] for k, b in boxes.items() if b["lang"] == "python"
            and any("overload" in str(r) for r in b["diff"][:2])}
    for u in uses:
        if u["kind"] == "file":
            continue
        # Python: Pyright gives the `def` line; a box starts at its decorators. `around` takes both to the method.
        to, frm = (u["target"], around(u["target"], u["tline"])), (u["file"], around(u["file"], u["line"]))
        to = (to[0], stub.get(to, to[1]))
        if u["kind"] == "class":
            unscored.add((to, frm))  # the class passed or named, not made: linking it is right, so is not linking it
        elif to in boxes and to != frm and to[1] != "(top level)":  # an interface method has no box
            old = truth.get((to, frm))
            if old is None or (u["kind"] == "call" and old[0] != "call"):
                truth[(to, frm)] = (u["kind"], u["line"])
    mine = {}
    for to, b in boxes.items():
        for c in b["callers"]:
            if c["path"] in read and b["kind"] != "alias":
                mine[(to, (c["path"], c["name"]))] = (c["confidence"], c["line"], c.get("via"), c.get("code", ""))
    out = {"name": name, "missed": [], "wrong": [], "n": collections.Counter()}
    for e, (kind, line) in truth.items():
        out["n"][kind] += 1
        if e in mine:
            out["n"][kind + "_found"] += 1
        else:
            code = (root / e[1][0]).read_text(errors="replace").split("\n")[line - 1].strip()[:110]
            out["missed"].append((kind, e[0][1], f"{e[1][0]}:{line}", code))
    for e, (conf, line, via, code) in mine.items():
        if via or (e in unscored and e not in truth):
            continue
        out["n"][conf] += 1
        if e in truth:
            out["n"][conf + "_agreed"] += 1
        else:
            out["wrong"].append((conf, e[0][1], f"{e[1][0]}:{line}", code[:110]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", default="dev", choices=sorted(SETS))
    ap.add_argument("--only", default="")
    ap.add_argument("--show", choices=["missed", "wrong"])
    ap.add_argument("-n", type=int, default=30)
    args = ap.parse_args()
    repos = {k: v for k, v in SETS[args.set].items() if not args.only or k in args.only.split(",")}

    def pct(n, a, b):
        return f"{n[a]:5}/{n[b]:<5} {100 * n[a] / n[b]:5.1f}%" if n[b] else f"{'-':>18}"
    print(f"{'':10} {'calls found':>18} {'values found':>18} {'properties found':>18} | {'solid agreed':>18} {'dashed agreed':>18}")
    with cf.ProcessPoolExecutor(4) as pool:
        for job in [pool.submit(measure, k, *v) for k, v in repos.items()]:
            r = job.result()
            n = r["n"]
            print(f"{r['name']:10} {pct(n, 'call_found', 'call')} {pct(n, 'value_found', 'value')} "
                  f"{pct(n, 'property_found', 'property')} | {pct(n, 'sure_agreed', 'sure')} {pct(n, 'likely_agreed', 'likely')}")
            if args.show:
                rows = r[args.show]
                for row in random.Random(1).sample(rows, min(args.n, len(rows))):
                    print("   ", " | ".join(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
