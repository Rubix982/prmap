"""Find methods and the calls inside them, for each supported language, with tree-sitter.

The output is deliberately language-neutral: a list of Def records, each with the
calls made inside it. Name resolution happens later, in analyze.py.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import time
from dataclasses import dataclass, field
from functools import lru_cache

import tree_sitter as ts

from .model import Call, Def, Param  # noqa: F401 (re-exported)
from .java import JavaNames, plain
from .syntax import (args_node, java_goal, java_base_types, inner_scopes, pattern_names, _member_parts, CALL_NODES, FUNCTION_NODES, JS_FUNC_VALUES, LAMBDAS, SCOPE_DECLS, READING, SELF_WORDS, _ancestors, _decls, _field,  # noqa: F401
                     _sig, _strip_generics, _text, _unwrap, arg_compat, call_shape, call_type_args, class_bases,
                     describe_arg, expr_of, owner_expr, fit, cs_made, cs_matched, js_function_arg, js_returns, marks_of, modifiers_of, params_node, parse_params,
                     receiver_node, receiver_of, returns_of, declared_return, type_params_of, visibility,
                     _lambda_param_names, _lambda_param_types)
from .typetext import args_of, clean, type_name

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


PARSE_SECONDS = 5.0  # a normal file parses in milliseconds; a crafted one can take minutes


class ParseTimeout(Exception):
    pass


def parse(lang: str, src: bytes, seconds: float = PARSE_SECONDS) -> ts.Tree:
    """Parse with a time limit. Tree-sitter's time grows faster than the size on some crafted input
    (thousands of comment lines after an indented block), so a hostile PR could stall the run."""
    start = time.monotonic()
    try:
        # Small pieces: reading a node's text later goes through this too, and copies one each time.
        return parser(lang).parse(lambda b, _pt: src[b:b + 1024],
                                  progress_callback=lambda *_: time.monotonic() - start > seconds)
    except ValueError:
        if time.monotonic() - start > seconds:
            raise ParseTimeout(f"parsing took over {seconds:.0f}s") from None
        raise


@dataclass
class FileTypes:
    """What one file says about types, beyond its methods: read by analyze.py into a repo-wide index."""
    members: dict = field(default_factory=dict)  # class -> member -> type text (fields, properties, constants)
    field_exprs: dict = field(default_factory=dict)  # Python: class -> field -> [(what it is given, the method)]
    class_tparams: dict = field(default_factory=dict)  # class -> its type parameters, in order
    globals: dict = field(default_factory=dict)  # module-level variable -> expression (see Extractor._bind)
    aliases: dict = field(default_factory=dict)  # named function types: name -> (type parameters, text)
    typevars: dict = field(default_factory=dict)  # Python: T = TypeVar("T", bound=X) -> X or None
    records: dict = field(default_factory=dict)  # Java: record -> the types of its components
    base_texts: dict = field(default_factory=dict)  # Java: class -> what it extends and implements, as written
    bases: dict = field(default_factory=dict)  # class -> bases found outside methods (Go embedded structs)
    interfaces: set = field(default_factory=set)  # interfaces and traits declared here
    variance: dict = field(default_factory=dict)  # class -> one letter per type parameter: o, i or n
    conversions: list = field(default_factory=list)  # C# implicit operators: (from type, to type)
    iface_methods: dict = field(default_factory=dict)  # Go interface -> (its method names, embedded interfaces)
    homes: set = field(default_factory=set)  # JavaScript, Rust: the classes, structs, enums and traits declared here
    lists: dict = field(default_factory=dict)  # Go: a named slice or map -> what it is
    trait_gives: dict = field(default_factory=dict)  # Rust: (trait, method without a body) -> what it returns
    quals: set = field(default_factory=set)  # the classes written here, with the ones around them: Outer.Inner
    mods: set = field(default_factory=set)  # Rust: the modules written inside this file
    shapes: dict = field(default_factory=dict)  # TypeScript: interface or alias -> ([(type parameter, default)], text)
    module: "Def | None" = None  # owns the calls in module-level expressions


class Extractor:
    """Walks one file. Subclass hooks decide what is a container, a def and a call."""

    def __init__(self, path: str, lang: str, src: bytes):
        self.path, self.lang, self.src = path, lang, src
        self.family = FAMILY[lang]
        self.defs: list[Def] = []
        self.module = Def(path, lang, self.family, "(top level)", None, "(top level)", "module",
                          1, src.count(b"\n") + 1, "", "")
        self.lines = src.decode("utf-8", "replace").split("\n")
        self.field_types: dict[str, dict[str, str]] = {}  # class -> field (and self.field) -> type text
        self._calls_at: dict[tuple, Call] = {}  # (start, end) of a call node -> its Call
        self.bases: dict[str, set] = {}  # class -> what it extends or implements
        self.types = FileTypes(module=self.module)
        self._gtypes: dict[str, str] = {}
        self._gheld: dict = {}
        self._scoped: dict = {}
        self._made_fields: dict = {}  # Python (class, self.field) -> what __init__ gives it, where no type is written
        self._late_fields: dict = {}  # Python class -> self.field set outside __init__ -> the types it is given
        self._tv_variance: dict = {}  # Python TypeVar -> o, i or n
        self.base_order: dict = {}  # class -> its bases as written, the parent class first
        self._block_decls: dict = {}  # block position -> declarations in it (see _outer_scope)
        self._stack: list[tuple] = []  # JavaScript, Rust: the scopes around the node being walked, see _binding
        self._inside = 10 ** 6  # how many of them are around the method being walked, not in it
        self.class_marks: dict[str, list[str]] = {}  # class -> its annotations / attributes / decorators
        self._cbounds: dict[str, dict] = {}  # class -> its type parameters and their bounds

    # ---- per-language hooks
    def container_name(self, node: ts.Node) -> str | None:
        return None

    def def_info(self, node: ts.Node, container: str | None):
        """Return (name, container, kind, span_node, signature) or None."""
        return None

    def call_info(self, node: ts.Node, current: Def, receiver_var: str | None) -> list[Call]:
        return []

    def readable(self, src: bytes) -> bytes:
        """The file as the grammar should see it, byte for byte in the same places."""
        return src

    def scope_names(self, node: ts.Node) -> dict[str, int] | None:
        """If `node` opens a scope: the names declared in it -> the byte they are visible from."""
        return None

    def _binding(self, name: str, at: int) -> tuple[int, bool] | None:
        """The innermost scope around the current node that declares `name`: (its id, is it inside the current
        method?). None when the name comes from an import, or from nowhere in this file."""
        for i in range(len(self._stack) - 1, -1, -1):
            sid, names = self._stack[i]
            if names.get(name, 1 << 60) <= at:
                return sid, i >= self._inside
        return None

    def repair(self, lines: list[str]) -> list[str] | None:
        """A same-length copy of the lines that a grammar bug will not trip on, or None."""
        return None

    def other_reading(self):
        """C#: add what only the unread branch of an #if holds."""

    def getset(self, node: ts.Node) -> str | None:
        return None

    # ---- types
    def _bind(self, e, d: Def, types: dict, held: dict, seen: tuple = (), at: int = -1):
        """Turn an expression from expr_of() into one that no longer needs this function's scope:
        variables become their written type, or what they were bound to; calls become Call records;
        a lambda's parameter becomes ("lparam", call, argument, position), typed later by that call.
        Left over: ("name", x) for a name from outside (a module variable, a class, an import),
        ("member", e, name), ("index", e), ("iter", e), ("await", e), ("tuple", ...), ("call", Call) and
        ("type", text). `at` is where the expression sits, so a lambda parameter is found only in its lambda."""
        if e is None or len(seen) > 8:
            return None
        k = e[0]
        if k == "type":
            t = clean(e[1])
            return ("type", t) if t else None
        if k == "self":
            return ("type", d.container) if d.container else None
        if k == "var":
            n = e[1]
            if n in SELF_WORDS and (n == "this" or self.lang not in ("java", "csharp")) and self.lang != "go":
                return ("type", d.container) if d.container else None
            inner = [(e0 - s0, x) for s0, e0, x in self._scoped.get(n, ()) if s0 <= at < e0]
            if inner:
                what = min(inner, key=lambda t: t[0])[1]  # the innermost lambda that has it as a parameter
                if what is not None and what[0] == "raw":  # declared in a function inside this one
                    here = (n, min(inner, key=lambda t: t[0])[0])
                    if self.family not in ("js", "rust", "csharp"):
                        here = n
                    start = min((s0 for s0, e0, x in self._scoped[n] if s0 <= at < e0 and x is what), default=at)
                    # `let m = m.unwrap()`: the m on the right is the one before it
                    return self._bind(what[1], d, types, held, seen + (here,), start - 1 if here != n else at) \
                        if here not in seen else None
                return what
            if types.get(n):
                return ("type", types[n])
            if n in held and n not in seen:
                return self._bind(held[n], d, types, held, seen + (n,), at)
            if n in d.locals and d.kind != "module":
                return None  # a local we know nothing about
            return ("name", n)
        if k == "member":
            base, name = e[1], e[2]
            if base is not None and (base[0] == "self" or (base[0] == "var" and base[1] in SELF_WORDS
                                                            and (base[1] == "this" or self.lang not in ("java", "csharp"))
                                                            and self.lang != "go")):
                key = "self." + name
                if types.get(key):
                    return ("type", types[key])
                if key in held and key not in seen:
                    return self._bind(held[key], d, types, held, seen + (key,), at)
                return ("member", ("type", d.container), name) if d.container else None
            b = self._bind(base, d, types, held, seen, at)
            return ("member", b, name) if b else None
        if k == "arith":
            return ("arith", e[1], *[self._bind(x, d, types, held, seen, at) if x else None for x in e[2:]])
        if k == "mref":
            return ("mref", self._bind(e[1], d, types, held, seen, at) if e[1] else None, e[2])
        if k == "variant":  # what an enum's variant holds: (value matched, enum named, "Json(0)")
            of = d.container if e[2] == "Self" else e[2]
            return ("variant", self._bind(e[1], d, types, held, seen, at) if e[1] and not of else None, of, e[3])
        if k in ("errof", "index", "iter", "await", "enter", "recv", "item", "dparam", "fparam", "fret", "wrap", "arrayof"):
            b = self._bind(e[1], d, types, held, seen, at)
            return (k, b, *e[2:]) if b else None
        if k == "at":  # read where it stands, among the names a match arm gives
            return self._bind(e[2], d, types, held, seen, e[1])
        if k in ("each", "or"):
            parts = [self._bind(x, d, types, held, seen, at) for x in e[1]]
            return (k, parts) if None not in parts else None
        if k == "tuple":
            return ("tuple", [(n, self._bind(x, d, types, held, seen, at)) for n, x in e[1]])
        if k == "call":
            c = self._calls_at.get(e[1])
            return ("call", c) if c is not None else None
        if k == "argof":  # what the called method takes there
            c = self._calls_at.get(e[1])
            return ("argof", c, e[2]) if c is not None else None
        return None

    def _outer_scope(self, node: ts.Node) -> tuple[dict, dict]:
        """Typed declarations in the blocks around `node` that sit inside a function (a describe callback,
        an outer function), nearest first. Cached per block."""
        types: dict = {}
        held: dict = {}
        p = node.parent
        while p is not None and p.parent is not None:
            if p.type in ("statement_block", "block", "compound_statement"):
                key = (p.start_byte, p.end_byte)
                if key not in self._block_decls:
                    t, h = {}, {}
                    if any(a.type in FUNCTION_NODES for a in _ancestors(p)):
                        for st in p.named_children:
                            if st.type in SCOPE_DECLS:
                                _decls(self.lang, st, None, t, h, set(), shallow=True)
                    self._block_decls[key] = (t, h)
                t, h = self._block_decls[key]
                for k, v in t.items():
                    types.setdefault(k, v)
                for k, v in h.items():
                    held.setdefault(k, v)
            p = p.parent
        return types, held

    def _lambda_scopes(self, d: Def, calls: list):
        """Lambda parameters, each visible only inside its own lambda: name -> [(start, end, what it is)]."""
        self._scoped = {}
        for c in calls:
            for i, s0, e0, pnames, ptypes in getattr(c, "_lambdas", ()):
                for j, nm in enumerate(pnames):
                    what = ("type", ptypes[j]) if j < len(ptypes) and ptypes[j] else ("lparam", c, i, j)
                    self._scoped.setdefault(nm, []).append((s0, e0, what))
                    d.locals.add(nm)

    def _add_inner_scopes(self, node: ts.Node):
        for s0, e0, own in inner_scopes(self.lang, node):
            for nm, e in own.items():
                have = self._scoped.setdefault(nm, [])
                if not any(x[0] == s0 for x in have):  # a lambda passed to a call is already there
                    have.append((s0, e0, ("raw", e) if e else None))

    def _bind_calls(self, d: Def, calls: list, types: dict, held: dict):
        """Type each call's receiver, arguments and callee as far as this scope says."""
        if d.container:
            parents = self.base_order.get(d.container, [])
            for c in calls:
                if getattr(c, "_super", False) and (parents or getattr(c, "_super_of", None)):
                    up = getattr(c, "_super_of", None) or parents[0]
                    c.hint, c.typed_receiver, c.recv_type = up, True, up
        for c in calls:
            pos = getattr(c, "_pos", -1)
            new = getattr(c, "_new_raw", None)
            if new is not None:
                whole = self._calls_at.get(new[1]) if new[0] == "aparam" else None
                c._new_of = ("aparam", whole, new[2]) if whole is not None else \
                    self._bind(new, d, types, held, at=pos) if new[0] != "aparam" else None
            raw = getattr(c, "_recv_raw", None)
            if raw is not None and (c.kind == "other" or c.value) and not c.typed_receiver:
                b = self._bind(raw, d, types, held, at=pos)
                if b is not None and b[0] == "type":
                    c.recv_type = b[1]
                    tn = type_name(b[1], d.container, self.lang)
                    if tn:
                        c.hint, c.typed_receiver = tn, True
                elif b is not None:
                    c.recv_expr = b  # typed in analyze.py, with what other files say
            if c.plain and c.name in d.locals and self.lang != "java":  # f() where f is a local or parameter: what it gives back
                c.callee = self._bind(("var", c.name), d, types, held, at=pos)
            if self.lang == "java":
                goal = getattr(c, "_goal_raw", None)
                c._in, c._goal = d, self._bind(goal, d, types, held, at=pos) if goal is not None else None
            info = []
            for k, a in enumerate(getattr(c, "_arg_desc", [])):
                apos = c._arg_pos[k] if k < len(getattr(c, "_arg_pos", [])) else pos
                if a is not None and a[0] == "expr":
                    b = self._bind(a[1], d, types, held, at=apos)
                    info.append(("type", b[1]) if b is not None and b[0] == "type" else ("expr", b) if b else None)
                    if b is not None and b[0] == "call" and self.lang == "java":
                        b[1]._into = (c, k)  # sorted(comparing(r -> r.name())): what sorted takes says what r is
                elif a is not None and a[0] == "lambda" and a[3].get("rets"):
                    extra = dict(a[3])
                    extra["rets"] = [self._bind(r, d, types, held, at=apos + 1) for r in extra["rets"]]
                    info.append(("lambda", a[1], a[2], extra))
                else:
                    info.append(a)
            c.arg_info = info

    def _type_receivers(self, d: Def, node: ts.Node):
        """x.f() where x's type is written down (a parameter, a local, a field): f is that type's.
        What cannot be typed here (chains, values from calls, lambda parameters) is kept as an
        expression for analyze.py."""
        types: dict[str, str] = dict(self.field_types.get(d.container or "", {}))
        held: dict = {}
        names: set = set()
        _decls(self.lang, node, d.container, types, held, names)
        for p in d.params or [] if self.lang == "java" else ():  # String... names is a String[] inside
            if p.kind == "var" and p.type_text:
                types[p.name] = p.type_text
        for p in d.params or [] if self.lang == "csharp" else ():  # params object[] args: no node of its own
            if p.kind == "var" and p.type_text:
                types.setdefault(p.name, p.type_text)
                names.add(p.name)
        d.locals = names | {p.name for p in d.params or []}
        if self.lang == "csharp":  # params object[] values: the grammar has no parameter node for it
            for p in d.params or []:
                if p.kind == "var" and p.type_text:
                    types.setdefault(p.name, clean(p.type_text) or "")
        # A nested function (a test's `it` callback) also sees what the functions around it declare:
        # `let one: Hono` in the describe block types `one.route()` inside each test. Its own win.
        outer_types, outer_held = self._outer_scope(node)
        for k, v in outer_types.items():
            if k not in d.locals:
                types.setdefault(k, v)
        for k, v in outer_held.items():
            if k not in d.locals:
                held.setdefault(k, v)
        d.var_types = {k: v for k, v in types.items() if not k.startswith("self.") and v}
        self._lambda_scopes(d, d.calls)
        self._add_inner_scopes(node)
        self._bind_calls(d, d.calls, types, held)
        if self.family == "js" and not d.returns and d.kind not in ("constructor", "test", "callback"):
            d.gives = [self._bind(e, d, types, held, at=pos) if e else None for e, pos in js_returns(node)]
        if d.container and d.kind == "method" and self.lang == "python":  # self.repo = Repo() in setUp, connect, …
            late = self._late_fields.setdefault(d.container, {})
            for k in {k for k in (*types, *held) if k.startswith("self.")}:
                if k in self.field_types.get(d.container, {}) and (d.container, k) not in self._made_fields:
                    continue  # its type is written down
                b = ("type", types[k]) if types.get(k) else self._bind(held[k], d, types, held) if held.get(k) else None
                late.setdefault(k, set()).add(b[1] if b is not None and b[0] == "type" else None)
                self._note_field(d, k, b)
        if d.kind == "constructor" and d.container:  # self.repo = repo, this.repo = new Repo()
            mine = {}
            for k in [k for k in held if k.startswith("self.")]:
                b = self._bind(held[k], d, types, held)
                if b is not None and b[0] == "type":
                    mine[k] = b[1]
                elif self.lang == "python":
                    self._note_field(d, k, b)
            mine.update({k: v for k, v in types.items() if k.startswith("self.") and v})
            ft = self.field_types.setdefault(d.container, {})
            for k, v in mine.items():
                if self.lang == "python" and k not in ft and not re.search(rf"\bself\.{k[5:]}\s*:", _text(node)):
                    self._made_fields[(d.container, k)] = (("type", v), d)
                ft.setdefault(k, v)
                if self.lang in ("java", "csharp"):  # a field is in scope by its bare name there
                    ft.setdefault(k[5:], v)

    def _note_field(self, d: Def, key: str, b):
        """Python: self.repos = list(reversed(repos)), typed once every file has been read."""
        self.types.field_exprs.setdefault(d.container, {}).setdefault(key[5:], []).append((b, d))

    def _note_types(self, node: ts.Node):
        """Declarations that are not methods but say something about types: struct fields, named
        function types, TypeVars, module-level variables."""
        t = node.type
        lang = self.lang
        ft = self.types
        if t == "enum_item":  # Rust: enum Printer { Json(JsonPrinter), Named { path: PathBuf }, Off }
            name = _text(node.child_by_field_name("name"))
            fields = self.field_types.setdefault(name, {})
            for v in node.child_by_field_name("body").named_children:
                if v.type != "enum_variant":
                    continue
                vn, body = _text(v.child_by_field_name("name")), v.child_by_field_name("body")
                fields[f"self.{vn}"] = name
                if body is not None and body.type == "ordered_field_declaration_list":
                    for i, ty in enumerate(body.children_by_field_name("type")):
                        fields[f"self.{vn}({i})"] = clean(_text(ty))
                for f in body.named_children if body is not None and body.type == "field_declaration_list" else ():
                    if f.type == "field_declaration":
                        fields[f"self.{vn}.{_text(f.child_by_field_name('name'))}"] = clean(_text(f.child_by_field_name("type")))
        elif t == "struct_item":  # Rust
            name = _text(node.child_by_field_name("name"))
            body = node.child_by_field_name("body")
            fields = self.field_types.setdefault(name, {})
            for f in (body.named_children if body is not None else []):
                if f.type == "field_declaration":
                    fn, ty = f.child_by_field_name("name"), f.child_by_field_name("type")
                    if fn is not None and ty is not None:
                        fields["self." + _text(fn)] = clean(_text(ty))
            tps = list(type_params_of(lang, node))
            if tps:
                ft.class_tparams[name] = tps
        elif t == "type_spec":  # Go
            name = _text(node.child_by_field_name("name"))
            ty = node.child_by_field_name("type")
            if ty is not None and ty.type == "struct_type":
                fields = self.field_types.setdefault(name, {})
                for fl in ty.named_children:
                    for f in fl.named_children if fl.type == "field_declaration_list" else []:
                        if f.type != "field_declaration":
                            continue
                        fty = f.child_by_field_name("type")
                        fnames = [c for c in f.children if c.type == "field_identifier"]
                        if fty is None:
                            continue
                        if not fnames:  # an embedded struct: its methods are this struct's too
                            base = type_name(_text(fty), None, lang)
                            if base:
                                fields["self." + base] = clean(_text(fty))  # engine.RouterGroup.Use(…)
                                ft.bases.setdefault(name, set()).add(base)
                                self.bases.setdefault(name, set()).add(base)
                            continue
                        for fn in fnames:
                            fields["self." + _text(fn)] = clean(_text(fty))
            elif ty is not None and ty.type in ("slice_type", "map_type", "array_type"):
                ft.lists[name] = clean(_text(ty))  # type trees []tree
            elif ty is not None and ty.type == "function_type":
                ft.aliases[name] = (list(type_params_of(lang, node)), clean(_text(ty)))
            elif ty is not None and ty.type == "interface_type":
                # Go: a struct implements an interface by having its methods; analyze matches them up.
                methods = [_text(m.child_by_field_name("name")) for m in ty.named_children
                           if m.type in ("method_elem", "method_spec") and m.child_by_field_name("name") is not None]
                embedded = [clean(_text(e)) for e in ty.named_children if e.type in ("type_elem", "interface_type_name")]
                ft.interfaces.add(name)
                ft.iface_methods[name] = (methods, [e for e in embedded if e and "|" not in e and "~" not in e])
            tps = list(type_params_of(lang, node))
            if tps:
                ft.class_tparams[name] = tps
        elif t == "type_alias_declaration":  # TypeScript
            name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
            if name is not None and value is not None and value.type == "function_type":
                ft.aliases[_text(name)] = (list(type_params_of(lang, node)), clean(_text(value)))
            if name is not None and value is not None:
                self._note_shape(_text(name), node, value)
        elif t == "type_item":  # Rust
            name, ty = node.child_by_field_name("name"), node.child_by_field_name("type")
            if name is not None and ty is not None:
                ft.aliases[_text(name)] = (list(type_params_of(lang, node)), clean(_text(ty)))
        elif t == "delegate_declaration":  # C#
            name = _text(node.child_by_field_name("name"))
            tps = list(type_params_of(lang, node))
            ret = clean(_text(node.child_by_field_name("type"))) or "void"
            params = parse_params(lang, node.child_by_field_name("parameters"), False) or []
            ptypes = [p.type_text or "object" for p in params]
            text = (f"Action<{', '.join(ptypes)}>" if ptypes else "Action") if ret == "void" else \
                f"Func<{', '.join(ptypes + [ret])}>"
            ft.aliases[f"{name}`{len(tps)}" if tps else name] = (tps, text)
        elif t == "expression_statement" and lang == "python":
            a = node.named_children[0] if node.named_children else None
            if a is not None and a.type == "assignment":
                left, right = a.child_by_field_name("left"), a.child_by_field_name("right")
                if left is not None and left.type == "identifier" and right is not None:
                    rt = _text(right)
                    if right.type == "call" and _text(right.child_by_field_name("function")) in ("TypeVar", "typing.TypeVar"):
                        bound = next((k.child_by_field_name("value") for k in right.child_by_field_name("arguments").named_children
                                      if k.type == "keyword_argument" and _text(k.child_by_field_name("name")) == "bound"), None)
                        ft.typevars[_text(left)] = clean(_text(bound)) if bound is not None else None
                        kws = {_text(k.child_by_field_name("name")): _text(k.child_by_field_name("value"))
                               for k in right.child_by_field_name("arguments").named_children if k.type == "keyword_argument"}
                        self._tv_variance[_text(left)] = "o" if kws.get("covariant") == "True" else \
                            "i" if kws.get("contravariant") == "True" else "n"
                    elif right.type != "string" and (_text(a.child_by_field_name("type")).endswith("TypeAlias") or re.match(r"^(typing\.)?Union\[", rt)):
                        ft.aliases[_text(left)] = ([], clean(re.sub(r"^\(([^()]*)\)$", r"\1", rt.strip()).strip()))
                    elif re.match(r"^(typing\.|collections\.abc\.)?Callable\[", rt):
                        ft.aliases[_text(left)] = ([], clean(rt))

    def _note_shape(self, name: str, node: ts.Node, value: ts.Node):
        """TypeScript: what an interface or alias stands for, as text, read when a callback needs it."""
        tp = node.child_by_field_name("type_parameters")
        tps = []
        for p in tp.named_children if tp is not None else []:
            dflt = p.child_by_field_name("value")
            tps.append((_text(p.child_by_field_name("name")), clean(_text(dflt.named_children[0]))
                        if dflt is not None and dflt.named_children else None))
        text = _text(value)
        have = self.types.shapes.get(name)  # an interface written twice in one file is one interface
        if have is not None and node.type == "interface_declaration" and have[1].startswith("{"):
            text = have[1].rstrip()[:-1] + ";" + text.lstrip()[1:]
        self.types.shapes[name] = (tps, text)

    def _is_global(self, node: ts.Node) -> bool:
        p = node.parent
        if p is not None and p.type == "export_statement":
            p = p.parent
        return p is not None and p.parent is None and node.type in (
            "expression_statement", "lexical_declaration", "variable_declaration", "var_declaration",
            "const_declaration", "static_item", "const_item")

    def _variance(self, node: ts.Node, tps: list[str]) -> str:
        """C#: `interface IRead<out T>`; Python: TypeVar("T", covariant=True). Everything else is invariant."""
        if self.lang == "csharp":
            tp = node.child_by_field_name("type_parameters") or next(
                (c for c in node.children if c.type == "type_parameter_list"), None)
            words = [(_text(p).split() or [""])[0] for p in (tp.named_children if tp is not None else [])
                     if p.type == "type_parameter"]  # `class P<>` while someone is typing
            return "".join("o" if w == "out" else "i" if w == "in" else "n" for w in words)
        if self.lang == "python":
            return "".join(self._tv_variance.get(t, "n") for t in tps)
        return ""

    def _class_tparams(self, node: ts.Node, cname: str) -> list[str]:
        if self.lang == "python":
            sup = node.child_by_field_name("superclasses")
            own = list(type_params_of(self.lang, node))
            if own:
                return own
            found = []
            for m in re.finditer(r"\b(?:Generic|Protocol|\w+)\[([^\]]*)\]", _text(sup) if sup is not None else ""):
                found += [x.strip() for x in m.group(1).split(",") if x.strip() in self.types.typevars]
            return list(dict.fromkeys(found))
        if self.lang == "rust" and node.type == "impl_item":
            own = type_params_of(self.lang, node)
            ty = node.child_by_field_name("type")
            if _text(ty) in own:
                return [_text(ty)]  # impl<T> Expected for T where T: Visitor
            return [a for a in args_of(_text(ty), self.lang) if a in own] if ty is not None else []
        return list(type_params_of(self.lang, node))

    # ---- walk
    def run(self) -> list[Def]:
        READING[0] = self.lang
        self.parsed = self.readable(self.src)
        tree = parse(self.lang, self.parsed)  # parsed: the bytes the tree being walked was read from
        self.health = "ok"
        fixed = self.repair(self.lines) if tree.root_node.has_error else None
        if fixed is not None:
            whole = "\n".join(fixed).encode()
            t2 = parse(self.lang, whole)
            if not t2.root_node.has_error:
                tree, self.health, self.parsed = t2, "recovered", whole
        if not tree.root_node.has_error:
            self._walk(tree.root_node, [], None, None)
        else:
            # One construct the grammar cannot read (hono's multi-line generic call signatures)
            # turns the rest of the file into an error node. Read the file one top-level block
            # at a time instead, so the damage stays inside that block. Each block is padded with
            # blank lines so line numbers stay true.
            self.health = "recovered"
            source = fixed or (self.parsed.decode("utf-8", "replace").split("\n") if self.lang == "java" else self.lines)
            for start, end in top_level_blocks(source):
                chunk = ("\n" * start + "\n".join(source[start:end])).encode()
                t = parse(self.lang, chunk)
                self.parsed = chunk
                if t.root_node.has_error:
                    self.health = "partial"
                self._walk(t.root_node, [], None, None)
        self.other_reading()
        # Overloads, property setters etc. share a name: keep each one addressable.
        seen: dict[str, int] = {}
        for d in self.defs:
            n = seen.get(d.qual, 0) + 1
            seen[d.qual] = n
            if n > 1:
                d.qual = f"{d.qual} #{n}"
        # Module-level variables, typed like a function's locals, with the module as their scope.
        m = self.module
        m.locals = set()
        # Calls outside any method (top-level code, describe blocks): typed by module variables and by the
        # declarations of the blocks around them.
        self._lambda_scopes(m, m.calls)
        for top in tree.root_node.named_children if self.health == "ok" else []:
            if top.type not in ("function_definition", "class_definition", "decorated_definition",
                                "function_declaration", "method_declaration"):
                self._add_inner_scopes(top)
        m.locals = set()  # module-level names are globals, typed through the index, not unknown locals
        groups: dict = {}
        for c in m.calls:
            o = getattr(c, "_around", ({}, {}))
            inside = tuple(c._scope) if self.lang == "java" else ()  # a field's value sees the fields of the classes around it
            groups.setdefault((id(o[0]), inside), (o, inside, []))[2].append(c)
        for (ot, oh), inside, calls in groups.values():
            fields = {k: v for cls in inside for k, v in self.field_types.get(cls, {}).items()}
            self._bind_calls(m, calls, {**self._gtypes, **fields, **ot}, {**self._gheld, **oh})
        for name in set(self._gtypes) | {k for k, v in self._gheld.items() if v is not None}:
            b = self._bind(("var", name), m, self._gtypes, self._gheld)
            if b is not None and b[0] != "name":
                self.types.globals[name] = b
        for (cls, k), made in self._made_fields.items():
            if self._late_fields.get(cls, {}).get(k, set()) - {None, made[0][1]}:  # another method gives it another type
                self.field_types[cls].pop(k, None)
                self.types.field_exprs.setdefault(cls, {}).setdefault(k[5:], []).append(made)
        for cls, late in self._late_fields.items():
            for k, ts in late.items():
                if (cls, k) in self._made_fields:
                    continue
                if len(ts) == 1 and None not in ts:
                    self.field_types.setdefault(cls, {}).setdefault(k, next(iter(ts)))
        for cls, fields in self.field_types.items():
            mem = self.types.members.setdefault(cls, {})
            for k, v in fields.items():
                if v:
                    mem.setdefault(k[5:] if k.startswith("self.") else k, v)
        for cls, bs in self.bases.items():
            if bs:
                self.types.bases.setdefault(cls, set()).update(bs)
        return self.defs + ([self.module] if self.module.calls else [])

    def _walk(self, node: ts.Node, scope: list[str], current: Def | None, recv: str | None):
        names = self.scope_names(node)
        if names is None:
            return self._visit(node, scope, current, recv)
        self._stack.append((-1 if node.parent is None else node.start_byte, names))
        self._visit(node, scope, current, recv)
        self._stack.pop()

    def _visit(self, node: ts.Node, scope: list[str], current: Def | None, recv: str | None):
        cname = self.container_name(node) if current is None else None
        if cname is not None:
            fields: dict[str, str] = {}
            body = node.child_by_field_name("body")
            if body is not None and self.lang in ("java", "csharp", "typescript", "tsx", "javascript", "python", "rust"):
                for member in [m for c in body.named_children
                               for m in (c.named_children if c.type == "enum_body_declarations" else [c])]:
                    if member.type == "enum_constant":
                        # Java: ToNumberPolicy.LONG_OR_DOUBLE is the constant; with a body, its own class.
                        nm = member.child_by_field_name("name")
                        if nm is not None:
                            has_body = any(c.type == "class_body" for c in member.children)
                            fields[_text(nm)] = self.container_name(member) if has_body else cname
                    if self.lang == "rust" and member.type == "type_item":  # type Output = Response;
                        ty = member.child_by_field_name("type")
                        if ty is not None:
                            fields["self.type " + _text(member.child_by_field_name("name"))] = clean(_text(ty))
                    if member.type in ("field_declaration", "public_field_definition", "property_declaration",
                                       "const_item", "event_field_declaration") or (
                            self.lang == "python" and member.type == "expression_statement"):
                        _decls(self.lang, member, cname, fields, shallow=True)
                    elif member.type == "method_definition" and _text(member.child_by_field_name("name")) == "constructor":
                        ps = member.child_by_field_name("parameters")
                        for p in (ps.named_children if ps is not None else []):
                            if any(c.type == "accessibility_modifier" or _text(c) == "readonly" for c in p.children):
                                pn, pt = p.child_by_field_name("pattern"), p.child_by_field_name("type")
                                if pn is not None and pt is not None and pt.named_children:
                                    fields["self." + _text(pn)] = clean(_text(pt.named_children[0]))
            self.types.quals.add(".".join([*scope, cname]))
            ft = self.field_types.setdefault(cname, {})
            for k, v in fields.items():
                if v:
                    ft.setdefault(k, v)
                    if not k.startswith("self."):
                        ft.setdefault("self." + k, v)
            self.class_marks.setdefault(cname, [plain(m) for m in marks_of(self.lang, node)])
            if node.type in ("trait_item", "class_declaration", "abstract_class_declaration"):
                self.types.homes.add(cname)
            self.bases.setdefault(cname, set()).update(class_bases(self.lang, node))
            self.base_order.setdefault(cname, class_bases(self.lang, node, ordered=True))
            # A Java enum constant with a body overrides its enum's methods; an anonymous class extends
            # the type it is created from: `new TypeAdapter<Number>() { … }`.
            implied = scope[-1] if node.type == "enum_constant" and scope else (
                type_name(_text(node.child_by_field_name("type")), None, self.lang)
                if node.type == "object_creation_expression" else None)
            if implied and implied != cname:
                self.bases[cname].add(implied)
                self.base_order[cname] = [implied] + [b for b in self.base_order[cname] if b != implied]
            tps = self._class_tparams(node, cname)
            if node.type in ("interface_declaration", "trait_item"):
                self.types.interfaces.add(cname)
            if tps:
                self.types.class_tparams.setdefault(cname, tps)
                self.types.variance.setdefault(cname, self._variance(node, tps))
                self._cbounds.setdefault(cname, {}).update(type_params_of(self.lang, node))
            if node.type == "impl_item":  # each impl has its own: impl<T> Load for Option<T> where T: Load
                self._cbounds[cname] = type_params_of(self.lang, node)
            if self.lang == "java":
                if node.type == "record_declaration":
                    ps = parse_params("java", params_node(node), False) or []
                    self.types.records.setdefault(cname, [(p.name, p.type_text) for p in ps])
                    for p in ps:
                        ft.setdefault(p.name, p.type_text)
                        ft.setdefault("self." + p.name, p.type_text)
                if node.type == "interface_declaration" and body is not None:
                    self._functional(cname, node, body)
                for t in java_base_types(node) if node.type != "object_creation_expression" else [_text(_field(node, "type"))]:
                    self.types.base_texts.setdefault(cname, []).append(clean(t))
                if node.type in ("object_creation_expression", "enum_constant"):
                    self._note_calls(self.call_info(node, self.module, None), node, None, scope)
            for child in node.children:
                self._walk(child, scope + [cname], None, None)
            return

        if current is None and node.type == "decorated_definition":
            inner = node.child_by_field_name("definition")
            if inner is not None and inner.type == "function_definition":
                self._walk(inner, scope, None, recv)  # its decorators are walked with it, below
                return

        if current is None:
            if node.type == "function_signature_item" and scope and node.child_by_field_name("return_type") is not None:
                self.types.trait_gives[(scope[-1], _text(node.child_by_field_name("name")))] = \
                    clean(_text(node.child_by_field_name("return_type")))
            if node.type == "conversion_operator_declaration" and any(c.type == "implicit" for c in node.children):
                ps = parse_params(self.lang, node.child_by_field_name("parameters"), False) or []
                to = clean(_text(node.child_by_field_name("type")))
                if ps and ps[0].type_text and to:
                    self.types.conversions.append((ps[0].type_text, to))
            if node.type == "enum_declaration" and self.lang == "csharp":  # Color.Red is a Color
                en = _text(node.child_by_field_name("name"))
                body = node.child_by_field_name("body")
                self.types.members.setdefault(en, {}).update(
                    {_text(m.child_by_field_name("name")): en for m in (body.named_children if body is not None else [])
                     if m.type == "enum_member_declaration"})
            if node.type == "interface_declaration" and self.lang in ("typescript", "tsx"):
                nm = node.child_by_field_name("name")
                if nm is not None:
                    self.types.interfaces.add(_text(nm))
                    self.types.homes.add(_text(nm))
                    self.bases.setdefault(_text(nm), set()).update(class_bases(self.lang, node))
                    if node.child_by_field_name("body") is not None:
                        self._note_shape(_text(nm), node, node.child_by_field_name("body"))
            inner_type = node.type == "type_item" and bool(scope)  # an impl's `type Error = …` is not a type of the file
            if node.type in ("struct_item", "enum_item", "union_item", "type_item", "type_alias_declaration") and not inner_type:
                self._declare(node)
            if node.type == "mod_item" and node.child_by_field_name("body") is not None:
                self.types.mods.add(_text(node.child_by_field_name("name")))
            if not inner_type and node.type in ("struct_item", "enum_item", "type_spec", "type_alias_declaration", "type_item",
                             "delegate_declaration") or (self.lang == "python" and node.type == "expression_statement"
                                                         and not scope):
                self._note_types(node)
            if not scope and self._is_global(node):
                _decls(self.lang, node, None, self._gtypes, self._gheld, shallow=True)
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
                if self._stack:  # a function or class body is a scope of its own: declared in the one around it
                    own = self._stack[-1][0] == node.start_byte and len(self._stack) > 1
                    d.scope = self._stack[-2 if own else -1][0]
                if self.lang == "java":
                    d.name, d.qual, d.signature, d.within = plain(name), plain(qual), plain(sig), list(scope)
                d.getset = self.getset(node)
                d.in_object = self.family == "js" and node.parent is not None and node.parent.type == "object"
                pnode = params_node(node)
                d.params = parse_params(self.lang, pnode, bool(container) or kind == "constructor")
                d.typed = self.lang != "javascript"
                d.private, d.crate_only = visibility(self.lang, node)
                d.modifiers = modifiers_of(self.lang, node)
                d.marks = [plain(m) for m in marks_of(self.lang, node)]
                d.has_body = node.child_by_field_name("body") is not None or any(
                    c.type in ("block", "arrow_expression_clause", "statement_block") for c in node.children)
                d.class_marks = self.class_marks.get(container, []) if container else []
                d.returns = returns_of(self.lang, node, container, kind)
                d.ret_text = declared_return(self.lang, node)
                d.bases = self.bases.setdefault(container, set()) if container else set()
                self._generics(d, node, pnode)
                self.defs.append(d)
                if self.lang == "python" and span is not node and span.type == "decorated_definition":
                    for child in span.children:  # @login_required on f: f is what changes with login_required
                        if child.type == "decorator":
                            self._walk(child, scope, d, recv_var)
                if d.accessor == "get" and container and d.ret_text:  # self.stream.read(), stream a property
                    self.field_types.setdefault(container, {}).setdefault("self." + name, d.ret_text)
                inside, self._inside = self._inside, len(self._stack) - bool(self._stack and own)
                if kind == "alias":
                    refs = self.call_info(node, d, None)  # _freeze = freeze
                    for c in refs:
                        c._bound = self._binding(c.name, c._pos) if c.plain and self._stack else None
                    d.calls.extend(refs)
                for child in node.children:
                    self._walk(child, scope, d, recv_var)
                self._inside = inside
                self._type_receivers(d, node)
                return

        if current is not None and node.type in ("struct_item", "enum_item"):  # Rust: a type made inside a test
            self._declare(node)
        if current is not None and self.lang == "python" and node.type == "class_definition":
            # A class made inside a function (common in tests) has no boxes, but what it inherits is known. Its
            # own methods count as function-typed fields, so a call to one does not land on the base's.
            local = _text(_field(node, "name"))
            fields = self.field_types.setdefault(local, {})
            self.types.bases.setdefault(local, set()).update(class_bases(self.lang, node))
            body = _field(node, "body")
            for m in body.named_children if body is not None else []:
                m = _field(m, "definition") if m.type == "decorated_definition" else m
                if m is not None and m.type == "function_definition":
                    fields.setdefault("self." + _text(_field(m, "name")), "Callable[..., object]")
        self._note_calls(self.call_info(node, current or self.module, recv), node, current, scope)
        for child in node.children:
            self._walk(child, scope, current, recv)

    def _functional(self, name: str, node: ts.Node, body: ts.Node):
        """Java: an interface with one method to write is what a lambda can be: name -> Func<what it takes, gives>."""
        todo = [m for m in body.named_children if m.type == "method_declaration" and m.child_by_field_name("body") is None]
        if len(todo) == 1:
            ps = [p.type_text or "Object" for p in parse_params("java", params_node(todo[0]), True) or []]
            ret = clean(_text(todo[0].child_by_field_name("type"))) or "void"
            self.types.aliases[name] = (list(type_params_of("java", node)), (f"Action<{', '.join(ps)}>" if ps else "Action")
                                        if ret == "void" else f"Func<{', '.join([*ps, ret])}>")

    def _in_anonymous(self, found: list[Call], node: ts.Node, current: Def) -> list[Call]:
        """Java: calls inside `new Base() { … }` written in a method. save() there is that class's own method, which has
        no box, or Base's, before it is one of the classes around."""
        made, own = [], False
        for up in _ancestors(node):
            if up.end_byte - up.start_byte > len(current.text) * 4 + 4 or up.type in ("method_declaration", "constructor_declaration") and \
                    up.start_point.row + 1 == current.start and plain(_text(_field(up, "name"))) == current.name:
                break
            if up.type == "class_body" and up.parent is not None and up.parent.type == "object_creation_expression":
                made.append(_strip_generics(_text(_field(up.parent, "type"))).split(".")[-1])
                own = own or any(m.type == "method_declaration" and _text(_field(m, "name")) == found[0].name for m in up.named_children)
        if not made:
            return found
        out = []
        for c in found:
            if node.type == "method_invocation" and _field(node, "object") is not None and _field(node, "object").type == "super":
                c._super_of = made[0]
            elif c.kind == "self" and not getattr(c, "_of", None):
                if own:
                    continue
                c._scope = [*current.within, *reversed(made)]
            out.append(c)
        return out

    def _note_calls(self, found: list[Call], node: ts.Node, current: Def | None, scope: list[str]):
        """Keep the calls at `node`, with what the syntax says about each one's receiver and arguments."""
        target = current or self.module
        if found and self.lang == "java" and current is not None:
            found = self._in_anonymous(found, node, current)
        if found:
            for c in found:
                if getattr(c, "_loose", False):
                    pass
                elif c.kind != "ref":
                    c.args, c.kwargs, line = call_shape(node)
                    c.line = line or c.line
                    c.receiver = receiver_of(node) if not getattr(c, "_path", None) else c.receiver
                    self._calls_at[(node.start_byte, node.end_byte)] = c
                    obj = receiver_node(node)
                    c.plain = obj is None and node.type in CALL_NODES and c.kind in ("bare", "self")
                    c.type_args = call_type_args(node) if node.type in CALL_NODES else []
                    uo = _unwrap(obj) if obj is not None else None
                    if uo is not None and (uo.type in ("super", "base_expression", "base") or (
                            uo.type == "call" and _text(uo.child_by_field_name("function")) == "super")):
                        c._super = True  # super.f(), base.F(), super().f(): the parent class's method
                    elif obj is not None and _unwrap(obj) is not None and _unwrap(obj).type not in ("this", "self"):
                        c._recv_raw = owner_expr(obj)
                        if c._recv_raw is not None and c._recv_raw[0] == "type" and not c.hint:
                            c.recv_type = clean(c._recv_raw[1])  # new Hono().route(), Repo{}.Save()
                            c.hint = type_name(c.recv_type, None, self.lang)
                            c.typed_receiver = bool(c.hint)
                    if self.lang == "java":
                        c._goal_raw = java_goal(node)
                    args = args_node(node)
                    positional = [a for a in (args.named_children if args is not None else [])
                                  if a.type not in ("comment", "keyword_argument", "line_comment", "block_comment")
                                  and not (a.type == "argument" and any(x.type == "name_colon" for x in a.children))]
                    c._pos = node.start_byte
                    c._arg_desc = [describe_arg(a) for a in positional]
                    c._arg_pos = [a.start_byte for a in positional]
                    c._lambdas = []
                    for i, a in enumerate(positional):
                        lam = a.named_children[-1] if a.type == "argument" and a.named_children else a
                        lam = _unwrap(lam)
                        if lam is not None and lam.type in LAMBDAS:
                            c._lambdas.append((i, lam.start_byte, lam.end_byte, _lambda_param_names(lam),
                                               _lambda_param_types(lam)))
                elif c.value is None:
                    c.plain = True
                if self._stack:
                    if c.receiver is None and c.kind != "self":
                        c._bound = self._binding(c.name, getattr(c, "_pos", node.start_byte))
                    elif c.receiver and "." not in c.receiver:
                        c._recv_bound = self._binding(c.receiver, node.start_byte)
            target.calls.extend(found)
            if current is None:
                for c in found:
                    c._in_class = scope[-1] if scope else None
                    c._scope = list(scope)
                    c._around = self._outer_scope(node)
                for c in found:
                    self.module.call_code.setdefault(c.line, self.lines[c.line - 1] if c.line <= len(self.lines) else "")

    def _declare(self, node: ts.Node):
        """A type this file declares. #[derive(Parser)] gives it Parser's methods."""
        name, at = _text(node.child_by_field_name("name")), node.prev_named_sibling
        self.types.homes.add(name)
        while at is not None and at.type in ("attribute_item", "line_comment", "block_comment"):
            m = re.match(r"#\[derive\(([^)]*)\)", _text(at))
            if m:
                self.bases.setdefault(name, set()).update(x.split("::")[-1].strip() for x in m.group(1).split(",") if x.strip())
            at = at.prev_named_sibling

    def _generics(self, d: Def, node: ts.Node, pnode: ts.Node | None):
        """Type parameters of the def and of its class, so a returned T can be filled in at each call."""
        d.tparams = type_params_of(self.lang, node)
        if self.lang == "python" and self.types.typevars:
            for n in re.findall(r"\b\w+\b", d.signature):
                if n in self.types.typevars:
                    d.tparams.setdefault(n, self.types.typevars[n])
        if d.container:
            d.ctparams = list(self.types.class_tparams.get(d.container, []))
            for k, v in self._cbounds.get(d.container, {}).items():
                d.tparams.setdefault(k, v)  # a class parameter's bound counts inside its methods too
        if self.lang == "java" and "static" in d.modifiers and d.ctparams:  # a static method has none of its class's
            own = type_params_of(self.lang, node)
            d.ctparams, d.tparams = [], own
        if self.lang == "go" and d.container:  # func (b *Box[T]) Get() T
            recv = node.child_by_field_name("receiver")
            m = re.search(r"\[([^\]]+)\]", _text(recv) if recv is not None else "")
            if m:
                d.ctparams = [x.strip().split()[0] for x in m.group(1).split(",") if x.strip()]
        if self.lang == "csharp" and pnode is not None:
            first = next((c for c in pnode.named_children if c.type == "parameter"), None)
            if first is not None and any(_text(m) == "this" for m in first.children if m.type == "modifier"):
                d.this_type = clean(_text(first.child_by_field_name("type")))


# ---------------------------------------------------------------- names used as values

# Where a name is not a value being used: node type -> the fields to leave out, or None for all of it.
PY_NOT_VALUES = {
    "call": ("function",), "attribute": ("attribute",), "keyword_argument": ("name",), "function_definition": None,
    "class_definition": None, "parameters": None, "lambda_parameters": None, "typed_parameter": None,
    "default_parameter": ("name",), "typed_default_parameter": ("name", "type"), "type": None,
    "for_statement": ("left",), "for_in_clause": ("left",), "named_expression": ("name",),
    "pattern_list": None, "tuple_pattern": None, "list_pattern": None, "list_splat_pattern": None,
    "dictionary_splat_pattern": None, "as_pattern_target": None, "global_statement": None, "nonlocal_statement": None,
    "delete_statement": None, "import_statement": None, "import_from_statement": None, "aliased_import": None,
    "dotted_name": None, "type_parameter": None, "augmented_assignment": ("left",), "assignment": ("left", "type"),
}
GO_NOT_VALUES = {
    "call_expression": ("function",), "selector_expression": None, "parameter_declaration": None,
    "variadic_parameter_declaration": None, "function_declaration": None, "method_declaration": None,
    "var_spec": None, "const_spec": None, "type_parameter_declaration": None, "literal_element": None,
    "import_spec": None, "type_spec": None, "field_declaration": None,
}
JS_NOT_VALUES = {
    "call_expression": ("function",), "new_expression": ("constructor",), "member_expression": ("property",),
    "variable_declarator": ("name",), "required_parameter": ("pattern", "type"), "optional_parameter": ("pattern", "type"),
    "function_declaration": None, "generator_function_declaration": None, "method_definition": None,
    "function_signature": None, "method_signature": None, "abstract_method_signature": None,
    "function_expression": ("name",), "generator_function": ("name",), "arrow_function": ("parameter",),
    "formal_parameters": None, "object_pattern": None, "array_pattern": None, "rest_pattern": None,
    "pair_pattern": None, "assignment_pattern": ("left",), "object_assignment_pattern": ("left",),
    "import_specifier": None, "import_clause": None, "namespace_import": None, "export_specifier": None,
    "namespace_export": None, "catch_clause": ("parameter",), "labeled_statement": None, "break_statement": None,
    "continue_statement": None, "class_declaration": None, "class": None, "class_heritage": None, "extends_clause": None,
    "for_in_statement": ("left",), "assignment_expression": ("left",), "augmented_assignment_expression": ("left",),
    "jsx_opening_element": None, "jsx_closing_element": None, "jsx_self_closing_element": None,
    "jsx_namespace_name": None, "type_query": None, "type_predicate": None, "asserts": None, "nested_identifier": None,
    "internal_module": None, "module": None, "enum_declaration": None, "type_annotation": None, "index_signature": None,
    "type_arguments": None, "import_require_clause": None, "nested_type_identifier": None, "update_expression": None,
}
RUST_NOT_VALUES = {
    "call_expression": ("function",), "field_expression": ("field",), "scoped_identifier": None, "generic_function": None,
    "let_declaration": ("pattern", "type"), "parameter": None, "closure_parameters": None, "tuple_struct_pattern": None,
    "tuple_pattern": None, "struct_pattern": None, "field_pattern": None, "slice_pattern": None, "or_pattern": None,
    "captured_pattern": None, "ref_pattern": None, "mut_pattern": None, "reference_pattern": None, "match_pattern": None,
    "for_expression": ("pattern",), "function_item": None, "function_signature_item": None, "const_item": ("name", "type"),
    "static_item": ("name", "type"), "use_declaration": None, "use_list": None, "scoped_use_list": None,
    "use_as_clause": None, "use_wildcard": None, "macro_invocation": None, "macro_definition": None, "token_tree": None,
    "attribute": None, "attribute_item": None, "mod_item": None, "lifetime": None, "label": None, "enum_variant": None,
    "let_condition": ("pattern",), "extern_crate_declaration": None, "visibility_modifier": None, "generic_type": None,
    "scoped_type_identifier": None, "type_arguments": None, "field_initializer": ("field",), "const_parameter": None,
    "field_declaration": None, "crate": None, "assignment_expression": ("left",), "compound_assignment_expr": ("left",),
    "range_pattern": None, "macro_rule": None,
}
CS_NOT_VALUES = {
    "invocation_expression": ("function",), "member_access_expression": ("name",), "object_creation_expression": ("type",),
    "variable_declaration": None, "variable_declarator": ("name",), "parameter": ("type", "name"), "argument": ("name",),
    "method_declaration": None, "constructor_declaration": None, "property_declaration": ("type", "name"),
    "local_function_statement": None, "class_declaration": None, "struct_declaration": None, "record_declaration": None,
    "interface_declaration": None, "enum_declaration": None, "enum_member_declaration": None, "delegate_declaration": None,
    "destructor_declaration": None, "operator_declaration": None, "conversion_operator_declaration": None,
    "indexer_declaration": None, "event_declaration": None, "event_field_declaration": None, "base_list": None,
    "type_argument_list": None, "type_parameter": None, "type_parameter_list": None, "generic_name": None,
    "type_parameter_constraints_clause": None, "type_constraint": None, "qualified_name": None, "alias_qualified_name": None,
    "using_directive": None, "namespace_declaration": None, "file_scoped_namespace_declaration": None, "attribute": None,
    "attribute_argument": None, "cast_expression": ("type",), "as_expression": ("right",), "is_expression": ("right",),
    "declaration_pattern": None, "type_pattern": None, "recursive_pattern": None, "constant_pattern": None,
    "var_pattern": None, "typeof_expression": None, "sizeof_expression": None,
    "default_expression": None, "catch_declaration": None, "foreach_statement": ("type", "left"),
    "declaration_expression": None, "array_type": None, "nullable_type": None, "tuple_element": None, "ref_type": None,
    "pointer_type": None, "name_colon": None, "name_equals": None, "labeled_statement": None, "goto_statement": None,
    "implicit_parameter": None, "lambda_expression": ("parameters", "type"), "parenthesized_variable_designation": None,
    "member_binding_expression": None, "explicit_interface_specifier": None, "array_creation_expression": ("type",),
    "stackalloc_expression": None, "function_pointer_type": None, "from_clause": ("type", "name"),
    "conditional_access_expression": (), "explicit_object_type": None, "declaration_list": None, "compilation_unit": None, "tuple_type": None,
    "extern_alias_directive": None, "query_continuation": None, "join_clause": None, "let_clause": None,
}
# What to leave out, how the language writes x.name, and what puts a value somewhere: an argument, a list.
VALUES = {
    "python": (PY_NOT_VALUES, {"attribute"},
               {"argument_list", "keyword_argument", "list", "tuple", "dictionary", "set", "pair"}),
    "go": (GO_NOT_VALUES, {"selector_expression"}, set()),
    "js": (JS_NOT_VALUES, {"member_expression", "shorthand_property_identifier"},
           {"arguments", "pair", "array", "object", "jsx_expression", "spread_element"}),
    "rust": (RUST_NOT_VALUES, {"scoped_identifier", "generic_function", "shorthand_field_identifier"},
             {"arguments", "array_expression", "tuple_expression", "field_initializer", "shorthand_field_initializer"}),
    "csharp": (CS_NOT_VALUES, {"member_access_expression", "conditional_access_expression", "member_binding_expression",
                               "generic_name"},
               {"argument", "initializer_expression", "collection_expression"}),
}
ASSIGNS = {"assignment", "augmented_assignment", "assignment_expression", "augmented_assignment_expression"}


def _value_refs(node: ts.Node, family: str, src: bytes) -> list[Call]:
    """The names and `x.name`s directly under `node` that are used as values. That is how a function is passed,
    stored, returned or applied without being called on the spot: reg(s.handle), {"save": handler}, Opts{Fn: run},
    return s.serve, @login_required, .map(Repo::open). It is also how a property's code runs. Most names are
    ordinary variables; resolve.py links only those it can prove to be a function or method of the repo."""
    skip, members, put_in = VALUES[family]
    fields = skip.get(node.type, ())
    if fields is None:
        return []
    kids = node.named_children
    if node.type in ("literal_value", "keyed_element"):  # Go T{a, B: c}: each value sits in a literal_element
        kids = [x for c in (kids[-1:] if node.type == "keyed_element" else kids) if c.type == "literal_element"
                for x in c.named_children]
    kids = [c for c in kids if c.type == "identifier" or c.type in members]
    if node.type == "conditional_access_expression":  # x?.Size is read where the whole of it stands
        kids = [c for c in kids if c == _field(node, "condition")]
    if not kids:
        return []
    left_out = [_field(node, f) for f in fields]
    out = []

    def text(n: ts.Node | None) -> str:  # node.text is slow, and this runs for every name in the repo
        return src[n.start_byte:n.end_byte].decode("utf-8", "replace") if n is not None else ""
    for c in kids:
        store = False
        if any(x is not None and x == c for x in left_out):
            if node.type not in ASSIGNS or (c.type == "identifier" and family != "csharp"):
                continue
            store = True  # self.debug = x runs a property's setter
        elif family == "csharp" and node.type in ASSIGNS and c == _field(node, "left"):
            store = True
        elif node.type in ("subpattern", "with_initializer") and c != node.named_children[0]:
            pass
        call = Call("", "ref", None, c.end_point.row + 1)
        call.value = ("store" if store else "applied" if node.type == "decorator"
                      else "arg" if node.type in put_in else "read")
        call._pos = c.start_byte
        if c.type == "generic_name":  # Handle(…, EmptyHandler<T>)
            c = c.named_children[0]
        if c.type == "generic_function":  # .map_err(format_error::<Self>)
            c = _field(c, "function") or c
            if c.type not in ("identifier", "scoped_identifier"):
                continue
        if c.type in ("identifier", "shorthand_property_identifier", "shorthand_field_identifier"):
            if family == "python" and text(c) in SELF_WORDS:
                continue
            call.name, call.plain = text(c), True
            call._base = text(_field(node, "name")) or "?" if node.type == "member_access_expression" else \
                "?" if node.type == "conditional_access_expression" else None  # LogLevel.Trace: what is read from it
            of = cs_made(node.parent) if store and node.parent is not None and node.parent.type == "initializer_expression" else \
                cs_made(node) if node.type == "with_initializer" and c == node.named_children[0] else \
                cs_matched(node.parent.parent) if node.type == "subpattern" and c == node.named_children[0] else False
            if of is None:
                continue
            if of:  # C# new Options { Level = x } sets Options.Level, x is Repo { Size: 1 } reads Repo.Size
                call.plain, call._recv_raw = False, of
        elif c.type == "scoped_identifier":
            call.name = text(_field(c, "name"))
            _rust_path(call, text(_field(c, "path")))
        else:
            if c.type in ("conditional_access_expression", "member_binding_expression"):
                parts = _member_parts(c)
                if parts is None:
                    continue
                obj, call.name = parts
            else:
                obj = (c.child_by_field_name("object") or c.child_by_field_name("operand")
                       or c.child_by_field_name("expression"))
                last = (c.child_by_field_name("attribute") or c.child_by_field_name("field")
                        or c.child_by_field_name("property") or c.child_by_field_name("name"))
                if last is not None and last.type == "generic_name":
                    last = last.named_children[0]
                call.name = text(last)
            call.receiver = text(obj) if obj is not None and obj.end_byte - obj.start_byte <= 200 else None
            inner = _unwrap(obj) if obj is not None else None
            if inner is not None and inner.type in ("identifier", "this"):
                x = text(inner)
                call._recv_raw = ("self",) if x in SELF_WORDS and (x == "this" or family != "csharp") else ("var", x)
                out.append(call)
                continue
            if inner is not None and (inner.type in ("super", "base", "base_expression") or (
                    inner.type == "call" and _text(_field(inner, "function")) == "super")):
                call._super = True
            else:
                call._recv_raw = owner_expr(obj)
        out.append(call)
    if node.type == "argument_list" and node.parent is not None and node.parent.type == "call" \
            and _text(_field(node.parent, "function")) in ("isinstance", "issubclass"):
        for c in out:
            c.value = "read"  # names a class without making one
    return out


def _rust_path(call: Call, path: str):
    """Type::f, module::f, crate::a::Type::<T>::f, <T as Trait>::f: what stands before the last `::`."""
    m = re.match(r"<\s*(?:&\s*)?(?:mut\s+)?(.+?)(?:\s+as\s+(.+))?>$", path, re.S)
    if m:
        path, call._as = m.group(1), m.group(2)
    path = re.sub(r"\s+", "", path)
    while re.search(r"(::)?<[^<>]*>", path):
        path = re.sub(r"(::)?<[^<>]*>", "", path)
    segs = [x for x in path.split("::") if x]
    call._path = segs
    if segs == ["Self"]:
        call._recv_raw = ("self",)
    elif segs:
        call.receiver = segs[-1]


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
        return _value_refs(node, "python", self.parsed)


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
    def _walk(self, node, scope, current, recv):
        if node.type != "type_query":  # typeof f<T> in a type uses f's type, not f
            super()._walk(node, scope, current, recv)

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
                name + self._params(node), None
        if t == "method_definition":
            name = _text(_field(node, "name"))
            if node.parent is not None and node.parent.type == "object":
                owner = _object_owner(node)
                if owner is None:
                    return None
                return name, owner, "method", node, name + self._params(node), None
            kind = "constructor" if name == "constructor" else ("method" if container else "function")
            return name, container, kind, node, name + self._params(node), None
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
        return js_function_arg(call)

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
        """The parameters, and the declared return type when there is one: "(a: number): string"."""
        ret = _field(fn, "return_type")
        tail = _sig(ret) if ret is not None else ""
        p = _field(fn, "parameters")
        if p is None:
            p = _field(fn, "parameter")
            return (f"({_sig(p)})" if p is not None else "()") + tail
        return _sig(p) + tail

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
        return _value_refs(node, "js", self.parsed)

    def getset(self, node):
        if node.type != "method_definition":
            return None
        return next((c.type for c in node.children if c.type in ("get", "set")), None)

    SCOPES = {"program", "statement_block", "arrow_function", "function_expression", "function_declaration",
              "generator_function_declaration", "generator_function", "method_definition", "for_statement",
              "for_in_statement", "catch_clause", "switch_body", "class_static_block"}

    def scope_names(self, node):
        t = node.type
        if t not in self.SCOPES:
            return None
        names: list[str] = []
        if t == "for_in_statement":
            names = pattern_names(_field(node, "left"))
        elif t == "catch_clause":
            names = pattern_names(_field(node, "parameter"))
        elif t in ("program", "statement_block", "switch_body", "for_statement", "class_static_block"):
            todo = list(node.named_children)
            while todo:
                st = todo.pop()
                if st.type in ("export_statement", "switch_case", "switch_default", "ambient_declaration"):
                    todo += st.named_children
                elif st.type in ("lexical_declaration", "variable_declaration"):
                    for d in st.named_children:
                        v = _field(d, "value") if d.type == "variable_declarator" else None
                        v = _unwrap(v) if v is not None else None
                        if v is not None and v.type == "call_expression" and \
                                _text(_field(v, "function")) in ("require", "import"):
                            continue  # an import, see imports.py
                        if d.type == "variable_declarator":
                            names += pattern_names(_field(d, "name"))
                elif st.type in ("function_declaration", "generator_function_declaration", "class_declaration",
                                 "abstract_class_declaration", "enum_declaration"):
                    names.append(_text(_field(st, "name")))
        else:
            if t in ("function_expression", "generator_function"):
                names.append(_text(_field(node, "name")))
            names += pattern_names(_field(node, "parameters") or _field(node, "parameter"))
        return dict.fromkeys(names, 0)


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
            if fn.type == "index_expression":  # getTyped[int](c, key): one explicit type argument
                fn = _field(fn, "operand") or fn
            if fn.type == "identifier":
                return [Call(_text(fn), "bare", None, line)]
            if fn.type == "selector_expression":
                op = _field(fn, "operand")
                name = _text(_field(fn, "field"))
                otext = _text(op)
                if recv and otext == recv:
                    return [Call(name, "self", None, line)]
                return [Call(name, "other", otext if op is not None and op.type == "identifier" else None, line)]
        if node.type == "type_conversion_expression":
            # getTyped[int](c) with one argument reads as a conversion to a generic type; if the name is a
            # function, it is a call.
            ty = _field(node, "type")
            g = _field(ty, "type") if ty is not None and ty.type == "generic_type" else None
            refs = _value_refs(node, "go", self.parsed)
            for r in refs:
                r.value = "arg"
            if g is not None and g.type == "type_identifier":
                return [Call(_text(g), "bare", None, node.start_point.row + 1), *refs]
            if g is not None and g.type == "qualified_type":
                return [Call(_text(_field(g, "name")), "other", _text(_field(g, "package")), node.start_point.row + 1),
                        *refs]
        return _value_refs(node, "go", self.parsed)


# ---------------------------------------------------------------- Java


class JavaExtractor(Extractor):
    java_names: JavaNames | None = None

    def readable(self, src):
        if self.java_names is None:
            return src
        return self.java_names.rewrite(self.named_as, src, parse(self.lang, src).root_node)

    def container_name(self, node):
        if node.type in ("class_declaration", "interface_declaration", "enum_declaration", "record_declaration"):
            return _text(_field(node, "name"))
        has_body = any(c.type == "class_body" for c in node.children)
        if node.type == "enum_constant" and has_body:
            # LONG_OR_DOUBLE { Number readNumber(…) {…} }: a class of its own, marked like same-named ones (java.py)
            name, enum = _text(_field(node, "name")), _text(_field(node.parent.parent, "name"))
            if self.java_names is None:
                return name
            return name + "ǂ" + hashlib.sha1(f"{self.named_as}:{enum}.{name}".encode()).hexdigest()[:6]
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
            ret = _field(node, "type")
            sig = name + _sig(_field(node, "parameters")) + (f": {_sig(ret)}" if ret is not None else "")
            return name, container, "method", node, sig, None
        if node.type == "constructor_declaration":
            name = _text(_field(node, "name"))
            return name, container, "constructor", node, name + _sig(_field(node, "parameters")), None
        if node.type == "compact_constructor_declaration":  # record Size(int w) { Size { check(w); } }
            name = _text(_field(node, "name"))
            return name, container, "constructor", node, name + _sig(params_node(node)), None
        return None

    def call_info(self, node, current, recv):
        line = node.start_point.row + 1
        if node.type == "method_invocation":
            name = _text(_field(node, "name"))
            obj = _field(node, "object")
            if obj is None or obj.type == "this":
                return [Call(name, "self", None, line)]
            made = _unwrap(obj)
            if made is not None and made.type == "object_creation_expression":  # new Base() { void run() {…} }.run()
                body = next((c for c in made.children if c.type == "class_body"), None)
                if body is not None and any(m.type == "method_declaration" and _text(_field(m, "name")) == name
                                            for m in body.named_children):
                    return []
            if obj.type == "field_access" and _text(_field(obj, "field")) == "this":  # Outer.this.save()
                call = Call(name, "self", None, line)
                call._of = _text(_field(obj, "object")).split(".")[-1]
                return [call]
            return [Call(name, "other", _text(obj) if obj.type == "identifier" else None, line)]
        if node.type == "object_creation_expression":
            t = _field(node, "type")
            names = _strip_generics(_text(t)).split(".")
            call = Call(names[-1], "ctor", None, line)
            call._outer = names[-2] if len(names) > 1 else None  # new Two.Handler(1)
            call._diamond = _text(t).endswith("<>")
            return [call]
        if node.type == "enum_constant":  # RED("r") runs the enum's constructor
            up = node.parent.parent
            return [Call(_text(_field(up, "name")), "ctor", None, line)] if up is not None else []
        if node.type == "explicit_constructor_invocation" and current is not None and current.container:
            own = _text(_field(node, "constructor")) == "this"  # this(1), super(1)
            parents = [t for t in self.types.base_texts.get(current.container, [])][:1]
            names = [current.container] if own else _strip_generics(parents[0]).split(".") if parents else []
            if not names:
                return []
            call = Call(names[-1], "ctor", None, line)
            call._outer = names[-2] if len(names) > 1 else None
            call._own = own
            return [call]
        if node.type == "method_reference":  # this::save, Repo::open, Repo::new, repo.get()::save
            obj, last = node.children[0], node.children[-1]
            call = Call(_text(last), "ref", None, line)
            call.value = "arg"
            call._pos = node.start_byte
            call.receiver = _text(obj) if obj.end_byte - obj.start_byte <= 200 else None
            if call.name == "new":
                call.name = _strip_generics(_text(obj)).split(".")[-1]
                call._makes = True
            elif obj.type == "this":
                call._recv_raw = ("self",)
            elif obj.type == "super":
                call._super = True
            elif obj.type == "identifier":
                call._recv_raw = ("var", _text(obj))
            elif obj.type.endswith("_type") or obj.type == "type_identifier":
                call._recv_raw = ("type", _text(obj))
            else:
                call._recv_raw = owner_expr(obj)
            return [call]
        return []


# ---------------------------------------------------------------- Rust


class RustExtractor(Extractor):
    def container_name(self, node):
        if node.type == "impl_item":
            tr = _field(node, "trait")
            name = _strip_generics(_text(_field(node, "type")))
            if tr is not None:
                self.bases.setdefault(name, set()).add(type_name(_text(tr), None, "rust") or _text(tr))
            return name
        if node.type == "trait_item":
            name, sup = _text(_field(node, "name")), _field(node, "bounds")
            if sup is not None:  # trait Parser: FromArgMatches + CommandFactory
                self.bases.setdefault(name, set()).update(
                    x for x in (type_name(_text(c), None, "rust") for c in sup.named_children) if x)
            return name
        return None

    def def_info(self, node, container):
        if node.type == "function_item":
            name = _text(_field(node, "name"))
            ret = _field(node, "return_type")
            sig = name + _sig(_field(node, "parameters")) + (f" -> {_sig(ret)}" if ret is not None else "")
            return name, container, "method" if container else "function", node, sig, None
        return None

    # Macros whose arguments are not code that runs here, and ones that take a pattern after the first argument.
    NOT_CODE = {"quote", "quote_spanned", "parse_quote", "parse_quote_spanned", "stringify", "concat", "include_str",
                "include_bytes", "include", "env", "option_env", "compile_error", "macro_rules", "cfg", "concat_idents"}
    WRITES_CODE = {"quote", "quote_spanned", "parse_quote", "parse_quote_spanned"}
    TAKE_PATTERN = {"matches", "assert_matches", "debug_assert_matches", "let_assert"}

    def readable(self, src):
        """The grammar leaves what is inside a macro as loose words. `assert_eq!(repo.len(), 2)` reads like the
        call it looks like once its `!` is a space, and `vec![a.b()]` like a list; nothing moves. A macro whose
        arguments are not expressions is put back."""
        self._macros: set[int] = set()  # where the names of the macros turned into calls start
        # snapbox's str![…]: the grammar takes `str` for the type and loses its way
        src = re.sub(rb"\bstr!(?=\s*[\[(])", b"    ", src)
        if b"!" not in src:
            return src
        spots = []  # (start of the name, the !, the bracket, the end, blank from here)
        arrows: dict[int, list[tuple[int, int]]] = {}  # per name's start: before `this =>`, and its =
        todo = [parse(self.lang, src).root_node]
        while todo:
            n = todo.pop()
            if n.type in ("macro_definition", "attribute_item", "inner_attribute_item"):
                continue
            kids = n.children
            for i in range(len(kids) - 2):
                if kids[i + 1].type != "!" or kids[i].type not in ("identifier", "scoped_identifier") \
                        or kids[i + 2].type != "token_tree":
                    continue
                tt, name = kids[i + 2], _text(kids[i]).rsplit("::", 1)[-1]
                if name in self.NOT_CODE or src[tt.start_byte:tt.start_byte + 1] not in b"([":
                    continue
                cut = tt.end_byte
                if name in self.TAKE_PATTERN:
                    cut = next((c.start_byte for c in tt.children if c.type == ","), cut)
                spots.append((kids[i].start_byte, kids[i + 1].start_byte, tt.start_byte, tt.end_byte, cut))
                arrows[kids[i].start_byte] = _arrows(tt, src)
            todo += [c for c in kids if not (c.type == "token_tree" and i_before(kids, c) in self.NOT_CODE)]
        for _ in range(6):
            out = bytearray(src)
            for start, bang, opened, end, cut in spots:
                out[bang] = 32
                if src[opened:opened + 1] == b"[":
                    out[start:bang] = b" " * (bang - start)
                for before, eq in arrows[start]:
                    out[before:before + 1], out[eq:eq + 2] = b"|", b"| "
                for k in range(cut, end - 1):
                    if out[k] not in b"\r\n":
                        out[k] = 32
            root = parse(self.lang, bytes(out)).root_node
            bad = set()
            todo = [root] if root.has_error else []
            while todo:
                n = todo.pop()
                if n.type == "ERROR" or n.is_missing:
                    around = [s for s in spots if s[0] <= n.start_byte and n.end_byte <= s[3]]
                    bad |= {max(around)} if around else {s for s in spots if s[0] < n.end_byte and n.start_byte < s[3]}
                todo += [c for c in n.children if c.has_error or c.is_missing]
            if not bad:
                self._macros = {s[0] for s in spots}
                return bytes(out)
            spots = [s for s in spots if s not in bad]
        return src

    def scope_names(self, node):
        t = node.type
        names: dict[str, int] = {}
        if t == "declaration_list" and node.parent.type != "mod_item":
            return None  # an impl's methods are not in scope by their bare names
        if t in ("source_file", "block", "declaration_list"):
            for st in node.named_children:
                if st.type in ("function_item", "const_item", "static_item"):
                    names[_text(_field(st, "name"))] = 0
                elif st.type == "let_declaration":  # let ov = ov(…): the name holds from here on
                    for x in pattern_names(_field(st, "pattern")):
                        names.setdefault(x, st.end_byte)
        elif t in ("function_item", "closure_expression"):
            names = dict.fromkeys(pattern_names(_field(node, "parameters")), 0)
        elif t in ("match_arm", "for_expression"):
            names = dict.fromkeys(pattern_names(_field(node, "pattern")), 0)
        elif t in ("if_expression", "while_expression"):
            todo = [_field(node, "condition")]
            while todo:
                c = todo.pop()
                if c is not None and c.type in ("let_condition", "let_chain", "binary_expression"):
                    if c.type == "let_condition":
                        names.update(dict.fromkeys(pattern_names(c), c.end_byte))
                    todo += c.named_children
        else:
            return None
        return names

    def call_info(self, node, current, recv):
        if node.type in ("token_tree", "token_repetition"):
            return self._loose_calls(node)
        if node.type != "call_expression":
            return _value_refs(node, "rust", self.parsed)
        fn = _field(node, "function")
        line = node.start_point.row + 1
        if fn is not None and fn.type == "generic_function":
            fn = _field(fn, "function")
        if fn is None or (fn.start_byte in self._macros and fn.type != "field_expression"):  # not wrap!(x).save()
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
            call = Call(_text(_field(fn, "name")), "other", None, line)
            _rust_path(call, _text(_field(fn, "path")))
            if call._path == ["Self"]:
                call.kind = "self"
            call.hint = call._path[-1] if call._path and call.kind == "other" else None
            return [call]
        return []

    def _loose_calls(self, tree: ts.Node) -> list[Call]:
        """Calls in a macro whose arguments did not read as expressions: `run(…)`, `Repo::open(…)`, `self.save(…)`."""
        up = tree.parent
        while up is not None and up.type in ("token_tree", "token_repetition", "token_repetition_pattern"):
            up = up.parent
        if up is not None and (up.type == "macro_rule" or up.type == "macro_invocation" and
                               _text(_field(up, "macro")).rsplit("::", 1)[-1] in self.WRITES_CODE):
            return self._written_calls(tree, up)
        if up is None or up.type != "macro_invocation" or \
                _text(_field(up, "macro")).rsplit("::", 1)[-1] in self.NOT_CODE:
            return []
        out, kids = [], tree.children
        for i, c in enumerate(kids[:-1]):
            if c.start_byte in self._macros or c.type != "identifier" or kids[i + 1].type != "token_tree" or not _text(kids[i + 1]).startswith("("):
                continue
            call = Call(_text(c), "bare", None, c.start_point.row + 1)
            call._pos = c.start_byte
            before = [_text(x) for x in kids[max(0, i - 12):i]]
            if before and before[-1] == ".":
                if before[-2:] != ["self", "."] or before[-3:-2] == ["."]:
                    continue
                call.kind = "self"
            elif before and before[-1] == "::":
                segs = []
                while len(before) > 1 and before[-1] == "::" and re.fullmatch(r"\w+", before[-2]):
                    segs.insert(0, before[-2])
                    before = before[:-2]
                call.kind = "other"
                _rust_path(call, "::".join(segs))
                call.hint = segs[-1] if segs else None
                if segs == ["Self"]:
                    call.kind, call.hint = "self", None
            elif before and before[-1] in ("fn", "!"):
                continue
            call._loose = True
            out.append(call)
        return out


    def _written_calls(self, tree: ts.Node, up: ts.Node) -> list[Call]:
        """Calls in the code a macro writes: `$rdr.read_byte($cx)` in macro_rules!, `::serde::de::missing(#name)` in
        quote!. They run wherever the macro is used, and only their names are known here."""
        if up.type == "macro_rule":  # not what the macro takes: ($rdr:ident, $cx:expr)
            top = tree
            while top.parent != up:
                top = top.parent
            if top != up.child_by_field_name("right"):
                return []
        out, kids = [], tree.children
        for i, c in enumerate(kids[:-1]):
            if c.type != "identifier" or kids[i + 1].type != "token_tree" or not _text(kids[i + 1]).startswith("("):
                continue
            before = [_text(x) for x in kids[max(0, i - 16):i]]
            last = before[-1] if before else ""
            if last in ("fn", "!", "#", "$") or last != "." and last != "::" and up.type != "macro_rule":
                continue
            call = Call(_text(c), "other", None, c.start_point.row + 1)
            call._pos, segs = c.start_byte, []
            while before and before[-1] == "::":
                before.pop()
                if before and re.fullmatch(r"\$?\w+", before[-1]):
                    segs.insert(0, before.pop())
            call._written = "method" if last == "." else "path" if last == "::" else "bare"
            call._path_written = [s for s in segs if s not in ("$crate", "crate", "self", "super")]
            call._loose = True
            out.append(call)
        return out


def _arrows(tree: ts.Node, src: bytes) -> list[tuple[int, int]]:
    """A macro's own `with!(self, mut this => { … })`, which reads like the closure `|mut this| { … }`: where each
    first bar and each => goes. The bars take the place of a space and of the =>, so nothing moves."""
    out, kids = [], tree.children
    for i, c in enumerate(kids):
        if c.type != "=>" or i < 2 or kids[i - 1].type != "identifier":
            continue
        k = i - 2 if kids[i - 2].type == "mutable_specifier" else i - 1
        at = kids[k].start_byte - 1
        if kids[k - 1].type == "," and src[at:at + 1] == b" ":
            out.append((at, c.start_byte))
    return out


def i_before(kids: list, tree: ts.Node) -> str:
    """The name of the macro a token tree belongs to, or ""."""
    i = next((k for k, c in enumerate(kids) if c == tree), 0)
    return _text(kids[i - 2]).rsplit("::", 1)[-1] if i >= 2 and kids[i - 1].type == "!" else ""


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


def _cs_defined(expr: str) -> bool:
    """Is this #if true for a current .NET build? Unknown switches count as off, FEATURE_… as on."""
    words = re.findall(r"\w+|&&|\|\||!=|==|[!()]", re.sub(r"//.*", "", expr))[:200]

    def name() -> bool:
        w = words.pop(0) if words else "false"
        if w == "!":
            return not name()
        if w == "(":
            v = either()
            if words and words[0] == ")":
                words.pop(0)
            return v
        return w in ("true", "NET", "NETCOREAPP", "TRACE", "DEBUG") or w.startswith("FEATURE_") \
            or bool(re.fullmatch(r"NET(COREAPP)?\d+(_\d+)?_OR_GREATER", w))

    def both() -> bool:
        v = name()
        while words and words[0] in ("&&", "==", "!="):
            op, w = words.pop(0), name()
            v = v and w if op == "&&" else (v == w) == (op == "==")
        return v

    def either() -> bool:
        v = both()
        while words and words[0] == "||":
            words.pop(0)
            w = both()
            v = v or w
        return v
    return either()


def cs_all_branches(lang: str, src: bytes) -> bytes:
    """C# with the #if lines themselves blanked and every branch kept, each byte where it was. From version 0.25
    the grammar skips what an #else holds."""
    if lang != "csharp" or b"#" not in src:
        return src
    return re.sub(rb"(?m)^[ \t]*#[ \t]*(?:if|elif|else|endif)\b[^\r\n]*", lambda m: b" " * len(m.group()), src)


def cs_branches(lines: list[str], other: bool = False) -> tuple[list[str], set[int]]:
    """The file with one branch of each #if kept and the rest blank, and which lines were blanked. The grammar
    cannot follow an #if that splits a declaration. `other` keeps the branch the first reading leaves out."""
    out, gone = list(lines), set()
    stack: list[list] = []  # [is this branch read, was one read before it, is the block around it read]
    for i, line in enumerate(lines):
        m = re.match(r"^\s*#\s*(if|elif|else|endif)\b(.*)$", line)
        if m is None:
            if stack and not (stack[-1][0] and stack[-1][2]):
                out[i] = ""
                gone.add(i)
            continue
        out[i] = ""
        word = m.group(1)
        if word == "if":
            here = _cs_defined(m.group(2))
            stack.append([here != other, here != other, not stack or (stack[-1][0] and stack[-1][2])])
        elif word == "endif" and stack:
            stack.pop()
        elif stack and word in ("elif", "else"):
            top = stack[-1]
            top[0] = not top[1] and (word == "else" or other or _cs_defined(m.group(2)))
            top[1] = top[1] or top[0]
    return out, gone


class CSharpExtractor(Extractor):
    second = False  # reading the branches the first reading left out

    def repair(self, lines):
        if not any(re.match(r"\s*#\s*if\b", x) for x in lines):
            return None
        out, self._gone = cs_branches(lines, self.second)
        return out

    def other_reading(self):
        gone = getattr(self, "_gone", None)
        if not gone or self.second:
            return
        ex = type(self)(self.path, self.lang, self.src)
        ex.second = True
        with contextlib.suppress(ParseTimeout):
            have = {(d.start, d.name) for d in self.defs}
            self.defs += [d for d in ex.run() if d.kind != "module" and d.start - 1 in gone and (d.start, d.name) not in have]
            self.defs.sort(key=lambda d: d.start)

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
            ret = _field(node, "returns") or _field(node, "type")
            sig = name + _sig(_field(node, "parameters")) + (f": {_sig(ret)}" if ret is not None else "")
            return name, container, "method", node, sig, None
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
                name = self._plain(fn)
                return [Call(name, "self", None, line)] if name != "nameof" else []
            if fn.type in ("member_access_expression", "conditional_access_expression", "member_binding_expression"):
                parts = _member_parts(fn)
                if parts is None:
                    return []
                obj, name = parts
                if obj.type == "this":
                    return [Call(name, "self", None, line)]
                return [Call(name, "other", _text(obj) if obj.type in ("identifier", "predefined_type") else None, line)]
        if t == "object_creation_expression":
            return [self._made(_field(node, "type"), line)]
        if t == "implicit_object_creation_expression":  # Repo r = new(db); => new(db); static Repo Shared { get; } = new();
            typ = self._target_type(node)
            if typ is not None:
                return [self._made(typ, line)]
            up = node.parent  # Add(new(1)), x.Limiter = new(2): the parameter's type, or what is on the left
            call = Call("new", "ctor", None, line)
            if up is not None and up.type == "argument" and up.parent.type == "argument_list":
                whole = up.parent.parent
                k = [c for c in up.parent.named_children if c.type == "argument"].index(up)
                call._new_raw = ("aparam", (whole.start_byte, whole.end_byte), k)
            elif up is not None and up.type == "assignment_expression":
                left, holder = _field(up, "left"), up.parent.parent if up.parent.type == "initializer_expression" else None
                ty = _field(holder, "type") if holder is not None else None
                call._new_raw = expr_of(left) if holder is None else ("member", ("type", _text(ty)), _text(left)) if ty is not None else None
            return [call] if getattr(call, "_new_raw", None) else []
        if t == "constructor_initializer" and current is not None and current.container:
            parents = self.base_order.get(current.container) or []
            own = any(c.type == "this" for c in node.children)
            cls = current.container if own else parents[0] if parents else None
            if cls is None:
                return []
            call = Call(cls.split("`")[0], "ctor", None, line)
            call._cls = cls
            return [call]
        if t == "argument" and self._in_nameof(node):
            return []
        return _value_refs(node, "csharp", self.parsed)

    @staticmethod
    def _in_nameof(node: ts.Node) -> bool:
        call = node.parent.parent if node.parent is not None else None
        return call is not None and call.type == "invocation_expression" and _text(_field(call, "function")) == "nameof"

    def _made(self, typ: ts.Node | None, line: int) -> Call:
        outer = None
        while typ is not None and typ.type in ("qualified_name", "alias_qualified_name", "nullable_type") and typ.named_children:
            outer = typ.named_children[0] if typ.type == "qualified_name" else outer
            typ = typ.named_children[-1] if typ.type != "nullable_type" else typ.named_children[0]
        call = Call(_strip_generics(self._plain(typ)).split(".")[-1], "ctor", None, line)
        call._outer = _strip_generics(_text(outer)).split(".")[-1] if outer is not None else None  # new Two.Handler(1)
        args = next((c for c in typ.named_children if c.type == "type_argument_list"), None) if typ is not None else None
        call._cls = f"{call.name}`{len(args.named_children)}" if args is not None else call.name
        return call

    @staticmethod
    def _target_type(node: ts.Node) -> ts.Node | None:
        """The type `new(…)` makes, where the code says it right there."""
        n, p = node, node.parent
        while p is not None and p.type in ("parenthesized_expression", "conditional_expression", "binary_expression"):
            n, p = p, p.parent
        if p is None:
            return None
        if p.type == "variable_declarator" and p.parent is not None:
            return _field(p.parent, "type")
        if p.type == "property_declaration":
            return _field(p, "type")
        if p.type in ("return_statement", "arrow_expression_clause"):
            while p is not None and p.type not in ("method_declaration", "property_declaration", "local_function_statement",
                                                   "lambda_expression", "anonymous_method_expression",
                                                   "operator_declaration", "conversion_operator_declaration"):
                p = p.parent
            if p is not None and p.type not in ("lambda_expression", "anonymous_method_expression"):
                return _field(p, "returns") or _field(p, "type")
        return None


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


def extract(path: str, src: bytes, names: JavaNames | None = None, named_as: str | None = None) -> list[Def]:
    return extract_full(path, src, names, named_as)[0]


def extract_with_health(path: str, src: bytes) -> tuple[list[Def], str]:
    """Defs, and how well the file was read: ok, recovered (read block by block) or partial
    (some block still could not be read, so methods in it may be missing)."""
    defs, health, _ = extract_full(path, src)
    return defs, health


def extract_full(path: str, src: bytes, names: JavaNames | None = None,
                 named_as: str | None = None) -> tuple[list[Def], str, FileTypes]:
    """Defs, how well the file was read, and what the file says about types (fields, module variables). `names`: what
    the repo's Java classes are called, `named_as` the path they know this file by."""
    lang = lang_for(path)
    if lang is None:
        return [], "ok", FileTypes()
    ex = EXTRACTORS[lang](path, lang, src)
    ex.java_names, ex.named_as = names, named_as or path
    defs = ex.run()
    return defs, ex.health, ex.types
