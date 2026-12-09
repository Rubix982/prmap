"""Compare prmap's callers with each language's own "find references", to count what prmap misses.

    python scripts/find_references.py [--set tuned|fresh] [--per-pr 4] [--lang go,rust,...]

For a few changed methods per PR (picked at random, tests excluded), it asks the language's own tool
for every reference, maps each one to the method it sits in, and compares that set of callers with
prmap's. Tools: gopls (Go), rust-analyzer (Rust), jdtls (Java), csharp-ls (C#), jedi (Python), and the
TypeScript compiler (TypeScript, JavaScript). Each needs to be installed; see the paths below.

A language tool is a reference, not the truth: rust-analyzer and jdtls need the project's dependencies,
a TypeScript monorepo's cross-package imports need its node_modules, and none of them see calls made
by name at run time. So read "missed" as "found by the tool but not by prmap", and check a few by hand.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import queue
import random
import re
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from check_links import SETS, refs  # noqa: E402
from prmap.analyze import analyze, is_test_path, pretty  # noqa: E402
from prmap.langs import extract  # noqa: E402

WORK = Path(os.environ.get("PRMAP_REFS_WORK", "/tmp/prmap-refs"))
TS_DIR = os.environ.get("PRMAP_TS_DIR", str(WORK / "tsls" / "node_modules" / "typescript"))
CSHARP_LS = os.environ.get("PRMAP_CSHARP_LS", str(WORK / "cstools" / "csharp-ls"))
SERVERS = {
    "go": lambda root: ["gopls"],
    "rust": lambda root: ["rust-analyzer"],
    "java": lambda root: ["jdtls", "-data", str(WORK / "jdtls-data" / root.name)],
    "csharp": lambda root: [CSHARP_LS],
}
LANG_ID = {"go": "go", "rust": "rust", "java": "java", "csharp": "csharp"}
FAMILY_OF = {"python": "python", "typescript": "ts", "tsx": "ts", "javascript": "ts", "go": "go", "rust": "rust",
             "java": "java", "csharp": "csharp"}


# ---------------------------------------------------------------- a minimal language-server client

class Lsp:
    def __init__(self, cmd: list[str], root: Path):
        env = tool_env()
        self.p = subprocess.Popen(cmd, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=env)
        self.root, self.next_id, self.replies, self.busy, self.ready = root, 1, {}, set(), False
        self.events: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        uri = root.as_uri()
        self.request("initialize", {
            "processId": os.getpid(), "rootUri": uri, "rootPath": str(root),
            "workspaceFolders": [{"uri": uri, "name": root.name}],
            "capabilities": {"textDocument": {"references": {}, "synchronization": {}},
                             "workspace": {"configuration": True, "workspaceFolders": True},
                             "window": {"workDoneProgress": True}},
            "initializationOptions": {}}, timeout=600)
        self.notify("initialized", {})

    def _send(self, msg: dict):
        body = json.dumps(msg).encode()
        self.p.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self.p.stdin.flush()

    def _read(self):
        out = self.p.stdout
        while True:
            headers = {}
            while True:
                line = out.readline()
                if not line:
                    return
                if line in (b"\r\n", b"\n"):
                    break
                k, _, v = line.decode().partition(":")
                headers[k.strip().lower()] = v.strip()
            msg = json.loads(out.read(int(headers["content-length"])))
            if "method" in msg and "id" in msg:  # a request from the server: answer it plainly
                result = [{} for _ in msg.get("params", {}).get("items", [])] if msg["method"] == "workspace/configuration" else None
                self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            elif "method" in msg:
                params = msg.get("params") or {}
                if msg["method"] == "$/progress":
                    kind = (params.get("value") or {}).get("kind")
                    (self.busy.add if kind == "begin" else self.busy.discard if kind == "end" else (lambda t: None))(params.get("token"))
                if msg["method"] == "language/status" and params.get("type") == "ServiceReady":
                    self.ready = True  # jdtls
                self.events.put(time.time())
            else:
                self.replies[msg.get("id")] = msg

    def request(self, method: str, params: dict, timeout: float = 120):
        rid = self.next_id
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        end = time.time() + timeout
        while time.time() < end:
            if rid in self.replies:
                return self.replies.pop(rid).get("result")
            time.sleep(0.05)
        raise TimeoutError(method)

    def notify(self, method: str, params: dict):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def settle(self, quiet: float = 4, limit: float = 900):
        """Wait until the server has stopped reporting progress for `quiet` seconds."""
        start = last = time.time()
        while time.time() - start < limit:
            try:
                last = max(last, self.events.get(timeout=0.5))
            except queue.Empty:
                pass
            if not self.busy and time.time() - last > quiet:
                return
        print("    (server still busy; going on)", file=sys.stderr)

    def references(self, path: Path, line: int, col: int, lang: str) -> list[tuple[str, int]]:
        uri = path.as_uri()
        self.notify("textDocument/didOpen", {"textDocument": {"uri": uri, "languageId": LANG_ID[lang], "version": 1,
                                                               "text": path.read_text(errors="replace")}})
        found = []
        for attempt in range(6):  # some servers answer [] until they have indexed the file
            res = self.request("textDocument/references", {"textDocument": {"uri": uri},
                                                            "position": {"line": line - 1, "character": col},
                                                            "context": {"includeDeclaration": False}}, timeout=300)
            found = res or []
            if found:
                break
            time.sleep(3)
        return [(Path(_from_uri(r["uri"])).resolve().relative_to(self.root.resolve()).as_posix(), r["range"]["start"]["line"] + 1)
                for r in found if _from_uri(r["uri"]).startswith(str(self.root.resolve())) or _from_uri(r["uri"]).startswith(str(self.root))]

    def close(self):
        with contextlib.suppress(Exception):
            self.request("shutdown", {}, timeout=10)
            self.notify("exit", {})
        self.p.kill()


def tool_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k != "GOROOT"}  # a stale GOROOT breaks gopls; go finds its own
    env.setdefault("DOTNET_ROOT", "/opt/homebrew/opt/dotnet/libexec")  # Homebrew's .NET
    return env


def prepare(root: Path, family: str):
    """What a language's tool needs before it can answer: C# needs its packages restored."""
    if family != "csharp" or (root / ".prmap-prepared").exists():
        return
    gj = root / "global.json"
    if gj.exists():  # this copy only: let the installed SDK build a repo that pins an older one
        data = json.loads(gj.read_text())
        data.setdefault("sdk", {})["rollForward"] = "latestMajor"
        data["sdk"]["allowPrerelease"] = True
        gj.write_text(json.dumps(data))
    sln = sorted(list(root.glob("*.sln")) + list(root.glob("*.slnx")))
    target = [str(sln[0])] if sln else []
    print(f"    dotnet restore {target[0] if target else '(folder)'} …", file=sys.stderr)
    r = subprocess.run(["dotnet", "restore", *target], cwd=root, capture_output=True, text=True, timeout=1800, env=tool_env())
    if r.returncode != 0:
        print("    restore failed:", (r.stdout + r.stderr).strip().splitlines()[-3:], file=sys.stderr)
    (root / ".prmap-prepared").write_text("")


def _from_uri(uri: str) -> str:
    from urllib.parse import unquote, urlparse
    return unquote(urlparse(uri).path)


# ---------------------------------------------------------------- per language

def jedi_refs(root: Path, path: Path, line: int, col: int) -> list[tuple[str, int]]:
    import jedi
    script = jedi.Script(path.read_text(errors="replace"), path=str(path), project=jedi.Project(str(root)))
    out = []
    for n in script.get_references(line, col, include_builtins=False, scope="project"):
        if n.module_path and not n.is_definition():
            with contextlib.suppress(ValueError):
                out.append((Path(n.module_path).resolve().relative_to(root.resolve()).as_posix(), n.line))
    return out


def ts_refs(root: Path, path: Path, line: int, col: int) -> list[tuple[str, int]]:
    r = subprocess.run(["node", str(ROOT / "scripts" / "ts_refs.js"), TS_DIR, str(root), str(path), str(line - 1), str(col)],
                       capture_output=True, text=True, timeout=600)
    rows = json.loads(r.stdout or "[]")
    return [(Path(x["file"]).resolve().relative_to(root.resolve()).as_posix(), x["line"]) for x in rows]


# ---------------------------------------------------------------- the comparison

def tree(repo: Path, head: str, name: str) -> Path:
    """The head commit's files, unpacked once into the work folder."""
    dest = WORK / "trees" / name
    if not dest.exists():
        dest.mkdir(parents=True)
        data = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", head], capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            t.extractall(dest, filter="data")
    return dest


def enclosing(root: Path, rel: str, line: int, cache: dict) -> str:
    if rel not in cache:
        p = root / rel
        cache[rel] = extract(rel, p.read_bytes()) if p.exists() else []
    inner = [d for d in cache[rel] if d.kind != "module" and d.start <= line <= d.end]
    return pretty(min(inner, key=lambda d: d.end - d.start).qual) if inner else "(top level)"


def name_column(text: str, name: str) -> tuple[int, int] | None:
    """(line offset, column) of the method's name in its first lines."""
    for i, l in enumerate(text.split("\n")[:8]):
        m = re.search(rf"\b{re.escape(name)}\b\s*[<(\[]", l) or re.search(rf"\b{re.escape(name)}\b", l)
        if m and not l.lstrip().startswith(("@", "#[", "//", "#", "*")):
            return i, m.start()
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", default="tuned", choices=sorted(SETS))
    ap.add_argument("--per-pr", type=int, default=4)
    ap.add_argument("--lang", default="", help="only these families, e.g. go,python")
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    only = set(filter(None, args.lang.split(",")))
    rnd = random.Random(args.seed)
    totals = {}
    for slug, number in SETS[args.set]:
        repo, base, head = refs(slug, number)
        with contextlib.redirect_stderr(io.StringIO()):
            m = analyze(repo, base, head, {"title": "", "pr": number, "slug": slug}, max_callers=10_000)
        boxes = [b for b in m["boxes"] if b["status"] in ("added", "modified") and not is_test_path(b["path"])
                 and FAMILY_OF.get(b["lang"]) and (not only or FAMILY_OF[b["lang"]] in only)]
        rnd.shuffle(boxes)
        boxes = boxes[:args.per_pr]
        if not boxes:
            continue
        root = tree(repo, head, f"{slug.replace('/', '__')}-{number}")
        family = FAMILY_OF[boxes[0]["lang"]]
        server = None
        prepare(root, family)
        if family in SERVERS:
            print(f"  starting {family} server for {slug} …", file=sys.stderr)
            server = Lsp(SERVERS[family](root), root)
            server.settle()
        cache: dict = {}
        for b in boxes:
            fam = FAMILY_OF[b["lang"]]
            src = (root / b["path"]).read_text(errors="replace").split("\n")
            text = "\n".join(src[b["line"] - 1: b["line"] + 8])
            name = b["qual"].split(" #")[0].split(".")[-1].split(" › ")[-1]
            if fam == "python" and name == "__init__":
                continue  # jedi does not count Repo(...) as a reference to __init__
            at = name_column(text, name)
            if at is None:
                continue
            line, col = b["line"] + at[0], at[1]
            try:
                if fam == "python":
                    found = jedi_refs(root, root / b["path"], line, col)
                elif fam == "ts":
                    found = ts_refs(root, root / b["path"], line, col)
                elif server is not None and fam in LANG_ID:
                    found = server.references(root / b["path"], line, col, fam)
                else:
                    continue
            except Exception as e:  # one tool failing should not stop the others
                print(f"    {b['qual']}: tool failed ({type(e).__name__}: {e})", file=sys.stderr)
                continue
            tool = {(p, enclosing(root, p, l, cache)) for p, l in found} - {(b["path"], pretty(b["qual"]))}
            direct = {(c["path"], c["name"]) for c in b["callers"] if not c.get("via")}
            dashed = {(c["path"], c["name"]) for c in b["callers"] if c.get("via")}  # through an interface or base
            mine = direct | (dashed & tool)
            missed, extra = sorted(tool - mine), sorted(direct - tool)
            t = totals.setdefault(fam, {"methods": 0, "tool": 0, "found": 0, "missed": [], "extra": []})
            t["methods"] += 1
            t["tool"] += len(tool)
            t["found"] += len(tool & mine)
            t["missed"] += [(slug, b["qual"], *x) for x in missed]
            t["extra"] += [(slug, b["qual"], *x) for x in extra]
            print(f"{slug}#{number} {b['qual']}: tool {len(tool)}, prmap {len(mine)}, both {len(tool & mine)}"
                  + (f"; missed {missed}" if missed else "") + (f"; only prmap {extra}" if extra else ""))
        if server is not None:
            server.close()
    print("\nper language: methods checked, callers the tool found, of those prmap found too, missed, prmap-only")
    for fam, t in sorted(totals.items()):
        print(f"  {fam:7} {t['methods']:3} methods  {t['tool']:4} callers by the tool  {t['found']:4} also by prmap  "
              f"{len(t['missed']):3} missed  {len(t['extra']):3} only prmap")
    out = WORK / f"refs-{args.set}.json"
    out.write_text(json.dumps(totals, indent=1))
    print(f"details: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
