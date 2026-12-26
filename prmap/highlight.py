"""Colour classes for the code shown on the page, from the same parse prmap reads the code with."""

from __future__ import annotations

import tree_sitter as ts

from .langs import cs_all_branches, lang_for, parse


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
    tree = parse(lang, cs_all_branches(lang, src))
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
