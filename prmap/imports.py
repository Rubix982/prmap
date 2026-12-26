"""What each file imports, and which files of the repo those imports point at.

A call to an imported name is then certain: `from shop.db.queries import legacy_lookup` or
`import { formatPrice } from './format'` says exactly which definition is meant, even when other
functions share the name. A name imported from outside the repo is not linked to the repo at all.
"""

from __future__ import annotations

import bisect
import json
import posixpath
import re
import sys
from dataclasses import dataclass, field

MODULE = " module"  # a key for JavaScript files that import or export: a name they do not declare is not another file's
EXTERNAL = None  # the import points outside the repo


@dataclass
class Imported:
    files: list[str] | None  # repo files it points at; None when it is outside the repo
    symbol: str | None  # the name inside those files; None when the import names a module


@dataclass
class RepoLayout:
    paths: set[str]
    go_module: str | None = None
    crate_roots: list[str] = field(default_factory=list)  # deepest first
    local_packages: set[str] = field(default_factory=set)  # package.json names, workspace crates, go modules
    crates: dict[str, str] = field(default_factory=dict)  # Rust crate name, as code writes it -> its folder
    js_packages: dict[str, tuple] = field(default_factory=dict)  # package.json name -> (folder, the parsed file)
    tsconfigs: dict[str, dict] = field(default_factory=dict)  # path -> the parsed file
    _by_suffix: dict[str, list[str]] = field(default_factory=dict)
    _aliases: dict[str, dict] = field(default_factory=dict)

    def add_manifest(self, path: str, text: str):
        """What package.json, Cargo.toml and tsconfig.json say about names that lead to files of this repo."""
        base, folder = posixpath.basename(path), posixpath.dirname(path)
        if base.endswith(".json"):
            data = _loose_json(text)
            if base != "package.json":
                self.tsconfigs[path] = data
            elif isinstance(data.get("name"), str):
                self.js_packages[data["name"]] = (folder, data)
        elif base == "Cargo.toml":
            m = re.search(r"^\[package\][^\[]*?^name\s*=\s*[\"']([^\"']+)", text, re.M | re.S)
            lib = re.search(r"^\[lib\][^\[]*?^name\s*=\s*[\"']([^\"']+)", text, re.M | re.S)
            for x in (m, lib):
                if x:
                    self.crates[x.group(1).replace("-", "_")] = folder

    def aliases(self, folder: str) -> dict[str, list[str]]:
        """TypeScript's `paths` for files in `folder`: "@/*" -> ["web/src/*"], from the nearest tsconfig.json."""
        if folder not in self._aliases:
            own = None
            for name in ("tsconfig.json", "jsconfig.json", "tsconfig.base.json"):
                own = own or self._paths_of(posixpath.join(folder, name))
            self._aliases[folder] = own or (self.aliases(posixpath.dirname(folder)) if folder else {})
        return self._aliases[folder]

    def _paths_of(self, path: str, depth: int = 0) -> dict | None:
        data = self.tsconfigs.get(path)
        if data is None or depth > 5:
            return None
        folder = posixpath.dirname(path)
        opts = data.get("compilerOptions") if isinstance(data.get("compilerOptions"), dict) else {}
        if isinstance(opts.get("paths"), dict):
            at = posixpath.join(folder, str(opts.get("baseUrl") or "."))
            return {k: [posixpath.normpath(posixpath.join(at, str(x))) for x in v]
                    for k, v in opts["paths"].items() if isinstance(v, list)}
        more = data.get("extends") or []
        more = more if isinstance(more, list) else [more]
        more += [r.get("path") for r in data.get("references") or [] if isinstance(r, dict)]
        for m in more:
            if isinstance(m, str) and m.startswith("."):
                to = posixpath.normpath(posixpath.join(folder, m))
                found = next((f for f in (to, to + ".json", to + "/tsconfig.json") if f in self.tsconfigs and f != path), None)
                got = self._paths_of(found, depth + 1) if found else None
                if got:
                    return got
        return None

    def python_module(self, dotted: str) -> list[str]:
        """Files for a dotted module name, wherever the package lives (src/ layouts too)."""
        rel = dotted.replace(".", "/")
        if not self._by_suffix:
            for p in self.paths:
                if p.endswith(".py"):
                    parts = p[:-3].split("/")
                    if parts[-1] == "__init__":
                        parts = parts[:-1]
                    for i in range(len(parts)):
                        self._by_suffix.setdefault("/".join(parts[i:]), []).append(p)
        return self._by_suffix.get(rel, [])


JS_EXTS = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".cts",
           "/index.ts", "/index.tsx", "/index.js", "/index.jsx")


def _loose_json(text: str) -> dict:
    """tsconfig.json may hold comments and trailing commas."""
    text = re.sub(r'("(?:[^"\\\n]|\\.)*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
    text = re.sub(r'("(?:[^"\\\n]|\\.)*")|,(?=\s*[}\]])', lambda m: m.group(1) or "", text)
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _js_at(base: str, layout: RepoLayout) -> list[str]:
    base = posixpath.normpath(base)
    base = "" if base == "." else base
    stem = re.sub(r"\.([mc]?js|jsx)$", "", base)  # TypeScript imports './x.js' for x.ts
    for cand in dict.fromkeys([base, stem]):
        for ext in JS_EXTS:
            if (cand + ext).lstrip("/") in layout.paths:
                return [(cand + ext).lstrip("/")]
    return []


def _entry(target, layout: RepoLayout, folder: str) -> list[str]:
    """The source behind an entry of package.json: "./dist/index.mjs" is built from src/index.ts."""
    if isinstance(target, dict):
        for k in ("source", "types", "import", "default", "require", "module", *target):
            got = _entry(target.get(k), layout, folder)
            if got:
                return got
        return []
    if not isinstance(target, str):
        return []
    t = re.sub(r"\.(d\.)?[mc]?[jt]sx?$", "", target.removeprefix("./"))
    tries = [t] + [re.sub(r"^(dist|lib|build|out|esm|cjs)(/(esm|cjs|types|src))?/", new, t) for new in ("src/", "")]
    for x in tries:
        got = _js_at(posixpath.join(folder, x), layout)
        if got:
            return got
    return []


def _js_package(spec: str, from_path: str, layout: RepoLayout) -> list[str]:
    """`@/lib/format` through tsconfig's paths, `@shop/ui/button` through the package's own package.json."""
    for pattern, targets in layout.aliases(posixpath.dirname(from_path)).items():
        head, star, tail = pattern.partition("*")
        if spec == pattern or (star and spec.startswith(head) and spec.endswith(tail) and len(spec) >= len(head + tail)):
            mid = spec[len(head):len(spec) - len(tail)] if star else ""
            for t in targets:
                got = _js_at(t.replace("*", mid), layout)
                if got:
                    return got
    name = "/".join(spec.split("/")[:2 if spec.startswith("@") else 1])
    if name in layout.js_packages:
        folder, data = layout.js_packages[name]
        sub = spec[len(name):].strip("/")
        exports = data.get("exports")
        entry = exports.get("./" + sub if sub else ".") if isinstance(exports, dict) else exports if not sub else None
        got = _entry(entry, layout, folder)
        for k in () if sub or got else ("source", "types", "module", "main"):
            got = got or _entry(data.get(k), layout, folder)
        for x in () if got else (("src/" + sub, sub) if sub else ("src/index", "index", "src/main", "src/mod")):
            got = got or _js_at(posixpath.join(folder, x), layout)
        return got
    return []


def _is_local(spec: str, layout: RepoLayout, sep: str = "/") -> bool:
    return any(spec == n or spec.startswith(n + sep) for n in layout.local_packages)


def _js_files(spec: str, from_path: str, layout: RepoLayout) -> list[str] | None:
    if spec.startswith("."):
        return _js_at(posixpath.join(posixpath.dirname(from_path), spec), layout)
    found = _js_package(spec, from_path, layout)
    if found:
        return found
    # A package of this repo, or a path alias, that leads nowhere we can see says nothing for certain, so
    # fall back to matching by name.
    if _is_local(spec, layout) or spec.startswith(("@/", "~/", "#")):
        return []
    return EXTERNAL


def _python_files(spec: str, from_path: str, layout: RepoLayout) -> list[str] | None:
    if spec.startswith("."):
        dots = len(spec) - len(spec.lstrip("."))
        base = posixpath.dirname(from_path)
        for _ in range(dots - 1):
            base = posixpath.dirname(base)
        rest = spec.lstrip(".").replace(".", "/")
        target = posixpath.join(base, rest) if rest else base
        found = [p for p in (target + ".py", target + "/__init__.py") if p in layout.paths]
        return found
    found = layout.python_module(spec)
    if found and spec.split(".")[0] in sys.stdlib_module_names:
        # `import json` inside flask is Python's json, not flask/json: only a module at the top of the
        # repo (or of src/) can stand in for a standard one.
        rel = spec.replace(".", "/")
        found = [p for p in found if re.fullmatch(rf"(src/)?{re.escape(rel)}(\.py|/__init__\.py)", p)]
    if found:
        return found
    return [] if _is_local(spec, layout, ".") else EXTERNAL


def _go_files(spec: str, layout: RepoLayout) -> list[str] | None:
    if not layout.go_module or not (spec == layout.go_module or spec.startswith(layout.go_module + "/")):
        return [] if _is_local(spec, layout) else EXTERNAL
    d = spec[len(layout.go_module):].strip("/")
    return [p for p in layout.paths if posixpath.dirname(p) == d and p.endswith(".go")]


def rust_files(segments: list[str], from_path: str, layout: RepoLayout) -> list[str] | None:
    """The files of a Rust module path as written in `from_path`: crate::flags, super, clap_builder::util. An
    inline module (`mod tests { … }`) has no file, so what is around it stands in: `super` there is the file."""
    root = next((r for r in layout.crate_roots if r == "" or from_path.startswith(r + "/")), "")
    head, rest = segments[0], list(segments[1:])
    here = posixpath.dirname(from_path)
    stem = posixpath.splitext(posixpath.basename(from_path))[0]
    inside = here if stem in ("mod", "lib", "main") else posixpath.join(here, stem)  # a.rs is the module a/
    extra: list[str] = []
    if head == "crate":
        top = from_path[len(root):].lstrip("/").split("/")
        if top[0] in ("tests", "benches", "examples"):  # each file there is a crate of its own
            base = posixpath.join(root, *top[:2]) if len(top) > 2 else posixpath.join(root, top[0])
        else:
            base = posixpath.join(root, "src")
    elif head == "self":
        base, extra = inside, [from_path]
    elif head == "super":
        base, extra = posixpath.dirname(inside), [from_path]
        while rest and rest[0] == "super":
            rest.pop(0)
            extra += _rust_module(base, layout)
            base = posixpath.dirname(base)
    elif head in layout.crates:
        base = posixpath.join(layout.crates[head], "src")
    else:
        for at in (inside, here):  # `mod common;` beside or below this file
            found = _rust_module(posixpath.join(at, head), layout)
            if found:
                return _rust_down(posixpath.join(at, head), rest, layout) or found
        return [] if head.replace("-", "_") in layout.local_packages else EXTERNAL
    return _rust_down(base, rest, layout) or (extra + _rust_module(base, layout) if not rest else extra)


def _rust_module(base: str, layout: RepoLayout) -> list[str]:
    return [p for p in (posixpath.join(base, "lib.rs"), posixpath.join(base, "main.rs"), base + ".rs",
                        posixpath.join(base, "mod.rs")) if p in layout.paths]


def _rust_down(base: str, rest: list[str], layout: RepoLayout) -> list[str]:
    """base::a::b: a/b.rs, or the nearest file above it, where b is a module written inside a.rs."""
    for n in range(len(rest), 0, -1):
        target = posixpath.join(base, *rest[:n])
        found = [p for p in (target + ".rs", posixpath.join(target, "mod.rs")) if p in layout.paths]
        if found:
            return found
    return _rust_module(base, layout) if rest else []


def _use_tree(prefix: list[str], text: str) -> list[tuple[list[str], str]]:
    """`a::{b, c::{self, d as e}}` -> each path, with the name it has here."""
    out, depth, start = [], 0, 0
    parts = []
    for i, ch in enumerate(text):
        depth += (ch == "{") - (ch == "}")
        if ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    for part in [*parts, text[start:]]:
        part = part.strip()
        if not part or len(prefix) > 40:
            continue
        if part.endswith("}") and "{" in part:
            head, _, inner = part[:-1].partition("{")
            out += _use_tree(prefix + [x.strip() for x in head.split("::") if x.strip()], inner)
            continue
        path, _, local = re.sub(r"\s+", " ", part).partition(" as ")
        segs = prefix + [x.strip() for x in path.split("::") if x.strip()]
        if segs and segs[-1] == "self" and len(segs) > 1:
            segs.pop()
        if segs:
            out.append((segs, local.strip() or segs[-1]))
    return out


# Import statements, matched only where their keyword starts and within a bounded window, so a hostile
# file ("import" followed by thousands of spaces, or thousands of unclosed `use` lines) cannot make the
# regex engine rescan the file from every position. Each pattern is linear inside its window too: no
# two repeats in a row can match the same characters.
WINDOW = 4000
PY_FROM = re.compile(r"[ \t]*from[ \t]+(\.*[\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n#]+)")
PY_IMPORT = re.compile(r"[ \t]*import[ \t]+([^\n#]+)")
JS_IMPORT = re.compile(r"import\s(type\s)?([^'\";]*)['\"]([^'\"\n]{1,500})['\"]")
JS_REQUIRE = re.compile(r"(?:const|let|var)\s+(\{[^{}]*\}|[\w$]+)\s*=\s*(?:await\s+import|require)\(\s*['\"]([^'\"\n]{1,500})['\"]\s*\)")
JS_DEFAULT = re.compile(r"export\s+default\s+(?:async\s+)?(?:function\b\s*\*?\s*|(?:abstract\s+)?class\s+)?([\w$]+)")
JS_NAMES = r"(?:[^}/]|/(?!\*)|/\*(?:[^*]|\*(?!/))*\*/)*"  # up to the }, past a comment with `{@link x}` in it
JS_EXPORT_LIST = re.compile(r"export\s*\{(" + JS_NAMES + r")\}(?!\s*from\b)")
JS_EXPORT_FROM = re.compile(r"export\s(?:type\s)?(\*|\{" + JS_NAMES + r"\})\s*from\s*['\"]([^'\"\n]{1,500})['\"]")
GO_IMPORT_BLOCK = re.compile(r"import\s*\(([^()]*)\)")  # a real import block holds no other "(" 
GO_IMPORT_ONE = re.compile(r"import[ \t]+(\w+[ \t]+)?\"([^\"\n]+)\"")
RUST_USE = re.compile(r"[ \t]*(?:pub(?:\([^)\n]*\))?[ \t]+)?use[ \t]+([^;]+);")
LINE_START = re.compile(r"^", re.M)
WORD = {k: re.compile(rf"\b{k}\b") for k in ("import", "export", "const", "let", "var")}


def _scan(text: str, starts, body: re.Pattern, window: int = WINDOW, ends: str = ""):
    """Matches of `body` that begin at each position in `starts`, each looking at most `window` characters.
    `ends` are characters one of which must come within the window (the quote of `from '…'`, the `;` of
    a `use`): a start with none of them close enough is skipped without running the regex."""
    stops = [m.start() for m in re.finditer("[" + re.escape(ends) + "]", text)] if ends else None
    for pos in starts:
        if stops is not None:
            i = bisect.bisect_left(stops, pos)
            if i == len(stops) or stops[i] - pos > window:
                continue
        m = body.match(text, pos, min(len(text), pos + window))
        if m:
            yield m


def _at(text: str, word: str):
    return (m.start() for m in WORD[word].finditer(text))


def _lines(text: str, first: tuple[str, ...]):
    """Starts of lines whose first word is one of `first`."""
    for m in LINE_START.finditer(text):
        rest = text[m.start():m.start() + 40].lstrip(" \t")
        if rest.startswith(first):
            yield m.start()


def _split_names(text: str) -> list[tuple[str, str]]:
    """'a, b as c' -> [(a, a), (b, c)] : (name in the module, name in this file)."""
    out = []
    text = re.sub(r"/\*[^*]*(?:\*(?!/)[^*]*)*\*/|//[^\n]*|#[^\n]*", "", text)  # from x import (  # noqa
    for part in text.strip("() \n").split(","):
        part = part.strip()
        if not part or part == "*":
            continue
        bits = re.split(r"\s+as\s+", part)
        out.append(tuple(re.sub(r"^type\s+", "", b.strip()) for b in (bits[0], bits[-1])))
    return out


def parse_imports(path: str, text: str, family: str, layout: RepoLayout) -> dict[str, Imported]:
    out: dict[str, Imported] = {}
    if family == "python":
        for spec, names in (m.groups() for m in _scan(text, _lines(text, ("from",)), PY_FROM)):
            if names.strip() == "*":  # from .parsers import *: passes that module's names through this one
                out[f"*{len(out)}"] = Imported(_python_files(spec, path, layout), "*")
                continue
            for name, local in _split_names(names):
                # `from pkg import mod` may name a module: try that first.
                as_module = _python_files(f"{spec}.{name}" if not spec.endswith(".") else spec + name, path, layout)
                if as_module:
                    out[local] = Imported(as_module, None)
                else:
                    out[local] = Imported(_python_files(spec, path, layout), name)
        for names in (m.group(1) for m in _scan(text, _lines(text, ("import",)), PY_IMPORT)):
            for name, local in _split_names(names):
                out[local] = Imported(_python_files(name, path, layout), None)
    elif family == "js":
        for _type, clause, spec in (m.groups() for m in _scan(text, _at(text, "import"), JS_IMPORT, ends="'\"")):
            clause = clause.strip()
            if not re.search(r"(^|\s)from$", clause):
                continue  # import './side-effect', or not an import statement at all
            clause = clause[:-4].strip()
            files = _js_files(spec, path, layout)
            m = re.match(r"\*\s+as\s+(\w+)", clause)
            if m:
                out[m.group(1)] = Imported(files, None)
                continue
            default, _, named = clause.partition("{")
            default = default.strip().rstrip(",").strip()
            if default and re.fullmatch(r"[\w$]+", default):
                out[default] = Imported(files, "default")
            if named:
                for name, local in _split_names(named.rstrip("} ")):
                    out[local] = Imported(files, name)
        if re.search(r"^[ \t]*(import|export)\b|\brequire\(\s*['\"]|\bmodule\.exports\b", text, re.M):
            out[MODULE] = Imported([path], None)
        for word in ("const", "let", "var"):  # const { a, b: c } = require('./y'), = await import('./y')
            for what, spec in (m.groups() for m in _scan(text, _at(text, word), JS_REQUIRE, window=1500, ends="'\"")):
                files = _js_files(spec, path, layout)
                if what[0] != "{":
                    out.setdefault(what, Imported(files, None))
                    continue
                for part in what.strip("{} \n").split(","):
                    name, _, local = (x.strip() for x in part.partition("=")[0].partition(":"))
                    if re.fullmatch(r"[\w$]+", name) and re.fullmatch(r"[\w$]*", local):
                        out.setdefault(local or name, Imported(files, name))
        for m in _scan(text, _at(text, "export"), JS_DEFAULT, window=400):
            if m.group(1) not in ("function", "class", "new", "async", "default", "await", "null", "true", "false"):
                out.setdefault("default", Imported([path], m.group(1)))
        for m in _scan(text, _at(text, "export"), JS_EXPORT_LIST):  # export { jsx as createElement }
            for name, local in _split_names(m.group(1)):
                if name != local:
                    out.setdefault(local, Imported([path], name))
        # export { a as b } from './y' and export * from './y' pass names through this file
        for clause, spec in (m.groups() for m in _scan(text, _at(text, "export"), JS_EXPORT_FROM, ends="'\"")):
            files = _js_files(spec, path, layout)
            if clause == "*":
                out[f"*{len(out)}"] = Imported(files, "*")
            else:
                for name, local in _split_names(clause.strip("{} ")):
                    out.setdefault(local, Imported(files, name))
    elif family == "go":
        specs = [(a.strip() or None, s) for a, s in (m.groups(default="") for m in _scan(text, _at(text, "import"), GO_IMPORT_ONE, window=400, ends='"'))]
        for block in (m.group(1) for m in _scan(text, _at(text, "import"), GO_IMPORT_BLOCK, window=40000, ends=")")):
            for line in block.split("\n"):
                m = re.match(r"\s*(\w+|\.|_)?\s*\"([^\"]+)\"", line)
                if m:
                    specs.append((m.group(1), m.group(2)))
        for alias, spec in specs:
            if alias in ("_", "."):
                continue
            # github.com/go-chi/chi/v5 is package chi, gopkg.in/yaml.v3 is yaml
            name = re.sub(r"\.v\d+$", "", re.sub(r"/v\d+$", "", spec).rsplit("/", 1)[-1])
            out[alias or name] = Imported(_go_files(spec, layout), None)
    elif family == "rust":
        crates = re.findall(r"(?m)^[ \t]*(?:pub(?:\([\w ]{1,20}\))? )?extern crate (\w+(?: as \w+)?);", text)  # the older way to write it
        for body in [*(m.group(1) for m in _scan(text, _lines(text, ("use", "pub")), RUST_USE, ends=";")), *crates]:
            for segs, local in _use_tree([], re.sub(r"//[^\n]*", "", body)):
                if segs[-1] == "*":
                    files = rust_files(segs[:-1], path, layout) if len(segs) > 1 else None
                    if files:
                        out[f"*{len(out)}"] = Imported(files, "*")
                    continue
                if len(segs) == 1:
                    if segs[0] in layout.crates:
                        out[local] = Imported(rust_files(segs, path, layout), None)
                    continue
                files = rust_files(segs[:-1], path, layout)
                if files is EXTERNAL:
                    if not (out.get(local) and out[local].files):  # the macro alloc::format is not the module crate::fmt::format
                        out[local] = Imported(EXTERNAL, segs[-1])
                    continue
                name = segs[-1]
                whole = rust_files(segs, path, layout) or []
                is_module = name[:1].islower() and any(
                    posixpath.splitext(posixpath.basename(f))[0] == name or
                    posixpath.basename(posixpath.dirname(f)) == name for f in whole)
                if local in out and out[local].files is EXTERNAL:
                    del out[local]
                out.setdefault(local, Imported(whole, None) if is_module else Imported(files, name))
    return out
