"""Does a chain really go through this call? A method that takes a flag can call the next method in the chain only
in one branch: `if (isCopy) {…} else { updateDagDefine(…); }`. When the caller one step up passes that flag as a
literal (`doBatchOperate(…, true)`) that selects the other branch, the chain cannot go this way at run time.

DolphinScheduler #18284, seventh agent-token run: prmap's map listed `POST …/batch-copy` through
doBatchOperateWorkflowDefinition, whose call to the changed updateDagDefine runs only when isCopy is false; the
copy handler passes true. All three plain-agent runs left the route out; five of six runs given the map named it.

Only the plainest case is read: the guard is the flag itself or its negation, the flag is a parameter the method
never assigns, and the caller passes `true` or `false` as written. Anything else is left as it was."""

from __future__ import annotations

import re
import textwrap

from .langs import parse
from .model import Def

IFS = {"if_statement", "if_expression"}
NOT = {"unary_expression", "prefix_unary_expression", "not_operator"}
TRUE, FALSE = {"true", "True"}, {"false", "False"}
_trees: dict = {}  # id(method) -> (the method, which keeps the id its own, source, shift, tree, lines)


def _source(d: Def) -> tuple[bytes, int]:
    """The method's code in a form the parser takes, and the line the method starts on within it."""
    body = textwrap.dedent(d.text)
    if d.lang in ("java", "csharp") or (d.lang in ("javascript", "typescript", "tsx") and d.container
                                         and d.kind in ("method", "constructor")):
        return ("class Wrap {\n" + body + "\n}").encode(), 1
    return body.encode(), 0


def _flag(cond, src: bytes) -> tuple[str, bool] | None:
    """(name, True) for `if (name)`, (name, False) for `if (!name)` / `if not name:`; None otherwise."""
    while cond is not None and cond.type in ("parenthesized_expression", "condition_clause"):
        inner = [c for c in cond.named_children]
        cond = inner[0] if len(inner) == 1 else None
    if cond is None:
        return None
    if cond.type == "identifier":
        return src[cond.start_byte:cond.end_byte].decode(), True
    if cond.type in NOT:
        text = src[cond.start_byte:cond.end_byte].decode().strip()
        m = re.fullmatch(r"(?:!|not\s+)\(?\s*([A-Za-z_]\w*)\s*\)?", text)
        if m:
            return m.group(1), False
    return None


def guards(d: Def, line: int) -> list[tuple[str, bool]]:
    """The flags that must hold for `line` of `d` to run: (name, value) for each enclosing `if` whose condition
    is a bare name or its negation."""
    seen = d.__dict__.setdefault("_guards", {})
    if line in seen:
        return seen[line]
    out = []
    try:
        if id(d) not in _trees:  # one long method can hold hundreds of the calls asked about
            if len(_trees) >= 200:
                _trees.pop(next(iter(_trees)))
            src, shift = _source(d)
            _trees[id(d)] = d, src, shift, parse(d.lang, src), src.decode("utf-8", "replace").split("\n")
        _, src, shift, tree, lines = _trees[id(d)]
        if tree is None:
            raise ValueError("unreadable")
    except Exception:  # an unreadable method: no guards, as before
        _trees.setdefault(id(d), (d, *[None] * 4))  # and not tried again for its next line
        seen[line] = out
        return out
    row = line - d.start + shift
    text = lines[row] if 0 <= row < len(lines) else ""
    col = len(text) - len(text.lstrip())  # the line's first code, not the indent before the block it sits in
    node = tree.root_node.descendant_for_point_range((row, col), (row, col))
    while node is not None:
        parent = node.parent
        if parent is not None and parent.type in IFS:
            cons, alt = parent.child_by_field_name("consequence"), parent.child_by_field_name("alternative")
            got = _flag(parent.child_by_field_name("condition"), src)
            if got:
                if cons is not None and cons.start_point[0] <= row <= cons.end_point[0] and node.start_byte >= cons.start_byte:
                    out.append(got)
                elif alt is not None and node.start_byte >= alt.start_byte:
                    out.append((got[0], not got[1]))
        node = parent
    seen[line] = out
    return out


def _body(d: Def) -> str:
    """The method's code after its signature, where an assignment to a parameter would be."""
    if d.lang == "python":
        m = re.search(r":\s*(?:#.*)?\n", d.text)
    else:
        m = re.search(r"\{", d.text)
    return d.text[m.end():] if m else d.text


def _args(caller: Def, line: int, name: str) -> list[str] | None:
    """The arguments of the call to `name` on `line` of `caller`, as written."""
    lines = caller.text.split("\n")
    i = line - caller.start
    if not 0 <= i < len(lines):
        return None
    text = "\n".join(lines[i:i + 12])
    m = re.search(rf"\b{re.escape(name)}\s*(?:<[^<>()]*>)?\s*\(", text)
    if not m:
        return None
    depth, start, parts, cur = 1, m.end(), [], []
    quote = None
    for ch in text[start:]:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                parts.append("".join(cur).strip())
                return [p for p in parts if p] if any(parts) else []
        elif ch == "," and depth == 1:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    return None


def blocked(caller: Def, call_line: int, d: Def, next_line: int, next_name: str) -> str | None:
    """Why the call on `next_line` of `d` cannot run when `caller` calls `d` on `call_line`, or None."""
    code = caller.code_at(call_line)
    # Cheap first: no literal on the line, and the call closes on it (a call over several lines may hold the
    # literal further down).
    if not re.search(r"\b(?:true|false|True|False)\b", code) and code.count("(") <= code.count(")"):
        return None
    want = guards(d, next_line)
    if not want:
        return None
    args = _args(caller, call_line, d.name)
    if args is None:
        return None
    params = [p for p in d.params or [] if p.kind in ("req", "opt")]
    if d.lang == "python" and d.container and params and params[0].name in ("self", "cls"):
        params = params[1:]
    named = {}
    positional = []
    for a in args:
        m = re.fullmatch(r"([A-Za-z_]\w*)\s*[:=]\s*(.+)", a, re.S)
        if m and not a.startswith(("'", '"')) and "==" not in a:
            named[m.group(1)] = m.group(2).strip()
        else:
            positional.append(a)
    body = _body(d)
    for name, value in want:
        idx = next((i for i, p in enumerate(params) if p.name == name), None)
        if idx is None:
            continue  # not a parameter: a field or a local
        if re.search(rf"(?<![\w.=!<>]){re.escape(name)}\s*(?:=(?!=)|\+=|-=|\|=|&=)", body):
            continue  # reassigned inside: the branch depends on more than the argument
        given = named.get(name, positional[idx] if idx < len(positional) else None)
        if given in TRUE | FALSE and (given in TRUE) != value:
            return (f"{d.name} calls {next_name} only when {name} is {'true' if value else 'false'}, "
                    f"and this call passes {given}")
    return None
