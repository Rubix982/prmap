"""Reads TypeScript type texts with TypeScript's own grammar: what a function type passes to its callback, the
members of an object type, the parts of a union. Used by typer.py to type `c` in `app.get('/', (c) => …)`."""

from __future__ import annotations

import re
from functools import lru_cache

from .syntax import _text
from .typetext import clean

# Utility types that keep the members of their first argument.
SAME_MEMBERS = {"Partial", "Required", "Readonly", "NonNullable", "Pick", "Omit", "Awaited", "NoInfer"}


@lru_cache(maxsize=50_000)
def shape(text: str) -> tuple:
    """("fn", parameters, result), ("any-of", texts), ("all-of", texts), ("tuple", texts), ("list", text),
    ("object", members, methods, call signatures), ("ref", name, arguments), ("member", text, key) or ("other",).
    A parameter is (name, text or None, is it a ...rest)."""
    from .langs import parse
    if len(text) > 200_000:
        return ("other",)
    head = b"type _ = "
    try:
        root = parse("typescript", head + text.encode()).root_node
    except (ValueError, TimeoutError):
        return ("other",)
    top = root.named_children[0] if root.named_children else None
    return _shape(top.child_by_field_name("value")) if top is not None and top.type == "type_alias_declaration" else ("other",)


def _params(node) -> tuple:
    out = []
    for p in node.named_children if node is not None else []:
        if p.type not in ("required_parameter", "optional_parameter"):
            continue
        pat = p.child_by_field_name("pattern")
        if pat is not None and pat.type == "this":
            continue
        rest = pat is not None and pat.type == "rest_pattern"
        out.append((_text(pat).lstrip("."), clean(_text(p.child_by_field_name("type"))), rest))
    return tuple(out)


def _signature(node) -> tuple:
    ret = node.child_by_field_name("return_type")
    return _params(node.child_by_field_name("parameters")), clean(_text(ret)) if ret is not None else None


def _shape(n) -> tuple:
    while n is not None and n.type in ("parenthesized_type", "readonly_type") and n.named_children:
        n = n.named_children[0]
    if n is None:
        return ("other",)
    t = n.type
    if t == "function_type":
        return ("fn", *_signature(n))
    if t in ("union_type", "intersection_type"):
        return ("any-of" if t == "union_type" else "all-of", tuple(clean(_text(c)) for c in n.named_children if c.type != "comment"))
    if t == "tuple_type":
        return ("tuple", tuple(clean(_text(c)) for c in n.named_children if c.type != "comment"))
    if t == "array_type":
        return ("list", clean(_text(n.named_children[0])))
    if t == "object_type":
        members, methods, calls = {}, {}, []
        for c in n.named_children:
            name = _text(c.child_by_field_name("name")).strip("'\"") if c.child_by_field_name("name") is not None else ""
            if c.type == "property_signature":
                members[name] = clean(_text(c.child_by_field_name("type")))
            elif c.type == "method_signature":
                methods.setdefault(name, []).append(_signature(c))
            elif c.type == "call_signature":
                calls.append(_signature(c))
        return ("object", members, methods, tuple(calls))
    if t == "generic_type":
        args = n.child_by_field_name("type_arguments")
        return ("ref", _text(n.child_by_field_name("name")).split(".")[-1],
                tuple(clean(_text(a)) for a in args.named_children if a.type != "comment") if args is not None else ())
    if t in ("type_identifier", "nested_type_identifier"):
        return ("ref", _text(n).split(".")[-1], ())
    if t == "lookup_type" and len(n.named_children) == 2:
        key = re.fullmatch(r"['\"](\w+)['\"]", _text(n.named_children[1]))
        return ("member", clean(_text(n.named_children[0])), key.group(1)) if key else ("other",)
    return ("other",)
