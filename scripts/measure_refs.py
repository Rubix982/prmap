"""Check every caller link in whole repositories against a type checker.

    python scripts/measure_refs.py [--set dev|fresh|last|last2|last3|last4] [--only chi,flask] [--show missed|wrong] [-n 30]

find_references.py asks about a few changed methods per PR. This one treats every method in a repository as
changed, so it counts thousands of links, and splits them into calls and functions used as values (passed,
stored, returned, used as a decorator). Go: go/types, through scripts/go_refs. Python: Pyright. TypeScript: its
compiler (ts_uses.js). C#: Roslyn (scripts/cs_refs). Java: javac (scripts/java_refs), with the libraries fetched from
Maven Central and nothing built. Rust: rust-analyzer, which runs the repository's build
scripts, so only point it at repositories you trust.

"Found" is how many of the checker's links prmap has. "Agreed" is how many of prmap's own direct links the
checker has too; names the checker cannot resolve, such as a method of an untyped parameter, are left out.
Links through an interface are left out of both: the checker names the interface method, not what runs.

The rules were fixed while reading the "dev" repositories. The "fresh" ones were chosen beforehand and
measured once before their misses were read and fixed too; the misses of the "last", "last2",
"last3" and "last4" ones were never read, except h3's wrong links (see docs/accuracy.md).
The checkers' answers are kept in ~/.cache/prmap/_measure per commit; delete that folder to ask again.
Needs, for the languages measured: go; dotnet; java (a JDK); rust-analyzer; and `npm i pyright typescript@5` in
~/.cache/prmap/_measure/tools.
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
import re
import subprocess
import sys
import threading
import warnings
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from prmap.analyze import analyze, pretty  # noqa: E402
from prmap.cli import CACHE  # noqa: E402
from prmap.langs import extract  # noqa: E402

WORK = CACHE / "_measure"
SETS = {
    "dev": {"chi": ("go-chi/chi", 1269), "cobra": ("spf13/cobra", 2356), "gin": ("gin-gonic/gin", 4878),
            "hono": ("honojs/hono", 5693), "trpc": ("trpc/trpc", 8274), "polly": ("App-vNext/Polly", 3313),
            "mediatr": ("jbogard/MediatR", 1192), "serilog": ("serilog/serilog", 2343),
            "ripgrep": ("BurntSushi/ripgrep", 3630), "axum": ("tokio-rs/axum", 3981), "clap": ("clap-rs/clap", 6569),
            "flask": ("pallets/flask", 5928), "httpx": ("encode/httpx", 3673), "starlette": ("encode/starlette", 3736),
            # Added on 2026-12-25 to read what C# calls are missed in larger, older code.
            "hangfire": ("HangfireIO/Hangfire", "01f457f5"), "nlog": ("NLog/NLog", "4314494f7"),
            "gson": ("google/gson", 3185), "lang": ("apache/commons-lang", 1927), "io": ("apache/commons-io", 952),
            "jackson": ("FasterXML/jackson-databind", 6555), "petclinic": ("spring-projects/spring-petclinic", "3be767b4")},
    # Chosen on 2026-12-25 before any was run: two Go services, a Python library, a framework and a task queue.
    "fresh": {"memos": ("usememos/memos", "0146baf"), "caddy": ("caddyserver/caddy", "5d7ae8c"),
              "requests": ("psf/requests", "76dfda3"), "drf": ("encode/django-rest-framework", "48c6f99"),
              "celery": ("celery/celery", "e24fb61")},
    # Chosen the same day after those fixes; its misses were never read. docs/accuracy.md has the first run.
    "last": {"task": ("go-task/task", "4c18585"), "soft-serve": ("charmbracelet/soft-serve", "e87b6c0"),
             "mitmproxy": ("mitmproxy/mitmproxy", "484d8a5"), "uvicorn": ("encode/uvicorn", "2a9369d")},
    # The same for TypeScript, C# and Rust: chosen after their rules were done, before any was run.
    "last2": {"excalidraw": ("excalidraw/excalidraw", "c2afe49"), "nest": ("nestjs/nest", "ae947f4"),
              "fluentvalidation": ("FluentValidation/FluentValidation", "5903fa6"), "quartznet": ("quartznet/quartznet", "f1f828a"),
              "bat": ("sharkdp/bat", "fe0ba83"), "just": ("casey/just", "d3ddfb5")},
    # Chosen before the rules for handlers, C# calls and dashed links were done; its misses were never read.
    "last3": {"h3": ("unjs/h3", "238aa8a"), "autofac": ("autofac/Autofac", "4cb8569a")},
    "last4": {"jsoup": ("jhy/jsoup", "d90d57521"), "mybatis": ("mybatis/mybatis-3", "b5f984469"),
              "failsafe": ("failsafe-lib/failsafe", "ed3f92739")},
}
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def tree(slug: str, at) -> Path:
    """The repository's files as a two-commit repo, nothing then everything, so every method is "added"."""
    name = slug.replace("/", "__")
    dest = WORK / "trees" / f"{name}-{at}"
    if (dest / ".git").exists() and subprocess.run(["git", "rev-parse", "-q", "--verify", "refs/heads/full"], cwd=dest,
                                                   capture_output=True).returncode == 0:  # git may have packed the ref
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
    for i, (p, line, _, name, called) in enumerate(asks):
        if not replies.get(i):
            out.append({"file": p.relative_to(root).as_posix(), "line": line, "name": name, "kind": "unknown"})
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


def ts_uses(root: Path) -> list[dict]:
    r = subprocess.run(["node", "--max-old-space-size=8000", str(ROOT / "scripts" / "ts_uses.js"),
                        str(WORK / "tools/node_modules/typescript"), str(root)], capture_output=True, text=True, check=True)
    return [json.loads(line) for line in r.stdout.splitlines() if line]


def nuget(root: Path) -> tuple[Path, list[str]]:
    """The packages the repository's projects name, fetched by a project of our own (theirs are never built), and
    the namespaces they import everywhere."""
    versions, usings = {}, set()
    for p in [q for e in ("*.csproj", "*.props", "*.targets") for q in root.rglob(e)]:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        for tag in re.findall(r"<Package(?:Reference|Version)\b[^>]*>", text):
            name, version = (re.search(rf'\b{a}="([^"]+)"', tag) for a in ("(?:Include|Update)", "Version"))
            if name and "$" not in name[1]:
                versions[name[1]] = version[1] if version and "$" not in version[1] else versions.get(name[1], "*")
        usings |= {u for u in re.findall(r'<Using Include="([\w.]+)"\s*/>', text)}
    work = WORK / "tools" / "nuget" / root.name
    work.mkdir(parents=True, exist_ok=True)
    skip = re.compile(r"analyzer|sourcelink|minver|stylecop|coverlet|^dotnet-|Test\.Sdk|\.tools?$", re.I)
    ask = {k: v for k, v in versions.items() if not skip.search(k)}
    for _ in range(6):  # drop what cannot be fetched and try again
        (work / "all.csproj").write_text(
            '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net11.0</TargetFramework>'
            "<NoWarn>NU1605;NU1701;NU1608;NU1903;NU1902;NU1904;NU1901</NoWarn><NuGetAudit>false</NuGetAudit></PropertyGroup><ItemGroup>"
            + "".join(f'<PackageReference Include="{k}" Version="{v}" />' for k, v in ask.items()) + "</ItemGroup></Project>")
        r = subprocess.run(["dotnet", "restore", str(work / "all.csproj")], capture_output=True, text=True, cwd=work)
        bad = {k for k in ask for line in r.stdout.splitlines() if "error" in line and re.search(rf"\b{re.escape(k)}\b", line)}
        if r.returncode == 0 or not bad:
            break
        for k in bad:
            if ask[k] == "*":
                del ask[k]
            else:
                ask[k] = "*"
    print(f"  {root.name}: {len(ask)} of {len(versions)} packages, restore {'ok' if r.returncode == 0 else r.stdout[-600:]}", file=sys.stderr)
    libs = []
    if r.returncode == 0:
        a = json.loads((work / "obj" / "project.assets.json").read_text())
        folder = Path(next(iter(a["packageFolders"])))
        for key, pkg in next(iter(a["targets"].values())).items():
            libs += [folder / a["libraries"][key]["path"] / f for f in pkg.get("compile", {}) if f.endswith(".dll")]
    (work / "libs.txt").write_text("\n".join(map(str, libs)))
    return work / "libs.txt", sorted(usings)


def cs_uses(root: Path) -> list[dict]:
    exe = WORK / "tools" / "cs_refs" / "cs_refs.dll"
    if not exe.exists():
        subprocess.run(["dotnet", "build", "-c", "Release", "-o", str(exe.parent)], cwd=ROOT / "scripts" / "cs_refs", check=True)
    libs, usings = nuget(root)
    r = subprocess.run(["dotnet", str(exe), str(root), str(libs), *usings], capture_output=True, text=True, check=True)
    print(f"  {root.name}: {r.stderr.strip()}", file=sys.stderr)
    return [json.loads(line) for line in r.stdout.splitlines()]


def rust_uses(root: Path) -> list[dict]:
    """rust-analyzer's own index (LSIF): every name, and where what it names is defined."""
    from prmap.langs import parse
    r = subprocess.run(["rust-analyzer", "lsif", str(root)], capture_output=True, text=True, check=True)
    docs, spans, defs_of, points, items, inside = {}, {}, {}, {}, {}, {}
    for line in r.stdout.splitlines():
        x = json.loads(line)
        if x["label"] == "document":
            docs[x["id"]] = unquote(x["uri"]).removeprefix("file://")
        elif x["label"] == "range":
            spans[x["id"]] = x["start"], x["end"]
        elif x["label"] == "contains":
            inside.update({i: x["outV"] for i in x["inVs"] if x["outV"] in docs})
        elif x["label"] == "next":
            points[x["outV"]] = x["inV"]
        elif x["label"] == "textDocument/definition":
            defs_of[x["outV"]] = x["inV"]
        elif x["label"] == "item":
            items.setdefault(x["outV"], []).extend((i, x.get("document") or x.get("shard")) for i in x["inVs"])
    pre, files, out, answered = str(root) + "/", {}, [], set()
    for i, (start, end) in spans.items():
        path = docs.get(inside.get(i), "")
        if not path.startswith(pre) or "/target/" in path:
            continue
        rel = path.removeprefix(pre)
        if rel not in files:
            src = Path(path).read_bytes()
            files[rel] = src, src.split(b"\n"), parse("rust", src)
            out.append({"file": rel, "kind": "file"})
        src, lines, t = files[rel]
        text = lines[start["line"]].decode("utf-8", "replace").encode("utf-16-le")
        name = text[start["character"] * 2:end["character"] * 2].decode("utf-16-le")
        col = len(text[:start["character"] * 2].decode("utf-16-le").encode())
        node = t.root_node.named_descendant_for_point_range((start["line"], col), (start["line"], col + len(name.encode())))
        if items.get(defs_of.get(points.get(i))):
            answered.add((rel, start["line"], col))
        kind, whole = "value", node
        while whole is not None and whole.parent is not None and (
                whole.parent.type in ("scoped_identifier", "field_expression", "generic_function") and
                whole in (whole.parent.child_by_field_name("name"), whole.parent.child_by_field_name("field"),
                          whole.parent.child_by_field_name("function"))):
            whole = whole.parent
        up = whole.parent if whole is not None else None
        if up is not None and up.type == "call_expression" and up.child_by_field_name("function") == whole:
            kind = "call"
        elif up is not None and up.type == "token_tree":  # inside a macro
            rest = lines[start["line"]][col + len(name.encode()):].lstrip()
            kind = "call" if rest.startswith((b"(", b"::<")) else "value"
        while up is not None and up.type not in ("use_declaration", "attribute_item"):
            up = up.parent
        if up is not None:
            continue
        for d, doc in items.get(defs_of.get(points.get(i)), []):
            at = docs.get(doc) or docs.get(inside.get(d), "")
            if d != i and at.startswith(pre):
                out.append({"file": rel, "line": start["line"] + 1, "target": at.removeprefix(pre),
                            "tline": spans[d][0]["line"] + 1, "name": name, "kind": kind})
    funcs = {m.decode() for src, _, _ in files.values() for m in re.findall(rb"\bfn\s+(\w+)", src)}
    for rel, (_, _, t) in files.items():  # code for another platform or feature has no answers
        todo = [t.root_node]
        while todo:
            n = todo.pop()
            todo += n.children
            if n.type in ("identifier", "field_identifier") and (rel, *n.start_point) not in answered \
                    and n.text.decode() in funcs:
                out.append({"file": rel, "line": n.start_point[0] + 1, "name": n.text.decode(), "kind": "unknown"})
    return out


def maven(root: Path) -> Path:
    """The jars the repository's pom.xml files name, and what those need, fetched from Maven Central. Nothing of the
    repository is built. A version that was never released (a snapshot) becomes the newest release of its line."""
    import urllib.error
    import urllib.request
    import xml.etree.ElementTree as ET
    base, store, poms = "https://repo1.maven.org/maven2/", WORK / "tools" / "maven", {}

    def fetch(rel: str) -> bytes | None:
        at = store / rel
        if not at.exists():
            at.parent.mkdir(parents=True, exist_ok=True)
            try:
                at.write_bytes(urllib.request.urlopen(base + rel, timeout=60).read())
            except urllib.error.HTTPError:
                at.write_bytes(b"")
        return at.read_bytes() or None

    def released(g: str, a: str, v: str) -> str:
        v = v.split(",")[0].strip("[( ") if v[:1] in ("[", "(") else v  # a range: its lowest version
        if v and not v.endswith("-SNAPSHOT"):
            return v
        data = fetch(f"{g.replace('.', '/')}/{a}/maven-metadata.xml")
        every = re.findall(r"<version>([^<]+)</version>", data.decode()) if data else []
        final = [x for x in every if re.fullmatch(r"[\d.]+(\.Final|\.RELEASE)?", x)] or every
        near = [x for x in final if v and x.split(".")[:1] == v.split(".")[:1]] or final
        return max(near, key=lambda x: [int(n) for n in re.findall(r"\d+", x)], default=v)

    def read(data: bytes, folder: Path | None = None) -> dict:
        """Properties, managed versions and dependencies of a pom, its parents' first."""
        x = ET.fromstring(re.sub(rb'\sxmlns="[^"]*"', b"", data, count=1))
        text = lambda n, k: (n.findtext(k) or "").strip()  # noqa: E731
        up, out = x.find("parent"), {"props": {}, "managed": {}, "deps": []}
        if up is not None:
            near = (folder / (text(up, "relativePath") or "../pom.xml")) if folder else None
            near = near / "pom.xml" if near and near.is_dir() else near
            if near and near.exists() and f"<artifactId>{text(up, 'artifactId')}</artifactId>" in near.read_text():
                got = read(near.read_bytes(), near.parent)
            else:
                got = pom(text(up, "groupId"), text(up, "artifactId"), text(up, "version"))
            out = {"props": dict(got["props"]), "managed": dict(got["managed"]), "deps": list(got["deps"])}
        for p in x.findall("properties/*"):
            out["props"][p.tag] = (p.text or "").strip()
        for k in ("groupId", "version"):
            out["props"][f"project.{k}"] = text(x, k) or (text(up, k) if up is not None else "")

        def full(s: str) -> str:
            for _ in range(5):
                s = re.sub(r"\$\{([^}]+)\}", lambda m: out["props"].get(m[1], m[0]), s)
            return s
        for where, into in (("dependencyManagement/dependencies/dependency", "managed"), ("dependencies/dependency", "deps")):
            for d in x.findall(where):
                g, a, v, scope = (full(text(d, k)) for k in ("groupId", "artifactId", "version", "scope"))
                if into == "managed" and scope == "import":
                    for k, w in pom(g, a, v)["managed"].items():
                        out["managed"].setdefault(k, w)
                elif into == "managed":
                    out["managed"][(g, a)] = v
                else:
                    out["deps"].append((g, a, v, scope, text(d, "optional") == "true", text(d, "classifier")))
        return out

    def pom(g: str, a: str, v: str) -> dict:
        v = released(g, a, v)
        if (g, a, v) not in poms:
            data = fetch(f"{g.replace('.', '/')}/{a}/{v}/{a}-{v}.pom")
            poms[(g, a, v)] = read(data) if data else {"props": {}, "managed": {}, "deps": []}
        return poms[(g, a, v)]

    own, todo, jars, managed = set(), [], {}, {}
    for p in sorted(root.rglob("pom.xml"), key=lambda p: len(p.parts)):
        if "src" in p.relative_to(root).parts:
            continue
        x = read(p.read_bytes(), p.parent)
        own.add(re.sub(r"(?s)<parent>.*?</parent>", "", p.read_text()).split("<artifactId>")[1].split("<")[0])
        for k, v in x["managed"].items():
            managed.setdefault(k, v)
        todo += [(g, a, v or x["managed"].get((g, a), "")) for g, a, v, *_ in x["deps"]]
    while todo:
        g, a, v = todo.pop(0)
        if (g, a) in jars or a in own or "$" in g + a:
            continue
        v = released(g, a, "" if "$" in v else v)
        rel = f"{g.replace('.', '/')}/{a}/{v}/{a}-{v}"
        jars[(g, a)] = store / f"{rel}.jar" if fetch(f"{rel}.jar") else None
        x = pom(g, a, v)
        todo += [(h, b, managed.get((h, b)) or w or x["managed"].get((h, b), "")) for h, b, w, scope, opt, _ in x["deps"]
                 if scope in ("", "compile", "runtime") and not opt]
    print(f"  {root.name}: {sum(1 for j in jars.values() if j)} of {len(jars)} jars", file=sys.stderr)
    libs = store / f"{root.name}.txt"
    libs.write_text("\n".join(str(j) for j in jars.values() if j))
    return libs


def java_uses(root: Path) -> list[dict]:
    r = subprocess.run(["java", "-Xmx4g", "--add-exports", "jdk.compiler/com.sun.tools.javac.tree=ALL-UNNAMED",
                        str(ROOT / "scripts" / "java_refs" / "JavaRefs.java"), str(root), str(maven(root))],
                       capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-2000:])
    print(f"  {root.name}: {r.stderr.strip()}", file=sys.stderr)
    return [json.loads(line) for line in r.stdout.splitlines()]


TOOLS = {".java": java_uses, ".go": go_uses, ".py": python_uses, ".ts": ts_uses, ".tsx": ts_uses, ".cs": cs_uses, ".rs": rust_uses}


def measure(name: str, slug: str, at) -> dict:
    root = tree(slug, at).resolve()
    saved = WORK / "answers" / f"{root.name}.json"
    if not saved.exists():
        kinds = collections.Counter(p.suffix for p in root.rglob("*") if p.suffix in TOOLS and ".git" not in p.parts)
        uses = TOOLS[kinds.most_common(1)[0][0]](root)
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
    lang = next((b["lang"] for b in m["boxes"] if b["path"] in read), "")

    def around(path: str, line: int, name: str | None = None) -> str:
        if path not in defs:
            defs[path] = [d for d in extract(path, (root / path).read_bytes()) if d.kind != "module"]
        inner = [d for d in defs[path] if d.start <= line <= d.end]
        if name is not None and lang not in ("go", "python"):  # a function inside a function has no box
            inner = [d for d in inner if d.name == name]
        return pretty(min(inner, key=lambda d: d.end - d.start).qual) if inner else "(top level)"

    boxes = {(b["path"], b["qual"]): b for b in m["boxes"] if b["path"] in read}
    truth, unscored = {}, set()
    # Python: Pyright names one of a function's @overload stubs, prmap the function itself.
    last = {(b["path"], b["qual"].split(" #")[0]): b["qual"] for b in m["boxes"]
            if not b["sig"].startswith("@") and b["lang"] == "python"}
    stub = {k: last[(k[0], k[1].split(" #")[0])] for k, b in boxes.items() if b["lang"] == "python"
            and any("overload" in str(r) for r in b["diff"][:2])}
    unknown, said, around_it = set(), collections.defaultdict(set), {}
    for u in uses:
        if u["kind"] == "file":
            continue
        if u["kind"] == "unknown":
            unknown.add((u["file"], around(u["file"], u["line"]), u["name"]))
            continue
        # Python: Pyright gives the `def` line; a box starts at its decorators. `around` takes both to the method.
        to, frm = (u["target"], around(u["target"], u["tline"], u["name"])), (u["file"], around(u["file"], u["line"]))
        to = (to[0], stub.get(to, to[1]))
        said[(*frm, to[1].split(" #")[0].rsplit(".", 1)[-1])].add(f"{to[0]}:{to[1]}")
        if u["kind"] == "class":
            unscored.add((to, frm))  # the class passed or named, not made: linking it is right, so is not linking it
        elif to in boxes and boxes[to]["kind"] != "alias" and to != frm and to[1] != "(top level)":  # an interface method has no box
            if lang not in ("go", "python"):  # pre(() => …): the call is on the first line of its own callback
                outer = [d for d in defs[u["file"]] if d.start < u["line"] <= d.end]
                around_it[(to, frm)] = (to, (u["file"], pretty(min(outer, key=lambda d: d.end - d.start).qual) if outer else "(top level)"))
            old = truth.get((to, frm))
            if old is None or (u["kind"] == "call" and old[0] != "call"):
                truth[(to, frm)] = (u["kind"], u["line"])
    mine = {}
    for to, b in boxes.items():
        for c in b["callers"]:
            if c["path"] in read and b["kind"] != "alias":
                mine[(to, (c["path"], c["name"]))] = (c["confidence"], c["line"], c.get("via"), c.get("code", ""))
    for e, wide in around_it.items():
        if e not in mine and wide in mine and e in truth:  # several callbacks on one method: one link each way
            truth.setdefault(wide, truth[e])
            del truth[e]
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
        name = e[0][1].split(" #")[0].rsplit(".", 1)[-1]
        if e not in truth and (*e[1], name.split("<")[0]) in unknown:
            out["n"]["unknown"] += 1  # the checker could not resolve that name there
            continue
        out["n"][conf] += 1
        if e in truth:
            out["n"][conf + "_agreed"] += 1
        else:
            out["wrong"].append((conf, e[0][1], f"{e[1][0]}:{line}", code[:110],
                                 f"{e[0][0]} / checker: " + (", ".join(sorted(said[(*e[1], name)])[:2]) or "nothing")))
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
