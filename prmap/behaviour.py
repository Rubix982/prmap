"""What a changed method does differently, read from its old and new code: what it can return and what it raises
or throws (each with the condition it sits under), and the fields it writes. Nothing runs, so this is what the code
says it can do, not values seen at run time; a return that only renames a variable counts as a change.

A friend's request: "the behavioural diff". On httpx #3927 it says that DigestAuth._parse_challenge now raises
ProtocolError for a malformed header, and that create_ssl_context no longer returns
ssl.create_default_context(cafile=verify)."""

from __future__ import annotations

import re
import textwrap

from .langs import cs_all_branches, parse
from .model import Def

RETURNS = {"return_statement", "return_expression"}
RAISES = {"raise_statement", "throw_statement", "throw_expression"}
IFS = {"if_statement", "if_expression", "elif_clause"}
# What has returns and raises of its own. C#'s properties are here so that a lambda in one is not taken for the method.
FUNCTIONS = {"function_definition", "lambda", "function_declaration", "function_expression", "arrow_function", "method_definition",
             "generator_function", "generator_function_declaration", "method_declaration", "func_literal", "function_item",
             "closure_expression", "async_block", "constructor_declaration", "compact_constructor_declaration", "lambda_expression",
             "local_function_statement", "anonymous_method_expression", "destructor_declaration", "operator_declaration",
             "conversion_operator_declaration", "property_declaration", "indexer_declaration", "event_declaration"}
RUST_PANICS = {"panic", "unreachable", "todo", "unimplemented"}
MAX_TEXT = 160
KINDS = ("raises", "returns", "writes")  # an early exit shows as "… when <condition>" on its raise or return


def _text(node) -> str:
    out = " ".join(node.text.decode("utf-8", "replace").split())
    out = re.sub(r"([(\[{])\s+", r"\1", out)        # a call written over several lines
    out = re.sub(r",?\s+([)\]}])", r"\1", out)
    return out if len(out) <= MAX_TEXT else out[:MAX_TEXT - 1] + "…"


def _source(d: Def) -> str:
    """The method alone, in a form the parser takes: Java, C# and class methods in JS/TS need a class."""
    body = textwrap.dedent(d.text)
    if d.lang in ("java", "csharp") or (d.lang in ("javascript", "typescript", "tsx") and d.container
                                         and d.kind in ("method", "constructor")):
        return "class Wrap {\n" + body + "\n}"
    return body


def _is_panic(node, lang: str) -> bool:
    if lang == "go" and node.type == "call_expression":
        fn = node.child_by_field_name("function")
        return fn is not None and fn.type == "identifier" and fn.text == b"panic"
    if lang == "rust" and node.type == "macro_invocation":
        name = node.child_by_field_name("macro")
        return name is not None and name.text.decode() in RUST_PANICS
    return False


def facts(d: Def) -> dict[str, list[str]]:
    """What the method can return, raise and write, as written. What a function inside it returns or raises goes to
    whoever calls that one, so only its writes count."""
    tree = parse(d.lang, cs_all_branches(d.lang, _source(d).encode()))
    out: dict[str, set] = {k: set() for k in KINDS}
    receiver = None
    if d.lang == "go":
        for n in _iter(tree.root_node):
            if n.type == "method_declaration":
                r = n.child_by_field_name("receiver")
                ids = [c for c in _iter(r) if c.type == "identifier"] if r is not None else []
                receiver = ids[0].text.decode() if ids else None
                break
    owner = r"^(self|this)\." if receiver is None else rf"^({re.escape(receiver)})\."

    begun = d.kind == "module"  # the first function met is the method itself

    def walk(n, when, inside=False):
        nonlocal begun
        t = n.type
        if t == "decorator":  # @Field(() => User) comes before the method and is no part of what it does
            return
        if t in FUNCTIONS and n.is_named:  # `lambda` is also the name of Python's keyword
            inside, begun = begun, True
        if t in RETURNS and not inside:
            value = _text(n)
            value = re.sub(r"^return\b\s*", "", value).rstrip(";").strip() or "nothing"
            out["returns"].add(value + (f" when {when}" if when else ""))
        elif (t in RAISES or _is_panic(n, d.lang)) and not inside:
            out["raises"].add(_text(n).rstrip(";") + (f" when {when}" if when else ""))
        elif t in IFS:
            cond = n.child_by_field_name("condition")
            c = _text(cond) if cond is not None else ""
            if cond is not None and cond.type == "parenthesized_expression":
                c = c[1:-1].strip()  # Java, C#, JS: if (x) …
            then = n.child_by_field_name("consequence")
            span = (then.start_byte, then.end_byte) if then is not None else None
            for ch in n.children:  # the parser hands out a new object each time: compare positions, not identity
                walk(ch, c if (ch.start_byte, ch.end_byte) == span else when, inside)
            return
        elif t in ("assignment", "augmented_assignment", "assignment_expression", "assignment_statement",
                   "augmented_assignment_expression", "compound_assignment_expr"):
            left = n.child_by_field_name("left")
            if left is not None and re.match(owner, _text(left)):
                out["writes"].add(re.sub(r"\[.*", "", _text(left)))
        for ch in n.children:
            walk(ch, when, inside)

    walk(tree.root_node, "")
    if d.lang == "rust":  # the last expression of the body, without a semicolon, is the value returned
        for fn in _iter(tree.root_node):
            if fn.type == "function_item":
                body = fn.child_by_field_name("body")
                tail = body.named_children[-1] if body is not None and body.named_children else None
                if tail is not None and tail.type not in ("expression_statement", "let_declaration", "empty_statement",
                                                          "line_comment", "block_comment") and not tail.type.endswith("_item"):
                    out["returns"].add(_text(tail))
                break
    return {k: sorted(v) for k, v in out.items()}


def _iter(node):
    yield node
    for c in node.children:
        yield from _iter(c)


def diff(old: Def, new: Def) -> dict | None:
    """For each kind, what the old code had that the new one lacks ("before") and what is new ("now"); None
    when nothing differs or the code could not be read."""
    if old.lang != new.lang or old.text == new.text:
        return None
    try:
        a, b = facts(old), facts(new)
    except Exception:  # an odd method costs its behaviour section, nothing more
        return None
    out = {}
    for k in KINDS:
        before = [x for x in a[k] if x not in b[k]]
        now = [x for x in b[k] if x not in a[k]]
        if before or now:
            out[k] = {"before": before, "now": now}
    return out or None


def exception_name(raised: str) -> str | None:
    """ProtocolError from `raise ProtocolError("…") when …`, IllegalStateException from `throw new IllegalStateException(…)`."""
    m = re.match(r"(?:raise|throw)\s+(?:new\s+)?([\w.]+)", raised)
    if m:
        return m.group(1).split(".")[-1]
    m = re.match(r"(panic!?|unreachable!|todo!|unimplemented!)", raised)
    return m.group(1) if m else None


# What a returned value says when it says "nothing" or "it failed": a caller written before may not expect it.
EMPTY = {"nothing": r"None|null|nil|undefined|default", "false": r"false|False|(?:[\w.]+,\s*)+false",
         "an error": r"Err\(.*|(?:.*,\s*)?(?:(?:fmt\.Errorf|errors\.New)\(.*|err)"}


def _says(value: str) -> str | None:
    return next((k for k, v in EMPTY.items() if re.fullmatch(v, value, re.S)), None)


def can_now(old: Def, new: Def) -> list[list[str]]:
    """The ways to fail or come back empty that the old code had none of: [["raise", "KeyError(uid)", "uid not in db"]].
    A method that already returned false, or an error, has callers that check for it. An exception is news when
    the old code raised none of its type, or fewer: the same number with other words is the old failure reworded."""
    try:
        a, b = facts(old), facts(new)
    except Exception:
        return []
    out = []
    had = {x.partition(" when ")[0] for x in a["raises"]}
    kinds = [exception_name(x) for x in had]
    more = {k: sum(exception_name(x) == k for x in {x.partition(" when ")[0] for x in b["raises"]}) - kinds.count(k)
            for k in map(exception_name, b["raises"])}
    for x in b["raises"]:
        what, _, when = x.partition(" when ")
        if what not in had and exception_name(x) and more[exception_name(x)] > 0:
            had.add(what)
            what = re.sub(r"^(?:raise|throw)\s+(?:new\s+)?", "", what.strip())
            panic = re.fullmatch(r"panic!?\((.*)\)", what, re.S)
            out.append(["panic with", panic.group(1), when] if panic else ["raise", what, when])
    had = {_says(x.partition(" when ")[0].strip()) for x in a["returns"]}
    component = new.family == "js" and new.name[:1].isupper()  # a React component draws nothing by returning null
    for x in b["returns"]:
        what, _, when = x.partition(" when ")
        if (kind := _says(what.strip())) and kind not in had and not component:
            had.add(kind)
            out.append(["return", what.strip(), when])
    return out
