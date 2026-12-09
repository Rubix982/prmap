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

from .typetext import Ctx, args_of, clean, compat_lambda, compat_lit, compat_type, type_name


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
    recv_expr: tuple | None = None  # what the receiver is, to be typed later (see Extractor._bind)
    recv_type: str | None = None  # the receiver's type as written, generics kept: Box<Repo>
    arg_info: list = field(default_factory=list)  # per positional argument, see describe_arg()
    type_args: list = field(default_factory=list)  # Get<Repo>(), get::<Repo>(): explicit type arguments
    plain: bool = False  # called by its bare name, f() or Method(), with no receiver
    callee: tuple | None = None  # f() where f is a local or parameter: what f is (see Extractor._bind)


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
    returns: str | None = None  # the type it returns as written (ValueTask<TResult>), declared or plainly built
    bases: set = field(default_factory=set)  # the container's base classes and interfaces
    tparams: dict = field(default_factory=dict)  # its own type parameters -> their bound (T extends Base)
    ctparams: list = field(default_factory=list)  # its class's type parameters, in order (Box<T>: [T])
    this_type: str | None = None  # C# extension methods: the type of the `this` parameter
    var_types: dict = field(default_factory=dict)  # parameters and locals with a written type
    modifiers: set = field(default_factory=set)  # static, abstract, virtual, override, ... as written
    ret_text: str | None = None  # the return type exactly as declared, void and Task included
    locals: set = field(default_factory=set)  # every name bound inside it: f() then calls the local, not a def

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
        self._tv_variance: dict = {}  # Python TypeVar -> o, i or n
        self.base_order: dict = {}  # class -> its bases as written, the parent class first
        self._block_decls: dict = {}  # block position -> declarations in it (see _outer_scope)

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
                return min(inner, key=lambda t: t[0])[1]  # the innermost lambda that has it as a parameter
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
        if k in ("index", "iter", "await"):
            b = self._bind(e[1], d, types, held, seen, at)
            return (k, b) if b else None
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
            if raw is not None and c.kind == "other" and not c.typed_receiver:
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
        self._bind_calls(d, d.calls, types, held)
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
                                ft.bases.setdefault(name, set()).add(base)
                                self.bases.setdefault(name, set()).add(base)
                            continue
                        for fn in fnames:
                            fields["self." + _text(fn)] = clean(_text(fty))
            elif ty is not None and ty.type == "function_type":
                ft.aliases[name] = (list(type_params_of(lang, node)), clean(_text(ty)))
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
            words = [_text(p).split()[0] for p in (tp.named_children if tp is not None else []) if p.type == "type_parameter"]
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
        self.health = "ok"
        fixed = self.repair(self.lines) if tree.root_node.has_error else None
        if fixed is not None:
            t2 = parse(self.lang, "\n".join(fixed).encode())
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
                t = parse(self.lang, chunk)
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
            self.bases.setdefault(cname, set()).update(class_bases(self.lang, node))
            self.base_order.setdefault(cname, class_bases(self.lang, node, ordered=True))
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
                d.returns = returns_of(self.lang, node, container, kind)
                d.ret_text = declared_return(self.lang, node)
                d.bases = self.bases.setdefault(container, set()) if container else set()
                self._generics(d, node, pnode)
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
                else:
                    c.plain = True
            target.calls.extend(found)
            if current is None:
                for c in found:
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


# ---------------------------------------------------------------- what type a value has

CALL_NODES = {"call", "call_expression", "invocation_expression", "method_invocation"}
NEW_NODES = {"new_expression", "object_creation_expression"}
LAMBDAS = {"lambda", "arrow_function", "function_expression", "func_literal", "lambda_expression", "closure_expression"}
TEXT_LITS = {"string", "string_literal", "interpreted_string_literal", "raw_string_literal", "template_string",
             "verbatim_string_literal", "interpolated_string_expression", "concatenated_string", "char_literal",
             "character_literal", "rune_literal"}
FLOAT_LITS = {"float", "float_literal", "real_literal", "decimal_floating_point_literal"}
NUM_LITS = {"integer", "float", "number", "int_literal", "float_literal", "integer_literal", "decimal_integer_literal",
            "decimal_floating_point_literal", "hex_integer_literal", "real_literal", "imaginary_literal"}
BOOL_LITS = {"true", "false", "boolean_literal"}
NULL_LITS = {"none", "null", "nil", "null_literal", "undefined"}
MEMBER_NODES = {"attribute", "member_expression", "selector_expression", "field_expression",
                "member_access_expression", "field_access"}
INDEX_NODES = {"subscript", "index_expression", "element_access_expression", "array_access", "subscript_expression"}
CAST_NODES = {"cast_expression", "as_expression", "type_cast_expression", "type_assertion_expression",
              "satisfies_expression"}
SELF_WORDS = {"self", "this", "cls"}
RETURN_FIELDS = {"python": "return_type", "javascript": "return_type", "typescript": "return_type", "tsx": "return_type",
                 "go": "result", "java": "type", "rust": "return_type", "csharp": "returns"}


def _unwrap(node: ts.Node) -> ts.Node:
    while node is not None and (node.type in ("await_expression", "parenthesized_expression", "await", "try_expression",
                                              "non_null_expression")
                                or (node.type == "postfix_unary_expression" and _text(node).endswith("!"))):
        kids = node.named_children
        if not kids:
            break
        node = kids[-1]
    return node


def receiver_node(node: ts.Node) -> ts.Node | None:
    fn = node.child_by_field_name("function")
    if fn is None and node.type == "method_invocation":
        return node.child_by_field_name("object")
    if fn is not None and fn.type == "generic_function":  # Rust x.get::<T>()
        fn = fn.child_by_field_name("function")
    if fn is None:
        return None
    return (fn.child_by_field_name("object") or fn.child_by_field_name("operand")
            or fn.child_by_field_name("value") or fn.child_by_field_name("expression"))


def call_type_args(node: ts.Node) -> list[str]:
    """Get<Repo>(), get::<Repo>(), this.<Repo>get(), get<Repo>(): the type arguments written at the call."""
    ta = node.child_by_field_name("type_arguments")
    fn = node.child_by_field_name("function")
    if ta is None and fn is not None:
        if fn.type == "generic_function":
            ta = fn.child_by_field_name("type_arguments")
        else:
            g = fn if fn.type == "generic_name" else fn.child_by_field_name("name")
            if g is not None and g.type == "generic_name":
                ta = next((c for c in g.named_children if c.type == "type_argument_list"), None)
    if ta is None:
        return []
    return [clean(_text(c)) for c in ta.named_children if clean(_text(c))]


def _member_parts(n: ts.Node) -> tuple[ts.Node, str] | None:
    base = (n.child_by_field_name("object") or n.child_by_field_name("value") or n.child_by_field_name("operand")
            or n.child_by_field_name("expression"))
    prop = (n.child_by_field_name("property") or n.child_by_field_name("attribute") or n.child_by_field_name("field")
            or n.child_by_field_name("name"))
    if base is None or prop is None:
        return None
    if prop.type == "generic_name":
        prop = next((c for c in prop.named_children if c.type == "identifier"), prop)
    return base, _text(prop)


def expr_of(node: ts.Node | None, depth: int = 0) -> tuple | None:
    """What an expression is, as far as typing it goes: ("var", x), ("self",), ("member", e, name),
    ("call", position), ("type", text) for new X(), X{} and casts, ("index", e) for e[i]; None otherwise."""
    if node is None or depth > 12:
        return None
    n = _unwrap(node)
    if n is None:
        return None
    t = n.type
    if t == "unary_expression":  # Go &x, *x
        op = n.child_by_field_name("operator")
        if op is None or _text(op) not in ("&", "*"):
            return None
        return expr_of(n.child_by_field_name("operand") or n.child_by_field_name("argument"), depth + 1)
    if t == "reference_expression":  # Rust &x
        return expr_of(n.child_by_field_name("value"), depth + 1)
    if t in ("identifier", "self", "this", "this_expression"):
        x = _text(n)
        return ("self",) if x in SELF_WORDS or t != "identifier" else ("var", x)
    if t in MEMBER_NODES:
        parts = _member_parts(n)
        b = expr_of(parts[0], depth + 1) if parts else None
        return ("member", b, parts[1]) if b else None
    if t == "scoped_identifier":  # Rust Type::CONST, Self::DEFAULT
        path, name = n.child_by_field_name("path"), n.child_by_field_name("name")
        if path is None or name is None:
            return None
        head = re.sub(r"::<.*>$|<.*>$", "", _text(path)).split("::")[-1]
        return ("member", ("self",) if head == "Self" else ("var", head), _text(name))
    if t in CALL_NODES:
        return ("call", (n.start_byte, n.end_byte))
    if t in NEW_NODES:
        ty = n.child_by_field_name("constructor") or n.child_by_field_name("type")
        return ("type", _text(ty)) if ty is not None else None
    if t in ("composite_literal", "struct_expression"):
        ty = n.child_by_field_name("type") or n.child_by_field_name("name")
        return ("type", _text(ty)) if ty is not None else None
    if t in CAST_NODES:
        ty = n.child_by_field_name("type") or n.child_by_field_name("right")
        if ty is None and len(n.named_children) == 2:
            ty = n.named_children[1]  # TypeScript `x as Repo`
        return ("type", _text(ty)) if ty is not None else None
    if t == "tuple_expression":  # C# (callback, state), (a: 1, b: x)
        items = []
        for k, el in enumerate(n.named_children):
            nm = el.child_by_field_name("name")
            val = el.named_children[-1] if el.named_children else el
            name = _text(nm) if nm is not None else (_text(val) if val.type == "identifier" else f"Item{k + 1}")
            items.append((name, expr_of(val, depth + 1)))
        return ("tuple", items)
    if t == "default_expression":
        ty = n.child_by_field_name("type")
        return ("type", _text(ty)) if ty is not None else None
    if t in INDEX_NODES:
        base = (n.child_by_field_name("value") or n.child_by_field_name("operand") or n.child_by_field_name("expression")
                or n.child_by_field_name("array") or n.child_by_field_name("object")
                or (n.named_children[0] if n.named_children else None))
        b = expr_of(base, depth + 1)
        return ("index", b) if b else None
    return None


def _cs_value(declarator: ts.Node) -> ts.Node | None:
    """C# and Java put a declarator's value in a field (Java) or as the child after the name (C#)."""
    v = declarator.child_by_field_name("value")
    if v is not None:
        return v
    name = declarator.child_by_field_name("name")
    after = [c for c in declarator.named_children if name is not None and c.start_byte > name.end_byte
             and c.type not in ("bracketed_argument_list", "equals_value_clause")]
    eq = next((c for c in declarator.named_children if c.type == "equals_value_clause"), None)
    if eq is not None and eq.named_children:
        return eq.named_children[-1]
    return after[-1] if after else None


def _lambda_param_names(lam: ts.Node) -> list[str]:
    ps = lam.child_by_field_name("parameters") or lam.child_by_field_name("parameter")
    if ps is None:
        return [_text(c) for c in lam.children[:3] if c.type in ("implicit_parameter", "identifier")][:1]
    if ps.type in ("identifier", "implicit_parameter"):
        return [_text(ps)]
    out = []
    for p in ps.named_children:
        n = p.child_by_field_name("name") or p.child_by_field_name("pattern")
        if n is None and p.type in ("identifier", "implicit_parameter"):
            n = p
        if n is not None and n.type in ("identifier", "implicit_parameter"):
            out.append(_text(n))
    return out


def _lambda_param_types(lam: ts.Node) -> list[str | None]:
    """Types written on a lambda's parameters: (CancellationToken ct) => …, (r: Repo) => …, |r: &Repo| …"""
    ps = lam.child_by_field_name("parameters") or lam.child_by_field_name("parameter")
    if ps is None or ps.type in ("identifier", "implicit_parameter"):
        return []
    out = []
    for p in ps.named_children:
        ty = p.child_by_field_name("type")
        if ty is not None and ty.type == "type_annotation" and ty.named_children:
            ty = ty.named_children[0]
        out.append(clean(_text(ty)) if ty is not None else None)
    return out


def _note_held(lang: str, n: ts.Node, held: dict, names: set):
    """Variables bound from an expression (repo = get_repo(), for r in self.repos, x := &Repo{}):
    variable -> what it was bound to, typed later. A variable bound twice to different things is left out."""
    t = n.type

    def put(key: str | None, e):
        if not key:
            return
        if not key.startswith("self."):
            names.add(key)
        if e is None:
            return
        if key in held and held[key] != e:
            held[key] = None
        else:
            held.setdefault(key, e)

    def target(node: ts.Node | None) -> str | None:
        if node is None:
            return None
        if node.type == "identifier":
            return _text(node)
        if node.type in MEMBER_NODES:
            parts = _member_parts(node)
            if parts and _text(parts[0]) in SELF_WORDS:
                return "self." + parts[1]
        return None

    if t == "assignment" and lang == "python":
        left = n.child_by_field_name("left")
        if left is not None and left.type in ("pattern_list", "tuple_pattern"):
            for c in left.named_children:
                if c.type == "identifier":
                    names.add(_text(c))
            return
        put(target(left), expr_of(n.child_by_field_name("right")))
    elif t in ("for_statement", "for_in_clause") and lang == "python":
        left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
        e = expr_of(right)
        if left is not None and left.type == "identifier":
            put(_text(left), ("iter", e) if e else None)
        elif left is not None:
            for c in left.named_children:
                if c.type == "identifier":
                    names.add(_text(c))
    elif t == "as_pattern" and lang == "python":
        alias = n.child_by_field_name("alias")
        if alias is not None:
            names.add(_text(alias).strip())
    elif t == "variable_declarator" and lang in ("javascript", "typescript", "tsx"):
        name = n.child_by_field_name("name")
        if name is not None and name.type == "identifier":
            put(_text(name), expr_of(n.child_by_field_name("value")))
    elif t in ("assignment_expression",):
        put(target(n.child_by_field_name("left")), expr_of(n.child_by_field_name("right")))
    elif t == "for_in_statement":
        left = n.child_by_field_name("left")
        if left is not None and left.type == "identifier":
            of = any(c.type == "of" for c in n.children)
            e = expr_of(n.child_by_field_name("right"))
            put(_text(left), ("iter", e) if of and e else None)
    elif t == "let_declaration":
        pat = n.child_by_field_name("pattern")
        if pat is not None and pat.type == "identifier":
            put(_text(pat), expr_of(n.child_by_field_name("value")))
        elif pat is not None:
            for c in pat.named_children:
                if c.type == "identifier":
                    names.add(_text(c))
    elif t == "for_expression":
        pat = n.child_by_field_name("pattern")
        if pat is not None and pat.type == "identifier":
            e = expr_of(n.child_by_field_name("value"))
            put(_text(pat), ("iter", e) if e else None)
    elif t in ("short_var_declaration", "assignment_statement"):
        left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
        ls = [c for c in left.named_children] if left is not None else []
        rs = [c for c in right.named_children] if right is not None else []
        for i, c in enumerate(ls):
            if c.type != "identifier":
                continue
            if len(ls) == len(rs):
                put(_text(c), expr_of(rs[i]))
            elif i == 0 and len(rs) == 1:
                put(_text(c), expr_of(rs[0]))  # repo, err := NewRepo()
            else:
                names.add(_text(c))
    elif t == "var_spec":
        ids = [c for c in n.children if c.type == "identifier"]
        val = n.child_by_field_name("value")
        vals = val.named_children if val is not None else []
        for i, c in enumerate(ids):
            put(_text(c), expr_of(vals[i]) if i < len(vals) else None)
    elif t == "range_clause":
        left = n.child_by_field_name("left")
        ids = left.named_children if left is not None else []
        e = expr_of(n.child_by_field_name("right"))
        for i, c in enumerate(ids):
            if c.type == "identifier":
                put(_text(c), ("iter", e) if i == 1 and e else None)
    elif t == "variable_declarator" and lang in ("java", "csharp"):
        name = n.child_by_field_name("name")
        if name is not None:
            put(_text(name), expr_of(_cs_value(n)))
    elif t == "foreach_statement":  # C#
        left = n.child_by_field_name("left")
        if left is not None and left.type == "identifier":
            e = expr_of(n.child_by_field_name("right"))
            put(_text(left), ("iter", e) if e else None)
    elif t == "enhanced_for_statement":  # Java
        name = n.child_by_field_name("name")
        if name is not None:
            e = expr_of(n.child_by_field_name("value"))
            put(_text(name), ("iter", e) if e else None)
    elif t in LAMBDAS:
        for x in _lambda_param_names(n):
            names.add(x)


HELD_NODES = {"assignment", "for_statement", "for_in_clause", "as_pattern", "variable_declarator",
              "assignment_expression", "for_in_statement", "let_declaration", "for_expression", "short_var_declaration",
              "assignment_statement", "var_spec", "range_clause", "foreach_statement", "enhanced_for_statement"} | LAMBDAS
SHALLOW_STOP = {"function_definition", "function_declaration", "method_definition", "class_definition",
                "class_declaration", "function_item", "impl_item", "statement_block", "block"} | LAMBDAS


def _decls(lang: str, node: ts.Node, container: str | None, out: dict[str, str], held: dict | None = None,
           names: set | None = None, shallow: bool = False):
    """Fill `out` with variable -> type text from declarations under `node` (parameters, locals, fields).
    Variables bound from an expression go into `held` (see _note_held), every bound name into `names`.
    `shallow` stays out of function bodies (for module-level variables)."""
    held = {} if held is None else held
    names = set() if names is None else names
    stack = [node]
    while stack:
        n = stack.pop()
        t = n.type
        if shallow and n is not node and t in SHALLOW_STOP:
            continue
        if n is not node and t in ("function_definition", "function_declaration", "function_item"):
            fname = n.child_by_field_name("name")
            if fname is not None:
                names.add(_text(fname))  # a nested function: calls to it are not calls to a def elsewhere
        name = typ = None
        if t in HELD_NODES:
            _note_held(lang, n, held, names)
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
                    if typ is not None:
                        out["self." + _text(left.child_by_field_name("attribute"))] = clean(_text(typ)) or ""
                elif left is not None and left.type == "identifier":
                    name = left
        elif lang in ("javascript", "typescript", "tsx"):
            if t in ("required_parameter", "optional_parameter", "public_field_definition"):
                name = n.child_by_field_name("pattern") or n.child_by_field_name("name")
                ta = n.child_by_field_name("type")
                typ = ta.named_children[0] if ta is not None and ta.named_children else None
                value = n.child_by_field_name("value")
                if typ is None and value is not None and value.type == "new_expression":
                    typ = value.child_by_field_name("constructor")
            elif t == "variable_declarator":
                name, value = n.child_by_field_name("name"), n.child_by_field_name("value")
                ta = n.child_by_field_name("type")
                if ta is not None and ta.named_children:
                    typ = ta.named_children[0]
                elif value is not None and value.type == "new_expression":
                    typ = value.child_by_field_name("constructor")
        elif lang == "java":
            if t in ("formal_parameter", "local_variable_declaration", "field_declaration", "spread_parameter"):
                typ = n.child_by_field_name("type") or next((c for c in n.named_children if c.type.endswith("type")
                                                              or c.type == "type_identifier"), None)
                if typ is not None and _text(typ) == "var":
                    typ = None
                if t in ("formal_parameter", "spread_parameter"):
                    name = n.child_by_field_name("name") or next(
                        (c.child_by_field_name("name") for c in n.named_children if c.type == "variable_declarator"), None)
                else:
                    for d in n.named_children:
                        if d.type == "variable_declarator" and typ is not None:
                            key = _text(d.child_by_field_name("name"))
                            names.add(key)
                            out[("self." + key) if t == "field_declaration" else key] = clean(_text(typ)) or ""
                            if t == "field_declaration":
                                out.setdefault(key, out["self." + key])
                    typ = None
            elif t == "enhanced_for_statement":
                typ, name = n.child_by_field_name("type"), n.child_by_field_name("name")
                if typ is not None and _text(typ) == "var":
                    typ = None
        elif lang == "csharp":
            if t == "local_function_statement" and n is not node:
                fname = n.child_by_field_name("name")
                ret = clean(_text(n.child_by_field_name("type"))) or "void"
                ps = [p.type_text or "object" for p in parse_params(lang, n.child_by_field_name("parameters"), False) or []]
                if fname is not None:
                    out[_text(fname)] = (f"Action<{', '.join(ps)}>" if ps else "Action") if ret == "void" else \
                        f"Func<{', '.join(ps + [ret])}>"
                    names.add(_text(fname))
            if t == "parameter":
                name, typ = n.child_by_field_name("name"), n.child_by_field_name("type")
            elif t == "variable_declaration":
                typ = n.child_by_field_name("type")
                field_decl = n.parent is not None and n.parent.type in ("field_declaration", "event_field_declaration")
                for d in n.named_children:
                    if d.type != "variable_declarator":
                        continue
                    key = _text(d.child_by_field_name("name"))
                    names.add(key)
                    tt = typ
                    if typ is not None and typ.type == "implicit_type":  # var x = new Foo()
                        val = next((c for c in d.named_children if c.type == "object_creation_expression"), None)
                        tt = val.child_by_field_name("type") if val is not None else None
                    if tt is not None:
                        out[key] = clean(_text(tt)) or ""
                        if field_decl:
                            out["self." + key] = out[key]
                typ = None
            elif t == "property_declaration":
                name, typ = n.child_by_field_name("name"), n.child_by_field_name("type")
            elif t == "foreach_statement":
                typ, name = n.child_by_field_name("type"), n.child_by_field_name("left")
                if typ is not None and typ.type == "implicit_type":
                    typ = None
        elif lang == "go":
            if t in ("parameter_declaration", "var_spec", "variadic_parameter_declaration"):
                typ = n.child_by_field_name("type")
                for c in n.children:
                    if c.type == "identifier" and typ is not None:
                        v = _text(typ)
                        out[_text(c)] = clean(("[]" + v) if t == "variadic_parameter_declaration" else v) or ""
                        names.add(_text(c))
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
            if t in ("parameter", "let_declaration", "static_item", "const_item"):
                name = n.child_by_field_name("pattern") or n.child_by_field_name("name")
                typ = n.child_by_field_name("type")
                value = n.child_by_field_name("value")
                if typ is None and value is not None and value.type == "call_expression":
                    fn = value.child_by_field_name("function")
                    if fn is not None and fn.type == "scoped_identifier":
                        p = fn.child_by_field_name("path")
                        typ = (p.child_by_field_name("type") or p) if p is not None and p.type == "generic_type" else p
                if name is not None and name.type not in ("identifier",):
                    name = next((c for c in name.named_children if c.type == "identifier"), None)
        if name is not None and typ is not None:
            tx = clean(_text(typ))
            if tx and tx != "var":
                out[_text(name)] = tx
                names.add(_text(name))
        elif name is not None and name.type in ("identifier",):
            names.add(_text(name))
        stack.extend(n.children)


def returns_of(lang: str, node: ts.Node, container: str | None, kind: str) -> str | None:
    """The type a function gives back, as written: declared, or plain from `return Repo()`, `return new Repo()`,
    `return &Repo{}` or `return self`."""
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
            t = clean(_text(rt))
            if t is None or t in ("void", "None", "Unit", "()"):
                return None
            return re.sub(r"\bSelf\b", container, t) if container else t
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
                ty = e.child_by_field_name("constructor") or e.child_by_field_name("type")
                return clean(_text(ty)) if ty is not None else None
            if e.type in ("composite_literal", "struct_expression"):
                ty = e.child_by_field_name("type") or e.child_by_field_name("name")
                t = clean(_text(ty)) if ty is not None else None
                return container if t == "Self" else t
            if e.type == "call" and lang == "python":
                fn = e.child_by_field_name("function")
                if fn is not None and fn.type == "identifier" and _text(fn)[:1].isupper():
                    return _text(fn)
                if fn is not None and fn.type == "identifier" and _text(fn) == "cls" and container:
                    return container  # a classmethod's `return cls(...)`
            if container and (e.type in ("this", "self") or (e.type == "identifier" and _text(e) == "self")):
                return container  # a fluent method: builder.a().b()
        stack.extend(n.children)
    return None


def declared_return(lang: str, node: ts.Node) -> str | None:
    f = RETURN_FIELDS.get(lang)
    rt = node.child_by_field_name(f) if f else None
    if rt is not None and rt.type == "type_annotation" and rt.named_children:
        rt = rt.named_children[0]
    if rt is not None and rt.type == "parameter_list":
        first = next((c for c in rt.named_children if c.type == "parameter_declaration"), None)
        rt = first.child_by_field_name("type") if first is not None else None
    return clean(_text(rt)) if rt is not None else None


def type_params_of(lang: str, node: ts.Node) -> dict[str, str | None]:
    """A declaration's own type parameters and their bounds: <T extends Base> -> {T: Base}, [T any] -> {T: None}."""
    out: dict[str, str | None] = {}
    tp = node.child_by_field_name("type_parameters") or next(
        (c for c in node.children if c.type in ("type_parameter_list", "type_parameters")), None)
    if tp is None:
        return out
    for p in tp.named_children:
        if p.type in ("lifetime", "comment"):
            continue
        nm = p.child_by_field_name("name") or p.child_by_field_name("left")
        names = [nm] if nm is not None else [c for c in p.named_children if c.type in ("identifier", "type_identifier")][:1]
        if p.type == "type_parameter_declaration":  # Go: [K, V any]
            names = [c for c in p.children if p.field_name_for_child(p.children.index(c)) == "name"] or names
        if lang == "python":
            names = [next((c for c in p.named_children if c.type == "identifier"), p)]
        bound = (p.child_by_field_name("constraint") or p.child_by_field_name("bounds")
                 or (p.child_by_field_name("type") if lang == "go" else None)
                 or next((c for c in p.named_children if c.type in ("type_bound", "constraint", "trait_bounds",
                                                                     "type_constraint")), None))
        btext = None
        if bound is not None:
            btext = re.sub(r"^(extends|:)\s*", "", clean(_text(bound)) or "").split("&")[0].split("+")[0].strip() or None
            if btext in ("any", "comparable", "interface{}"):
                btext = None
        for n in names:
            if n is not None:
                out[_text(n).split(":")[0].strip()] = btext
    for clause in node.children:  # C#: where T : Base
        if clause.type == "type_parameter_constraints_clause":
            kids = clause.named_children
            if kids and kids[0].type == "identifier" and _text(kids[0]) in out:
                for c in kids[1:]:
                    ty = c.child_by_field_name("type")
                    if ty is not None:
                        out[_text(kids[0])] = clean(_text(ty))
                        break
    return out


def describe_arg(a: ts.Node):
    """What an argument is, as far as the syntax says: ("lit", text|number|bool|null), ("lambda", n parameters,
    gives a value?), ("classref", Repo) for Repo.class and typeof(Repo), ("expr", e) to be typed, or None."""
    if a.type == "argument" and a.named_children:  # C#
        a = a.named_children[-1]
    a = _unwrap(a)
    if a is None:
        return None
    t = a.type
    if t in TEXT_LITS:
        return ("lit", "text")
    if t in NUM_LITS:
        txt = _text(a)
        decimal = t in FLOAT_LITS or (t == "number" and "." in txt and not txt.lower().startswith("0x"))
        return ("lit", "number", "float" if decimal else "int")
    if t in BOOL_LITS:
        return ("lit", "bool")
    if t in NULL_LITS:
        return ("lit", "null")
    if t == "default_expression" and a.child_by_field_name("type") is None:
        return ("lit", "default")  # C#'s bare `default`: no type of its own
    if t in LAMBDAS:
        ps = a.child_by_field_name("parameters") or a.child_by_field_name("parameter")
        if ps is None:
            n = 1 if any(c.type in ("implicit_parameter", "identifier") for c in a.children[:3]) else 0
        elif ps.type in ("identifier", "implicit_parameter"):
            n = 1
        else:
            n = len([c for c in ps.named_children if c.type not in ("comment",)])
        is_async = any(_text(c) == "async" for c in a.children[:4])
        return ("lambda", n, _lambda_gives_value(a), {"async": is_async, "rets": _lambda_returns(a)})
    if t == "class_literal" and a.named_children:
        return ("classref", _text(a.named_children[0]))
    if t == "typeof_expression":
        ty = a.child_by_field_name("type")
        return ("classref", _text(ty)) if ty is not None else None
    e = expr_of(a)
    return ("expr", e) if e else None


def _ret_expr(e: ts.Node | None):
    if e is None:
        return None
    if e.type in ("await_expression", "await") and e.named_children:
        inner = expr_of(e.named_children[-1])
        return ("await", inner) if inner else None
    return expr_of(e)


def _lambda_returns(lam: ts.Node) -> list:
    """What a lambda hands back, as expressions to type later: its body when that is an expression,
    else each `return x` (not those of lambdas nested inside it)."""
    body = lam.child_by_field_name("body")
    if body is None:
        return []
    if body.type not in ("block", "statement_block"):
        e = _ret_expr(body)
        return [e] if e else []
    out, stack = [], list(body.children)
    while stack:
        n = stack.pop()
        if n.type in LAMBDAS or n.type in ("local_function_statement", "function_declaration"):
            continue
        if n.type == "return_statement" and n.named_children:
            e = _ret_expr(n.named_children[0])
            if e is None:
                return []  # one return we cannot read: the lambda's result type is not known
            out.append(e)
            continue
        stack.extend(n.children)
    return out


def _lambda_gives_value(lam: ts.Node):
    """What calling this lambda gives back, as far as overloads care: True (a value), False (an async
    lambda that returns nothing: a bare Task), "void" (a plain lambda that returns nothing), or None.
    A plain lambda that returns a call may be handing back a Task itself (`ct => { Log(); return Run(ct); }`
    where Run gives a ValueTask), so only a returned literal counts as a value there."""
    body = lam.child_by_field_name("body")
    if body is None:
        return None
    is_async = any(_text(c) == "async" for c in lam.children[:4])
    lits = TEXT_LITS | NUM_LITS | BOOL_LITS
    if body.type not in ("block", "statement_block"):
        # `x => 42` gives a value; `x => task`, `x => Run()` may be a Task themselves.
        e = _unwrap(body)
        if e is not None and e.type == "default_expression" and e.child_by_field_name("type") is None:
            return "default"
        return True if e is not None and e.type in lits else None
    returned, throws = [], False
    stack = list(body.children)
    while stack:
        n = stack.pop()
        if n.type in LAMBDAS or n.type in ("local_function_statement", "function_declaration"):
            continue
        if n.type == "return_statement":
            returned.append(n.named_children[0] if n.named_children else None)
        if n.type in ("throw_statement", "throw_expression"):
            throws = True
        stack.extend(n.children)
    values = [e for e in returned if e is not None]
    if values and all(_unwrap(e) is not None and _unwrap(e).type in ("default_expression", "null_literal")
                      and _unwrap(e).child_by_field_name("type") is None for e in values):
        return "default"  # only `return default`: nothing to infer a result type from
    if values:
        if is_async:
            return True
        return True if all(_unwrap(e) is not None and _unwrap(e).type in lits for e in values) else None
    if is_async:
        return False
    last = [c for c in body.named_children if c.type != "comment"]
    if throws and last and last[-1].type in ("throw_statement", "expression_statement") and "throw" in _text(last[-1])[:6]:
        return "default"  # it only throws: it fits any delegate, but gives nothing to infer a result type from
    return "void"


def class_bases(lang: str, node: ts.Node, ordered: bool = False):
    """What a class extends and implements; with ordered=True, a list as written (the parent class first)."""
    names: list[str] = []
    for c in node.children:
        if c.type in ("argument_list", "class_heritage", "superclass", "super_interfaces", "base_list",
                      "extends_clause", "implements_clause", "extends_interfaces"):
            for t in re.findall(r"[A-Za-z_][\w.]*(?:<[^<>]*>)?", _text(c)):
                tn = type_name(t, None, lang)
                if tn and tn not in ("extends", "implements", "object", "Object") and tn not in names:
                    names.append(tn)
    return names if ordered else set(names)


FUNCTION_NODES = {"arrow_function", "function_expression", "func_literal", "lambda_expression", "closure_expression",
                  "lambda", "function_declaration", "function_definition", "method_definition", "function_item",
                  "method_declaration"}
SCOPE_DECLS = {"lexical_declaration", "variable_declaration", "local_declaration_statement", "local_variable_declaration",
               "let_declaration", "short_var_declaration", "var_declaration", "expression_statement"}


def _ancestors(n: ts.Node):
    n = n.parent
    while n is not None:
        yield n
        n = n.parent


def arg_compat(info, param: Param, ctx: Ctx) -> bool | None:
    """Can this argument go into this parameter? True, False, or None when the syntax cannot tell."""
    if info is None or not param.type_text:
        return None
    kind = info[0]
    if kind == "lit":
        if info[1] in ("null", "default") and ctx.solo.get(param.name) and \
                any(re.search(rf"(?<![\w`]){re.escape(t)}(?![\w`])", param.type_text) for t in ctx.solo[param.name]):
            return False  # null or default gives C# nothing to infer this parameter's T from
        if info[1] == "default":
            return None
        return compat_lit(info[1], param.type_text, ctx, info[2] if len(info) > 2 else None)
    if kind == "type":
        return compat_type(info[1], param.type_text, ctx)
    if kind == "lambda":
        extra = info[3] if len(info) > 3 else {}
        return compat_lambda(info[1], info[2] if len(info) > 2 else None, param.type_text, ctx,
                             extra.get("ret"), extra.get("async", False), ctx.solo.get(param.name, set()))
    if kind == "classref":
        return compat_type("Type", param.type_text, ctx) if ctx.lang == "csharp" else None
    return None


def describe_for_reason(info) -> str:
    if info[0] == "lit":
        if info[1] == "number" and len(info) > 2 and info[2] == "float":
            return "a decimal number"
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


def modifiers_of(lang: str, node: ts.Node) -> set[str]:
    """static, abstract, virtual, override, ... as written on a method (Python: its decorators)."""
    if lang in ("java", "csharp"):
        mods = [c for c in node.children if c.type in ("modifiers", "modifier")]
        return {w for m in mods for w in _text(m).split() if not w.startswith("@")}
    if lang in ("typescript", "tsx", "javascript"):
        return {_text(c) for c in node.children if _text(c) in ("static", "abstract", "override", "async")}
    if lang == "python" and node.parent is not None and node.parent.type == "decorated_definition":
        return {_text(c).lstrip("@").split("(")[0].split(".")[-1] for c in node.parent.children if c.type == "decorator"}
    if lang == "rust":
        return set()
    return set()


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
        shown = getattr(compat, "shown", None)
        for info, p in zip(infos, slots):
            if compat(info, p) is False:
                return False, f"passes {describe_for_reason(info)} as {p.name}, which takes {shown(p) if shown else p.type_text}"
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
    tree = parse(lang, src)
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
