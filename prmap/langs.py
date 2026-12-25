"""Find methods and the calls inside them, for each supported language, with tree-sitter.

The output is deliberately language-neutral: a list of Def records, each with the
calls made inside it. Name resolution happens later, in analyze.py.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from functools import lru_cache

import tree_sitter as ts

from .model import Call, Def, Param  # noqa: F401 (re-exported)
from .syntax import (inner_scopes, CALL_NODES, FUNCTION_NODES, JS_FUNC_VALUES, LAMBDAS, SCOPE_DECLS, SELF_WORDS, _ancestors, _decls, _field,  # noqa: F401
                     _sig, _strip_generics, _text, _unwrap, arg_compat, call_shape, call_type_args, class_bases,
                     describe_arg, expr_of, fit, js_function_arg, marks_of, modifiers_of, params_node, parse_params,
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
        return parser(lang).parse(lambda b, _pt: src[b:b + 65536],
                                  progress_callback=lambda *_: time.monotonic() - start > seconds)
    except ValueError:
        if time.monotonic() - start > seconds:
            raise ParseTimeout(f"parsing took over {seconds:.0f}s") from None
        raise


@dataclass
class FileTypes:
    """What one file says about types, beyond its methods: read by analyze.py into a repo-wide index."""
    members: dict = field(default_factory=dict)  # class -> member -> type text (fields, properties, constants)
    class_tparams: dict = field(default_factory=dict)  # class -> its type parameters, in order
    globals: dict = field(default_factory=dict)  # module-level variable -> expression (see Extractor._bind)
    aliases: dict = field(default_factory=dict)  # named function types: name -> (type parameters, text)
    typevars: dict = field(default_factory=dict)  # Python: T = TypeVar("T", bound=X) -> X or None
    bases: dict = field(default_factory=dict)  # class -> bases found outside methods (Go embedded structs)
    interfaces: set = field(default_factory=set)  # interfaces and traits declared here
    variance: dict = field(default_factory=dict)  # class -> one letter per type parameter: o, i or n
    conversions: list = field(default_factory=list)  # C# implicit operators: (from type, to type)
    iface_methods: dict = field(default_factory=dict)  # Go interface -> (its method names, embedded interfaces)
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
        self._late_fields: dict = {}  # Python class -> self.field set outside __init__ -> the types it is given
        self._tv_variance: dict = {}  # Python TypeVar -> o, i or n
        self.base_order: dict = {}  # class -> its bases as written, the parent class first
        self._block_decls: dict = {}  # block position -> declarations in it (see _outer_scope)
        self.class_marks: dict[str, list[str]] = {}  # class -> its annotations / attributes / decorators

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
            if n in SELF_WORDS and self.lang != "go":
                return ("type", d.container) if d.container else None
            inner = [(e0 - s0, x) for s0, e0, x in self._scoped.get(n, ()) if s0 <= at < e0]
            if inner:
                what = min(inner, key=lambda t: t[0])[1]  # the innermost lambda that has it as a parameter
                if what is not None and what[0] == "raw":  # declared in a function inside this one
                    return self._bind(what[1], d, types, held, seen + (n,), at) if n not in seen else None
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
                                                            and self.lang != "go")):
                key = "self." + name
                if types.get(key):
                    return ("type", types[key])
                if key in held and key not in seen:
                    return self._bind(held[key], d, types, held, seen + (key,), at)
                return ("member", ("type", d.container), name) if d.container else None
            b = self._bind(base, d, types, held, seen, at)
            return ("member", b, name) if b else None
        if k in ("index", "iter", "await", "enter", "recv"):
            b = self._bind(e[1], d, types, held, seen, at)
            return (k, b) if b else None
        if k == "each":
            parts = [self._bind(x, d, types, held, seen, at) for x in e[1]]
            return ("each", parts) if None not in parts else None
        if k == "tuple":
            return ("tuple", [(n, self._bind(x, d, types, held, seen, at)) for n, x in e[1]])
        if k == "call":
            c = self._calls_at.get(e[1])
            return ("call", c) if c is not None else None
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
                if getattr(c, "_super", False) and parents:
                    c.hint, c.typed_receiver, c.recv_type = parents[0], True, parents[0]
        for c in calls:
            pos = getattr(c, "_pos", -1)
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
            if c.plain and c.name in d.locals:  # f() where f is a local or parameter: what it gives back
                c.callee = self._bind(("var", c.name), d, types, held, at=pos)
            info = []
            for k, a in enumerate(getattr(c, "_arg_desc", [])):
                apos = c._arg_pos[k] if k < len(getattr(c, "_arg_pos", [])) else pos
                if a is not None and a[0] == "expr":
                    b = self._bind(a[1], d, types, held, at=apos)
                    info.append(("type", b[1]) if b is not None and b[0] == "type" else ("expr", b) if b else None)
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
        d.locals = names | {p.name for p in d.params or []}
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
        if d.container and d.kind == "method" and self.lang == "python":  # self.repo = Repo() in setUp, connect, …
            late = self._late_fields.setdefault(d.container, {})
            for k in {k for k in (*types, *held) if k.startswith("self.")} - set(self.field_types.get(d.container, {})):
                b = ("type", types[k]) if types.get(k) else self._bind(held[k], d, types, held) if held.get(k) else None
                late.setdefault(k, set()).add(b[1] if b is not None and b[0] == "type" else None)
        if d.kind == "constructor" and d.container:  # self.repo = repo, this.repo = new Repo()
            mine = {}
            for k in [k for k in held if k.startswith("self.")]:
                b = self._bind(held[k], d, types, held)
                if b is not None and b[0] == "type":
                    mine[k] = b[1]
            mine.update({k: v for k, v in types.items() if k.startswith("self.") and v})
            ft = self.field_types.setdefault(d.container, {})
            for k, v in mine.items():
                ft.setdefault(k, v)
                if self.lang in ("java", "csharp"):  # a field is in scope by its bare name there
                    ft.setdefault(k[5:], v)

    def _note_types(self, node: ts.Node):
        """Declarations that are not methods but say something about types: struct fields, named
        function types, TypeVars, module-level variables."""
        t = node.type
        lang = self.lang
        ft = self.types
        if t == "struct_item":  # Rust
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
                    elif re.match(r"^(typing\.|collections\.abc\.)?Callable\[", rt):
                        ft.aliases[_text(left)] = ([], clean(rt))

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
            return [a for a in args_of(_text(ty), self.lang) if a in own] if ty is not None else []
        return list(type_params_of(self.lang, node))

    # ---- walk
    def run(self) -> list[Def]:
        tree = parse(self.lang, self.src)
        self.parsed = self.src  # the bytes the tree being walked was read from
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
            source = fixed or self.lines
            for start, end in top_level_blocks(source):
                chunk = ("\n" * start + "\n".join(source[start:end])).encode()
                t = parse(self.lang, chunk)
                self.parsed = chunk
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
            o = getattr(c, "_outer", ({}, {}))
            groups.setdefault(id(o[0]), (o, []))[1].append(c)
        for (ot, oh), calls in groups.values():
            self._bind_calls(m, calls, {**self._gtypes, **ot}, {**self._gheld, **oh})
        for name in set(self._gtypes) | {k for k, v in self._gheld.items() if v is not None}:
            b = self._bind(("var", name), m, self._gtypes, self._gheld)
            if b is not None and b[0] != "name":
                self.types.globals[name] = b
        for cls, late in self._late_fields.items():
            for k, ts in late.items():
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
        cname = self.container_name(node) if current is None else None
        if cname is not None:
            fields: dict[str, str] = {}
            body = node.child_by_field_name("body")
            if body is not None and self.lang in ("java", "csharp", "typescript", "tsx", "javascript", "python", "rust"):
                for member in body.named_children:
                    if member.type == "enum_constant":
                        # Java: ToNumberPolicy.LONG_OR_DOUBLE is the constant; with a body, its own class.
                        nm = member.child_by_field_name("name")
                        if nm is not None:
                            has_body = any(c.type == "class_body" for c in member.children)
                            fields[_text(nm)] = _text(nm) if has_body else cname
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
            ft = self.field_types.setdefault(cname, {})
            for k, v in fields.items():
                if v:
                    ft.setdefault(k, v)
                    if not k.startswith("self."):
                        ft.setdefault("self." + k, v)
            self.class_marks.setdefault(cname, marks_of(self.lang, node))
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
                self._cbounds = getattr(self, "_cbounds", {})
                self._cbounds.setdefault(cname, {}).update(type_params_of(self.lang, node))
            for child in node.children:
                self._walk(child, scope + [cname], None, None)
            return

        if current is None and node.type == "decorated_definition":
            inner = node.child_by_field_name("definition")
            if inner is not None and inner.type == "function_definition":
                self._walk(inner, scope, None, recv)  # its decorators are walked with it, below
                return

        if current is None:
            if node.type == "conversion_operator_declaration" and any(c.type == "implicit" for c in node.children):
                ps = parse_params(self.lang, node.child_by_field_name("parameters"), False) or []
                to = clean(_text(node.child_by_field_name("type")))
                if ps and ps[0].type_text and to:
                    self.types.conversions.append((ps[0].type_text, to))
            if node.type == "interface_declaration" and self.lang in ("typescript", "tsx"):
                nm = node.child_by_field_name("name")
                if nm is not None:
                    self.types.interfaces.add(_text(nm))
                    self.bases.setdefault(_text(nm), set()).update(class_bases(self.lang, node))
            if node.type in ("struct_item", "type_spec", "type_alias_declaration", "type_item",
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
                pnode = params_node(node)
                d.params = parse_params(self.lang, pnode, bool(container) or kind == "constructor")
                d.typed = self.lang != "javascript"
                d.private, d.crate_only = visibility(self.lang, node)
                d.modifiers = modifiers_of(self.lang, node)
                d.marks = marks_of(self.lang, node)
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
                if kind == "alias":
                    d.calls.extend(self.call_info(node, d, None))  # _freeze = freeze
                for child in node.children:
                    self._walk(child, scope, d, recv_var)
                self._type_receivers(d, node)
                return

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
                    c.plain = obj is None and node.type in CALL_NODES and c.kind in ("bare", "self")
                    c.type_args = call_type_args(node) if node.type in CALL_NODES else []
                    uo = _unwrap(obj) if obj is not None else None
                    if uo is not None and (uo.type in ("super", "base_expression", "base") or (
                            uo.type == "call" and _text(uo.child_by_field_name("function")) == "super")):
                        c._super = True  # super.f(), base.F(), super().f(): the parent class's method
                    elif obj is not None and _unwrap(obj) is not None and _unwrap(obj).type not in ("this", "self"):
                        c._recv_raw = expr_of(obj)
                        if c._recv_raw is not None and c._recv_raw[0] == "type" and not c.hint:
                            c.recv_type = clean(c._recv_raw[1])  # new Hono().route(), Repo{}.Save()
                            c.hint = type_name(c.recv_type, None, self.lang)
                            c.typed_receiver = bool(c.hint)
                    args = node.child_by_field_name("arguments")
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
            target.calls.extend(found)
            if current is None:
                for c in found:
                    c._in_class = scope[-1] if scope else None
                    c._outer = self._outer_scope(node)
                for c in found:
                    self.module.call_code.setdefault(c.line, self.lines[c.line - 1] if c.line <= len(self.lines) else "")
        for child in node.children:
            self._walk(child, scope, current, recv)

    def _generics(self, d: Def, node: ts.Node, pnode: ts.Node | None):
        """Type parameters of the def and of its class, so a returned T can be filled in at each call."""
        d.tparams = type_params_of(self.lang, node)
        if self.lang == "python" and self.types.typevars:
            for n in re.findall(r"\b\w+\b", d.signature):
                if n in self.types.typevars:
                    d.tparams.setdefault(n, self.types.typevars[n])
        if d.container:
            d.ctparams = list(self.types.class_tparams.get(d.container, []))
            for k, v in getattr(self, "_cbounds", {}).get(d.container, {}).items():
                d.tparams.setdefault(k, v)  # a class parameter's bound counts inside its methods too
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
PUT_IN = {"argument_list", "keyword_argument", "list", "tuple", "dictionary", "set", "pair"}  # Python


def _value_refs(node: ts.Node, skip: dict, member: str, src: bytes) -> list[Call]:
    """Go and Python: the names and `x.name`s directly under `node` that are used as values. That is how a
    function is passed, stored, returned or applied without being called on the spot: reg(s.handle),
    {"save": handler}, Opts{Fn: run}, return s.serve, @login_required. Most names are ordinary variables;
    resolve.py links only those it can prove to be a function or method of the repo."""
    fields = skip.get(node.type, ())
    if fields is None:
        return []
    kids = node.named_children
    if node.type in ("literal_value", "keyed_element"):  # Go T{a, B: c}: each value sits in a literal_element
        kids = [x for c in (kids[-1:] if node.type == "keyed_element" else kids) if c.type == "literal_element"
                for x in c.named_children]
    kids = [c for c in kids if c.type in ("identifier", member)]
    if not kids:
        return []
    left_out = [_field(node, f) for f in fields]
    out = []

    def text(n: ts.Node | None) -> str:  # node.text is slow, and this runs for every name in the repo
        return src[n.start_byte:n.end_byte].decode("utf-8", "replace") if n is not None else ""
    for c in kids:
        store = False
        if any(x is not None and x == c for x in left_out):
            if c.type != "attribute" or node.type not in ("assignment", "augmented_assignment"):
                continue
            store = True  # self.debug = x runs a property's setter
        call = Call("", "ref", None, c.end_point.row + 1)
        call.value = ("store" if store else "applied" if node.type == "decorator"
                      else "arg" if node.type in PUT_IN else "read")
        call._pos = c.start_byte
        if c.type == "identifier":
            if text(c) in SELF_WORDS and member == "attribute":
                continue
            call.name, call.plain = text(c), True
        else:
            obj = c.child_by_field_name("object") or c.child_by_field_name("operand")
            call.name = text(c.child_by_field_name("attribute") or c.child_by_field_name("field"))
            call.receiver = text(obj) if obj is not None and obj.end_byte - obj.start_byte <= 200 else None
            inner = _unwrap(obj) if obj is not None else None
            if inner is not None and inner.type == "identifier":
                x = text(inner)
                call._recv_raw = ("self",) if x in SELF_WORDS else ("var", x)
                out.append(call)
                continue
            if inner is not None and inner.type == "call" and _text(_field(inner, "function")) == "super":
                call._super = True
            else:
                call._recv_raw = expr_of(obj)
        out.append(call)
    if node.type == "argument_list" and node.parent is not None and node.parent.type == "call" \
            and _text(_field(node.parent, "function")) in ("isinstance", "issubclass"):
        for c in out:
            c.value = "read"  # names a class without making one
    return out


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
        return _value_refs(node, PY_NOT_VALUES, "attribute", self.parsed)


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
            refs = _value_refs(node, GO_NOT_VALUES, "selector_expression", self.parsed)
            for r in refs:
                r.value = "arg"
            if g is not None and g.type == "type_identifier":
                return [Call(_text(g), "bare", None, node.start_point.row + 1), *refs]
            if g is not None and g.type == "qualified_type":
                return [Call(_text(_field(g, "name")), "other", _text(_field(g, "package")), node.start_point.row + 1),
                        *refs]
        return _value_refs(node, GO_NOT_VALUES, "selector_expression", self.parsed)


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
            ret = _field(node, "type")
            sig = name + _sig(_field(node, "parameters")) + (f": {_sig(ret)}" if ret is not None else "")
            return name, container, "method", node, sig, None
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
                self.bases.setdefault(name, set()).add(type_name(_text(tr), None, "rust") or _text(tr))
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
            # Router::<()>::new(): drop the turbofish before taking the last segment
            head = re.sub(r"::<.*>$|<.*>$", "", path).split("::")[-1]
            return [Call(name, "other", head or None, line)]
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
    defs, health, _ = extract_full(path, src)
    return defs, health


def extract_full(path: str, src: bytes) -> tuple[list[Def], str, FileTypes]:
    """Defs, how well the file was read, and what the file says about types (fields, module variables)."""
    lang = lang_for(path)
    if lang is None:
        return [], "ok", FileTypes()
    ex = EXTRACTORS[lang](path, lang, src)
    defs = ex.run()
    return defs, ex.health, ex.types
