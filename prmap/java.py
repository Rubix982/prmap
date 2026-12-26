"""Java: which class a name means, and what the JDK's own classes give back.

A repository often has twenty classes called Builder, and one called like the JDK's. javac tells them apart by where
the name stands; everything after parsing here goes by the class's name. So names that could mean more than one class
are made different before the file is parsed: `Builder` inside Repo.java becomes `Builderǂ3f9a1c`. Lines stay where they
are, and `plain` takes the mark off again wherever a name is shown."""

from __future__ import annotations

import gzip
import hashlib
import json
import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import tree_sitter as ts

from .model import Def, Param

MARK = re.compile("ǂ[0-9a-f]+")
DECLARES = re.compile(
    rb"^([ \t]*)(?:@\w+(?:\([^)\n]*\))?[ \t]+)*(?:(?:public|protected|private|static|final|abstract|sealed|non-sealed|strictfp)[ \t]+)*"
    rb"(?:class|interface|enum|record|@interface)[ \t]+([A-Za-z_]\w*)([^{;]{0,1500})", re.M)
IMPORTS = re.compile(rb"^[ \t]*import[ \t]+(?:static[ \t]+)?([\w.]+(?:\.\*)?)[ \t]*;", re.M)
PACKAGE = re.compile(rb"^[ \t]*package[ \t]+([\w.]+)[ \t]*;", re.M)
DECLARED_BY = {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration", "annotation_type_declaration"}


def plain(text: str) -> str:
    return MARK.sub("", text) if "ǂ" in text else text


def unmarked(x):
    """The same data with the marks off every text in it."""
    if isinstance(x, str):
        return MARK.sub("", x) if "ǂ" in x else x
    if x is None or isinstance(x, (int, float)):
        return x
    if isinstance(x, dict):
        return {plain(k) if isinstance(k, str) else k: v if k in ("diff", "sources") else unmarked(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [unmarked(v) for v in x]
    return x


# ---------------------------------------------------------------- the JDK

@cache
def jdk() -> dict:
    """The JDK's everyday types, written by scripts/java_refs/Jdk.java."""
    with gzip.open(Path(__file__).with_name("jdk.json.gz")) as f:
        return json.load(f)


@cache
def jdk_line(name: str) -> tuple[str, ...]:
    """A JDK type and everything it extends or implements, the nearest first."""
    out, todo = [], [name]
    while todo:
        n = todo.pop(0)
        if n not in out and n in jdk():
            out.append(n)
            todo += [b.split("<")[0] for b in jdk()[n]["bases"]]
    return tuple(out)


@cache
def jdk_methods(cls: str, name: str) -> tuple[Def, ...]:
    """The methods of that name a JDK type has, inherited ones too, as definitions like the repo's own."""
    out, shapes = [], set()
    for c in (*jdk_line(cls), "Object"):
        t = jdk()[c]
        for n, tps, params, ret, flags in t["methods"]:
            if n != name or tuple(params) in shapes:
                continue
            shapes.add(tuple(params))
            d = Def("", "java", "java", n, c, f"{c}.{n}", "method", 0, 0, "", n)
            d.params = [Param(f"p{i}", "var" if flags & 1 and i == len(params) - 1 else "req", p) for i, p in enumerate(params)]
            d.returns = None if ret == "void" else ret
            d.ret_text = ret
            ctps = [] if flags & 2 else t["tparams"]  # static <T> Comparator<T> comparing(…): a T of its own
            d.ctparams = [p.split(" ")[0] for p in ctps]
            d.tparams = {p.partition(" ")[0]: p.partition(" ")[2] or None for p in (*ctps, *tps)}
            d.modifiers = {"static"} if flags & 2 else set()
            out.append(d)
    return tuple(out)


@cache
def jdk_functional(name: str) -> tuple[list, list, str] | None:
    """(type parameters, what it passes, what it wants back) for an interface a lambda can be."""
    t = jdk().get(name)
    if not t or not t["iface"]:
        return None
    whole = {(m[0], len(m[2])) for m in jdk()["Object"]["methods"]}
    todo = [m for m in t["methods"] if m[4] & 4 and (m[0], len(m[2])) not in whole]
    if not todo and t["bases"] and len(t["bases"]) == 1:  # UnaryOperator<T> extends Function<T, T>
        up = jdk_functional(t["bases"][0].split("<")[0])
        if up:
            from .typetext import args_of, substitute
            m = dict(zip(up[0], args_of(t["bases"][0], "java")))
            return [p.split(" ")[0] for p in t["tparams"]], [substitute(p, m) for p in up[1]], substitute(up[2], m)
    return ([p.split(" ")[0] for p in t["tparams"]], todo[0][2], todo[0][3]) if len(todo) == 1 else None


# ---------------------------------------------------------------- the repo's class names

@dataclass(eq=False)
class Declared:
    """A class, interface, enum or record written in the repo."""
    name: str
    path: str
    line: int
    indent: int
    outer: "Declared | None"
    package: str
    bases: list[str]
    inner: list = field(default_factory=list)

    @property
    def chain(self) -> str:
        return (self.outer.chain + "." if self.outer else "") + self.name

    @property
    def full(self) -> str:
        return f"{self.package}.{self.chain}" if self.package else self.chain

    @property
    def mark(self) -> str:
        return f"{self.name}ǂ{hashlib.sha1(f'{self.path}:{self.chain}'.encode()).hexdigest()[:6]}"


FOREIGN = object()  # a class of a library, named like one of the repo's


class JavaNames:
    def __init__(self):
        self.by_name: dict[str, list[Declared]] = defaultdict(list)
        self.by_file: dict[str, list[Declared]] = {}
        self.imports: dict[str, list[str]] = {}
        self.package: dict[str, str] = {}
        self._mixed: set[str] | None = None

    def add(self, path: str, src: bytes):
        """Note what one file declares and imports. A class belongs to the last one before it that is indented less."""
        m = PACKAGE.search(src)
        self.package[path] = pkg = m[1].decode() if m else ""
        self.imports[path] = [x.decode() for x in IMPORTS.findall(src)]
        here: list[Declared] = []
        open_: list[Declared] = []
        for m in DECLARES.finditer(src):
            indent = len(m[1].expandtabs(4))
            head = re.sub(r"/\*.*?\*/|//[^\n]*", " ", m[3].decode("utf-8", "replace"), flags=re.S)
            while re.search(r"<[^<>]*>", head):
                head = re.sub(r"<[^<>]*>", "", head)
            head = re.sub(r"\([^)]*\)", "", head)
            bases = [b for part in re.findall(r"\b(?:extends|implements)\b([^{]*?)(?=\bextends\b|\bimplements\b|\bpermits\b|$)", head, re.S)
                     for b in re.findall(r"[\w.]+", part)]
            while open_ and open_[-1].indent >= indent:
                open_.pop()
            d = Declared(m[2].decode(), path, src.count(b"\n", 0, m.start(2)) + 1, indent, open_[-1] if open_ else None, pkg, bases)
            if d.outer:
                d.outer.inner.append(d)
            open_.append(d)
            here.append(d)
            self.by_name[d.name].append(d)
        self.by_file[path] = here
        self._mixed = None

    def but(self, path: str, src: bytes) -> "JavaNames":
        """The same names with an older version of one file, for reading that version."""
        out = JavaNames()
        out.by_name = defaultdict(list, {n: [d for d in ds if d.path != path] for n, ds in self.by_name.items()})
        out.by_file, out.imports, out.package = dict(self.by_file), dict(self.imports), dict(self.package)
        out.add(path, src)
        out._mixed = self.mixed | {n for n, ds in out.by_name.items() if len(ds) > 1}
        return out

    @property
    def mixed(self) -> set[str]:
        """Names that may mean several classes: of the repo, or one of the repo and one of the JDK."""
        if self._mixed is None:
            self._mixed = {n for n, ds in self.by_name.items() if len(ds) > 1 or n in jdk()}
        return self._mixed

    @staticmethod
    def _near(ds: list[Declared], path: str) -> Declared | None:
        mine = path.split("/")

        def shared(d: Declared) -> int:
            return next((i for i, (a, b) in enumerate(zip(mine, d.path.split("/"))) if a != b), 99)
        return max(ds, key=shared) if ds else None

    def member(self, of: Declared, name: str, depth: int = 0) -> Declared | None:
        """The class `name` inside `of`, or inside what it extends."""
        hit = next((d for d in of.inner if d.name == name), None)
        if hit or depth > 5:
            return hit
        for b in of.bases:
            up = self.find(b, of.path, of.outer, depth + 1)
            if isinstance(up, Declared) and up is not of:
                hit = self.member(up, name, depth + 1)
                if hit:
                    return hit
        return None

    def find(self, name: str, path: str, at: Declared | None, depth: int = 0):
        """The class `name` means at this place, as javac looks it up: the classes around it and what they inherit, the
        imports, the package, then imports with a star. FOREIGN for a library's, None when it cannot be told."""
        if "." in name:
            head, _, last = name.rpartition(".")
            if head.rpartition(".")[2][:1].islower():  # a.b.Repo
                hit = self._near([d for d in self.by_name.get(last, ()) if d.full == name], path)
                return hit or FOREIGN
            up = self.find(head, path, at, depth + 1) if depth < 6 else None
            return (self.member(up, last, depth + 1) or None) if isinstance(up, Declared) else up
        ds = self.by_name.get(name, ())
        while at is not None:
            if at.name == name:
                return at
            hit = self.member(at, name, depth + 1) if depth < 6 else None
            if hit:
                return hit
            at = at.outer
        for i in self.imports.get(path, ()):
            if i.endswith("." + name):
                own = i.startswith(jdk()[name]["pkg"] + ".") if name in jdk() else False
                return self._near([d for d in ds if d.full == i], path) or (None if own else FOREIGN)
        pkg = self.package.get(path, "")
        near = [d for d in ds if d.outer is None and d.package == pkg]
        for i in self.imports.get(path, ()) if not near else ():
            if i.endswith(".*"):
                near += [d for d in ds if d.full == f"{i[:-1]}{name}"]
        if near:
            return self._near(near, path)
        return None if len(ds) != 1 or name in jdk() else ds[0]

    def rewrite(self, path: str, src: bytes, root: ts.Node) -> bytes:
        """The file with each name that may mean several classes marked with the one it means."""
        here = {(d.name, d.line): d for d in self.by_file.get(path, ())}
        foreign = {i.rpartition(".")[2] for i in self.imports.get(path, ())
                   if (n := i.rpartition(".")[2]) in self.by_name and not any(d.full == i for d in self.by_name[n])
                   or n in jdk() and not i.startswith(jdk()[n]["pkg"] + ".")}
        wanted = {n for n in self.mixed | foreign if n.encode() in src}
        if not wanted:
            return src
        spots: list[tuple[int, int, str]] = []
        known: dict[tuple, str] = {}

        def text(n: ts.Node) -> str:
            return src[n.start_byte:n.end_byte].decode("utf-8", "replace")

        def mark(name: str, at: Declared | None) -> str:
            key = (name, id(at))
            if key not in known:
                hit = self.find(name, path, at)
                last = name.rpartition(".")[2]
                known[key] = hit.mark if isinstance(hit, Declared) and hit.name in self.mixed else \
                    last + "ǂ0" if hit is FOREIGN else last
            return known[key]

        def walk(node: ts.Node, at: Declared | None):
            t = node.type
            if t in DECLARED_BY:
                n = node.child_by_field_name("name")
                d = here.get((text(n), n.start_point.row + 1)) if n is not None else None
                if d is not None and d.name in wanted:
                    spots.append((n.start_byte, n.end_byte, d.mark))
                at = d or at
            elif t in ("constructor_declaration", "compact_constructor_declaration"):
                n = node.child_by_field_name("name")
                if at is not None and n is not None and text(n) == at.name and at.name in wanted:
                    spots.append((n.start_byte, n.end_byte, at.mark))
            elif t == "type_identifier":
                name = text(node)
                if name in wanted:
                    put(node, name, at)
                return
            elif t == "scoped_type_identifier" or t == "field_access":
                last = node.named_children[-1] if node.named_children else None
                if last is not None and (t == "scoped_type_identifier" or last.type == "identifier") and text(last) in wanted:
                    whole = re.sub(r"<[^>]*>|\s|@\w+", "", text(node))
                    if re.fullmatch(r"[\w.]+", whole) and (t == "scoped_type_identifier" or self._names_class(whole)):
                        put(last, whole, at)
                for c in node.named_children[:-1]:
                    look(c, at)
                return
            for c in node.named_children:
                f = None
                if c.type == "identifier":
                    if t == "method_invocation":
                        f = node.child_by_field_name("object") == c
                    elif t == "method_reference":
                        f = c == node.named_children[0]
                    elif t in ("marker_annotation", "annotation"):
                        f = True
                    if f:
                        look(c, at)
                    continue
                walk(c, at)

        def look(c: ts.Node, at: Declared | None):
            if c.type != "identifier":
                return walk(c, at)
            name = text(c)
            if name in wanted:
                put(c, name, at)

        def put(n: ts.Node, name: str, at: Declared | None):
            m = mark(name, at)
            if m != name.rpartition(".")[2]:
                spots.append((n.start_byte, n.end_byte, m))
        walk(root, None)
        out, last = [], 0
        for a, b, m in sorted(set(spots)):
            out += [src[last:a], m.encode()]
            last = b
        return b"".join([*out, src[last:]]) if spots else src

    def _names_class(self, dotted: str) -> bool:
        parts = dotted.split(".")
        return parts[-1][:1].isupper() and (len(parts) == 1 or parts[-2][:1].islower() or parts[-2] in self.by_name)
