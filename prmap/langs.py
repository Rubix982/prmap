"""Find methods and the calls inside them, for each supported language, with tree-sitter.

The output is deliberately language-neutral: a list of Def records, each with the
calls made inside it. Name resolution happens later, in analyze.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

import tree_sitter as ts


@dataclass
class Call:
    name: str
    kind: str  # bare | self | other | ctor | ref
    hint: str | None  # receiver / qualifier text, e.g. "Foo" in Foo.bar() or Foo::bar()
    line: int  # 1-based


@dataclass
class Def:
    path: str
    lang: str
    family: str
    name: str
    container: str | None  # enclosing class / impl / receiver type
    qual: str  # Container.name or name
    kind: str  # function | method | constructor | module
    start: int  # 1-based, inclusive
    end: int
    text: str
    signature: str
    calls: list[Call] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.path}::{self.qual}"


# ---------------------------------------------------------------- languages

EXTENSIONS = {
    ".py": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".java": "java",
    ".rs": "rust",
}

FAMILY = {"python": "python", "javascript": "js", "typescript": "js", "tsx": "js",
          "go": "go", "java": "java", "rust": "rust"}

CONSTRUCTOR_NAMES = {"python": "__init__", "js": "constructor"}


def lang_for(path: str) -> str | None:
    for ext, lang in EXTENSIONS.items():
        if path.endswith(ext):
            if lang in ("typescript",) and path.endswith(".d.ts"):
                return None
            return lang
    return None


@lru_cache(maxsize=None)
def parser(lang: str) -> ts.Parser:
    if lang == "python":
        import tree_sitter_python as m
        language = m.language()
    elif lang == "javascript":
        import tree_sitter_javascript as m
        language = m.language()
    elif lang == "typescript":
        import tree_sitter_typescript as m
        language = m.language_typescript()
    elif lang == "tsx":
        import tree_sitter_typescript as m
        language = m.language_tsx()
    elif lang == "go":
        import tree_sitter_go as m
        language = m.language()
    elif lang == "java":
        import tree_sitter_java as m
        language = m.language()
    elif lang == "rust":
        import tree_sitter_rust as m
        language = m.language()
    else:
        raise ValueError(lang)
    return ts.Parser(ts.Language(language))


# ---------------------------------------------------------------- helpers


def _text(node: ts.Node | None) -> str:
    return node.text.decode("utf-8", "replace") if node is not None and node.text is not None else ""


def _field(node: ts.Node, name: str) -> ts.Node | None:
    return node.child_by_field_name(name)


_GENERIC = re.compile(r"(<.*>|\[.*\])$")


def _strip_generics(s: str) -> str:
    return _GENERIC.sub("", s.strip()).strip()


def _sig(node: ts.Node | None) -> str:
    s = re.sub(r"\s+", " ", _text(node)).strip()
    s = re.sub(r"([(\[<]) ", r"\1", s)
    s = re.sub(r",? ([)\]>])", r"\1", s)
    return s


JS_FUNC_VALUES = {"arrow_function", "function_expression", "function", "generator_function"}


class Extractor:
    """Walks one file. Subclass hooks decide what is a container, a def and a call."""

    def __init__(self, path: str, lang: str, src: bytes):
        self.path, self.lang, self.src = path, lang, src
        self.family = FAMILY[lang]
        self.defs: list[Def] = []
        self.module = Def(path, lang, self.family, "(top level)", None, "(top level)", "module",
                          1, src.count(b"\n") + 1, "", "")
        self.lines = src.decode("utf-8", "replace").split("\n")

    # ---- per-language hooks
    def container_name(self, node: ts.Node) -> str | None:
        return None

    def def_info(self, node: ts.Node, container: str | None):
        """Return (name, container, kind, span_node, signature) or None."""
        return None

    def call_info(self, node: ts.Node, current: Def, receiver_var: str | None) -> list[Call]:
        return []

    def repair(self, lines: list[str]) -> list[str] | None:
        """A same-length copy of the lines that a grammar bug will not trip on, or None."""
        return None

    # ---- walk
    def run(self) -> list[Def]:
        tree = parser(self.lang).parse(self.src)
        self.health = "ok"
        fixed = self.repair(self.lines) if tree.root_node.has_error else None
        if fixed is not None:
            t2 = parser(self.lang).parse("\n".join(fixed).encode())
            if not t2.root_node.has_error:
                tree, self.health = t2, "recovered"
        if not tree.root_node.has_error:
            self._walk(tree.root_node, [], None, None)
        else:
            # One construct the grammar cannot read (hono's multi-line generic call signatures)
            # turns the rest of the file into an error node. Read the file one top-level block
            # at a time instead, so the damage stays inside that block. Each block is padded with
            # blank lines so line numbers stay true.
            self.health = "recovered"
            source = fixed or self.lines
            for start, end in top_level_blocks(source):
                chunk = ("\n" * start + "\n".join(source[start:end])).encode()
                t = parser(self.lang).parse(chunk)
                if t.root_node.has_error:
                    self.health = "partial"
                self._walk(t.root_node, [], None, None)
        # Overloads, property setters etc. share a name: keep each one addressable.
        seen: dict[str, int] = {}
        for d in self.defs:
            n = seen.get(d.qual, 0) + 1
            seen[d.qual] = n
            if n > 1:
                d.qual = f"{d.qual} #{n}"
        return self.defs + ([self.module] if self.module.calls else [])

    def _walk(self, node: ts.Node, scope: list[str], current: Def | None, recv: str | None):
        cname = self.container_name(node) if current is None else None
        if cname is not None:
            for child in node.children:
                self._walk(child, scope + [cname], None, None)
            return

        if current is None:
            info = self.def_info(node, scope[-1] if scope else None)
            if info is not None:
                name, container, kind, span, sig, recv_var = info
                qual = (f"{container} › {name}" if kind == "test" else f"{container}.{name}") if container else name
                d = Def(
                    self.path, self.lang, self.family, name, container, qual, kind,
                    span.start_point.row + 1, span.end_point.row + 1,
                    "\n".join(self.lines[span.start_point.row: span.end_point.row + 1]), sig,
                )
                self.defs.append(d)
                for child in node.children:
                    self._walk(child, scope, d, recv_var)
                return

        target = current or self.module
        target.calls.extend(self.call_info(node, target, recv))
        for child in node.children:
            self._walk(child, scope, current, recv)


# ---------------------------------------------------------------- Python


class PythonExtractor(Extractor):
    def container_name(self, node):
        if node.type == "class_definition":
            return _text(_field(node, "name"))
        return None

    def def_info(self, node, container):
        if node.type != "function_definition":
            return None
        name = _text(_field(node, "name"))
        span = node.parent if node.parent is not None and node.parent.type == "decorated_definition" else node
        kind = "method" if container else "function"
        if container and name == "__init__":
            kind = "constructor"
        params = _sig(_field(node, "parameters"))
        ret = _field(node, "return_type")
        sig = f"{name}{params}" + (f" -> {_sig(ret)}" if ret is not None else "")
        return name, container, kind, span, sig, None

    def call_info(self, node, current, recv):
        if node.type == "call":
            fn = _field(node, "function")
            line = node.start_point.row + 1
            if fn is None:
                return []
            if fn.type == "identifier":
                return [Call(_text(fn), "bare", None, line)]
            if fn.type == "attribute":
                obj = _field(fn, "object")
                attr = _text(_field(fn, "attribute"))
                otext = _text(obj)
                if otext in ("self", "cls"):
                    return [Call(attr, "self", None, line)]
                if otext == "super()" or otext.startswith("super("):
                    return [Call(attr, "other", None, line)]
                return [Call(attr, "other", otext if obj is not None and obj.type == "identifier" else None, line)]
        if node.type == "argument_list":
            return [Call(_text(c), "ref", None, c.start_point.row + 1)
                    for c in node.named_children if c.type == "identifier"]
        return []


# ---------------------------------------------------------------- JS / TS


TEST_GROUP = {"describe", "suite", "context"}
TEST_CASE = {"it", "test", "bench", "specify"}


def _test_call(node: ts.Node, names: set[str]) -> str | None:
    """describe("x", fn) / it.only("x", fn) -> "x"."""
    if node.type != "call_expression":
        return None
    fn = _field(node, "function")
    if fn is None:
        return None
    if fn.type == "member_expression":
        fn = _field(fn, "object")
    if fn is None or fn.type != "identifier" or _text(fn) not in names:
        return None
    args = _field(node, "arguments")
    if args is None or not args.named_children:
        return None
    first = args.named_children[0]
    if first.type not in ("string", "template_string"):
        return None
    return _text(first)[1:-1] or "(unnamed)"


def _object_owner(node: ts.Node) -> str | None:
    """For a method in `const api = { ... }` at top level, return "api"."""
    obj = node.parent
    if obj is None or obj.type != "object":
        return None
    decl = obj.parent
    if decl is not None and decl.type == "variable_declarator":
        n = _field(decl, "name")
        stmt = decl.parent
        if n is not None and stmt is not None and stmt.parent is not None and \
                stmt.parent.type in ("program", "export_statement"):
            return _text(n)
    if decl is not None and decl.type == "export_statement":
        return "default"
    return None


class JSExtractor(Extractor):
    def container_name(self, node):
        if node.type in ("class_declaration", "class", "abstract_class_declaration"):
            n = _field(node, "name")
            return _text(n) if n is not None else "(anonymous class)"
        return _test_call(node, TEST_GROUP)

    def def_info(self, node, container):
        t = node.type
        title = _test_call(node, TEST_CASE)
        if title is not None:
            return title, container, "test", node, title, None
        if t in ("function_declaration", "generator_function_declaration"):
            name = _text(_field(node, "name"))
            return name, container, "method" if container else "function", self._span(node), \
                name + _sig(_field(node, "parameters")), None
        if t == "method_definition":
            name = _text(_field(node, "name"))
            if node.parent is not None and node.parent.type == "object":
                owner = _object_owner(node)
                if owner is None:
                    return None
                return name, owner, "method", node, name + _sig(_field(node, "parameters")), None
            kind = "constructor" if name == "constructor" else ("method" if container else "function")
            return name, container, kind, node, name + _sig(_field(node, "parameters")), None
        if t == "variable_declarator":
            value = _field(node, "value")
            n = _field(node, "name")
            if value is not None and value.type in JS_FUNC_VALUES and n is not None and n.type == "identifier":
                name = _text(n)
                return name, container, "function", self._span(node), name + self._params(value), None
        if t in ("public_field_definition", "field_definition"):
            value = _field(node, "value")
            n = _field(node, "name") or _field(node, "property")
            if value is not None and value.type in JS_FUNC_VALUES and n is not None:
                name = _text(n)
                return name, container, "method", node, name + self._params(value), None
        if t == "pair":
            value = _field(node, "value")
            n = _field(node, "key")
            owner = _object_owner(node)
            if owner and value is not None and value.type in JS_FUNC_VALUES and n is not None \
                    and n.type == "property_identifier":
                name = _text(n)
                return name, owner, "method", node, name + self._params(value), None
        return None

    def repair(self, lines):
        """TypeScript: consecutive generic call signatures with no `;` between them
        (`<K>(k: K): V` on one line, `<K>(k: K): W` on the next) make the grammar read the second
        `<` as "less than" and give up on the rest of the file. A `;` there is valid TypeScript."""
        if self.lang != "typescript":
            return None
        out, prev, changed = list(lines), None, False
        for i, line in enumerate(lines):
            st = line.strip()
            if not st or st.startswith(("//", "/*", "*")):
                continue
            if st.startswith("<") and prev is not None and \
                    not out[prev].rstrip().endswith((";", "{", ",", "(", "[", "<", "|", "&", "=", "=>", ":", "?")):
                out[prev] = out[prev].rstrip() + ";"
                changed = True
            prev = i
        return out if changed else None

    @staticmethod
    def _params(fn: ts.Node) -> str:
        p = _field(fn, "parameters")
        if p is None:
            p = _field(fn, "parameter")
            return f"({_sig(p)})" if p is not None else "()"
        return _sig(p)

    @staticmethod
    def _span(node: ts.Node) -> ts.Node:
        # Include `export` / `const` so the text and line range cover the whole statement.
        p = node
        while p.parent is not None and p.parent.type in ("export_statement", "lexical_declaration", "variable_declaration"):
            p = p.parent
        return p

    def call_info(self, node, current, recv):
        t = node.type
        line = node.start_point.row + 1
        if t == "call_expression":
            fn = _field(node, "function")
            if fn is None:
                return []
            if fn.type == "identifier":
                return [Call(_text(fn), "bare", None, line)]
            if fn.type == "member_expression":
                obj = _field(fn, "object")
                prop = _text(_field(fn, "property"))
                if obj is not None and obj.type == "this":
                    return [Call(prop, "self", None, line)]
                return [Call(prop, "other", _text(obj) if obj is not None and obj.type == "identifier" else None, line)]
        if t == "new_expression":
            c = _field(node, "constructor")
            if c is not None and c.type == "identifier":
                return [Call(_text(c), "ctor", None, line)]
        if t in ("jsx_opening_element", "jsx_self_closing_element"):
            n = _field(node, "name")
            if n is not None:
                if n.type == "identifier" and _text(n)[:1].isupper():
                    return [Call(_text(n), "bare", None, line)]
                if n.type == "member_expression":
                    return [Call(_text(_field(n, "property")), "other", None, line)]
        if t == "arguments":
            return [Call(_text(c), "ref", None, c.start_point.row + 1)
                    for c in node.named_children if c.type == "identifier"]
        if t == "jsx_expression" and node.parent is not None and node.parent.type == "jsx_attribute":
            out = []
            for c in node.named_children:
                if c.type == "identifier":
                    out.append(Call(_text(c), "ref", None, line))
                elif c.type == "member_expression" and _field(c, "object") is not None and _field(c, "object").type == "this":
                    out.append(Call(_text(_field(c, "property")), "self", None, line))
            return out
        return []


# ---------------------------------------------------------------- Go


class GoExtractor(Extractor):
    def def_info(self, node, container):
        if node.type == "function_declaration":
            name = _text(_field(node, "name"))
            return name, None, "function", node, self._sig(node, name), None
        if node.type == "method_declaration":
            name = _text(_field(node, "name"))
            recv = _field(node, "receiver")
            rtype, rvar = None, None
            if recv is not None:
                for p in recv.named_children:
                    if p.type == "parameter_declaration":
                        v = _field(p, "name")
                        rvar = _text(v) if v is not None else None
                        tnode = _field(p, "type")
                        rtype = _strip_generics(_text(tnode).lstrip("*"))
            return name, rtype, "method", node, self._sig(node, name), rvar
        return None

    @staticmethod
    def _sig(node, name):
        res = _field(node, "result")
        return name + _sig(_field(node, "parameters")) + (f" {_sig(res)}" if res is not None else "")

    def call_info(self, node, current, recv):
        if node.type == "call_expression":
            fn = _field(node, "function")
            line = node.start_point.row + 1
            if fn is None:
                return []
            if fn.type == "identifier":
                return [Call(_text(fn), "bare", None, line)]
            if fn.type == "selector_expression":
                op = _field(fn, "operand")
                name = _text(_field(fn, "field"))
                otext = _text(op)
                if recv and otext == recv:
                    return [Call(name, "self", None, line)]
                return [Call(name, "other", otext if op is not None and op.type == "identifier" else None, line)]
        if node.type == "argument_list":
            return [Call(_text(c), "ref", None, c.start_point.row + 1)
                    for c in node.named_children if c.type == "identifier"]
        return []


# ---------------------------------------------------------------- Java


class JavaExtractor(Extractor):
    def container_name(self, node):
        if node.type in ("class_declaration", "interface_declaration", "enum_declaration", "record_declaration"):
            return _text(_field(node, "name"))
        return None

    def def_info(self, node, container):
        if node.type == "method_declaration":
            name = _text(_field(node, "name"))
            return name, container, "method", node, name + _sig(_field(node, "parameters")), None
        if node.type == "constructor_declaration":
            name = _text(_field(node, "name"))
            return name, container, "constructor", node, name + _sig(_field(node, "parameters")), None
        return None

    def call_info(self, node, current, recv):
        line = node.start_point.row + 1
        if node.type == "method_invocation":
            name = _text(_field(node, "name"))
            obj = _field(node, "object")
            if obj is None or obj.type == "this":
                return [Call(name, "self", None, line)]
            return [Call(name, "other", _text(obj) if obj.type == "identifier" else None, line)]
        if node.type == "object_creation_expression":
            t = _field(node, "type")
            return [Call(_strip_generics(_text(t)).split(".")[-1], "ctor", None, line)]
        if node.type == "method_reference":
            parts = [c for c in node.named_children]
            if len(parts) >= 2:
                return [Call(_text(parts[-1]), "ref", _text(parts[0]), line)]
        return []


# ---------------------------------------------------------------- Rust


class RustExtractor(Extractor):
    def container_name(self, node):
        if node.type == "impl_item":
            return _strip_generics(_text(_field(node, "type")))
        if node.type == "trait_item":
            return _text(_field(node, "name"))
        return None

    def def_info(self, node, container):
        if node.type == "function_item":
            name = _text(_field(node, "name"))
            ret = _field(node, "return_type")
            sig = name + _sig(_field(node, "parameters")) + (f" -> {_sig(ret)}" if ret is not None else "")
            return name, container, "method" if container else "function", node, sig, None
        return None

    def call_info(self, node, current, recv):
        if node.type != "call_expression":
            return []
        fn = _field(node, "function")
        line = node.start_point.row + 1
        if fn is not None and fn.type == "generic_function":
            fn = _field(fn, "function")
        if fn is None:
            return []
        if fn.type == "identifier":
            return [Call(_text(fn), "bare", None, line)]
        if fn.type == "field_expression":
            v = _field(fn, "value")
            name = _text(_field(fn, "field"))
            if _text(v) == "self":
                return [Call(name, "self", None, line)]
            return [Call(name, "other", None, line)]
        if fn.type == "scoped_identifier":
            path = _text(_field(fn, "path"))
            name = _text(_field(fn, "name"))
            if path == "Self":
                return [Call(name, "self", None, line)]
            return [Call(name, "other", _strip_generics(path.split("::")[-1]) or None, line)]
        return []


BLOCK_START = re.compile(
    r"^(export|function|class|const|let|var|async|interface|type|abstract|declare|enum|namespace|@|"
    r"def|func|public|private|protected|static|final|impl|fn|pub|struct|trait|mod|describe|it|test)\b"
)


def top_level_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """Split a file at lines that start a top-level declaration (no indentation)."""
    starts = [i for i, l in enumerate(lines) if BLOCK_START.match(l)]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    return [(a, b) for a, b in zip(starts, starts[1:] + [len(lines)])]


EXTRACTORS = {
    "python": PythonExtractor,
    "javascript": JSExtractor,
    "typescript": JSExtractor,
    "tsx": JSExtractor,
    "go": GoExtractor,
    "java": JavaExtractor,
    "rust": RustExtractor,
}


def extract(path: str, src: bytes) -> list[Def]:
    return extract_with_health(path, src)[0]


def extract_with_health(path: str, src: bytes) -> tuple[list[Def], str]:
    """Defs, and how well the file was read: ok, recovered (read block by block) or partial
    (some block still could not be read, so methods in it may be missing)."""
    lang = lang_for(path)
    if lang is None:
        return [], "ok"
    ex = EXTRACTORS[lang](path, lang, src)
    defs = ex.run()
    return defs, ex.health
