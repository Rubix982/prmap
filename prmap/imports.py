"""What each file imports, and which files of the repo those imports point at.

A call to an imported name is then certain: `from shop.db.queries import legacy_lookup` or
`import { formatPrice } from './format'` says exactly which definition is meant, even when other
functions share the name. A name imported from outside the repo is not linked to the repo at all.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field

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
    _by_suffix: dict[str, list[str]] = field(default_factory=dict)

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


def _is_local(spec: str, layout: RepoLayout, sep: str = "/") -> bool:
    return any(spec == n or spec.startswith(n + sep) for n in layout.local_packages)


def _js_files(spec: str, from_path: str, layout: RepoLayout) -> list[str] | None:
    if not spec.startswith("."):
        # A package. One that lives in this repo (a monorepo: hono's adapters import 'hono'),
        # or a path alias like @/x, says nothing for certain, so fall back to matching by name.
        if _is_local(spec, layout) or spec.startswith(("@/", "~/", "#")):
            return []
        return EXTERNAL
    base = posixpath.normpath(posixpath.join(posixpath.dirname(from_path), spec))
    stem = re.sub(r"\.(m?js|cjs|jsx)$", "", base)  # TypeScript imports './x.js' for x.ts
    for cand in [base, stem]:
        for ext in JS_EXTS:
            if cand + ext in layout.paths:
                return [cand + ext]
    return []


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
    if found:
        return found
    return [] if _is_local(spec, layout, ".") else EXTERNAL


def _go_files(spec: str, layout: RepoLayout) -> list[str] | None:
    if not layout.go_module or not (spec == layout.go_module or spec.startswith(layout.go_module + "/")):
        return [] if _is_local(spec, layout) else EXTERNAL
    d = spec[len(layout.go_module):].strip("/")
    return [p for p in layout.paths if posixpath.dirname(p) == d and p.endswith(".go")]


def _rust_module_files(segments: list[str], from_path: str, layout: RepoLayout) -> list[str] | None:
    root = next((r for r in layout.crate_roots if r == "" or from_path.startswith(r + "/")), "")
    src = posixpath.join(root, "src") if root else "src"
    head, rest = segments[0], segments[1:]
    if head == "crate":
        base = src
    elif head in ("super", "self"):
        here = posixpath.dirname(from_path)
        stem = posixpath.splitext(posixpath.basename(from_path))[0]
        if stem not in ("mod", "lib", "main"):
            here = posixpath.join(here, stem)  # a.rs is the module a/
        base = posixpath.dirname(here) if head == "super" else here
    else:
        return [] if head.replace("-", "_") in layout.local_packages else EXTERNAL
    if not rest:
        return [p for p in (posixpath.join(base, "lib.rs"), posixpath.join(base, "main.rs"),
                            base + ".rs", posixpath.join(base, "mod.rs")) if p in layout.paths]
    target = posixpath.join(base, *rest)
    return [p for p in (target + ".rs", posixpath.join(target, "mod.rs")) if p in layout.paths]


PY_FROM = re.compile(r"^[ \t]*from[ \t]+(\.*[\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n#]+)", re.M)
PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n#]+)", re.M)
JS_IMPORT = re.compile(r"\bimport\s+(type\s+)?([^'\";]*?)\s+from\s+['\"]([^'\"]+)['\"]", re.S)
GO_IMPORT_BLOCK = re.compile(r"\bimport\s*\(([^)]*)\)", re.S)
GO_IMPORT_ONE = re.compile(r"\bimport\s+(\w+\s+)?\"([^\"]+)\"")
RUST_USE = re.compile(r"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?use[ \t]+([^;]+);", re.M)


def _split_names(text: str) -> list[tuple[str, str]]:
    """'a, b as c' -> [(a, a), (b, c)] : (name in the module, name in this file)."""
    out = []
    for part in text.strip("() \n").split(","):
        part = part.strip()
        if not part or part == "*":
            continue
        bits = re.split(r"\s+as\s+", part)
        out.append((bits[0].strip(), bits[-1].strip()))
    return out


def parse_imports(path: str, text: str, family: str, layout: RepoLayout) -> dict[str, Imported]:
    out: dict[str, Imported] = {}
    if family == "python":
        for spec, names in PY_FROM.findall(text):
            for name, local in _split_names(names):
                # `from pkg import mod` may name a module: try that first.
                as_module = _python_files(f"{spec}.{name}" if not spec.endswith(".") else spec + name, path, layout)
                if as_module:
                    out[local] = Imported(as_module, None)
                else:
                    out[local] = Imported(_python_files(spec, path, layout), name)
        for names in PY_IMPORT.findall(text):
            for name, local in _split_names(names):
                if local == name and "." in name:
                    continue  # `import a.b` binds `a`, and a.b.f() has no simple receiver
                out[local] = Imported(_python_files(name, path, layout), None)
    elif family == "js":
        for _type, clause, spec in JS_IMPORT.findall(text):
            files = _js_files(spec, path, layout)
            clause = clause.strip()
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
                    name = re.sub(r"^type\s+", "", name)
                    local = re.sub(r"^type\s+", "", local)
                    out[local] = Imported(files, name)
        # export { a as b } from './y' and export * from './y' pass names through this file
        for clause, spec in re.findall(r"\bexport\s+(\*|\{[^}]*\})\s+from\s+['\"]([^'\"]+)['\"]", text):
            files = _js_files(spec, path, layout)
            if clause == "*":
                out[f"*{len(out)}"] = Imported(files, "*")
            else:
                for name, local in _split_names(clause.strip("{} ")):
                    out.setdefault(local, Imported(files, name))
    elif family == "go":
        specs = [(a.strip() or None, s) for a, s in GO_IMPORT_ONE.findall(text)]
        for block in GO_IMPORT_BLOCK.findall(text):
            for line in block.split("\n"):
                m = re.match(r"\s*(\w+|\.|_)?\s*\"([^\"]+)\"", line)
                if m:
                    specs.append((m.group(1), m.group(2)))
        for alias, spec in specs:
            if alias in ("_", "."):
                continue
            out[alias or spec.rsplit("/", 1)[-1]] = Imported(_go_files(spec, layout), None)
    elif family == "rust":
        for body in RUST_USE.findall(text):
            body = re.sub(r"\s+", "", body)
            m = re.match(r"(.*)::\{(.*)\}$", body)
            items = [(m.group(1), it) for it in m.group(2).split(",") if it] if m else [(body.rpartition("::")[0], body.rpartition("::")[2])]
            for prefix, item in items:
                if not prefix or item in ("self", "*"):
                    continue
                name, _, local = item.partition("as")
                local = local or name
                segs = prefix.split("::")
                files = _rust_module_files(segs, path, layout)
                if files is EXTERNAL:
                    out[local] = Imported(EXTERNAL, name)
                    continue
                as_module = _rust_module_files(segs + [name], path, layout)
                out[local] = Imported(as_module, None) if as_module else Imported(files, name)
    return out
