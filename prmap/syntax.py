"""Reading syntax trees the same way in every language: what an expression is, what a declaration binds,
what a function returns and takes, what an argument is, and whether a call fits a signature. The
per-language extractors in langs.py call these."""

from __future__ import annotations

import re

import tree_sitter as ts

from .model import Call, Param
from .typetext import Ctx, clean, compat_lambda, compat_lit, compat_type, telling_bound, type_name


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


# ---------------------------------------------------------------- arguments and parameters

KEYWORD_ARGS = {"keyword_argument"}


SPREADS = {"list_splat", "dictionary_splat", "spread_element", "variadic_argument", "parenthesized_list_splat"}


def args_node(node: ts.Node) -> ts.Node | None:
    a = node.child_by_field_name("arguments")
    if a is None and node.type in ("implicit_object_creation_expression", "constructor_initializer"):
        a = next((c for c in node.children if c.type == "argument_list"), None)
    return a


def call_shape(node: ts.Node) -> tuple[int | None, tuple, int | None]:
    """(positional arguments, keyword argument names, line of the called name) for a call node."""
    args = args_node(node)
    fn = node.child_by_field_name("function") or node.child_by_field_name("name")
    line = None
    if fn is not None:
        if fn.type == "conditional_access_expression":  # C# a?.Run()
            fn = fn.named_children[-1]
        last = (fn.child_by_field_name("property") or fn.child_by_field_name("attribute")
                or fn.child_by_field_name("field") or fn.child_by_field_name("name") or fn)
        line = last.start_point.row + 1
    if args is None and node.type == "enum_constant":
        return 0, (), line
    if args is None:
        made = node.type == "object_creation_expression" and any(c.type == "initializer_expression" for c in node.children)
        return 0 if made else None, (), line  # C#: new Repo { Name = "x" }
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
            nm = next((c for c in a.children if c.type in ("name_colon",)), None) or a.child_by_field_name("name")
            if nm is not None:
                kw.append(_text(nm).rstrip(":").strip())
                continue
        pos += 1
    return pos, tuple(kw), line


def receiver_of(node: ts.Node) -> str | None:
    fn = node.child_by_field_name("function")
    if fn is None and node.type == "method_invocation":
        obj = node.child_by_field_name("object")
    elif fn is not None and fn.type == "member_binding_expression":
        obj = cs_maybe(fn)
    elif fn is not None:
        obj = (fn.child_by_field_name("object") or fn.child_by_field_name("operand")
               or fn.child_by_field_name("value") or fn.child_by_field_name("expression")
               or fn.child_by_field_name("condition"))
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
            "decimal_floating_point_literal", "hex_integer_literal", "octal_integer_literal", "binary_integer_literal",
            "hex_floating_point_literal", "real_literal", "imaginary_literal"}


BOOL_LITS = {"true", "false", "boolean_literal"}


NULL_LITS = {"none", "null", "nil", "null_literal", "undefined"}


MEMBER_NODES = {"attribute", "member_expression", "selector_expression", "field_expression",
                "member_access_expression", "field_access", "conditional_access_expression", "member_binding_expression"}


INDEX_NODES = {"subscript", "index_expression", "element_access_expression", "array_access", "subscript_expression"}


CAST_NODES = {"cast_expression", "as_expression", "type_cast_expression", "type_assertion_expression",
              "satisfies_expression"}


SELF_WORDS = {"self", "this", "cls"}
READING = [""]  # the language of the file being read: `cls` and `self` are ordinary names in Java and C#


RETURN_FIELDS = {"python": "return_type", "javascript": "return_type", "typescript": "return_type", "tsx": "return_type",
                 "go": "result", "java": "type", "rust": "return_type", "csharp": "returns"}


def cs_maybe(binding: ts.Node) -> ts.Node | None:
    """C# x in x?.Run(), given .Run. From version 0.25 of the grammar, all that follows the ? sits inside the
    conditional access, x ?(.Run()); before, it was (x?.Run)()."""
    n, p = binding, binding.parent
    while p is not None:
        if p.type == "conditional_access_expression" and p.child_by_field_name("condition") != n:
            return p.child_by_field_name("condition")
        n, p = p, p.parent
    return None


def _unwrap(node: ts.Node) -> ts.Node:
    while node is not None and (node.type in ("await_expression", "parenthesized_expression", "await", "try_expression",
                                              "non_null_expression")
                                or (node.type == "postfix_unary_expression" and _text(node).endswith("!"))
                                or (node.type == "conditional_access_expression" and node.named_children[-1].type
                                    not in ("member_binding_expression", "element_binding_expression"))):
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
    if fn.type == "member_binding_expression":
        return cs_maybe(fn)
    return (fn.child_by_field_name("object") or fn.child_by_field_name("operand")
            or fn.child_by_field_name("value") or fn.child_by_field_name("expression")
            or fn.child_by_field_name("condition"))


def call_type_args(node: ts.Node) -> list[str]:
    """Get<Repo>(), get::<Repo>(), this.<Repo>get(), get<Repo>(): the type arguments written at the call."""
    ta = node.child_by_field_name("type_arguments")
    fn = node.child_by_field_name("function")
    if ta is None and fn is not None:
        if fn.type == "generic_function":
            ta = fn.child_by_field_name("type_arguments")
        else:
            fn = fn.named_children[-1] if fn.type == "conditional_access_expression" else fn
            g = fn if fn.type == "generic_name" else fn.child_by_field_name("name")
            if g is not None and g.type == "generic_name":
                ta = next((c for c in g.named_children if c.type == "type_argument_list"), None)
    if ta is None:
        return []
    return [clean(_text(c)) for c in ta.named_children if clean(_text(c))]


def _member_parts(n: ts.Node) -> tuple[ts.Node, str] | None:
    if n.type in ("conditional_access_expression", "member_binding_expression"):
        last = n if n.type == "member_binding_expression" else n.named_children[-1]
        if last.type in MEMBER_NODES and last.type != "member_binding_expression":  # x?.A.B
            return _member_parts(last)
        base = cs_maybe(last)
        prop = last.child_by_field_name("name") if last.type == "member_binding_expression" else None
        if prop is not None and prop.type == "generic_name":
            prop = next((c for c in prop.named_children if c.type == "identifier"), prop)
        return (base, _text(prop)) if base is not None and prop is not None else None
    base = (n.child_by_field_name("object") or n.child_by_field_name("value") or n.child_by_field_name("operand")
            or n.child_by_field_name("expression"))
    prop = (n.child_by_field_name("property") or n.child_by_field_name("attribute") or n.child_by_field_name("field")
            or n.child_by_field_name("name"))
    if base is None or prop is None:
        return None
    if prop.type == "generic_name":
        prop = next((c for c in prop.named_children if c.type == "identifier"), prop)
    return base, _text(prop)


RUST_MAKES = {"Some": "Option", "Ok": "Result",
              **{f"{x}::new": x for x in ("Box", "Rc", "Arc", "RefCell", "Cell", "Mutex", "RwLock", "Pin")}}


def owner_expr(node: ts.Node | None, depth: int = 0) -> tuple | None:
    """What stands before the dot in x.f: an expression, or in C# also a generic class, Policy<int>.Handle()."""
    n = _unwrap(node) if node is not None else None
    return ("type", _text(n)) if n is not None and n.type == "generic_name" else expr_of(node, depth)


def expr_of(node: ts.Node | None, depth: int = 0) -> tuple | None:
    """What an expression is, as far as typing it goes: ("var", x), ("self",), ("member", e, name),
    ("call", position), ("type", text) for new X(), X{} and casts, ("index", e) for e[i]; None otherwise."""
    if node is None or depth > 12:
        return None
    if node.type == "await_expression" and node.children[-1].type == "await":  # Rust: request.send().await
        e = expr_of(node.named_children[0], depth + 1)
        return ("await", e) if e else None
    n = _unwrap(node)
    if n is None:
        return None
    t = n.type
    if t == "string_literal" and n.parent is not None and n.parent.type == "method_invocation":
        return ("type", "String")  # Java "a,b".split(",")
    if t == "class_literal" and n.named_children:
        return ("type", f"Class<{_text(n.named_children[0])}>")
    if t == "ternary_expression" and n.parent is not None and n.child_by_field_name("condition") is not None:
        ends = [expr_of(n.child_by_field_name(f), depth + 1) for f in ("consequence", "alternative")
                if n.child_by_field_name(f) is not None and n.child_by_field_name(f).type != "null_literal"]
        return None if not ends or None in ends else ends[0] if len(ends) == 1 else ("each", ends)
    if t == "switch_expression" and n.parent is not None and any(c.type == "switch_block" for c in n.children):
        ends = []  # Java: switch (x) { case 1 -> new Repo(); default -> find(x); }
        for rule in n.child_by_field_name("body").named_children:
            if rule.type != "switch_rule" or rule.named_children[-1].type not in ("expression_statement", "throw_statement"):
                return None
            if rule.named_children[-1].type == "expression_statement" and rule.named_children[-1].named_children[0].type != "null_literal":
                ends.append(expr_of(rule.named_children[-1].named_children[0], depth + 1))
        return None if not ends or None in ends else ends[0] if len(ends) == 1 else ("each", ends)
    if READING[0] == "rust" and t in ("match_expression", "if_expression", "block", "unsafe_block"):
        ends = _rust_ends(n, depth)
        return None if not ends or None in ends else ends[0] if len(ends) == 1 else ("each", ends)
    if t == "unary_expression":  # Go &x, *x
        op = n.child_by_field_name("operator")
        if op is not None and _text(op) == "<-":  # Go <-ready: what the channel carries
            e = expr_of(n.child_by_field_name("operand"), depth + 1)
            return ("recv", e) if e else None
        if op is None or _text(op) not in ("&", "*"):
            return None
        return expr_of(n.child_by_field_name("operand") or n.child_by_field_name("argument"), depth + 1)
    if t == "reference_expression":  # Rust &x
        return expr_of(n.child_by_field_name("value"), depth + 1)
    if t in ("identifier", "self", "this", "this_expression"):
        x = _text(n)
        own = {"this"} if READING[0] in ("java", "csharp") else SELF_WORDS
        return ("self",) if x in own or t != "identifier" else ("var", x)
    if t in MEMBER_NODES:
        parts = _member_parts(n)
        b = owner_expr(parts[0], depth + 1) if parts else None
        return ("member", b, parts[1]) if b else None
    if t == "scoped_identifier":  # Rust Type::CONST, Self::DEFAULT
        path, name = n.child_by_field_name("path"), n.child_by_field_name("name")
        if path is None or name is None:
            return None
        head = re.sub(r"::<.*>$|<.*>$", "", _text(path)).split("::")[-1]
        if head[:1].islower() and re.fullmatch(r"[A-Z]\w*[a-z]\w*", _text(name)):
            return ("var", _text(name))  # shells::Elvish, a unit struct
        return ("member", ("self",) if head == "Self" else ("var", head), _text(name))
    if t in CALL_NODES:
        fn, args = n.child_by_field_name("function"), n.child_by_field_name("arguments")
        if t == "call_expression" and fn is not None and fn.type == "identifier" and args is not None \
                and args.type == "argument_list" and args.named_children and _text(fn) in ("new", "make"):
            return ("type", _text(args.named_children[0]))  # Go new(Repo), make(chan *Repo)
        if args is not None and args.type == "arguments" and len(args.named_children) == 1 and fn.end_byte - fn.start_byte < 16:
            made = RUST_MAKES.get(_text(fn))
            if made:
                e = expr_of(args.named_children[0], depth + 1)
                return ("wrap", e, made) if e else None
        return ("call", (n.start_byte, n.end_byte))
    if t == "conditional_expression" and n.type == "conditional_expression" and len(n.named_children) == 3 \
            and n.child_by_field_name("condition") is None:  # Python: Form(x) if x else None
        ends = [expr_of(c, depth + 1) for c in (n.named_children[0], n.named_children[2]) if c.type != "none"]
        return None if not ends or None in ends else ends[0] if len(ends) == 1 else ("each", ends)
    if t in NEW_NODES:
        ty = n.child_by_field_name("constructor") or n.child_by_field_name("type")
        if ty is not None and n.type == "object_creation_expression" and _text(ty).endswith("<>") and \
                n.child_by_field_name("arguments") is not None and n.child_by_field_name("arguments").named_children:
            return ("call", (n.start_byte, n.end_byte))  # Java: new Box<>(repo) is a Box<Repo>
        return ("type", _text(ty)) if ty is not None else None
    if t == "array_creation_expression":  # Java new char[1], C# new int[] {1}: an array of that type
        ty = n.child_by_field_name("type")
        if ty is None:
            return None
        if ty.type == "array_type":  # C#: the element type, then one [] per rank
            inner = ty.child_by_field_name("type")
            dims = sum(1 for c in ty.children if c.type == "array_rank_specifier")
            return ("type", _text(inner) + "[]" * max(1, dims)) if inner is not None else None
        dims = sum(1 for c in n.children if c.type in ("dimensions_expr", "dimensions"))
        return ("type", _text(ty) + "[]" * max(1, dims))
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
    if t == "boolean_operator" and any(c.type == "or" for c in n.children):  # Python: repo or Repo()
        ends = [expr_of(c, depth + 1) for c in n.named_children]
        return ("or", ends) if len(ends) == 2 and None not in ends else None
    if t in ("list", "set", "list_comprehension", "set_comprehension", "generator_expression", "dictionary",
             "dictionary_comprehension") and READING[0] == "python":
        values = n.named_children
        if t.endswith(("comprehension", "expression")):  # [Repo(x) for x in xs]: a call is typed where it stands
            values = values[:1]
        if t.startswith("dictionary"):
            if any(c.type != "pair" for c in values):
                return None
            values = [c.child_by_field_name("value") for c in values]
        if t.endswith(("comprehension", "expression")) and values and values[0].type != "call":
            return None
        ends = [expr_of(c, depth + 1) for c in values] if len(values) <= 6 else [None]
        if not ends or None in ends:
            return None
        return ("wrap", ends[0] if len(ends) == 1 else ("each", ends), "dict[str, " if t.startswith("dictionary") else "list[")
    if t == "typeof_expression":
        return ("type", "Type")
    if t == "implicit_array_creation_expression":  # C# new[] { a, b }
        items = n.named_children[-1].named_children if n.named_children else []
        first = items[0] if items else None
        if first is not None and first.type in ("string_literal", "interpolated_string_expression", "verbatim_string_literal"):
            return ("type", "string[]")
        if first is not None and first.type == "integer_literal":
            return ("type", "int[]")
        e = expr_of(first, depth + 1)
        return ("arrayof", e) if e else None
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


# Macros and functions that never give a value back.
RUST_LEAVES = {"panic", "unreachable", "todo", "unimplemented", "bail", "abort", "exit", "compile_error"}


def _rust_ends(n: ts.Node, depth: int) -> list:
    """Rust: what each way through a match, an if or a block gives, leaving out those that return or panic.
    Each is read where it stands, since a match arm has names of its own."""
    if n is None or depth > 12:
        return [None]
    if n.type == "match_expression":
        body = n.child_by_field_name("body")
        arms = [a.child_by_field_name("value") for a in (body.named_children if body is not None else []) if a.type == "match_arm"]
        return [e for a in arms for e in _rust_ends(a, depth + 1)] if len(arms) <= 40 else [None]
    if n.type == "if_expression":
        other = n.child_by_field_name("alternative")
        if other is None:
            return [None]
        return [e for x in (n.child_by_field_name("consequence"), other.named_children[-1] if other.named_children else None)
                for e in _rust_ends(x, depth + 1)]
    if n.type == "unsafe_block":
        return _rust_ends(n.named_children[-1] if n.named_children else None, depth + 1)
    if n.type == "block":
        kids = [c for c in n.named_children if c.type not in ("line_comment", "block_comment")]
        return _rust_ends(kids[-1], depth + 1) if kids else [None]
    if n.type == "expression_statement":  # only one that leaves has no value to give: `return x;`
        inner = n.named_children[0] if n.named_children else None
        whole = inner is not None and inner.type in ("match_expression", "if_expression") and not _text(n).endswith(";")
        ends = _rust_ends(inner, depth + 1)
        return ends if whole or not ends else [None]
    if n.type in ("return_expression", "break_expression", "continue_expression"):
        return []
    called = n.child_by_field_name("macro") or (n.child_by_field_name("function") if n.type == "call_expression" else None)
    if called is not None and _text(called).rsplit("::", 1)[-1].strip() in RUST_LEAVES:
        return []
    e = expr_of(n, depth + 1)
    return [("at", n.start_byte, e) if e else None]


def cs_made(init: ts.Node | None, depth: int = 0) -> tuple | None:
    """C#: the object whose properties `{ Name = x }` sets: new Repo { … }, Main = { … }, b with { … }."""
    p = init.parent if init is not None else None
    if p is None or depth > 8:
        return None
    if p.type == "object_creation_expression":
        ty = p.child_by_field_name("type")
        return ("type", _text(ty)) if ty is not None else None
    if p.type == "with_expression":
        return expr_of(p.named_children[0])
    if p.type == "implicit_object_creation_expression":  # new() { … }: the type of where it goes
        up = p.parent
        if up is not None and up.type == "argument" and up.parent.type == "argument_list":
            whole = up.parent.parent
            return ("argof", (whole.start_byte, whole.end_byte), [c for c in up.parent.named_children if c.type == "argument"].index(up))
        if up is not None and up.type == "assignment_expression":
            p = up
        else:
            return None
    if p.type == "assignment_expression":
        left = p.child_by_field_name("left")
        if p.parent is not None and p.parent.type == "initializer_expression":
            e = cs_made(p.parent, depth + 1)
            return ("member", e, _text(left)) if e and left.type == "identifier" else None
        return expr_of(left)
    return None


def cs_matched(pattern: ts.Node | None, depth: int = 0) -> tuple | None:
    """C#: what the property pattern `{ Size: 1 }` looks into: x is Repo { … }, x switch { { … } => … }."""
    if pattern is None or depth > 8:
        return None
    ty = pattern.child_by_field_name("type")
    if ty is not None:
        return ("type", _text(ty))
    p = pattern.parent
    while p is not None and p.type in ("negated_pattern", "and_pattern", "or_pattern", "parenthesized_pattern", "case_pattern_switch_label",
                                       "switch_section", "switch_body", "switch_expression_arm", "switch_expression_body"):
        p = p.parent
    if p is None:
        return None
    if p.type == "is_pattern_expression":
        return expr_of(p.child_by_field_name("expression"))
    if p.type == "switch_expression":
        return expr_of(p.named_children[0])
    if p.type == "switch_statement":
        return expr_of(p.child_by_field_name("value"))
    if p.type == "subpattern":
        e = cs_matched(p.parent.parent, depth + 1) if p.parent is not None else None
        return ("member", e, _text(p.named_children[0])) if e and p.named_children[0].type == "identifier" else None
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
        elif n is not None and n.type in ("object_pattern", "array_pattern", "rest_pattern"):
            out.append("")  # ({ repo }, c) => …: c is the second one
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
            old = held[key]
            if lang in ("go", "python") and old is not None:  # q = Query(…); q = q.copy_set(…): known if both agree
                every = old[1] if old[0] == "each" else [old]
                held[key] = ("each", every if e in every else [*every, e]) if len(every) < 6 else None
            else:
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

    def unpack(node: ts.Node | None, e):  # Python: for i, (name, repo) in enumerate(repos.items())
        if node is None:
            return
        if node.type in ("pattern_list", "tuple_pattern", "list_pattern"):
            star = next((i for i, c in enumerate(node.named_children) if c.type == "list_splat_pattern"), 99)
            for i, c in enumerate(node.named_children):
                unpack(c, ("item", e, i) if e and i < star else None)
        elif node.type == "list_splat_pattern":
            names.update(_text(c) for c in node.named_children if c.type == "identifier")
        elif target(node) is not None:
            put(target(node), e)

    if t == "assignment" and lang == "python":
        left = n.child_by_field_name("left")
        if left is not None and left.type in ("pattern_list", "tuple_pattern"):
            right = n.child_by_field_name("right")
            each = right.named_children if right is not None and right.type == "expression_list" else []
            if len(each) == len(left.named_children) and not any(c.type == "list_splat" for c in each):  # a, b = b, a
                for c, x in zip(left.named_children, each):
                    unpack(c, expr_of(x))
            else:
                unpack(left, expr_of(right))
            return
        put(target(left), expr_of(n.child_by_field_name("right")))
    elif t in ("for_statement", "for_in_clause") and lang == "python":
        left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
        e = expr_of(right)
        unpack(left, ("iter", e) if e else None)
    elif t == "as_pattern" and lang == "python":
        alias = n.child_by_field_name("alias")
        if alias is not None:
            names.add(_text(alias).strip())
            if n.parent is not None and n.parent.type == "with_item" and re.fullmatch(r"\w+", _text(alias).strip()):
                e = expr_of(n.named_children[0])
                put(_text(alias).strip(), ("enter", e) if e else None)
    elif t == "named_expression":
        put(target(n.child_by_field_name("name")), expr_of(n.child_by_field_name("value")))
    elif t == "variable_declarator" and lang in ("javascript", "typescript", "tsx"):
        name = n.child_by_field_name("name")
        if name is not None and name.type == "identifier":
            put(_text(name), expr_of(n.child_by_field_name("value")))
        elif name is not None and name.type == "object_pattern":  # const { repo, log: l } = makeAll()
            e = expr_of(n.child_by_field_name("value"))
            for c in name.named_children if e else []:
                if c.type == "shorthand_property_identifier_pattern":
                    put(_text(c), ("member", e, _text(c)))
                elif c.type == "pair_pattern" and c.child_by_field_name("value").type == "identifier":
                    put(_text(c.child_by_field_name("value")), ("member", e, _text(c.child_by_field_name("key"))))
    elif t in ("assignment_expression",):
        if lang in ("java", "csharp"):  # total = 1 declares nothing there; { Name = x } sets another object's property
            left = n.child_by_field_name("left")
            if left is not None and left.type == "declaration_expression":  # var (mediator, output) = Build();
                pair = next((c for c in left.named_children if c.type == "parenthesized_variable_designation"), None)
                e = expr_of(n.child_by_field_name("right"))
                for i, c in enumerate(pair.named_children if pair is not None else []):
                    if c.type == "identifier":
                        put(_text(c), ("item", e, i) if e else None)
                    else:
                        names.update(pattern_names(c))
                return
            key = target(left)
            if key is None or n.parent is not None and n.parent.type == "initializer_expression":
                return
            if not key.startswith("self.") and key not in names:
                return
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
            e = expr_of(n.child_by_field_name("value")) if pat.type == "tuple_pattern" else None
            for i, c in enumerate(pat.named_children):
                c = c.named_children[-1] if c.type == "mut_pattern" and c.named_children else c
                if c.type == "identifier":
                    put(_text(c), ("item", e, i) if e else None)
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
            if c.type == "identifier":  # for x := range ch gives what the channel carries
                put(_text(c), ("iter", e) if i == 1 and e else ("recv", e) if len(ids) == 1 and e else None)
    elif t == "variable_declarator" and lang in ("java", "csharp"):
        name = n.child_by_field_name("name")
        pair = next((c for c in n.named_children if c.type == "tuple_pattern"), None) if name is None else None
        if name is not None:
            put(_text(name), expr_of(_cs_value(n)))
        elif pair is not None and n.named_children[-1] != pair:  # var (mediator, output) = Build();
            e = expr_of(n.named_children[-1])
            for i, c in enumerate(pair.named_children):
                put(_text(c), ("item", e, i) if e else None)
    elif t == "foreach_statement":  # C#
        left = n.child_by_field_name("left")
        if left is not None and left.type == "identifier":
            e = expr_of(n.child_by_field_name("right"))
            put(_text(left), ("iter", e) if e else None)
    elif t == "resource":  # Java try-with-resources: try (var r = new BoundedReader(…))
        name = n.child_by_field_name("name")
        if name is not None:
            put(_text(name), expr_of(n.child_by_field_name("value")))
    elif t == "enhanced_for_statement":  # Java
        name = n.child_by_field_name("name")
        if name is not None:
            e = expr_of(n.child_by_field_name("value"))
            put(_text(name), ("iter", e) if e else None)
    elif t in LAMBDAS:
        for x in _lambda_param_names(n):
            names.add(x)


HELD_NODES = {"named_expression", "assignment", "for_statement", "for_in_clause", "as_pattern", "variable_declarator",
              "assignment_expression", "for_in_statement", "let_declaration", "for_expression", "short_var_declaration",
              "assignment_statement", "var_spec", "range_clause", "foreach_statement", "enhanced_for_statement",
              "resource"} | LAMBDAS


SHALLOW_STOP = {"function_definition", "function_declaration", "method_definition", "class_definition",
                "class_declaration", "function_item", "impl_item", "statement_block", "block"} | LAMBDAS


PATTERNS = {"object_pattern", "array_pattern", "tuple_pattern", "tuple_struct_pattern", "struct_pattern", "slice_pattern",
            "match_pattern", "let_condition", "closure_parameters"}


def pattern_names(n: ts.Node | None) -> list[str]:
    """The names a JavaScript or Rust pattern binds: { a, b: c = 1, ...d }, Some((x, ref y))."""
    if n is None:
        return []
    t = n.type
    if t in ("identifier", "shorthand_property_identifier_pattern", "shorthand_field_identifier"):
        return [_text(n)]
    kids = {"let_condition": ["pattern"], "assignment_pattern": ["left"], "object_assignment_pattern": ["left"],
            "pair_pattern": ["value"], "parameter": ["pattern"], "required_parameter": ["pattern"],
            "optional_parameter": ["pattern"], "captured_pattern": None}.get(t)
    if kids is not None:
        return [x for k in kids for x in pattern_names(n.child_by_field_name(k))]
    if t == "field_pattern":
        inner = n.child_by_field_name("pattern")
        return pattern_names(inner if inner is not None else n.child_by_field_name("name"))
    if t in ("scoped_identifier", "type_identifier", "field_expression", "call_expression", "binary_expression"):
        return []
    skip = [n.child_by_field_name(f) for f in ("type", "condition")]
    return [x for c in n.named_children if not any(s is not None and s == c for s in skip) for x in pattern_names(c)]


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
        if lang in ("go", "python") and n is not node and t in INNER_FUNCTIONS:
            # What it declares holds only in there (see inner_scopes); its names still count as bound here.
            fname = n.child_by_field_name("name")
            if fname is not None:
                names.add(_text(fname))
            if not shallow:
                _decls(lang, n, container, {}, {}, names)
                ps = n.child_by_field_name("parameters")
                names.update(p.name for p in parse_params(lang, ps, False) or [])
            continue
        if shallow and n is not node and t in SHALLOW_STOP:
            continue
        if n is not node and t in ("function_definition", "function_declaration", "function_item"):
            fname = n.child_by_field_name("name")
            if fname is not None:
                names.add(_text(fname))  # a nested function: calls to it are not calls to a def elsewhere
        if t == "type_switch_statement" and n.child_by_field_name("alias") is not None:
            names.add(_text(n.child_by_field_name("alias")))
        if t in PATTERNS and lang in ("javascript", "typescript", "tsx", "rust"):
            names.update(pattern_names(n))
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
            elif t == "catch_formal_parameter":
                name, typ = n.child_by_field_name("name"), next((c for c in n.named_children if c.type == "catch_type"), None)
                if typ is not None and len(typ.named_children) != 1:  # catch (IOException | SQLException e)
                    typ = None
            elif t in ("instanceof_expression", "type_pattern", "record_pattern_component"):  # x instanceof Repo r
                typ, name = _java_pattern(n)
            elif t == "resource":  # try (BoundedReader r = new BoundedReader(…)) { … }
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
            elif t in ("property_declaration", "declaration_pattern", "declaration_expression", "catch_declaration"):
                name, typ = n.child_by_field_name("name"), n.child_by_field_name("type")  # x is Repo r, out Repo r
                if typ is not None and typ.type == "implicit_type":
                    typ = None
            elif t == "foreach_statement":
                typ, name = n.child_by_field_name("type"), n.child_by_field_name("left")
                if typ is not None and typ.type == "implicit_type":
                    typ = None
        elif lang == "go":
            if t in ("parameter_declaration", "var_spec", "const_spec", "variadic_parameter_declaration"):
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
            btext = re.sub(r"^(extends|:)\s*", "", clean(_text(bound)) or "").split("&")[0]
            btext = telling_bound(btext) if lang == "rust" else btext.split("+")[0].strip() or None
            if btext in ("any", "comparable", "interface{}"):
                btext = None
        for n in names:
            if n is not None:
                out[_text(n).split(":")[0].strip()] = btext
    for clause in node.children:  # C#: where T : Base; Rust: where T: Trait
        if clause.type == "where_clause":
            for w in clause.named_children:
                left, bounds = w.child_by_field_name("left"), w.child_by_field_name("bounds")
                if left is not None and bounds is not None and out.get(_text(left), "") is None:
                    out[_text(left)] = telling_bound(clean(_text(bounds).lstrip(": ")) or "")
        if clause.type == "type_parameter_constraints_clause":
            kids = clause.named_children
            if kids and kids[0].type == "identifier" and _text(kids[0]) in out:
                for c in kids[1:]:
                    ty = c.child_by_field_name("type")
                    if ty is not None:
                        out[_text(kids[0])] = clean(_text(ty))
                        break
    return out


# Expressions that can stand as a statement: () => list.Add(x) is a Func<bool> and an Action too.
ACTS = {"invocation_expression", "await_expression", "assignment_expression", "object_creation_expression",
        "conditional_access_expression", "implicit_object_creation_expression", "postfix_unary_expression",
        "prefix_unary_expression", "method_invocation"}


def _worked_out(a: ts.Node):
    """What an operator gives when the syntax alone says so: a == b and !a a bool, 3 + 1 a number, "x" + y a text."""
    if a.type in ("is_expression", "is_pattern_expression", "instanceof_expression"):
        return ("lit", "bool")
    if a.type in ("conditional_expression", "ternary_expression"):
        arms = [describe_arg(a.child_by_field_name(f)) if a.child_by_field_name(f) is not None else None
                for f in ("consequence", "alternative")]
        return arms[0] if arms[0] == arms[1] and arms[0] and arms[0][0] == "lit" else None
    ops = {c.type for c in a.children if not c.is_named}
    if ops & {"==", "!=", "===", "!==", "<", ">", "<=", ">=", "!", "instanceof"}:
        return ("lit", "bool")
    if ops & {"&&", "||"}:  # in JavaScript they give one of the two values
        both = [describe_arg(c) for c in a.named_children]
        return ("lit", "bool") if both == [("lit", "bool")] * 2 else None
    if ops & {"+", "-", "*", "/", "%"}:
        both = [describe_arg(c) for c in a.named_children]
        if all(x is not None and x[:2] == ("lit", "number") for x in both):
            return max(both, key=lambda x: x[2] == "float")
        if "+" in ops and ("lit", "text") in both:
            return ("lit", "text")
    return None


JAVA_LITERALS = {"decimal_integer_literal", "hex_integer_literal", "octal_integer_literal", "binary_integer_literal",
                 "decimal_floating_point_literal", "hex_floating_point_literal", "character_literal", "string_literal"}


def arithmetic(a: ts.Node, depth: int = 0) -> tuple | None:
    """Java and C#: ("arith", operator, its two sides), for the type of a sum of numbers, chars and texts."""
    a = _unwrap(a)
    if a is None or depth > 8:
        return None
    if a.type == "unary_expression" and a.child_by_field_name("operator") is not None \
            and _text(a.child_by_field_name("operator")) in ("-", "+", "~") and a.child_by_field_name("operand") is not None:
        e = arithmetic(a.child_by_field_name("operand"), depth + 1)
        return ("arith", "-", e, e) if e else None
    if a.type == "binary_expression":
        op = _text(a.child_by_field_name("operator"))
        if op not in ("+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>", ">>>"):
            return None
        x, y = (arithmetic(a.child_by_field_name(f), depth + 1) for f in ("left", "right"))
        return ("arith", op, x, y) if x and y or op == "+" and (x or y) else None
    if a.type in JAVA_LITERALS:
        d = describe_arg(a)
        return d if d is None or d[0] == "type" else ("type", "String" if d[1] == "text" else "double" if d[2:] == ("float",) else "int")
    return expr_of(a)


def describe_arg(a: ts.Node):
    """What an argument is, as far as the syntax says: ("lit", text|number|bool|null), ("lambda", n parameters,
    gives a value?), ("classref", Repo) for Repo.class and typeof(Repo), ("expr", e) to be typed, or None."""
    if a.type == "argument" and a.children:  # C#; `this` is an unnamed node
        a = next((c for c in reversed(a.children) if c.type != "comment"), a)
    a = _unwrap(a)
    if a is None:
        return None
    t = a.type
    if t == "character_literal" and a.text[:1] == b"'" and a.parent is not None and a.parent.type != "arguments":
        return ("type", "char")
    if t in TEXT_LITS:
        return ("lit", "text")
    if t in NUM_LITS:
        txt = _text(a)
        if t in ("decimal_integer_literal", "hex_integer_literal", "octal_integer_literal", "binary_integer_literal",
                 "decimal_floating_point_literal", "hex_floating_point_literal"):  # Java 5L, 1.5f
            exact = "long" if txt[-1:] in "lL" else "float" if "floating" in t and txt[-1:] in "fF" else \
                "float" if t == "decimal_integer_literal" and txt[-1:] in "fF" else None
            if exact:
                return ("type", exact)
        decimal = t in FLOAT_LITS or (t == "number" and "." in txt and not txt.lower().startswith("0x"))
        return ("lit", "number", "float" if decimal else "int")
    if t in BOOL_LITS:
        return ("lit", "bool")
    if t in NULL_LITS:
        return ("lit", "null")
    if t in ("binary_expression", "unary_expression", "prefix_unary_expression", "conditional_expression",
             "ternary_expression", "is_expression", "is_pattern_expression", "instanceof_expression"):
        worked = _worked_out(a)
        if worked:
            return worked
        if t == "binary_expression" or t == "unary_expression":  # Java: n + 1L, -x, typed once n and x are
            e = arithmetic(a)
            if e:
                return ("expr", e)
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
        extra = {"async": is_async, "rets": _lambda_returns(a)}
        body = _unwrap(a.child_by_field_name("body"))
        if a.type == "lambda_expression" and body is not None and body.type in ACTS:
            extra["acts"] = True
        return ("lambda", n, _lambda_gives_value(a), extra)
    if t == "method_reference":  # Java Repo::getName
        obj = a.children[0]
        e = ("type", _text(obj)) if obj.type.endswith("type") or obj.type == "type_identifier" else owner_expr(obj)
        return ("expr", ("mref", e, _text(a.children[-1])))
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


def _lit_type(lam: ts.Node, value: ts.Node):
    """C#, Java: the type of a returned literal, () => "x" or () => a == b."""
    d = describe_arg(value) if lam.type == "lambda_expression" else None
    java = any(c.type == "->" for c in lam.children)
    if not d or d[0] != "lit" or d[1] in ("null", "default"):
        return None
    name = {"text": "String" if java else "string", "bool": "boolean" if java else "bool",
            "number": "double" if d[2:] == ("float",) else "int"}[d[1]]
    return ("type", name)


def _lambda_returns(lam: ts.Node) -> list:
    """What a lambda hands back, as expressions to type later: its body when that is an expression,
    else each `return x` (not those of lambdas nested inside it)."""
    body = lam.child_by_field_name("body")
    if body is None:
        return []
    if body.type not in ("block", "statement_block"):
        e = _ret_expr(body) or _lit_type(lam, body)
        return [e] if e else []
    out, stack = [], list(body.children)
    while stack:
        n = stack.pop()
        if n.type in LAMBDAS or n.type in ("local_function_statement", "function_declaration"):
            continue
        if n.type == "return_statement" and n.named_children:
            e = _ret_expr(n.named_children[0]) or _lit_type(lam, n.named_children[0])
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
        return True if e is not None and (e.type in lits or _worked_out(e)) else None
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
    if any(c.type == "->" for c in lam.children):  # Java: a returned value makes it value-compatible only
        return True if values else ("void" if not throws else None)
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


def java_base_types(node: ts.Node) -> list[str]:
    """The types after `extends` and `implements`, as written: AbstractBuilder<Repo, Builder>."""
    out = []
    for c in node.named_children:
        if c.type in ("superclass", "super_interfaces", "extends_interfaces"):
            for t in c.named_children:
                out += [_text(x) for x in t.named_children] if t.type in ("type_list", "interface_type_list") else [_text(t)]
    return out


def class_bases(lang: str, node: ts.Node, ordered: bool = False):
    """What a class extends and implements; with ordered=True, a list as written (the parent class first)."""
    names: list[str] = []
    if lang == "java":
        names = [tn for t in java_base_types(node) for tn in [type_name(t, None, lang)] if tn and tn != "Object"]
        return list(dict.fromkeys(names)) if ordered else set(names)
    for c in node.children:
        if c.type in ("argument_list", "class_heritage", "superclass", "super_interfaces", "base_list",
                      "extends_clause", "implements_clause", "extends_interfaces"):
            for t in re.findall(r"[A-Za-z_][\w.]*(?:<[^<>]*>)?", _text(c)):
                tn = type_name(t, None, lang)
                if tn and tn not in ("extends", "implements", "object", "Object") and tn not in names:
                    names.append(tn)
    return names if ordered else set(names)


# Python's comprehensions too: [s for s in self.streams] leaves an outer s alone.
INNER_FUNCTIONS = {"func_literal", "function_definition", "list_comprehension", "set_comprehension",
                   "dictionary_comprehension", "generator_expression"}


def _isinstance(cond: ts.Node | None) -> tuple[str, str] | None:
    """`isinstance(x, Repo)`, alone or before an `and`: (x, Repo)."""
    while cond is not None and cond.type == "boolean_operator" and any(c.type == "and" for c in cond.children):
        cond = cond.child_by_field_name("left")
    if cond is None or cond.type != "call" or _text(cond.child_by_field_name("function")) != "isinstance":
        return None
    args = cond.child_by_field_name("arguments").named_children
    if len(args) == 2 and args[0].type == "identifier" and args[1].type in ("identifier", "attribute"):
        return _text(args[0]), _text(args[1])
    return None


def _rust_binds(pat: ts.Node | None, e, out: dict):
    """What a Rust pattern's names are, given what it matches: Some(x) and Ok(x) of an Option<Repo> make x a Repo."""
    if pat is None:
        return
    t = pat.type
    if t == "identifier":
        out[_text(pat)] = e
    elif t in ("mut_pattern", "reference_pattern", "ref_pattern", "match_pattern") and pat.named_children:
        kids = [c for c in pat.named_children if c.type != "mutable_specifier"]
        _rust_binds(kids[0] if kids else None, e, out)
    elif t == "tuple_struct_pattern" and _text(pat.child_by_field_name("type")) in ("Some", "Ok") and len(pat.named_children) == 2:
        _rust_binds(pat.named_children[1], e, out)
    elif t in ("tuple_struct_pattern", "struct_pattern"):  # Printer::Json(ref p), Raw(x), Self { path, .. }
        kind = pat.child_by_field_name("type")
        whole = re.sub(r"<.*>", "", _text(kind)).split("::")
        name, of = whole[-1], whole[-2] if len(whole) > 1 else None
        rest = [c for c in pat.named_children if c != kind and c.type not in ("line_comment", "block_comment")]
        if t == "tuple_struct_pattern":
            if name == "Err" and e and len(rest) == 1:
                return _rust_binds(rest[0], ("errof", e), out)
            if any(c.type == "remaining_field_pattern" for c in rest[:-1]):
                return out.update(dict.fromkeys(pattern_names(pat)))
            for i, c in enumerate(rest):
                _rust_binds(c, ("variant", e, of, f"{name}({i})"), out)
        for c in rest if t == "struct_pattern" else ():
            if c.type == "field_pattern":
                f, inner = c.child_by_field_name("name"), c.child_by_field_name("pattern")
                got = ("variant", e, of, f"{name}.{_text(f)}") if of and of[:1].isupper() else \
                    ("member", ("self",) if name == "Self" else ("type", name), _text(f))
                if inner is None:
                    out[_text(f)] = got
                else:
                    _rust_binds(inner, got, out)
    elif t == "tuple_pattern":
        for i, c in enumerate(pat.named_children):
            _rust_binds(c, ("item", e, i) if e else None, out)
    else:
        out.update(dict.fromkeys(pattern_names(pat)))


def _js_binds(pat: ts.Node | None, e, out: dict):
    """The same for JavaScript: const { repo, log: l } = makeAll()."""
    if pat is None:
        return
    if pat.type == "identifier":
        out[_text(pat)] = e
    elif pat.type == "object_pattern" and e:
        for c in pat.named_children:
            if c.type == "shorthand_property_identifier_pattern":
                out[_text(c)] = ("member", e, _text(c))
            elif c.type == "pair_pattern":
                _js_binds(c.child_by_field_name("value"), ("member", e, _text(c.child_by_field_name("key"))), out)
            else:
                out.update(dict.fromkeys(pattern_names(c)))
    else:
        out.update(dict.fromkeys(pattern_names(pat)))


def _js_context(n: ts.Node, depth: int = 0):
    """What the place a JavaScript value stands in expects there, as an expression: the declared type of the
    variable, field or result it becomes, the parameter it is passed to. None when nothing says."""
    p = n.parent
    if p is None or depth > 12:
        return None
    t = p.type
    if t in ("satisfies_expression", "as_expression") and len(p.named_children) == 2:
        return ("type", _text(p.named_children[1])) if n.id == p.named_children[0].id else None
    if t in ("parenthesized_expression", "spread_element"):
        return _js_context(p, depth + 1) if t[0] == "p" else None
    if t == "ternary_expression" or (t == "binary_expression" and _text(p.child_by_field_name("operator")) in ("||", "??", "&&")):
        return _js_context(p, depth + 1)
    if t in ("variable_declarator", "public_field_definition", "required_parameter", "optional_parameter"):
        ty = p.child_by_field_name("type")
        return ("type", _text(ty.named_children[0])) if ty is not None and ty.named_children else None
    if t == "assignment_expression":
        left = p.child_by_field_name("left")
        return expr_of(left) if left is not None and left.id != n.id else None
    if t == "pair":
        key = p.child_by_field_name("key")
        e = _js_context(p.parent, depth + 1) if key is not None and key.type in ("property_identifier", "string") else None
        return ("member", e, _text(key).strip("'\"")) if e else None
    if t == "arguments" and p.parent is not None and p.parent.type in ("call_expression", "new_expression"):
        args = [a for a in p.named_children if a.type != "comment"]
        i = next((i for i, a in enumerate(args) if a.id == n.id), None)
        return ("argof", (p.parent.start_byte, p.parent.end_byte), i) if i is not None else None
    if t == "return_statement" or (t == "arrow_function" and p.child_by_field_name("body") is not None
                                   and p.child_by_field_name("body").id == n.id):
        f = p
        while f is not None and f.type not in JS_FUNCTIONS:
            f = f.parent
        if f is None:
            return None
        ret = f.child_by_field_name("return_type")
        if ret is not None and ret.named_children:
            text = _text(ret.named_children[0])
            m = re.match(r"^Promise\s*<(.*)>$", text, re.S)
            return ("type", m.group(1) if m else text)
        e = _js_context(f, depth + 1) if f.type != "method_definition" else None
        return ("fret", e) if e else None
    return None


JS_FUNCTIONS = ("arrow_function", "function_expression", "function_declaration", "method_definition", "generator_function")


def js_returns(node: ts.Node) -> list[tuple]:
    """What a function without a written return type gives back: (expression, where) for each `return x`."""
    f, todo = None, [node]
    while todo and f is None:
        n = todo.pop(0)
        if n.type in JS_FUNCTIONS:
            f = n
        elif n.type in ("lexical_declaration", "variable_declaration", "variable_declarator", "public_field_definition",
                        "export_statement", "pair", "parenthesized_expression", "field_definition"):
            todo += n.named_children
    body = f.child_by_field_name("body") if f is not None else None
    if body is None or f.type == "generator_function":
        return []
    held = (lambda e: ("wrap", e, "Promise") if e else None) if any(c.type == "async" for c in f.children) else (lambda e: e)
    if body.type != "statement_block":
        return [(held(expr_of(body)), body.start_byte)]
    out, todo = [], list(body.named_children)
    while todo:
        n = todo.pop()
        if n.type == "return_statement":
            x = n.named_children[0] if n.named_children else None
            if x is not None and _text(x) not in ("null", "undefined"):
                out.append((held(expr_of(x)), x.start_byte))
        elif n.type not in JS_FUNCTIONS and n.type not in ("class_declaration", "class"):
            todo += n.named_children
    return out


def _js_params(n: ts.Node) -> dict:
    """The parameters of a function handed to something that says what it will be called with:
    (): MiddlewareHandler => async (c, next) => …, app.get('/', ({ req }) => …)."""
    ps = n.child_by_field_name("parameters") or n.child_by_field_name("parameter")
    pats = [ps] if ps is not None and ps.type == "identifier" else \
        [p.child_by_field_name("pattern") if p.child_by_field_name("type") is None else None for p in
         (ps.named_children if ps is not None else []) if p.type in ("required_parameter", "optional_parameter", "identifier")]
    own: dict = {}
    if any(p is not None for p in pats):
        e = _js_context(n)
        for j, p in enumerate(pats if e else []):
            if p is not None and p.type in ("identifier", "object_pattern"):
                _js_binds(p, ("fparam", e, j), own)
    return own


def _block_scopes(lang: str, node: ts.Node) -> list[tuple[int, int, dict]]:
    """JavaScript and Rust: a `let` holds from where it stands to the end of its block, and a later one of the
    same name takes over: `let m = cmd.try_get(); let m = m.unwrap();`. Rust's patterns bind for one arm or body."""
    out, stack = [], [node]
    rust = lang == "rust"
    while stack:
        n = stack.pop()
        own: dict = {}
        if n.type in ("block", "statement_block", "program", "switch_case", "switch_default"):
            for st in n.named_children:
                st = st.child_by_field_name("declaration") or st if st.type == "export_statement" else st
                own = {}
                if st.type == "let_declaration":
                    ty = st.child_by_field_name("type")
                    _rust_binds(st.child_by_field_name("pattern"), ("type", _text(ty)) if ty is not None and "_" not in _text(ty).split("<")[-1]
                                else expr_of(st.child_by_field_name("value")), own)
                elif st.type == "lexical_declaration" and n.type != "program":
                    for d in st.named_children:
                        if d.type == "variable_declarator":
                            ty = d.child_by_field_name("type")
                            e = ("type", _text(ty.named_children[0])) if ty is not None and ty.named_children else \
                                expr_of(d.child_by_field_name("value"))
                            if e is None and any(c.type == "let" for c in st.children):
                                continue  # let app; … app = new Hono(): the assignment says what it is
                            _js_binds(d.child_by_field_name("name"), e, own)
                if own:
                    out.append((st.end_byte, n.end_byte, own))
        elif not rust and n.type in ("arrow_function", "function_expression", "generator_function"):
            own = _js_params(n)
            if own:
                out.append((n.start_byte, n.end_byte, own))
        elif rust and n.type in ("if_expression", "while_expression"):
            body = n.child_by_field_name("consequence") or n.child_by_field_name("body")
            todo = [n.child_by_field_name("condition")]
            while todo:
                c = todo.pop()
                if c is not None and c.type == "let_condition":
                    own = {}
                    _rust_binds(c.child_by_field_name("pattern"), expr_of(c.child_by_field_name("value")), own)
                    if own and body is not None:
                        out.append((c.end_byte, body.end_byte, own))
                elif c is not None and c.type == "let_chain":
                    todo += c.named_children
        elif rust and n.type == "match_expression":
            e, body = expr_of(n.child_by_field_name("value")), n.child_by_field_name("body")
            for arm in body.named_children if body is not None else []:
                pat, own = arm.child_by_field_name("pattern"), {}
                if arm.type == "match_arm" and pat is not None:
                    _rust_binds(pat, e, own)
                    out.append((pat.start_byte, arm.end_byte, own))
        elif rust and n.type == "for_expression":
            e = expr_of(n.child_by_field_name("value"))
            body = n.child_by_field_name("body")
            _rust_binds(n.child_by_field_name("pattern"), ("iter", e) if e else None, own)
            if own and body is not None:
                out.append((body.start_byte, body.end_byte, own))
        stack.extend(n.children)
    return out


def _java_pattern(n: ts.Node) -> tuple[ts.Node | None, ts.Node | None]:
    """The type and the name in Repo r of x instanceof Repo r, case Repo r and case Pair(Repo r, var s)."""
    kids = [c for c in n.named_children if c.type != "modifiers"]
    if n.type == "instanceof_expression":
        kids = kids[1:]
    if len(kids) != 2 or kids[1].type != "identifier" or _text(kids[0]) == "var":
        return None, None
    return kids[0], kids[1]


def java_goal(n: ts.Node) -> tuple | None:
    """Java: what the place a value is written in says it is: Function<Repo, String> f = …, this.handler = …,
    return … in a method that says what it returns, (Handler) …. An expression for Extractor._bind."""
    p, n0 = n.parent, n
    while p is not None and p.type in ("parenthesized_expression", "ternary_expression"):
        if p.type == "ternary_expression" and p.child_by_field_name("condition") == n0:
            return None
        p, n0 = p.parent, p
    if p is None:
        return None
    if p.type == "variable_declarator":
        ty = p.parent.child_by_field_name("type")
        return ("type", _text(ty)) if ty is not None and _text(ty) != "var" else None
    if p.type == "cast_expression":
        return ("type", _text(p.child_by_field_name("type")))
    if p.type == "assignment_expression":
        return expr_of(p.child_by_field_name("left"))
    if p.type == "return_statement":
        while p is not None and p.type not in ("method_declaration", "lambda_expression"):
            p = p.parent
        if p is not None and p.type == "method_declaration":
            return ("type", _text(p.child_by_field_name("type")))
    return None


JAVA_BLOCKS = {"block", "switch_block_statement_group", "switch_rule", "for_statement", "enhanced_for_statement",
               "try_with_resources_statement", "catch_clause", "constructor_body", "lambda_expression", "method_declaration"}


def _java_scopes(node: ts.Node) -> list[tuple[int, int, dict]]:
    """Java: where each local holds, for the names one method gives to several: `case Repo r -> …; case Shop r -> …`."""
    seen: dict[str, list] = {}
    stack, out = [node], []
    while stack:
        n = stack.pop()
        t = n.type
        found = []
        if t == "lambda_expression" and (goal := java_goal(n)) is not None:
            types = _lambda_param_types(n)
            out.append((n.start_byte, n.end_byte, {x: ("type", types[j]) if j < len(types) and types[j] else ("dparam", goal, j)
                                                   for j, x in enumerate(_lambda_param_names(n))}))
        if t == "local_variable_declaration":
            ty = n.child_by_field_name("type")
            for d in n.named_children:
                if d.type == "variable_declarator":
                    e = expr_of(d.child_by_field_name("value")) if _text(ty) == "var" else ("type", _text(ty))
                    found.append((_text(d.child_by_field_name("name")), e))
        elif t == "formal_parameters" and n.parent.type != "lambda_expression":  # a method of an anonymous class has its own
            found += [(p.name, ("type", p.type_text)) for p in parse_params("java", n, True) or []]
        elif t in ("enhanced_for_statement", "resource") and n.child_by_field_name("name") is not None:
            ty, e = n.child_by_field_name("type"), expr_of(n.child_by_field_name("value"))
            if ty is not None and _text(ty) != "var":
                e = ("type", _text(ty))
            elif t == "enhanced_for_statement":
                e = ("iter", e) if e else None
            found.append((_text(n.child_by_field_name("name")), e))
        elif t == "catch_formal_parameter":
            found.append((_text(n.child_by_field_name("name")), ("type", _text(n.named_children[-2]))))
        elif t in ("instanceof_expression", "type_pattern", "record_pattern_component"):
            ty, name = _java_pattern(n)
            if name is not None:
                found.append((_text(name), ("type", _text(ty))))
        for name, e in found:
            up = n if t == "enhanced_for_statement" else n.parent
            if t == "instanceof_expression":  # if (x instanceof Repo r) { … }: r is known in there, and after if (!(…)) return;
                while up is not None and up.type not in JAVA_BLOCKS and up.type not in ("if_statement", "while_statement") \
                        and not up.type.endswith("_statement"):
                    up = up.parent
                if up is not None and up.type == "if_statement" and "!" in _text(up.child_by_field_name("condition")):
                    up = up.parent
            else:
                while up is not None and up.type not in JAVA_BLOCKS:
                    up = up.parent
            if up is not None:
                seen.setdefault(name, []).append((n.start_byte, max(up.end_byte, n.end_byte), e))
        stack.extend(n.children)
    return out + [(s, end, {name: e}) for name, ds in seen.items() if len({str(e) for _, _, e in ds}) > 1 for s, end, e in ds]


def _cs_goal(n: ts.Node) -> ts.Node | None:
    """C#: the type written for the variable, property or result that this value becomes."""
    p = n.parent
    while p is not None and p.type in ("parenthesized_expression", "conditional_expression", "switch_expression_arm", "switch_expression"):
        p = p.parent
    if p is None:
        return None
    if p.type in ("variable_declarator", "equals_value_clause"):
        while p is not None and p.type != "variable_declaration":
            p = p.parent
        ty = p.child_by_field_name("type") if p is not None else None
        return ty if ty is not None and ty.type != "implicit_type" else None
    if p.type in ("return_statement", "arrow_expression_clause", "property_declaration"):
        while p is not None and p.type not in ("method_declaration", "property_declaration", "local_function_statement",
                                               "lambda_expression", "anonymous_method_expression"):
            p = p.parent
        if p is not None and p.type not in ("lambda_expression", "anonymous_method_expression"):
            return p.child_by_field_name("returns") or p.child_by_field_name("type")
    return None


def _cs_scopes(node: ts.Node) -> list[tuple[int, int, dict]]:
    """C#: a lambda put in a property or field takes its parameters from that one's delegate type:
    new RetryOptions { ShouldHandle = args => args.Outcome … }."""
    out, stack = [], [node]
    while stack:
        n = stack.pop()
        if n.type == "assignment_expression":
            left, right = n.child_by_field_name("left"), _unwrap(n.child_by_field_name("right"))
            if left is not None and right is not None and right.type == "lambda_expression":
                e = expr_of(left)
                holder = n.parent.parent if n.parent is not None and n.parent.type == "initializer_expression" else None
                if holder is not None:
                    ty = holder.child_by_field_name("type")
                    e = ("member", ("type", _text(ty)), _text(left)) if ty is not None else None
                types = _lambda_param_types(right)
                own = {x: ("type", types[j]) if j < len(types) and types[j] else ("dparam", e, j) if e else None
                       for j, x in enumerate(_lambda_param_names(right))}
                out.append((right.start_byte, right.end_byte, own))
        elif n.type == "lambda_expression":  # Func<Repo, int> f = r => …; Func<Repo, int> Pick() => r => …; return r => …
            ty = _cs_goal(n)
            if ty is not None:
                types = _lambda_param_types(n)
                out.append((n.start_byte, n.end_byte, {
                    x: ("type", types[j] if j < len(types) and types[j] else None) if j < len(types) and types[j]
                    else ("dparam", ("type", _text(ty)), j) for j, x in enumerate(_lambda_param_names(n))}))
        stack.extend(n.children)
    return out


def inner_scopes(lang: str, node: ts.Node) -> list[tuple[int, int, dict]]:
    """Go and Python: what each function written inside `node` declares, and where that holds: (start, end,
    name -> expression or None). In r.Get("/", func(w http.ResponseWriter, r *http.Request) { … }) the second
    r is a request only in there."""
    if lang in ("javascript", "typescript", "tsx", "rust"):
        return _block_scopes(lang, node)
    if lang == "csharp":
        return _cs_scopes(node)
    if lang == "java":
        return _java_scopes(node)
    out, stack = [], list(node.children) if lang in ("go", "python") else []
    while stack:
        n = stack.pop()
        if n.type in INNER_FUNCTIONS:
            types: dict = {}
            held: dict = {}
            _decls(lang, n, None, types, held, set())
            own: dict = {p.name: None for p in parse_params(lang, n.child_by_field_name("parameters"), False) or []}
            own.update({k: v for k, v in held.items() if not k.startswith("self.")})
            own.update({k: ("type", v) for k, v in types.items() if v and not k.startswith("self.")})
            out.append((n.start_byte, n.end_byte, own))
        elif n.type == "type_switch_statement" and n.child_by_field_name("alias") is not None:
            for c in n.named_children:  # switch s := x.(type) { case *Repo: s is a *Repo in here }
                ts_ = c.children_by_field_name("type") if c.type == "type_case" else []
                ts_ = [x for x in ts_ if x.is_named]
                if ts_:
                    out.append((c.start_byte, c.end_byte, {_text(n.child_by_field_name("alias")):
                                                           ("type", _text(ts_[0])) if len(ts_) == 1 else None}))
        elif lang == "python" and n.type in ("if_statement", "elif_clause"):
            found = _isinstance(n.child_by_field_name("condition"))
            body = n.child_by_field_name("consequence")
            if found and body is not None:
                out.append((body.start_byte, body.end_byte, {found[0]: ("type", found[1])}))
        stack.extend(n.children)
    return out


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
                             extra.get("ret"), extra.get("async", False), ctx.solo.get(param.name, set()),
                             extra.get("acts", False))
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


def js_function_arg(call: ts.Node) -> ts.Node | None:
    """The function passed to a JS call: `wrap((a) => …)`."""
    args = _field(call, "arguments")
    if args is None:
        return None
    return next((a for a in args.named_children if a.type in JS_FUNC_VALUES), None)


def params_node(node: ts.Node) -> ts.Node | None:
    p = node.child_by_field_name("parameters")
    if p is not None:
        return p
    value = node.child_by_field_name("value")  # const f = (a) => …, class fields, pairs
    if value is not None:
        return value.child_by_field_name("parameters") or value.child_by_field_name("parameter")
    if node.type == "compact_constructor_declaration":  # record Size(int w) { Size { check(w); } }
        return node.parent.parent.child_by_field_name("parameters")
    if node.type == "variable_declarator":  # const x = wrap((a) => …)
        v = node.child_by_field_name("value")
        if v is not None and v.type == "call_expression":
            a = js_function_arg(v)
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
            if t == "spread_parameter":  # final String... names
                kids2 = [x for x in c.named_children if x.type not in ("modifiers", "marker_annotation", "annotation")]
                out.append(Param(_text(kids2[-1]), "var", (clean(_text(kids2[0])) or "") + "[]" if len(kids2) > 1 else None))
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
            elif t == "identifier" and i > 0 and kids[i - 1].type not in ("parameter", "identifier", "attribute_list"):
                out.append(Param(_text(c), "var", clean(_text(kids[i - 1]))))  # `params int[] ids`: array_type + identifier
    return out


def modifiers_of(lang: str, node: ts.Node) -> set[str]:
    """static, abstract, virtual, override, ... as written on a method (Python: its decorators)."""
    if lang in ("java", "csharp"):
        mods = [c for c in node.children if c.type in ("modifiers", "modifier")]
        own = {w for m in mods for w in _text(m).split() if not w.startswith("@")}
        # void IStore.Save(): reached through the interface only, never on the class itself.
        return own | ({"explicit"} if any(c.type == "explicit_interface_specifier" for c in node.children) else set())
    if lang in ("typescript", "tsx", "javascript"):
        return {_text(c) for c in node.children if _text(c) in ("static", "abstract", "override", "async")}
    if lang == "python" and node.parent is not None and node.parent.type == "decorated_definition":
        return {_text(c).lstrip("@").split("(")[0].split(".")[-1] for c in node.parent.children if c.type == "decorator"}
    if lang == "rust":
        return set()
    return set()


def marks_of(lang: str, node: ts.Node) -> list[str]:
    """Annotations, attributes and decorators on a method or class, as written with spaces collapsed:
    @GetMapping("/x") in Java, HttpGet("x") in C#, @app.route("/x") in Python. They say how a framework
    reaches a method nobody in the repo calls (see entry.py)."""
    def norm(n):
        return " ".join(_text(n).split())
    if lang == "java":
        return [norm(a) for m in node.children if m.type == "modifiers"
                for a in m.children if a.type in ("annotation", "marker_annotation")]
    if lang == "csharp":
        return [norm(a) for al in node.children if al.type == "attribute_list"
                for a in al.named_children if a.type == "attribute"]
    if lang == "python" and node.parent is not None and node.parent.type == "decorated_definition":
        return [norm(c) for c in node.parent.children if c.type == "decorator"]
    if lang in ("rust", "typescript", "tsx", "javascript"):  # #[test] fn f, @Get() list(): written before it, beside it
        kind = "attribute_item" if lang == "rust" else "decorator"
        out, at = [norm(c) for c in node.children if c.type == kind], node.prev_named_sibling
        while at is not None and at.type in (kind, "line_comment", "block_comment", "comment"):
            if at.type == kind:
                out.insert(0, norm(at))
            at = at.prev_named_sibling
        return out
    return []


def visibility(lang: str, node: ts.Node) -> tuple[bool, bool]:
    """(private to its class, private to its crate) from the declaration's modifiers."""
    if lang == "rust":
        around = node.parent.parent if node.parent is not None else None
        if around is not None and (around.type == "trait_item" or around.type == "impl_item"
                                   and around.child_by_field_name("trait") is not None):
            return False, False  # a trait's methods go wherever the trait goes
        vis = next((c for c in node.children if c.type == "visibility_modifier"), None)
        return False, vis is None or _text(vis).replace(" ", "") != "pub"
    if lang in ("java", "csharp"):
        mods = [c for c in node.children if c.type in ("modifiers", "modifier")]
        words = {w for m in mods for w in _text(m).split()}
        if lang == "csharp" and not words & {"public", "internal", "protected", "private"}:  # private unless it says so
            at = node.parent.parent if node.parent is not None else None
            return (at is not None and at.type in ("class_declaration", "struct_declaration", "record_declaration") and
                    not any(c.type == "explicit_interface_specifier" for c in node.children)), False
        return "private" in words and "protected" not in words, False
    if lang in ("typescript", "tsx"):
        acc = next((c for c in node.children if c.type == "accessibility_modifier"), None)
        return acc is not None and _text(acc) == "private", False
    return False, False


def aligned(params: list[Param] | None, call: Call, drop_receiver: bool = False, rest: bool = False) -> list[tuple]:
    """Each argument of the call with the parameter it goes to, named ones by their name. With `rest`, C#'s and
    Java's variable arguments too: each with the type of one item, or the array itself with that of the array."""
    infos = call.arg_info[1:] if drop_receiver else call.arg_info
    named = len(call.arg_info) - (call.args or 0)
    named = named if call.kwargs and named == len(call.kwargs) else 0
    first = infos[:len(infos) - named]
    slots = [p for p in params or [] if p.kind in ("req", "opt")]
    out = list(zip(first, slots))
    if named:
        by_name = {p.name: p for p in params or []}
        out += [(i, by_name[k]) for i, k in zip(infos[-named:], call.kwargs) if k in by_name]
    var = next((p for p in params or [] if p.kind == "var"), None)
    more = first[len(slots):]
    if not rest or var is None or not var.type_text or not more:
        return out
    whole = re.sub(r"\s", "", var.type_text).rstrip("?")
    given = re.sub(r"\s", "", more[0][1]).rstrip("?") if len(more) == 1 and more[0] is not None and more[0][0] == "type" else ""
    if given.endswith("[]") or given and given.split("<")[0] == whole.split("<")[0]:
        return out + [(more[0], Param(var.name, "whole", var.type_text))]
    item = re.sub(r"^\w+<(.*)>$", r"\1", whole) if whole.endswith(">") else whole[:-2] if whole.endswith("[]") else whole
    return out + [(i, Param(var.name, "var", item)) for i in more]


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
        shown = getattr(compat, "shown", None)
        for info, p in aligned(params, call, drop_receiver):
            if compat(info, p) is False:
                return False, f"passes {describe_for_reason(info)} as {p.name}, which takes {shown(p) if shown else p.type_text}"
    return True, ""
