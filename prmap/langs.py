"""Find methods and the calls inside them, for each supported language, with tree-sitter.

The output is deliberately language-neutral: a list of Def records, each with the
calls made inside it. Name resolution happens later, in analyze.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

import tree_sitter as ts


@dataclass(eq=False)
class Call:
    name: str
    kind: str  # bare | self | other | ctor | ref
    hint: str | None  # receiver / qualifier text, e.g. "Foo" in Foo.bar() or Foo::bar()
    line: int  # 1-based
    args: int | None = None  # positional arguments passed; None when unknown (spreads, *args)
    kwargs: tuple = ()  # names of keyword / named arguments
    receiver: str | None = None  # `other` in other.f(); None for chains like a.b().f()
    typed_receiver: bool = False  # the receiver's type was read from a declaration
    recv_call: "Call | None" = None  # get_repo() in get_repo().save(): typed by what it returns
    arg_info: list = field(default_factory=list)  # per positional argument, see describe_arg()


@dataclass
class Param:
    name: str
    kind: str  # req | opt | var (*args, ...rest, params) | kwreq | kwopt (keyword-only) | kwvar (**kwargs)
    type_text: str | None = None  # as written: "int", "Func<CancellationToken, ValueTask>", "&mut Self"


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
    call_code: dict[int, str] = field(default_factory=dict)  # line -> code, for top-level calls
    params: list[Param] | None = None  # None when unknown
    typed: bool = True  # do wrong argument counts fail? (not in plain JavaScript)
    private: bool = False  # `private`: callable only from its own class (Java, C#, TypeScript)
    crate_only: bool = False  # Rust without `pub`: callable only inside its own crate
    returns: str | None = None  # the type it returns, when declared or plainly built in a return
    bases: set = field(default_factory=set)  # the container's base classes and interfaces
    var_calls: dict = field(default_factory=dict)  # repo = get_repo(): variable -> the Call it holds

    def code_at(self, line: int) -> str:
        """The source line a call sits on, trimmed."""
        if self.kind == "module":
            text = self.call_code.get(line, "")
        else:
            lines = self.text.split("\n")
            i = line - self.start
            text = lines[i] if 0 <= i < len(lines) else ""
        text = text.strip()
        return text if len(text) <= 160 else text[:159] + "…"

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
    ".cs": "csharp",
}

FAMILY = {"python": "python", "javascript": "js", "typescript": "js", "tsx": "js",
          "go": "go", "java": "java", "rust": "rust", "csharp": "csharp"}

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
    elif lang == "csharp":
        import tree_sitter_c_sharp as m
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
        self.field_types: dict[str, dict[str, str]] = {}  # class -> field -> type
        self._calls_at: dict[tuple, Call] = {}  # (start, end) of a call node -> its Call
        self.bases: dict[str, set] = {}  # class -> what it extends or implements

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

    def _type_receivers(self, d: Def, node: ts.Node):
        """x.f() where x's type is written down (a parameter, a local, a field): f is that type's."""
        types: dict[str, str] = dict(self.field_types.get(d.container or "", {}))
        held: dict[str, tuple] = {}
        _decls(self.lang, node, d.container, types, held)
        d.var_calls = {v: self._calls_at[k] for v, k in held.items() if k in self._calls_at and v not in types}
        for c in d.calls:
            key = getattr(c, "_recv_key", None)
            if key is not None:
                c.recv_call = self._calls_at.get(key)
            info = []
            for a in getattr(c, "_arg_desc", []):
                if a is None:
                    info.append(None)
                elif a[0] == "var":
                    info.append(("type", types[a[1]]) if types.get(a[1]) else ("held", d.var_calls[a[1]]) if a[1] in d.var_calls else None)
                elif a[0] == "new":
                    tn = type_name(a[1], d.container, self.lang)
                    info.append(("type", tn) if tn else None)
                elif a[0] == "call":
                    info.append(("call", self._calls_at.get(a[1])))
                else:
                    info.append(a)
            c.arg_info = info
        if self.lang == "python" and d.container:  # self.repo assigned in __init__
            types.update(self.field_types.get(d.container, {}))
        for c in d.calls:
            if c.kind == "other" and c.receiver and types.get(c.receiver):
                c.hint = types[c.receiver]
                c.typed_receiver = True
        if self.lang == "python" and d.name == "__init__" and d.container:
            mine = {k: v for k, v in types.items() if k.startswith("self.") and v}
            self.field_types.setdefault(d.container, {}).update(mine)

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
            fields: dict[str, str] = {}
            body = node.child_by_field_name("body")
            if body is not None and self.lang in ("java", "csharp", "typescript", "tsx"):
                for member in body.named_children:
                    if member.type in ("field_declaration", "public_field_definition", "property_declaration"):
                        _decls(self.lang, member, cname, fields)
            self.field_types.setdefault(cname, {}).update(
                {k if k.startswith("self.") else k: v for k, v in fields.items() if v})
            for k, v in list(fields.items()):
                if v and not k.startswith("self."):
                    self.field_types[cname].setdefault("self." + k, v)
            self.bases.setdefault(cname, set()).update(class_bases(self.lang, node))
            for child in node.children:
                self._walk(child, scope + [cname], None, None)
            return

        if current is None:
            info = self.def_info(node, scope[-1] if scope else None)
            if info is not None:
                name, container, kind, span, sig, recv_var = info
                # The full path of containers: Outer.Inner.method, TypeAdapters.LONG.read, outer › inner › test.
                outer = scope[:-1] if scope and container == scope[-1] else []
                parts = [*outer, container, name] if container else [name]
                qual = (" › " if kind in ("test", "callback") else ".").join(parts)
                d = Def(
                    self.path, self.lang, self.family, name, container, qual, kind,
                    span.start_point.row + 1, span.end_point.row + 1,
                    "\n".join(self.lines[span.start_point.row: span.end_point.row + 1]), sig,
                )
                d.params = parse_params(self.lang, params_node(node), bool(container) or kind == "constructor")
                d.typed = self.lang != "javascript"
                d.private, d.crate_only = visibility(self.lang, node)
                d.returns = returns_of(self.lang, node, container, kind)
                d.bases = self.bases.setdefault(container, set()) if container else set()
                self.defs.append(d)
                for child in node.children:
                    self._walk(child, scope, d, recv_var)
                self._type_receivers(d, node)
                return

        target = current or self.module
        found = self.call_info(node, target, recv)
        if found:
            for c in found:
                if c.kind != "ref":
                    c.args, c.kwargs, line = call_shape(node)
                    c.line = line or c.line
                    c.receiver = receiver_of(node)
                    self._calls_at[(node.start_byte, node.end_byte)] = c
                    obj = receiver_node(node)
                    obj = _unwrap(obj) if obj is not None else None
                    if obj is not None and obj.type in CALL_NODES:
                        c._recv_key = (obj.start_byte, obj.end_byte)  # a.b().c(): typed once b is known
                    elif obj is not None and obj.type in NEW_NODES and not c.hint:
                        c.hint = type_name(_text(obj.child_by_field_name("constructor") or obj.child_by_field_name("type")),
                                           None, self.lang)
                        c.typed_receiver = bool(c.hint)
                    args = node.child_by_field_name("arguments")
                    c._arg_desc = [describe_arg(a) for a in (args.named_children if args is not None else [])
                                   if a.type not in ("comment", "keyword_argument", "line_comment", "block_comment")
                                   and not (a.type == "argument" and any(x.type == "name_colon" for x in a.children))]
            target.calls.extend(found)
            if current is None:
                for c in found:
                    self.module.call_code.setdefault(c.line, self.lines[c.line - 1] if c.line <= len(self.lines) else "")
        for child in node.children:
            self._walk(child, scope, current, recv)


# ---------------------------------------------------------------- Python


class PythonExtractor(Extractor):
    def container_name(self, node):
        if node.type == "class_definition":
            return _text(_field(node, "name"))
        return None

    def def_info(self, node, container):
        if node.type == "assignment":
            # compute_tax = tax_for: an alias, so calls to the old name still have somewhere to go.
            left, right = _field(node, "left"), _field(node, "right")
            if left is not None and right is not None and left.type == "identifier" \
                    and right.type in ("identifier", "attribute") and node.parent is not None \
                    and node.parent.type == "expression_statement":
                name = _text(left)
                if name.isupper():  # LIMIT = DEFAULT_LIMIT is a constant, not an alias
                    return None
                return name, container, "alias", node.parent, f"{name} = {_text(right)}", None
            return None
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
            # export const createMiddleware = defineMiddleware: still a definition callers can reach.
            if value is not None and value.type in ("identifier", "member_expression") and n is not None \
                    and n.type == "identifier":
                name = _text(n)
                return name, container, "alias", self._span(node), f"{name} = {_text(value)}", None
            # const deny = defineMiddleware(async (c, next) => …), export const Row = memo(() => …)
            if value is not None and value.type == "call_expression" and n is not None and n.type == "identifier":
                fn = self._function_arg(value)
                if fn is not None:
                    name = _text(n)
                    return name, container, "function", self._span(node), name + self._params(fn), None
        if t in JS_FUNC_VALUES and node.parent is not None and node.parent.type == "arguments":
            # app.get('/me/:id', (c) => …) at top level: name it by the call that receives it.
            call = node.parent.parent
            if call is not None and call.type == "call_expression" and \
                    _test_call(call, TEST_GROUP) is None and _test_call(call, TEST_CASE) is None:
                name = self._callback_name(call)
                return name, container, "callback", node, name + self._params(node), None
        if t in ("public_field_definition", "field_definition"):
            value = _field(node, "value")
            n = _field(node, "name") or _field(node, "property")
            if value is not None and value.type in JS_FUNC_VALUES and n is not None:
                name = _text(n)
                return name, container, "method", node, name + self._params(value), None
            if value is not None and value.type == "member_expression" and n is not None and container:
                name = _text(n)
                return name, container, "alias", node, f"{name} = {_text(value)}", None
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
    def _function_arg(call: ts.Node) -> ts.Node | None:
        args = _field(call, "arguments")
        if args is None:
            return None
        return next((a for a in args.named_children if a.type in JS_FUNC_VALUES), None)

    @staticmethod
    def _callback_name(call: ts.Node) -> str:
        callee = re.sub(r"\s+", "", _text(_field(call, "function")))
        if len(callee) > 36:
            callee = "…" + callee[-35:]
        args = _field(call, "arguments")
        first = args.named_children[0] if args is not None and args.named_children else None
        if first is not None and first.type == "string":
            return f"{callee}({_text(first)})"
        return f"{callee}(…)"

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
        has_body = any(c.type == "class_body" for c in node.children)
        if node.type == "enum_constant" and has_body:
            return _text(_field(node, "name"))  # LONG_OR_DOUBLE { Number readNumber(...) {...} }
        if node.type == "object_creation_expression" and has_body:
            # static final TypeAdapter<Number> LONG = new TypeAdapter<Number>() { ... }
            parent = node.parent
            if parent is not None and parent.type == "variable_declarator":
                return _text(_field(parent, "name"))
            return "new " + _strip_generics(_text(_field(node, "type"))).split(".")[-1]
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
            tr = _field(node, "trait")
            name = _strip_generics(_text(_field(node, "type")))
            if tr is not None:
                self.bases.setdefault(name, set()).add(type_name(_text(tr), None) or _text(tr))
            return name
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


# ---------------------------------------------------------------- arguments and parameters

KEYWORD_ARGS = {"keyword_argument"}
SPREADS = {"list_splat", "dictionary_splat", "spread_element", "variadic_argument", "parenthesized_list_splat"}


def call_shape(node: ts.Node) -> tuple[int | None, tuple, int | None]:
    """(positional arguments, keyword argument names, line of the called name) for a call node."""
    args = node.child_by_field_name("arguments")
    fn = node.child_by_field_name("function") or node.child_by_field_name("name")
    line = None
    if fn is not None:
        last = (fn.child_by_field_name("property") or fn.child_by_field_name("attribute")
                or fn.child_by_field_name("field") or fn.child_by_field_name("name") or fn)
        line = last.start_point.row + 1
    if args is None:
        return None, (), line
    if args.type == "generator_expression":
        return 1, (), line
    pos, kw = 0, []
    for a in args.named_children:
        if a.type in ("comment", "line_comment", "block_comment"):
            continue
        if a.type in SPREADS:
            return None, (), line
        if a.type in KEYWORD_ARGS:
            kw.append(_text(a.child_by_field_name("name")))
            continue
        if a.type == "argument":  # C#: `name: value` is a named argument
            nm = next((c for c in a.children if c.type in ("name_colon",)), None)
            if nm is not None:
                kw.append(_text(nm).rstrip(":").strip())
                continue
        pos += 1
    return pos, tuple(kw), line


def receiver_of(node: ts.Node) -> str | None:
    fn = node.child_by_field_name("function")
    if fn is None and node.type == "method_invocation":
        obj = node.child_by_field_name("object")
    elif fn is not None:
        obj = (fn.child_by_field_name("object") or fn.child_by_field_name("operand")
               or fn.child_by_field_name("value") or fn.child_by_field_name("expression"))
    else:
        obj = None
    if obj is None:
        return None
    if obj.type == "identifier":
        return _text(obj)
    if obj.type in ("member_expression", "attribute", "field_expression", "member_access_expression"):
        base = (obj.child_by_field_name("object") or obj.child_by_field_name("value")
                or obj.child_by_field_name("expression"))
        prop = (obj.child_by_field_name("property") or obj.child_by_field_name("attribute")
                or obj.child_by_field_name("field") or obj.child_by_field_name("name"))
        if base is not None and prop is not None and _text(base) in ("self", "this"):
            return "self." + _text(prop)  # self.repo.save(), this.repo.save()
    if obj.type == "field_access":  # Java this.repo
        o, f = obj.child_by_field_name("object"), obj.child_by_field_name("field")
        if o is not None and f is not None and _text(o) == "this":
            return "self." + _text(f)
    return None


# ---------------------------------------------------------------- what type a variable holds

WRAPPERS = {"Optional", "Option", "Box", "Rc", "Arc", "Ref", "RefMut", "Cell", "RefCell", "Promise", "Readonly",
            "Nullable", "Lazy", "Task", "ValueTask"}


def _top_args(inner: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in inner:
        if ch in "<[(":
            depth += 1
        elif ch in ">])":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def type_name(text: str, container: str | None, lang: str | None = None) -> str | None:
    """`&mut Self` -> the container, `Optional[Repo]` -> Repo, `*pkg.Server` -> Server."""
    t = re.sub(r"\b(mut|const|readonly|ref|out|in|dyn|impl)\b|[&*?]", " ", text).strip()
    arity = 0
    while True:
        m = re.match(r"^([\w.:]+)\s*[<\[](.*)[>\]]\s*$", t)
        if not m:
            break
        outer = re.split(r"[.:]+", m.group(1))[-1]
        if outer in WRAPPERS:
            t = _top_args(m.group(2))[0] if m.group(2).strip() else outer
            continue
        arity = len(_top_args(m.group(2)))
        t = m.group(1)
        break
    if lang == "csharp" and arity:
        base = re.split(r"[.:]+", t.split("|")[0].strip())[-1].strip()
        return f"{base}`{arity}" if re.fullmatch(r"[A-Za-z_]\w*", base or "") else None
    t = re.split(r"[.:]+", t.split("|")[0].strip())[-1].strip()
    if t == "Self":
        return container
    return t if re.fullmatch(r"[A-Za-z_]\w*", t or "") else None


def _note_held(lang: str, n: ts.Node, held: dict):
    t = n.type
    if t == "assignment" and lang == "python":
        left = n.child_by_field_name("left")
        k = _held_call(n.child_by_field_name("right"))
        if left is not None and left.type == "identifier" and k:
            held[_text(left)] = k
    elif t == "variable_declarator" and lang in ("javascript", "typescript", "tsx"):
        name = n.child_by_field_name("name")
        k = _held_call(n.child_by_field_name("value"))
        if name is not None and name.type == "identifier" and k:
            held[_text(name)] = k
    elif t == "let_declaration":
        pat = n.child_by_field_name("pattern")
        k = _held_call(n.child_by_field_name("value"))
        if pat is not None and pat.type == "identifier" and k:
            held[_text(pat)] = k
    elif t == "short_var_declaration":
        left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
        if left is not None and right is not None and left.named_children and right.named_children:
            k = _held_call(right.named_children[0])
            if k:
                held[_text(left.named_children[0])] = k  # repo, err := getRepo()
    elif t in ("local_variable_declaration", "variable_declaration") and lang in ("java", "csharp"):
        for d in n.named_children:
            if d.type == "variable_declarator":
                name = d.child_by_field_name("name")
                val = d.child_by_field_name("value") or next((c for c in d.named_children if c.type in CALL_NODES), None)
                k = _held_call(val)
                if name is not None and k:
                    held[_text(name)] = k


def _held_call(value: ts.Node | None) -> tuple | None:
    v = _unwrap(value) if value is not None else None
    return (v.start_byte, v.end_byte) if v is not None and v.type in CALL_NODES else None


def _decls(lang: str, node: ts.Node, container: str | None, out: dict[str, str], held: dict | None = None):
    """Fill `out` with variable -> type from declarations under `node` (parameters, locals, fields).
    Variables assigned straight from a call go into `held` (variable -> call position), to be typed
    by what that call returns."""
    held = {} if held is None else held
    stack = [node]
    while stack:
        n = stack.pop()
        t = n.type
        name = typ = None
        if t in ("assignment", "variable_declarator", "let_declaration", "short_var_declaration",
                 "local_variable_declaration", "variable_declaration"):
            _note_held(lang, n, held)
        if lang == "python":
            if t in ("typed_parameter", "typed_default_parameter"):
                name = next((c for c in n.named_children if c.type == "identifier"), None)
                typ = n.child_by_field_name("type")
            elif t == "assignment":
                left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
                typ = n.child_by_field_name("type")
                if left is not None and typ is None and right is not None and right.type == "call":
                    fn = right.child_by_field_name("function")
                    if fn is not None and fn.type == "identifier" and _text(fn)[:1].isupper():
                        typ = fn
                if left is not None and left.type == "attribute" and _text(left.child_by_field_name("object")) == "self":
                    name = left  # self.repo = Repo()
                    if typ is not None:
                        out["self." + _text(left.child_by_field_name("attribute"))] = type_name(_text(typ), container, lang) or ""
                    name = None
                elif left is not None and left.type == "identifier":
                    name = left
        elif lang in ("javascript", "typescript", "tsx"):
            if t in ("required_parameter", "optional_parameter", "public_field_definition"):
                name = n.child_by_field_name("pattern") or n.child_by_field_name("name")
                ta = n.child_by_field_name("type")
                typ = ta.named_children[0] if ta is not None and ta.named_children else None
            elif t == "variable_declarator":
                name, value = n.child_by_field_name("name"), n.child_by_field_name("value")
                ta = n.child_by_field_name("type")
                if ta is not None and ta.named_children:
                    typ = ta.named_children[0]
                elif value is not None and value.type == "new_expression":
                    typ = value.child_by_field_name("constructor")
        elif lang == "java":
            if t in ("formal_parameter", "local_variable_declaration", "field_declaration"):
                typ = n.child_by_field_name("type")
                if typ is not None and _text(typ) == "var":
                    typ = None
                if t == "formal_parameter":
                    name = n.child_by_field_name("name")
                else:
                    for d in n.named_children:
                        if d.type == "variable_declarator" and typ is not None:
                            key = _text(d.child_by_field_name("name"))
                            out[("self." + key) if t == "field_declaration" else key] = type_name(_text(typ), container, lang) or ""
                            if t == "field_declaration":
                                out.setdefault(key, out["self." + key])
                    typ = None
        elif lang == "csharp":
            if t == "parameter":
                name, typ = n.child_by_field_name("name"), n.child_by_field_name("type")
            elif t == "variable_declaration":
                typ = n.child_by_field_name("type")
                field = n.parent is not None and n.parent.type == "field_declaration"
                for d in n.named_children:
                    if d.type != "variable_declarator":
                        continue
                    key = _text(d.child_by_field_name("name"))
                    tt = typ
                    if typ is not None and typ.type == "implicit_type":  # var x = new Foo()
                        val = next((c for c in d.named_children if c.type == "object_creation_expression"), None)
                        tt = val.child_by_field_name("type") if val is not None else None
                    if tt is not None:
                        out[key] = type_name(_text(tt), container, lang) or ""
                        if field:
                            out["self." + key] = out[key]
                typ = None
            elif t == "property_declaration":
                name, typ = n.child_by_field_name("name"), n.child_by_field_name("type")
        elif lang == "go":
            if t in ("parameter_declaration", "var_spec"):
                typ = n.child_by_field_name("type")
                for c in n.children:
                    if c.type == "identifier" and typ is not None:
                        out[_text(c)] = type_name(_text(typ), container, lang) or ""
                typ = None
            elif t == "short_var_declaration":
                left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
                if left is not None and right is not None and len(left.named_children) == 1 and right.named_children:
                    v = right.named_children[0]
                    if v.type == "unary_expression":
                        v = v.child_by_field_name("operand") or v
                    if v.type == "composite_literal":
                        name, typ = left.named_children[0], v.child_by_field_name("type")
        elif lang == "rust":
            if t in ("parameter", "let_declaration"):
                name = n.child_by_field_name("pattern")
                typ = n.child_by_field_name("type")
                value = n.child_by_field_name("value")
                if typ is None and value is not None and value.type == "call_expression":
                    fn = value.child_by_field_name("function")
                    if fn is not None and fn.type == "scoped_identifier":
                        typ = fn.child_by_field_name("path")  # let r = Router::new()
                if name is not None and name.type != "identifier":
                    name = next((c for c in name.named_children if c.type == "identifier"), None)
        if name is not None and typ is not None:
            tn = type_name(_text(typ), container, lang)
            if tn:
                out[_text(name)] = tn
        stack.extend(n.children)


RETURN_FIELDS = {"python": "return_type", "javascript": "return_type", "typescript": "return_type", "tsx": "return_type",
                 "go": "result", "java": "type", "rust": "return_type", "csharp": "returns"}
CALL_NODES = {"call", "call_expression", "invocation_expression", "method_invocation"}
NEW_NODES = {"new_expression", "object_creation_expression"}
LAMBDAS = {"lambda", "arrow_function", "function_expression", "func_literal", "lambda_expression", "closure_expression"}
TEXT_LITS = {"string", "string_literal", "interpreted_string_literal", "raw_string_literal", "template_string",
             "verbatim_string_literal", "interpolated_string_expression", "concatenated_string", "char_literal",
             "character_literal", "rune_literal"}
NUM_LITS = {"integer", "float", "number", "int_literal", "float_literal", "integer_literal", "decimal_integer_literal",
            "decimal_floating_point_literal", "hex_integer_literal", "real_literal", "imaginary_literal"}
BOOL_LITS = {"true", "false", "boolean_literal"}
NULL_LITS = {"none", "null", "nil", "null_literal", "undefined"}


def returns_of(lang: str, node: ts.Node, container: str | None, kind: str) -> str | None:
    if kind == "constructor":
        return container
    f = RETURN_FIELDS.get(lang)
    rt = node.child_by_field_name(f) if f else None
    if rt is None and node.type == "variable_declarator":
        v = node.child_by_field_name("value")
        rt = v.child_by_field_name("return_type") if v is not None else None
    if rt is not None:
        if rt.type == "type_annotation" and rt.named_children:
            rt = rt.named_children[0]
        if rt.type == "parameter_list":  # Go (Repo, error)
            first = next((c for c in rt.named_children if c.type == "parameter_declaration"), None)
            rt = first.child_by_field_name("type") if first is not None else None
        if rt is not None:
            t = type_name(_text(rt), container, lang)
            return None if t in ("void", "None", "Unit") else t
    # No declared type: look for an obvious `return Repo(...)`, `return new Repo()`, `return &Repo{}`.
    stack = [node.child_by_field_name("body") or node]
    while stack:
        n = stack.pop()
        if n.type in LAMBDAS and n is not node:
            continue
        if n.type == "return_statement" and n.named_children:
            e = n.named_children[0]
            if e.type == "expression_list" and e.named_children:
                e = e.named_children[0]
            if e.type == "unary_expression":
                e = e.child_by_field_name("operand") or e
            if e.type in NEW_NODES:
                return type_name(_text(e.child_by_field_name("constructor") or e.child_by_field_name("type")), container, lang)
            if e.type == "composite_literal":
                return type_name(_text(e.child_by_field_name("type")), container, lang)
            if e.type == "call" and lang == "python":
                fn = e.child_by_field_name("function")
                if fn is not None and fn.type == "identifier" and _text(fn)[:1].isupper():
                    return _text(fn)
        stack.extend(n.children)
    return None


def _unwrap(node: ts.Node) -> ts.Node:
    while node is not None and node.type in ("await_expression", "parenthesized_expression", "await", "try_expression",
                                              "non_null_expression"):
        kids = node.named_children
        if not kids:
            break
        node = kids[-1]
    return node


def receiver_node(node: ts.Node) -> ts.Node | None:
    fn = node.child_by_field_name("function")
    if fn is None and node.type == "method_invocation":
        return node.child_by_field_name("object")
    if fn is None:
        return None
    return (fn.child_by_field_name("object") or fn.child_by_field_name("operand")
            or fn.child_by_field_name("value") or fn.child_by_field_name("expression"))


def _lambda_gives_value(lam: ts.Node) -> bool | None:
    """Does this lambda produce a value? True for `x => 42` or a block with `return expr`, False for a
    block with no `return expr`, None when the body is a call (it may or may not return something)."""
    body = lam.child_by_field_name("body")
    if body is None:
        return None
    if body.type not in ("block", "statement_block"):
        # `x => 42` gives a value; `x => default`, `x => task`, `x => Run()` may be a Task themselves.
        e = _unwrap(body)
        return True if e is not None and e.type in TEXT_LITS | NUM_LITS | BOOL_LITS else None
    stack = list(body.children)
    while stack:
        n = stack.pop()
        if n.type in LAMBDAS or n.type in ("local_function_statement", "function_declaration"):
            continue
        if n.type == "return_statement":
            return bool(n.named_children)
        stack.extend(n.children)
    return False


def _delegate_gives_value(text: str) -> bool | None:
    """Func<…, ValueTask> and Action produce nothing; Func<…, ValueTask<T>> and Func<…, int> produce a value."""
    t = text.strip()
    if re.match(r"^(?:System\.)?Action\b", t):
        return False
    m = re.match(r"^(?:System\.)?Func\s*<(.*)>$", t)
    if m:
        ret = _top_args(m.group(1))[-1].strip()
        if re.fullmatch(r"(?:System\.Threading\.Tasks\.)?(Task|ValueTask)", ret):
            return False
        return True
    return None


def describe_arg(a: ts.Node):
    """What an argument is, as far as the syntax says: ("lit", text|number|bool|null), ("var", name),
    ("type", T) for new T(...), ("lambda", n parameters), ("call", key) or None."""
    if a.type == "argument" and a.named_children:  # C#
        a = a.named_children[-1]
    a = _unwrap(a)
    if a is None:
        return None
    t = a.type
    if t in TEXT_LITS:
        return ("lit", "text")
    if t in NUM_LITS:
        return ("lit", "number")
    if t in BOOL_LITS:
        return ("lit", "bool")
    if t in NULL_LITS:
        return ("lit", "null")
    if t == "identifier":
        return ("var", _text(a))
    if t in NEW_NODES:
        return ("new", _text(a.child_by_field_name("constructor") or a.child_by_field_name("type")))
    if t in LAMBDAS:
        ps = a.child_by_field_name("parameters") or a.child_by_field_name("parameter")
        if ps is None:
            n = 1 if any(c.type in ("implicit_parameter", "identifier") for c in a.children[:3]) else 0
        elif ps.type in ("identifier", "implicit_parameter"):
            n = 1
        else:
            n = len([c for c in ps.named_children if c.type not in ("comment",)])
        return ("lambda", n, _lambda_gives_value(a))
    if t in CALL_NODES:
        return ("call", (a.start_byte, a.end_byte))
    return None


def class_bases(lang: str, node: ts.Node) -> set[str]:
    names: set[str] = set()
    for c in node.children:
        if c.type in ("argument_list", "class_heritage", "superclass", "super_interfaces", "base_list",
                      "extends_clause", "implements_clause", "extends_interfaces"):
            for t in re.findall(r"[A-Za-z_][\w.]*(?:<[^<>]*>)?", _text(c)):
                tn = type_name(t, None, lang)
                if tn and tn not in ("extends", "implements", "object", "Object"):
                    names.add(tn)
    return names


TEXT_T = {"str", "string", "String", "char", "CharSequence", "Text", "rune"}
NUM_T = {"int", "float", "double", "long", "short", "byte", "decimal", "number", "bigint", "complex",
         "i8", "i16", "i32", "i64", "i128", "isize", "u8", "u16", "u32", "u64", "u128", "usize", "f32", "f64",
         "int8", "int16", "int32", "int64", "uint", "uint8", "uint16", "uint32", "uint64", "uintptr",
         "float32", "float64", "Integer", "Long", "Double", "Float", "Short", "Byte", "BigInteger", "BigDecimal",
         "Decimal", "sbyte", "ushort", "ulong", "nint", "nuint"}
BOOL_T = {"bool", "boolean", "Boolean"}


def type_family(t: str | None) -> str | None:
    if t in TEXT_T:
        return "text"
    if t in NUM_T:
        return "number"
    if t in BOOL_T:
        return "bool"
    return None


def delegate_arity(text: str) -> int | None:
    """How many parameters a function-typed parameter takes: Func<A, R>, Action<A>, Callable[[A], R],
    (a: A) => R, impl Fn(A) -> R, func(a int) error."""
    t = text.strip()
    m = re.match(r"^(?:System\.)?(Func|Action)\s*(?:<(.*)>)?$", t)
    if m:
        args = _top_args(m.group(2)) if m.group(2) else []
        return len(args) - 1 if m.group(1) == "Func" else len(args)
    m = re.match(r"^(?:typing\.)?Callable\[\s*\[(.*?)\]\s*,", t)
    if m:
        return len(_top_args(m.group(1)))
    m = re.match(r"^\((.*)\)\s*=>", t)
    if m:
        return len(_top_args(m.group(1)))
    m = re.search(r"\b(?:Fn|FnMut|FnOnce)\((.*?)\)", t)
    if m:
        return len(_top_args(m.group(1)))
    m = re.match(r"^func\s*\((.*?)\)", t)
    if m:
        return len(_top_args(m.group(1)))
    return None


def arg_compat(info, param: Param, lang: str, classes: set, ancestors) -> bool | None:
    """Can this argument go into this parameter? True, False, or None when the syntax cannot tell.
    `classes` are the repo's class names; `ancestors(T)` gives T's bases, transitively."""
    if info is None or not param.type_text:
        return None
    raw = param.type_text
    if "|" in raw or raw.startswith(("Union", "Any", "any", "object", "Object", "unknown", "dynamic", "interface{}")):
        return None
    pt = type_name(raw, None, lang)
    if not pt:
        return None
    pfam = type_family(pt)
    kind = info[0]
    if kind == "lit":
        fam = info[1]
        if fam == "null":
            return None
        if pfam:
            return fam == pfam or (lang == "python" and fam == "bool" and pfam == "number")
        return False if pt in classes else None
    if kind == "type":
        at = info[1]
        afam = type_family(at)
        if afam or pfam:
            if afam and pfam:
                return afam == pfam
            other = pt if afam else at
            return False if other in classes else None
        if at == pt or pt in ancestors(at):
            return True
        if at in classes and pt in classes and lang not in ("go", "rust", "javascript"):
            return False
        return None
    if kind == "lambda":
        n = delegate_arity(raw)
        if n is not None and n != info[1]:
            return False
        gives, wants = (info[2] if len(info) > 2 else None), _delegate_gives_value(raw)
        if gives is not None and wants is not None and gives != wants:
            return False
        return True if n is not None else None
    return None


def describe_for_reason(info) -> str:
    if info[0] == "lit":
        return {"text": "a string", "number": "a number", "bool": "true or false"}.get(info[1], "a value")
    if info[0] == "type":
        return f"a {info[1].split('`')[0]}"
    if info[0] == "lambda":
        return f"a function of {info[1]} parameter{'s' if info[1] != 1 else ''}"
    return "a value"


def params_node(node: ts.Node) -> ts.Node | None:
    p = node.child_by_field_name("parameters")
    if p is not None:
        return p
    value = node.child_by_field_name("value")  # const f = (a) => …, class fields, pairs
    if value is not None:
        return value.child_by_field_name("parameters") or value.child_by_field_name("parameter")
    if node.type == "variable_declarator":  # const x = wrap((a) => …)
        v = node.child_by_field_name("value")
        if v is not None and v.type == "call_expression":
            a = JSExtractor._function_arg(v)
            if a is not None:
                return a.child_by_field_name("parameters") or a.child_by_field_name("parameter")
    return node.child_by_field_name("parameter")


_pending_type: list = [None, 0]


def _set_types(out: list, before: int, ttext: str | None, _step: bool = False):
    # Give the parameters added for the previous child its type text, then remember this child's.
    prev_text, prev_before = _pending_type
    for p in out[prev_before:]:
        if p.type_text is None:
            p.type_text = prev_text
    _pending_type[0], _pending_type[1] = ttext, before


def parse_params(lang: str, node: ts.Node | None, method: bool) -> list[Param] | None:
    _pending_type[0], _pending_type[1] = None, 0
    result = _parse_params(lang, node, method)
    if result is not None:
        _set_types(result, len(result), None)
    return result


def _parse_params(lang: str, node: ts.Node | None, method: bool) -> list[Param] | None:
    if node is None:
        return None
    if node.type == "identifier":  # x => …
        return [Param(_text(node), "req")]
    out: list[Param] = []
    kw_only = False
    kids = [c for c in node.named_children if c.type not in ("comment", "line_comment", "block_comment")]
    for i, c in enumerate(kids):
        before = len(out)
        tnode = c.child_by_field_name("type")
        if tnode is not None and tnode.type == "type_annotation" and tnode.named_children:
            tnode = tnode.named_children[0]
        ttext = _text(tnode) if tnode is not None else None
        _set_types(out, before, ttext, _step=True)
        t = c.type
        name = _text(c.child_by_field_name("name") or c.child_by_field_name("pattern") or c)
        name = re.sub(r"^[*.]+", "", name.split(":")[0].split("=")[0].strip())
        if " " in name:  # Java `String... more`: the name is the last word
            name = name.split()[-1].lstrip(".")
        if lang == "python":
            if t == "keyword_separator":
                kw_only = True
                continue
            if t == "positional_separator":
                continue
            if t in ("list_splat_pattern",) or (t == "typed_parameter" and any(x.type == "list_splat_pattern" for x in c.children)):
                out.append(Param(name, "var"))
                kw_only = True
                continue
            if t == "dictionary_splat_pattern" or (t == "typed_parameter" and any(x.type == "dictionary_splat_pattern" for x in c.children)):
                out.append(Param(name, "kwvar"))
                continue
            if t == "typed_parameter":
                name = _text(next((x for x in c.named_children if x.type == "identifier"), c))
            opt = t in ("default_parameter", "typed_default_parameter")
            if method and not out and i == 0 and name in ("self", "cls"):
                continue
            out.append(Param(name, ("kwopt" if opt else "kwreq") if kw_only else ("opt" if opt else "req")))
        elif lang in ("javascript", "typescript", "tsx"):
            if t == "rest_pattern" or any(x.type == "rest_pattern" for x in c.children):
                out.append(Param(name, "var"))
            elif t == "required_parameter" and _text(c.child_by_field_name("pattern")) == "this":
                continue
            elif t in ("optional_parameter", "assignment_pattern") or c.child_by_field_name("value") is not None:
                out.append(Param(name, "opt"))
            else:
                out.append(Param(name, "req"))
        elif lang == "go":
            if t == "variadic_parameter_declaration":
                out.append(Param(name, "var"))
            elif t == "parameter_declaration":
                names = [x for x in c.children if c.field_name_for_child(c.children.index(x)) == "name"]
                for n in names or [c]:
                    out.append(Param(_text(n), "req"))
        elif lang == "java":
            if t == "spread_parameter":
                out.append(Param(name, "var"))
            elif t == "formal_parameter":
                out.append(Param(name, "req"))
        elif lang == "rust":
            if t == "parameter":
                out.append(Param(_text(c.child_by_field_name("pattern")), "req"))
        elif lang == "csharp":
            if t == "parameter":
                mods = {_text(m) for m in c.children if m.type == "modifier"}
                if "this" in mods:  # extension method receiver
                    continue
                if "params" in mods:
                    out.append(Param(name, "var"))
                    continue
                nm = c.child_by_field_name("name")
                after = [x for x in c.named_children if nm is not None and x.start_byte > nm.end_byte]
                out.append(Param(name, "opt" if after else "req"))
            elif t == "identifier" and i > 0 and kids[i - 1].type == "array_type":
                out.append(Param(name, "var"))  # `params int[] ids` parses as array_type + identifier
    return out


def visibility(lang: str, node: ts.Node) -> tuple[bool, bool]:
    """(private to its class, private to its crate) from the declaration's modifiers."""
    if lang == "rust":
        vis = next((c for c in node.children if c.type == "visibility_modifier"), None)
        return False, vis is None or _text(vis).replace(" ", "") != "pub"
    if lang in ("java", "csharp"):
        mods = [c for c in node.children if c.type in ("modifiers", "modifier")]
        words = {w for m in mods for w in _text(m).split()}
        return "private" in words, False
    if lang in ("typescript", "tsx"):
        acc = next((c for c in node.children if c.type == "accessibility_modifier"), None)
        return acc is not None and _text(acc) == "private", False
    return False, False


def fit(params: list[Param] | None, call: Call, drop_receiver: bool = False, compat=None) -> tuple[bool | None, str]:
    """Would this call be accepted by these parameters? (True, ""), (False, why) or (None, "").
    With `compat(info, param)`, the argument types are checked as well as their number."""
    if params is None or call.args is None:
        return None, ""
    pos = call.args - (1 if drop_receiver else 0)
    slots = [p for p in params if p.kind in ("req", "opt")]
    variadic = any(p.kind == "var" for p in params)
    any_kw = any(p.kind == "kwvar" for p in params)
    names = {p.name for p in params}
    if pos > len(slots) and not variadic:
        return False, f"passes {pos} argument{'s' if pos != 1 else ''}, the signature takes {len(slots)}"
    covered = {p.name for p in slots[:pos]} | set(call.kwargs)
    missing = [p.name for p in params if p.kind in ("req", "kwreq") and p.name not in covered]
    if missing:
        return False, "leaves out " + ", ".join(missing)
    unknown = [k for k in call.kwargs if k not in names and not any_kw]
    if unknown:
        return False, "passes " + ", ".join(f"{k}=" for k in unknown) + ", which the signature does not have"
    if compat is not None:
        infos = call.arg_info[1:] if drop_receiver else call.arg_info
        for info, p in zip(infos, slots):
            if compat(info, p) is False:
                return False, f"passes {describe_for_reason(info)} as {p.name}, which takes {p.type_text}"
    return True, ""


# ---------------------------------------------------------------- syntax colouring

WHOLE = {  # nodes coloured as one span, without looking inside
    "comment": "cm", "line_comment": "cm", "block_comment": "cm",
    "string": "st", "template_string": "st", "interpreted_string_literal": "st", "raw_string_literal": "st",
    "string_literal": "st", "char_literal": "st", "character_literal": "st", "rune_literal": "st",
    "text_block": "st", "regex": "st", "concatenated_string": "st",
    "verbatim_string_literal": "st", "interpolated_string_expression": "st", "raw_string_literal_cs": "st",
}
LEAF = {
    "integer": "nu", "float": "nu", "number": "nu", "int_literal": "nu", "float_literal": "nu",
    "imaginary_literal": "nu", "integer_literal": "nu", "decimal_integer_literal": "nu",
    "decimal_floating_point_literal": "nu", "hex_integer_literal": "nu",
    "true": "nu", "false": "nu", "none": "nu", "null": "nu", "undefined": "nu", "nil": "nu",
    "null_literal": "nu", "boolean_literal": "nu", "iota": "nu",
    "type_identifier": "ty", "primitive_type": "ty", "predefined_type": "ty",
    "integral_type": "ty", "floating_point_type": "ty", "boolean_type": "ty", "void_type": "ty",
    "real_literal": "nu", "implicit_type": "kw",
    "self": "kw", "this": "kw", "super": "kw",
}
DEF_PARENTS = {"function_definition", "function_declaration", "method_definition", "method_declaration",
               "local_function_statement", "property_declaration",
               "function_item", "constructor_declaration", "generator_function_declaration", "class_definition",
               "class_declaration"}
CALLS = {"call", "call_expression", "method_invocation", "invocation_expression"}
MEMBERS = {"attribute", "member_expression", "selector_expression", "field_expression", "member_access_expression"}


def _leaf_class(node: ts.Node) -> str | None:
    t = node.type
    if t in LEAF:
        return LEAF[t]
    if not node.is_named:
        return "kw" if t.isalpha() and len(t) > 1 else None
    if t in ("identifier", "property_identifier", "field_identifier", "private_property_identifier"):
        parent = node.parent
        if parent is None:
            return None
        if node.text in (b"self", b"cls"):
            return "kw"
        if parent.type in DEF_PARENTS and parent.child_by_field_name("name") == node:
            return "fn"
        if parent.type in CALLS and parent.child_by_field_name("function") == node:
            return "fn"
        if parent.type == "method_invocation" and parent.child_by_field_name("name") == node:
            return "fn"
        if parent.type in MEMBERS and parent.children and parent.children[-1] == node and \
                parent.parent is not None and parent.parent.type in CALLS and \
                parent.parent.child_by_field_name("function") == parent:
            return "fn"
    return None


def highlight(path: str, src: bytes) -> dict[int, list[list]]:
    """Colour classes for each line: {line: [[start, end, class], ...]}, columns in characters."""
    lang = lang_for(path)
    if lang is None:
        return {}
    tree = parser(lang).parse(src)
    raw = src.split(b"\n")
    out: dict[int, list[list]] = {}

    def col(row: int, byte: int) -> int:
        line = raw[row] if row < len(raw) else b""
        return byte if line.isascii() else len(line[:byte].decode("utf-8", "replace"))

    def emit(node: ts.Node, cls: str):
        (r0, c0), (r1, c1) = node.start_point, node.end_point
        for r in range(r0, r1 + 1):
            a = c0 if r == r0 else 0
            b = c1 if r == r1 else len(raw[r]) if r < len(raw) else 0
            if b > a:
                out.setdefault(r + 1, []).append([col(r, a), col(r, b), cls])

    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type in WHOLE:
            emit(n, WHOLE[n.type])
            continue
        if n.child_count == 0:
            cls = _leaf_class(n)
            if cls:
                emit(n, cls)
            continue
        stack.extend(n.children)
    for spans in out.values():
        spans.sort()
    return out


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


# ---------------------------------------------------------------- C#


class CSharpExtractor(Extractor):
    CONTAINERS = ("class_declaration", "struct_declaration", "interface_declaration", "record_declaration",
                  "record_struct_declaration")

    def container_name(self, node):
        if node.type in self.CONTAINERS:
            name = _text(_field(node, "name"))
            tp = next((c for c in node.children if c.type == "type_parameter_list"), None)
            # ResiliencePipeline and ResiliencePipeline<T> are two classes; .NET writes the second `1.
            return f"{name}`{len(tp.named_children)}" if tp is not None else name
        return None

    def def_info(self, node, container):
        t = node.type
        if t == "method_declaration":
            name = _text(_field(node, "name"))
            return name, container, "method", node, name + _sig(_field(node, "parameters")), None
        if t == "constructor_declaration":
            name = _text(_field(node, "name"))
            return name, container, "constructor", node, name + _sig(_field(node, "parameters")), None
        if t == "property_declaration" and container:
            # Only properties with code in them (get/set bodies or `=> expr`), not auto-properties.
            has_code = any(c.type == "arrow_expression_clause" for c in node.children) or any(
                a.child_by_field_name("body") is not None
                for c in node.children if c.type == "accessor_list" for a in c.named_children)
            if has_code:
                name = _text(_field(node, "name"))
                return name, container, "property", node, f"{name} {{ … }}", None
        return None

    @staticmethod
    def _plain(n: ts.Node | None) -> str:
        if n is not None and n.type == "generic_name":
            n = next((c for c in n.named_children if c.type == "identifier"), n)
        return _text(n)

    def call_info(self, node, current, recv):
        t = node.type
        line = node.start_point.row + 1
        if t == "invocation_expression":
            fn = _field(node, "function")
            if fn is None:
                return []
            if fn.type in ("identifier", "generic_name"):
                # A bare call in C# is this.Method() or a static method of the same class.
                return [Call(self._plain(fn), "self", None, line)]
            if fn.type == "member_access_expression":
                obj = _field(fn, "expression")
                name = self._plain(_field(fn, "name"))
                if obj is not None and obj.type == "this":
                    return [Call(name, "self", None, line)]
                hint = _text(obj) if obj is not None and obj.type == "identifier" else None
                return [Call(name, "other", hint, line)]
        if t == "object_creation_expression":
            typ = _field(node, "type")
            name = _strip_generics(self._plain(typ) if typ is not None and typ.type == "generic_name" else _text(typ))
            return [Call(name.split(".")[-1], "ctor", None, line)]
        if t == "argument" and node.named_children and node.named_children[0].type == "identifier" \
                and len(node.named_children) == 1:
            c = node.named_children[0]
            return [Call(_text(c), "ref", None, line)]
        return []


EXTRACTORS = {
    "python": PythonExtractor,
    "javascript": JSExtractor,
    "typescript": JSExtractor,
    "tsx": JSExtractor,
    "go": GoExtractor,
    "java": JavaExtractor,
    "rust": RustExtractor,
    "csharp": CSharpExtractor,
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
